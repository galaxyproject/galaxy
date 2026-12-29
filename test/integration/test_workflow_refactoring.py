import contextlib
import json
from collections.abc import Hashable
from typing import (
    Any,
    cast,
)
from unittest import mock

import pytest
from sqlalchemy import (
    func,
    select,
)

from galaxy.exceptions import (
    RequestParameterInvalidException,
    UpstreamProxyError,
)
from galaxy.managers.context import ProvidesAppContext
from galaxy.managers.workflows import RefactorRequest
from galaxy.model import (
    PostJobAction,
    PostJobActionAssociation,
    StoredWorkflow,
    User,
    Workflow,
    WorkflowOutput,
    WorkflowStep,
    WorkflowStepAnnotationAssociation,
    WorkflowStepConnection,
)
from galaxy.tools.parameters.workflow_utils import workflow_building_modes
from galaxy.workflow.refactor.schema import RefactorActionExecutionMessageTypeEnum
from galaxy.workflow.trs_proxy import TrsServer
from galaxy_test.base.populators import WorkflowPopulator
from galaxy_test.base.uses_shed_api import UsesShedApi
from galaxy_test.base.workflow_fixtures import (
    WORKFLOW_NESTED_OUTPUT,
    WORKFLOW_NESTED_RUNTIME_PARAMETER,
    WORKFLOW_NESTED_SIMPLE,
    WORKFLOW_NESTED_WITH_MULTIPLE_VERSIONS_TOOL,
)
from galaxy_test.driver import integration_util

REFACTORING_SIMPLE_TEST = """
class: GalaxyWorkflow
inputs:
  test_input: data
outputs:
  wf_out:
    outputSource: first_cat/out_file1
steps:
  first_cat:
    tool_id: cat
    in:
      input1: test_input
"""

WORKFLOW_DOUBLY_NESTED = """
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: middle_workflow/middle_output
steps:
  middle_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        middle_input: data
      outputs:
        middle_output:
          outputSource: nested_workflow/workflow_output
      steps:
        nested_workflow:
          run:
            class: GalaxyWorkflow
            inputs:
              inner_input: data
            outputs:
              workflow_output:
                outputSource: random_lines/out_file1
            steps:
              random_lines:
                tool_id: random_lines1
                state:
                  num_lines: 1
                  input:
                    $link: inner_input
                  seed_source:
                    seed_source_selector: set_seed
                    seed: asdf
          in:
            inner_input: middle_input
    in:
      middle_input: outer_input
"""

TRS_SUBWORKFLOW = """
class: GalaxyWorkflow
name: TRS sub-workflow
inputs:
  inner_input: data
outputs:
  workflow_output:
    outputSource: random_lines/out_file1
steps:
  random_lines:
    tool_id: random_lines1
    state:
      num_lines: {num_lines}
      input:
        $link: inner_input
      seed_source:
        seed_source_selector: set_seed
        seed: asdf
"""
FAKE_TRS_SERVER = TrsServer("https://dockstore.org/api")
FAKE_TRS_TOOL_ID = "#workflow/github.com/galaxyproject/fake-subworkflow/main"
# version name -> num_lines of its random_lines step
FAKE_TRS_VERSIONS = {"v0.1": "1", "main": "3", "v0.2": "2"}

ActionJson = dict[str, Any]
ActionsJson = list[ActionJson]
SUBWORKFLOW_WITH_MISSING_TOOL = """
class: GalaxyWorkflow
name: Sub-workflow with a tool this server lacks
inputs:
  inner_input: data
outputs:
  workflow_output:
    outputSource: not_installed/out_file1
steps:
  not_installed:
    tool_id: cat_missing_tool
    in:
      input1: inner_input
"""
WORKFLOW_NESTED_TWO_INPUTS = """
class: GalaxyWorkflow
inputs:
  outer_a: data
  outer_b: data
steps:
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        first: data
        second: data
      steps:
        cat_inputs:
          tool_id: cat1
          in:
            input1: first
            queries_0|input2: second
    in:
      first: outer_a
      second: outer_b
"""
SUBWORKFLOW_REORDERED_INPUTS = """
class: GalaxyWorkflow
name: Sub-workflow with its inputs in the other order
inputs:
  second: data
  first: data
steps:
  cat_inputs:
    tool_id: cat1
    in:
      input1: first
      queries_0|input2: second
"""


class TestWorkflowRefactoringIntegration(integration_util.IntegrationTestCase, UsesShedApi):
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def test_basic_refactoring_types(self):
        self.workflow_populator.upload_yaml_workflow(REFACTORING_SIMPLE_TEST)

        actions: ActionsJson = [
            {"action_type": "update_name", "name": "my cool new name"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.stored_workflow.name == "my cool new name"

        actions = [
            {"action_type": "update_annotation", "annotation": "my cool new annotation"},
        ]
        response = self._refactor(actions)
        assert response.workflow["annotation"] == "my cool new annotation"

        actions = [
            {"action_type": "update_license", "license": "MIT"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.license == "MIT"

        actions = [
            {"action_type": "update_creator", "creator": [{"class": "Person", "name": "Mary"}]},
        ]
        self._refactor(actions)
        assert self._latest_workflow.creator_metadata[0]["class"] == "Person"
        assert self._latest_workflow.creator_metadata[0]["name"] == "Mary"

        actions = [{"action_type": "update_report", "report": {"markdown": "my report..."}}]
        self._refactor(actions)
        assert self._latest_workflow.reports_config["markdown"] == "my report..."

        assert self._latest_workflow.step_by_index(0).label == "test_input"
        actions = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "new_label"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_index(0).label == "new_label"

        # Build raw steps...
        actions = [
            {
                "action_type": "add_step",
                "type": "parameter_input",
                "label": "new_param",
                "tool_state": {"parameter_type": "text"},
                "position": {"left": 10, "top": 50},
            },
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("new_param").label == "new_param"
        assert self._latest_workflow.step_by_label("new_param").tool_inputs.get("optional", False) is False
        assert self._latest_workflow.step_by_label("new_param").position["left"] == 10
        assert self._latest_workflow.step_by_label("new_param").position["top"] == 50

        # update new_param positions
        actions = [
            {
                "action_type": "update_step_position",
                "step": {"label": "new_param"},
                "position_shift": {"left": 3, "top": 5},
            },
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_index(1).label == "new_param"
        assert self._latest_workflow.step_by_index(1).position["left"] == 13
        assert self._latest_workflow.step_by_index(1).position["top"] == 55

        # Cleaner syntax for defining inputs...
        actions = [
            {
                "action_type": "add_input",
                "type": "text",
                "label": "new_param2",
                "optional": True,
                "position": {"top": 1, "left": 2},
            },
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("new_param2").label == "new_param2"
        assert self._latest_workflow.step_by_label("new_param2").tool_inputs.get("optional", False) is True
        assert self._latest_workflow.step_by_label("new_param2").position["top"] == 1
        assert self._latest_workflow.step_by_label("new_param2").position["left"] == 2

        assert len(self._latest_workflow.step_by_label("first_cat").inputs) == 1
        actions = [
            {
                "action_type": "disconnect",
                "input": {"label": "first_cat", "input_name": "input1"},
                "output": {"label": "new_label"},
            }
        ]
        self._refactor(actions)
        assert len(self._latest_workflow.step_by_label("first_cat").inputs) == 0

        actions = [
            {
                "action_type": "connect",
                "input": {"label": "first_cat", "input_name": "input1"},
                "output": {"label": "new_label"},
            }
        ]
        self._refactor(actions)
        assert len(self._latest_workflow.step_by_label("first_cat").inputs) == 1

        # Re-disconnect so we can test extract_input
        actions = [
            {
                "action_type": "disconnect",
                "input": {"label": "first_cat", "input_name": "input1"},
                "output": {"label": "new_label"},
            }
        ]
        self._refactor(actions)

        # try to create an input for first_cat/input1 automatically
        actions = [
            {
                "action_type": "extract_input",
                "input": {"label": "first_cat", "input_name": "input1"},
                "label": "extracted_input",
            }
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("extracted_input")
        assert len(self._latest_workflow.step_by_label("first_cat").inputs) == 1

        actions = [
            {
                "action_type": "update_output_label",
                "output": {"label": "first_cat", "output_name": "out_file1"},
                "output_label": "new_wf_out",
            }
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("first_cat").workflow_outputs[0].label == "new_wf_out"

    def test_extract_input_multiple_non_overlapping_positions(self):
        """Test that multiple extract_input actions create non-overlapping, properly positioned inputs."""
        # Create a workflow with multiple tool steps that have disconnected inputs
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  first_cat:
    tool_id: cat
    position:
      left: 230
      top: 10
  second_cat:
    tool_id: cat
    position:
      left: 450
      top: 10
  third_cat:
    tool_id: cat
    position:
      left: 230
      top: 150
""")

        # Extract inputs for all three tool steps in a single refactor operation
        actions: ActionsJson = [
            {
                "action_type": "extract_input",
                "input": {"label": "first_cat", "input_name": "input1"},
                "label": "input_1",
            },
            {
                "action_type": "extract_input",
                "input": {"label": "second_cat", "input_name": "input1"},
                "label": "input_2",
            },
            {
                "action_type": "extract_input",
                "input": {"label": "third_cat", "input_name": "input1"},
                "label": "input_3",
            },
        ]
        self._refactor(actions)

        # Verify all inputs were created
        input_1 = self._latest_workflow.step_by_label("input_1")
        input_2 = self._latest_workflow.step_by_label("input_2")
        input_3 = self._latest_workflow.step_by_label("input_3")

        assert input_1 is not None
        assert input_2 is not None
        assert input_3 is not None

        # Verify inputs are connected
        assert len(self._latest_workflow.step_by_label("first_cat").inputs) == 1
        assert len(self._latest_workflow.step_by_label("second_cat").inputs) == 1
        assert len(self._latest_workflow.step_by_label("third_cat").inputs) == 1

        # Verify positions are set
        assert input_1.position is not None
        assert input_2.position is not None
        assert input_3.position is not None

        # Verify all inputs have the same left position (leftmost column)
        assert input_1.position["left"] == input_2.position["left"] == input_3.position["left"]

        first_cat = self._latest_workflow.step_by_label("first_cat")
        second_cat = self._latest_workflow.step_by_label("second_cat")
        third_cat = self._latest_workflow.step_by_label("third_cat")

        # Verify inputs are to the left of all tool steps
        assert input_1.position["left"] < first_cat.position["left"]
        assert input_1.position["left"] < second_cat.position["left"]
        assert input_1.position["left"] < third_cat.position["left"]

        # Verify inputs are vertically stacked with 120px spacing
        # The actual top values will be normalized, but the spacing should be preserved
        assert input_2.position["top"] - input_1.position["top"] == 120
        assert input_3.position["top"] - input_2.position["top"] == 120

    def test_extract_input_avoids_existing_input_overlap(self):
        """Test that new inputs don't overlap with existing inputs."""
        # Create a workflow with an existing input and a tool step
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  existing_input:
    type: data
    position:
      left: 10
      top: 10
steps:
  first_cat:
    tool_id: cat
    in:
      input1: existing_input
    position:
      left: 230
      top: 10
  second_cat:
    tool_id: cat
    position:
      left: 450
      top: 10
""")

        # Disconnect second_cat and extract its input
        actions: ActionsJson = [
            {
                "action_type": "extract_input",
                "input": {"label": "second_cat", "input_name": "input1"},
                "label": "new_input",
            }
        ]
        self._refactor(actions)

        # Verify new input was created
        new_input = self._latest_workflow.step_by_label("new_input")
        existing_input = self._latest_workflow.step_by_label("existing_input")
        assert new_input is not None
        assert existing_input is not None

        # Both inputs should be in the same column (leftmost) new input should be
        # below the existing input to avoid overlap

        # Verify they're in the same column (same left position)
        assert new_input.position["left"] == existing_input.position["left"]

        # Verify the new input is positioned below the existing input
        # Should be at least 120px (VERTICAL_SPACING) apart
        assert new_input.position["top"] > existing_input.position["top"]
        assert new_input.position["top"] - existing_input.position["top"] >= 120

        # Verify both inputs are to the left of tool steps
        first_cat = self._latest_workflow.step_by_label("first_cat")
        second_cat = self._latest_workflow.step_by_label("second_cat")

        assert new_input.position["left"] < first_cat.position["left"]
        assert new_input.position["left"] < second_cat.position["left"]
        assert existing_input.position["left"] < first_cat.position["left"]
        assert existing_input.position["left"] < second_cat.position["left"]

    def test_basic_refactoring_types_dry_run(self):
        self.workflow_populator.upload_yaml_workflow(REFACTORING_SIMPLE_TEST)

        actions: ActionsJson = [
            {"action_type": "update_name", "name": "my cool new name"},
        ]
        response = self._dry_run(actions)
        assert response.workflow["name"] == "my cool new name"

        actions = [
            {"action_type": "update_annotation", "annotation": "my cool new annotation"},
        ]
        response = self._dry_run(actions)
        assert response.workflow["annotation"] == "my cool new annotation"

        actions = [
            {"action_type": "update_license", "license": "MIT"},
        ]
        response = self._dry_run(actions)
        assert response.workflow["license"] == "MIT"

        actions = [
            {"action_type": "update_creator", "creator": [{"class": "Person", "name": "Mary"}]},
        ]
        response = self._dry_run(actions)
        creator_list = response.workflow["creator"]
        assert isinstance(creator_list, list)
        creator = creator_list[0]
        assert creator["class"] == "Person"
        assert creator["name"] == "Mary"

        actions = [{"action_type": "update_report", "report": {"markdown": "my report..."}}]
        response = self._dry_run(actions)
        assert response.workflow["report"]["markdown"] == "my report..."

        actions = [
            {
                "action_type": "add_step",
                "type": "parameter_input",
                "label": "new_param",
                "tool_state": {"parameter_type": "text"},
                "position": {"left": 10, "top": 50},
            },
        ]
        response = self._dry_run(actions)
        workflow_dict = response.workflow
        assert _step_with_label(workflow_dict, "new_param")

        actions = [
            {
                "action_type": "update_output_label",
                "output": {"label": "first_cat", "output_name": "out_file1"},
                "output_label": "new_wf_out",
            }
        ]
        response = self._dry_run(actions)
        workflow_dict = response.workflow
        first_cat_step = _step_with_label(workflow_dict, "first_cat")
        assert first_cat_step["workflow_outputs"][0]["label"] == "new_wf_out"

    def test_refactoring_legacy_parameters(self):
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_randomlines_legacy_params")
        self.workflow_populator.create_workflow(wf)
        actions: ActionsJson = [
            {"action_type": "extract_untyped_parameter", "name": "seed"},
            {"action_type": "extract_untyped_parameter", "name": "num", "label": "renamed_num"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("seed").tool_inputs["parameter_type"] == "text"
        assert self._latest_workflow.step_by_label("renamed_num").tool_inputs["parameter_type"] == "integer"
        random_lines_state = self._latest_workflow.step_by_index(2).tool_inputs
        assert "num_lines" in random_lines_state
        num_lines = random_lines_state["num_lines"]
        assert isinstance(num_lines, dict)
        assert "__class__" in num_lines
        assert num_lines["__class__"] == "ConnectedValue"
        assert "seed_source" in random_lines_state
        seed_source = random_lines_state["seed_source"]
        assert isinstance(seed_source, dict)
        assert "seed" in seed_source
        seed = seed_source["seed"]
        assert isinstance(seed, dict)
        assert "__class__" in seed
        assert seed["__class__"] == "ConnectedValue"

        # cannot handle mixed, incompatible types on the inputs though
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_randomlines_legacy_params_mixed_types")
        self.workflow_populator.create_workflow(wf)
        actions = [
            {"action_type": "extract_untyped_parameter", "name": "mixed_param"},
        ]
        expected_exception = None
        try:
            self._refactor(actions)
        except Exception as e:
            expected_exception = e
        assert expected_exception
        assert "input types" in str(expected_exception)

    def test_refactoring_legacy_parameters_without_tool_state(self):
        # test parameters used in PJA without being used in tool state.
        # These will work fine with the simplified workflow UI, but should probably
        # be formalized and assigned a unique label and informative annotation.
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: test_input
    out:
      out_file1:
        rename: "${pja_only_param} name"
""")
        actions: ActionsJson = [
            {"action_type": "extract_untyped_parameter", "name": "pja_only_param"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("pja_only_param").tool_inputs["parameter_type"] == "text"

    def test_refactoring_legacy_parameters_without_tool_state_dry_run(self):
        # same as above but dry run...
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: test_input
    out:
      out_file1:
        rename: "${pja_only_param} name"
""")
        actions: ActionsJson = [
            {"action_type": "extract_untyped_parameter", "name": "pja_only_param"},
        ]
        response = self._dry_run(actions)
        new_step = _step_with_label(response.workflow, "pja_only_param")
        state_str = new_step["tool_state"]
        state = json.loads(state_str)
        assert state["parameter_type"] == "text"

    def test_refactoring_legacy_parameters_without_tool_state_relabel(self):
        # same thing as above, but apply relabeling and ensure PJA gets updated.
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: test_input
    out:
      out_file1:
        rename: "${pja_only_param} name"
""")
        actions: ActionsJson = [
            {"action_type": "extract_untyped_parameter", "name": "pja_only_param", "label": "new_label"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_label("new_label").tool_inputs["parameter_type"] == "text"
        pjas = self._latest_workflow.step_by_label("first_cat").post_job_actions
        assert len(pjas) == 1
        pja = pjas[0]
        assert "newname" in pja.action_arguments
        assert "${new_label}" in pja.action_arguments["newname"]

    def test_removing_unlabeled_workflow_outputs(self):
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_randomlines_legacy_params")
        self.workflow_populator.create_workflow(wf)
        only_step = self._latest_workflow.step_by_index(0)
        assert len(only_step.workflow_outputs) == 1
        actions: ActionsJson = [
            {"action_type": "remove_unlabeled_workflow_outputs"},
        ]
        self._refactor(actions)
        only_step = self._latest_workflow.step_by_index(0)
        assert len(only_step.workflow_outputs) == 0

    def test_fill_defaults_option(self):
        # this is a prereq for other state filling refactoring tests that
        # would be better in API tests for workflow import options but fill
        # defaults happens automatically on export, so this might only be
        # testable in an integration test currently.

        # populating a workflow with incomplete state...
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_two_random_lines")
        ts = json.loads(wf["steps"]["0"]["tool_state"])
        del ts["num_lines"]
        wf["steps"]["0"]["tool_state"] = json.dumps(ts)
        self.workflow_populator.create_workflow(wf, fill_defaults=False)
        first_step = self._latest_workflow.step_by_label("random1")
        assert "num_lines" not in first_step.tool_inputs

        self.workflow_populator.create_workflow(wf, fill_defaults=True)
        first_step = self._latest_workflow.step_by_label("random1")
        assert "num_lines" in first_step.tool_inputs
        assert json.loads(first_step.tool_inputs["num_lines"]) == 1

    def test_refactor_works_with_subworkflows(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        actions: ActionsJson = [
            {"action_type": "update_step_label", "step": {"label": "nested_workflow"}, "label": "new_nested_workflow"},
        ]
        self._refactor(actions)
        self._latest_workflow.step_by_label("new_nested_workflow")

    def test_refactor_works_with_incomplete_state(self):
        # populating a workflow with incomplete state...
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_two_random_lines")
        ts = json.loads(wf["steps"]["0"]["tool_state"])
        del ts["num_lines"]
        wf["steps"]["0"]["tool_state"] = json.dumps(ts)
        self.workflow_populator.create_workflow(wf, fill_defaults=False)

        assert self._latest_workflow.step_by_index(0).label == "random1"
        actions = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "random1_new"},
        ]
        self._refactor(actions)
        first_step = self._latest_workflow.step_by_label("random1_new")
        assert "num_lines" not in first_step.tool_inputs

    def test_refactor_works_with_missing_tools(self):
        # populating a workflow with incomplete state...
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_two_random_lines")
        wf["steps"]["1"]["tool_id"] = "random-missing"
        wf["steps"]["1"]["content_id"] = "random-missing"
        self.workflow_populator.create_workflow(wf, fill_defaults=False)

        assert self._latest_workflow.step_by_index(1).label == "random2"
        assert self._latest_workflow.step_by_index(1).tool_id == "random-missing"
        assert "num_lines" in self._latest_workflow.step_by_index(1).tool_inputs

        actions: ActionsJson = [
            {"action_type": "update_step_label", "step": {"order_index": 1}, "label": "random2_new"},
        ]
        self._refactor(actions)
        assert self._latest_workflow.step_by_index(1).label == "random2_new"
        assert "num_lines" in self._latest_workflow.step_by_index(1).tool_inputs

    def test_refactor_fill_step_defaults(self):
        self._load_two_random_lines_wf_with_missing_state()
        actions: ActionsJson = [
            {"action_type": "fill_step_defaults", "step": {"order_index": 0}},
        ]
        action_executions = self._refactor(actions).action_executions
        first_step = self._latest_workflow.step_by_label("random1")
        assert "num_lines" in first_step.tool_inputs
        assert len(action_executions) == 1
        action_execution = action_executions[0]
        assert len(action_execution.messages) == 1
        message = action_execution.messages[0]
        assert message.order_index == 0
        assert message.step_label == "random1"
        assert message.input_name == "num_lines"

        # ensure other step untouched...
        second_step = self._latest_workflow.step_by_label("random2")
        assert "num_lines" not in second_step.tool_inputs

    def test_refactor_accepts_dropped_conditional_values(self):
        for action in (
            {"action_type": "fill_step_defaults", "step": {"order_index": 0}},
            {"action_type": "upgrade_all_steps"},
        ):
            self.workflow_populator.upload_yaml_workflow(
                """
class: GalaxyWorkflow
steps:
  the_step:
    tool_id: gx_conditional_boolean
    state:
      conditional_parameter:
        integer_parameter: 5
""",
                client_convert=False,
                fill_defaults=False,
            )
            self._refactor([action])
            stored = self._latest_workflow.step_by_label("the_step").tool_inputs["conditional_parameter"]
            assert stored["test_parameter"] is False
            assert "integer_parameter" not in stored

    def test_refactor_fill_step_defaults_dry_run(self):
        self._load_two_random_lines_wf_with_missing_state()
        actions: ActionsJson = [
            {"action_type": "fill_step_defaults", "step": {"order_index": 0}},
        ]
        response = self._dry_run(actions)
        action_executions = response.action_executions
        assert len(action_executions) == 1
        action_execution = action_executions[0]
        assert len(action_execution.messages) == 1
        message = action_execution.messages[0]
        assert message.order_index == 0
        assert message.step_label == "random1"
        assert message.input_name == "num_lines"

        # TODO:
        # first_step = self._latest_workflow.step_by_label("random1")
        # assert "num_lines" in first_step.tool_inputs

        # ensure other step untouched...
        # second_step = self._latest_workflow.step_by_label("random2")
        # assert "num_lines" not in second_step.tool_inputs

    def test_refactor_fill_defaults(self):
        self._load_two_random_lines_wf_with_missing_state()
        actions: ActionsJson = [
            {"action_type": "fill_defaults"},
        ]
        action_executions = self._refactor(actions).action_executions

        first_step = self._latest_workflow.step_by_label("random1")
        assert "num_lines" in first_step.tool_inputs
        second_step = self._latest_workflow.step_by_label("random2")
        assert "num_lines" in second_step.tool_inputs

        assert len(action_executions) == 1
        action_execution = action_executions[0]
        assert len(action_execution.messages) == 2
        message = action_execution.messages[0]
        assert message.order_index == 0
        assert message.step_label == "random1"
        assert message.input_name == "num_lines"
        message = action_execution.messages[1]
        assert message.order_index == 1
        assert message.step_label == "random2"
        assert message.input_name == "num_lines"

    def test_tool_version_upgrade_no_state_change(self):
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: '0.1'
    state:
      inttest: 0
""")
        assert self._latest_workflow.step_by_label("the_step").tool_version == "0.1"
        actions: ActionsJson = [
            {"action_type": "upgrade_tool", "step": {"label": "the_step"}},
        ]
        # t = self._app.toolbox.get_tool("multiple_versions", tool_version="0.1")
        # assert t is not None
        # assert t.version == "0.1"
        action_executions = self._refactor(actions).action_executions
        assert len(action_executions) == 1
        assert len(action_executions[0].messages) == 0
        assert self._latest_workflow.step_by_label("the_step").tool_version == "0.2"

    def test_tool_version_upgrade_preserves_source_version(self):
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: '0.1'
    state:
      inttest: 0
""")
        actions: ActionsJson = [
            {"action_type": "upgrade_tool", "step": {"label": "the_step"}},
        ]
        self._dry_run(actions)
        self._app.model.session.expire_all()
        assert self._latest_workflow.step_by_label("the_step").tool_version == "0.1"

        self._refactor(actions)
        self._app.model.session.expire_all()
        stored_workflow = self._most_recent_stored_workflow
        assert len(stored_workflow.workflows) == 2
        # the source version keeps its steps
        assert stored_workflow.get_internal_version(0).step_by_label("the_step").tool_version == "0.1"
        assert stored_workflow.get_internal_version(1).step_by_label("the_step").tool_version == "0.2"

    def test_refactor_noop_of_imported_workflow_does_not_create_version(self):
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: '0.2'
    state:
      inttest: 0
""")
        sa_session = self._app.model.session
        # as set by a URL or TRS import
        self._latest_workflow.source_metadata = {"url": "https://example.org/the_workflow.ga"}
        sa_session.commit()
        name = self._most_recent_stored_workflow.name

        response = self._refactor([{"action_type": "update_name", "name": name}])
        assert not response.changed
        sa_session.expire_all()
        assert len(self._most_recent_stored_workflow.workflows) == 1

    def test_refactor_saves_only_the_new_version(self):
        # the comparison dry run build must not be committed alongside the real save
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_RUNTIME_PARAMETER)
        nested_stored_workflow = self._recent_stored_workflow(2)
        rename_output = [
            {
                "action_type": "update_output_label",
                "output": {"label": "random_lines", "output_name": "out_file1"},
                "output_label": "renamed_output",
            }
        ]
        self._refactor(rename_output, stored_workflow=nested_stored_workflow)
        sa_session = self._app.model.session
        sa_session.commit()

        def last_ids():
            classes = (
                StoredWorkflow,
                Workflow,
                WorkflowStep,
                WorkflowOutput,
                WorkflowStepConnection,
                PostJobAction,
                WorkflowStepAnnotationAssociation,
            )
            return [sa_session.scalar(select(func.max(clazz.id))) or 0 for clazz in classes]

        (
            stored_workflow_last_id,
            workflow_last_id,
            step_last_id,
            output_last_id,
            connection_last_id,
            pja_last_id,
            annotation_last_id,
        ) = last_ids()
        # drops the outer workflow output, since the new subworkflow no longer has it
        response = self._refactor([{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}}])
        assert response.changed
        sa_session.commit()
        new_workflow = self._latest_workflow
        steps = new_workflow.steps
        assert last_ids() == [
            stored_workflow_last_id,
            workflow_last_id + 1,
            step_last_id + len(steps),
            output_last_id + sum(len(step.workflow_outputs) for step in steps),
            connection_last_id + sum(len(step.input_connections) for step in steps),
            pja_last_id + sum(len(step.post_job_actions) for step in steps),
            annotation_last_id + sum(len(step.annotations) for step in steps),
        ]

    def test_refactor_of_annotated_subworkflow_step_saves_no_orphan_annotations(self):
        self.workflow_populator.upload_yaml_workflow(
            WORKFLOW_NESTED_SIMPLE.replace("  nested_workflow:\n", "  nested_workflow:\n    doc: the step annotation\n")
        )
        sa_session = self._app.model.session
        name = self._most_recent_stored_workflow.name

        def orphan_annotations():
            stmt = select(func.count(WorkflowStepAnnotationAssociation.id)).where(
                WorkflowStepAnnotationAssociation.workflow_step_id.is_(None)
            )
            return sa_session.scalar(stmt)

        assert orphan_annotations() == 0
        self._dry_run([{"action_type": "update_name", "name": f"{name} renamed"}])
        assert orphan_annotations() == 0
        response = self._refactor([{"action_type": "update_name", "name": f"{name} renamed"}])
        assert response.changed
        sa_session.commit()
        assert orphan_annotations() == 0
        sa_session.expire_all()
        new_step = self._latest_workflow.step_by_label("nested_workflow")
        assert [a.annotation for a in new_step.annotations] == ["the step annotation"]

    def test_subworkflow_upgrade_dry_run_writes_nothing(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_RUNTIME_PARAMETER)
        nested_stored_workflow = self._recent_stored_workflow(2)
        rename_output = [
            {
                "action_type": "update_output_label",
                "output": {"label": "random_lines", "output_name": "out_file1"},
                "output_label": "renamed_output",
            }
        ]
        self._refactor(rename_output, stored_workflow=nested_stored_workflow)
        response = self._dry_run([{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}}])
        assert response.changed

    def test_tool_version_upgrade_keeps_when_expression(self):
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  the_bool:
    type: boolean
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: '0.1'
    in:
      when: the_bool
    state:
      inttest: 0
    when: $(inputs.when)
""")
        assert self._latest_workflow.step_by_label("the_step").tool_version == "0.1"
        actions: ActionsJson = [
            {"action_type": "upgrade_tool", "step": {"label": "the_step"}},
        ]
        action_executions = self._refactor(actions).action_executions
        assert len(action_executions) == 1
        assert len(action_executions[0].messages) == 0
        step = self._latest_workflow.step_by_label("the_step")
        assert step.tool_version == "0.2"
        assert step.when_expression

    def test_tool_version_upgrade_state_added(self):
        self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  the_step:
    tool_id: multiple_versions_changes
    tool_version: '0.1'
    state:
      inttest: 0
""")
        assert self._latest_workflow.step_by_label("the_step").tool_version == "0.1"
        actions: ActionsJson = [
            {"action_type": "upgrade_tool", "step": {"label": "the_step"}, "tool_version": "0.2"},
        ]
        action_executions = self._refactor(actions).action_executions

        assert self._latest_workflow.step_by_label("the_step").tool_version == "0.2"

        assert len(action_executions) == 1
        messages = action_executions[0].messages
        assert len(messages) == 2
        message = messages[0]
        assert message.message_type == RefactorActionExecutionMessageTypeEnum.tool_state_adjustment
        assert message.order_index == 0
        assert message.step_label == "the_step"
        assert message.input_name == "floattest"

    def test_subworkflow_upgrade_simplest(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        # second oldest workflow will be the nested workflow, grab it and update...
        nested_stored_workflow = self._recent_stored_workflow(2)
        assert len(nested_stored_workflow.workflows) == 1

        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="1", num_lines_to="2")
        self._app.model.session.expunge(nested_stored_workflow)
        # ensure subworkflow updated properly...
        nested_stored_workflow = self._recent_stored_workflow(2)
        assert len(nested_stored_workflow.workflows) == 2
        updated_nested_step = nested_stored_workflow.latest_workflow.step_by_label("random_lines")
        assert updated_nested_step.tool_inputs["num_lines"] == "2"

        # we now have an nested workflow with a simple update, download
        # the target workflow and ensure it is pointing at the old version
        pre_upgrade_native = self._download_native(self._most_recent_stored_workflow)
        self._assert_nested_workflow_num_lines_is(pre_upgrade_native, "1")

        actions: ActionsJson = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}},
        ]
        response = self._dry_run(actions)
        action_executions = response.action_executions
        assert len(action_executions) == 1
        assert len(action_executions[0].messages) == 0

        action_executions = self._refactor(actions).action_executions
        assert len(action_executions) == 1
        assert len(action_executions[0].messages) == 0

        post_upgrade_native = self._download_native(self._most_recent_stored_workflow)
        self._assert_nested_workflow_num_lines_is(post_upgrade_native, "2")

    def test_subworkflow_upgrade_preserves_source_version(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        nested_stored_workflow = self._recent_stored_workflow(2)
        original_nested_workflow_id = nested_stored_workflow.latest_workflow.id
        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="1", num_lines_to="2")
        self._app.model.session.expunge(nested_stored_workflow)

        actions: ActionsJson = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}},
        ]
        self._refactor(actions)
        self._app.model.session.expire_all()
        stored_workflow = self._most_recent_stored_workflow
        assert len(stored_workflow.workflows) == 2
        source_step = stored_workflow.get_internal_version(0).step_by_label("nested_workflow")
        # the source version keeps its steps
        assert source_step.subworkflow.id == original_nested_workflow_id
        upgraded_step = stored_workflow.get_internal_version(1).step_by_label("nested_workflow")
        assert upgraded_step.subworkflow.id != original_nested_workflow_id

    def test_subworkflow_upgrade_specified(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        # second oldest workflow will be the nested workflow, grab it and update...
        nested_stored_workflow = self._recent_stored_workflow(2)

        # create two versions so we can test jumping to the middle one...
        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="1", num_lines_to="20")
        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="20", num_lines_to="30")
        self._app.model.session.expunge(nested_stored_workflow)
        # ensure subworkflow updated properly...
        nested_stored_workflow = self._recent_stored_workflow(2)
        assert len(nested_stored_workflow.workflows) == 3
        actions = self._upgrade_subworkflow_to("nested_workflow", nested_stored_workflow.workflows[1])
        action_executions = self._dry_run(actions).action_executions
        assert len(action_executions) == 1
        assert len(action_executions[0].messages) == 0

        action_executions = self._refactor(actions).action_executions
        assert len(action_executions) == 1
        assert len(action_executions[0].messages) == 0
        post_upgrade_native = self._download_native(self._most_recent_stored_workflow)
        self._assert_nested_workflow_num_lines_is(post_upgrade_native, "20")

    def test_subworkflow_upgrade_to_workflow_using_a_missing_tool(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_OUTPUT)
        stored_workflow = self._most_recent_stored_workflow
        self.workflow_populator.upload_yaml_workflow(SUBWORKFLOW_WITH_MISSING_TOOL)
        replacement = self._most_recent_stored_workflow.latest_workflow
        actions = self._upgrade_subworkflow_to("nested_workflow", replacement)
        action_executions = self._refactor(actions, stored_workflow=stored_workflow).action_executions
        assert action_executions[0].messages == []
        self._app.model.session.expire_all()
        workflow = stored_workflow.latest_workflow
        nested_step = workflow.step_by_label("nested_workflow")
        assert nested_step.subworkflow.id == replacement.id
        [inner_connection] = nested_step.input_connections
        assert inner_connection.input_subworkflow_step.label == "inner_input"
        assert inner_connection.output_step.label == "first_cat"
        assert [o.label for o in nested_step.workflow_outputs] == ["nested_output"]
        second_cat_connections = workflow.step_by_label("second_cat").input_connections
        assert {(c.input_name, c.output_step.label, c.output_name) for c in second_cat_connections} == {
            ("input1", "nested_workflow", "workflow_output"),
            ("queries_0|input2", "nested_workflow", "workflow_output"),
        }

    def test_subworkflow_upgrade_keeps_connections_when_inputs_are_reordered(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_TWO_INPUTS)
        stored_workflow = self._most_recent_stored_workflow
        self.workflow_populator.upload_yaml_workflow(SUBWORKFLOW_REORDERED_INPUTS)
        replacement = self._most_recent_stored_workflow.latest_workflow
        actions = self._upgrade_subworkflow_to("nested_workflow", replacement)
        self._refactor(actions, stored_workflow=stored_workflow)
        self._app.model.session.expire_all()
        connections = stored_workflow.latest_workflow.step_by_label("nested_workflow").input_connections
        assert {c.input_name: c.input_subworkflow_step.label for c in connections} == {
            "first": "first",
            "second": "second",
        }
        dataset_populator = self.workflow_populator.dataset_populator
        history_id = dataset_populator.new_history()
        inputs = {
            label: {"src": "hda", "id": dataset_populator.new_dataset(history_id, content=content, wait=True)["id"]}
            for label, content in (("outer_a", "a\n"), ("outer_b", "b\n"))
        }
        workflow_id = self._app.security.encode_id(stored_workflow.id)
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs=inputs, inputs_by="name"
        )
        self.workflow_populator.wait_for_workflow(workflow_id, invocation_id, history_id)
        assert dataset_populator.get_history_dataset_content(history_id) == "a\nb\n"

    def test_subworkflow_upgrade_to_version(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        nested_stored_workflow = self._recent_stored_workflow(2)
        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="1", num_lines_to="20")
        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="20", num_lines_to="30")

        actions: ActionsJson = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "version": 1},
        ]
        action_executions = self._dry_run(actions).action_executions
        assert action_executions[0].messages == []
        self._refactor(actions)
        self._assert_nested_workflow_num_lines_is(self._download_native(), "20")

        actions = [{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "version": 0}]
        self._refactor(actions)
        self._assert_nested_workflow_num_lines_is(self._download_native(), "1")

    def test_subworkflow_upgrade_recursive(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_DOUBLY_NESTED)
        outer_stored_workflow = self._most_recent_stored_workflow
        middle_stored_workflow = self._subworkflow(
            outer_stored_workflow.latest_workflow, "middle_workflow"
        ).stored_workflow
        inner_stored_workflow = self._subworkflow(
            middle_stored_workflow.latest_workflow, "nested_workflow"
        ).stored_workflow
        self._increment_nested_workflow_version(inner_stored_workflow, num_lines_from="1", num_lines_to="2")
        self._app.model.session.expire_all()

        # the middle workflow is at its newest version already
        upgrade: ActionsJson = [{"action_type": "upgrade_subworkflow", "step": {"label": "middle_workflow"}}]
        assert not self._refactor(upgrade).changed

        recursive_upgrade = [{**upgrade[0], "recursive": True}]
        assert self._dry_run(recursive_upgrade).changed
        response = self._refactor(recursive_upgrade)
        assert response.changed
        assert response.action_executions[0].messages == []

        self._app.model.session.expire_all()
        assert len(middle_stored_workflow.workflows) == 2
        upgraded_middle = self._subworkflow(outer_stored_workflow.latest_workflow, "middle_workflow")
        assert upgraded_middle.id == middle_stored_workflow.latest_workflow.id
        assert self._subworkflow(upgraded_middle, "nested_workflow").id == inner_stored_workflow.latest_workflow.id
        assert not self._refactor(recursive_upgrade).changed

    def test_subworkflow_upgrade_recursive_saves_nothing_for_tool_substitutions_alone(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_DOUBLY_NESTED)
        outer_stored_workflow = self._most_recent_stored_workflow
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        target_stored_workflow = self._most_recent_stored_workflow
        target_workflow = target_stored_workflow.latest_workflow
        target_workflow.step_by_label("first_cat").tool_version = "0.1"
        self._app.model.session.commit()

        actions: ActionsJson = [
            {
                "action_type": "upgrade_subworkflow",
                "step": {"label": "middle_workflow"},
                "content_id": self._app.security.encode_id(target_workflow.id),
                "recursive": True,
            }
        ]
        self._refactor(actions, stored_workflow=outer_stored_workflow)
        self._app.model.session.expire_all()
        assert len(target_stored_workflow.workflows) == 1

    def test_subworkflow_upgrade_recursive_saves_nothing_when_a_later_action_fails(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_DOUBLY_NESTED)
        outer_stored_workflow = self._most_recent_stored_workflow
        middle_stored_workflow = self._subworkflow(
            outer_stored_workflow.latest_workflow, "middle_workflow"
        ).stored_workflow
        inner_stored_workflow = self._subworkflow(
            middle_stored_workflow.latest_workflow, "nested_workflow"
        ).stored_workflow
        self._increment_nested_workflow_version(inner_stored_workflow, num_lines_from="1", num_lines_to="2")
        self._app.model.session.expire_all()

        actions: ActionsJson = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "middle_workflow"}, "recursive": True},
            {"action_type": "upgrade_subworkflow", "step": {"label": "middle_workflow"}, "trs_version_id": "v0.2"},
        ]
        with pytest.raises(RequestParameterInvalidException, match="not imported from a TRS server"):
            self._refactor(actions, stored_workflow=outer_stored_workflow)
        self._app.model.session.expire_all()
        assert len(middle_stored_workflow.workflows) == 1
        assert len(outer_stored_workflow.workflows) == 1

    def test_subworkflow_upgrade_recursive_rejects_cycles(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        outer_stored_workflow = self._most_recent_stored_workflow
        nested_stored_workflow = self._subworkflow(
            outer_stored_workflow.latest_workflow, "nested_workflow"
        ).stored_workflow
        # the nested workflow's newest version runs the outer workflow
        with self._export_for_update(nested_stored_workflow) as nested_dict:
            nested_dict["steps"][str(len(nested_dict["steps"]))] = {
                "id": len(nested_dict["steps"]),
                "type": "subworkflow",
                "label": "outer_again",
                "content_id": self._app.security.encode_id(outer_stored_workflow.latest_workflow.id),
                "input_connections": {},
                "position": {"left": 0, "top": 0},
                "workflow_outputs": [],
            }
        self._app.model.session.expire_all()

        upgrade: ActionsJson = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "recursive": True}
        ]
        with pytest.raises(RequestParameterInvalidException, match="contains itself"):
            self._refactor(upgrade, stored_workflow=outer_stored_workflow)

    def test_subworkflow_upgrade_trs_version(self):
        with self._fake_trs():
            self.workflow_populator.create_workflow(self._outer_workflow_with_trs_subworkflow("v0.1"))
            stored_workflow = self._most_recent_stored_workflow
            imported_v1 = self._subworkflow(stored_workflow.latest_workflow, "nested_workflow")
            assert imported_v1.source_metadata
            assert imported_v1.source_metadata["trs_version_id"] == "v0.1"
            upgrade: ActionsJson = [{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}}]

            user_id = stored_workflow.user.id
            count = self._stored_workflow_count(user_id)
            response = self._refactor(upgrade, stored_workflow=stored_workflow, dry_run=True)
            assert response.changed
            assert self._stored_workflow_count(user_id) == count

            response = self._refactor(upgrade, stored_workflow=stored_workflow)
            assert response.changed
            assert response.action_executions[0].messages == []
            self._app.model.session.expire_all()
            imported_v2 = self._manager.get_workflow_by_trs_id_and_version(FAKE_TRS_TOOL_ID, "v0.2", user_id=user_id)
            assert imported_v2 is not None
            assert imported_v2.hidden
            upgraded = self._subworkflow(stored_workflow.latest_workflow, "nested_workflow")
            assert upgraded.id == imported_v2.latest_workflow.id
            assert upgraded.source_metadata
            assert upgraded.source_metadata["trs_url"] == FAKE_TRS_SERVER.get_trs_url(FAKE_TRS_TOOL_ID, "v0.2")
            nested_step = _step_with_label(self._download_native(stored_workflow), "nested_workflow")
            assert json.loads(nested_step["subworkflow"]["steps"]["1"]["tool_state"])["num_lines"] == "2"
            linked = self.workflow_populator.download_workflow(
                self._app.security.encode_id(stored_workflow.id), preserve_external_subworkflow_links=True
            )
            nested_step = _step_with_label(linked, "nested_workflow")
            assert nested_step["content_source"] == "trs_url"
            assert nested_step["content_id"] == FAKE_TRS_SERVER.get_trs_url(FAKE_TRS_TOOL_ID, "v0.2")

            # nothing newer to move to
            assert not self._refactor(upgrade, stored_workflow=stored_workflow).changed

            # back to the first version, reusing its import
            self._refactor([{**upgrade[0], "trs_version_id": "v0.1"}], stored_workflow=stored_workflow)
            self._app.model.session.expire_all()
            assert self._subworkflow(stored_workflow.latest_workflow, "nested_workflow").id == imported_v1.id

    @pytest.mark.parametrize("failing_call", ["get_versions", "get_version_descriptor"])
    def test_subworkflow_upgrade_keeps_trs_version_when_server_is_down(self, failing_call):
        with self._fake_trs():
            self.workflow_populator.create_workflow(self._outer_workflow_with_trs_subworkflow("v0.1"))
        stored_workflow = self._most_recent_stored_workflow
        imported = self._subworkflow(stored_workflow.latest_workflow, "nested_workflow")

        def unreachable(server, *args, **kwd):
            raise UpstreamProxyError("TRS server could not be reached.")

        with (
            self._fake_trs(),
            mock.patch.object(TrsServer, failing_call, unreachable),
            # imports from earlier tests would otherwise be reused
            mock.patch.object(self._manager, "get_workflow_by_trs_id_and_version", return_value=None),
        ):
            response = self._refactor(
                [{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}}],
                stored_workflow=stored_workflow,
            )
        assert not response.changed
        (message,) = response.action_executions[0].messages
        assert message.message_type == RefactorActionExecutionMessageTypeEnum.subworkflow_versions_unavailable
        assert message.step_label == "nested_workflow"
        self._app.model.session.expire_all()
        assert self._subworkflow(stored_workflow.latest_workflow, "nested_workflow").id == imported.id

    def test_upgrade_all_steps_keeps_trs_release(self):
        with self._fake_trs():
            self.workflow_populator.create_workflow(self._outer_workflow_with_trs_subworkflow("v0.1"))
        stored_workflow = self._most_recent_stored_workflow
        imported = self._subworkflow(stored_workflow.latest_workflow, "nested_workflow")

        with self._fake_trs(), mock.patch.object(TrsServer, "get_versions") as get_versions:
            response = self._refactor([{"action_type": "upgrade_all_steps"}], stored_workflow=stored_workflow)
        get_versions.assert_not_called()
        assert response.action_executions[0].messages == []
        self._app.model.session.expire_all()
        assert self._subworkflow(stored_workflow.latest_workflow, "nested_workflow").id == imported.id

    def test_subworkflow_versions_lists_trs_versions(self):
        with self._fake_trs():
            self.workflow_populator.create_workflow(self._outer_workflow_with_trs_subworkflow("v0.1"))
            subworkflow = self._subworkflow(self._latest_workflow, "nested_workflow")
            response = self._get(
                f"workflows/{self._app.security.encode_id(subworkflow.id)}/subworkflow_versions?instance=true"
            )
        response.raise_for_status()
        versions = response.json()
        assert versions["current_version"] == 0
        assert len(versions["versions"]) == 1
        assert versions["trs_tool_id"] == FAKE_TRS_TOOL_ID
        assert versions["trs_version_id"] == "v0.1"
        assert [v["trs_version_id"] for v in versions["trs_versions"]] == ["v0.2", "v0.1", "main"]
        assert versions["trs_upgrade_version_id"] == "v0.2"
        assert versions["trs_error"] is None

    def test_subworkflow_upgrade_trs_version_of_stored_subworkflow(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        actions: ActionsJson = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "trs_version_id": "v0.2"}
        ]
        with pytest.raises(RequestParameterInvalidException, match="not imported from a TRS server"):
            self._refactor(actions)

    def _assert_replaced_with_trs_import(self, target: dict[str, Any], trs_version_id: str):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        stored_workflow = self._most_recent_stored_workflow
        actions: ActionsJson = [{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, **target}]
        user_id = stored_workflow.user_id
        with self._fake_trs():
            count = self._stored_workflow_count(user_id)
            assert self._refactor(actions, stored_workflow=stored_workflow, dry_run=True).workflow
            assert self._stored_workflow_count(user_id) == count
            self._refactor(actions, stored_workflow=stored_workflow)
        self._app.model.session.expire_all()
        imported = self._manager.get_workflow_by_trs_id_and_version(FAKE_TRS_TOOL_ID, trs_version_id, user_id=user_id)
        assert imported is not None and imported.hidden
        assert self._subworkflow(stored_workflow.latest_workflow, "nested_workflow").stored_workflow == imported
        assert imported.latest_workflow.source_metadata["trs_url"] == FAKE_TRS_SERVER.get_trs_url(
            FAKE_TRS_TOOL_ID, trs_version_id
        )

    def test_replace_subworkflow_with_trs_id(self):
        self._assert_replaced_with_trs_import(
            {"trs_server": "dockstore", "trs_tool_id": FAKE_TRS_TOOL_ID, "trs_version_id": "v0.2"}, "v0.2"
        )

    def test_replace_subworkflow_with_trs_url(self):
        self._assert_replaced_with_trs_import({"url": FAKE_TRS_SERVER.get_trs_url(FAKE_TRS_TOOL_ID, "v0.1")}, "v0.1")

    def test_replace_subworkflow_with_unknown_trs_server(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        actions: ActionsJson = [
            {
                "action_type": "upgrade_subworkflow",
                "step": {"label": "nested_workflow"},
                "trs_server": "not-configured",
                "trs_tool_id": FAKE_TRS_TOOL_ID,
                "trs_version_id": "v0.2",
            }
        ]
        with pytest.raises(RequestParameterInvalidException, match="Unknown TRS server"):
            self._refactor(actions)

    def test_replace_subworkflow_with_github_file_link(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        stored_workflow = self._most_recent_stored_workflow
        raw_url = "https://raw.githubusercontent.com/example/workflows/main/qc.gxwf.yml"
        actions: ActionsJson = [
            {
                "action_type": "upgrade_subworkflow",
                "step": {"label": "nested_workflow"},
                "url": "https://github.com/example/workflows/blob/main/qc.gxwf.yml",
            }
        ]
        with (
            mock.patch("galaxy.managers.workflows.validate_uri_access") as validate_uri_access,
            mock.patch(
                "galaxy.managers.workflows.stream_url_to_str", return_value=TRS_SUBWORKFLOW.format(num_lines=5)
            ) as stream_url_to_str,
        ):
            self._refactor(actions, stored_workflow=stored_workflow)
        assert validate_uri_access.call_args.args[0] == raw_url
        assert stream_url_to_str.call_args.args[0] == raw_url
        self._app.model.session.expire_all()
        imported = self._subworkflow(stored_workflow.latest_workflow, "nested_workflow")
        assert imported.source_metadata
        assert imported.source_metadata["url"] == raw_url
        assert imported.stored_workflow.hidden

    def test_subworkflow_upgrade_connection_input_dropped(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)

        nested_stored_workflow = self._recent_stored_workflow(2)
        actions = [
            {"action_type": "update_step_label", "step": {"label": "inner_input"}, "label": "renamed_inner_input"},
        ]
        self._refactor(actions, stored_workflow=nested_stored_workflow)

        actions = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}},
        ]
        action_executions = self._refactor(actions).action_executions
        native_dict = self._download_native()
        nested_step = _step_with_label(native_dict, "nested_workflow")
        # order_index of subworkflow shifts down from "2" because it has no
        # inbound inputs
        assert nested_step["subworkflow"]["steps"]["0"]["label"] == "renamed_inner_input"
        assert len(action_executions) == 1
        messages = action_executions[0].messages
        assert len(messages) == 1

        message = messages[0]
        assert message.message_type == RefactorActionExecutionMessageTypeEnum.connection_drop_forced
        assert message.order_index == 2
        assert message.step_label == "nested_workflow"
        assert message.input_name == "inner_input"
        assert message.from_step_label == "first_cat"
        assert message.from_order_index == 1
        assert message.output_name == "out_file1"

    def test_subworkflow_upgrade_connection_output_dropped(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)

        nested_stored_workflow = self._recent_stored_workflow(2)
        actions = [
            {
                "action_type": "update_output_label",
                "output": {"label": "random_lines", "output_name": "out_file1"},
                "output_label": "renamed_output",
            }
        ]
        self._refactor(actions, stored_workflow=nested_stored_workflow)

        actions = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}},
        ]
        action_executions = self._refactor(actions).action_executions
        assert len(action_executions) == 1
        messages = action_executions[0].messages

        # it was connected to two inputs on second_cat step
        assert len(messages) == 2
        for message in messages:
            assert message.message_type == RefactorActionExecutionMessageTypeEnum.connection_drop_forced
            assert message.order_index == 3
            assert message.step_label == "second_cat"
            assert message.input_name in ["input1", "queries_0|input2"]
            assert message.from_step_label == "nested_workflow"
            assert message.from_order_index == 2
            assert message.output_name == "workflow_output"

    def test_subworkflow_upgrade_output_label_dropped(self):
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_RUNTIME_PARAMETER)

        nested_stored_workflow = self._recent_stored_workflow(2)
        actions = [
            {
                "action_type": "update_output_label",
                "output": {"label": "random_lines", "output_name": "out_file1"},
                "output_label": "renamed_output",
            }
        ]
        self._refactor(actions, stored_workflow=nested_stored_workflow)

        actions = [
            {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}},
        ]
        action_executions = self._refactor(actions).action_executions
        assert len(action_executions) == 1
        messages = action_executions[0].messages
        assert len(messages) == 1

        message = messages[0]
        assert message.message_type == RefactorActionExecutionMessageTypeEnum.workflow_output_drop_forced
        assert message.order_index == 1
        assert message.step_label == "nested_workflow"
        assert message.output_name == "workflow_output"
        assert message.output_label == "outer_output"
        assert not _step_with_label(self._download_native(), "nested_workflow")["workflow_outputs"]

    def test_upgrade_all_steps(self):
        self.install_repository("iuc", "compose_text_param", "feb3acba1e0a")  # 0.1.0
        self.install_repository("iuc", "compose_text_param", "e188c9826e0f")  # 0.1.1
        self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_WITH_MULTIPLE_VERSIONS_TOOL)
        nested_stored_workflow = self._recent_stored_workflow(2)
        assert self._latest_workflow.step_by_label("tool_update_step").tool_version == "0.1"
        updated_nested_step = nested_stored_workflow.latest_workflow.step_by_label("random_lines")
        assert updated_nested_step.tool_inputs["num_lines"] == "1"

        self._increment_nested_workflow_version(nested_stored_workflow, num_lines_from="1", num_lines_to="2")
        self._app.model.session.expunge(nested_stored_workflow)
        # ensure subworkflow updated properly...
        nested_stored_workflow = self._recent_stored_workflow(2)
        assert len(nested_stored_workflow.workflows) == 2
        actions = [
            {"action_type": "upgrade_all_steps"},
        ]
        action_executions = self._refactor(actions).action_executions
        assert self._latest_workflow.step_by_label("tool_update_step").tool_version == "0.2"
        nested_stored_workflow = self._recent_stored_workflow(2)
        updated_nested_step = nested_stored_workflow.latest_workflow.step_by_label("random_lines")
        assert updated_nested_step.tool_inputs["num_lines"] == "2"
        assert self._latest_workflow.step_by_label("compose_text_param").tool_version == "0.1.1"
        assert (
            self._latest_workflow.step_by_label("compose_text_param").tool_id
            == "toolshed.g2.bx.psu.edu/repos/iuc/compose_text_param/compose_text_param/0.1.1"
        )

        assert len(action_executions) == 1
        messages = action_executions[0].messages
        assert len(messages) == 1
        message = messages[0]
        assert message.message_type == RefactorActionExecutionMessageTypeEnum.connection_drop_forced
        assert message.order_index == 2
        assert message.step_label == "tool_update_step"
        assert message.output_name == "output"

    def _upgrade_subworkflow_to(self, label: str, workflow: Workflow) -> ActionsJson:
        return [
            {
                "action_type": "upgrade_subworkflow",
                "step": {"label": label},
                "content_id": self._app.security.encode_id(workflow.id),
            }
        ]

    def _download_native(self, workflow=None):
        workflow = workflow or self._most_recent_stored_workflow
        workflow_id = self._app.security.encode_id(workflow.id)
        return self.workflow_populator.download_workflow(workflow_id)

    @staticmethod
    def _subworkflow(workflow: Workflow, label: str) -> Workflow:
        subworkflow = workflow.step_by_label(label).subworkflow
        assert subworkflow
        return subworkflow

    @contextlib.contextmanager
    def _fake_trs(self):
        def get_versions(server, tool_id, **kwd):
            assert tool_id == FAKE_TRS_TOOL_ID
            return [{"id": f"{tool_id}:{name}", "name": name} for name in FAKE_TRS_VERSIONS]

        def get_version_descriptor(server, tool_id, version_id, **kwd):
            assert tool_id == FAKE_TRS_TOOL_ID
            return TRS_SUBWORKFLOW.format(num_lines=FAKE_TRS_VERSIONS[version_id])

        with (
            mock.patch.object(TrsServer, "get_versions", get_versions),
            mock.patch.object(TrsServer, "get_version_descriptor", get_version_descriptor),
        ):
            yield

    @staticmethod
    def _outer_workflow_with_trs_subworkflow(trs_version_id: str) -> dict[str, Any]:
        return {
            "a_galaxy_workflow": "true",
            "format-version": "0.1",
            "name": "Outer Workflow",
            "annotation": "",
            "steps": {
                "0": {
                    "type": "data_input",
                    "id": 0,
                    "label": "outer_input",
                    "tool_state": json.dumps({"name": "outer_input"}),
                    "input_connections": {},
                    "annotation": "",
                },
                "1": {
                    "type": "subworkflow",
                    "id": 1,
                    "label": "nested_workflow",
                    "content_source": "trs_url",
                    "content_id": FAKE_TRS_SERVER.get_trs_url(FAKE_TRS_TOOL_ID, trs_version_id),
                    "input_connections": {"inner_input": {"id": 0, "output_name": "output"}},
                    "annotation": "",
                },
            },
        }

    @contextlib.contextmanager
    def _export_for_update(self, workflow):
        workflow_id = self._app.security.encode_id(workflow.id)
        with self.workflow_populator.export_for_update(workflow_id) as workflow_object:
            yield workflow_object

    def _stored_workflow_count(self, user_id: int) -> int:
        stmt = select(func.count(StoredWorkflow.id)).where(StoredWorkflow.user_id == user_id)
        return self._app.model.session.execute(stmt).scalar_one()

    def _refactor(self, actions: list[dict[str, Any]], stored_workflow=None, dry_run=False, style="ga"):
        stmt = select(User).order_by(User.id.desc()).limit(1)
        user = self._app.model.session.execute(stmt).scalar_one()
        mock_trans = MockTrans(self._app, user)

        app = self._app
        original_url_for = app.url_for

        def url_for(*args, **kwd):
            return ""

        app.url_for = url_for
        try:
            return self._manager.refactor(
                mock_trans,
                stored_workflow or self._most_recent_stored_workflow,
                RefactorRequest(actions=actions, dry_run=dry_run, style=style),
            )
        finally:
            app.url_for = original_url_for

    def _dry_run(self, actions: ActionsJson, stored_workflow=None):
        # Do a bunch of checks to ensure nothing workflow related was written to the database
        # or even added to the sa_session.
        sa_session = self._app.model.session
        sa_session.commit()

        sw_update_time = self._model_last_time(StoredWorkflow)
        assert sw_update_time
        w_update_time = self._model_last_time(Workflow)
        assert w_update_time
        ws_last_id = self._model_last_id(WorkflowStep)
        assert ws_last_id
        wsc_last_id = self._model_last_id(WorkflowStepConnection)
        pja_last_id = self._model_last_id(PostJobAction)
        pjaa_last_id = self._model_last_id(PostJobActionAssociation)
        wo_last_id = self._model_last_id(WorkflowOutput)

        response = self._refactor(actions, stored_workflow=stored_workflow, dry_run=True)
        sa_session.commit()
        assert sw_update_time == self._model_last_time(StoredWorkflow)
        assert w_update_time == self._model_last_time(Workflow)
        assert ws_last_id == self._model_last_id(WorkflowStep)
        assert wsc_last_id == self._model_last_id(WorkflowStepConnection)
        assert pja_last_id == self._model_last_id(PostJobAction)
        assert pjaa_last_id == self._model_last_id(PostJobActionAssociation)
        assert wo_last_id == self._model_last_id(WorkflowOutput)

        return response

    def _model_last_time(self, clazz):
        stmt = select(clazz).order_by(clazz.update_time.desc()).limit(1)
        obj = self._app.model.session.execute(stmt).unique().scalar_one()
        return obj.update_time

    def _model_last_id(self, clazz):
        stmt = select(clazz).order_by(clazz.id.desc()).limit(1)
        obj = self._app.model.session.execute(stmt).scalar_one_or_none()
        return obj.id if obj else None

    @property
    def _manager(self):
        return self._app.workflow_contents_manager

    @property
    def _most_recent_stored_workflow(self):
        return self._recent_stored_workflow(1)

    def _recent_stored_workflow(self, n=1):
        app = self._app
        stmt = select(StoredWorkflow).order_by(StoredWorkflow.id.desc()).limit(n)
        return app.model.session.scalars(stmt).unique().all()[-1]

    @property
    def _latest_workflow(self):
        return self._most_recent_stored_workflow.latest_workflow

    def _increment_nested_workflow_version(self, nested_stored_workflow, num_lines_from="1", num_lines_to="2"):
        # increment nested workflow from WORKFLOW_NESTED_SIMPLE with
        # new num_lines in the tool state of the random_lines1 step.
        with self._export_for_update(nested_stored_workflow) as native_workflow_dict:
            tool_step = native_workflow_dict["steps"]["1"]
            assert tool_step["type"] == "tool"
            assert tool_step["tool_id"] == "random_lines1"
            tool_state_json = tool_step["tool_state"]
            tool_state = json.loads(tool_state_json)
            assert tool_state["num_lines"] == num_lines_from
            tool_state["num_lines"] = num_lines_to
            tool_step["tool_state"] = json.dumps(tool_state)

    def _assert_nested_workflow_num_lines_is(self, native_dict, num_lines):
        # assuming native_dict is the .ga representation of WORKFLOW_NESTED_SIMPLE,
        # or some update created with _increment_nested_workflow_version, assert
        # the nested num_lines step is as specified
        target_out_step = native_dict["steps"]["2"]
        assert "subworkflow" in target_out_step
        target_subworkflow = target_out_step["subworkflow"]
        target_state_json = target_subworkflow["steps"]["1"]["tool_state"]
        target_state = json.loads(target_state_json)
        assert target_state["num_lines"] == num_lines

    def _load_two_random_lines_wf_with_missing_state(self):
        wf = self.workflow_populator.load_workflow_from_resource("test_workflow_two_random_lines")
        ts = json.loads(wf["steps"]["0"]["tool_state"])
        del ts["num_lines"]
        wf["steps"]["0"]["tool_state"] = json.dumps(ts)
        wf["steps"]["1"]["tool_state"] = json.dumps(ts)
        self.workflow_populator.create_workflow(wf, fill_defaults=False)

        first_step = self._latest_workflow.step_by_label("random1")
        assert "num_lines" not in first_step.tool_inputs
        second_step = self._latest_workflow.step_by_label("random2")
        assert "num_lines" not in second_step.tool_inputs


def _step_with_label(native_dict, label):
    for step_dict in native_dict["steps"].values():
        if step_dict.get("label") == label:
            return step_dict
    raise AssertionError(f"Failed to find step with label {label}")


class TestCachedWorkflowUpgradeAllSteps(
    integration_util.CachedToolBoxIntegrationMixin,
    integration_util.IntegrationTestCase,
    UsesShedApi,
):
    """Cached regression for the workflow-upgrade failure seen in dispatch runs."""

    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    _export_for_update = TestWorkflowRefactoringIntegration._export_for_update
    _refactor = TestWorkflowRefactoringIntegration._refactor
    _manager = TestWorkflowRefactoringIntegration._manager
    _most_recent_stored_workflow = TestWorkflowRefactoringIntegration._most_recent_stored_workflow
    _recent_stored_workflow = TestWorkflowRefactoringIntegration._recent_stored_workflow
    _latest_workflow = TestWorkflowRefactoringIntegration._latest_workflow
    _increment_nested_workflow_version = TestWorkflowRefactoringIntegration._increment_nested_workflow_version

    def test_upgrade_all_steps(self):
        # Rerun only the upgrade-all regression against the cached toolbox.
        eager_case = cast(TestWorkflowRefactoringIntegration, self)
        TestWorkflowRefactoringIntegration.test_upgrade_all_steps(eager_case)


class MockTrans(ProvidesAppContext):
    def __init__(self, app, user):
        self._app = app
        self.user = user
        self.history = None
        self.workflow_building_mode = workflow_building_modes.ENABLED
        self.tag_handler = app.tag_handler
        self._short_term_cache: dict[tuple[Hashable, ...], Any] = {}

    def get_user(self):
        return self.user

    @property
    def user_is_admin(self) -> bool:
        return False

    @property
    def galaxy_session(self):
        return None

    @property
    def app(self):
        return self._app

    @property
    def url_builder(self) -> None:
        return None
