import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from galaxy.tool_shed.util import hg_util

if TYPE_CHECKING:
    from pathlib import Path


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


def test_walk_repository_skips_only_hg_directory(tmp_path):
    repository = tmp_path / "my.hgrc" / "repo"
    for directory in (".hg", "tools"):
        (repository / directory).mkdir(parents=True)
        (repository / directory / "file").touch()
    (repository / ".hgignore").touch()
    found = [os.path.join(root, name) for root, _, files in hg_util.walk_repository(str(repository)) for name in files]
    assert sorted(found) == [str(repository / ".hgignore"), str(repository / "tools" / "file")]
