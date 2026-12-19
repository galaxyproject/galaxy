import base64
import hashlib

from galaxy.schema.fetch_data import (
    CreateDataLandingPayload,
    DataLandingRequestState,
)
from .framework import (
    managed_history,
    selenium_test,
    SeleniumTestCase,
)


def _base64_url(content: str) -> str:
    return f"base64://{base64.b64encode(content.encode()).decode()}"


def _request_state(content: str, name: str) -> DataLandingRequestState:
    return DataLandingRequestState(
        targets=[
            {
                "destination": {"type": "hdas"},
                "items": [
                    {
                        "src": "url",
                        "url": _base64_url(content),
                        "name": name,
                        "ext": "txt",
                        "deferred": False,
                    }
                ],
            }
        ],
    )


class TestDataLanding(SeleniumTestCase):
    ensure_registered = True

    @selenium_test
    @managed_history
    def test_edited_fetch_grid_cells_reach_request(self):
        landing = self.dataset_populator.create_data_landing(
            CreateDataLandingPayload(request_state=_request_state("original content\n", "original.txt"), public=True)
        )
        self.go_to_tool_landing(str(landing.uuid))
        data_landing = self.components.data_landing
        for column, text in [("name", "edited.txt"), ("url", _base64_url("edited content\n"))]:
            self.ag_grid_edit_cell(data_landing, column, 2, text, clear=True)
            # The notice appears after the first edit and pushes the grid down; wait for it before the next one.
            data_landing.modified_notice.wait_for_visible()
        self.screenshot("data_landing_fetch_grid_edited")
        self._import_and_assert_dataset("edited.txt", "edited content\n")

    @selenium_test
    @managed_history
    def test_private_landing_claimed_with_client_secret(self):
        landing = self.dataset_populator.create_data_landing(
            CreateDataLandingPayload(
                request_state=_request_state("private content\n", "private.txt"),
                public=False,
                client_secret="foobar",
            )
        )
        self.go_to_tool_landing(str(landing.uuid), public="false", client_secret="foobar")
        self._import_and_assert_dataset("private.txt", "private content\n")

    @selenium_test
    @managed_history
    def test_edited_collection_landing_keeps_its_name_and_checksum(self):
        content = "collection content\n"
        sha256 = hashlib.sha256(content.encode()).hexdigest()
        request_state = DataLandingRequestState(
            targets=[
                {
                    "destination": {"type": "hdca"},
                    "collection_type": "list",
                    "name": "landed list",
                    "elements": [
                        {
                            "src": "url",
                            "url": _base64_url(content),
                            "name": "original.txt",
                            "ext": "txt",
                            "hashes": [{"hash_function": "SHA-256", "hash_value": sha256}],
                        }
                    ],
                }
            ],
        )
        landing = self.dataset_populator.create_data_landing(
            CreateDataLandingPayload(request_state=request_state, public=True)
        )
        self.go_to_tool_landing(str(landing.uuid))
        data_landing = self.components.data_landing
        self.ag_grid_edit_cell(data_landing, "list_identifiers", 2, "renamed.txt", clear=True)
        data_landing.execute.wait_for_and_click()
        data_landing.success.wait_for_visible(wait_type=self.wait_types.JOB_COMPLETION)
        history_id = self.current_history_id()
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        hdca = self.dataset_populator.get_history_collection_details(history_id, hid=1)
        assert hdca["name"] == "landed list", hdca["name"]
        element = hdca["elements"][0]
        assert element["element_identifier"] == "renamed.txt", element
        details = self.dataset_populator.get_history_dataset_details(history_id, content_id=element["object"]["id"])
        hashes = {(h["hash_function"], h["hash_value"]) for h in details["hashes"]}
        assert ("SHA-256", sha256) in hashes, details["hashes"]

    def _import_and_assert_dataset(self, name: str, content: str):
        data_landing = self.components.data_landing
        data_landing.execute.wait_for_and_click()
        data_landing.success.wait_for_visible(wait_type=self.wait_types.JOB_COMPLETION)
        self.history_panel_wait_for_hid_ok(1)
        history_id = self.current_history_id()
        details = self.dataset_populator.get_history_dataset_details(history_id, hid=1)
        assert details["name"] == name, details["name"]
        dataset_content = self.dataset_populator.get_history_dataset_content(history_id, hid=1)
        assert dataset_content == content, dataset_content
