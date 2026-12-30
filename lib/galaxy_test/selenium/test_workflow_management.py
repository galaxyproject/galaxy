from selenium.webdriver.common.by import By

from galaxy_test.base.workflow_fixtures import WORKFLOW_SIMPLE_CAT_TWICE
from .framework import (
    retry_assertion_during_transitions,
    selenium_test,
    SeleniumTestCase,
    TestsGalaxyPagers,
    UsesWorkflowAssertions,
)


class TestWorkflowManagement(SeleniumTestCase, TestsGalaxyPagers, UsesWorkflowAssertions):
    ensure_registered = True

    @selenium_test
    def test_import_from_url(self):
        self.workflow_index_open()
        self._workflow_import_from_url()

        workflow_cards = self.workflow_card_elements()
        assert len(workflow_cards) == 1

        first_workflow_card = workflow_cards[0].find_element(By.CSS_SELECTOR, '[id^="g-card-title-"] a')
        assert "TestWorkflow1 (imported from URL)" in first_workflow_card.text, first_workflow_card.text

    @selenium_test
    def test_import_accessibility(self):
        self.workflow_index_open()
        workflows = self.components.workflows

        self.workflow_index_click_import()
        # Clicking the method card auto-navigates to the upload step
        workflows.import_file_link.wait_for_and_click()
        workflows.import_file.assert_no_axe_violations_with_impact_of_at_least("moderate")

        self.navigate_to_workflows_import()
        # Clicking the TRS card auto-navigates to the TRS method selection step
        workflows.import_trs_link.wait_for_and_click()
        # Clicking the search card auto-navigates to the TRS search form
        workflows.import_trs_search_link.wait_for_and_click()
        # moderate violation relating to header ordering
        workflows.import_trs_search.assert_no_axe_violations_with_impact_of_at_least("serious")

        self.navigate_to_workflows_import()
        # Clicking the TRS card auto-navigates to the TRS method selection step
        workflows.import_trs_link.wait_for_and_click()
        # Clicking the TRS ID card auto-navigates to the TRS ID form
        workflows.import_trs_id_link.wait_for_and_click()
        # ditto - moderate violation relating to header ordering
        workflows.import_trs_id.assert_no_axe_violations_with_impact_of_at_least("serious")

    @selenium_test
    def test_view(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_index_view_external_link()
        with self.visit_new_window():
            assert self.current_url == self.example_workflow_url
        self.components.workflows.external_link.wait_for_visible()

        workflow_preview = self.workflow_preview_open("TestWorkflow1")
        assert "TestWorkflow1" in workflow_preview.text

    @selenium_test
    def test_open_by_part_of_name_with_colon(self):
        # Typed as is, the list's search would read "Colon:" as an unknown filter and list nothing.
        name = f"Colon: titled {self._get_random_name()}"
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE, name=f"{name} (longer)")
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE, name=self._get_random_name())
        workflow_preview = self.workflow_preview_open(name)
        assert name in workflow_preview.text

    @selenium_test
    def test_open_by_name_of_short_words(self):
        # The server ignores search words under four characters, so both workflows stay listed.
        name = " ".join(self._get_random_name(len=3) for _ in range(3))
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE, name=name)
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE, name=self._get_random_name())
        workflow_preview = self.workflow_preview_open(name)
        assert name in workflow_preview.text

    @selenium_test
    def test_rename(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_rename("CoolNewName")

        @retry_assertion_during_transitions
        def check_name():
            name = self.workflow_index_name()
            assert "CoolNewName" == name, name

        check_name()

    @selenium_test
    def test_workflow_index_accessibility(self):
        self.workflow_index_open()
        index_table = self.components.workflows.workflows_list
        # The selenium_test decorator will check for critical axe violations,
        # this test will be more rigorous but test only a specific component.
        index_table.assert_no_axe_violations_with_impact_of_at_least("critical")

    @selenium_test
    def test_download(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        name = "TestWorkflow1 (imported from URL)"
        workflow_id = self.workflow_populator.index_ids(search=name)[0]
        route = f"workflows/{workflow_id}/download?format=json-download"
        href = self.workflow_card_download_href(name)
        assert href == self.build_url(f"api/{route}"), href
        response = self.api_get(route, raw=True)
        # What makes the browser save the file in place of showing it.
        disposition = response.headers.get("Content-Disposition", "")
        assert disposition.startswith('attachment; filename="Galaxy-Workflow-TestWorkflow1'), disposition
        assert response.json()["name"] == name

    @selenium_test
    def test_tagging(self):
        self.workflow_index_open()
        self._workflow_import_from_url()

        self.workflow_index_add_tag("cooltag")

        @retry_assertion_during_transitions
        def check_tags():
            assert self.workflow_index_tags() == ["cooltag"]

        check_tags()
        self.screenshot("workflow_manage_tags")

    @selenium_test
    def test_tag_filtering(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_index_add_tag("mytag")
        self._workflow_import_from_url()
        self.workflow_index_open()
        self.workflow_index_add_tag("mytag")
        self._workflow_import_from_url()
        self.workflow_index_open()
        self.workflow_index_add_tag("mytaglonger")
        self._workflow_import_from_url()
        self.workflow_index_open()

        self.workflow_index_search_for("mytag")
        self._assert_showing_n_workflows(3)
        self.screenshot("workflow_manage_search_by_tag_freetext")
        self.workflow_index_search_for("thisisnotatag")
        self.components.workflows.workflow_not_found_message.wait_for_visible()

        self.workflow_index_search_for()
        self._assert_showing_n_workflows(4)

        self.workflow_index_click_tag("mytag", workflow_index=3)
        self._assert_showing_n_workflows(2)
        self.screenshot("workflow_manage_search_by_tag_exact")

        self.workflow_index_search_for()
        self._assert_showing_n_workflows(4)
        self.workflow_index_search_for("MyTaG")

    @selenium_test
    def test_index_search(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_rename("searchforthis")
        self._assert_showing_n_workflows(1)
        self.screenshot("workflow_manage_search")

        self.workflow_index_search_for("doesnotmatch")
        self.components.workflows.workflow_not_found_message.wait_for_visible()

        self.workflow_index_search_for()
        self._assert_showing_n_workflows(1)

        self.workflow_index_search_for("searchforthis")
        self._assert_showing_n_workflows(1)

    @selenium_test
    def test_index_search_filters(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_rename("searchforthis")
        self._assert_showing_n_workflows(1)

        self.workflow_index_search_for("name:doesnotmatch")
        self.components.workflows.workflow_not_found_message.wait_for_visible()
        self.screenshot("workflow_manage_search_no_matches")

        self.workflow_index_search_for()
        self._assert_showing_n_workflows(1)

        self.workflow_index_search_for("name:searchforthis")
        self._assert_showing_n_workflows(1)
        self.screenshot("workflow_manage_search_name_filter")

        self.workflow_index_search_for("n:searchforthis")
        self._assert_showing_n_workflows(1)
        self.screenshot("workflow_manage_search_name_alias")

        self.workflow_index_search_for("n:doesnotmatch")
        self.components.workflows.workflow_not_found_message.wait_for_visible()
        self.screenshot("workflow_manage_search_name_alias")

    @selenium_test
    def test_index_advanced_search(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_rename("searchforthis")
        self._assert_showing_n_workflows(1)

        self.workflow_index_add_tag("mytag")
        self.components.workflows.advanced_search_toggle.wait_for_and_click()
        # search by tag and name
        self.components.workflows.advanced_search_name_input.wait_for_and_send_keys("searchforthis")
        self.components.workflows.advanced_search_tag_input.wait_for_and_click()
        self.tagging_add(["mytag"])
        self._assert_showing_n_workflows(1)
        curr_value = self.workflow_index_get_current_filter()
        assert curr_value == "name:searchforthis tag:mytag", curr_value

        # clear filter
        self.components.workflows.clear_filter.wait_for_and_click()
        curr_value = self.workflow_index_get_current_filter()
        assert curr_value == "", curr_value

        # search by 2 tags, one of which is not present
        self.components.workflows.advanced_search_tag_input.wait_for_and_click()
        self.tagging_add(["'mytag'", "'DNEtag'"])
        curr_value = self.workflow_index_get_current_filter()
        assert curr_value == "tag:'mytag' tag:'DNEtag'", curr_value
        self.components.workflows.workflow_not_found_message.wait_for_visible()

    @selenium_test
    def test_workflow_delete(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_rename("fordelete")
        self._assert_showing_n_workflows(1)
        self.workflow_delete_by_name("fordelete")
        self.components.workflows.workflow_not_found_message.wait_for_visible()

        self.workflow_index_open()
        self.components.workflows.workflows_list_empty.wait_for_visible()

    @selenium_test
    def test_workflow_bookmark_and_delete_by_exact_title(self):
        # The newer sibling also matches a search for ``name`` and is listed first.
        name = self._get_random_name()
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE, name=name)
        copy_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE, name=f"{name} (copy)")
        self.workflow_index_open()

        self.workflow_bookmark_by_name(name)
        bookmarked_ids = self._wait_on(
            lambda: [w["id"] for w in self.workflow_populator.index(search=name) if w["show_in_tool_panel"]],
            "a bookmarked workflow",
            wait_type=self.wait_types.DATABASE_OPERATION,
        )
        assert bookmarked_ids == [workflow_id]

        self.workflow_delete_by_name(name)

        def single_remaining_ids():
            ids = self.workflow_populator.index_ids(search=name)
            return ids if len(ids) == 1 else None

        remaining_ids = self._wait_on(
            single_remaining_ids,
            f"exactly one of [{name}] and [{name} (copy)] left",
            wait_type=self.wait_types.DATABASE_OPERATION,
        )
        assert remaining_ids == [copy_id]

    @selenium_test
    def test_workflow_bookmark_filtering(self):
        self.workflow_index_open()
        # Import 2 workflows
        self._workflow_import_from_url()
        self._workflow_import_from_url()
        self._assert_showing_n_workflows(2)
        # Rename and bookmark one
        self.workflow_rename("forbookmark")
        self.workflow_bookmark_by_name("forbookmark")

        # Filter by bookmark
        self.workflow_index_search_for("is:bookmarked")
        self._assert_showing_n_workflows(1)
        self.screenshot("workflow_manage_bookmark_search")

        # clear filter
        self.components.workflows.clear_filter.wait_for_and_click()
        curr_value = self.workflow_index_get_current_filter()
        assert curr_value == "", curr_value
        self._assert_showing_n_workflows(2)
