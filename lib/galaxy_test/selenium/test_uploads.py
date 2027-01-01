import json
import os
from typing import Any

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from .framework import (
    selenium_test,
    SeleniumTestCase,
    UsesHistoryItemAssertions,
)


class TestUploads(SeleniumTestCase, UsesHistoryItemAssertions):
    @selenium_test
    def test_upload_file(self):
        self.upload_context("local-file").stage_local_file(self.get_filename("1.sam")).start()

        self.history_panel_wait_for_hid_ok(1)
        history_count = len(self.history_contents())
        assert history_count == 1, f"Incorrect number of items in history - expected 1, found {history_count}"

        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_summary_includes(1, "28 lines")

    @selenium_test
    def test_upload_pasted_url_content(self):
        pasted_content = self.test_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/LICENSE.txt",
            file_path="LICENSE.txt",
        )
        self.upload_context("paste-content").stage_paste_content(pasted_content).start()

        self.history_panel_wait_for_hid_ok(1)
        history_count = len(self.history_contents())
        assert history_count == 1, f"Incorrect number of items in history - expected 1, found {history_count}"

    @selenium_test
    def test_upload_composite_dataset_pasted_data(self):
        paste_content = ["a", "b", "c"]
        (
            self.upload_context("composite-file")
            .select_composite("velvet")
            .stage_composite_paste_slot(slot=1, content=paste_content[0])
            .stage_composite_paste_slot(slot=2, content=paste_content[1])
            .stage_composite_paste_slot(slot=3, content=paste_content[2])
            .start()
        )

        self.history_panel_wait_for_hid_ok(1)
        history_count = len(self.history_contents())
        assert history_count == 1, f"Incorrect number of items in history - expected 1, found {history_count}"

        self.history_panel_click_item_title(hid=1, wait=True)
        self.history_panel_item_view_dataset_details(1)
        param_values = self.find_element_by_selector("#tool-parameters td.tool-parameter-value .vjs-tree")
        request_json = param_values.get_attribute("data-request-json")
        assert request_json
        for data in paste_content:
            assert f'"paste_content":"{data}"' in request_json

    @selenium_test
    def test_upload_simplest(self):
        self.upload_context("local-file").stage_local_file(self.get_filename("1.sam")).start()

        self.history_panel_wait_for_hid_ok(1)
        history_contents = self.history_contents()
        history_count = len(history_contents)
        assert history_count == 1, f"Incorrect number of items in history - expected 1, found {history_count}"

        hda = history_contents[0]
        assert hda["name"] == "1.sam", hda
        assert hda["extension"] == "sam", hda

        self.history_panel_click_item_title(hid=1, wait=True)
        self.assert_item_dbkey_displayed_as(1, "?")

    @selenium_test
    def test_upload_files_from_one_selection(self):
        """Several files picked in one file chooser selection each become a dataset."""
        file_names = ["1.bed", "1.fasta"]
        uploader = self.upload_context("local-file")
        uploader.stage_local_files([self.get_filename(f) for f in file_names])
        self.upload_screenshot_when_startable("upload_local_files_one_selection_staged")
        assert uploader.start_and_wait_for_uploaded_hids() == [1, 2]
        hdas = sorted((hda["name"], hda["extension"]) for hda in self.history_contents())
        assert hdas == [("1.bed", "bed"), ("1.fasta", "fasta")], hdas

    @selenium_test
    def test_upload_without_auto_decompress(self):
        """With Auto-decompress turned off in advanced mode, a gzipped file is stored still compressed."""
        path = self.get_filename("4.bed.gz")
        uploader = self.upload_context("local-file").activate_advanced_mode()
        uploader.stage_local_file(path, {"auto_decompress": False})
        self.upload_screenshot_when_startable("upload_local_file_auto_decompress_off")
        assert uploader.start_and_wait_for_uploaded_hids() == [1]
        hda = self.dataset_populator.get_history_dataset_details(self.current_history_id(), hid=1)
        assert hda["file_size"] == os.path.getsize(path), hda["file_size"]
        assert hda["extension"] != "bed", hda["extension"]

    @selenium_test
    def test_upload_deferred(self):
        uploader = self.upload_context("paste-links")
        url = "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed"
        item = uploader.stage_paste_link(url)
        item.set_deferred(True)
        uploader.start()
        hid = 1
        self.history_panel_wait_for_hid_deferred(hid)
        self.history_panel_click_item_title(hid=hid, wait=True)
        self.screenshot("history_panel_dataset_deferred")

    @selenium_test
    def test_upload_list(self):
        self.upload_context("local-file").stage_local_file(self.get_filename("1.tabular")).to_list("Test List").start()

        self.history_panel_wait_for_hid_ok(1)
        self.assert_item_name(1, "Test List")

    @selenium_test
    def test_upload_list_multiple_files_keeps_element_content(self):
        file_names = ["1.tabular", "2.tabular"]
        uploader = self.upload_context("local-file")
        for file_name in file_names:
            uploader.stage_local_file(self.get_filename(file_name))
        uploader.to_list("Test List").start()

        self.history_panel_wait_for_hid_ok(1)
        history_id = self.current_history_id()
        collection = self.dataset_populator.get_history_collection_details(history_id, hid=1)
        elements = collection["elements"]
        # List elements are reversed to match the history panel display order (newest HID first)
        assert [element["element_identifier"] for element in elements] == list(reversed(file_names))
        for element in elements:
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset_id=element["object"]["id"])
            with open(self.get_filename(element["element_identifier"])) as f:
                expected_content = f.read()
            assert (
                content.rstrip() == expected_content.rstrip()
            ), f"Element {element['element_identifier']} has wrong content"

    @selenium_test
    def test_upload_paired_list_in_sorted_order(self):
        uploader = self.upload_context("local-file")
        uploader.stage_local_file(self.get_filename("2.tabular"))
        uploader.stage_local_file(self.get_filename("1.tabular"))
        uploader.sort_by("name")
        assert self.components.upload_activity.row_name_input(row=1).wait_for_value() == "1.tabular"
        uploader.to_paired_list("Test Sorted Pair").start()

        self.history_panel_wait_for_hid_ok(1)
        history_id = self.current_history_id()
        collection = self.dataset_populator.get_history_collection_details(history_id, hid=1)
        pair_elements = collection["elements"][0]["object"]["elements"]
        assert [element["element_identifier"] for element in pair_elements] == ["forward", "reverse"]
        for element, file_name in zip(pair_elements, ["1.tabular", "2.tabular"]):
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset_id=element["object"]["id"])
            with open(self.get_filename(file_name)) as f:
                assert content.rstrip() == f.read().rstrip(), f"{element['element_identifier']} is not {file_name}"

    @selenium_test
    def test_upload_pair(self):
        uploader = self.upload_context("local-file")
        uploader.stage_local_file(self.get_filename("1.tabular"))
        uploader.stage_local_file(self.get_filename("2.tabular"))
        # the collection is the only new history item
        assert uploader.to_paired_list("Test Pair").start_and_wait_for_uploaded_hids() == [1]
        self.assert_item_name(1, "Test Pair")

    @selenium_test
    def test_upload_pair_specify_extension(self):
        uploader = self.upload_context("local-file")
        uploader.stage_local_file(self.get_filename("1.tabular"), {"extension": "txt"})
        uploader.stage_local_file(self.get_filename("2.tabular"), {"extension": "txt"})
        uploader.to_paired_list("Test Pair").start()

        self.history_panel_wait_for_hid_ok(1)
        self.assert_item_name(1, "Test Pair")

    @selenium_test
    def test_upload_paired_list(self):
        uploader = self.upload_context("local-file")
        uploader.stage_local_file(self.get_filename("1.tabular"))
        uploader.stage_local_file(self.get_filename("2.tabular"))
        uploader.to_paired_list("Test Paired List").start()

        self.history_panel_wait_for_hid_ok(1)
        self.assert_item_name(1, "Test Paired List")

    @selenium_test
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_rules_example_1_datasets(self):
        # Test case generated for:
        #   https://www.ebi.ac.uk/ena/data/view/PRJDA60709
        self.home()
        rule_import = self.upload_context("rule")
        self.sleep_for(self.wait_types.UX_RENDER)
        self.screenshot("rules_example_1_1_rules_landing")
        rule_import.creating("datasets").from_source("pasted_table").paste_content(
            """study_accession sample_accession    experiment_accession    fastq_ftp
PRJDA60709  SAMD00016379    DRX000475   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000770/DRR000770.fastq.gz
PRJDA60709  SAMD00016383    DRX000476   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000771/DRR000771.fastq.gz
PRJDA60709  SAMD00016380    DRX000477   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000772/DRR000772.fastq.gz
PRJDA60709  SAMD00016378    DRX000478   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000773/DRR000773.fastq.gz
PRJDA60709  SAMD00016381    DRX000479   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000774/DRR000774.fastq.gz
PRJDA60709  SAMD00016382    DRX000480   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000775/DRR000775.fastq.gz"""
        )
        self.screenshot("rules_example_1_2_paste")
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.screenshot("rules_example_1_3_initial_rules")
        rule_builder.menu_button_filter.wait_for_and_click()
        self.screenshot("rule_builder_filters")
        rule_builder.menu_item_rule_type(rule_type="add-filter-count").wait_for_and_click()
        filter_editor = rule_builder.rule_editor(rule_type="add-filter-count")
        filter_editor_element = filter_editor.wait_for_visible()
        filter_input = filter_editor_element.find_element(By.CSS_SELECTOR, "input[type='number']")
        filter_input.clear()
        filter_input.send_keys("1")
        self.screenshot("rules_example_1_4_filter_header")
        rule_builder.rule_editor_ok.wait_for_and_click()
        self.rule_builder_set_mapping("url", "D")
        self.rule_builder_set_mapping("name", "C", screenshot_name="rules_example_1_5_mapping_edit")
        self.screenshot("rules_example_1_6_mapping_set")
        self.rule_builder_set_extension("fastqsanger.gz")
        self.screenshot("rules_example_1_7_extension_set")
        # rule_builder.main_button_ok.wait_for_and_click()
        # self.history_panel_wait_for_hid_ok(6)
        # self.screenshot("rules_example_1_6_download_complete")

    @selenium_test
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_rules_example_2_list(self):
        self.upload_context("local-file").stage_local_file(self.get_filename("rules/PRJDA60709.tsv")).start()
        self.history_panel_wait_for_hid_ok(1)
        self.upload_context("rule").creating("collections").from_source("dataset_as_table").select_dataset(1)
        self.screenshot("rules_example_2_1_inputs")
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.screenshot("rules_example_2_2_initial_rules")
        # Filter header.
        self.rule_builder_filter_count(1)
        self.rule_builder_set_mapping("url", "D")
        self.rule_builder_set_mapping("list-identifiers", "C")
        self.rule_builder_set_extension("fastqsanger.gz")
        self.screenshot("rules_example_2_3_rules")
        self.rule_builder_set_collection_name("PRJDA60709")
        self.screenshot("rules_example_2_4_name")
        # rule_builder.main_buton_ok.wait_for_and_click()
        # self.history_panel_wait_for_hid_ok(2)
        # self.screenshot("rules_example_2_5_download_complete")

    @selenium_test
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_rules_example_3_list_pairs(self):
        self.upload_context("local-file").stage_local_file(self.get_filename("rules/PRJDB3920.tsv")).start()
        self.history_panel_wait_for_hid_ok(1)
        self.upload_context("rule").creating("collections").from_source("dataset_as_table").select_dataset(1)
        self.screenshot("rules_example_3_1_inputs")
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.screenshot("rules_example_3_2_initial_rules")
        # Filter header.
        self.rule_builder_filter_count(1)
        self.rule_builder_set_mapping("list-identifiers", "C")
        self.rule_builder_set_extension("fastqsanger.gz")
        self.screenshot("rules_example_3_3_old_rules")
        self.rule_builder_add_regex_groups("D", 2, r"(.*);(.*)", screenshot_name="rules_example_3_4_regex")
        self.screenshot("rules_example_3_6_with_regexes")
        # Remove A also?
        self.rule_builder_remove_columns(["D"], screenshot_name="rules_example_3_7_removed_column")
        self.rule_builder_split_columns(["D"], ["E"], screenshot_name="rules_example_3_8_split_columns")
        self.screenshot("rules_example_3_9_columns_are_split")
        self.rule_builder_add_regex_groups(
            "D", 1, r".*_(\d).fastq.gz", screenshot_name="rules_example_3_10_regex_paired"
        )
        self.screenshot("rules_example_3_11_has_paired_id")
        self.rule_builder_swap_columns("D", "E", screenshot_name="rules_example_3_12_swap_columns")
        self.screenshot("rules_example_3_13_swapped_columns")
        self.rule_builder_set_mapping("paired-identifier", "D")
        self.rule_builder_set_mapping("url", "E")
        self.rule_builder_set_collection_name("PRJDB3920")
        self.screenshot("rules_example_3_14_paired_identifier_set")
        source = self.rule_builder_show_and_get_source_as_json()
        expected_rules: list[dict[str, Any]] = [
            {"type": "add_filter_count", "count": 1, "which": "first", "invert": False},
            {
                "type": "add_column_regex",
                "target_column": 3,
                "expression": "(.*);(.*)",
                "allow_unmatched": False,
                "group_count": 2,
                "replacement": None,
            },
            {"type": "remove_columns", "target_columns": [3]},
            {"type": "split_columns", "target_columns_0": [3], "target_columns_1": [4]},
            {
                "type": "add_column_regex",
                "target_column": 3,
                "expression": r".*_(\d).fastq.gz",
                "allow_unmatched": False,
                "group_count": 1,
                "replacement": None,
            },
            {"type": "swap_columns", "target_column_0": 3, "target_column_1": 4},
        ]
        expected_mapping = [("list_identifiers", [2]), ("paired_identifier", [3]), ("url", [4])]
        self.assert_rule_builder_source(source, expected_rules, expected_mapping)

    @selenium_test
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_rules_example_4_accessions(self):
        # http://www.uniprot.org/uniprot/?query=proteome:UP000052092+AND+proteomecomponent:%22Genome%22
        self._setup_uniprot_example()
        self.screenshot("rules_example_4_1_inputs")
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.screenshot("rules_example_4_2_initial_rules")
        self.rule_builder_filter_count(1)
        self.rule_builder_remove_columns(["B", "C", "E", "F", "G"])
        self.rule_builder_set_mapping("info", "B")
        self.screenshot("rules_example_4_3_basic_rules")
        self.rule_builder_sort("A", screenshot_name="rules_example_4_4_sort")

        self.rule_builder_add_regex_replacement(
            "A", ".*", "http://www.uniprot.org/uniprot/\\0.fasta", screenshot_name="rules_example_4_5_url"
        )
        self.screenshot("rules_example_4_6_url_built")
        self.rule_builder_set_mapping("list-identifiers", "A")
        self.rule_builder_set_mapping("url", "C")
        self.rule_builder_set_extension("fasta")
        self.rule_builder_set_collection_name("UP000052092")
        self.screenshot("rules_example_4_7_mapping_extension_and_name")

        source = self.rule_builder_show_and_get_source(screenshot_name="rules_example_4_8_source")
        self.write_screenshot_directory_file("rules_example_4_8_text", source)
        expected_rules: list[dict[str, Any]] = [
            {"type": "add_filter_count", "count": 1, "which": "first", "invert": False},
            {"type": "remove_columns", "target_columns": [1, 2, 4, 5, 6]},
            {"type": "sort", "target_column": 0, "numeric": False},
            {
                "type": "add_column_regex",
                "target_column": 0,
                "expression": ".*",
                "allow_unmatched": False,
                "replacement": "http://www.uniprot.org/uniprot/\\0.fasta",
                "group_count": None,
            },
        ]
        expected_mapping = [("info", [1]), ("list_identifiers", [0]), ("url", [2])]
        self.assert_rule_builder_source(json.loads(source), expected_rules, expected_mapping)

    @selenium_test
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_rules_example_5_matching_collections(self):
        self._setup_uniprot_example()
        self.screenshot("rules_example_5_1_inputs")

        rule_builder = self.components.rule_builder
        rule_builder.view_source.wait_for_and_click()

        content = self._read_rules_test_data_file("uniprot.json")
        self.rule_builder_enter_source_text(content)
        self.screenshot("rules_example_5_2_source")
        rule_builder.main_button_ok.wait_for_and_click()
        rule_builder.view_source.wait_for_visible()
        self.screenshot("rules_example_5_3_initial_rules")
        self.rule_builder_add_value("fasta", screenshot_name="rules_example_5_4_fasta")
        self.rule_builder_add_value("UP000052092 FASTA")
        self.rule_builder_add_regex_replacement(
            "A", ".*", "http://www.uniprot.org/uniprot/\\0.gff", screenshot_name="rules_example_5_5_url"
        )
        self.rule_builder_add_value("gff3")
        self.rule_builder_add_value("UP000052092 GFF3")
        self._scroll_to_end_of_table()
        self.screenshot("rules_example_5_6_presplit")
        self.rule_builder_split_columns(
            ["C", "D", "E"], ["F", "G", "H"], screenshot_name="rules_example_5_7_split_columns"
        )
        self.screenshot("rules_example_5_8_split")
        self.rule_builder_set_mapping("file-type", "D")
        self.rule_builder_set_mapping("collection-name", "E")
        self.screenshot("rules_example_5_9_mapping")

    @selenium_test
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_rules_example_6_nested_lists(self):
        self.home()
        self.upload_context("local-file").stage_local_file(self.get_filename("rules/PRJNA355367.tsv")).start()
        self.history_panel_wait_for_hid_ok(1)
        self.upload_context("rule").creating("collections").from_source("dataset_as_table").select_dataset(1)

        self.screenshot("rules_example_6_1_paste")

        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()

        self.screenshot("rules_example_6_2_rules_landing")

        self.rule_builder_filter_count(1)

        self.rule_builder_set_mapping("url", "J")
        self.rule_builder_set_extension("sra")
        self._scroll_to_end_of_table()
        self.screenshot("rules_example_6_3_end_of_table")
        self.rule_builder_add_regex_groups("L", 1, r"([^\d]+)\d+", screenshot_name="rules_example_6_4_regex")
        self.rule_builder_set_mapping(
            "list-identifiers", ["M", "A"], screenshot_name="rules_example_6_5_multiple_identifiers_edit"
        )
        self._scroll_to_end_of_table()
        self.screenshot("rules_example_6_6_multiple_identifiers")
        self.rule_builder_set_collection_name("PRJNA355367")
        self.screenshot("rules_example_6_7_named")

    @selenium_test
    @pytest.mark.local
    def test_rules_deferred_datasets(self):
        # Test case generated for:
        #   https://www.ebi.ac.uk/ena/data/view/PRJDA60709
        self.home()
        rule_import = self.upload_context("rule")
        self.sleep_for(self.wait_types.UX_RENDER)
        self.screenshot("rules_deferred_datasets_1_rules_landing")
        rule_import.creating("datasets").from_source("pasted_table").paste_content(
            """study_accession sample_accession    experiment_accession    fastq_ftp
PRJDA60709  SAMD00016379    DRX000475   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000770/DRR000770.fastq.gz
PRJDA60709  SAMD00016383    DRX000476   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000771/DRR000771.fastq.gz
PRJDA60709  SAMD00016380    DRX000477   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000772/DRR000772.fastq.gz
PRJDA60709  SAMD00016378    DRX000478   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000773/DRR000773.fastq.gz
PRJDA60709  SAMD00016381    DRX000479   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000774/DRR000774.fastq.gz
PRJDA60709  SAMD00016382    DRX000480   ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000775/DRR000775.fastq.gz"""
        )
        self.screenshot("rules_deferred_datasets_2_paste")
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.screenshot("rules_deferred_datasets_3_initial_rules")
        rule_builder.menu_button_filter.wait_for_and_click()
        self.screenshot("rule_builder_filters")
        rule_builder.menu_item_rule_type(rule_type="add-filter-count").wait_for_and_click()
        filter_editor = rule_builder.rule_editor(rule_type="add-filter-count")
        filter_editor_element = filter_editor.wait_for_visible()
        filter_input = filter_editor_element.find_element(By.CSS_SELECTOR, "input[type='number']")
        filter_input.clear()
        filter_input.send_keys("1")
        self.screenshot("rules_deferred_datasets_4_filter_header")
        rule_builder.rule_editor_ok.wait_for_and_click()
        self.rule_builder_set_mapping("url-deferred", "D")
        self.rule_builder_set_mapping("name", "C", screenshot_name="rules_deferred_datasets_5_mapping_edit")
        self.screenshot("rules_deferred_datasets_6_mapping_set")
        self.rule_builder_set_extension("fastqsanger.gz")
        self.screenshot("rules_deferred_datasets_7_extension_set")
        self.components.file_set_wizard.wizard_submit_button.wait_for_and_click()
        self.history_panel_wait_for_hid_deferred(6)
        self.screenshot("rules_deferred_datasets_8_download_complete")

    @selenium_test
    @pytest.mark.local
    def test_rules_deferred_list(self):
        self.home()
        self.upload_context("local-file").stage_local_file(self.get_filename("rules/PRJNA355367.tsv")).start()
        self.history_panel_wait_for_hid_ok(1)
        self.upload_context("rule").creating("collections").from_source("dataset_as_table").select_dataset(1)

        self.screenshot("rules_deferred_list_1_paste")

        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.screenshot("rules_deferred_list_2_rules_landing")

        self.rule_builder_filter_count(1)

        self.rule_builder_set_mapping("url-deferred", "J")
        self.rule_builder_set_extension("sra")
        self._scroll_to_end_of_table()
        self.screenshot("rules_deferred_list_3_end_of_table")
        self.rule_builder_add_regex_groups("L", 1, r"([^\d]+)\d+", screenshot_name="rules_deferred_list_4_regex")
        self.rule_builder_set_mapping(
            "list-identifiers", ["M", "A"], screenshot_name="rules_deferred_list_5_multiple_identifiers_edit"
        )
        self._scroll_to_end_of_table()
        self.screenshot("rules_deferred_list_6_multiple_identifiers")
        self.rule_builder_set_collection_name("PRJNA355367")
        self.screenshot("rules_deferred_list_7_named")
        self.components.file_set_wizard.wizard_submit_button.wait_for_and_click()
        hid = 2
        self.history_panel_wait_for_hid_state(hid, state="deferred", allowed_force_refreshes=1)
        self.screenshot("rules_deferred_list_7_download_complete")

    def _read_rules_test_data_file(self, name):
        with open(self.test_data_resolver.get_filename(os.path.join("rules", name))) as f:
            return f.read()

    def _scroll_to_end_of_table(self):
        rule_builder = self.components.rule_builder
        table_elem = rule_builder.table.wait_for_visible()
        first_cell = table_elem.find_elements(By.CSS_SELECTOR, ".ag-cell")[0]
        self.move_to_and_click(first_cell)
        self.send_keys_to_page(Keys.ARROW_RIGHT * 15)

    def _setup_uniprot_example(self):
        self.upload_context("local-file").stage_local_file(self.get_filename("rules/uniprot.tsv")).start()
        self.history_panel_wait_for_hid_ok(1)
        self.upload_context("rule").creating("collections").from_source("dataset_as_table").select_dataset(1)

    # @selenium_test
    # def test_rules_example_5_matching_collections(self):
    #    self.rule_builder_add_value("Protein FASTA")
    #     self.rule_builder_add_value("gff")
    #    self.rule_builder_add_value("Protein GFF")
