from typing import cast

import pytest

from galaxy import model
from galaxy.util.unittest import TestCase
from galaxy.workflow import modules
from galaxy.workflow.run import (
    ModuleInjector,
    WorkflowProgress,
)
from .workflow_support import (
    expression_json_hda,
    MockApp,
    MockTrans,
    yaml_to_model,
)

TEST_WORKFLOW_YAML = """
steps:
  - type: "data_input"
    tool_inputs: {"name": "input1"}
    label: "input1"
  - type: "data_input"
    tool_inputs: {"name": "input2"}
  - type: "tool"
    tool_id: "cat1"
    inputs:
      "input1":
        connections:
        - "@output_step": 0
          output_name: "output"
  - type: "tool"
    tool_id: "cat1"
    inputs:
      input1:
        connections:
        - "@output_step": 0
          output_name: "output"
  - type: "tool"
    tool_id: "cat1"
    inputs:
      "input1":
        connections:
        - "@output_step": 2
          output_name: "out_file1"
"""

TEST_SUBWORKFLOW_YAML = """
steps:
  - type: "data_input"
    tool_inputs: {"name": "outer_input"}
  - type: "subworkflow"
    subworkflow:
       steps:
          - type: "data_input"
            tool_inputs: {"name": "inner_input"}
          - type: "tool"
            tool_id: "cat1"
            inputs:
              "input1":
                  connections:
                  - "@output_step": 0
                    output_name: "output"
    inputs:
      inner_input:
        connections:
        - "@output_step": 0
          output_name: "output"
          "@input_subworkflow_step": 0
"""

TEST_SUBWORKFLOW_PARAMETER_YAML = """
steps:
  - type: "tool"
    tool_id: "pick_value"
  - type: "subworkflow"
    subworkflow:
       steps:
          - type: "parameter_input"
            label: "inner_text"
            tool_inputs: {"parameter_type": "text", "optional": false}
    inputs:
      inner_text:
        connections:
        - "@output_step": 0
          output_name: "text_param"
          "@input_subworkflow_step": 0
"""

UNSCHEDULED_STEP = object()


class TestWorkflowProgress(TestCase):
    def setUp(self):
        self.app = MockApp()
        self.inputs_by_step_id = {}
        self.invocation = model.WorkflowInvocation()
        self.progress = {}

    def _setup_workflow(self, workflow_yaml):
        workflow = yaml_to_model(workflow_yaml)
        self.invocation.workflow = workflow

    def _new_workflow_progress(self, jobs_per_scheduling_iteration: int = -1):
        mock_injector: ModuleInjector = cast(ModuleInjector, MockModuleInjector(self.progress))
        return WorkflowProgress(
            self.invocation,
            self.inputs_by_step_id,
            mock_injector,
            {},
            jobs_per_scheduling_iteration=jobs_per_scheduling_iteration,
        )

    def _setup_subworkflow_invocation(
        self, hda: model.HistoryDatasetAssociation, subworkflow_step_outputs=UNSCHEDULED_STEP
    ) -> model.WorkflowInvocation:
        self._setup_workflow(TEST_SUBWORKFLOW_YAML)
        self._set_previous_progress(
            [
                (100, {"output": hda}),
                (101, subworkflow_step_outputs),
            ]
        )
        subworkflow_invocation = self.invocation.create_subworkflow_invocation_for_step(
            self.invocation.workflow.step_by_index(1)
        )
        session = self.app.model.session
        session.add(self.invocation)
        session.add(subworkflow_invocation)
        session.commit()
        return subworkflow_invocation

    def _set_previous_progress(self, outputs):
        for i, (step_id, step_value) in enumerate(outputs):
            if step_value is not UNSCHEDULED_STEP:
                self.progress[step_id] = step_value

                workflow_invocation_step = model.WorkflowInvocationStep()
                workflow_invocation_step.workflow_step_id = step_id
                workflow_invocation_step.state = "scheduled"
                workflow_invocation_step.workflow_step = self._step(i)
                assert step_id == self._step(i).id
                workflow_invocation_step.workflow_invocation = self.invocation

            workflow_invocation_step_state = model.WorkflowRequestStepState()
            workflow_invocation_step_state.workflow_step_id = step_id
            workflow_invocation_step_state.value = {"my_param": True}
            self.invocation.step_states.append(workflow_invocation_step_state)

    def _step(self, index):
        return self.invocation.workflow.steps[index]

    def _invocation_step(self, index):
        if index < len(self.invocation.steps):
            return self.invocation.steps[index]
        else:
            workflow_invocation_step = model.WorkflowInvocationStep()
            workflow_invocation_step.workflow_step = self._step(index)
            workflow_invocation_step.workflow_invocation = self.invocation
            return workflow_invocation_step

    def test_connect_data_input(self):
        self._setup_workflow(TEST_WORKFLOW_YAML)
        hda = model.HistoryDatasetAssociation()

        self.inputs_by_step_id = {100: hda}
        progress = self._new_workflow_progress()
        progress.set_outputs_for_input(self._invocation_step(0))

        conn = model.WorkflowStepConnection()
        conn.output_name = "output"
        conn.output_step = self._step(0)
        assert progress.replacement_for_connection(conn) is hda

    def test_replacement_for_tool_input(self):
        self._setup_workflow(TEST_WORKFLOW_YAML)
        hda = model.HistoryDatasetAssociation()

        self.inputs_by_step_id = {100: hda}
        progress = self._new_workflow_progress()
        progress.set_outputs_for_input(self._invocation_step(0))
        step_dict = {
            "name": "input1",
            "input_type": "dataset",
            "multiple": False,
        }
        replacement = progress.replacement_for_input(None, self._step(2), step_dict)
        assert replacement is hda

    def test_connect_tool_output(self):
        self._setup_workflow(TEST_WORKFLOW_YAML)
        hda = model.HistoryDatasetAssociation()

        progress = self._new_workflow_progress()
        progress.set_step_outputs(self._invocation_step(2), {"out1": hda})

        conn = model.WorkflowStepConnection()
        conn.output_name = "out1"
        conn.output_step = self._step(2)
        assert progress.replacement_for_connection(conn) is hda

    def test_remaining_steps_with_progress(self):
        self._setup_workflow(TEST_WORKFLOW_YAML)
        hda3 = model.HistoryDatasetAssociation()
        self._set_previous_progress(
            [
                (100, {"output": model.HistoryDatasetAssociation()}),
                (101, {"output": model.HistoryDatasetAssociation()}),
                (102, {"out_file1": hda3}),
                (103, {"out_file1": model.HistoryDatasetAssociation()}),
                (104, UNSCHEDULED_STEP),
            ]
        )
        progress = self._new_workflow_progress()
        steps = progress.remaining_steps()
        assert len(steps) == 1, steps
        step, invocation_step = steps[0]
        assert step is self.invocation.workflow.steps[4]
        step_dict = {
            "name": "input1",
            "input_type": "dataset",
            "multiple": False,
        }
        replacement = progress.replacement_for_input(None, self._step(4), step_dict)
        assert replacement is hda3

    # TODO: Replace multiple true HDA with HDCA
    # TODO: Test explicit delay
    # TODO: Test cancel on collection invalid
    # TODO: Test delay on collection waiting for population

    def test_subworkflow_progress(self):
        hda = model.HistoryDatasetAssociation()
        subworkflow_invocation = self._setup_subworkflow_invocation(hda)
        progress = self._new_workflow_progress()
        remaining_steps = progress.remaining_steps()
        subworkflow_step, subworkflow_invocation_step = remaining_steps[0]
        subworkflow_progress = progress.subworkflow_progress(subworkflow_invocation, subworkflow_step, {})
        subworkflow = subworkflow_step.subworkflow
        assert subworkflow_progress.workflow_invocation == subworkflow_invocation
        assert subworkflow_progress.workflow_invocation.workflow == subworkflow

        subworkflow_input_step = subworkflow.step_by_index(0)
        subworkflow_invocation_step = model.WorkflowInvocationStep()
        subworkflow_invocation_step.workflow_step_id = subworkflow_input_step.id
        subworkflow_invocation_step.state = "new"
        subworkflow_invocation_step.workflow_step = subworkflow_input_step
        subworkflow_invocation_step.workflow_invocation = subworkflow_invocation

        subworkflow_progress.set_outputs_for_input(subworkflow_invocation_step)

        subworkflow_cat_step = subworkflow.step_by_index(1)
        step_dict = {
            "name": "input1",
            "input_type": "dataset",
            "multiple": False,
        }
        assert hda is subworkflow_progress.replacement_for_input(
            None,
            subworkflow_cat_step,
            step_dict,
        )

    def test_subworkflow_shares_job_limit_of_scheduling_iteration(self):
        subworkflow_invocation = self._setup_subworkflow_invocation(model.HistoryDatasetAssociation())
        progress = self._new_workflow_progress(jobs_per_scheduling_iteration=5)
        subworkflow_step, _ = progress.remaining_steps()[0]
        progress.record_executed_job_count(2)

        subworkflow_progress = progress.subworkflow_progress(subworkflow_invocation, subworkflow_step, {})
        assert subworkflow_progress.maximum_jobs_to_schedule_or_none == 3

        subworkflow_progress.record_executed_job_count(3)
        assert subworkflow_progress.maximum_jobs_to_schedule_or_none == 0
        # The steps after the subworkflow step have nothing left to schedule in this iteration.
        assert progress.maximum_jobs_to_schedule_or_none == 0

    def test_scheduled_subworkflow_step_remains_while_subworkflow_has_steps_left(self):
        subworkflow_invocation = self._setup_subworkflow_invocation(
            model.HistoryDatasetAssociation(), subworkflow_step_outputs={}
        )
        subworkflow_invocation.state = model.WorkflowInvocation.states.READY
        ((subworkflow_step, subworkflow_invocation_step),) = self._new_workflow_progress().remaining_steps()
        assert subworkflow_step.type == "subworkflow"
        assert subworkflow_invocation_step is not None
        assert subworkflow_invocation_step.state == "scheduled"

        subworkflow_invocation.state = model.WorkflowInvocation.states.SCHEDULED
        assert self._new_workflow_progress().remaining_steps() == []

    def test_subworkflow_without_job_limit(self):
        subworkflow_invocation = self._setup_subworkflow_invocation(model.HistoryDatasetAssociation())
        progress = self._new_workflow_progress()
        subworkflow_step, _ = progress.remaining_steps()[0]
        subworkflow_progress = progress.subworkflow_progress(subworkflow_invocation, subworkflow_step, {})
        assert subworkflow_progress.maximum_jobs_to_schedule_or_none is None

    def test_subworkflow_unreadable_expression_json_parameter_delays_subworkflow(self, tmp_path):
        hda = expression_json_hda(tmp_path / "expression.json", None)
        subworkflow_invocation, subworkflow_step = self._setup_subworkflow_parameter(hda)
        with pytest.raises(modules.DelayedWorkflowEvaluation) as exc_info:
            self._recovered_workflow_progress().subworkflow_progress(subworkflow_invocation, subworkflow_step, {})
        assert "could not be read" in exc_info.value.why

    def _recovered_workflow_progress(self):
        progress = self._new_workflow_progress()
        progress.remaining_steps()
        return progress

    def _setup_subworkflow_parameter(self, hda):
        self._setup_workflow(TEST_SUBWORKFLOW_PARAMETER_YAML)
        self._set_previous_progress(
            [
                (100, {"text_param": hda}),
                (101, UNSCHEDULED_STEP),
            ]
        )
        subworkflow_step = self.invocation.workflow.step_by_index(1)
        subworkflow_invocation = self.invocation.create_subworkflow_invocation_for_step(subworkflow_step)
        session = self.app.model.session
        session.add(self.invocation)
        session.add(subworkflow_invocation)
        session.commit()
        return subworkflow_invocation, subworkflow_step


class MockModuleInjector:
    def __init__(self, progress):
        self.progress = progress

    def inject(self, step, step_args=None, steps=None, **kwargs):
        step.module = MockModule(self.progress)

    def inject_all(self, workflow, param_map=None, ignore_tool_missing_exception=True, **kwargs):
        param_map = param_map or {}
        for step in workflow.steps:
            step_args = param_map.get(step.id, {})
            self.inject(step, step_args=step_args)

    def compute_runtime_state(self, step, step_args=None):
        pass


class MockModule:
    def __init__(self, progress):
        self.progress = progress
        self.trans = MockTrans()

    def decode_runtime_state(self, step, runtime_state):
        return True

    def recover_mapping(self, invocation_step, progress):
        step_id = invocation_step.workflow_step.id
        if step_id in self.progress:
            progress.set_step_outputs(invocation_step, self.progress[step_id])
