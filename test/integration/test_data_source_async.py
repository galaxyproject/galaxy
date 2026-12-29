"""Integration tests for asynchronous data source tools and the controller they call back."""

from urllib.parse import urljoin

import pytest
import requests

from galaxy.tool_util.verify.wait import wait_on
from galaxy.util.hash_util import hmac_new
from galaxy_test.driver import integration_util

TOOL_ID = "test_data_source_async"
# a data source that answers in the same request and has no use for the callback
SYNCHRONOUS_TOOL_ID = "test_data_source"
DATA = "data from the data source\n"
TOOL_SECRET = "a configured tool secret"


@pytest.fixture(scope="session")
def httpserver_listen_address():
    # The test driver allows fetching from 127.0.0.0/24, "localhost" may also resolve to ::1.
    return ("127.0.0.1", 0)


class TestDataSourceAsyncIntegration(integration_util.IntegrationTestCase):
    framework_tool_and_types = True

    def _url(self, path: str) -> str:
        return urljoin(self.url, path)

    def _submit(self, session: requests.Session, data_source_url: str, tool_id: str = TOOL_ID) -> requests.Response:
        """Send the data source's parameters to Galaxy, as the user's browser does."""
        session.get(self.url).raise_for_status()
        response = session.get(self._url(f"async/{tool_id}"), params={"URL": data_source_url})
        response.raise_for_status()
        return response

    def _datasets(self, session: requests.Session) -> list[dict]:
        history_id = session.get(self._url("history/current_history_json")).json()["id"]
        return session.get(self._url(f"api/histories/{history_id}/contents"), params={"v": "dev"}).json()

    def _dataset(self, session: requests.Session) -> dict:
        datasets = self._datasets(session)
        assert len(datasets) == 1
        return datasets[0]

    def _wait_for_state(self, session: requests.Session, state: str) -> dict:
        def dataset_in_state():
            dataset = self._dataset(session)
            return dataset if dataset["state"] == state else None

        return wait_on(dataset_in_state, f"dataset to become {state}", timeout=60)

    def _submit_to_data_source(self, session: requests.Session, httpserver) -> str:
        """Submit to a data source that accepts the query and return the URL it is to call back."""
        httpserver.expect_request("/query").respond_with_data("received parameters\nOK")
        self._submit(session, httpserver.url_for("/query"))
        assert self._dataset(session)["state"] == "running"
        query, _ = httpserver.log[-1]
        assert query.path == "/query"
        galaxy_url = query.args["GALAXY_URL"]
        assert f"/async/{TOOL_ID}/{query.args['data_id']}/" in galaxy_url
        return galaxy_url

    def _secret(self, key: str, session: requests.Session) -> str:
        """The secret of the session's dataset, as the controller signs it with ``key``."""
        dataset = self._dataset(session)
        data_id = self._app.security.decode_id(dataset["id"])
        history_id = self._app.security.decode_id(dataset["history_id"])
        return hmac_new(key, f"{data_id}:{history_id}")

    def test_round_trip(self, httpserver):
        httpserver.expect_request("/data.txt").respond_with_data(DATA)
        session = requests.Session()
        galaxy_url = self._submit_to_data_source(session, httpserver)

        # The data source calls back without the user's session once the data is ready.
        callback = requests.get(galaxy_url, params={"STATUS": "OK", "URL": httpserver.url_for("/data.txt")})
        callback.raise_for_status()
        assert callback.text.endswith("OK")
        dataset = self._wait_for_state(session, "ok")
        content = session.get(self._url(f"api/datasets/{dataset['id']}/display"))
        assert content.text == DATA

        # The data source can no longer change the finished dataset.
        data_id = galaxy_url.split("/")[-2]
        late_callback = requests.get(galaxy_url, params={"STATUS": "OK", "URL": httpserver.url_for("/data.txt")})
        assert late_callback.headers["content-type"].startswith("text/plain")
        assert late_callback.text == f"Data {data_id} has finished processing before job could be completed"

    def test_callback_reports_an_error(self, httpserver):
        session = requests.Session()
        galaxy_url = self._submit_to_data_source(session, httpserver)
        data_id = galaxy_url.split("/")[-2]

        callback = requests.get(galaxy_url, params={"STATUS": "query failed", "URL": httpserver.url_for("/data.txt")})
        assert callback.text == f"Data {data_id} with status query failed received. OK"
        dataset = self._dataset(session)
        assert dataset["state"] == "error"
        details = session.get(self._url(f"api/datasets/{dataset['id']}")).json()
        assert details["misc_info"] == "Error -> query failed"

    def test_callback_needs_the_secret_of_the_dataset(self, httpserver):
        session = requests.Session()
        galaxy_url = self._submit_to_data_source(session, httpserver)
        without_secret = galaxy_url.rsplit("/", 1)[0]
        data_id = without_secret.split("/")[-1]

        for callback_url in (without_secret, f"{without_secret}/not-the-secret"):
            for status in ("query failed", "OK"):
                callback = requests.get(callback_url, params={"STATUS": status, "URL": httpserver.url_for("/data.txt")})
                assert callback.text == f"You do not have permission to alter data {data_id}."
                assert self._dataset(session)["state"] == "running"

    def test_callback_signed_with_an_empty_key_is_refused(self, httpserver):
        session = requests.Session()
        galaxy_url = self._submit_to_data_source(session, httpserver)
        without_secret = galaxy_url.rsplit("/", 1)[0]
        data_id = without_secret.split("/")[-1]

        callback = requests.get(
            f"{without_secret}/{self._secret('', session)}",
            params={"STATUS": "query failed", "URL": httpserver.url_for("/data.txt")},
        )
        assert callback.text == f"You do not have permission to alter data {data_id}."
        assert self._dataset(session)["state"] == "running"

    def test_callback_for_another_tool_is_refused(self, httpserver):
        session = requests.Session()
        galaxy_url = self._submit_to_data_source(session, httpserver)
        data_id = galaxy_url.split("/")[-2]
        callback_url = galaxy_url.replace(f"/async/{TOOL_ID}/", f"/async/{SYNCHRONOUS_TOOL_ID}/")
        assert callback_url != galaxy_url

        for status in ("query failed", "OK"):
            callback = requests.get(callback_url, params={"STATUS": status, "URL": httpserver.url_for("/data.txt")})
            assert callback.text == f"You do not have permission to alter data {data_id}."
            assert self._dataset(session)["state"] == "running"

    def test_submission_for_another_tool_is_refused(self, httpserver):
        httpserver.expect_request("/query").respond_with_data("received parameters\nOK")
        session = requests.Session()
        response = self._submit(session, httpserver.url_for("/query"), tool_id=SYNCHRONOUS_TOOL_ID)
        assert response.headers["content-type"].startswith("text/plain")
        assert response.text == f"Tool with id {SYNCHRONOUS_TOOL_ID} not found"
        assert not httpserver.log
        assert not self._datasets(session)


class TestDataSourceAsyncToolSecretIntegration(TestDataSourceAsyncIntegration):
    """The same data source exchanges on an instance that sets ``tool_secret``."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["tool_secret"] = TOOL_SECRET

    def test_secret_is_signed_with_tool_secret(self, httpserver):
        session = requests.Session()
        galaxy_url = self._submit_to_data_source(session, httpserver)
        assert galaxy_url.rsplit("/", 1)[1] == self._secret(TOOL_SECRET, session)
