"""Integration tests for the request Galaxy sends to an asynchronous data source."""

from urllib.parse import urljoin

import pytest
import requests
from pytest_httpserver import HTTPServer

from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    PUBLIC_ADDRESS,
)
from galaxy_test.driver import integration_util

TOOL_ID = "test_data_source_async"
REFUSED = "not permitted by server configuration"
ANSWER = "the answer of the data source"


def _local_http_server():
    server = HTTPServer(host=LOCAL_ADDRESS, port=0)
    server.start()
    try:
        yield server
    finally:
        server.clear()
        server.stop()


data_source_server = pytest.fixture(_local_http_server)
other_data_source_server = pytest.fixture(_local_http_server)


def _url_outside_allowlist(server: HTTPServer, path: str) -> str:
    # 0.0.0.0 reaches a server that listens on 127.0.0.1 and is not the address this test allows.
    return f"http://0.0.0.0:{server.port}{path}"


class TestDataSourceAsyncRequestsIntegration(integration_util.IntegrationTestCase):
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["fetch_url_allowlist"] = LOCAL_ADDRESS

    def _url(self, path: str) -> str:
        return urljoin(self.url, path)

    def _submit(self, data_source_url: str) -> dict:
        """Send the parameters of a data source to Galaxy, as the user's browser does; return the new dataset."""
        session = requests.Session()
        session.get(self.url).raise_for_status()
        session.get(self._url(f"async/{TOOL_ID}"), params={"URL": data_source_url}).raise_for_status()
        history_id = session.get(self._url("history/current_history_json")).json()["id"]
        (content,) = session.get(self._url(f"api/histories/{history_id}/contents"), params={"v": "dev"}).json()
        return session.get(self._url(f"api/datasets/{content['id']}")).json()

    def test_allowed_address_is_requested(self, data_source_server: HTTPServer):
        data_source_server.expect_request("/query").respond_with_data("OK")
        dataset = self._submit(data_source_server.url_for("/query"))
        assert dataset["state"] == "running"
        (query, _), *_ = data_source_server.log
        assert f"/async/{TOOL_ID}/" in query.args["GALAXY_URL"]

    def test_address_outside_allowlist_is_not_requested(self, data_source_server: HTTPServer):
        data_source_server.expect_request("/query").respond_with_data(ANSWER)
        dataset = self._submit(_url_outside_allowlist(data_source_server, "/query"))
        assert dataset["state"] == "error"
        assert REFUSED in dataset["misc_info"]
        assert ANSWER not in dataset["misc_info"]
        assert data_source_server.log == []

    def test_redirect_to_allowed_address_is_followed(
        self, data_source_server: HTTPServer, other_data_source_server: HTTPServer
    ):
        data_source_server.expect_request("/moved").respond_with_data(
            "", status=302, headers={"Location": other_data_source_server.url_for("/query")}
        )
        other_data_source_server.expect_request("/query").respond_with_data("OK")
        dataset = self._submit(data_source_server.url_for("/moved"))
        assert dataset["state"] == "running"

    def test_redirect_outside_allowlist_is_not_followed(
        self, data_source_server: HTTPServer, other_data_source_server: HTTPServer
    ):
        data_source_server.expect_request("/moved").respond_with_data(
            "", status=302, headers={"Location": _url_outside_allowlist(other_data_source_server, "/query")}
        )
        other_data_source_server.expect_request("/query").respond_with_data(ANSWER)
        dataset = self._submit(data_source_server.url_for("/moved"))
        assert dataset["state"] == "error"
        assert REFUSED in dataset["misc_info"]
        assert ANSWER not in dataset["misc_info"]
        assert len(data_source_server.log) == 1
        assert other_data_source_server.log == []

    def test_connection_goes_to_the_address_that_was_checked(self, data_source_server: HTTPServer, fake_dns: FakeDns):
        # the lookups are those of the check of the URL and of the connection
        fake_dns.set("changing.example", [PUBLIC_ADDRESS], ["0.0.0.0"])
        data_source_server.expect_request("/query").respond_with_data(ANSWER)
        dataset = self._submit(f"http://changing.example:{data_source_server.port}/query")
        assert dataset["state"] == "error"
        assert REFUSED in dataset["misc_info"]
        assert data_source_server.log == []
