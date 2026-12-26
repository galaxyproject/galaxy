from typing import Literal

from galaxy.schema.schema import CreateWorkflowLandingRequestPayload
from .framework import (
    managed_history,
    RunsWorkflows,
    selenium_test,
    SeleniumTestCase,
)
from .upload_activity_helpers import UsesUploadActivity


class TestWorkflowLanding(SeleniumTestCase, RunsWorkflows, UsesUploadActivity):
    ensure_registered = True

    @selenium_test
    @managed_history
    def test_private_request(self):
        self._create_landing_and_run(public="false")

    @selenium_test
    @managed_history
    def test_pubblic_request(self):
        self._create_landing_and_run(public="true")

    @selenium_test
    @managed_history
    def test_untouched_values_of_another_type_can_be_submitted(self):
        """A landing request may hold a number for a text input, which a run request would reject."""
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_text: text
steps:
  text_step:
    tool_id: param_text_option
    in:
      text_param: input_text
""",
            name=self._get_random_name("landing_wf"),
        )
        landing_request = self.dataset_populator.create_workflow_landing(
            CreateWorkflowLandingRequestPayload(
                workflow_id=workflow_id,
                workflow_target_type="stored_workflow",
                request_state={"input_text": 5},
                public=True,
            )
        )
        self.go_to_workflow_landing(str(landing_request.uuid), public="true", client_secret=None)
        self.workflow_run_submit()
        self.workflow_run_wait_for_ok(hid=1)
        content = self.dataset_populator.get_history_dataset_content(self.current_history_id(), hid=1)
        assert content.strip() == "5"

    def _create_landing_and_run(self, public: Literal["false", "true"]):
        self.upload_context("local-file").stage_local_file(self.get_filename("1.txt")).start()
        self.wait_for_history()
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_int: integer
  input_data: data
steps:
  simple_constructs:
    tool_id: simple_constructs
    label: tool_exec
    in:
      inttest: input_int
      files_0|file: input_data
""",
            name=self._get_random_name("landing_wf"),
        )
        if public == "true":
            client_secret = None
        else:
            client_secret = "abcdefg"
        landing_request_payload = CreateWorkflowLandingRequestPayload(
            workflow_id=workflow_id,
            workflow_target_type="stored_workflow",
            request_state={"input_int": 321123},
            public=public,
            client_secret=client_secret,
        )
        landing_request = self.dataset_populator.create_workflow_landing(landing_request_payload)
        self.go_to_workflow_landing(str(landing_request.uuid), public="false", client_secret=client_secret)
        self.screenshot("workflow_run_private_landing")
        self.workflow_run_submit()
        output_hid = 2
        self.workflow_run_wait_for_ok(hid=output_hid)
        history_id = self.current_history_id()
        content = self.dataset_populator.get_history_dataset_content(history_id, hid=output_hid)
        assert "321123" in content, content
