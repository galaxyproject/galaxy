import os

import pytest
import responses

from galaxy.exceptions import (
    AuthenticationRequired,
    MessageException,
)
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


def _exists_when_graph_answers(status: int) -> bool:
    file_sources = configured_file_sources([{"type": "onedrive", "id": "test1", "access_token": "token"}])
    file_source = file_sources.get_file_source_path("gxfiles://test1").file_source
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
