from typing import (
    Any,
)

from galaxy.selenium.navigates_galaxy import retry_call_during_transitions
from .framework import (
    selenium_test,
    SharedStateSeleniumTestCase,
)


class TestPublishedWorkflowsGrid(SharedStateSeleniumTestCase):
    user1_email: str
    user2_email: str
    name_1: str
    name_2: str
    id_1: str
    id_2: str

    @selenium_test
    def test_index(self):
        self.navigate_to_published_workflows()
        self.components.workflows.dropdown(id=self.id_1).wait_for_visible()

    @selenium_test
    def test_run_from_preview_and_import(self):
        own_ids = self._preview_workflow_1_as_user2()
        workflows = self.components.workflows
        workflows.preview_import_button.wait_for_visible()
        self.screenshot("public_workflow_preview")
        workflows.preview_run_button.wait_for_and_click()
        workflow_run = self.components.workflow_run
        workflow_run.run_workflow.wait_for_visible()
        assert f"id={self.id_1}" in self.current_url
        self.screenshot("public_workflow_run_before_import")
        workflow_run.import_button.wait_for_and_click()
        self._assert_one_new_copy(own_ids)

    @selenium_test
    def test_import_from_preview(self):
        own_ids = self._preview_workflow_1_as_user2()
        self.components.workflows.preview_import_button.wait_for_and_click()
        # The button opens the import route in a new tab, which answers with a plain message page.
        with self.visit_new_window():
            self.assert_success_message(contains=f'Workflow "{self.name_1}" has been imported')
            self.screenshot("public_workflow_preview_import_message")
        self._assert_one_new_copy(own_ids)

    @selenium_test
    def test_preview_import_requires_login(self):
        # Anonymous users can read a public workflow's preview, but its Import button is disabled.
        self._open_preview_of_workflow_1()
        import_button = self.components.workflows.preview_import_button.wait_for_visible()
        assert import_button.get_attribute("aria-disabled") == "true"
        assert import_button.get_attribute("title") == "Log in to Import Workflow"
        self.screenshot("public_workflow_preview_anonymous")

    def _open_preview_of_workflow_1(self):
        self.navigate_to_published_workflows()
        self.workflow_index_search_for(self.name_1)

        def click_view():
            card = self._wait_on(
                lambda: self._workflow_card_named(self.name_1),
                "the public workflow card",
                wait_type=self.wait_types.DATABASE_OPERATION,
            )
            card.find_element(*self.navigation.workflows.view_button.element_locator).click()

        # Cards stay mounted under a loading overlay while the search reloads them.
        retry_call_during_transitions(click_view)
        self.components.workflows.workflow_preview_container.wait_for_visible()

    def _preview_workflow_1_as_user2(self) -> set[str]:
        """Open the first user's public workflow preview as the second user; return the ids that user already has."""
        self.submit_login(self.user2_email)
        # New copies are told apart from these, so a retry after a late failure still passes.
        own_ids = set(self.workflow_populator.index_ids())
        self._open_preview_of_workflow_1()
        return own_ids

    def _assert_one_new_copy(self, own_ids: set[str]):
        copies = self._wait_on(
            lambda: [w for w in self.workflow_populator.index() if w["id"] not in own_ids] or None,
            "an imported copy of the public workflow",
            wait_type=self.wait_types.DATABASE_OPERATION,
        )
        assert len(copies) == 1 and self.name_1 in copies[0]["name"], copies

    def setup_shared_state(self):
        self.__class__.user1_email = self._get_random_email("test1")
        self.__class__.user2_email = self._get_random_email("test2")
        self.register(self.user1_email)
        workflow_1 = self._new_public_workflow()
        self.__class__.name_1 = workflow_1["name"]
        self.__class__.id_1 = workflow_1["id"]
        self.logout_if_needed()

        self.register(self.user2_email)
        workflow_2 = self._new_public_workflow()
        self.__class__.name_2 = workflow_2["name"]
        self.__class__.id_2 = workflow_2["id"]
        self.logout_if_needed()

    def _new_public_workflow(self) -> dict[str, Any]:
        name = self._get_random_name()
        contents = self.workflow_populator.load_workflow(name)
        workflow_response = self.workflow_populator.create_workflow_response(contents, publish=True)
        workflow_response.raise_for_status()
        workflow = workflow_response.json()
        return workflow
