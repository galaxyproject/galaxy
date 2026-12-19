"""Integration tests for mapping over a workflow loop, and for what the rounds of a loop wait for.

Each sample of a mapped-over loop loops on its own: the results are those of a loop per sample. A
loop waits only to read a value or the shape of a collection, so most tests compare when jobs were
created with when other jobs ended.
"""

import subprocess
from collections import Counter
from datetime import datetime
from textwrap import indent
from threading import get_ident
from typing import Any
from unittest.mock import patch

from sqlalchemy import (
    event,
    select,
)

from galaxy import model
from galaxy.workflow.run import WorkflowInvoker
from galaxy_ext.expressions import js_engine
from galaxy_test.base.populators import (
    RunJobsSummary,
    wait_on,
)
from .test_workflow_loop import (
    ADD_ONE_BODY,
    BaseWorkflowLoopIntegrationTestCase,
)

SLOW = 12

# Adds 1 to the integer in the dataset n, after sleeping for t seconds. The loops over it read o1.
SLOW_ADD_ONE_BODY = """
class: GalaxyWorkflow
inputs:
  n: data
  k: int
  t: int
outputs:
  o1:
    outputSource: add/sum
steps:
  slow:
    tool_id: cat_data_and_sleep
    in:
      input1: n
      sleep_time: t
  parse:
    tool_id: param_value_from_file
    state:
      param_type: integer
    in:
      input1: slow/out_file1
  add:
    tool_id: expression_add_int
    in:
      a: parse/integer_param
"""

# Loops over SLOW_ADD_ONE_BODY mapped over the lists n, k and t, with steps after the loop.
SLOW_LOOP = f"""
class: GalaxyWorkflow
inputs:
  n:
    type: collection
    collection_type: list
  k:
    type: collection
    collection_type: list
  t:
    type: collection
    collection_type: list
outputs:
  o1:
    outputSource: loop/o1
  after:
    outputSource: after/out_file1
  reduced:
    outputSource: reduce/out_file1
steps:
  loop:
    in:
      n: n
      k: k
      t: t
    when: $(inputs.k < 3)
    loop:
      n: o1
      k: o1
    run:
{indent(SLOW_ADD_ONE_BODY, " " * 6)}
  after:
    tool_id: cat1
    in:
      input1: loop/o1
  reduce:
    tool_id: cat_list
    in:
      input1: loop/o1
"""


def int_list(**values: int) -> dict[str, Any]:
    """A list of integer parameter values."""
    return {
        "collection_type": "list",
        "elements": [
            {"identifier": name, "content": str(value), "ext": "expression.json"} for name, value in values.items()
        ],
    }


def mapped_loop(
    when: str = "$(inputs.i1 < 5)",
    body: str = ADD_ONE_BODY,
    loop: str = "i1: o1",
    step: str = "",
    inputs: str = "",
    tail: str = "",
    outputs: str = "",
    step_in: str = "i1: i1",
) -> str:
    return f"""
class: GalaxyWorkflow
inputs:
  i1:
    type: collection
    collection_type: list
{indent(inputs, "  ")}
outputs:
  o1:
    outputSource: loop/o1
{indent(outputs, "  ")}
steps:
  loop:
    in:
{indent(step_in, " " * 6)}
    when: {when!r}
    loop:
{indent(loop, " " * 6)}
{indent(step, " " * 4)}
    run:
{indent(body, " " * 6)}
{indent(tail, "  ")}
"""


def nested_loops(outer_step: str = "") -> str:
    body = f"""
class: GalaxyWorkflow
inputs:
  i1: int
  i2: int
outputs:
  o1:
    outputSource: inner/o1
  o2:
    outputSource: count/sum
steps:
  count:
    tool_id: expression_add_int
    in:
      a: i2
  inner:
    in:
      i1: i1
      i2: i2
    when: $(inputs.i1 < inputs.i2 * 3)
    loop:
      i1: o1
    run:
{indent(ADD_ONE_BODY, " " * 6)}
"""
    return mapped_loop(
        when="$(inputs.i2 < 3)",
        body=body,
        loop="i1: o1\ni2: o2",
        inputs="i2: int",
        step_in="i1: i1\ni2: i2",
        step=outer_step,
    )


class BaseLoopTimingTestCase(BaseWorkflowLoopIntegrationTestCase):
    def _jobs(self, history_id: str, tool_id: str) -> list[model.Job]:
        """The jobs of a tool, oldest first."""
        session = self._app.model.context
        session.expire_all()
        jobs = session.scalars(
            select(model.Job)
            .where(
                model.Job.history_id == self._app.security.decode_id(history_id),
                model.Job.tool_id == tool_id,
            )
            .order_by(model.Job.id)
        ).all()
        return list(jobs)

    def _ended(self, job: model.Job) -> datetime:
        return next(history.create_time for history in job.state_history if history.state in ("ok", "error"))

    def _unfilled_outputs(self, history_id: str) -> list[model.HistoryDatasetAssociation]:
        session = self._app.model.context
        session.expire_all()
        history = session.get(model.History, self._app.security.decode_id(history_id))
        assert history
        return [hda for hda in history.datasets if hda.is_unfilled_loop_output]

    def _wait_for_state(self, invocation_id: str, state: str) -> None:
        wait_on(
            lambda: True if self.workflow_populator.get_invocation(invocation_id)["state"] == state else None,
            f"{state} invocation",
            timeout=60,
        )

    def _identifiers(self, rounds: list[dict[str, Any]]) -> dict[str, int]:
        """How many rounds each sample ran."""
        return dict(Counter(":".join(loop_round["element_identifiers"] or []) for loop_round in rounds))


class TestMappedWorkflowLoop(BaseLoopTimingTestCase):
    def test_samples_stop_at_different_rounds(self):
        summary = self._run(mapped_loop(), {"i1": int_list(a=1, b=3, c=9)})
        # c is at least 5 before its first round, so its loop is skipped.
        assert self._output_collection_values(summary, "o1") == {"a": 5, "b": 5, "c": None}
        rounds = self._rounds(summary.invocation_id)
        assert self._identifiers(rounds) == {"a": 4, "b": 2, "c": 1}
        assert [loop_round["loop_outcome"] for loop_round in rounds] == [
            *["continue", "continue", "continue", "stop"],
            *["continue", "stop"],
            "skipped",
        ]
        # However many samples and rounds, the loop has one invocation.
        invocations = self._get(
            "invocations", {"history_id": summary.history_id, "include_nested_invocations": True}
        ).json()
        assert len(invocations) == 2
        for invocation in invocations:
            wait_on(
                lambda id=invocation["id"]: (
                    True if self.workflow_populator.get_invocation(id)["state"] == "completed" else None
                ),
                "completed invocation",
                timeout=30,
            )

    def test_no_samples_with_a_subworkflow_in_the_body(self):
        body = f"""
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
  o1:
    outputSource: sub/o1
steps:
  sub:
    in:
      i1: i1
    run:
{indent(ADD_ONE_BODY, " " * 6)}
"""
        summary = self._run(mapped_loop(body=body), {"i1": {"collection_type": "list", "elements": []}})
        self._wait_for_state(summary.invocation_id, "completed")

    def test_nested_loops(self):
        # Two outer rounds per sample: the inner loop counts to 3, then to 6.
        summary = self._run(nested_loops(), {"i1": int_list(a=1, b=2), "i2": {"value": 1, "type": "raw"}})
        assert self._output_collection_values(summary, "o1") == {"a": 6, "b": 6}
        outer = self._rounds(summary.invocation_id)
        assert self._identifiers(outer) == {"a": 2, "b": 2}
        body_id = self._loop_step(summary.invocation_id)["subworkflow_invocation_id"]
        inner = Counter(loop_round["parent_round_id"] for loop_round in self._rounds(body_id, "inner"))
        assert [inner[loop_round["id"]] for loop_round in outer] == [2, 3, 1, 3]
        # One invocation of each workflow.
        invocations = self._get(
            "invocations", {"history_id": summary.history_id, "include_nested_invocations": True}
        ).json()
        assert len(invocations) == 3

    def test_outputs_that_are_parameters_are_refused(self):
        body = """
class: GalaxyWorkflow
inputs:
  i1: int
  n: int
outputs:
  o1:
    outputSource: n
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
"""
        workflow = mapped_loop(
            when="$(inputs.n < 3)",
            body=body,
            loop="n:\n  valueFrom: $(inputs.n + 1)",
            inputs="n: int",
            step_in="i1: i1\nn: n",
        )
        invocation = self._run_failing(workflow, {"i1": int_list(a=1), "n": {"value": 1, "type": "raw"}})
        assert invocation["messages"][0]["reason"] == "loop_failed"
        assert "has no dataset or collection for it" in invocation["messages"][0]["details"]


class TestFailingSamples(BaseLoopTimingTestCase):
    # Fails on an input that is 3.
    BODY = """
class: GalaxyWorkflow
inputs:
  i1: int
outputs:
  o1:
    outputSource: parse/integer_param
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
  parse:
    tool_id: param_value_from_file
    state:
      param_type: integer
    in:
      input1: add/sum
"""
    AFTER = "after:\n  tool_id: cat1\n  in:\n    input1: loop/o1"

    def _run_with_a_failing_sample(self, when: str, values: dict[str, int]) -> RunJobsSummary:
        workflow = mapped_loop(when=when, tail=self.AFTER, outputs="after:\n  outputSource: after/out_file1")
        summary = self._run(workflow, {"i1": int_list(**values)}, assert_ok=False, wait=False)
        self.workflow_populator.wait_for_invocation(None, summary.invocation_id, assert_ok=False)
        return summary

    def test_the_other_samples_go_on(self):
        # The test of sample b fails before its third round.
        when = '${ if (inputs.i1 == 13) { throw new Error("failed"); } return inputs.i1 % 10 < 5; }'
        summary = self._run_with_a_failing_sample(when, {"a": 1, "b": 11, "c": 3})

        def after_jobs():
            states = [job.state for job in self._jobs(summary.history_id, "cat1")]
            return states if len(states) == 3 and {"new", "queued", "running"}.isdisjoint(states) else None

        # Steps after the loop run for the samples that didn't fail.
        assert wait_on(after_jobs, "jobs after the loop", timeout=30) == ["ok", "paused", "ok"]
        rounds = self._rounds(summary.invocation_id)
        outcomes = [loop_round["loop_outcome"] for loop_round in rounds if loop_round["element_identifiers"] == ["b"]]
        assert outcomes == ["continue", "failed"]
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert invocation["state"] in ("scheduled", "completed"), invocation
        assert [message["reason"] for message in invocation["messages"]] == ["expression_evaluation_failed"]

    def _assert_ends(self, summary: RunJobsSummary, after: list[str]) -> None:
        """What comes after the loop doesn't wait forever for the samples that failed."""
        self._wait_for_state(summary.invocation_id, "completed")
        assert not self._unfilled_outputs(summary.history_id)
        assert sorted(job.state for job in self._jobs(summary.history_id, "cat1")) == after

    def test_inner_loop_of_one_sample(self):
        # The test of b's inner loop fails after its first round, when the step after it is queued already.
        body = f"""
class: GalaxyWorkflow
inputs:
  i1: int
  n: int
outputs:
  o1:
    outputSource: after/out_file1
steps:
  inner:
    in:
      i1: i1
    when: '${{ if (inputs.i1 == 101) {{ throw new Error("failed"); }} return inputs.i1 % 100 < 3; }}'
    loop:
      i1: o1
    run:
{indent(ADD_ONE_BODY, " " * 6)}
  after:
    tool_id: cat1
    in:
      input1: inner/o1
"""
        workflow = mapped_loop(
            when="$(inputs.n < 1)",
            body=body,
            loop="n:\n  valueFrom: $(inputs.n + 1)",
            inputs="n: int",
            step_in="i1: i1\nn: n",
        )
        summary = self._run(
            workflow,
            {"i1": int_list(a=1, b=100), "n": {"value": 0, "type": "raw"}},
            assert_ok=False,
            wait=False,
        )
        self._assert_ends(summary, ["ok", "paused"])

    def test_sample_failing_while_its_inner_loop_runs(self):
        # In b, a step of the body fails while the inner loop waits for the slow job of its first round.
        body = f"""
class: GalaxyWorkflow
inputs:
  n: data
  p: data
  go: int
outputs:
  o1:
    outputSource: after/out_file1
steps:
  inner:
    in:
      n: n
      k:
        default: 1
      t:
        default: {SLOW}
    when: $(inputs.k < 3)
    loop:
      n: o1
      k: o1
    run:
{indent(SLOW_ADD_ONE_BODY, " " * 6)}
  parse:
    tool_id: param_value_from_file
    state:
      param_type: boolean
    in:
      input1: p
  add:
    tool_id: expression_add_int
    in:
      a: go
      test: parse/boolean_param
    when: $(inputs.test)
  after:
    tool_id: cat1
    in:
      input1: inner/o1
"""
        lists = (
            "n:\n  type: collection\n  collection_type: list\np:\n  type: collection\n  collection_type: list\ngo: int"
        )
        workflow = mapped_loop(
            when="$(inputs.go < 1)",
            body=body,
            loop="go:\n  valueFrom: $(inputs.go + 1)",
            inputs=lists,
            step_in="n: n\np: p\ngo: go",
        )
        flags = [{"identifier": name, "content": value} for name, value in (("a", "true"), ("b", "no boolean"))]
        summary = self._run(
            workflow,
            {
                "i1": int_list(a=1),
                "n": int_list(a=1, b=1),
                "p": {"collection_type": "list", "elements": flags},
                "go": {"value": 0, "type": "raw"},
            },
            assert_ok=False,
            wait=False,
        )
        # The inner loop's output for b, and so the step after it, did not exist yet.
        self._assert_ends(summary, ["ok"])

    def test_too_long_in_scheduling(self):
        summary = self._run(
            SLOW_LOOP,
            {"n": int_list(a=1, b=1), "k": int_list(a=1, b=1), "t": int_list(a=0, b=SLOW)},
            assert_ok=False,
            wait=False,
        )
        wait_on(lambda: self._jobs(summary.history_id, "cat_list") or None, "step after the loop", timeout=60)
        with patch.object(self._app.config, "maximum_workflow_invocation_duration", 1):
            self._wait_for_state(summary.invocation_id, "failed")
        body_id = self._loop_step(summary.invocation_id)["subworkflow_invocation_id"]
        assert self.workflow_populator.get_invocation(body_id)["state"] == "failed"
        assert not self._unfilled_outputs(summary.history_id)
        # The step after the loop takes all samples, and b has no output.
        wait_on(
            lambda: self._jobs(summary.history_id, "cat_list")[0].state == "paused" or None, "paused job", timeout=30
        )

    def test_round_limit_of_one_sample(self):
        with patch.object(self._app.config, "workflow_loop_max_iterations", 3):
            summary = self._run_with_a_failing_sample("$(inputs.i1 < 5)", {"a": 1, "b": 3})
        states = {
            element["element_identifier"]: element["object"]["state"]
            for element in self.dataset_populator.get_history_collection_details(
                summary.history_id,
                content_id=self.workflow_populator.get_invocation(summary.invocation_id)["output_collections"]["o1"][
                    "id"
                ],
                assert_ok=False,
                wait=False,
            )["elements"]
        }
        assert states == {"a": "error", "b": "ok"}

    def test_all_samples_failing_fails_the_workflow(self):
        workflow = mapped_loop(when='${ throw new Error("failed"); }')
        invocation = self._run_failing(workflow, {"i1": int_list(a=1, b=2)})
        assert "expression_evaluation_failed" in [message["reason"] for message in invocation["messages"]]


class TestWhatLoopsWaitFor(BaseLoopTimingTestCase):
    def test_samples_do_not_wait_for_each_other(self):
        summary = self._run(SLOW_LOOP, {"n": int_list(a=1, b=1), "k": int_list(a=1, b=1), "t": int_list(a=0, b=SLOW)})
        assert self._output_collection_values(summary, "o1") == {"a": 3, "b": 3}
        assert self._output_collection_values(summary, "after") == {"a": 3, "b": 3}
        slow_jobs = self._jobs(summary.history_id, "cat_data_and_sleep")
        assert len(slow_jobs) == 4
        # Each sample runs two rounds. The second round of a starts before the first round of b is over.
        first_of_b, second_of_a, last = slow_jobs[1:]
        after_a, after_b = self._jobs(summary.history_id, "cat1")
        (reduce,) = self._jobs(summary.history_id, "cat_list")
        assert second_of_a.create_time < self._ended(first_of_b)
        # What comes after the loop is queued before b runs its second round, also where it takes all samples.
        assert after_a.create_time < last.create_time
        assert after_b.create_time < last.create_time
        assert reduce.create_time < last.create_time
        assert self._ended(reduce) > self._ended(last)

    def test_a_sample_skipped_after_the_next_step_is_queued(self):
        # b's test waits for a slow job, and is then false.
        workflow = mapped_loop(
            when="$(inputs.go)",
            inputs="t:\n  type: collection\n  collection_type: list\nflags:\n  type: collection\n  collection_type: list",
            step_in="i1: i1\ngo: parse/boolean_param",
            loop="i1: o1\ngo: go_on",
            body="""
class: GalaxyWorkflow
inputs:
  i1: int
  go: boolean
outputs:
  o1:
    outputSource: add/sum
  go_on:
    outputSource: add/below_limit
steps:
  add:
    tool_id: expression_add_int
    state:
      limit: 3
    in:
      a: i1
""",
            outputs="after:\n  outputSource: after/out_file1",
            tail="""
slow:
  tool_id: cat_data_and_sleep
  in:
    input1: flags
    sleep_time: t
parse:
  tool_id: param_value_from_file
  state:
    param_type: boolean
  in:
    input1: slow/out_file1
after:
  tool_id: cat1
  in:
    input1: loop/o1
""",
        )
        flags = [{"identifier": name, "content": value} for name, value in (("a", "true"), ("b", "false"))]
        summary = self._run(
            workflow,
            {
                "i1": int_list(a=1, b=1),
                "t": int_list(a=0, b=SLOW),
                "flags": {"collection_type": "list", "elements": flags},
            },
        )
        assert self._output_collection_values(summary, "o1") == {"a": 3, "b": None}
        assert self._output_collection_values(summary, "after") == {"a": 3, "b": None}
        slow_b = self._jobs(summary.history_id, "cat_data_and_sleep")[1]
        assert all(job.create_time < self._ended(slow_b) for job in self._jobs(summary.history_id, "cat1"))

    def test_rounds_do_not_wait_for_jobs_the_loop_does_not_read(self):
        workflow = """
class: GalaxyWorkflow
inputs:
  i1: int
  d: data
outputs:
  o1:
    outputSource: loop/o1
  od:
    outputSource: loop/od
  after:
    outputSource: after/out_file1
steps:
  loop:
    in:
      i1: i1
      d: d
    when: $(inputs.i1 < 4)
    loop:
      i1: o1
      d: od
    run:
      class: GalaxyWorkflow
      inputs:
        i1: int
        d: data
      outputs:
        o1:
          outputSource: add/sum
        od:
          outputSource: slow/out_file1
      steps:
        add:
          tool_id: expression_add_int
          in:
            a: i1
        slow:
          tool_id: cat_data_and_sleep
          state:
            sleep_time: 8
          in:
            input1: d
            queries_0|input2: d
  after:
    tool_id: cat1
    in:
      input1: loop/od
"""
        summary = self._run(
            workflow,
            {"i1": {"value": 1, "type": "raw"}, "d": {"type": "File", "content": "x\n", "file_type": "txt"}},
        )
        assert self._output_value(summary, "o1") == 4
        slow_jobs = self._jobs(summary.history_id, "cat_data_and_sleep")
        assert len(slow_jobs) == 3
        # All rounds, and the step after the loop, are queued while the job of the first round runs.
        first_ended = self._ended(slow_jobs[0])
        (after,) = self._jobs(summary.history_id, "cat1")
        assert all(job.create_time < first_ended for job in [*slow_jobs, after])
        output = self.workflow_populator.get_invocation(summary.invocation_id)["outputs"]["after"]["id"]
        content = self.dataset_populator.get_history_dataset_content(summary.history_id, dataset_id=output)
        assert content.split() == ["x"] * 8

    def test_rounds_do_not_wait_for_subworkflows_scheduled_in_part(self):
        # What the loop reads is there long before the subworkflow of the first round can be scheduled fully.
        workflow = """
class: GalaxyWorkflow
inputs:
  i: int
  k: int
  t: int
  d: data
outputs:
  o1:
    outputSource: loop/o1
steps:
  loop:
    in:
      i: i
      k: k
      t: t
      d: d
    when: $(inputs.i < 3 && inputs.k > 0)
    loop:
      i:
        valueFrom: $(inputs.i + 1)
      t:
        valueFrom: $(0)
      k: o1
    run:
      class: GalaxyWorkflow
      inputs:
        i: int
        k: int
        t: int
        d: data
      outputs:
        o1:
          outputSource: sub/o1
      steps:
        sub:
          in:
            t: t
            d: d
          run:
            class: GalaxyWorkflow
            inputs:
              t: int
              d: data
            outputs:
              o1:
                outputSource: parse/integer_param
            steps:
              read:
                tool_id: cat_data_and_sleep
                state:
                  sleep_time: 3
                in:
                  input1: d
              parse:
                tool_id: param_value_from_file
                state:
                  param_type: integer
                in:
                  input1: read/out_file1
              side:
                tool_id: cat_data_and_sleep
                in:
                  input1: d
                  sleep_time: t
              pick:
                type: pick_value
                state:
                  mode: first_or_skip
                in:
                  input_0: side/out_file1
"""
        slow = 45
        summary = self._run(
            workflow,
            {
                "i": {"value": 0, "type": "raw"},
                "k": {"value": 1, "type": "raw"},
                "t": {"value": slow, "type": "raw"},
                "d": {"type": "File", "content": "1", "file_type": "txt"},
            },
            wait=False,
            assert_ok=False,
        )

        def all_jobs():
            jobs = self._jobs(summary.history_id, "cat_data_and_sleep")
            return jobs if len(jobs) == 6 else None

        jobs = wait_on(all_jobs, "jobs of three rounds", timeout=2 * slow)
        assert (max(job.create_time for job in jobs) - min(job.create_time for job in jobs)).total_seconds() < slow
        self.workflow_populator.cancel_invocation(summary.invocation_id)

    def test_inner_loop_feeds_the_next_step_and_round_before_it_ends(self):
        # Each outer round: an inner loop of two slow rounds, then a step on its output that feeds the next round.
        workflow = """
class: GalaxyWorkflow
inputs:
  n: int
  d: data
outputs:
  od:
    outputSource: outer/od
steps:
  outer:
    in:
      n: n
      d: d
    when: $(inputs.n < 2)
    loop:
      n:
        valueFrom: $(inputs.n + 1)
      d: od
    run:
      class: GalaxyWorkflow
      inputs:
        n: int
        d: data
      outputs:
        od:
          outputSource: double/out_file1
      steps:
        inner:
          in:
            i:
              default: 0
            d: d
          when: $(inputs.i < 2)
          loop:
            i:
              valueFrom: $(inputs.i + 1)
            d: od
          run:
            class: GalaxyWorkflow
            inputs:
              i: int
              d: data
            outputs:
              od:
                outputSource: slow/out_file1
            steps:
              slow:
                tool_id: cat_data_and_sleep
                state:
                  sleep_time: 4
                in:
                  input1: d
                  queries_0|input2: d
        double:
          tool_id: cat
          in:
            input1: inner/od
            queries_0|input2: inner/od
"""
        summary = self._run(
            workflow,
            {"n": {"value": 0, "type": "raw"}, "d": {"type": "File", "content": "x\n", "file_type": "txt"}},
        )
        output = self.workflow_populator.get_invocation(summary.invocation_id)["outputs"]["od"]["id"]
        content = self.dataset_populator.get_history_dataset_content(summary.history_id, dataset_id=output)
        assert content.split() == ["x"] * 64
        slow_jobs = self._jobs(summary.history_id, "cat_data_and_sleep")
        double_jobs = self._jobs(summary.history_id, "cat")
        assert (len(slow_jobs), len(double_jobs)) == (4, 2)
        assert all(job.create_time < self._ended(slow_jobs[0]) for job in [*slow_jobs, *double_jobs])

    def test_body_passing_an_input_on(self):
        # The loop's output is a copy of the input, which stays as it was.
        workflow = mapped_loop(
            when="$(inputs.i1 < 3)",
            body="""
class: GalaxyWorkflow
inputs:
  i1: int
  d: data
outputs:
  o1:
    outputSource: add/sum
  od:
    outputSource: d
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
""",
            inputs="d: data",
            step_in="i1: i1\nd: d",
            outputs="od:\n  outputSource: loop/od",
        )
        summary = self._run(
            workflow, {"i1": int_list(a=1, b=2), "d": {"type": "File", "content": "x\n", "file_type": "txt"}}
        )
        assert self._output_collection_values(summary, "od") == {"a": "x", "b": "x"}
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        input_id = next(each["id"] for each in invocation["inputs"].values() if each["label"] == "d")
        dataset = self.dataset_populator.get_history_dataset_details(summary.history_id, dataset_id=input_id)
        assert dataset["visible"] and not dataset["deleted"]

    def test_cancel(self):
        history_id = self.dataset_populator.new_history()
        summary = self.workflow_populator.run_workflow(
            SLOW_LOOP,
            test_data={"n": int_list(a=1, b=1), "k": int_list(a=1, b=1), "t": int_list(a=0, b=60)},
            history_id=history_id,
            client_convert=False,
            assert_ok=False,
            wait=False,
        )
        # Sample a has ended, sample b has not, and the steps after the loop are queued.
        wait_on(lambda: self._jobs(history_id, "cat_list") or None, "step after the loop", timeout=60)
        wait_on(lambda: len(self._jobs(history_id, "cat_data_and_sleep")) >= 3 or None, "second round", timeout=60)
        self.workflow_populator.cancel_invocation(summary.invocation_id)
        self.workflow_populator.wait_for_invocation(None, summary.invocation_id, assert_ok=False)

        def all_settled():
            states = {
                job.state
                for tool_id in ("cat_data_and_sleep", "cat1", "cat_list", "param_value_from_file")
                for job in self._jobs(history_id, tool_id)
            }
            return states if states <= {"ok", "deleted"} else None

        assert "deleted" in wait_on(all_settled, "cancelled jobs", timeout=60)
        body_id = self._loop_step(summary.invocation_id)["subworkflow_invocation_id"]
        assert self.workflow_populator.get_invocation(body_id)["state"] == "cancelled"
        assert not self._unfilled_outputs(history_id)

    def test_cancel_body_after_the_loop(self):
        # Jobs that make no output of the loop still run. The second body is the one of a subworkflow in the loop's.
        slow = """
slow:
  tool_id: cat_data_and_sleep
  state:
    sleep_time: 60
  in:
    input1: d
"""
        body = f"""
class: GalaxyWorkflow
inputs:
  i1: int
  d: data
outputs:
  o1:
    outputSource: add/sum
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
{indent(slow, "  ")}
  sub:
    in:
      d: d
    run:
      class: GalaxyWorkflow
      inputs:
        d: data
      outputs: {{}}
      steps:
{indent(slow, " " * 8)}
"""
        workflow = mapped_loop(when="$(inputs.i1 < 2)", body=body, inputs="d: data", step_in="i1: i1\nd: d")
        summary = self._run(
            workflow, {"i1": int_list(a=1), "d": {"type": "File", "content": "x\n"}}, assert_ok=False, wait=False
        )
        self._wait_for_state(summary.invocation_id, "scheduled")
        body_id = self._loop_step(summary.invocation_id)["subworkflow_invocation_id"]
        sub_id = self._loop_step(body_id, "sub")["subworkflow_invocation_id"]
        jobs = {}
        for job in self._jobs(summary.history_id, "cat_data_and_sleep"):
            assert job.workflow_invocation_step
            jobs[job.workflow_invocation_step.workflow_invocation_id] = job.id
        for invocation_id in (sub_id, body_id):
            job_id = jobs.pop(self._app.security.decode_id(invocation_id))
            self.workflow_populator.cancel_invocation(invocation_id)
            self._wait_for_state(invocation_id, "cancelled")

            def states(job_id=job_id):
                slow_jobs = {job.id: job.state for job in self._jobs(summary.history_id, "cat_data_and_sleep")}
                return slow_jobs if slow_jobs[job_id] == "deleted" else None

            others = wait_on(states, "deleted job", timeout=30)
            assert all(others[other] not in ("deleted", "deleting") for other in jobs.values())

    def test_cancel_subworkflow_in_the_body(self):
        # While the loop still runs, this cancels all of it, as cancelling the loop's body does.
        body = f"""
class: GalaxyWorkflow
inputs:
  n: data
  k: int
  t: int
outputs:
  o1:
    outputSource: sub/o1
steps:
  sub:
    in:
      n: n
      k: k
      t: t
    run:
{indent(SLOW_ADD_ONE_BODY, " " * 6)}
"""
        workflow = SLOW_LOOP.replace(indent(SLOW_ADD_ONE_BODY, " " * 6), indent(body, " " * 6))
        summary = self._run(
            workflow,
            {"n": int_list(a=1), "k": int_list(a=1), "t": int_list(a=60)},
            assert_ok=False,
            wait=False,
        )
        wait_on(lambda: self._jobs(summary.history_id, "cat_data_and_sleep") or None, "job in the loop", timeout=60)
        body_id = self._loop_step(summary.invocation_id)["subworkflow_invocation_id"]
        sub_id = self._loop_step(body_id, "sub")["subworkflow_invocation_id"]
        self.workflow_populator.cancel_invocation(sub_id)
        for invocation_id in (sub_id, summary.invocation_id, body_id):
            self._wait_for_state(invocation_id, "cancelled")
        assert not self._unfilled_outputs(summary.history_id)

    def test_list_output_next_to_a_slow_dataset(self):
        # The lists exist at once, the datasets only after their jobs: several passes read the recorded lists back.
        body = """
class: GalaxyWorkflow
inputs:
  i1: int
  d: data
  c:
    type: collection
    collection_type: list
outputs:
  o1:
    outputSource: add/sum
  oc:
    outputSource: cat/out_file1
  od:
    outputSource: slow/out_file1
steps:
  add:
    tool_id: expression_add_int
    in:
      a: i1
  cat:
    tool_id: cat1
    in:
      input1: c
  slow:
    tool_id: cat_data_and_sleep
    state:
      sleep_time: 8
    in:
      input1: d
"""
        workflow = mapped_loop(
            when="$(inputs.i1 < 3)",
            body=body,
            inputs="d: data\nc:\n  type: collection\n  collection_type: list",
            step_in="i1: i1\nd: d\nc: c",
            outputs="oc:\n  outputSource: loop/oc\nod:\n  outputSource: loop/od",
        )
        files = [{"identifier": name, "content": name} for name in ("x", "y", "z")]
        summary = self._run(
            workflow,
            {
                "i1": int_list(a=1, b=2),
                "d": {"type": "File", "content": "d\n"},
                "c": {"collection_type": "list", "elements": files},
            },
        )
        assert self._output_collection_values(summary, "od") == {"a": "d", "b": "d"}
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        lists = self.dataset_populator.get_history_collection_details(
            summary.history_id, content_id=invocation["output_collections"]["oc"]["id"]
        )
        assert lists["collection_type"] == "list:list"
        assert [
            (outer["element_identifier"], [inner["element_identifier"] for inner in outer["object"]["elements"]])
            for outer in lists["elements"]
        ] == [("a", ["x", "y", "z"]), ("b", ["x", "y", "z"])]

    def test_last_round_ends_before_the_first(self):
        # The loop goes on after its outputs are known: the first round has a step that waits for a slow job.
        workflow = """
class: GalaxyWorkflow
inputs:
  n: int
  t: int
  p: int
  d: data
  c:
    type: collection
    collection_type: list
outputs:
  oc:
    outputSource: loop/oc
  op:
    outputSource: loop/op
  od:
    outputSource: loop/od
steps:
  loop:
    in:
      n: n
      t: t
      p: p
      d: d
      c: c
    when: $(inputs.n < 2)
    loop:
      n:
        valueFrom: $(inputs.n + 1)
      t:
        valueFrom: $(0)
    run:
      class: GalaxyWorkflow
      inputs:
        n: int
        t: int
        p: int
        d: data
        c:
          type: collection
          collection_type: list
      outputs:
        oc:
          outputSource: cat/out_file1
        op:
          outputSource: p
        od:
          outputSource: add/sum
      steps:
        cat:
          tool_id: cat1
          in:
            input1: c
        slow:
          tool_id: cat_data_and_sleep
          in:
            input1: d
            sleep_time: t
        parse:
          tool_id: param_value_from_file
          state:
            param_type: integer
          in:
            input1: slow/out_file1
        add:
          tool_id: expression_add_int
          in:
            a: parse/integer_param
"""
        files = [{"identifier": name, "content": name} for name in ("x", "y")]
        summary = self._run(
            workflow,
            {
                "n": {"value": 0, "type": "raw"},
                "t": {"value": SLOW, "type": "raw"},
                "p": {"value": 7, "type": "raw"},
                "d": {"type": "File", "content": "1\n", "file_type": "txt"},
                "c": {"collection_type": "list", "elements": files},
            },
        )
        first, last = self._jobs(summary.history_id, "expression_add_int")[::-1]
        assert first.create_time > self._ended(last)
        assert self._output_collection_values(summary, "oc") == {"x": "x", "y": "y"}
        assert self._output_value(summary, "od") == 2
        session = self._app.model.context
        invocation = session.get(model.WorkflowInvocation, self._app.security.decode_id(summary.invocation_id))
        assert invocation
        # Each recorded once, whatever the number of passes.
        assert [(each.workflow_output.label, each.value) for each in invocation.output_values] == [("op", 7)]
        assert [each.workflow_output.label for each in invocation.output_dataset_collections] == ["oc"]

    def test_jobs_per_scheduling_pass(self):
        # All rounds start at once; when the dataset they read is there, each has two more jobs to queue.
        workflow = """
class: GalaxyWorkflow
inputs:
  n: int
  d: data
outputs:
  od:
    outputSource: loop/od
steps:
  loop:
    in:
      n: n
      d: d
    when: $(inputs.n < 4)
    loop:
      n:
        valueFrom: $(inputs.n + 1)
    run:
      class: GalaxyWorkflow
      inputs:
        n: int
        d: data
      outputs:
        od:
          outputSource: second/sum
      steps:
        slow:
          tool_id: cat_data_and_sleep
          state:
            sleep_time: 5
          in:
            input1: d
        parse:
          tool_id: param_value_from_file
          state:
            param_type: integer
          in:
            input1: slow/out_file1
        first:
          tool_id: expression_add_int
          in:
            a: parse/integer_param
        second:
          tool_id: expression_add_int
          in:
            a: parse/integer_param
"""
        created: list[int] = []
        invoke = WorkflowInvoker.invoke

        def counting_invoke(invoker: WorkflowInvoker):
            outputs = invoke(invoker)
            if invoker.progress.loop_scope is None:
                created.append(invoker.progress.jobs_scheduled_this_iteration)
            return outputs

        with (
            patch.object(self._app.config, "maximum_workflow_jobs_per_scheduling_iteration", 1),
            patch.object(WorkflowInvoker, "invoke", counting_invoke),
        ):
            summary = self._run(
                workflow,
                {
                    "n": {"value": 0, "type": "raw"},
                    "d": {"type": "File", "content": "1\n", "file_type": "txt"},
                },
            )
        assert self._output_value(summary, "od") == 2
        # Only a step counts its jobs, so a pass that creates any creates those of one step.
        assert sum(created) == 16
        assert max(created) == 1, created


class TestSchedulingPasses(BaseLoopTimingTestCase):
    """What a scheduling pass costs doesn't depend on how many samples wait."""

    SAMPLES = 16

    def _run_counting(self, workflow: str, inputs: dict[str, Any]) -> tuple[RunJobsSummary, list[Counter]]:
        """Run a workflow, counting what each of its scheduling passes does."""
        passes: list[Counter] = []
        processes = []
        thread: int | None = None
        invoke, evaluate = WorkflowInvoker.invoke, js_engine.ExpressionWorker.evaluate
        popen = subprocess.Popen

        def counting_invoke(invoker):
            nonlocal thread
            if thread is not None:
                return invoke(invoker)
            thread = get_ident()
            passes.append(Counter())
            try:
                return invoke(invoker)
            finally:
                thread = None

        def counting_evaluate(*args, **kwargs):
            passes[-1]["evaluations"] += 1
            return evaluate(*args, **kwargs)

        def counting_popen(*args, **kwargs):
            process = popen(*args, **kwargs)
            if thread == get_ident():
                passes[-1]["processes"] += 1
                processes.append(process)
            return process

        def count_statement(conn, cursor, statement, *args):
            if thread == get_ident():
                if statement.startswith("INSERT INTO job "):
                    passes[-1]["jobs"] += 1
                elif statement.startswith("SELECT"):
                    passes[-1]["reads"] += 1

        event.listen(self._app.model.engine, "after_cursor_execute", count_statement)
        try:
            with (
                patch.object(WorkflowInvoker, "invoke", counting_invoke),
                patch.object(js_engine.ExpressionWorker, "evaluate", counting_evaluate),
                # However long a pass takes here.
                patch.object(js_engine, "WORKER_IDLE_SECONDS", 3600),
                patch.object(subprocess, "Popen", counting_popen),
            ):
                summary = self._run(workflow, inputs)
        finally:
            event.remove(self._app.model.engine, "after_cursor_execute", count_statement)
        # One expression process, which ends by itself when the workflow is scheduled.
        assert sum(each["processes"] for each in passes) == 1
        wait_on(lambda: processes[0].poll() is not None or None, "expression process to end", timeout=10)
        assert processes[0].returncode == 0
        return summary, passes

    def _run_samples(self) -> list[Counter]:
        """Run a loop of samples with 1 to 4 rounds."""
        values = {f"s{i:02}": 99 - i % 4 for i in range(self.SAMPLES)}
        summary, passes = self._run_counting(mapped_loop(when="$(inputs.i1 < 100)"), {"i1": int_list(**values)})
        assert len(self._jobs(summary.history_id, "expression_add_int")) == sum(1 + i % 4 for i in range(self.SAMPLES))
        return passes

    def test_expressions_share_a_process(self):
        passes = self._run_samples()
        assert passes[0]["evaluations"] >= self.SAMPLES
        # One evaluation before each round and one after it.
        assert sum(each["evaluations"] for each in passes) == self.SAMPLES + sum(1 + i % 4 for i in range(self.SAMPLES))

    def test_nested_loops_share_a_process(self):
        _, passes = self._run_counting(nested_loops(), {"i1": int_list(a=1, b=2), "i2": {"value": 1, "type": "raw"}})
        # Both outer and both inner loops.
        assert passes[0]["evaluations"] >= 4

    def test_waiting_samples_are_read_together(self):
        passes = self._run_samples()
        for each in passes:
            # Reading again what the other samples wait for, after each job is created, takes more.
            assert each["reads"] <= 60 + 17 * each["evaluations"] + 24 * each["jobs"], each
