import os
import socket

import pytest
import responses

from galaxy.exceptions import (
    AuthenticationRequired,
    MessageException,
    RequestParameterInvalidException,
)
from galaxy.files.sources.onedrive import PathNotFoundInOneDrive
from ._util import (
    assert_simple_file_realize,
    configured_file_sources,
)

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
FILE_SOURCES_CONF = os.path.join(SCRIPT_DIRECTORY, "onedrive_file_sources_conf.yml")

skip_if_no_onedrive_access_token = pytest.mark.skipif(
    not os.environ.get("GALAXY_TEST_ONEDRIVE_ACCESS_TOKEN"),
    reason="GALAXY_TEST_ONEDRIVE_ACCESS_TOKEN not set",
)


@skip_if_no_onedrive_access_token
def test_file_source():
    assert_simple_file_realize(FILE_SOURCES_CONF)


def _file_source():
    file_sources = configured_file_sources([{"type": "onedrive", "id": "test1", "access_token": "token"}])
    return file_sources.get_file_source_path("gxfiles://test1").file_source


def _exists_when_graph_answers(status: int) -> bool:
    file_source = _file_source()
    with responses.RequestsMock() as rsps:
        url = "https://graph.microsoft.com/v1.0/me/drive/special/approot:/dir1/a%20b"
        rsps.add(responses.GET, url, json={}, status=status)
        return file_source.exists("/dir1/a b")


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize("status,expected", [(200, True), (404, False)])
def test_exists(status, expected):
    assert _exists_when_graph_answers(status) is expected


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize("status,error", [(401, AuthenticationRequired), (500, MessageException)])
def test_a_failed_lookup_is_not_a_missing_file(status, error):
    with pytest.raises(error):
        _exists_when_graph_answers(status)


def test_an_address_that_cannot_be_checked_is_not_a_missing_file(monkeypatch):
    def getaddrinfo(*args, **kwargs):
        raise socket.gaierror("Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(RequestParameterInvalidException) as exc_info:
        _file_source().exists("/dir1/a b")
    assert not isinstance(exc_info.value, PathNotFoundInOneDrive)
