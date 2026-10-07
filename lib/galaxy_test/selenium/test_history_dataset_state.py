from galaxy.model.unittest_utils.store_fixtures import (
    deferred_hda_model_store_dict,
    one_hda_model_store_dict,
    TEST_SOURCE_URI,
)
from galaxy.selenium.upload_activity_helpers import UsesUploadActivity
from .framework import (
    managed_history,
    selenium_test,
    SeleniumTestCase,
    UsesHistoryItemAssertions,
)

BUTTON_TOOLTIPS = {
    "display": "View",
    "edit": "Edit attributes",
    "delete": "Delete",
    "download": "Download (",
    "info": "Dataset Details",
}
# Download tooltip ends with the file size.
PARTIAL_TOOLTIP_BUTTONS = {"download"}
EXPECTED_TOOLHELP_TITLE_TEXT = "Tool help for Data Fetch"
TEST_DBKEY_TEXT = "Honeybee (Apis mellifera): apiMel3 (apiMel3)"
FIRST_HID = 1


class TestHistoryDatasetState(SeleniumTestCase, UsesHistoryItemAssertions, UsesUploadActivity):
    ensure_registered = True

    @selenium_test
    @managed_history
    def test_dataset_state(self):
        self._prepare_dataset()
        self.history_panel_item_body_component(FIRST_HID, wait=True)
        self.assert_item_summary_includes(FIRST_HID, "1 sequence")
        self.assert_item_dbkey_displayed_as(FIRST_HID, "?")
        self.assert_item_info_includes(FIRST_HID, "uploaded fasta file")
        self.assert_item_peek_includes(FIRST_HID, ">hg17")
        self.screenshot("history_panel_dataset_before_click_dbkey")
        self._assert_action_buttons(FIRST_HID)
        self._assert_downloadable(FIRST_HID)
        self.history_panel_item_view_dataset_details(FIRST_HID)
        self.screenshot("dataset_details_ok")

    @selenium_test
    @managed_history
    def test_dataset_change_dbkey(self):
        item = self._prepare_dataset()
        self.assert_item_dbkey_displayed_as(FIRST_HID, "?")
        item.dbkey.wait_for_and_click()
        self.components.edit_dataset_attributes.dbkey_dropdown.wait_for_visible()
        self.screenshot("history_panel_edit_dbkey_post_click")
        self.edit_dataset_dbkey(TEST_DBKEY_TEXT)
        self._wait_on(lambda *_: "apiMel3" in item.dbkey.wait_for_text(), "history item dbkey to update")
        self.history_panel_wait_for_hid_ok(FIRST_HID)
        self.assert_item_dbkey_displayed_as(FIRST_HID, "apiMel3")

    @selenium_test
    @managed_history
    def test_dataset_details_tool_logs(self):
        history_id = self.current_history_id()
        run = self.dataset_populator.run_tool("job_properties", {"thebool": True}, history_id)
        hid = next(o["hid"] for o in run["outputs"] if o["output_name"] == "out_file1")
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        self.home()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_view_dataset_details(hid)
        job_details = self.components.job_details
        assert job_details.tool_stdout.wait_for_text() == "The bool is true"
        assert job_details.tool_stderr.wait_for_text() == "The bool is really true"

    @selenium_test
    @managed_history
    def test_dataset_state_discarded(self):
        self.history_panel_create_new()
        history_id = self.current_history_id()
        self.dataset_populator.create_contents_from_store(
            history_id,
            store_dict=one_hda_model_store_dict(include_source=False),
            discarded_data="force",
        )
        # regression after 3/24/2022 - explicit refresh now required.
        self.home()
        self.history_panel_wait_for_hid_state(FIRST_HID, state="discarded", allowed_force_refreshes=1)
        self.history_panel_click_item_title(hid=FIRST_HID, wait=True)
        self.screenshot("history_panel_dataset_discarded")
        self._assert_title_buttons(FIRST_HID, ["display", "delete"])
        # vGTooltip skips aria-disabled buttons, so the "not yet editable" title is never shown
        edit_button = self.history_panel_item_component(hid=FIRST_HID).edit_button.wait_for_visible()
        assert edit_button.get_attribute("aria-disabled") == "true"
        self._assert_action_buttons(FIRST_HID, ["info"])
        self._assert_downloadable(FIRST_HID, is_downloadable=False)

        self.history_panel_item_view_dataset_details(FIRST_HID)
        self.screenshot("dataset_details_discarded")

    @selenium_test
    @managed_history
    def test_dataset_state_deferred(self):
        self.history_panel_create_new()
        history_id = self.current_history_id()
        self.dataset_populator.create_contents_from_store(
            history_id,
            store_dict=deferred_hda_model_store_dict(),
        )
        # regression after 3/24/2022 - explicit refresh now required.
        self.home()
        self.history_panel_wait_for_hid_state(FIRST_HID, state="deferred", allowed_force_refreshes=1)
        self.history_panel_click_item_title(hid=FIRST_HID, wait=True)
        self.screenshot("history_panel_dataset_deferred")
        self._assert_title_buttons(FIRST_HID)
        self._assert_action_buttons(FIRST_HID, ["info"])
        # Next if is a hack for recent changes to beta history...
        # https://github.com/galaxyproject/galaxy/pull/13477/files#r823842897
        self._assert_downloadable(FIRST_HID, is_downloadable=False)

        self.history_panel_item_view_dataset_details(FIRST_HID)
        self.screenshot("dataset_details_deferred")
        details = self.components.dataset_details
        assert details.deferred_source_uri.wait_for_text() == TEST_SOURCE_URI

    def _prepare_dataset(self):
        self.history_panel_create_new()
        self.upload_context("local-file").stage_local_file(self.get_filename("1.fasta")).start()
        self.history_panel_wait_for_hid_ok(FIRST_HID)
        self.assert_item_name(FIRST_HID, "1.fasta")
        self.assert_item_hid_text(FIRST_HID)
        self._assert_title_buttons(FIRST_HID)

        # Expand HDA and wait for details to show up.
        return self.history_panel_click_item_title(hid=FIRST_HID, wait=True)

    def _assert_title_buttons(self, hid, expected_buttons=None):
        if expected_buttons is None:
            expected_buttons = ["display", "edit", "delete"]
        self._assert_buttons(hid, expected_buttons)

    def _assert_action_buttons(self, hid, expected_buttons=None):
        if expected_buttons is None:
            expected_buttons = ["info", "download"]
        self._assert_buttons(hid, expected_buttons)

    def _assert_downloadable(self, hid, is_downloadable=True):
        item = self.history_panel_item_component(hid=hid)
        item.dataset_operations.wait_for_visible()
        item.highlight_button.wait_for_visible()
        if is_downloadable:
            assert item.download_button.is_displayed
        else:
            item.download_button.assert_absent_or_hidden()

    def _assert_buttons(self, hid, expected_buttons):
        item = self.history_panel_item_component(hid=hid)
        for expected_button in expected_buttons:
            button = item[f"{expected_button}_button"].wait_for_visible()
            if expected_button in PARTIAL_TOOLTIP_BUTTONS:
                self.assert_tooltip_text_contains(button, BUTTON_TOOLTIPS[expected_button])
            else:
                self.assert_tooltip_text(button, BUTTON_TOOLTIPS[expected_button])
