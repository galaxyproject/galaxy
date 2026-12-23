"""Integration tests for workflow loops.

What loops compute is tested by the workflow framework tests, lib/galaxy_test/workflow/loop_*.gxwf.yml.
The tests here look at what those can't: the recorded rounds, the reasons of failures, what Galaxy refuses,
the server's limits, cancellation, export and import, and other job runners.

The workflows are Format 2 and Galaxy converts them on upload. A test builds a native workflow
only where Format 2 cannot express what it tests.
"""

import json
import os
import zipfile
from pathlib import Path
from textwrap import indent
from typing import Any
from unittest.mock import patch

import yaml
from gxformat2 import python_to_workflow
from gxformat2.diff import diff_workflows
from sqlalchemy import select

from galaxy.model import Job
from galaxy.util import galaxy_directory
from galaxy_test.base.api import UsesCeleryTasks
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    RunJobsSummary,
    wait_on,
    WorkflowPopulator,
)
from galaxy_test.driver import integration_util

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
EMBEDDED_PULSAR_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "embedded_pulsar_job_conf.yml")

# Body of most loops: adds 1 to the integer i1.
ADD_ONE_BODY = """
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
  o1:
    outputSource: add/sum
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
"""

# Body that adds i2 to i1 and passes i2 on.
ADD_TWO_BODY = """
class: GalaxyWorkflow
inputs:
  i1: int
  i2: int
outputs:
  o1:
    outputSource: add/sum
  o2:
    outputSource: i2
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
      b: i2
"""


def single_loop_workflow(
    when: str, body: str = ADD_ONE_BODY, loop: str = "i1: o1", output_method: str | None = None
) -> str:
    """A workflow with one loop step over ``body``; by default the loop feeds o1 back into i1."""
    output_method_line = f"\n    outputMethod: {output_method}" if output_method else ""
    return f"""
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
  o1:
    outputSource: loop/o1
steps:
  loop:
    in:
      i1: i1
    when: {when!r}
    loop:
{indent(loop, " " * 6)}{output_method_line}
    run:
{indent(body, " " * 6)}
"""


def to_native(format2: str) -> dict[str, Any]:
    """The native form of a Format 2 workflow, for the tests whose point Format 2 cannot express."""
    return python_to_workflow(yaml.safe_load(format2), galaxy_interface=None, workflow_directory=None)


# The workflows of the workflow framework tests, which check what loops compute.
FRAMEWORK_WORKFLOWS = sorted((Path(galaxy_directory()) / "lib/galaxy_test/workflow").glob("loop_*.gxwf.yml"))


def _format2_step(workflow: dict[str, Any], label: str) -> dict[str, Any]:
    steps = workflow["steps"]
    if isinstance(steps, dict):
        return steps[label]
    return next(step for step in steps if step.get("label") == label or step.get("id") == label)


def _step_by_label(steps: dict[str, Any], label: str) -> dict[str, Any]:
    return next(step for step in steps.values() if step.get("label") == label)


def _native_loops(workflow: dict[str, Any], prefix: str = "") -> dict[str, tuple[Any, Any]]:
    """The ``when`` and ``loop`` of every step of a native workflow, by label path."""
    loops = {}
    for step in workflow["steps"].values():
        label = f"{prefix}{step['label']}"
        loops[label] = (step.get("when"), step.get("loop"))
        if step.get("subworkflow"):
            loops.update(_native_loops(step["subworkflow"], f"{label}/"))
    return loops


class BaseWorkflowLoopIntegrationTestCase(integration_util.IntegrationTestCase):
    framework_tool_and_types = True
    dataset_populator: DatasetPopulator
    dataset_collection_populator: DatasetCollectionPopulator
    workflow_populator: WorkflowPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["enable_beta_workflow_loop"] = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def _run(
        self,
        workflow: str | dict[str, Any],
        test_data: dict[str, Any] | str,
        assert_ok: bool = True,
        wait: bool = True,
    ) -> RunJobsSummary:
        # Galaxy, not the test client, converts the Format 2 workflow.
        history_id = self.dataset_populator.new_history()
        return self.workflow_populator.run_workflow(
            workflow, test_data=test_data, history_id=history_id, client_convert=False, assert_ok=assert_ok, wait=wait
        )

    def _run_failing(self, workflow: str | dict[str, Any], test_data: dict[str, Any]) -> dict[str, Any]:
        summary = self._run(workflow, test_data, assert_ok=False, wait=False)
        self.workflow_populator.wait_for_invocation(None, summary.invocation_id, assert_ok=False)
        invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
        assert invocation["state"] == "failed", invocation
        return invocation

    def _create(self, format2: str | dict[str, Any]) -> str:
        return self.workflow_populator.upload_yaml_workflow(format2, client_convert=False)

    def _create_response(self, format2: str):
        return self._post("workflows", data={"workflow": json.dumps({"yaml_content": format2})})

    def _assert_refused(self, format2: str, message: str, status_code: int = 400) -> None:
        response = self._create_response(format2)
        self._assert_status_code_is(response, status_code)
        assert message in response.json()["err_msg"], response.json()

    def _output_value(self, summary: RunJobsSummary, label: str) -> Any:
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        output = invocation["outputs"][label]
        content = self.dataset_populator.get_history_dataset_content(summary.history_id, dataset_id=output["id"])
        return yaml.safe_load(content)

    def _output_collection_values(self, summary: RunJobsSummary, label: str) -> dict[str, Any]:
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        hdca = self.dataset_populator.get_history_collection_details(
            summary.history_id, content_id=invocation["output_collections"][label]["id"]
        )
        return {
            element["element_identifier"]: yaml.safe_load(
                self.dataset_populator.get_history_dataset_content(
                    summary.history_id, dataset_id=element["object"]["id"]
                )
            )
            for element in hdca["elements"]
        }

    def _all_iterations_collections(self, history_id: str) -> list[tuple[str, bool]]:
        contents = self._get(f"histories/{history_id}/contents").json()
        return [
            (item["name"], item["visible"])
            for item in contents
            if item["history_content_type"] == "dataset_collection" and item["name"].endswith("(all iterations)")
        ]

    def _rounds(self, invocation_id: str, label: str = "loop") -> list[dict[str, Any]]:
        """The rounds of a loop step of an invocation, with their steps."""
        step = self._loop_step(invocation_id, label)
        response = self._get(f"invocations/{step['subworkflow_invocation_id']}/loop_rounds")
        self._assert_status_code_is(response, 200)
        return response.json()

    def _loop_step(self, invocation_id: str, label: str = "loop") -> dict[str, Any]:
        invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
        return next(step for step in invocation["steps"] if step["workflow_step_label"] == label)

    def _iterations(self, invocation_id: str, label: str = "loop") -> list[dict[str, Any]]:
        invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
        step = next(step for step in invocation["steps"] if step["workflow_step_label"] == label)
        return step["iterations"]

    def _outcomes(self, invocation_id: str, label: str = "loop") -> list[str | None]:
        return [iteration["loop_outcome"] for iteration in self._iterations(invocation_id, label)]

    def _iteration_states(self, invocation_id: str, label: str = "loop") -> list[str]:
        return [
            self.workflow_populator.get_invocation(iteration["subworkflow_invocation_id"])["state"]
            for iteration in self._iterations(invocation_id, label)
        ]


class TestWorkflowLoop(BaseWorkflowLoopIntegrationTestCase):
    def test_configuration_tells_the_editor_loops_are_enabled(self):
        response = self._get("configuration")
        self._assert_status_code_is(response, 200)
        assert response.json()["enable_beta_workflow_loop"] is True

    def test_loop_single_variable(self):
        summary = self._run(single_loop_workflow("$(inputs.i1 < 10)"), {"i1": {"value": 1, "type": "raw"}})
        assert self._output_value(summary, "o1") == 10
        iterations = self._iterations(summary.invocation_id)
        assert [iteration["iteration"] for iteration in iterations] == list(range(9))
        assert self._outcomes(summary.invocation_id) == ["continue"] * 8 + ["stop"]
        # However many iterations, they belong to one subworkflow invocation.
        (body_id,) = {iteration["subworkflow_invocation_id"] for iteration in iterations}
        assert self._loop_step(summary.invocation_id)["subworkflow_invocation_id"] == body_id
        assert (
            len(self._get("invocations", {"history_id": summary.history_id, "include_nested_invocations": True}).json())
            == 2
        )
        # It shows each step once, and its rounds have their own steps.
        assert len(self.workflow_populator.get_invocation(body_id)["steps"]) == 2
        assert [len(loop_round["steps"]) for loop_round in self._rounds(summary.invocation_id)] == [2] * 9
        step_jobs = self.dataset_populator.history_jobs_for_tool(summary.history_id, "expression_add_int")
        assert len(step_jobs) == 9

    def test_loop_feeds_back_an_unlabelled_output(self):
        # An unlabelled subworkflow output is named "N:output_name" on the subworkflow step, as the editor offers it.
        # Native: every output of a Format 2 workflow has a label.
        workflow = to_native(single_loop_workflow("$(inputs.i1 < 10)"))
        loop_step = workflow["steps"]["1"]
        loop_step["subworkflow"]["steps"]["1"]["workflow_outputs"] = [{"output_name": "sum", "label": None}]
        loop_step["workflow_outputs"] = [{"output_name": "1:sum", "label": "o1"}]
        loop_step["loop"] = {"inputs": {"i1": {"output_source": "1:sum"}}}
        summary = self._run(workflow, {"i1": {"value": 1, "type": "raw"}})
        assert self._output_value(summary, "o1") == 10
        assert self._outcomes(summary.invocation_id) == ["continue"] * 8 + ["stop"]

    def test_loop_fail_value_from_exception_second_iteration(self):
        value_from = '${ if (inputs.i1 >= 2) { throw new Error("failed"); } return inputs.i1 + 1; }'
        workflow = single_loop_workflow("$(inputs.i1 < 10)", loop=f"i1:\n  valueFrom: {value_from!r}")
        invocation = self._run_failing(workflow, {"i1": {"value": 1, "type": "raw"}})
        # The same failure reason as an expression in ``when`` that throws.
        assert invocation["messages"][0]["reason"] == "expression_evaluation_failed"
        assert self._outcomes(invocation["id"]) == ["continue", "failed"]

    def _all_iterations_then(self, when: str, next_step: str = "", outputs: str = "") -> str:
        return f"""
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
{outputs or "  {}"}
steps:
  loop:
    in:
      i1: i1
    when: {when!r}
    loop:
      i1: o1
    outputMethod: all_iterations
    run:
{indent(ADD_ONE_BODY, " " * 6)}
{next_step}
"""

    def test_loop_all_iterations_visibility(self):
        # Shown unless the workflow marks outputs and not this one, as the editor hides step outputs.
        cases = [
            ("", True),
            ("  o1:\n    outputSource: loop/o1", True),
            ("  i1_again:\n    outputSource: i1", False),
        ]
        for outputs, visible in cases:
            summary = self._run(
                self._all_iterations_then("$(inputs.i1 < 3)", outputs=outputs), {"i1": {"value": 1, "type": "raw"}}
            )
            assert self._all_iterations_collections(summary.history_id) == [("o1 (all iterations)", visible)], outputs

    def test_loop_all_iterations_failure_in_third_iteration_builds_nothing(self):
        when = '${ if (inputs.i1 >= 3) { throw new Error("failed"); } return true; }'
        invocation = self._run_failing(self._all_iterations_then(when), {"i1": {"value": 1, "type": "raw"}})
        assert self._outcomes(invocation["id"]) == ["continue", "failed"]
        assert self._all_iterations_collections(invocation["history_id"]) == []

    def test_loop_default_and_pick_value_wait_for_the_datasets_they_read(self):
        # The test reads only the counter n, so nothing else waits for the job whose output is null.
        loops = {
            "default": "{outputSource: onull, default: 10}",
            "first": "{outputSource: [onull, o1], pickValue: first_non_null}",
            "only": "{outputSource: [onull, o1], pickValue: the_only_non_null}",
        }
        body = """
class: GalaxyWorkflow
inputs:
  i1: int
  n: int
outputs:
  o1:
    outputSource: add/sum
  onull:
    outputSource: nothing/int_out
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
  nothing:
    tool_id: expression_null_handling_integer
"""
        outputs = "".join(f"  {label}:\n    outputSource: {label}/o1\n" for label in loops)
        steps = "".join(f"""
  {label}:
    in:
      i1: i1
      n: n
    when: $(inputs.n < 2)
    loop:
      i1: {rule}
      n:
        valueFrom: $(inputs.n + 1)
    run:
{indent(body, " " * 6)}
""" for label, rule in loops.items())
        workflow = f"class: GalaxyWorkflow\ninputs:\n  i1: int\n  n: int\noutputs:\n{outputs}steps:{steps}"
        summary = self._run(workflow, {"i1": {"value": 1, "type": "raw"}, "n": {"value": 0, "type": "raw"}})
        assert {label: self._output_value(summary, label) for label in loops} == {"default": 11, "first": 3, "only": 3}

    def test_loop_pick_value_of_datasets_does_not_wait(self):
        # A dataset that is not a parameter value is never null, so nothing is read from it.
        workflow = """
class: GalaxyWorkflow
inputs:
  i1: int
  d: data
outputs:
  od:
    outputSource: loop/od
steps:
  loop:
    in:
      i1: i1
      d: d
    when: $(inputs.i1 < 3)
    loop:
      i1:
        valueFrom: $(inputs.i1 + 1)
      d: {outputSource: [od, od2], pickValue: first_non_null}
    run:
      class: GalaxyWorkflow
      inputs:
        i1: int
        d: data
      outputs:
        od:
          outputSource: slow/out_file1
        od2:
          outputSource: other/out_file1
      steps:
        slow:
          tool_id: cat_data_and_sleep
          state:
            sleep_time: 8
          in:
            input1: d
        other:
          tool_id: cat1
          in:
            input1: d
"""
        summary = self._run(
            workflow,
            {"i1": {"value": 1, "type": "raw"}, "d": {"type": "File", "content": "x\n", "file_type": "txt"}},
        )
        jobs = self.dataset_populator.history_jobs(summary.history_id)
        first, second = sorted(
            (job for job in jobs if job["tool_id"] == "cat_data_and_sleep"), key=lambda job: job["create_time"]
        )
        assert second["create_time"] < first["update_time"]

    def test_loop_fail_loop_when_exception(self):
        invocation = self._run_failing(
            single_loop_workflow('${ throw new Error("failed"); }'), {"i1": {"value": 1, "type": "raw"}}
        )
        assert invocation["messages"][0]["reason"] == "expression_evaluation_failed"
        assert self._outcomes(invocation["id"]) == ["failed"]
        # The first iteration never ran; its invocation must not be left waiting to be scheduled.
        assert self._iteration_states(invocation["id"]) == ["failed"]

    def test_loop_fail_loop_when_exception_third_iteration(self):
        when = '${ if (inputs.i1 >= 3) { throw new Error("failed"); } return true; }'
        invocation = self._run_failing(single_loop_workflow(when), {"i1": {"value": 1, "type": "raw"}})
        assert invocation["messages"][0]["reason"] == "expression_evaluation_failed"
        # The first two iterations ran and stay recorded.
        assert self._outcomes(invocation["id"]) == ["continue", "failed"]

    def test_loop_fail_non_boolean_loop_when_third_iteration(self):
        invocation = self._run_failing(
            single_loop_workflow('$(inputs.i1 < 3 ? true : "I am a string")'), {"i1": {"value": 1, "type": "raw"}}
        )
        assert invocation["messages"][0]["reason"] == "when_not_boolean"
        assert self._outcomes(invocation["id"]) == ["continue", "failed"]

    def test_validate_loop_fail_no_loop_when(self):
        workflow = single_loop_workflow("$(inputs.i1 < 10)").replace("    when: '$(inputs.i1 < 10)'\n", "")
        assert "when:" not in workflow
        self._assert_refused(workflow, "needs a 'when' expression")

    def test_format2_round_trip(self):
        # Galaxy adds tool versions and fills in tool state; the steps, their conditions, loops
        # and connections come back as written, up to gxformat2's normalisations of a loop.
        # gxformat2 exports every subworkflow step, loop or not, with ``type: tool`` beside its ``run``.
        subworkflow_exported_as_tool = {"type": ("subworkflow", "tool")}
        for path in FRAMEWORK_WORKFLOWS:
            name, workflow = path.name, path.read_text()
            exported = self.workflow_populator.download_workflow(self._create(workflow), style="format2")
            diff = diff_workflows(yaml.safe_load(workflow), exported)
            assert not (diff.inputs.added or diff.inputs.removed or diff.inputs.changed), (name, diff)
            assert not (diff.outputs.added or diff.outputs.removed or diff.outputs.changed), (name, diff)
            assert not (diff.steps.added or diff.steps.removed), (name, diff)
            for key, change in diff.steps.changed.items():
                fields = {field: (value.before, value.after) for field, value in change.fields.items()}
                fields.pop("tool_version", None)
                assert fields in ({}, subworkflow_exported_as_tool), (name, key, change)
                assert change.connections_in.is_empty and change.connections_out.is_empty, (name, key, change)
                assert not (change.in_defaults or change.out_actions), (name, key, change)
            if name == "loop_feedback.gxwf.yml":
                # The shorthand comes back in the full form, and a falsy default is kept.
                assert _format2_step(exported, "boolean")["loop"] == {
                    "i1": {"outputSource": "o1"},
                    "go_on": {"outputSource": "below_limit", "default": False},
                }
            if name == "loop_all_iterations.gxwf.yml":
                # The explicit default is left out.
                assert "outputMethod" not in _format2_step(exported, "last_branch")

    def test_native_round_trip(self):
        # A native workflow exported to Format 2 and imported again keeps every loop and condition.
        for path in FRAMEWORK_WORKFLOWS:
            name, workflow = path.name, path.read_text()
            native = self.workflow_populator.download_workflow(self._create(workflow), style="ga")
            native_id = self.workflow_populator.create_workflow(native)
            format2 = self.workflow_populator.download_workflow(native_id, style="format2")
            round_tripped = self.workflow_populator.download_workflow(self._create(format2), style="ga")
            assert _native_loops(round_tripped) == _native_loops(native), name

    def test_validate_loop_fail_no_ext(self):
        workflow = single_loop_workflow("$(inputs.i1 < 10)")
        workflow_id = self._create(workflow)
        with patch.object(self._app.config, "enable_beta_workflow_loop", False):
            self._assert_refused(workflow, "workflow loops are not enabled", status_code=403)
            # Native: the switch is checked before the loop's contents, which Format 2 cannot get wrong.
            native = to_native(workflow)
            _step_by_label(native["steps"], "loop")["loop"] = {"unknown": True}
            response = self.workflow_populator.create_workflow_response(native)
            self._assert_status_code_is(response, 403)
            assert "workflow loops are not enabled" in response.json()["err_msg"]
            history_id = self.dataset_populator.new_history()
            response = self.workflow_populator.invoke_workflow_raw(
                workflow_id, {"history_id": history_id, "inputs": {"0": 1}, "inputs_by": "step_index"}
            )
            self._assert_status_code_is(response, 403)
            assert "workflow loops are not enabled" in response.json()["err_msg"]

    def test_loop_iteration_limit(self):
        with patch.object(self._app.config, "workflow_loop_max_iterations", 3):
            invocation = self._run_failing(
                single_loop_workflow("$(inputs.i1 < 10)"), {"i1": {"value": 1, "type": "raw"}}
            )
        assert invocation["messages"][0]["reason"] == "loop_failed"
        assert invocation["messages"][0]["details"] == "Loop reached the limit of 3 iterations set by the server."
        assert self._outcomes(invocation["id"]) == ["continue", "continue", "limit"]

    def test_loop_failed_body_job(self):
        # What the loop doesn't read doesn't stop it, as in a workflow without a loop.
        body = """
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
  o1:
    outputSource: add/sum
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
  fail:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
"""
        summary = self._run(
            single_loop_workflow("$(inputs.i1 < 4)", body=body), {"i1": {"value": 1, "type": "raw"}}, assert_ok=False
        )
        self.workflow_populator.wait_for_invocation_and_jobs(
            summary.history_id, summary.workflow_id, summary.invocation_id, assert_ok=False
        )
        assert self._outcomes(summary.invocation_id) == ["continue", "continue", "stop"]
        output = self.workflow_populator.get_invocation(summary.invocation_id)["outputs"]["o1"]["id"]
        content = self.dataset_populator.get_history_dataset_content(
            summary.history_id, dataset_id=output, wait=False, assert_ok=False
        )
        assert content.strip() == "4"
        failed_jobs = self.dataset_populator.history_jobs_for_tool(summary.history_id, "job_properties")
        assert [job["state"] for job in failed_jobs] == ["error"] * 3

    def test_loop_reading_the_output_of_a_failed_body_job(self):
        body = """
class: GalaxyWorkflow
inputs:
  i1: data
outputs:
  o1:
    outputSource: fail/out_file1
steps:
  fail:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
"""
        workflow = f"""
class: GalaxyWorkflow
inputs:
  i1: data
outputs:
  o1:
    outputSource: loop/o1
steps:
  loop:
    in:
      i1: i1
    when: $(inputs.i1.path !== null)
    loop:
      i1: o1
    run:
{indent(body, " " * 6)}
"""
        invocation = self._run_failing(workflow, {"i1": {"value": "1.txt", "type": "File"}})
        assert invocation["messages"][0]["reason"] == "dataset_failed"
        assert self._outcomes(invocation["id"]) == ["failed"]

    def _collection_loop(self, body_step: str) -> str:
        return f"""
class: GalaxyWorkflow
inputs:
  i1:
    type: collection
    collection_type: list
outputs:
  o1:
    outputSource: loop/o1
steps:
  loop:
    in:
      i1: i1
    when: $(true)
    loop:
      i1: o1
    run:
      class: GalaxyWorkflow
      inputs:
        i1:
          type: collection
          collection_type: list
      outputs:
        o1:
          outputSource: change/output
      steps:
        change:
{indent(body_step, " " * 10)}
"""

    def _run_collection_feedback(self, body_step: str, elements: list[dict[str, Any]]) -> dict[str, Any]:
        workflow = self._collection_loop(body_step)
        invocation = self._run_failing(workflow, {"i1": {"collection_type": "list", "elements": elements}})
        assert invocation["messages"][0]["reason"] == "loop_failed"
        assert self._outcomes(invocation["id"]) == ["failed"]
        return invocation["messages"][0]

    def test_loop_collection_feedback_must_keep_order(self):
        message = self._run_collection_feedback(
            "tool_id: __SORTLIST__\nin:\n  input: i1\n",
            [{"identifier": identifier, "content": "1"} for identifier in ("b", "a")],
        )
        assert (
            message["details"] == "Loop input 'i1' must keep its collection type, element identifiers and their order."
        )

    def test_loop_step_input_value_from_on_constant_input(self):
        # i2 has no feedback rule: its valueFrom, a random number, is evaluated once and every
        # iteration adds the same i2. The iterations run over several scheduling passes, so an
        # evaluation per pass or per iteration would give the iterations different values.
        workflow = f"""
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
  o1:
    outputSource: loop/o1
steps:
  loop:
    in:
      i1: i1
      i2:
        default: 0
        valueFrom: $(self + 1 + Math.floor(Math.random() * 1000000))
    when: $(inputs.i1 < 3 * inputs.i2)
    loop:
      i1: o1
    run:
{indent(ADD_TWO_BODY, " " * 6)}
"""
        summary = self._run(workflow, {"i1": {"value": 1, "type": "raw"}})
        iterations = self._rounds(summary.invocation_id)
        i2_values = {loop_round["output_values"]["o2"] for loop_round in iterations}
        assert len(i2_values) == 1, i2_values
        (i2,) = i2_values
        assert len(iterations) == 3
        assert self._output_value(summary, "o1") == 1 + 3 * i2

    def test_loop_step_input_value_from_throws(self):
        # The valueFrom fails before the first test, as a when that throws does.
        workflow = single_loop_workflow("$(inputs.i1 < 10)").replace(
            "    in:\n      i1: i1\n",
            "    in:\n      i1:\n        source: i1\n        valueFrom: '${ throw new Error(\"failed\"); }'\n",
        )
        assert "valueFrom" in workflow
        invocation = self._run_failing(workflow, {"i1": {"value": 1, "type": "raw"}})
        assert invocation["messages"][0]["reason"] == "expression_evaluation_failed"
        assert invocation["messages"][0]["details"] == "value_from of step input 'i1' failed"
        assert self._outcomes(invocation["id"]) == ["failed"]
        assert self._iteration_states(invocation["id"]) == ["failed"]

    def _run_sleeping_loop(self, output_method: str = "last_iteration") -> RunJobsSummary:
        workflow = f"""
class: GalaxyWorkflow
inputs:
  i1: int
  data: data
steps:
  loop:
    in:
      i1: i1
      data: data
    when: $(inputs.i1 < 10)
    loop:
      i1: o1
    outputMethod: {output_method}
    run:
      class: GalaxyWorkflow
      inputs:
        i1: int
        data: data
      outputs:
        o1:
          outputSource: add/sum
      steps:
        add:
          tool_id: expression_add_int
          in:
            a: i1
        sleep:
          tool_id: cat_data_and_sleep
          state:
            sleep_time: 15
          in:
            input1: data
"""
        summary = self._run(
            workflow,
            {"i1": {"value": 1, "type": "raw"}, "data": {"value": "1.txt", "type": "File"}},
            assert_ok=False,
            wait=False,
        )

        def second_iteration_started():
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            steps = [step for step in invocation["steps"] if step["workflow_step_label"] == "loop"]
            return steps[0]["iterations"] if steps and len(steps[0]["iterations"]) >= 2 else None

        wait_on(second_iteration_started, "second loop iteration")
        return summary

    def _assert_newest_iteration_cancelled(self, summary: RunJobsSummary, iterations_at_cancel: int) -> None:
        iterations = self._iterations(summary.invocation_id)
        # The iteration allocated in the pass during which the cancellation arrived may exist.
        assert iterations_at_cancel <= len(iterations) <= iterations_at_cancel + 1
        newest = iterations[-1]["subworkflow_invocation_id"]
        assert self.workflow_populator.get_invocation(newest)["state"] == "cancelled"
        body_jobs = self.dataset_populator.invocation_jobs(newest)
        assert "deleted" in {job["state"] for job in body_jobs}, body_jobs
        for job in self.dataset_populator.history_jobs(summary.history_id):
            assert job["state"] in ("ok", "skipped", "deleted"), job

    def test_cancel_loop(self):
        summary = self._run_sleeping_loop()
        iterations_at_cancel = len(self._iterations(summary.invocation_id))
        self.workflow_populator.cancel_invocation(summary.invocation_id)
        self.workflow_populator.wait_for_invocation(None, summary.invocation_id, assert_ok=False)
        self.dataset_populator.wait_for_history_jobs(summary.history_id)
        assert self.workflow_populator.get_invocation(summary.invocation_id)["state"] == "cancelled"
        self._assert_newest_iteration_cancelled(summary, iterations_at_cancel)

    def test_cancel_all_iterations_loop_builds_nothing(self):
        summary = self._run_sleeping_loop("all_iterations")
        self.workflow_populator.cancel_invocation(summary.invocation_id)
        self.workflow_populator.wait_for_invocation(None, summary.invocation_id, assert_ok=False)
        self.dataset_populator.wait_for_history_jobs(summary.history_id)
        assert self.workflow_populator.get_invocation(summary.invocation_id)["state"] == "cancelled"
        assert self._all_iterations_collections(summary.history_id) == []

    def test_cancel_loop_iteration(self):
        # Cancelling the subworkflow invocation of the running iteration cancels the loop.
        summary = self._run_sleeping_loop()
        iterations = self._iterations(summary.invocation_id)
        self.workflow_populator.cancel_invocation(iterations[-1]["subworkflow_invocation_id"])
        self.workflow_populator.wait_for_invocation(None, summary.invocation_id, assert_ok=False)
        self.dataset_populator.wait_for_history_jobs(summary.history_id)
        assert self.workflow_populator.get_invocation(summary.invocation_id)["state"] == "cancelled"
        self._assert_newest_iteration_cancelled(summary, len(iterations))


class TestWorkflowLoopExport(BaseWorkflowLoopIntegrationTestCase, UsesCeleryTasks):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        UsesCeleryTasks.handle_galaxy_config_kwds(config)

    def test_ro_crate_main_entity_has_the_loop(self):
        summary = self._run(single_loop_workflow("$(inputs.i1 < 4)"), {"i1": {"value": 1, "type": "raw"}})
        crate_path = self.workflow_populator.download_invocation_to_store(
            summary.invocation_id, extension="rocrate.zip"
        )
        with zipfile.ZipFile(crate_path) as crate:
            metadata = json.loads(crate.read("ro-crate-metadata.json"))
            root = next(entity for entity in metadata["@graph"] if entity["@id"] == "./")
            main_entity = root["mainEntity"]["@id"]
            assert main_entity.endswith(".gxwf.yml")
            workflow = yaml.safe_load(crate.read(main_entity))
        assert _format2_step(workflow, "loop")["loop"] == {"i1": {"outputSource": "o1"}}

    def test_export_import_keeps_iterations(self):
        summary = self._run(single_loop_workflow("$(inputs.i1 < 4)"), {"i1": {"value": 1, "type": "raw"}})
        store_path = self.workflow_populator.download_invocation_to_store(summary.invocation_id, extension="tgz")
        history_id = self.dataset_populator.new_history()
        imported = self.workflow_populator.create_invocation_from_store(history_id, store_path=store_path)
        # The store holds the invocation and the one of its loop's body.
        assert len(imported) == 2
        imported_root = next(
            invocation
            for invocation in imported
            if any(
                step["workflow_step_label"] == "loop"
                for step in self.workflow_populator.get_invocation(invocation["id"], step_details=True)["steps"]
            )
        )
        imported_iterations = self._iterations(imported_root["id"])
        original_iterations = self._iterations(summary.invocation_id)
        assert [(iteration["iteration"], iteration["loop_outcome"]) for iteration in imported_iterations] == [
            (iteration["iteration"], iteration["loop_outcome"]) for iteration in original_iterations
        ]
        assert {iteration["subworkflow_invocation_id"] for iteration in imported_iterations}.isdisjoint(
            iteration["subworkflow_invocation_id"] for iteration in original_iterations
        )

    def test_export_import_keeps_all_iterations_output(self):
        workflow = single_loop_workflow("$(inputs.i1 < 4)", output_method="all_iterations")
        summary = self._run(workflow, {"i1": {"value": 1, "type": "raw"}})
        store_path = self.workflow_populator.download_invocation_to_store(summary.invocation_id, extension="tgz")
        history_id = self.dataset_populator.new_history()
        imported = self.workflow_populator.create_invocation_from_store(history_id, store_path=store_path)
        imported_root = next(
            invocation
            for invocation in imported
            if self.workflow_populator.get_invocation(invocation["id"])["output_collections"]
        )
        output = self.workflow_populator.get_invocation(imported_root["id"])["output_collections"]["o1"]
        # The archive holds no files, so the imported datasets are not ok; read the collection as it is.
        hdca = self._get(f"histories/{history_id}/contents/dataset_collections/{output['id']}").json()
        assert hdca["collection_type"] == "list"
        assert [element["element_identifier"] for element in hdca["elements"]] == ["0", "1", "2"]


class TestWorkflowLoopEmbeddedPulsar(BaseWorkflowLoopIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = EMBEDDED_PULSAR_JOB_CONFIG_FILE

    def test_loop_on_pulsar(self):
        # Feeds a dataset made on the Pulsar destination back into the next iteration.
        workflow = """
class: GalaxyWorkflow
inputs:
  i1: int
  data: data
outputs:
  o1:
    outputSource: loop/o1
  data:
    outputSource: loop/data
steps:
  loop:
    in:
      i1: i1
      data: data
    when: $(inputs.i1 < 4)
    loop:
      i1: o1
      data: data
    run:
      class: GalaxyWorkflow
      inputs:
        i1: int
        data: data
      outputs:
        o1:
          outputSource: add/sum
        data:
          outputSource: cat/out_file1
      steps:
        add:
          tool_id: expression_add_int
          in:
            a: i1
        cat:
          tool_id: cat
          in:
            input1: data
            queries_0|input2: data
"""
        summary = self._run(
            workflow, {"i1": {"value": 1, "type": "raw"}, "data": {"value": "simple_line.txt", "type": "File"}}
        )
        assert self._output_value(summary, "o1") == 4
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        content = self.dataset_populator.get_history_dataset_content(
            summary.history_id, dataset_id=invocation["outputs"]["data"]["id"]
        )
        assert content == "This is a line of text.\n" * 8
        # Expression tools always run in the Galaxy process, the cat jobs run on Pulsar.
        history_id = self._app.security.decode_id(summary.history_id)
        destinations = self._app.model.session.scalars(
            select(Job.destination_id).where(Job.tool_id == "cat", Job.history_id == history_id)
        ).all()
        assert destinations == ["pulsar_embed"] * 3
