"""Integration coverage for the new Upload Activity."""

import pytest

from galaxy_test.base.decorators import (
    requires_admin,
    requires_new_history,
    requires_new_library,
)
from galaxy_test.base.populators import LibraryPopulator
from .framework import (
    managed_history,
    selenium_test,
    SeleniumTestCase,
    UsesHistoryItemAssertions,
)


class TestUploadActivity(SeleniumTestCase, UsesHistoryItemAssertions):
    ensure_registered = True

    @selenium_test
    @managed_history
    def test_upload_with_metadata(self):
        """Upload file with custom metadata (name, extension, dbkey)"""
        (
            self.upload_context("local-file")
            .stage_local_file(self.get_filename("1.sam"), {"name": "my_data", "extension": "txt", "dbkey": "hg18"})
            .start()
        )
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_name(1, "my_data")
        self.assert_item_extension(1, "txt")
        self.assert_item_dbkey_displayed_as(1, "hg18")

    @selenium_test
    @managed_history
    def test_paste_content(self):
        """Upload pasted content with metadata"""
        (
            self.upload_context("paste-content")
            .stage_paste_content(
                "this is pasted from upload activity", {"name": "pasted_data", "extension": "txt", "dbkey": "apiMel3"}
            )
            .start()
        )
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_name(1, "pasted_data")
        self.assert_item_extension(1, "txt")
        self.assert_item_dbkey_displayed_as(1, "apiMel3")

    @selenium_test
    @managed_history
    def test_paste_content_converts_to_posix_lines_by_default(self):
        """Pasted content gets a trailing newline because POSIX line conversion is on by default"""
        self.upload_context("paste-content").stage_paste_content("a", {"extension": "txt"}).start()
        self.history_panel_wait_for_hid_ok(1)
        content = self.dataset_populator.get_history_dataset_content(self.current_history_id(), hid=1)
        assert content == "a\n"

    @selenium_test
    @managed_history
    def test_paste_content_without_posix_lines(self):
        """With POSIX line conversion turned off in advanced mode, pasted content is stored as typed"""
        upload = self.upload_context("paste-content").activate_advanced_mode()
        upload.stage_paste_content("a", {"extension": "txt", "to_posix_lines": False})
        self.upload_screenshot_when_startable("upload_activity_paste_content_advanced_options")
        upload.start()
        self.history_panel_wait_for_hid_ok(1)
        content = self.dataset_populator.get_history_dataset_content(self.current_history_id(), hid=1)
        assert content == "a"

    @selenium_test
    @managed_history
    def test_paste_content_spaces_to_tabs(self):
        upload = self.upload_context("paste-content")
        upload.stage_paste_content("gene start end\nORF1ab 266 21555", {"extension": "tabular", "space_to_tab": True})
        self.upload_screenshot_when_startable("upload_activity_paste_content_spaces_to_tabs")
        upload.start()
        self.history_panel_wait_for_hid_ok(1)
        history_id = self.current_history_id()
        content = self.dataset_populator.get_history_dataset_content(history_id, hid=1)
        assert content.splitlines() == ["gene\tstart\tend", "ORF1ab\t266\t21555"]
        assert self.dataset_populator.get_history_dataset_details(history_id, hid=1)["metadata_columns"] == 3

    @selenium_test
    @managed_history
    def test_deferred_upload(self):
        """Upload with deferred status"""
        uploader = self.upload_context("paste-links")
        url = self.dataset_populator.base64_url_for_test_file("1.txt")
        item = uploader.stage_paste_link(url)
        item.set_deferred(True)
        assert uploader.start_and_wait_for_uploaded_hids() == [1]
        self.history_panel_wait_for_hid_deferred(1)

    @selenium_test
    @managed_history
    def test_deferred_list_upload(self):
        """A list with a deferred element is deferred itself"""
        uploader = self.upload_context("paste-links")
        uploader.stage_paste_links(
            [
                (self.dataset_populator.base64_url_for_string("a"), {"deferred": True}),
                (self.dataset_populator.base64_url_for_string("b"), None),
            ]
        )
        assert uploader.to_list("Deferred List").start_and_wait_for_uploaded_hids() == [1]
        self.history_panel_wait_for_hid_deferred(1)
        self.assert_item_name(1, "Deferred List")

    @selenium_test
    @managed_history
    def test_multiple_paste_links(self):
        """Upload from multiple URLs with individual metadata"""
        url1 = self.dataset_populator.base64_url_for_test_file("1.txt")
        url2 = self.dataset_populator.base64_url_for_test_file("2.txt")
        uploaded_hids = (
            self.upload_context("paste-links")
            .stage_paste_links(
                [
                    (url1, {"name": "link1", "extension": "tabular", "dbkey": "apiMel3"}),
                    (url2, {"name": "link2", "deferred": True}),
                ]
            )
            .start_and_wait_for_uploaded_hids()
        )
        assert uploaded_hids == [1, 2]
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_name(1, "link1")
        self.assert_item_extension(1, "tabular")
        self.assert_item_dbkey_displayed_as(1, "apiMel3")

        self.history_panel_wait_for_hid_deferred(2)
        self.history_panel_click_item_title(hid=2, wait=True)
        self.assert_item_name(2, "link2")
        self.assert_item_dbkey_displayed_as(2, "?")

    @selenium_test
    @managed_history
    def test_paste_links_spaces_to_tabs(self):
        """Spaces→Tabs set on one of several pasted links converts that dataset only"""
        converted_url = self.dataset_populator.base64_url_for_string("gene start end\nORF1ab 266 21555\n")
        as_is_url = self.dataset_populator.base64_url_for_string("gene start end\nS 21563 25384\n")
        uploader = self.upload_context("paste-links")
        uploader.stage_paste_links(
            [(converted_url, {"name": "converted", "space_to_tab": True}), (as_is_url, {"name": "as is"})]
        )
        assert uploader.start_and_wait_for_uploaded_hids() == [1, 2]
        history_id = self.current_history_id()
        contents = sorted(
            (hda["name"], self.dataset_populator.get_history_dataset_content(history_id, dataset_id=hda["id"]))
            for hda in self.history_contents(history_id)
        )
        assert contents == [
            ("as is", "gene start end\nS 21563 25384\n"),
            ("converted", "gene\tstart\tend\nORF1ab\t266\t21555\n"),
        ], contents

    @selenium_test
    @managed_history
    def test_paste_links_toggle_all_deferred(self):
        """The Deferred checkbox in the table header defers every staged link"""
        uploader = self.upload_context("paste-links")
        urls = [self.dataset_populator.base64_url_for_string(content) for content in ("a", "b")]
        uploader.stage_paste_links([(url, None) for url in urls])
        uploader.toggle_all_option("deferred")
        for index in (0, 1):
            assert uploader.is_row_option_checked(index, "deferred"), f"row {index + 1} is not deferred"
        self.upload_screenshot_when_startable("upload_activity_paste_links_all_deferred")
        uploader.start()
        for hid in (1, 2):
            self.history_panel_wait_for_hid_deferred(hid)
        assert [hda["state"] for hda in self.history_contents()] == ["deferred", "deferred"]

    @selenium_test
    @managed_history
    def test_composite_file_upload(self):
        """Upload a composite datatype by filling slots with mixed source modes."""
        slot_url = self.dataset_populator.base64_url_for_string("a")
        uploaded_hids = (
            self.upload_context("composite-file")
            .select_composite("velvet")
            .stage_composite_file_slot(slot=1, file_path=self.get_filename("1.txt"))
            .stage_composite_paste_slot(slot=2, content="b")
            .stage_composite_url_slot(slot=3, url=slot_url)
            .start_and_wait_for_uploaded_hids()
        )
        # three filled slots, one dataset
        assert uploaded_hids == [1]
        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_extension(1, "velvet")

    @selenium_test
    @requires_new_history
    def test_uploaded_hids_in_copied_history(self):
        """A copied history keeps its source's hid counter, even without the source's latest item."""
        with self.dataset_populator.test_history(require_new=True, name="source history") as source_history_id:
            self.dataset_populator.new_dataset(source_history_id, content="kept", wait=True)
            latest = self.dataset_populator.new_dataset(source_history_id, content="deleted", wait=True)
            self.dataset_populator.delete_dataset(source_history_id, latest["id"])
            copy_response = self.dataset_populator.copy_history(source_history_id, all_datasets=False)
            copy_response.raise_for_status()
            copied_history_id = copy_response.json()["id"]
            contents = self.dataset_populator.get_history_contents(history_id=copied_history_id)
            assert [item["hid"] for item in contents] == [1]

            self.home()
            self.history_panel_switch_to(copied_history_id)
            self.wait_for_current_history_id(copied_history_id)
            uploader = self.upload_context("paste-content")
            uploader.stage_paste_content("uploaded into the copy", {"name": "after copy"})
            assert uploader.start_and_wait_for_uploaded_hids() == [3]
            self.assert_item_name(3, "after copy")

    @selenium_test
    @requires_new_history
    def test_target_history_change(self):
        """Upload can be redirected to a non-current history via target selector."""
        with self.dataset_populator.test_history(require_new=True, name="target history") as target_history_id:
            with self.dataset_populator.test_history(require_new=True, name="current history") as current_history_id:
                self.home()
                context = self.upload_context("paste-content")
                context.stage_paste_content("upload to another history", {"name": "redirected_upload"})
                context.select_target_history(target_history_id)
                # hids are predicted from the current history, so they are refused for another one
                with pytest.raises(AssertionError, match="current history"):
                    context.start_for_uploaded_hids()
                context.start()

                self.wait_for_history_to_have_hid(target_history_id, 1)
                target_contents = self.dataset_populator.get_history_contents(history_id=target_history_id)
                assert any(item.get("name") == "redirected_upload" for item in target_contents)

                source_contents = self.dataset_populator.get_history_contents(history_id=current_history_id)
                assert len(source_contents) == 0


class TestUploadActivityDataLibrary(SeleniumTestCase, UsesHistoryItemAssertions):
    run_as_admin = True

    def setup_with_driver(self) -> None:
        super().setup_with_driver()
        self.admin_login()

    @selenium_test
    @managed_history
    @requires_admin
    @requires_new_library
    def test_upload_from_data_library(self):
        """Upload Activity can import a selected dataset from a data library."""
        library_name = self._create_and_populate_library()

        item = self.upload_context("data-library").stage_data_library_dataset(library_name, "1.bed")
        self.upload_screenshot_when_startable("upload_activity_data_library_staged")
        item.start()

        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_name(1, "1.bed")

    @selenium_test
    @requires_admin
    @requires_new_library
    def test_upload_from_data_library_as_other_user(self):
        """A non-admin user can import a public library dataset uploaded by someone else."""
        library_name = self._create_and_populate_library()
        self.logout_if_needed()
        self.register()

        self.upload_context("data-library").stage_data_library_dataset(library_name, "1.bed").start()

        self.history_panel_wait_for_hid_ok(1)
        self.assert_item_name(1, "1.bed")
        self.screenshot("upload_activity_data_library_other_user_imported")

    @selenium_test
    @managed_history
    @requires_admin
    @requires_new_library
    def test_upload_list_from_data_library_to_target_history(self):
        """Select-all in a library subfolder builds a list in the picked target history, not the current one."""
        library_name = self._create_and_populate_library(["3.bed"], subfolders={"list folder": ["1.bed", "2.bed"]})
        current_history_id = self.current_history_id()
        # a long unbroken name must not push the target history change link out of view
        self.dataset_populator.rename_history(current_history_id, "library_list_current_" + "x" * 60)
        target_history_id = self.dataset_populator.new_history(name="library list target")
        # reload so the target history selector sees the new history
        self.home()

        context = self.upload_context("data-library")
        context.stage_data_library_datasets(
            library_name, ["1.bed", "2.bed"], folder_label="list folder", select_all=True
        )
        context.to_list("library list")
        self._assert_target_history_change_link_in_banner()
        context.select_target_history(target_history_id)
        # focus returns to the change link when the selector closes; that must not pop its tooltip
        self.components._.tooltip_balloon_with_text(text="Change target history for this upload").assert_absent()
        # collection config is applied by start(), so this shows the staged items and target history
        self.upload_screenshot_when_startable("upload_activity_data_library_target_history_staged")
        context.start()

        self._wait_on(
            lambda: any(
                c["history_content_type"] == "dataset_collection" for c in self.history_contents(target_history_id)
            ),
            "list in target history",
        )
        hdca = self.dataset_populator.get_history_collection_details(target_history_id)
        assert hdca["name"] == "library list"
        assert hdca["collection_type"] == "list"
        assert [e["element_identifier"] for e in hdca["elements"]] == ["1.bed", "2.bed"]
        # the list's own elements are the only datasets imported, all hidden
        datasets = [c for c in self.history_contents(target_history_id) if c["history_content_type"] == "dataset"]
        assert sorted(d["id"] for d in datasets) == sorted(e["object"]["id"] for e in hdca["elements"])
        assert not any(d["visible"] for d in datasets)
        assert self.history_contents(current_history_id) == []

    def _assert_target_history_change_link_in_banner(self):
        upload_activity = self.components.upload_activity
        banner = upload_activity.target_history_banner.wait_for_present()
        link = upload_activity.target_history_change_link.wait_for_present()
        overflow = self.execute_script(
            "return arguments[1].getBoundingClientRect().right - arguments[0].getBoundingClientRect().right;",
            banner,
            link,
        )
        assert overflow <= 0, f"target history change link overflows the banner by {overflow}px"

    @selenium_test
    @requires_admin
    @requires_new_library
    def test_long_data_library_names_stay_in_their_column(self) -> None:
        long_name = "bTaeGut1_pacbio_hifi_reads_m84091_230808_224522_s2_default_long_unbroken_name" * 2
        library_name = self._get_random_name(prefix=f"{long_name}_library_")
        folder_name = f"{long_name}_folder"
        self.libraries_open()
        self.libraries_index_create(library_name)
        self.libraries_open_with_name(library_name)
        self.libraries_folder_create(folder_name)
        self.home()
        self.upload_context("data-library")
        upload = self.components.upload_activity
        library_label = upload.data_library_library_label(label=library_name).wait_for_visible()
        self.assert_label_within_its_column(library_label, "library name")
        self.screenshot("upload_data_library_long_library_name_wrapped")
        upload.data_library_library_label(label=library_name).wait_for_and_click()
        folder_label = upload.data_library_item_label(label=folder_name).wait_for_visible()
        self.assert_label_within_its_column(folder_label, "folder name")
        self.screenshot("upload_data_library_long_name_wrapped")

    def _create_and_populate_library(self, filenames=("1.bed",), subfolders=None):
        library_populator = LibraryPopulator(self.api_interactor_for_logged_in_user())
        library = library_populator.new_library(self._get_random_name(prefix="upload_library"))
        items = self._library_items(filenames)
        for folder_name, folder_filenames in (subfolders or {}).items():
            items.append({"name": folder_name, "elements": self._library_items(folder_filenames)})
        library_populator.fetch_to_folder(library["root_folder_id"], items)
        # library uploads are restricted to the uploader's private role
        for entry in library_populator.get_library_contents(library["id"]):
            if entry["type"] == "file":
                library_populator.remove_library_dataset_restrictions(entry["id"])
        return library["name"]

    def _library_items(self, filenames):
        items = []
        for filename in filenames:
            with open(self.get_filename(filename)) as f:
                items.append({"src": "pasted", "paste_content": f.read(), "name": filename, "ext": "bed"})
        return items
