from deploy.config import DeployConfig, ExecutionError
from deploy.git_over_cdn.client import GitOverCdnClient
from deploy.local_update import SafeUpdater, UpdateError, validate_alas
from deploy.logger import logger
from deploy.utils import *


class GitManager(DeployConfig):
    @cached_property
    def git(self):
        exe = self.filepath('GitExecutable')
        if os.path.exists(exe):
            return exe

        logger.warning(f'GitExecutable: {exe} does not exist, use `git` instead')
        return 'git'

    @staticmethod
    def remove(file):
        try:
            os.remove(file)
            logger.info(f'Removed file: {file}')
        except FileNotFoundError:
            logger.info(f'File not found: {file}')

    def git_repository_init(
            self, repo, source='origin', branch='master', proxy='', ssl_verify=True
    ):
        if source != 'origin':
            raise ExecutionError('Safe updater only supports the origin upstream')
        try:
            return self.safe_updater().update(repo, branch, proxy, ssl_verify)
        except UpdateError as exc:
            logger.error(str(exc))
            raise ExecutionError(str(exc)) from exc

    def safe_updater(self):
        return SafeUpdater(
            self.root_filepath, git=self.git, logger=logger,
            validator=lambda candidate: validate_alas(
                candidate, os.path.join(self.root_filepath, 'config'), git=self.git
            ),
        )

    @property
    def goc_client(self):
        client = GitOverCdnClient(
            url=[
                'https://1818706573.cdn.123clouddisk.com/1818706573/pack/LmeSzinc_AzurLaneAutoScript_master',
                'https://vip.123pan.cn/1818706573/pack/LmeSzinc_AzurLaneAutoScript_master',
                'https://alas-goc-1254325529.cos.ap-shanghai.myqcloud.com/LmeSzinc_AzurLaneAutoScript_master',
            ],
            folder=self.root_filepath,
            source='origin',
            branch='master',
            git=self.git,
        )
        client.logger = logger
        return client

    def git_install(self):
        logger.hr('Update Alas', 0)

        if not self.AutoUpdate:
            logger.info('AutoUpdate is disabled, skip')
            return

        # CDN's reset-based installer bypasses local merge protection.
        # All updates in this deployment use the same isolated Git merge.
        self.git_repository_init(
            repo=self.Repository,
            source='origin',
            branch=self.Branch,
            proxy=self.GitProxy,
            ssl_verify=self.SSLVerify,
        )


if __name__ == '__main__':
    self = GitManager()
    self.goc_client.get_status()
