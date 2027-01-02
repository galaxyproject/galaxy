from galaxy_test.base.decorators import requires_new_published_objects
from galaxy_test.base.populators import WorkflowPopulator
from galaxy_test.base.workflow_fixtures import WORKFLOW_SIMPLE_CAT_TWICE
from .framework import (
    GALAXY_TEST_SELENIUM_USER_PASSWORD,
    selenium_test,
    SeleniumTestCase,
    UsesWorkflowAssertions,
)


class TestWorkflowSharingRedirect(SeleniumTestCase):
    ensure_registered = True

    @selenium_test
    def test_share_workflow_with_login_redirect(self):
        user_email = self.get_user_email()
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)
        self.logout()
        self.go_to_workflow_sharing(workflow_id)
        self.assert_error_message(contains="Must be logged in to manage Galaxy items")
        self.sleep_for(self.wait_types.UX_RENDER)
        self.components._.messages.require_login.wait_for_and_click()
        self.fill_login_and_submit(user_email, password=GALAXY_TEST_SELENIUM_USER_PASSWORD)
        self.wait_for_logged_in()
        self.wait_for_selector(".make-accessible")

    @selenium_test
    def test_export_workflow_with_login_redirect(self):
        user_email = self.get_user_email()
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)
        self.logout()
        self.go_to_workflow_export(workflow_id)
        self.assert_error_message(contains="Workflow is neither importable, nor owned by or shared with current user")
        self.sleep_for(self.wait_types.UX_RENDER)
        self.components._.messages.require_login.wait_for_and_click()
        self.fill_login_and_submit(user_email, password=GALAXY_TEST_SELENIUM_USER_PASSWORD)
        self.wait_for_logged_in()


class TestWorkflowSharing(SeleniumTestCase, UsesWorkflowAssertions):
    @selenium_test
    def test_sharing_workflow_by_email(self):
        _, user2_email = self.setup_two_users_with_one_shared_workflow(screenshot=True)
        self.submit_login(user2_email)
        self.workflow_shared_with_me_open()
        # refine this to restrict checking for that workflow so published workflow don't break this test
        self._assert_showing_n_workflows(1)
        self.screenshot("workflow_shared_workflow")

    @selenium_test
    def test_sharing_workflow_by_id(self):
        _, user2_email = self.setup_two_users_with_one_shared_workflow(share_by_id=True)
        self.submit_login(user2_email)
        # refine this to restrict checking for that workflow so published workflow don't break this test
        self.workflow_shared_with_me_open()
        self._assert_showing_n_workflows(1)

    @selenium_test
    def test_unsharing_workflow(self):
        user1_email, user2_email = self.setup_two_users_with_one_shared_workflow(share_by_id=True)
        self.submit_login(user1_email)
        workflow_id = self.api_get("workflows")[0]["id"]
        self.workflow_index_open()
        # refine this to restrict checking for that workflow so published workflow don't break this test
        self._assert_showing_n_workflows(1)
        self.workflow_share_click()

        sharing = self.components.histories.sharing
        self.share_unshare_with_user(sharing, user2_email, "workflows", workflow_id)

        self.home()
        self.workflow_index_open()
        # refine this to restrict checking for that workflow so published workflow don't break this test
        self._assert_showing_n_workflows(1)
        self.workflow_share_click()

        self.share_ensure_by_user_available(sharing)
        unshare_user_button = sharing.unshare_with_user_button(email=user2_email)
        unshare_user_button.assert_absent()

        self.logout_if_needed()
        self.submit_login(user2_email)
        self.workflow_index_open()
        self.components.workflows.workflows_list_empty.wait_for_visible()

    @selenium_test
    def test_unshare_with_me(self):
        workflow_id = self.setup_workflow_shared_with_new_user()
        self.workflow_shared_with_me_open()
        self._assert_showing_n_workflows(1)
        assert self.workflow_populator.index_ids(show_shared=True) == [workflow_id]

        workflows = self.components.workflows
        workflows.workflow_card_by_id(id=workflow_id).wait_for_visible()
        workflows.dropdown(id=workflow_id).wait_for_and_click()
        workflows.unshare_with_me_button(id=workflow_id).wait_for_and_click()
        assert "from your shared workflows" in self.components.confirm_dialog.message.wait_for_text()
        self.screenshot("workflow_sharing_unshare_with_me_confirm")
        self.components.confirm_dialog.ok_button.wait_for_and_click()

        workflows.workflow_card_by_id(id=workflow_id).wait_for_absent()
        workflows.workflows_list_empty.wait_for_visible()
        self.screenshot("workflow_sharing_unshare_with_me_removed")
        assert workflow_id not in self.workflow_populator.index_ids(show_shared=True)

    @selenium_test
    @requires_new_published_objects
    def test_publish_workflow(self):
        self.register(self._get_random_email())
        self._import_workflow_open_sharing()
        self.make_accessible_and_publishable()
        workflow_id = self.api_get("workflows")[0]["id"]
        self.dataset_populator.wait_for_published("workflows", workflow_id)
        self.wait_for_overlays_cleared()
        self.screenshot("workflow_sharing_published")
        self.navigate_to_published_workflows()
        # This badge shows only under Public workflows, so this is not the card from My workflows.
        self.components.workflows.published_owner_badge(id=workflow_id).wait_for_visible()
        self.screenshot("workflow_list_published_tab")

    @selenium_test
    def test_sharing_with_invalid_user(self):
        user1_email = self._get_random_email()
        self.register(user1_email)
        self._import_workflow_open_sharing()
        self._share_workflow_with_user(
            user_email="invalid_user@test.com",
            assert_valid=False,
        )
        self.assert_error_message(contains="is not a valid Galaxy user")
        self.screenshot("workflow_sharing_invalid_user")

    @selenium_test
    def test_sharing_with_self(self):
        user1_email = self._get_random_email()
        self.register(user1_email)
        self._import_workflow_open_sharing()
        self._share_workflow_with_user(
            user_email=user1_email,
            assert_valid=False,
        )
        self.assert_error_message(contains="You cannot share resources with yourself")
        self.screenshot("workflow_sharing_invalid_sharing_with_self")

    def setup_workflow_shared_with_new_user(self):
        """Owner shares an API-created workflow with a new recipient, who stays logged in."""
        self.register(self._get_random_email())
        owner_populator = WorkflowPopulator(self.api_interactor_for_logged_in_user())
        workflow_id = owner_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)
        self.logout_if_needed()

        self.register(self._get_random_email())
        recipient_id = self.get_user_id()
        assert recipient_id
        owner_populator.share_with_user(workflow_id, recipient_id)
        return workflow_id

    def setup_two_users_with_one_shared_workflow(self, screenshot=False, share_by_id=False):
        user1_email = self._get_random_email()
        user2_email = self._get_random_email()

        self.register(user1_email)
        self.logout_if_needed()
        self.register(user2_email)
        user2_id = None
        if share_by_id:
            user2_id = self.api_get("users")[0]["id"]
        self.logout_if_needed()

        self.submit_login(user1_email)

        self._import_workflow_open_sharing()
        self._share_workflow_with_user(
            user_email=user2_email,
            user_id=user2_id,
            screenshot=screenshot,
            assert_valid=True,
        )

        self.logout_if_needed()

        return user1_email, user2_email

    def _share_workflow_with_user(self, user_id=None, user_email=None, assert_valid=False, screenshot=False):
        kwd = {}
        if screenshot:
            kwd["screenshot_before_submit"] = "workflow_sharing_user_before_submit"
            kwd["screenshot_after_submit"] = "workflow_sharing_user_after_submit"

        self.share_with_user(
            self.components.histories.sharing, user_email=user_email, user_id=user_id, assert_valid=assert_valid, **kwd
        )

    def _import_workflow_open_sharing(self):
        self.workflow_index_open()
        self._workflow_import_from_url()
        self.workflow_share_click()
