import os

import pytest

from galaxy.exceptions import (
    AuthenticationRequired,
    MessageException,
)
from ._util import (
    assert_simple_file_realize,
    configured_file_sources,
    list_root,
    user_context_fixture,
)

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
FILE_SOURCES_CONF = os.path.join(SCRIPT_DIRECTORY, "dropbox_file_sources_conf.yml")

skip_if_no_dropbox_access_token = pytest.mark.skipif(
    not os.environ.get("GALAXY_TEST_DROPBOX_ACCESS_TOKEN"), reason="GALAXY_TEST_DROPBOX_ACCESS_TOKEN not set"
)


@skip_if_no_dropbox_access_token
def test_file_source():
    assert_simple_file_realize(FILE_SOURCES_CONF, recursive=True)


def test_no_access_token_says_so(monkeypatch):
    pytest.importorskip("dropboxdrivefs")
    monkeypatch.delenv("GALAXY_TEST_DROPBOX_ACCESS_TOKEN", raising=False)
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    with pytest.raises(AuthenticationRequired, match="No Dropbox access token is set"):
        list_root(file_sources, "gxfiles://test1", recursive=False, user_context=user_context_fixture())


@pytest.fixture
def dropbox_source():
    pytest.importorskip("dropboxdrivefs")
    file_sources = configured_file_sources([{"type": "dropbox", "id": "test1", "access_token": "token"}])
    return file_sources.get_file_source_path("gxfiles://test1").file_source


def _answer_metadata(monkeypatch, answer):
    from dropbox import Dropbox

    def files_get_metadata(self, path):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(Dropbox, "files_get_metadata", files_get_metadata)


def _lookup_error(reason):
    from dropbox.exceptions import ApiError
    from dropbox.files import GetMetadataError

    return ApiError("request-id", GetMetadataError.path(reason), None, None)


def test_exists(monkeypatch, dropbox_source):
    from dropbox.files import (
        FolderMetadata,
        LookupError,
    )

    _answer_metadata(monkeypatch, FolderMetadata(name="a", path_display="/a", path_lower="/a"))
    assert dropbox_source.exists("/a") is True
    _answer_metadata(monkeypatch, _lookup_error(LookupError.not_found))
    assert dropbox_source.exists("/a") is False


def test_a_failed_lookup_is_not_a_missing_file(monkeypatch, dropbox_source):
    from dropbox.files import LookupError

    _answer_metadata(monkeypatch, _lookup_error(LookupError.restricted_content))
    with pytest.raises(MessageException, match="Problem checking file source path /a"):
        dropbox_source.exists("/a")


def test_empty_path_segments_are_dropped(dropbox_source):
    assert dropbox_source._to_filesystem_path("/dir1//a", None) == "/dir1/a"
