"""Exercise real Git repositories; never touch the running Alas checkout."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "local_update", str(Path(__file__).resolve().parents[1] / "deploy/local_update.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
SafeUpdater, UpdateError = module.SafeUpdater, module.UpdateError


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root)] + list(args), stderr=subprocess.STDOUT).decode().strip()


def rmtree_force(path):
    def onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if Path(path).exists():
        shutil.rmtree(str(path), onerror=onerror)


class LocalUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="alas-local-update-test-")
        self.addCleanup(rmtree_force, self.temp_dir)
        self.root = Path(self.temp_dir)
        self.upstream = self.root / "upstream"
        self.upstream.mkdir()
        git(self.upstream, "init")
        git(self.upstream, "config", "user.name", "Test")
        git(self.upstream, "config", "user.email", "test@localhost")
        git(self.upstream, "checkout", "-b", "main")
        (self.upstream / ".gitignore").write_text(".local-update/\nconfig/*.json\n")
        (self.upstream / "main.py").write_text("value = 'old'\n")
        (self.upstream / "requirements.txt").write_text("example==1\n")
        self.commit(self.upstream, "base")
        self.local = self.root / "local"
        git(self.root, "clone", str(self.upstream), str(self.local))
        git(self.local, "config", "user.name", "Test")
        git(self.local, "config", "user.email", "test@localhost")
        (self.local / "custom.py").write_text("custom_feature = True\n")
        self.commit(self.local, "local feature")
        (self.local / "config").mkdir()
        (self.local / "config/alas.json").write_text('{"Event":{"Campaign":{"Name":"T6"}}}')
        self.before = git(self.local, "rev-parse", "HEAD")
        self.updater = SafeUpdater(self.local)

    def commit(self, repo, message):
        git(repo, "add", ".")
        git(repo, "commit", "-m", message)

    def upstream_change(self, file="main.py", text="value = 'new'\n"):
        (self.upstream / file).write_text(text)
        self.commit(self.upstream, "upstream change")

    def update(self):
        return self.updater.update(str(self.upstream), "main")

    def assert_unchanged(self):
        self.assertEqual(git(self.local, "rev-parse", "HEAD"), self.before)
        self.assertEqual(git(self.local, "status", "--porcelain"), "")
        self.assertEqual(json.loads((self.local / "config/alas.json").read_text())["Event"]["Campaign"]["Name"], "T6")

    def test_local_commits_do_not_hide_upstream_updates(self):
        self.assertFalse(self.updater.has_update(str(self.upstream), "main"))
        self.upstream_change()
        self.assertTrue(self.updater.has_update(str(self.upstream), "main"))
        self.assert_unchanged()

    def test_merge_preserves_custom_feature_and_config_and_creates_recovery_point(self):
        self.upstream_change()
        new = self.update()
        self.assertNotEqual(new, self.before)
        self.assertIn("new", (self.local / "main.py").read_text())
        self.assertEqual((self.local / "custom.py").read_text(), "custom_feature = True\n")
        self.assertEqual(git(self.local, "status", "--porcelain"), "")
        record = json.loads((self.local / ".local-update/latest.json").read_text())
        self.assertEqual(record["status"], "success")
        self.assertEqual(git(self.local, "rev-parse", record["backup_ref"]), self.before)
        archive = next((self.local / ".local-update").glob("*/config.tar.gz"))
        with tarfile.open(str(archive)) as backup:
            self.assertIn(b'"T6"', backup.extractfile("config/alas.json").read())
        self.assertFalse(self.updater.has_update(str(self.upstream), "main"))
        self.assertEqual(self.update(), new)
        self.assertEqual(len(git(self.local, "worktree", "list").splitlines()), 1)

    def test_conflict_does_not_modify_live_checkout(self):
        (self.local / "main.py").write_text("value = 'local'\n")
        self.commit(self.local, "custom main")
        self.before = git(self.local, "rev-parse", "HEAD")
        self.upstream_change()
        with self.assertRaisesRegex(UpdateError, "main.py"):
            self.update()
        self.assert_unchanged()
        self.assertIn("local", (self.local / "main.py").read_text())
        self.assertTrue(list((self.local / ".local-update").glob("*/conflicts.patch")))
        self.assertEqual(len(git(self.local, "worktree", "list").splitlines()), 1)

    def test_invalid_python_is_rejected_before_application(self):
        self.upstream_change(text="def broken(\n")
        with self.assertRaisesRegex(UpdateError, "语法"):
            self.update()
        self.assert_unchanged()

    def test_failed_update_remains_visible_until_upstream_or_local_version_changes(self):
        self.upstream_change(text="def broken(\n")
        with self.assertRaises(UpdateError):
            self.update()
        with self.assertRaisesRegex(UpdateError, "语法"):
            self.updater.has_update(str(self.upstream), "main")
        self.upstream_change(text="fixed = True\n")
        self.assertTrue(self.updater.has_update(str(self.upstream), "main"))
        self.update()
        self.assertIn("fixed", (self.local / "main.py").read_text())

    def test_invalid_json_is_rejected(self):
        self.upstream_change("data.json", "{invalid")
        with self.assertRaisesRegex(UpdateError, "JSON"):
            self.update()
        self.assert_unchanged()

    def test_changed_dependencies_require_separate_runtime_validation(self):
        self.upstream_change("requirements.txt", "example==2\n")
        with self.assertRaisesRegex(UpdateError, "依赖"):
            self.update()
        self.assert_unchanged()

    def test_pytest_only_pyproject_is_allowed(self):
        self.upstream_change("pyproject.toml", '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n')
        self.assertNotEqual(self.update(), self.before)
        self.assertTrue((self.local / "pyproject.toml").is_file())

    def test_pyproject_runtime_metadata_is_still_rejected(self):
        self.upstream_change("pyproject.toml", '[project]\nname = "example"\ndependencies = ["example>=2"]\n')
        with self.assertRaisesRegex(UpdateError, "pyproject.toml"):
            self.update()
        self.assert_unchanged()

    def test_dirty_and_untracked_files_are_preserved(self):
        self.upstream_change()
        (self.local / "main.py").write_text("uncommitted = True\n")
        with self.assertRaisesRegex(UpdateError, "未提交"):
            self.update()
        self.assertEqual((self.local / "main.py").read_text(), "uncommitted = True\n")
        git(self.local, "restore", "main.py")
        (self.local / "new-feature.py").write_text("untracked = True\n")
        with self.assertRaisesRegex(UpdateError, "未提交"):
            self.update()
        self.assertTrue((self.local / "new-feature.py").exists())
        self.assertEqual(git(self.local, "rev-parse", "HEAD"), self.before)

    def test_unreachable_remote_leaves_checkout_intact(self):
        with self.assertRaises(UpdateError):
            self.updater.update(str(self.root / "missing"), "main")
        self.assert_unchanged()

    def test_validator_failure_prevents_application(self):
        self.upstream_change()
        def fail(candidate):
            raise UpdateError("startup failed")
        self.updater.validator = fail
        with self.assertRaisesRegex(UpdateError, "startup failed"):
            self.update()
        self.assert_unchanged()

    def test_edits_during_validation_are_not_overwritten(self):
        self.upstream_change()
        def edit(candidate):
            (self.local / "main.py").write_text("edited_while_testing = True\n")
        self.updater.validator = edit
        with self.assertRaisesRegex(UpdateError, "未提交"):
            self.update()
        self.assertIn("edited_while_testing", (self.local / "main.py").read_text())
        self.assertEqual(git(self.local, "rev-parse", "HEAD"), self.before)

    def test_concurrent_update_is_refused(self):
        with self.updater.locked():
            with self.assertRaisesRegex(UpdateError, "另一个"):
                SafeUpdater(self.local).has_update(str(self.upstream), "main")
        self.assert_unchanged()

    def test_interrupted_application_requires_review(self):
        self.updater.storage.mkdir()
        (self.updater.storage / "latest.json").write_text('{"status":"applying"}')
        with self.assertRaisesRegex(UpdateError, "中断"):
            self.update()
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
