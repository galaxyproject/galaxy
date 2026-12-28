from urllib.parse import urljoin

from galaxy_test.base.decorators import requires_admin
from galaxy_test.base.populators import (
    DatasetPopulator,
    skip_without_tool,
)
from ._framework import ApiTestCase


class TestDataSourceAsyncMessages(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def _async(self, path: str, **params):
        return self._get(urljoin(self.url, f"async/{path}"), data=params, anon=True, allow_redirects=False)

    def _assert_plain_text_message(self, response, message: str):
        self._assert_status_code_is(response, 200)
        assert response.headers["content-type"] == "text/plain; charset=UTF-8"
        assert response.text == message

    def test_unknown_tool_message_is_plain_text(self):
        response = self._async("<b>unknown")
        self._assert_plain_text_message(response, "Tool with id <b>unknown not found")

    @skip_without_tool("test_data_source_async")
    def test_unknown_dataset_message_is_plain_text(self):
        response = self._async("test_data_source_async/2147483647/secret", STATUS="OK", URL="https://example.org/data")
        self._assert_plain_text_message(response, "Data 2147483647 does not exist or has already been deleted")

    @requires_admin
    @skip_without_tool("test_data_source_async")
    def test_finished_dataset_message_is_plain_text(self, history_id):
        dataset = self.dataset_populator.new_dataset(history_id, wait=True)
        # the data source callback takes the unencoded dataset id
        dataset_id = self._get(f"configuration/decode/{dataset['id']}", admin=True).json()["decoded_id"]
        response = self._async(
            f"test_data_source_async/{dataset_id}/secret", STATUS="OK", URL="https://example.org/data"
        )
        self._assert_plain_text_message(
            response, f"Data {dataset_id} has finished processing before job could be completed"
        )
