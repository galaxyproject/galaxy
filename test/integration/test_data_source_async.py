"""Integration tests for asynchronous data source tools and the controller they call back."""

from urllib.parse import urljoin

import pytest
import requests

from galaxy.tool_util.verify.wait import wait_on
from galaxy_test.driver import integration_util

TOOL_ID = "test_data_source_async"
DATA = "data from the data source\n"


@pytest.fixture(scope="session")
def httpserver_listen_address():
    # The test driver allows fetching from 127.0.0.0/24, "localhost" may also resolve to ::1.
    return ("127.0.0.1", 0)


class TestDataSourceAsyncIntegration(integration_util.IntegrationTestCase):
    framework_tool_and_types = True

    def _url(self, path: str) -> str:
        return urljoin(self.url, path)

    def _submit(self, session: requests.Session, data_source_url: str) -> requests.Response:
        """Send the data source's parameters to Galaxy, as the user's browser does."""
        session.get(self.url).raise_for_status()
        response = session.get(self._url(f"async/{TOOL_ID}"), params={"URL": data_source_url})
        response.raise_for_status()
        return response

    def _dataset(self, session: requests.Session) -> dict:
        history_id = session.get(self._url("history/current_history_json")).json()["id"]
        contents = session.get(self._url(f"api/histories/{history_id}/contents"), params={"v": "dev"}).json()
        assert len(contents) == 1
        return contents[0]

    def _wait_for_state(self, session: requests.Session, state: str) -> dict:
        def dataset_in_state():
            dataset = self._dataset(session)
            return dataset if dataset["state"] == state else None

        return wait_on(dataset_in_state, f"dataset to become {state}", timeout=60)

    def test_round_trip(self, httpserver):
        httpserver.expect_request("/query").respond_with_data("received parameters\nOK")
        httpserver.expect_request("/data.txt").respond_with_data(DATA)
        session = requests.Session()

        self._submit(session, httpserver.url_for("/query"))
        assert self._dataset(session)["state"] == "running"
        query, _ = httpserver.log[-1]
        assert query.path == "/query"
        galaxy_url = query.args["GALAXY_URL"]
        assert f"/async/{TOOL_ID}/{query.args['data_id']}/" in galaxy_url

        # The data source calls back without the user's session once the data is ready.
        callback = requests.get(galaxy_url, params={"STATUS": "OK", "URL": httpserver.url_for("/data.txt")})
        callback.raise_for_status()
        assert callback.text.endswith("OK")
        dataset = self._wait_for_state(session, "ok")
        content = session.get(self._url(f"api/datasets/{dataset['id']}/display"))
        assert content.text == DATA
