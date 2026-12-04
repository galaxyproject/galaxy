import subprocess
from typing import TYPE_CHECKING

import pytest

from tool_shed.util import hg_util

if TYPE_CHECKING:
    from pathlib import Path


def test_init_repository(tmp_path):
    hg_util.init_repository(tmp_path)
    assert (tmp_path / ".hg").exists()


def test_init_repository_fails(tmp_path):
    hg_util.init_repository(tmp_path)
    with pytest.raises(Exception, match="Error initializing repository"):
        test_init_repository(tmp_path)


def _add_file_and_commmit_changeset(tmp_path: "Path"):
    path_to_add = tmp_path / "test.txt"
    path_to_add.write_text("test")
    hg_util.add_changeset(tmp_path, path_to_add)
    hg_util.commit_changeset(tmp_path, path_to_add, "testuser", "testcommit")
    return path_to_add


def test_add_file_and_commmit_changeset(tmp_path):
    hg_util.init_repository(tmp_path)
    _add_file_and_commmit_changeset(tmp_path)


def _add_dir_and_commit_changeset(tmp_path: "Path"):
    dir_to_add = tmp_path / "abc"
    dir_to_add.mkdir()
    (dir_to_add / "test.txt").write_text("bla")
    hg_util.add_changeset(tmp_path, dir_to_add)
    hg_util.commit_changeset(tmp_path, dir_to_add, "testuser", "testcommit")
    return dir_to_add


def test_add_dir_and_commit_changeset(tmp_path):
    hg_util.init_repository(tmp_path)
    _add_dir_and_commit_changeset(tmp_path)


def test_remove_tracked_file(tmp_path):
    hg_util.init_repository(tmp_path)
    path_to_remove = _add_file_and_commmit_changeset(tmp_path)
    hg_util.remove_path(tmp_path, path_to_remove)


def test_remove_untracked_file(tmp_path):
    hg_util.init_repository(tmp_path)
    untracked_path = tmp_path / "untracked.txt"
    untracked_path.write_text("bla")
    hg_util.remove_path(tmp_path, untracked_path)


def test_remove_tracked_dir(tmp_path):
    hg_util.init_repository(tmp_path)
    dir_to_remove = _add_dir_and_commit_changeset(tmp_path)
    hg_util.remove_path(tmp_path, dir_to_remove)


def test_remove_nonexistant_file_fails(tmp_path):
    hg_util.init_repository(tmp_path)
    with pytest.raises(Exception, match="Error removing path"):
        hg_util.remove_path(tmp_path, tmp_path / "some path")


def _repository_with_subrepo(tmp_path: "Path") -> "Path":
    # Plain hg, as a repository on another tool shed could have been made.
    sub = tmp_path / "sub"
    main = tmp_path / "main"
    for repo in (sub, main):
        subprocess.check_call(["hg", "init", str(repo)])
    (sub / "f").write_text("x")
    subprocess.check_call(["hg", "-R", str(sub), "commit", "-A", "-u", "testuser", "-m", "sub"])
    subprocess.check_call(["hg", "clone", "-q", str(sub), str(main / "sub")])
    (main / ".hgsub").write_text("sub = ../sub\n")
    subprocess.check_call(["hg", "-R", str(main), "commit", "-A", "-u", "testuser", "-m", "main"])
    return main


def test_clone_repository_refuses_subrepos(tmp_path):
    main = _repository_with_subrepo(tmp_path)
    cloned, error_message = hg_util.clone_repository(str(main), str(tmp_path / "clone"))
    assert not cloned
    assert error_message and "subrepos not enabled" in error_message


def test_update_repository_refuses_subrepos(tmp_path):
    main = _repository_with_subrepo(tmp_path)
    subprocess.check_call(["hg", "clone", "-q", "-U", str(main), str(tmp_path / "clone")])
    with pytest.raises(Exception, match="subrepos not enabled"):
        hg_util.update_repository(str(tmp_path / "clone"))
