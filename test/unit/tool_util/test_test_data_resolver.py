import os
import shutil
import subprocess

import pytest

from galaxy.tool_util.verify import test_data
from galaxy.tool_util.verify.test_data import GitDataResolver

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.org",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.org",
}


def _git(*args: str, cwd=None) -> None:
    subprocess.run(["git", "-c", "init.defaultBranch=master", *args], cwd=cwd, env=GIT_ENV, check=True)


def _create_test_data_repository(path: str) -> None:
    """Create a bare repository at ``path`` that holds ``velveth_test1/Sequences`` on master."""
    work = f"{path}-work"
    os.makedirs(os.path.join(work, "velveth_test1"))
    with open(os.path.join(work, "velveth_test1", "Sequences"), "w") as f:
        f.write(">seq\nACGT\n")
    _git("init", "--quiet", work)
    _git("add", ".", cwd=work)
    _git("commit", "--quiet", "-m", "test data", cwd=work)
    _git("clone", "--quiet", "--bare", work, path)


def _resolver(tmp_path, repository: str) -> GitDataResolver:
    environ = {"GALAXY_TEST_DATA_REPO_CACHE": str(tmp_path / "test-data-cache")}
    return GitDataResolver(repository, environ)


def test_clone_is_retried_after_transient_failure(tmp_path, monkeypatch):
    # The remote is unavailable on the first clone attempt and comes back during the backoff.
    repository = str(tmp_path / "galaxy-test-data.git")
    delays: list[float] = []

    def sleep(seconds):
        delays.append(seconds)
        if not os.path.exists(repository):
            _create_test_data_repository(repository)

    monkeypatch.setattr(test_data, "sleep", sleep, raising=False)
    resolver = _resolver(tmp_path, repository)

    assert resolver.exists("velveth_test1/Sequences")
    assert delays == [GitDataResolver.clone_retry_delays[0]]
    with open(resolver.path("velveth_test1/Sequences")) as f:
        assert f.read() == ">seq\nACGT\n"


def test_clone_failing_every_attempt_is_not_retried_on_later_lookups(tmp_path, monkeypatch):
    # The remote never comes back (e.g. working offline): pay the retries once, not on every lookup.
    delays: list[float] = []
    monkeypatch.setattr(test_data, "sleep", delays.append, raising=False)
    resolver = _resolver(tmp_path, str(tmp_path / "missing.git"))

    assert not resolver.exists("velveth_test1/Sequences")
    assert delays == list(GitDataResolver.clone_retry_delays)
    assert not os.path.exists(resolver.file_dir)

    assert not resolver.exists("other_file")
    assert delays == list(GitDataResolver.clone_retry_delays)
