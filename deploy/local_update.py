"""Merge upstream in an isolated worktree before changing a local Alas checkout.

This deployment keeps dependency installation outside the updater:
dependency changes require a separately tested runtime environment.
"""
import contextlib
import datetime
import errno
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import uuid

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class UpdateError(Exception):
    pass


class SafeUpdater:
    def __init__(self, root, git="git", logger=None, validator=None):
        self.root = Path(root).resolve()
        self.git = str(git)
        self.logger = logger or logging.getLogger(__name__)
        self.validator = validator
        self.storage = self.root / ".local-update"

    @contextlib.contextmanager
    def locked(self):
        self.storage.mkdir(mode=0o700, exist_ok=True)
        with (self.storage / "update.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                if os.name == "nt":
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                raise UpdateError("另一个更新操作正在进行，请稍后重试。") from exc
            try:
                yield
            finally:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def command(self, *args, cwd=None, check=True, timeout=180):
        try:
            result = subprocess.run(
                [self.git] + list(args), cwd=str(cwd or self.root),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                universal_newlines=True, encoding="utf-8", errors="replace",
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UpdateError("Git 操作失败：{}".format(exc)) from exc
        if check and result.returncode:
            raise UpdateError(result.stdout.strip() or "Git 操作失败。")
        return result

    def clean(self):
        status = self.command("status", "--porcelain", "--untracked-files=normal").stdout
        if status.strip():
            raise UpdateError("本地有未提交的文件，请先保存为提交；更新未应用：\n" + status)
        for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "rebase-apply"):
            path = self.command("rev-parse", "--git-path", marker).stdout.strip()
            if (self.root / path).exists():
                raise UpdateError("仓库存在未完成的合并或变基，请先处理。")
        if self.command("symbolic-ref", "-q", "HEAD", check=False).returncode:
            raise UpdateError("当前没有本地分支，请先切换到保存改造的分支。")

    def fetch(self, repo, branch, proxy=None, ssl_verify=True):
        self.command("check-ref-format", "refs/heads/" + branch)
        if repo.startswith("-"):
            raise UpdateError("无效的上游仓库地址。")
        ref = "refs/remotes/origin/" + branch
        self.command(
            "-c", "http.proxy=" + (proxy or ""),
            "-c", "http.sslVerify=" + str(bool(ssl_verify)).lower(),
            "fetch", "--no-tags", repo, "+refs/heads/{}:{}".format(branch, ref),
        )
        return self.command("rev-parse", "--verify", ref + "^{commit}").stdout.strip()

    def has_update(self, repo, branch, proxy=None, ssl_verify=True):
        with self.locked():
            target = self.fetch(repo, branch, proxy, ssl_verify)
            latest = self.storage / "latest.json"
            if latest.exists():
                previous = json.loads(latest.read_text(encoding="utf-8"))
                if previous.get("status") == "applying":
                    raise UpdateError("上次更新在应用阶段中断，请先检查 .local-update/latest.json 中的恢复记录。")
                if (previous.get("status") == "failed" and previous.get("upstream") == target
                        and previous.get("before") == self.command("rev-parse", "HEAD").stdout.strip()):
                    raise UpdateError(previous["error"])
            result = self.command("merge-base", "--is-ancestor", target, "HEAD", check=False)
            if result.returncode not in (0, 1):
                raise UpdateError(result.stdout.strip() or "无法比较上游版本。")
            return result.returncode == 1

    def record(self, folder, data):
        for path in (folder / "result.json", self.storage / "latest.json"):
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(temporary), str(path))

    def pyproject_runtime_config(self, revision, name):
        try:
            import tomllib
        except ImportError:
            try:
                import tomli as tomllib
            except ImportError:
                # The Python 3.7 runtime already ships this parser with pip.
                from pip._vendor import tomli as tomllib

        if not self.command("ls-tree", "--name-only", revision, "--", name).stdout:
            return {}
        content = self.command("show", "{}:{}".format(revision, name)).stdout
        try:
            config = tomllib.loads(content)
        except ValueError as exc:
            raise UpdateError("TOML 检查失败：{}：{}".format(name, exc)) from exc
        tools = config.get("tool")
        if isinstance(tools, dict) and "pytest" in tools:
            del tools["pytest"]
            if not tools:
                del config["tool"]
        return config

    def validate(self, candidate, old, new):
        files = self.command("diff", "--name-only", "-z", "--no-renames", old, new).stdout.split("\0")
        dependencies = []
        for name in filter(None, files):
            path = candidate / name
            base = path.name.lower()
            if (("requirements" in base and base.endswith((".txt", ".in")))
                    or base in ("setup.py", "setup.cfg", "pipfile",
                                "pipfile.lock", "poetry.lock", "uv.lock")):
                dependencies.append(name)
            elif base == "pyproject.toml":
                if self.pyproject_runtime_config(old, name) != self.pyproject_runtime_config(new, name):
                    dependencies.append(name)
            if path.is_file() and path.suffix == ".py":
                try:
                    compile(path.read_bytes(), name, "exec")
                except (SyntaxError, ValueError) as exc:
                    raise UpdateError("Python 语法检查失败：{}：{}".format(name, exc)) from exc
            if path.is_file() and path.suffix == ".json":
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except ValueError as exc:
                    raise UpdateError("JSON 检查失败：{}：{}".format(name, exc)) from exc
        if dependencies:
            raise UpdateError("本次更新改变了依赖文件，需要先验证/重建运行环境；当前版本保留：\n"
                              + "\n".join(dependencies))
        if self.validator:
            self.validator(candidate)

    def update(self, repo, branch, proxy=None, ssl_verify=True):
        with self.locked():
            latest = self.storage / "latest.json"
            if latest.exists() and json.loads(latest.read_text(encoding="utf-8")).get("status") == "applying":
                raise UpdateError("上次更新在应用阶段中断，请先检查 .local-update/latest.json 中的恢复记录。")
            self.clean()
            old = self.command("rev-parse", "HEAD").stdout.strip()
            target = self.fetch(repo, branch, proxy, ssl_verify)
            result = self.command("merge-base", "--is-ancestor", target, old, check=False)
            if result.returncode == 0:
                self.logger.info("上游更新已经合入，本地改造已保留。")
                return old
            if result.returncode != 1:
                raise UpdateError(result.stdout.strip() or "无法比较上游版本。")
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
            folder = self.storage / stamp
            folder.mkdir(mode=0o700)
            backup = "refs/local-updater/backups/" + stamp
            self.command("update-ref", backup, old)
            data = dict(status="preparing", before=old, upstream=target, backup_ref=backup)
            self.record(folder, data)
            candidate = folder / "candidate"
            added = False
            try:
                config = self.root / "config"
                if config.is_dir():
                    with tarfile.open(str(folder / "config.tar.gz"), "w:gz") as archive:
                        archive.add(str(config), arcname="config")
                self.command("worktree", "add", "--detach", str(candidate), old)
                added = True
                merged = self.command(
                    "-c", "user.name=Alas Local Updater", "-c", "user.email=alas-local@localhost",
                    "-c", "commit.gpgSign=false", "merge", "--no-edit", "--no-ff", target,
                    cwd=candidate, check=False,
                )
                if merged.returncode:
                    conflicts = self.command("diff", "--name-only", "--diff-filter=U", cwd=candidate).stdout
                    (folder / "merge-output.txt").write_text(merged.stdout, encoding="utf-8")
                    (folder / "conflicts.patch").write_text(
                        self.command("diff", "--cc", cwd=candidate).stdout, encoding="utf-8")
                    raise UpdateError("上游合并失败，当前代码保持原版本。冲突文件：\n"
                                      + (conflicts or merged.stdout))
                new = self.command("rev-parse", "HEAD", cwd=candidate).stdout.strip()
                data["candidate"] = new
                self.validate(candidate, old, new)
                # A second check protects edits made while the candidate was being tested.
                self.clean()
                if self.command("rev-parse", "HEAD").stdout.strip() != old:
                    raise UpdateError("验证期间本地版本发生变化，请重新更新。")
                self.record(folder, dict(data, status="applying"))
                # Fast-forward to the tested commit; never discard working files.
                self.command("merge", "--ff-only", new)
                self.record(folder, dict(data, status="success", after=new))
                self.logger.info("上游已合并，本地改造已保留。恢复记录：{}".format(folder))
                return new
            except Exception as exc:
                # Do not hide an interrupted/partial apply behind an automatic rollback.
                current = self.command("rev-parse", "HEAD", check=False).stdout.strip()
                self.record(folder, dict(data, status="failed" if current == old else "applying", error=str(exc)))
                raise
            finally:
                if added:
                    self.command("worktree", "remove", "--force", str(candidate), check=False)
                    self.command("worktree", "prune", check=False)


def validate_alas(candidate, config_source, git="git"):
    """Load the candidate using copied config, without starting game tasks."""
    # Preserve new tracked templates and copy only the user's untracked config.
    tracked = subprocess.check_output(
        [str(git), "ls-files", "-z", "config"], cwd=str(candidate)
    ).decode("utf-8").split("\0")
    tracked = set(tracked)
    config_source = Path(config_source)
    for source in config_source.iterdir():
        if source.is_file() and "config/" + source.name not in tracked and source.suffix in (".json", ".yaml", ".ini"):
            shutil.copy2(str(source), str(candidate / "config" / source.name))
    script = "import alas; from module.webui.app import app; assert app() is not None"
    try:
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=str(candidate),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, encoding="utf-8", errors="replace", timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError("候选版本启动检查失败：{}".format(exc)) from exc
    if result.returncode:
        raise UpdateError("候选版本启动检查失败：\n" + result.stdout[-6000:])
