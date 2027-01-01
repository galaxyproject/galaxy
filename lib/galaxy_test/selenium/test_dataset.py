from galaxy.selenium.axe_results import FORMS_VIOLATIONS
from .framework import (
    managed_history,
    selenium_test,
    SeleniumTestCase,
)

TEST_ANNOTATION = "my cool annotation"
TEST_INFO = "my cool info"


class TestDataset(SeleniumTestCase):
    ensure_registered = True

    def _upload_single_file(self, test_path, ext=None):
        before_latest_history_item = self.latest_history_entry()
        uploader = self.upload_context("local-file")
        item = uploader.stage_local_file(test_path)
        if ext is not None:
            item.set_extension(ext)
        uploader.start_and_wait_for_uploaded_hids()
        after_latest_history_item = self.latest_history_entry()
        assert after_latest_history_item
        if before_latest_history_item is not None:
            assert before_latest_history_item.id != after_latest_history_item.id
        return after_latest_history_item

    def _click_and_assert_success_alert(self, button):
        """Click a dataset edit view ``button`` and assert its alert reports success."""
        button.wait_for_and_click()
        self._assert_success_alert()

    def _assert_success_alert(self) -> str:
        """Assert the dataset edit view alert reports success and return its text."""
        alert = self.components.edit_dataset_attributes.alert
        text = alert.wait_for_text()
        assert alert.has_class("alert-success"), text
        return text

    @selenium_test
    @managed_history
    def test_history_dataset_display_text(self):
        original_name = "1.txt"

        history_entry = self._upload_single_file(self.get_filename(original_name))
        hid = history_entry.hid
        self.wait_for_history()
        self.history_panel_wait_for_hid_ok(hid)
        self.display_dataset(hid=hid)

        dataset_display = self.components.dataset_display.container
        dataset_display.wait_for_visible()

        with self.in_frame():
            text = self.components.dataset_display.content.wait_for_text()
            assert "chr1    4225    19670" in text

    @selenium_test
    @managed_history
    def test_history_dataset_display_tabular_loads_chunks_on_scroll(self):
        # About three of the server's 64 KiB display chunks; wide rows keep the table small enough for axe.
        content = "".join(f"{i}\t{'x' * 240}\n" for i in range(800))
        hda = self.dataset_populator.new_dataset(
            self.current_history_id(), content=content, file_type="tabular", wait=True
        )
        self.history_panel_wait_for_hid_ok(hda["hid"])
        self.display_dataset(hid=hda["hid"])

        dataset_display = self.components.dataset_display
        dataset_display.tabular_row(index=1).wait_for_visible()
        rows = dataset_display.tabular_rows.all()
        initial_rows = len(rows)
        assert 0 < initial_rows < 800

        self.scroll_into_view(rows[-1])
        dataset_display.tabular_row(index=initial_rows + 1).wait_for_present()

    @selenium_test
    @managed_history
    def test_history_dataset_copy_link(self):
        hda = self.dataset_populator.new_dataset(self.current_history_id(), content="a\n", wait=True)
        self.home()
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_click_item_title(hid=1, wait=True)
        download_path = f"api/datasets/{hda['id']}/download?to_ext=txt"
        download_button = self.history_panel_item_component(hid=1).download_button
        assert download_button.wait_for_visible().get_attribute("href").endswith(f"/{download_path}")
        assert self.history_panel_item_copy_link(1) == self.build_url(download_path)

    @selenium_test
    @managed_history
    def test_history_dataset_rename(self):
        original_name = "1.txt"
        new_name = "newname.txt"

        history_entry = self._upload_single_file(self.get_filename(original_name))
        hid = history_entry.hid
        self.wait_for_history()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_edit(hid=hid)
        edit_dataset_attributes = self.components.edit_dataset_attributes
        name_component = edit_dataset_attributes.name_input
        assert name_component.wait_for_value() == original_name
        edit_dataset_attributes._.assert_no_axe_violations_with_impact_of_at_least(
            "critical", excludes=FORMS_VIOLATIONS
        )
        name_component.wait_for_and_clear_and_send_keys(new_name)
        self._click_and_assert_success_alert(edit_dataset_attributes.save_button)

        # assert name updated in form and in history panel
        assert name_component.wait_for_value() == new_name

        # the history panel picks up the new name on its next history poll
        item_name = self.history_panel_item_component(hid=hid).name

        def item_has_new_name(driver=None):
            name = item_name.wait_for_text()
            return name if name == new_name else None

        self._wait_on_custom(item_has_new_name, f"history item {hid} to be named [{new_name}]")

    @selenium_test
    @managed_history
    def test_history_dataset_update_annotation_and_info(self):
        history_entry = self._upload_single_file(self.get_filename("1.txt"))
        hid = history_entry.hid
        self.wait_for_history()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_edit(hid=hid)
        edit_dataset_attributes = self.components.edit_dataset_attributes
        annotation_component = edit_dataset_attributes.annotation_input
        annotation_component.wait_for_and_clear_and_send_keys(TEST_ANNOTATION)

        info_component = edit_dataset_attributes.info_input
        info_component.wait_for_and_clear_and_send_keys(TEST_INFO)

        self._click_and_assert_success_alert(edit_dataset_attributes.save_button)

        # reopen and check that attributes are updated
        self.home()
        self.history_panel_item_edit(hid=hid)

        assert annotation_component.wait_for_value() == TEST_ANNOTATION
        assert info_component.wait_for_value() == TEST_INFO

    @selenium_test
    @managed_history
    def test_history_dataset_hide_and_unhide_from_edit_view(self):
        history_id = self.current_history_id()
        hda = self.dataset_populator.new_dataset(history_id, content="1\n", wait=True)
        hid = hda["hid"]
        self.home()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_edit(hid=hid)
        edit_form = self.components.edit_dataset_attributes
        assert edit_form.visible_switch.wait_for_visible().is_selected()
        self.screenshot("dataset_edit_visible")

        edit_form.visible_switch.wait_for_and_click()
        self._click_and_assert_success_alert(edit_form.save_button)
        self.history_panel_wait_for_hid_hidden(hid)
        assert not edit_form.visible_switch.wait_for_visible().is_selected()
        assert not self.dataset_populator.get_history_dataset_details(history_id, hid=hid)["visible"]
        self.screenshot("dataset_edit_hidden")

        edit_form.visible_switch.wait_for_and_click()
        self._click_and_assert_success_alert(edit_form.save_button)
        self.history_panel_wait_for_hid_visible(hid)
        assert edit_form.visible_switch.wait_for_visible().is_selected()
        assert self.dataset_populator.get_history_dataset_details(history_id, hid=hid)["visible"]

    @selenium_test
    @managed_history
    def test_history_dataset_auto_detect_datatype(self):
        expected_datatype = "txt"
        provided_datatype = "tabular"
        history_entry = self._upload_single_file(self.get_filename("1.txt"), ext=provided_datatype)
        hid = history_entry.hid
        self.wait_for_history()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_edit(hid=hid)
        edit_dataset_attributes = self.components.edit_dataset_attributes
        datatypes_tab = edit_dataset_attributes.datatypes_tab
        datatype_component = edit_dataset_attributes.datatype_dropdown
        datatypes_tab.wait_for_and_click()
        assert datatype_component.wait_for_text() == provided_datatype

        self._click_and_assert_success_alert(edit_dataset_attributes.auto_detect_datatype_button)

        # reopen and check that datatype is updated
        self.home()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_edit(hid=hid)
        datatypes_tab.wait_for_and_click()

        assert datatype_component.wait_for_text() == expected_datatype

    @selenium_test
    @managed_history
    def test_history_dataset_change_datatype(self):
        history_id = self.current_history_id()
        self.dataset_populator.new_dataset(history_id, content="chr1\t100\t200\tr1\t0\t+\n", file_type="txt", wait=True)
        self.home()
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_item_edit(hid=1)
        edit_dataset_attributes = self.components.edit_dataset_attributes
        # bed must be picked exactly; typing it also lists bedgraph, bigbed, ...
        self.edit_dataset_datatype("bed")
        assert self._assert_success_alert() == "Changed the type to bed."
        self.history_panel_wait_for_hid_ok(1)
        assert self.dataset_populator.get_history_dataset_details(history_id, hid=1)["extension"] == "bed"
        self.screenshot("dataset_edit_change_datatype")

        # reopen and check the Datatypes tab shows the new type
        self.home()
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_item_edit(hid=1)
        edit_dataset_attributes.datatypes_tab.wait_for_and_click()
        assert edit_dataset_attributes.datatype_dropdown.wait_for_text() == "bed"

    @selenium_test
    @managed_history
    def test_history_dataset_convert_datatype(self):
        history_id = self.current_history_id()
        self.dataset_populator.new_dataset(history_id, content="a\tb\n1\t2\n", file_type="tsv", wait=True)
        self.home()
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_item_edit(hid=1)
        self.edit_dataset_convert("csv")
        self._assert_success_alert()
        self.history_panel_wait_for_hid_ok(2)
        assert self.dataset_populator.get_history_dataset_details(history_id, hid=2)["extension"] == "csv"
        assert self.dataset_populator.get_history_dataset_content(history_id, hid=2).splitlines() == ["a,b", "1,2"]
        self.screenshot("dataset_edit_convert_datatype")

    @selenium_test
    @managed_history
    def test_history_dataset_assign_interval_columns(self):
        history_id = self.current_history_id()
        self.dataset_populator.new_dataset(history_id, content="r1\tchr1\t100\t200\n", file_type="interval", wait=True)
        self.home()
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_item_edit(hid=1)
        columns = ("chromCol", "startCol", "endCol", "nameCol")
        before = {name: value for name, _, value in self.edit_dataset_attribute_fields()}
        assert [before[name] for name in columns[:3]] == ["1", "2", "3"]

        assigned = dict(zip(columns, ["2", "3", "4", "1"]))
        for name, value in assigned.items():
            self.form_element_set_value(name, value)
        self.screenshot("dataset_edit_attributes_interval_columns")
        self._click_and_assert_success_alert(self.components.edit_dataset_attributes.save_button)
        details = self.dataset_populator.get_history_dataset_details(history_id, hid=1)
        assert {name: str(details[f"metadata_{name}"]) for name in columns} == assigned

        self.home()
        self.history_panel_item_edit(hid=1)
        after = {name: value for name, _, value in self.edit_dataset_attribute_fields()}
        assert {name: after[name] for name in columns} == assigned

    @selenium_test
    @managed_history
    def test_history_dataset_auto_detect_metadata(self):
        history_id = self.current_history_id()
        hda = self.dataset_populator.new_dataset(
            history_id, content="chr1\t100\t200\tr1\t0\t+\n", file_type="bed", wait=True
        )
        hid = hda["hid"]

        def comment_lines_metadata():
            return self.dataset_populator.get_history_dataset_details(history_id, hid=hid)["metadata_comment_lines"]

        assert comment_lines_metadata() == 0
        self.home()
        self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_item_edit(hid=hid)
        edit_dataset_attributes = self.components.edit_dataset_attributes
        self.form_element_set_value("comment_lines", "3")
        self._click_and_assert_success_alert(edit_dataset_attributes.save_button)
        assert comment_lines_metadata() == 3
        self.screenshot("dataset_edit_attributes_metadata_saved")

        edit_dataset_attributes.auto_detect_metadata_button.wait_for_and_click()
        # the save's success alert is still showing, so wait on Auto-detect's own text
        self._wait_on(
            lambda: edit_dataset_attributes.alert.wait_for_text() == "Auto-detect operation successfully submitted.",
            "auto-detect to be submitted",
        )
        self.history_panel_wait_for_hid_ok(hid)
        self._wait_on(lambda: comment_lines_metadata() == 0, "comment_lines to be re-detected as 0")

        # reopen and check the form shows the re-detected value
        self.home()
        self.history_panel_item_edit(hid=hid)
        assert self.form_element_value("comment_lines") == "0"
        self.screenshot("dataset_edit_attributes_metadata_auto_detected")
