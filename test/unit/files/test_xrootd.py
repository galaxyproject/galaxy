"""The XRootD file source against a fake fsspec-xrootd, so CI needs neither the package nor a server."""

from types import SimpleNamespace

import pytest

from galaxy.exceptions import (
    AuthenticationRequired,
    MessageException,
)
from galaxy.files.sources import xrootd
from ._util import configured_file_sources

OK = SimpleNamespace(ok=True, errno=0, message="[SUCCESS]")
NOT_FOUND = SimpleNamespace(ok=False, errno=3011, message="[ERROR] No such file or directory\n")
DENIED = SimpleNamespace(ok=False, errno=3010, message="[ERROR] Permission denied\n")
UNREACHABLE = SimpleNamespace(ok=False, errno=0, message="[FATAL] Connection error\n")

STATUSES = {"/data/a": OK, "/data/b": NOT_FOUND, "/data/denied": DENIED, "/data/down": UNREACHABLE}


class FakeXRootDFileSystem:
    def __init__(self, **kwargs):
        self._myclient = SimpleNamespace(stat=lambda path, timeout: (STATUSES[path], None))


@pytest.fixture
def xrootd_source(monkeypatch):
    monkeypatch.setattr(xrootd, "XRootDFileSystem", FakeXRootDFileSystem)
    monkeypatch.setattr(xrootd.XRootDFilesSource, "required_module", FakeXRootDFileSystem)
    file_sources = configured_file_sources([{"type": "xrootd", "id": "test1", "hostid": "localhost", "root": "/data"}])
    return file_sources.get_file_source_path("xrootd://test1").file_source


@pytest.mark.parametrize("path,expected", [("/a", True), ("/b", False)])
def test_exists(xrootd_source, path, expected):
    assert xrootd_source.exists(path) is expected


@pytest.mark.parametrize(
    "path,error,reason",
    [("/denied", AuthenticationRequired, "Permission denied"), ("/down", MessageException, "Connection error")],
)
def test_a_failed_lookup_is_not_a_missing_file(xrootd_source, path, error, reason):
    with pytest.raises(error, match=reason):
        xrootd_source.exists(path)
