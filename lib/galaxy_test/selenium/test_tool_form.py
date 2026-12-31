import json
from typing import (
    Any,
)

import pytest
from selenium.webdriver.common.by import By

from galaxy.model.unittest_utils.store_fixtures import one_hda_model_store_dict
from galaxy.selenium.navigates_galaxy import retry_call_during_transitions
from galaxy_test.base import rules_test_data
from galaxy_test.base.populators import (
    flakey,
    stage_rules_example,
)
from .framework import (
    managed_history,
    playwright_only,
    retry_assertion_during_transitions,
    selenium_test,
    SeleniumTestCase,
    UsesHistoryItemAssertions,
)

APPLY_RULES_TUTORIAL_DATA_BASE_URL = (
    "https://raw.githubusercontent.com/jmchilton/galaxy/apply_rules_tutorials/test-data/rules"
)


class TestToolForm(SeleniumTestCase, UsesHistoryItemAssertions):
    @selenium_test
    def test_run_tool_verify_contents_by_peek(self):
        self._run_environment_test_tool()

        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_click_item_title(hid=1)
        self.assert_item_peek_includes(1, "42")

    @selenium_test
    def test_run_tool_verify_dataset_details(self):
        self._run_environment_test_tool()
        self.history_panel_wait_for_hid_ok(1)
        self._check_dataset_details_for_inttest_value(1)

    @selenium_test
    def test_verify_dataset_details_tables(self):
        self._run_environment_test_tool()
        self.history_panel_wait_for_hid_ok(1)

        hda = self.latest_history_item()
        self._check_dataset_details_for_inttest_value(1)

        dataset_details_key_value_pairs = self._table_to_key_value_elements("table#dataset-details")
        number_found = name_found = format_found = False
        for key, value in dataset_details_key_value_pairs:
            if "Number" in key.text:
                assert str(hda["hid"]) in value.text
                number_found = True
            if "Name" in key.text:
                assert hda["name"] in value.text
                name_found = True
            if "Format" in key.text:
                assert hda["extension"] in value.text
                format_found = True

        assert number_found
        assert name_found
        assert format_found

        job_outputs = self._table_to_key_value_elements("table#job-outputs")
        assert job_outputs[0][0].text == "environment_variables"
        generic_item = job_outputs[0][1]
        assert "1: environment_variables" in generic_item.text
        generic_item.click()
        self.sleep_for(self.wait_types.UX_RENDER)
        assert generic_item.find_element(By.CSS_SELECTOR, "pre").text == "42\nmoo\nNOTTHREE"
        generic_item.find_element(By.CSS_SELECTOR, "[title='Run Job Again']").click()
        self.components.tool_form.execute.wait_for_visible()

    @selenium_test
    def test_drilldown_tool(self):
        self._open_drilldown_test_tool()
        # click first option in first drilldown component
        self.wait_for_and_click(self.components.tool_form.drilldown_expand)
        self.wait_for_and_click(self.components.tool_form.drilldown_option)
        # click select all in second drilldown component
        self.wait_for_and_click(self.components.tool_form.drilldown_select_all(parameter="dd_recurse"))
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(1)
        # click hid 1 in history panel
        self.history_panel_click_item_title(hid=1)
        # assert that the dataset peek is d = a dd_recurse = a,b,c
        self.assert_item_peek_includes(1, "dd a")
        self.assert_item_peek_includes(1, "dd_recurse aa,aba,abb,ba,bba,bbb")

    @selenium_test
    def test_rename_and_tag_output(self):
        self.home()
        self.tool_open("environment_variables")
        self.tool_set_value("inttest", "42")
        tool_form = self.components.tool_form
        tool_form.outputs_heading.wait_for_and_click()
        tool_form.output_row(output="out_file1").wait_for_visible()

        tool_form.output_rename(output="out_file1").wait_for_and_send_keys("renamed output")
        self.tags_add_from_button(
            tool_form.output_add_tags_button(output="out_file1"),
            tool_form.output_add_tags_input(output="out_file1"),
            ["group:e2e"],
        )
        self.tool_form_execute()

        self.history_panel_wait_for_hid_ok(1)
        hda = self.latest_history_item()
        assert (hda["name"], hda["tags"]) == ("renamed output", ["group:e2e"])

    def _open_drilldown_test_tool(self):
        self.home()
        self.tool_open("drill_down")

    @staticmethod
    def click_menu_item(menu, text):
        for element in menu.find_elements(By.CSS_SELECTOR, "a"):
            if element.text == text:
                return element.click()

    def _table_to_key_value_elements(self, table_selector):
        tool_parameters_table = self.wait_for_selector_visible(table_selector)
        # the table renders its header before its body is populated
        self.wait_for_selector_visible(f"{table_selector} tbody tr")
        tbody_element = tool_parameters_table.find_element(By.CSS_SELECTOR, "tbody")
        trs = tbody_element.find_elements(By.CSS_SELECTOR, "tr")
        assert trs
        key_value_pairs = []
        for tr in trs:
            tds = tr.find_elements(By.CSS_SELECTOR, "td")
            assert tds
            key_value_pairs.append((tds[0], tds[1]))

        return key_value_pairs

    @selenium_test
    def test_tool_form_fill_by_parameter_path(self):
        history_id = self.current_history_id()
        first = self.dataset_populator.new_dataset(history_id, content="first\n", wait=True)
        second = self.dataset_populator.new_dataset(history_id, content="second\n", wait=True)
        self.home()
        self.tool_open("cat1")
        self.tool_form_fill(data={"input1": first["hid"], "queries_0|input2": second["hid"]})
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(3)
        assert self.dataset_populator.get_history_dataset_content(history_id, hid=3) == "first\nsecond\n"

    @selenium_test
    def test_tool_form_fill_maps_over_collection(self):
        history_id = self.current_history_id()
        single = self.dataset_populator.new_dataset(history_id, content="single\n", wait=True)
        hdca = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=["a1\n", "a2\n"], wait=True
        ).json()["output_collections"][0]
        self.home()
        self.tool_open("cat1")
        self.tool_form_fill(data={"input1": hdca["hid"], "queries_0|input2": single["hid"]})
        hint = self.tool_form_wait_for_batch_info("input1", "mapped over")
        assert hint.startswith("The supplied input will be mapped over this tool"), hint
        self.screenshot("tool_form_fill_maps_over_collection")

    @selenium_test
    def test_tool_form_parameters_match_form(self):
        self.home()
        self.tool_open("gx_conditional_select")
        parameters = self.tool_form_parameters("gx_conditional_select")
        test_path = "conditional_parameter|test_parameter"
        shown = [p.path for p in parameters if all(condition == f"{test_path}=a" for condition in p.conditions)]
        assert shown == [test_path, "conditional_parameter|integer_parameter"]
        for path in shown:
            self.components.tool_form.parameter_div(parameter=path).wait_for_visible()

        boolean = next(p for p in parameters if p.conditions == (f"{test_path}=b",))
        # Same depth, so the boolean is tried first, before case b shows it, and must be retried.
        self.tool_form_fill(values={boolean.path: True, test_path: "b"})
        checkbox = self.components.tool_form.parameter_checkbox_input(parameter=boolean.path).wait_for_present()
        assert checkbox.is_selected()

    @selenium_test
    def test_tool_form_fill_adds_repeat_instances_in_conditional(self):
        history_id = self.current_history_id()
        first = self.dataset_populator.new_dataset(history_id, content="first\n", wait=True)
        second = self.dataset_populator.new_dataset(history_id, content="second\n", wait=True)
        self.home()
        self.tool_open("async_conditional_no_default_nested_data")
        # rep_level sits in the select_data conditional and has min="1", so rep_level_0 is already rendered.
        self.tool_form_fill(
            data={
                "select_data|rep_level_0|countsFile": first["hid"],
                "select_data|rep_level_1|countsFile": second["hid"],
            }
        )
        self.components.tool_form.parameter_div(parameter="select_data|rep_level_2|countsFile").assert_absent()
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(3)
        assert self.dataset_populator.get_history_dataset_content(history_id, hid=3) == "first\nsecond\ndone\n"

    @selenium_test
    def test_tool_form_fill_adds_repeat_instances_in_the_conditional_case_it_selects(self):
        history_id = self.current_history_id()
        first = self.dataset_populator.new_dataset(history_id, content="first\n", wait=True)
        second = self.dataset_populator.new_dataset(history_id, content="second\n", wait=True)
        self.home()
        self.tool_open("async_conditional_no_default_nested_data")
        # Leave the case holding rep_level, so its insert button isn't rendered until the fill selects it again.
        self.tool_form_fill(values={"select_data|how": "Group tags"})
        self.components.tool_form.parameter_div(parameter="select_data|rep_level_0|countsFile").wait_for_absent()
        self.tool_form_fill(
            values={"select_data|how": "Datasets per level"},
            data={
                "select_data|rep_level_0|countsFile": first["hid"],
                "select_data|rep_level_1|countsFile": second["hid"],
            },
        )
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(3)
        assert self.dataset_populator.get_history_dataset_content(history_id, hid=3) == "first\nsecond\ndone\n"

    @selenium_test
    def test_tool_form_fill_conditional_named_like_a_repeat_instance(self):
        self.home()
        self.tool_open("conditional_name_digit_suffix")
        self.tool_form_fill(values={"outer|inner_options_1|mode": "By Name", "outer|inner_options_1|label": "lbl"})
        label = self.components.tool_form.parameter_text_input(parameter="outer|inner_options_1|label")
        assert label.wait_for_value() == "lbl"

    @selenium_test
    def test_tool_form_fill_expands_only_collapsed_sections(self):
        history_id = self.current_history_id()
        self.home()
        self.tool_open("section")
        # The int section starts expanded and the float section collapsed; both must end up open.
        self.tool_form_fill(values={"int|inttest": 12456, "float|floattest": 6.789})
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(1)
        assert self.dataset_populator.get_history_dataset_content(history_id, hid=1) == "12456\n6.789\n"

    @selenium_test
    def test_repeat_reordering(self):
        self.home()
        self.tool_open("text_repeat")

        def assert_input_order(inputs: list[str]):
            for index, input in enumerate(inputs):
                parameter_input = self.components.tool_form.parameter_input(parameter=f"the_repeat_{index}|texttest")
                parameter_value = parameter_input.wait_for_value()
                assert parameter_value == input

        self.components.tool_form.repeat_insert.wait_for_and_click()
        self.tool_set_value("the_repeat_0|texttest", "Text A")
        self.components.tool_form.repeat_insert.wait_for_and_click()
        self.tool_set_value("the_repeat_1|texttest", "Text B")
        self.components.tool_form.repeat_insert.wait_for_and_click()
        self.tool_set_value("the_repeat_2|texttest", "Text C")

        assert_input_order(["Text A", "Text B", "Text C"])
        self.components.tool_form.repeat_move_up(parameter="the_repeat_1").wait_for_and_click()
        assert_input_order(["Text B", "Text A", "Text C"])
        self.components.tool_form.repeat_move_up(parameter="the_repeat_2").wait_for_and_click()
        assert_input_order(["Text B", "Text C", "Text A"])
        self.components.tool_form.repeat_move_up(parameter="the_repeat_1").wait_for_and_click()
        assert_input_order(["Text C", "Text B", "Text A"])
        # no longer clickable, don't need to check the no-op here anymore.
        # self.components.tool_form.repeat_move_up(parameter="the_repeat_0").wait_for_and_click()
        # assert_input_order(["Text C", "Text B", "Text A"])

        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(1)

        details = [d.text for d in self._get_dataset_tool_parameters(1)]

        assert details == ["texttest", "Text C", "texttest", "Text B", "texttest", "Text A"]

    @selenium_test
    def test_repeat_cloning(self):
        self.home()
        self.tool_open("text_repeat")

        def assert_input_order(inputs: list[str]):
            for index, input_value in enumerate(inputs):
                parameter_input = self.components.tool_form.parameter_input(parameter=f"the_repeat_{index}|texttest")
                assert parameter_input.wait_for_value() == input_value

        self.components.tool_form.repeat_insert.wait_for_and_click()
        self.tool_set_value("the_repeat_0|texttest", "Text A")
        self.components.tool_form.repeat_insert.wait_for_and_click()
        self.tool_set_value("the_repeat_1|texttest", "Text B")
        self.components.tool_form.repeat_insert.wait_for_and_click()
        self.tool_set_value("the_repeat_2|texttest", "Text C")

        # Validate for: order of insertion
        self.components.tool_form.repeat_clone(parameter="the_repeat_1").wait_for_and_click()
        assert_input_order(["Text A", "Text B", "Text B", "Text C"])

        # Validate for: deep copy, not a "shared reference"
        self.tool_set_value("the_repeat_2|texttest", "Cloned Text B")
        assert_input_order(["Text A", "Text B", "Cloned Text B", "Text C"])

        # Validate for: deep copy independence holds in both directions
        self.tool_set_value("the_repeat_1|texttest", "Edited Text B")
        assert_input_order(["Text A", "Edited Text B", "Cloned Text B", "Text C"])

        # Job parameters are recorded server-side, so this assertion is independent of the live form.
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(1)

        details = [d.text for d in self._get_dataset_tool_parameters(1)]
        assert details == [
            "texttest",
            "Text A",
            "texttest",
            "Edited Text B",
            "texttest",
            "Cloned Text B",
            "texttest",
            "Text C",
        ]

    @selenium_test
    def test_rerun(self):
        self._run_environment_test_tool()
        self.history_panel_wait_for_hid_ok(1)
        self.hda_click_primary_action_button(1, "rerun")

        def check_recorded_val():
            inttest_div_element = self.tool_parameter_div("inttest")
            inttest_input_element = inttest_div_element.find_element(By.CSS_SELECTOR, "input")
            recorded_val = inttest_input_element.get_attribute("value")
            # Assert form re-rendered with correct value in textbox.
            assert recorded_val == "42", recorded_val

        # These form entries seem to be replaced/updated occasionally
        # causing stale elements.
        retry_call_during_transitions(check_recorded_val)
        self.tool_form_execute()

        self.history_panel_wait_for_hid_ok(2)
        self._check_dataset_details_for_inttest_value(2)

    @selenium_test
    def test_tool_form_parameters_for_rerun(self):
        self._run_environment_test_tool()
        self.history_panel_wait_for_hid_ok(1)
        job_id = self.dataset_populator.get_history_dataset_details(self.current_history_id(), hid=1)["creating_job"]
        self.hda_click_primary_action_button(1, "rerun")
        inttest = next(p for p in self.tool_form_parameters(job_id=job_id) if p.path == "inttest")
        # The job's value, not the tool's default of 1.
        assert str(inttest.value) == "42"
        input_element = self.components.tool_form.parameter_input(parameter="inttest").wait_for_visible()
        assert input_element.get_attribute("value") == "42"

    @selenium_test
    def test_rerun_with_non_latest_version(self):
        version = "0.1+galaxy6"
        self._run_multiple_version_test_tool(version)
        self.history_panel_wait_for_hid_ok(1)
        self.hda_click_primary_action_button(1, "rerun")
        self.components.tool_form.tool_version_button.wait_for_and_click()
        menu_element = self.wait_for_selector_visible(".dropdown-menu.show")
        menu_options = menu_element.find_elements(By.CSS_SELECTOR, "a.dropdown-item")
        for menu_option in menu_options:
            if f"Selected {version}" in menu_option.text:
                return
        raise Exception("Tool version does not match job version")

    @selenium_test
    def test_rerun_deleted_dataset(self):
        # upload a first dataset that should not become selected on re-run
        test_path = self.get_filename("1.tabular")
        self.upload_context("local-file").stage_local_file(test_path).start()
        self.history_panel_wait_for_hid_ok(1)
        self.tool_open("column_param")
        self.select_set_value("#col", "3")
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(2)
        # delete source dataset and click re-run on resulting dataset
        self.history_panel_item_delete(1)
        item = self.history_panel_item_component(hid=2)
        item.title.wait_for_and_click()
        item.rerun_button.wait_for_and_click()
        # validate initial warnings
        error_input1 = self.components.tool_form.parameter_error(parameter="input1").wait_for_visible()
        error_col = self.components.tool_form.parameter_error(parameter="col").wait_for_visible()
        self._assert_deleted_dataset_replaced_by_hid_2(error_input1.text)
        assert error_col.text == "Parameter 'col': an invalid option ('3') was selected (valid options: 1)"
        # validate errors when inputs are missing
        self.components.tool_form.parameter_data_input_collection(parameter="input1").wait_for_and_click()
        self.sleep_for(self.wait_types.UX_TRANSITION)
        error_input1 = self.components.tool_form.parameter_error(parameter="input1").wait_for_visible()
        error_col = self.components.tool_form.parameter_error(parameter="col").wait_for_visible()
        error_col_names = self.components.tool_form.parameter_error(parameter="col_names").wait_for_visible()
        assert error_input1.text == "Please provide a value for this option."
        assert error_col.text == "Parameter 'col': requires a value, but no legal values defined"
        assert error_col_names.text == "Parameter 'col_names': requires a value, but no legal values defined"
        # validate warnings when inputs are restored
        self.components.tool_form.parameter_data_input_single(parameter="input1").wait_for_and_click()
        self.sleep_for(self.wait_types.UX_TRANSITION)
        error_input1 = self.components.tool_form.parameter_error(parameter="input1").wait_for_visible()
        error_col = self.components.tool_form.parameter_error(parameter="col").wait_for_visible()
        self._assert_deleted_dataset_replaced_by_hid_2(error_input1.text)
        assert error_col.text == "Parameter 'col': an invalid option ('3') was selected (valid options: 1)"

    def _assert_deleted_dataset_replaced_by_hid_2(self, text):
        prefix = "Parameter 'input1': the previously selected dataset has been deleted. Using default: '2: "
        assert text.startswith(prefix) and text.endswith("'."), text
        assert "<" not in text, text

    @selenium_test
    def test_rerun_dataset_collection_element(self):
        # upload a first dataset that should not become selected on re-run
        test_path = self.get_filename("1.fasta")
        self.upload_context("local-file").stage_local_file(test_path).start()
        self.history_panel_wait_for_hid_ok(1)

        history_id = self.current_history_id()
        # upload a nested collection
        self.dataset_collection_populator.create_list_of_list_in_history(
            history_id,
            collection_type="list:list",
            wait=True,
        ).json()["id"]
        self.tool_open("identifier_multiple")
        self.tool_form_select_collection("input1", "list:list")
        hint = self.tool_form_wait_for_batch_info("input1", "one job per list")
        assert hint == "The supplied input will be mapped over this tool: one job per list."
        self.screenshot("tool_form_map_over_nested_collection_hint")
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(7)
        self.history_panel_expand_collection(7)
        self.sleep_for(self.wait_types.UX_RENDER)
        self.history_panel_click_item_title(1)
        self.sleep_for(self.wait_types.UX_RENDER)
        self.hda_click_primary_action_button(1, "rerun")
        self.sleep_for(self.wait_types.UX_RENDER)
        self.tool_form_execute()
        self.components.history_panel.collection_view.back_to_history.wait_for_and_click()
        self.history_panel_wait_for_hid_ok(9)

    @selenium_test
    def test_map_over_paired_collection_hint(self):
        history_id = self.current_history_id()
        self.dataset_collection_populator.create_list_of_pairs_in_history(history_id, name="paired list", wait=True)
        self.tool_open("collection_paired_test")
        self.tool_form_select_data("f1", "paired list")
        hint = self.tool_form_wait_for_batch_info("f1", "one job per dataset pair")
        assert hint == "The supplied input will be mapped over this tool: one job per dataset pair."
        self.screenshot("tool_form_map_over_paired_collection_hint")

    @selenium_test
    def test_data_parameter_accepted_formats(self):
        self.tool_open("column_param")
        assert sorted(self.tool_form_accepted_formats("input1")) == ["csv", "tabular"]
        self.screenshot("tool_form_data_accepted_formats")

    @selenium_test
    def test_form_element_values(self):
        self.tool_open("simple_constructs")
        defaults = {
            "booltest": "false",
            "inttest": "1",
            "floattest": "1.0",
            "radio_select": "a_radio",
            "check_select": "a_check",
            "drop_select": "A Drop",
        }
        assert {name: self.form_element_value(name) for name in defaults} == defaults
        self.form_element_set_value("booltest", "true")
        self.form_element_set_value("inttest", "42")
        self.form_element_set_value("floattest", "2.5")
        self.form_element_set_value("radio_select", "c_radio")
        self.form_element_set_value("check_select", ["b_check", "c_check"])
        self.form_element_set_value("drop_select", "B Drop")
        assert {name: self.form_element_value(name) for name in defaults} == {
            "booltest": "true",
            "inttest": "42",
            "floattest": "2.5",
            "radio_select": "c_radio",
            "check_select": "a_check, b_check, c_check",
            "drop_select": "B Drop",
        }

        self.tool_open("gx_color")
        assert self.form_element_value("parameter") == "#aabbcc"
        self.form_element_set_value("parameter", "#112233")
        assert self.form_element_value("parameter") == "#112233"
        self.tool_form_execute()
        self.history_panel_wait_for_hid_ok(1)
        content = self.dataset_populator.get_history_dataset_content(self.current_history_id(), hid=1)
        assert content.strip() == "#112233"

        self.tool_open("drill_down")
        self.form_element_set_value("dd", ["a", "b"])
        assert self.form_element_value("dd") == "a, b"

    @selenium_test
    @flakey
    def test_run_data(self):
        test_path = self.get_filename("1.fasta")
        test_path_decoy = self.get_filename("1.txt")
        # Upload form posts bad data if executed two times in a row like this, so
        # wait between uploads. xref https://github.com/galaxyproject/galaxy/issues/5169
        self.upload_context("local-file").stage_local_file(test_path).start()
        self.history_panel_wait_for_hid_ok(1)
        self.upload_context("local-file").stage_local_file(test_path_decoy).start()
        self.history_panel_wait_for_hid_ok(2)

        self.home()
        self.tool_open("head")
        self.tool_set_value("input", "1.fasta", expected_type="data")

        self.screenshot("tool_form_simple_data")
        self.tool_form_execute()

        self.history_panel_wait_for_hid_ok(3)

        latest_hda = self.latest_history_item()
        assert latest_hda["hid"] == 3
        assert latest_hda["name"] == "Select first on dataset 1"

    @selenium_test
    def test_data_options_paginated_smoke(self):
        """Tool form opens responsively with a large history and the dropdown
        is bounded — proves the build endpoint paginates and the client handles
        the response without trying to render every HDA."""
        history_id = self.current_history_id()
        # Seed the history with 60 datasets in a single fetch request so the
        # default 50-per-page cap kicks in.
        self.dataset_populator.fetch_hdas(history_id, [{"src": "pasted", "paste_content": "x"}] * 60)
        self.home()
        self.tool_open("cat1")
        select_field = self.components.tool_form.parameter_data_select(parameter="input1").wait_for_visible()
        # Open the multiselect so its options render in the DOM.
        trigger = select_field.find_element(By.CSS_SELECTOR, ".multiselect__select")
        trigger.click()
        self.sleep_for(self.wait_types.UX_RENDER)
        options = select_field.find_elements(By.CSS_SELECTOR, "[role='option']")
        # 60 datasets uploaded but the default page size is 50, so the dropdown
        # must contain exactly 50 — anything less would indicate client-side
        # under-rendering, anything more would mean pagination is broken.
        assert (
            len(options) == 50
        ), f"Expected dropdown to render exactly 50 options (default page size), got {len(options)}"

    @selenium_test
    def test_data_options_load_more_appends(self):
        """Scrolling the dropdown's ``Loading more…`` sentinel into view must
        fetch the next page and *append* it to the select. Regression test for
        issue #23135 — the load-more request fired but the fetched options never
        reached the dropdown because ``FormDisplay`` renders from a clone of
        ``inputs`` that only re-syncs on array-identity change."""
        history_id = self.current_history_id()
        # 60 datasets with a default 50-per-page cap leaves a full second page.
        self.dataset_populator.fetch_hdas(history_id, [{"src": "pasted", "paste_content": "x"}] * 60)
        self.home()
        self.tool_open("cat1")
        select_field = self.components.tool_form.parameter_data_select(parameter="input1").wait_for_visible()
        trigger = select_field.find_element(By.CSS_SELECTOR, ".multiselect__select")
        trigger.click()
        self.sleep_for(self.wait_types.UX_RENDER)
        assert len(select_field.find_elements(By.CSS_SELECTOR, "[role='option']")) == 50

        # Scroll the load-more sentinel into view to trigger the intersection
        # observer, then confirm additional options were appended. Re-query and
        # re-scroll on each retry: the sentinel disappears once the final page
        # loads, and the option list re-renders when the new page arrives.
        @retry_assertion_during_transitions
        def assert_more_options_loaded():
            sentinels = select_field.find_elements(By.CSS_SELECTOR, ".form-data-load-more-sentinel")
            if sentinels:
                self.scroll_into_view(sentinels[0])
            options = select_field.find_elements(By.CSS_SELECTOR, "[role='option']")
            assert len(options) > 50, f"Expected the dropdown to append a second page (>50 options), got {len(options)}"

        assert_more_options_loaded()

    @selenium_test
    def test_data_options_pinned_via_rerun(self):
        """A dataset selected as a tool input but living deep in history (past
        the first page window) must still appear in the rerun form's dropdown
        via the ``pinned`` mechanism — otherwise the user couldn't see what was
        previously selected."""
        history_id = self.current_history_id()
        # Upload the to-be-pinned dataset first so it gets the lowest hid and
        # ends up far below the page window once we add the bulk uploads.
        first_hda = self.dataset_populator.fetch_hda(history_id, {"src": "pasted", "paste_content": "pinned"})
        self.dataset_populator.fetch_hdas(history_id, [{"src": "pasted", "paste_content": "x"}] * 60)
        run_response = self.dataset_populator.run_tool(
            "cat1",
            inputs={"input1": {"src": "hda", "id": first_hda["id"]}},
            history_id=history_id,
        )
        output_hid = run_response["outputs"][0]["hid"]
        self.dataset_populator.wait_for_history(history_id)
        self.home()
        self.hda_click_primary_action_button(output_hid, "rerun")
        select_field = self.components.tool_form.parameter_data_select(parameter="input1").wait_for_visible()

        @retry_assertion_during_transitions
        def assert_pinned_value_selected():
            selected = select_field.find_element(By.CSS_SELECTOR, ".multiselect__single")
            text = selected.text
            assert text.startswith(
                f"{first_hda['hid']}: "
            ), f"Expected rerun form to display the pinned input '{first_hda['hid']}: ...', got '{text}'"

        assert_pinned_value_selected()

    @playwright_only("Selenium's drag_and_drop does not dispatch dragenter, which form data drops require")
    @selenium_test
    def test_batch_input_labels_dropped_collection_elements(self):
        """Every hidden collection element dragged into a batch input gets the
        server's label, not only the first one."""
        history_id = self.current_history_id()
        collection_hids = []
        forward_labels = []
        for content in ("first\n", "second\n"):
            response = self.dataset_collection_populator.create_pair_in_history(
                history_id, contents=[("forward", content), ("reverse", "reverse\n")], wait=True
            )
            hdca = self.dataset_collection_populator.wait_for_fetched_collection(response)
            collection_hids.append(hdca["hid"])
            forward = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=hdca["elements"][0]["object"]["id"]
            )
            forward_labels.append(f"{forward['hid']}: (hidden) {forward['name']}")

        self.home()
        self.tool_open("cat1")
        self.components.tool_form.parameter_data_input_multiple(parameter="input1").wait_for_and_click()
        drop_target = self.components.tool_form.parameter_data_drop_target(parameter="input1")
        selected_tags = self.components.tool_form.parameter_data_selected_tag(parameter="input1")

        @retry_assertion_during_transitions
        def drop_forward_element(collection_view, expected_tags: int):
            # The panel replaces its items once the collection has loaded, and a drop of a replaced item
            # carries nothing: take the item anew on each try, and drop again only if the tag is missing.
            if len(selected_tags.all()) < expected_tags:
                self.drag_and_drop(collection_view.list_items.wait_for_visible(), drop_target.wait_for_visible())
            assert len(selected_tags.all()) == expected_tags

        for dropped, collection_hid in enumerate(collection_hids, start=1):
            collection_view = self.history_panel_expand_collection(collection_hid)
            drop_forward_element(collection_view, dropped)
            collection_view.back_to_history.wait_for_and_click()

        @retry_assertion_during_transitions
        def assert_server_labels():
            tags = self.components.tool_form.parameter_data_selected_tag(parameter="input1").all()
            assert [tag.text for tag in tags] == forward_labels

        assert_server_labels()
        self.screenshot("tool_form_batch_dropped_collection_elements")

    @selenium_test
    def test_bibtex_rendering(self):
        self.home()
        # prefetch citations so they will be available quickly when rendering tool form.
        citations_api = self.api_get("tools/bibtex/citations")
        citation_count = len(citations_api)
        self.tool_open("bibtex")
        self.components.tool_form.about.wait_for_and_click()

        @retry_assertion_during_transitions
        def assert_citations_visible():
            references = self.components.tool_form.reference.all()
            if (references_rendered := len(references)) != citation_count:
                citations_api = self.api_get("tools/bibtex/citations")
                current_citation_count = len(citations_api)
                message = f"Expected {citation_count} references to be rendered, {references_rendered} actually rendered. Currently the API yields {current_citation_count} references"
                raise AssertionError(message)
            return references

        references = assert_citations_visible()
        doi_resolved_citation = references[0]
        assert "platform for interactive" in doi_resolved_citation.text
        self.screenshot("tool_form_citations_formatted")

    @selenium_test
    def test_tool_footer_creators_and_funding(self):
        self.home()
        self.tool_open("bibtex")
        tool_form = self.components.tool_form
        tool_form.about.wait_for_and_click()

        tool_form.creator.wait_for_visible()
        creators_text = [creator.text for creator in tool_form.creator.all()]
        assert len(creators_text) == 2, creators_text
        assert any("Galaxy IUC" in text for text in creators_text), creators_text

        grant_text = tool_form.grant.wait_for_visible().text
        assert "EuroScienceGateway" in grant_text
        assert "101057388" in grant_text

    @selenium_test
    def test_tool_help_markdown_relative_images(self):
        self._assert_tool_help_images_load("help_images_markdown", 4)
        self.screenshot("tool_form_help_markdown_relative_images")

    @selenium_test
    def test_tool_help_rst_relative_images(self):
        self._assert_tool_help_images_load("help_images_rst", 4)
        self.screenshot("tool_form_help_rst_relative_images")

    def _assert_tool_help_images_load(self, tool_id, image_count):
        self.home()
        self.tool_open(tool_id)
        help_image = self.components.tool_form.help_image
        help_image.wait_for_present()

        @retry_assertion_during_transitions
        def assert_images_loaded():
            images = help_image.all()
            assert len(images) == image_count
            for image in images:
                loaded = self.execute_script("return arguments[0].complete && arguments[0].naturalWidth > 0;", image)
                assert loaded, image.get_attribute("src")
            return images

        images = assert_images_loaded()
        self.scroll_into_view(images[0])

    def _check_dataset_details_for_inttest_value(self, hid, expected_value="42"):
        tds = self._get_dataset_tool_parameters(hid)
        assert tds
        assert any(expected_value in td.text for td in tds)

    def _get_dataset_tool_parameters(self, hid):
        self.hda_click_details(hid)
        self.components.dataset_details._.wait_for_visible()
        tool_parameters_table = self.components.dataset_details.tool_parameters.wait_for_visible()
        # the table renders its header before its body is populated
        self.components.dataset_details.tool_parameters_row.wait_for_visible()
        tbody_element = tool_parameters_table.find_element(By.CSS_SELECTOR, "tbody")
        tds = tbody_element.find_elements(By.CSS_SELECTOR, "td")
        return tds

    def _run_environment_test_tool(self, inttest_value="42"):
        self.home()
        self.tool_open("environment_variables")
        self.tool_set_value("inttest", inttest_value)
        self.tool_form_execute()

    def _run_multiple_version_test_tool(self, version):
        self.home()
        self.tool_open("multiple_versions")
        self.components.tool_form.tool_version_button.wait_for_and_click()
        self.select_dropdown_item(f"Switch to {version}")
        self.tool_form_execute()


class TestLoggedInToolForm(SeleniumTestCase):
    ensure_registered = True

    @selenium_test
    @managed_history
    def test_run_reuses_equivalent_job(self) -> None:
        history_id = self.current_history_id()
        self.dataset_populator.new_dataset(history_id, content="a b c", name="reuse_input.txt", wait=True)
        selected = self.components.tool_form.parameter_data_select_value(parameter="input1")

        @retry_assertion_during_transitions
        def assert_input_selected():
            assert (text := selected.wait_for_text()) == "1: reuse_input.txt", text

        for reuse in (False, True):
            self.home()
            self.tool_open("cat1")
            # Wait for the form's default pick so it can't override ours.
            selected.wait_for_visible()
            self.tool_form_select_data("input1", "reuse_input.txt")
            if reuse:
                self.tool_form_set_use_cached_job()
                # let the CSS switch transition finish so the screenshot shows it on
                self.sleep_for(self.wait_types.UX_RENDER)
                self.screenshot("tool_form_use_cached_job")
            assert_input_selected()
            self.tool_form_execute()
            self.history_panel_wait_for_hid_ok(3 if reuse else 2)
        original, rerun = (
            self.dataset_populator.get_job_details(
                self.dataset_populator.get_history_dataset_details(history_id, hid=hid)["creating_job"], full=True
            ).json()
            for hid in (2, 3)
        )
        assert original["copied_from_job_id"] is None
        assert rerun["copied_from_job_id"] == original["id"]

    @selenium_test
    def test_credentials_group_name_error(self):
        self.home()
        self.tool_open("credentials_test")
        self.components.tool_form.credentials_manage.wait_for_and_click()
        service = self.components.credentials.service._(service="test_service")
        service.toggle.wait_for_and_click()
        service.expanded.wait_for_visible()
        service.create_group.wait_for_and_click()
        service.group_name_input.wait_for_visible()
        service.group_name_error.assert_absent_or_hidden()
        self.screenshot("tool_form_credentials_new_group")

        service.group_name_input.wait_for_and_clear_and_send_keys("ab")
        assert service.group_name_error.wait_for_text() == "Group name must be at least 3 characters"
        self.screenshot("tool_form_credentials_group_name_error")

    @selenium_test
    def test_dataset_state_filtering(self):
        # upload an ok (HID 1) and a discarded (HID 2) dataset and run a tool
        # normally HID 2 would be selected but since it is discarded - it won't
        # be an option so verify the result was run with HID 1.
        test_path = self.get_filename("1.fasta")
        self.upload_context("local-file").stage_local_file(test_path).start()
        self.history_panel_wait_for_hid_ok(1)

        history_id = self.current_history_id()
        self.dataset_populator.create_contents_from_store(
            history_id,
            store_dict=one_hda_model_store_dict(include_source=False),
        )

        self.home()
        self.tool_open("head")
        self.components.tool_form.execute.wait_for_visible()
        self.screenshot("tool_form_with_filtered_discarded_input")
        self.tool_form_execute()

        self.history_panel_wait_for_hid_ok(3)

        latest_hda = self.latest_history_item()
        assert latest_hda["hid"] == 3
        assert latest_hda["name"] == "Select first on dataset 1"

    @selenium_test
    def test_run_apply_rules_1(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_1)
        self.screenshot("tool_apply_rules_example_1_final")

    @selenium_test
    def test_run_apply_rules_2(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_2)
        self.screenshot("tool_apply_rules_example_2_final")

    @selenium_test
    def test_run_apply_rules_3(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_3)
        self.screenshot("tool_apply_rules_example_3_final")

    @selenium_test
    def test_run_apply_rules_4(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_4)
        self.screenshot("tool_apply_rules_example_4_final")

    @selenium_test
    def test_run_apply_rules_paired_unpaired_flatten(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_FLATTEN_PAIRED_OR_UNPAIRED)
        self.screenshot("tool_apply_rules_example_flatten_paired_unpaired_final")

    @selenium_test
    @managed_history
    def test_run_apply_rules_create_paired_or_unpaired_list(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_CREATE_PAIRED_OR_UNPAIRED_COLLECTION)
        self.screenshot("tool_apply_rules_example_flatten_paired_unpaired_final")

    @selenium_test
    def test_run_apply_rules_flatten_with_indices(self):
        self._apply_rules_and_check(rules_test_data.EXAMPLE_FLATTEN_USING_INDICES)
        self.screenshot("tool_apply_rules_example_flatten_with_indices_final")

    @selenium_test
    @managed_history
    def test_run_apply_rules_nest_from_menus(self):
        history_id = self.current_history_id()
        hdca = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=[("s2", "b\n"), ("s1", "a\n")], wait=True
        ).json()["output_collections"][0]
        self.home()
        self._tool_open_apply_rules()
        self.tool_set_value("input", f"{hdca['hid']}:", expected_type="data_collection")
        self.tool_parameter_edit_rules()
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.rule_builder_add_column_basename("A")
        # Non-default columns, so a selector that sets nothing fails the source check.
        self.rule_builder_add_column_basename("B")
        self.rule_builder_sort("B")
        self.rule_builder_set_mapping("list-identifiers", ["A", "C"])
        self.screenshot("tool_apply_rules_nest_from_menus")
        source = self.rule_builder_show_and_get_source_as_json()
        self.assert_rule_builder_source(
            source,
            [
                {"type": "add_column_metadata", "value": "identifier0"},
                {"type": "add_column_basename", "target_column": 0},
                {"type": "add_column_basename", "target_column": 1},
                {"type": "sort", "target_column": 1, "numeric": False},
            ],
            [("list_identifiers", [0, 2])],
        )
        rule_builder.main_button_ok.wait_for_and_click()
        self.tool_form_execute()
        nested_hid = self.history_wait_for_new_collection(hdca["hid"])["hid"]
        self.history_panel_wait_for_hid_ok(nested_hid)
        nested = self.dataset_populator.get_history_collection_details(history_id, hid=nested_hid)
        assert nested["collection_type"] == "list:list"
        assert [e["element_identifier"] for e in nested["elements"]] == ["s1", "s2"]
        assert [[i["element_identifier"] for i in e["object"]["elements"]] for e in nested["elements"]] == [
            ["s1"],
            ["s2"],
        ]

        self.home()
        self.tool_open("__SORTLIST__")
        self.tool_set_value("input", f"{nested_hid}:", expected_type="data_collection")
        hint = self.tool_form_wait_for_batch_info("input", "one job per list")
        assert hint == "The supplied input will be mapped over this tool: one job per list."

    def _apply_rules_tutorial_table(self) -> str:
        rows = [
            ("treated1fb.txt", "treated_single_1"),
            ("treated2fb.txt", "treated_paired_2"),
            ("treated3fb.txt", "treated_paired_3"),
            ("untreated1fb.txt", "untreated_single_4"),
            ("untreated2fb.txt", "untreated_single_5"),
            ("untreated3fb.txt", "untreated_paired_6"),
            ("untreated4fb.txt", "untreated_paired_7"),
        ]
        lines = []
        for name, identifier in rows:
            url = self.test_http_server.get_url(
                remote_url=f"{APPLY_RULES_TUTORIAL_DATA_BASE_URL}/{name}",
                file_path=f"test-data/rules/{name}",
                content_type="text/plain",
            )
            lines.append(f"{url} {identifier}")
        return "\n".join(lines) + "\n"

    @selenium_test
    @managed_history
    @pytest.mark.gtn_screenshot
    @pytest.mark.local
    def test_run_apply_rules_tutorial(self):
        self.home()
        self.upload_context("rule").creating("collections").from_source("pasted_table").paste_content(
            self._apply_rules_tutorial_table()
        )
        self.screenshot("rules_apply_rules_example_4_1_input_paste")
        rule_builder = self.components.rule_builder
        rule_builder._.wait_for_visible()
        self.rule_builder_set_mapping("url", "A")
        self.rule_builder_set_mapping("list-identifiers", ["B"])
        self.rule_builder_set_collection_name("flat_count_list")
        self.rule_builder_set_extension("txt")

        self.screenshot("rules_apply_rules_example_4_2_input_rules")
        self.components.file_set_wizard.wizard_submit_button.wait_for_and_click()
        self.history_panel_wait_for_hid_ok(1)
        self.screenshot("rules_apply_rules_example_4_3_input_ready")
        self.history_multi_view_display_collection_contents(1, "list")
        self.screenshot("rules_apply_rules_example_4_4_input_list")
        self.home()
        add_depth_rules = {
            "rules": [
                {
                    "type": "add_column_metadata",
                    "value": "identifier0",
                },
                {"type": "add_column_regex", "target_column": 0, "expression": "(.*)_(.*)_.*", "group_count": 2},
            ],
            "mapping": [
                {
                    "type": "list_identifiers",
                    "columns": [1, 2, 0],
                }
            ],
        }
        self._tool_apply_with_source(
            add_depth_rules,
            hid=1,
            landing_screenshot="rules_apply_rules_example_4_5_apply_rules_landing",
            rule_init_screenshot="rules_apply_rules_example_4_6_apply_rules_init_flat",
            rule_complete_screenshot="rules_apply_rules_example_4_7_apply_rules_add_depth",
        )
        self.history_panel_wait_for_hid_ok(16)
        self.history_multi_view_display_collection_contents(16, "list:list:list")
        self.screenshot("rules_apply_rules_example_4_8_nested")
        self.home()
        invert_rules = {
            "rules": [
                {
                    "type": "add_column_metadata",
                    "value": "identifier0",
                },
                {
                    "type": "add_column_metadata",
                    "value": "identifier1",
                },
                {
                    "type": "add_column_metadata",
                    "value": "identifier2",
                },
            ],
            "mapping": [
                {
                    "type": "list_identifiers",
                    "columns": [1, 0, 2],
                }
            ],
        }
        self._tool_apply_with_source(
            invert_rules,
            rule_init_screenshot="rules_apply_rules_example_4_9_apply_rules_init_nested",
            rule_complete_screenshot="rules_apply_rules_example_4_10_apply_rules_inverted",
        )
        self.history_panel_wait_for_hid_ok(24)
        self.history_multi_view_display_collection_contents(24, "list:list:list")
        self.screenshot("rules_apply_rules_example_4_11_inverted")
        self.home()
        filter_rules = {
            "rules": [
                {
                    "type": "add_column_metadata",
                    "value": "identifier0",
                },
                {
                    "type": "add_filter_regex",
                    "target_column": 0,
                    "expression": ".*_single_.*",
                    "invert": False,
                },
            ],
            "mapping": [
                {
                    "type": "list_identifiers",
                    "columns": [0],
                }
            ],
        }
        self._tool_apply_with_source(
            filter_rules, hid=1, rule_complete_screenshot="rules_apply_rules_example_4_12_apply_rules_filter"
        )
        self.history_panel_wait_for_hid_ok(28)
        self.history_multi_view_display_collection_contents(28, "list")
        self.screenshot("rules_apply_rules_example_4_13_filtered")
        self.home()
        filter_and_nest_rules = {
            "rules": [
                {
                    "type": "add_column_metadata",
                    "value": "identifier0",
                },
                {
                    "type": "add_filter_regex",
                    "target_column": 0,
                    "expression": ".*_single_.*",
                    "invert": False,
                },
                {"type": "add_column_regex", "target_column": 0, "expression": "(.*)_single_.*", "group_count": 1},
            ],
            "mapping": [
                {
                    "type": "list_identifiers",
                    "columns": [1, 0],
                }
            ],
        }
        self._tool_apply_with_source(
            filter_and_nest_rules,
            hid=1,
            rule_complete_screenshot="rules_apply_rules_example_4_14_apply_rules_filtered_and_nested",
        )
        self.history_panel_wait_for_hid_ok(32)
        self.history_multi_view_display_collection_contents(32, "list:list")
        self.screenshot("rules_apply_rules_example_4_15_filtered_and_nested")

    def _apply_rules_and_check(self, example: dict[str, Any]) -> None:
        rule_builder = self.components.rule_builder

        self.home()
        history_id = self.current_history_id()
        stage_rules_example(self.api_interactor_for_logged_in_user(), history_id, example)
        self.dataset_populator.wait_for_history(history_id)
        self.home()
        self._tool_open_apply_rules()
        self.screenshot("tool_apply_rules_landing")
        self.tool_parameter_edit_rules()
        rule_builder._.wait_for_visible()
        self.screenshot("tool_apply_rules_builder_landing")
        self.rule_builder_set_source(json.dumps(example["rules"]))
        self.screenshot("tool_apply_rules_after")
        rule_builder.main_button_ok.wait_for_and_click()
        self.tool_form_execute()
        output_hid = example["output_hid"]
        self.home()
        self.history_panel_wait_for_hid_ok(output_hid)
        output_hdca = self.dataset_populator.get_history_collection_details(history_id, hid=output_hid, wait=False)
        example["check"](output_hdca, self.dataset_populator)

    def _tool_apply_with_source(
        self, rules_json, hid=None, landing_screenshot=None, rule_init_screenshot=None, rule_complete_screenshot=None
    ):
        self._tool_open_apply_rules()
        if hid:
            self.tool_set_value("input", f"{hid}:", expected_type="data_collection")
        if landing_screenshot:
            self.screenshot(landing_screenshot)
        rule_builder = self.components.rule_builder
        self.tool_parameter_edit_rules()
        rule_builder._.wait_for_visible()
        if rule_init_screenshot:
            self.screenshot(rule_init_screenshot)
        self.rule_builder_set_source(json.dumps(rules_json))
        if rule_complete_screenshot:
            self.screenshot(rule_complete_screenshot)
        rule_builder.main_button_ok.wait_for_and_click()
        self.tool_form_execute()

    def _tool_open_apply_rules(self):
        self.tool_open("__APPLY_RULES__", outer=True)  # may appear twice in panel, grab top-level link
