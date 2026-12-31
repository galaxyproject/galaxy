import os

from galaxy_test.driver.integration_setup import PosixFileSourceSetup
from .framework import (
    managed_history,
    selenium_test,
    SeleniumIntegrationTestCase,
)


class TestUploadActivityRemoteFiles(PosixFileSourceSetup, SeleniumIntegrationTestCase):
    run_as_admin = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # the test Galaxy has no genome builds of its own, so give the dbkey select one to pick
        builds_file_path = os.path.join(cls._test_driver.mkdtemp(), "builds.txt")
        with open(builds_file_path, "w") as f:
            f.write("?\tunspecified (?)\napiMel3\tHoneybee (Apis mellifera): apiMel3\n")
        config["builds_file_path"] = builds_file_path

    def setup_with_driver(self) -> None:
        super().setup_with_driver()
        self.admin_login()

    def setUp(self):
        super().setUp()
        self._write_file_fixtures()

    @selenium_test
    @managed_history
    def test_upload_from_remote_file_source(self):
        self.upload_context("remote-files").stage_remote_file("Posix", "a").start()

        self.history_panel_wait_for_hid_ok(1)

    @selenium_test
    @managed_history
    def test_upload_from_remote_file_source_folder(self) -> None:
        item = self.upload_context("remote-files").stage_remote_file("Posix", "b", path="subdir1")
        self.screenshot("upload_remote_files_subfolder_staged")
        item.start()

        self.history_panel_wait_for_hid_ok(1)
        assert self.dataset_populator.get_history_dataset_content(self.current_history_id(), hid=1) == "b\n"

    @selenium_test
    @managed_history
    def test_upload_from_remote_file_source_with_metadata(self) -> None:
        with open(os.path.join(self.root_dir, "genes"), "w") as f:
            f.write("gene start end\nORF1ab 266 21555\n")
        item = self.upload_context("remote-files").stage_remote_file(
            "Posix", "genes", {"name": "renamed", "extension": "tabular", "dbkey": "apiMel3", "space_to_tab": True}
        )
        self.upload_screenshot_when_startable("upload_remote_files_metadata_staged")
        item.start()

        self.history_panel_wait_for_hid_ok(1)
        history_id = self.current_history_id()
        hda = self.dataset_populator.get_history_dataset_details(history_id, hid=1)
        assert (hda["name"], hda["extension"], hda["genome_build"]) == ("renamed", "tabular", "apiMel3"), hda
        content = self.dataset_populator.get_history_dataset_content(history_id, hid=1)
        assert content == "gene\tstart\tend\nORF1ab\t266\t21555\n"

    @selenium_test
    @managed_history
    def test_upload_from_remote_file_source_deferred(self) -> None:
        uploader = self.upload_context("remote-files")
        uploader.stage_remote_file("Posix", "a", {"deferred": True})
        self.upload_screenshot_when_startable("upload_remote_files_deferred_staged")
        assert uploader.start_and_wait_for_uploaded_hids() == [1]

        hda = self.dataset_populator.get_history_dataset_details(self.current_history_id(), hid=1)
        assert hda["state"] == "deferred", hda
        # a deferred dataset is never fetched, so its source is all that says which file was picked
        assert [source["source_uri"] for source in hda["sources"]] == ["gxfiles://posix_test/a"], hda

    @selenium_test
    def test_long_remote_file_name_stays_in_its_column(self) -> None:
        long_name = "m84091_230808_224522_s2.hifi_reads.bc2001.default_long_unbroken_run_name" * 2
        with open(os.path.join(self.root_dir, long_name), "w") as f:
            f.write("long\n")
        self.upload_context("remote-files").open_remote_folder("Posix")
        label = self.components.upload_activity.remote_files_browser_label(label=long_name).wait_for_visible()
        self.assert_label_within_its_column(label, "file name")
        self.screenshot("upload_remote_files_long_name_wrapped")
