"""Integration tests for workflow scheduling configuration option."""

import time
from json import dumps
from unittest.mock import patch

from sqlalchemy.orm import object_session

from galaxy.jobs.manager import JobManager
from galaxy.model import (
    HistoryDatasetCollectionAssociation,
    WorkflowInvocation,
    WorkflowInvocationStep,
)
from galaxy.workflow.modules import ToolModule
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    wait_on,
    WorkflowPopulator,
)
from galaxy_test.base.workflow_fixtures import WORKFLOW_WITH_OUTPUT_COLLECTION_MAPPING
from galaxy_test.driver import integration_util

CAT_LIST_WORKFLOW = """
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list
steps:
  cat:
    tool_id: cat1
    in:
      input1: input_collection
"""


class TestMaximumWorkflowInvocationDuration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["maximum_workflow_invocation_duration"] = 20

    def test(self):
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_pause")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        history_id = self.dataset_populator.new_history()
        hda1 = self.dataset_populator.new_dataset(history_id, content="1 2 3")
        index_map = {"0": dict(src="hda", id=hda1["id"])}
        request = {}
        request["history"] = f"hist_id={history_id}"
        request["inputs"] = dumps(index_map)
        request["inputs_by"] = "step_index"
        url = f"workflows/{workflow_id}/invocations"
        invocation_response = self._post(url, data=request, json=True)
        invocation_url = url + "/" + invocation_response.json()["id"]
        time.sleep(5)
        state = self._get(invocation_url).json()["state"]
        assert state != "failed", state
        time.sleep(35)
        state = self._get(invocation_url).json()["state"]
        assert state == "failed", state

    def test_subworkflow_invocation_fails_with_parent(self):
        # The parent waits at its pause step and never reaches the subworkflow step.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  data_input: data
steps:
  pause:
    type: pause
    in:
      input: data_input
  nested:
    in:
      inner_input: pause/output
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      steps:
        cat:
          tool_id: cat1
          in:
            input1: inner_input
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": {"src": "hda", "id": hda["id"]}}
            )
            state = self.workflow_populator.wait_for_invocation(workflow_id, invocation_id, assert_ok=False)
            assert state == "failed", state
            session = self._app.model.session
            invocation = session.get(WorkflowInvocation, self._app.security.decode_id(invocation_id))
            assert invocation
            (association,) = invocation.subworkflow_invocations
            assert association.subworkflow_invocation.state == "failed"
            session.close()


class TestMaximumWorkflowJobsPerSchedulingIteration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["maximum_workflow_jobs_per_scheduling_iteration"] = 1

    def test_collection_explicit_and_implicit(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_WITH_OUTPUT_COLLECTION_MAPPING)
        with self.dataset_populator.test_history() as history_id:
            fetch_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a\nb\nc\nd\n", "e\nf\ng\nh\n"]
            ).json()
            hdca1 = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {
                "0": {"src": "hdca", "id": hdca1["id"]},
            }
            self.workflow_populator.invoke_workflow_and_wait(workflow_id, history_id, inputs)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            assert "a\nc\nb\nd\ne\ng\nf\nh\n" == self.dataset_populator.get_history_dataset_content(history_id, hid=0)

    def test_scheduling_rounds(self):
        with self.dataset_populator.test_history() as history_id:
            invocation_response = self.workflow_populator.run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1: data
  text_input: text
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input1
  second_cat:
    tool_id: cat1
    in:
      input1: first_cat/out_file1
  collection_creates_dynamic_list_of_pairs:
    tool_id: collection_creates_dynamic_list_of_pairs
    in:
      file: second_cat/out_file1
  count_multi_file:
    tool_id: count_multi_file
    in:
      input1: collection_creates_dynamic_list_of_pairs/list_output
outputs:
  wf_output_1:
    outputSource: collection_creates_dynamic_list_of_pairs/list_output
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
text_input:
  value: foo
  type: raw
""",
                history_id=history_id,
            )
            invocation = self._get(f"invocations/{invocation_response.invocation_id}").json()
            assert "wf_output_1" in invocation["output_collections"]

    def test_cached_mapped_step_scheduled_once_per_element(self):
        # Regression test for https://github.com/galaxyproject/galaxy/issues/24665:
        # with the job cache on and a per-iteration job cap, each iteration
        # re-ran the slices that earlier iterations had already scheduled, so
        # the step never progressed and kept creating jobs.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: "list:list"
steps:
  cat:
    tool_id: cat1
    in:
      input1: input_collection
""")
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_collection_populator.create_list_of_list_in_history(history_id, wait=True)
            hdca = response.json()
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {"0": {"src": "hdca", "id": hdca["id"]}}
            first_invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs=inputs
            ).json()["id"]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            first_jobs = self.workflow_populator.get_invocation_jobs(first_invocation_id)
            assert len(first_jobs) == 3

            cached_invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs=inputs, request={"use_cached_job": True}
            ).json()["id"]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            cached_jobs = self.workflow_populator.get_invocation_jobs(cached_invocation_id)
            assert len(cached_jobs) == 3, cached_jobs
            copied_from = {
                self.dataset_populator.get_job_details(job["id"], full=True).json()["copied_from_job_id"]
                for job in cached_jobs
            }
            assert copied_from == {job["id"] for job in first_jobs}

            # Every job was copied from the first run's map-over, so the output
            # collection counts as a copy of the first run's collection.
            first_hdca = self._cat_step_output_collection(first_invocation_id)
            cached_hdca = self._cat_step_output_collection(cached_invocation_id)
            assert cached_hdca.copied_from_history_dataset_collection_association_id == first_hdca.id

    def test_mapped_step_without_outputs_scheduled_once_per_element(self):
        # With its default parameters output_filter_all_by_param filters out
        # its only output, so the step has no implicit collections. Its jobs
        # must still be recorded so that a capped scheduling iteration doesn't
        # re-run them.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list
steps:
  filtered:
    tool_id: output_filter_all_by_param
    in:
      input1: input_collection
""")
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a\n", "b\n", "c\n"], wait=True
            ).json()["output_collections"][0]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": hdca["id"]}}
            ).json()["id"]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            jobs = self.workflow_populator.get_invocation_jobs(invocation_id)
            assert len(jobs) == 3, jobs
            for job in jobs:
                self.dataset_populator.wait_for_job(job["id"], assert_ok=True)
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            (step,) = (step for step in invocation["steps"] if step["workflow_step_label"] == "filtered")
            assert step["state"] == "scheduled", step

    def test_mapped_steps_in_subworkflow_limited(self):
        # The steps of a subworkflow count against the limit of the scheduling iteration that runs
        # the subworkflow step, see https://github.com/galaxyproject/galaxy/issues/25585.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list
outputs:
  outer_output:
    outputSource: nested/inner_output
steps:
  nested:
    in:
      inner_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input:
          type: collection
          collection_type: list
      outputs:
        inner_output:
          outputSource: second_cat/out_file1
      steps:
        first_cat:
          tool_id: cat1
          in:
            input1: inner_input
        second_cat:
          tool_id: cat1
          in:
            input1: first_cat/out_file1
""")
        with self.dataset_populator.test_history() as history_id:
            hdca = self._create_list(history_id)
            jobs_created_per_execution = self._invoke_and_count_jobs_per_execution(workflow_id, history_id, hdca)
            assert sum(jobs_created_per_execution) == 6, jobs_created_per_execution
            assert max(jobs_created_per_execution) == 1, jobs_created_per_execution

    def test_mapped_step_in_skipped_subworkflow_limited(self):
        # Only the scheduling iteration of the parent knows that the subworkflow is skipped, so
        # the jobs left over by the limit must not be created by scheduling the subworkflow alone.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  input_collection:
    type: collection
    collection_type: list
steps:
  nested:
    in:
      inner_input: input_collection
      should_run: should_run
    when: $(inputs.should_run)
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input:
          type: collection
          collection_type: list
        should_run:
          type: boolean
      steps:
        cat:
          tool_id: cat1
          in:
            input1: inner_input
""")
        with self.dataset_populator.test_history() as history_id:
            hdca = self._create_list(history_id)
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": False, "1": {"src": "hdca", "id": hdca["id"]}}
            ).json()["id"]
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            (nested_step,) = (step for step in invocation["steps"] if step["workflow_step_label"] == "nested")
            subworkflow_invocation_id = nested_step["subworkflow_invocation_id"]
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=workflow_id, invocation_id=subworkflow_invocation_id
            )
            subworkflow_invocation = self.workflow_populator.get_invocation(
                subworkflow_invocation_id, step_details=True
            )
            (cat_step,) = (step for step in subworkflow_invocation["steps"] if step["workflow_step_label"] == "cat")
            assert [job["state"] for job in cat_step["jobs"]] == ["skipped"] * 3, cat_step["jobs"]

    def test_parameter_passed_between_subworkflows_limited(self):
        # The first subworkflow uses up the limit, so the second one runs in a later iteration,
        # which has to recover the text the first one passes on. Only datasets and collections are
        # stored on the invocation step of the first subworkflow.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  text_input: text
  data_input: data
steps:
  first:
    in:
      inner_text: text_input
      inner_data: data_input
    run:
      class: GalaxyWorkflow
      inputs:
        inner_text: text
        inner_data: data
      outputs:
        text_out:
          outputSource: inner_text
        data_out:
          outputSource: cat/out_file1
      steps:
        cat:
          tool_id: cat1
          in:
            input1: inner_data
  second:
    in:
      inner_text: first/text_out
      inner_data: first/data_out
    run:
      class: GalaxyWorkflow
      inputs:
        inner_text: text
        inner_data: data
      steps:
        cat:
          tool_id: cat1
          in:
            input1: inner_data
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": "some text", "1": {"src": "hda", "id": hda["id"]}}
            ).json()["id"]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            (second_step,) = (step for step in invocation["steps"] if step["workflow_step_label"] == "second")
            second_invocation = self.workflow_populator.get_invocation(second_step["subworkflow_invocation_id"])
            assert second_invocation["input_step_parameters"]["inner_text"]["parameter_value"] == "some text"

    def test_nested_subworkflows_limited(self):
        # A subworkflow in a subworkflow shares the limit of the outermost scheduling iteration.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list
outputs:
  outer_output:
    outputSource: middle/middle_output
steps:
  middle:
    in:
      middle_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        middle_input:
          type: collection
          collection_type: list
      outputs:
        middle_output:
          outputSource: inner/inner_output
      steps:
        inner:
          in:
            inner_input: middle_input
          run:
            class: GalaxyWorkflow
            inputs:
              inner_input:
                type: collection
                collection_type: list
            outputs:
              inner_output:
                outputSource: cat/out_file1
            steps:
              cat:
                tool_id: cat1
                in:
                  input1: inner_input
""")
        with self.dataset_populator.test_history() as history_id:
            hdca = self._create_list(history_id)
            jobs_created_per_execution = self._invoke_and_count_jobs_per_execution(workflow_id, history_id, hdca)
            assert sum(jobs_created_per_execution) == 3, jobs_created_per_execution
            assert max(jobs_created_per_execution) == 1, jobs_created_per_execution

    def test_mapped_over_subworkflow_limited(self):
        # The subworkflow takes a dataset and is mapped over a list. Its steps are mapped over
        # with the collection information of the subworkflow step in every scheduling iteration.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list
outputs:
  outer_output:
    outputSource: nested/inner_output
steps:
  nested:
    in:
      inner_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      outputs:
        inner_output:
          outputSource: second_cat/out_file1
      steps:
        first_cat:
          tool_id: cat1
          in:
            input1: inner_input
        second_cat:
          tool_id: cat1
          in:
            input1: first_cat/out_file1
""")
        with self.dataset_populator.test_history() as history_id:
            hdca = self._create_list(history_id)
            jobs_created_per_execution = self._invoke_and_count_jobs_per_execution(workflow_id, history_id, hdca)
            assert sum(jobs_created_per_execution) == 6, jobs_created_per_execution
            assert max(jobs_created_per_execution) == 1, jobs_created_per_execution

    def _invoke_and_count_jobs_per_execution(self, workflow_id: str, history_id: str, hdca: dict) -> list[int]:
        """Run the workflow on the list and return how many jobs each execution of a tool step created."""
        jobs_created_per_execution = []
        execute = ToolModule.execute

        def count_created_jobs(module, trans, progress, invocation_step, **kwargs):
            jobs_before = progress.jobs_scheduled_this_iteration
            try:
                return execute(module, trans, progress, invocation_step, **kwargs)
            finally:
                jobs_created_per_execution.append(progress.jobs_scheduled_this_iteration - jobs_before)

        with patch.object(ToolModule, "execute", count_created_jobs):
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": hdca["id"]}}
            ).json()["id"]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

        # The parent only completes if the subworkflow invocation does.
        self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
        invocation = self.workflow_populator.get_invocation(invocation_id)
        output_hdca = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["output_collections"]["outer_output"]["id"]
        )
        assert output_hdca["element_count"] == 3, output_hdca
        return jobs_created_per_execution

    def _create_list(self, history_id: str) -> dict:
        hdca = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=["a\n", "b\n", "c\n"], wait=True
        ).json()["output_collections"][0]
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        return hdca

    def test_cached_mapped_step_reordered_input_not_marked_copied(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(CAT_LIST_WORKFLOW)
        with self.dataset_populator.test_history() as history_id:
            named_hdas = [
                (name, self.dataset_populator.new_dataset(history_id, content=f"{name}\n", wait=True))
                for name in ("a", "b", "c")
            ]
            first_invocation_id = self._invoke_cat_list(workflow_id, history_id, named_hdas)
            first_jobs = self.workflow_populator.get_invocation_jobs(first_invocation_id)
            assert len(first_jobs) == 3, first_jobs

            cached_invocation_id = self._invoke_cat_list(
                workflow_id, history_id, list(reversed(named_hdas)), use_cached_job=True
            )
            cached_jobs = self.workflow_populator.get_invocation_jobs(cached_invocation_id)
            assert len(cached_jobs) == 3, cached_jobs
            assert self._copied_from_job_ids(cached_jobs) == sorted(job["id"] for job in first_jobs)
            self._assert_cat_outputs_match_identifiers(history_id, cached_invocation_id)

            # Every element hit the cache, but in a different order than the first run's collection.
            cached_hdca = self._cat_step_output_collection(cached_invocation_id)
            assert cached_hdca.copied_from_history_dataset_collection_association_id is None

    def test_cached_mapped_step_partial_cache_hits(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(CAT_LIST_WORKFLOW)
        with self.dataset_populator.test_history() as history_id:
            named_hdas = [
                (name, self.dataset_populator.new_dataset(history_id, content=f"{name}\n", wait=True))
                for name in ("a", "b", "c")
            ]
            first_invocation_id = self._invoke_cat_list(workflow_id, history_id, named_hdas[1:])
            first_jobs = self.workflow_populator.get_invocation_jobs(first_invocation_id)
            assert len(first_jobs) == 2, first_jobs

            # The uncached element comes first, so loop position and job index differ on later iterations.
            cached_invocation_id = self._invoke_cat_list(workflow_id, history_id, named_hdas, use_cached_job=True)
            cached_jobs = self.workflow_populator.get_invocation_jobs(cached_invocation_id)
            assert len(cached_jobs) == 3, cached_jobs
            assert self._copied_from_job_ids(cached_jobs) == sorted(job["id"] for job in first_jobs)
            # A slice looking up its cached job by loop position rather than
            # job index would copy another element's job and its output.
            self._assert_cat_outputs_match_identifiers(history_id, cached_invocation_id)

            cached_hdca = self._cat_step_output_collection(cached_invocation_id)
            assert cached_hdca.copied_from_history_dataset_collection_association_id is None

    def test_mapped_step_records_one_tool_execution(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(CAT_LIST_WORKFLOW)
        with self.dataset_populator.test_history() as history_id:
            named_hdas = [
                (name, self.dataset_populator.new_dataset(history_id, content=f"{name}\n", wait=True))
                for name in ("a", "b", "c")
            ]
            invocation_id = self._invoke_cat_list(workflow_id, history_id, named_hdas)
            invocation = self._app.model.session.get(WorkflowInvocation, self._app.security.decode_id(invocation_id))
            assert invocation
            (step,) = (step for step in invocation.steps if step.workflow_step.label == "cat")
            tool_execution = step.tool_execution
            assert tool_execution
            assert len(tool_execution.jobs) == 3
            assert tool_execution.tool_state_validated
            tool_state = tool_execution.tool_state
            assert tool_state
            assert tool_state["input1"]["__class__"] == "Batch"

    def _assert_cat_outputs_match_identifiers(self, history_id: str, invocation_id: str) -> None:
        """Each element of the cat step's output holds the content of the input element with its identifier."""
        hdca = self._cat_step_output_collection(invocation_id)
        contents = {}
        for element in hdca.collection.elements:
            assert element.hda
            contents[element.element_identifier] = self.dataset_populator.get_history_dataset_content(
                history_id, dataset_id=self._app.security.encode_id(element.hda.id)
            )
        assert contents == {name: f"{name}\n" for name in ("a", "b", "c")}, contents

    def _invoke_cat_list(
        self, workflow_id: str, history_id: str, named_hdas: list, use_cached_job: bool = False
    ) -> str:
        element_identifiers = [{"name": name, "src": "hda", "id": hda["id"]} for name, hda in named_hdas]
        hdca = self.dataset_collection_populator.create_list_in_history(
            history_id, element_identifiers=element_identifiers, direct_upload=False, copy_elements=False
        ).json()
        invocation_id = self.workflow_populator.invoke_workflow_and_wait(
            workflow_id,
            history_id=history_id,
            inputs={"0": {"src": "hdca", "id": hdca["id"]}},
            request={"use_cached_job": True} if use_cached_job else None,
        ).json()["id"]
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        return invocation_id

    def _copied_from_job_ids(self, jobs: list) -> list[str]:
        """Return the sorted ids of the jobs the given jobs were copied from."""
        copied_from = (
            self.dataset_populator.get_job_details(job["id"], full=True).json()["copied_from_job_id"] for job in jobs
        )
        return sorted(job_id for job_id in copied_from if job_id is not None)

    def _cat_step_output_collection(self, invocation_id: str) -> HistoryDatasetCollectionAssociation:
        invocation = self._app.model.session.get(WorkflowInvocation, self._app.security.decode_id(invocation_id))
        assert invocation
        (step,) = (step for step in invocation.steps if step.workflow_step.label == "cat")
        (hdca,) = {output.dataset_collection for output in step.output_dataset_collections}
        return hdca


class TestFailedSchedulingAttempt(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    def test_cached_mapped_step_scheduled_once_per_element(self):
        # A scheduling attempt that fails in the database is rolled back and repeated. The jobs
        # of the step scheduled just before the failure are committed by then, but the step is
        # still new. With the job cache on, each repeated attempt created those jobs again.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list
steps:
  cat:
    tool_id: cat1
    in:
      input1: input_collection
  downstream:
    tool_id: cat1
    in:
      input1: cat/out_file1
""")
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a\n", "b\n", "c\n"], wait=True
            ).json()["output_collections"][0]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {"0": {"src": "hdca", "id": hdca["id"]}}
            # Fill the job cache, so that every element of the next run is a cache hit.
            self.workflow_populator.invoke_workflow_and_wait(workflow_id, history_id=history_id, inputs=inputs)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            failing_attempts = 2
            execute = ToolModule.execute

            def fail_before_downstream_step(module, trans, progress, invocation_step, **kwargs):
                nonlocal failing_attempts
                if failing_attempts and invocation_step.workflow_step.label == "downstream":
                    failing_attempts -= 1
                    _fail_in_database(trans.sa_session)
                return execute(module, trans, progress, invocation_step, **kwargs)

            with patch.object(ToolModule, "execute", fail_before_downstream_step):
                invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                    workflow_id, history_id=history_id, inputs=inputs, request={"use_cached_job": True}
                ).json()["id"]
                self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            assert failing_attempts == 0

            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            (step,) = (step for step in invocation["steps"] if step["workflow_step_label"] == "cat")
            assert len(step["jobs"]) == 3, step["jobs"]
            # Without cache hits the already populated output elements would hide the problem.
            for job in step["jobs"]:
                job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
                assert job_details["copied_from_job_id"] is not None, job_details

    def test_unmapped_step_scheduled_once(self):
        # A step that is not mapped over created another job on every repeated attempt.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  data_input: data
steps:
  cat:
    tool_id: cat1
    in:
      input1: data_input
  downstream:
    tool_id: cat1
    in:
      input1: cat/out_file1
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            failing_attempts = 2
            execute = ToolModule.execute

            def fail_before_downstream_step(module, trans, progress, invocation_step, **kwargs):
                nonlocal failing_attempts
                if failing_attempts and invocation_step.workflow_step.label == "downstream":
                    failing_attempts -= 1
                    _fail_in_database(trans.sa_session)
                return execute(module, trans, progress, invocation_step, **kwargs)

            with patch.object(ToolModule, "execute", fail_before_downstream_step):
                invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                    workflow_id, history_id=history_id, inputs={"0": {"src": "hda", "id": hda["id"]}}
                ).json()["id"]
                self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            assert failing_attempts == 0

            # The jobs of the invocation only list the job the step ended up with.
            cat_jobs = self.dataset_populator.history_jobs_for_tool(history_id, "cat1")
            assert len(cat_jobs) == 2, cat_jobs
            # The outputs of the job of the first attempt are the outputs of the step.
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            steps = {step["workflow_step_label"]: step for step in invocation["steps"]}
            downstream_job = self.dataset_populator.get_job_details(steps["downstream"]["job_id"], full=True).json()
            assert downstream_job["inputs"]["input1"]["id"] == steps["cat"]["outputs"]["out_file1"]["id"]

    def test_invocation_failed_after_repeated_failed_attempts(self):
        # An attempt that keeps failing is tried again after a growing delay and then gives up.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  data_input: data
steps:
  cat:
    tool_id: cat1
    in:
      input1: data_input
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            attempt_times = []

            def fail_always(module, trans, progress, invocation_step, **kwargs):
                attempt_times.append(time.monotonic())
                _fail_in_database(trans.sa_session)

            with (
                patch.object(ToolModule, "execute", fail_always),
                patch("galaxy.workflow.scheduling_manager.MAX_FAILED_SCHEDULING_ATTEMPTS", 3),
                patch("galaxy.workflow.scheduling_manager.FAILED_ATTEMPT_DELAY_SECONDS", 3.0),
            ):
                invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                    workflow_id, history_id=history_id, inputs={"0": {"src": "hda", "id": hda["id"]}}
                )
                state = self.workflow_populator.wait_for_invocation(workflow_id, invocation_id, assert_ok=False)
            assert state == "failed"
            assert len(attempt_times) == 3, attempt_times
            # The delay doubles, and without a delay the attempts are a monitor sleep of a second apart.
            assert attempt_times[1] - attempt_times[0] >= 3.0, attempt_times
            assert attempt_times[2] - attempt_times[1] >= 6.0, attempt_times
            invocation = self.workflow_populator.get_invocation(invocation_id)
            (message,) = invocation["messages"]
            assert message["reason"] == "unexpected_failure"
            assert message["details"] == "Scheduling the workflow invocation failed 3 times in a row."
            assert not self.dataset_populator.history_jobs_for_tool(history_id, "cat1")


class TestFailedSchedulingAttemptWithJobsTrackedInDatabase(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # A job handler is assigned in the database. The default for a single process is to queue
        # jobs in memory, where a job that was committed is queued as well.
        config["job_config"] = {
            "runners": {"local": {"load": "galaxy.jobs.runners.local:LocalJobRunner", "workers": 2}},
            "handling": {"assign": ["db-self"]},
            "execution": {"default": "local", "environments": {"local": {"runner": "local"}}},
        }

    def test_failed_handler_assignment_is_tried_again(self):
        # The job handler is assigned in the transaction that creates the jobs. If that fails, no
        # job of the step is committed and the next attempt creates them.
        self._schedule_with_failing_handler_assignment()

    def test_recorded_jobs_enqueued_by_next_attempt(self):
        # Jobs that were committed before a job handler was assigned to them, which is what an
        # attempt that failed in between left behind before the handler was assigned in the same
        # transaction. The next attempt does not create them again, so it has to assign the handler.
        with patch.object(JobManager, "enqueue_within_transaction", False):
            self._schedule_with_failing_handler_assignment()

    def _schedule_with_failing_handler_assignment(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  data_input: data
  input_collection:
    type: collection
    collection_type: list
steps:
  cat:
    tool_id: cat1
    in:
      input1: data_input
  mapped_cat:
    tool_id: cat1
    in:
      input1: input_collection
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a\n", "b\n", "c\n"], wait=True
            ).json()["output_collections"][0]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            # The first call is for the job of the step that is not mapped over, the second one
            # assigns that job in the next attempt, the third is for the first mapped-over job.
            failing_calls = {1, 3}
            calls = 0
            enqueue = JobManager.enqueue

            def fail_before_handler_assigned(job_manager, job, **kwargs):
                nonlocal calls
                calls += 1
                if calls in failing_calls:
                    _fail_in_database(object_session(job))
                return enqueue(job_manager, job, **kwargs)

            with patch.object(JobManager, "enqueue", fail_before_handler_assigned):
                invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                    workflow_id,
                    history_id=history_id,
                    inputs={"0": {"src": "hda", "id": hda["id"]}, "1": {"src": "hdca", "id": hdca["id"]}},
                ).json()["id"]
                self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            assert calls == 6, calls

            cat_jobs = self.dataset_populator.history_jobs_for_tool(history_id, "cat1")
            assert len(cat_jobs) == 4, cat_jobs
            assert {job["state"] for job in cat_jobs} == {"ok"}, cat_jobs
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            steps = {step["workflow_step_label"]: step for step in invocation["steps"]}
            assert len(steps["cat"]["jobs"]) == 1, steps["cat"]
            assert len(steps["mapped_cat"]["jobs"]) == 3, steps["mapped_cat"]


PAUSED_SUBWORKFLOW = """
class: GalaxyWorkflow
inputs:
  should_run: boolean
  data_input: data
steps:
  nested:
    in:
      inner_input: data_input
      should_run: should_run
    when: $(inputs.should_run)
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
        should_run: boolean
      steps:
        pause:
          type: pause
          in:
            input: inner_input
        cat:
          tool_id: cat1
          in:
            input1: pause/output
"""

# The outputs of the subworkflow are not known before the pause is reviewed.
PAUSED_SUBWORKFLOW_WITH_OUTPUT = (
    PAUSED_SUBWORKFLOW.replace(
        """
      steps:
        pause:""",
        """
      outputs:
        inner_output:
          outputSource: cat/out_file1
      steps:
        pause:""",
    )
    + """
  downstream:
    tool_id: cat1
    in:
      input1: nested/inner_output
"""
)

FAILING_STEP = """
  fails:
    tool_id: cat1
    in:
      input1: data_input
    when: $("not_a_boolean")
"""


class TestSubworkflowScheduling(integration_util.IntegrationTestCase):
    """A subworkflow invocation is scheduled by the subworkflow step of its parent, not on its own."""

    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def test_skipped_subworkflow_resumed_after_pause(self):
        # The subworkflow step is scheduled right away, because the subworkflow has no outputs.
        # The step after the pause is still scheduled by the parent, which knows it is skipped.
        self._test_skipped_subworkflow_resumed_after_pause(PAUSED_SUBWORKFLOW)

    def test_skipped_subworkflow_with_output_resumed_after_pause(self):
        self._test_skipped_subworkflow_resumed_after_pause(PAUSED_SUBWORKFLOW_WITH_OUTPUT)

    def _test_skipped_subworkflow_resumed_after_pause(self, workflow: str):
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(workflow, history_id, should_run=False)
            # Nothing but the reviewed step changes. Scheduling the subworkflow on its own ran the
            # skipped step for real, and its parent only looked at it again after five minutes.
            self._review_pause(subworkflow_invocation_id)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, None, invocation_id)
            subworkflow_invocation = self.workflow_populator.get_invocation(
                subworkflow_invocation_id, step_details=True
            )
            assert subworkflow_invocation["state"] in ("scheduled", "completed"), subworkflow_invocation
            (cat_step,) = (step for step in subworkflow_invocation["steps"] if step["workflow_step_label"] == "cat")
            assert [job["state"] for job in cat_step["jobs"]] == ["skipped"], cat_step["jobs"]

    def test_parent_ready_until_subworkflow_scheduled(self):
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(PAUSED_SUBWORKFLOW, history_id)
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            (nested_step,) = (step for step in invocation["steps"] if step["workflow_step_label"] == "nested")
            # The step has all its outputs, but the invocation is not done scheduling.
            assert nested_step["state"] == "scheduled", nested_step
            assert invocation["state"] == "ready", invocation
            self._review_pause(subworkflow_invocation_id)
            self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
            assert self.workflow_populator.get_invocation(subworkflow_invocation_id)["state"] == "completed"

    def test_subworkflow_fails_with_parent(self):
        # Nobody schedules the steps left in a subworkflow invocation once its parent failed.
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(
                PAUSED_SUBWORKFLOW + FAILING_STEP, history_id, wait_for_pause=False
            )
            assert self.workflow_populator.wait_for_invocation(None, invocation_id, assert_ok=False) == "failed"
            assert (
                self.workflow_populator.wait_for_invocation(None, subworkflow_invocation_id, assert_ok=False)
                == "failed"
            )
            (message,) = self.workflow_populator.get_invocation(subworkflow_invocation_id)["messages"]
            assert message["reason"] == "unexpected_failure"
            assert message["details"] == "The workflow invocation this subworkflow invocation is part of failed."

    def test_subworkflow_never_invoked_fails_with_parent(self):
        # The parent fails before it reaches the subworkflow step. The subworkflow invocation has
        # no handler then, so the scheduler never looks at it.
        workflow = PAUSED_SUBWORKFLOW.replace("steps:\n  nested:", f"steps:{FAILING_STEP}  nested:")
        workflow_id = self.workflow_populator.upload_yaml_workflow(workflow)
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": True, "1": {"src": "hda", "id": hda["id"]}}
            )
            assert self.workflow_populator.wait_for_invocation(None, invocation_id, assert_ok=False) == "failed"
            session = self._app.model.session
            invocation = session.get(WorkflowInvocation, self._app.security.decode_id(invocation_id))
            assert invocation
            assert [step.workflow_step.label for step in invocation.steps] == ["should_run", "data_input", "fails"]
            (association,) = invocation.subworkflow_invocations
            assert association.subworkflow_invocation.state == "failed"
            session.close()

    def test_rejected_pause_in_subworkflow_leaves_parent(self):
        # The parent has what it needs from the subworkflow. Rejecting the pause cancels the
        # subworkflow invocation, and the parent finishes scheduling without the steps left in it.
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(PAUSED_SUBWORKFLOW, history_id)
            self._review_pause(subworkflow_invocation_id, action=False)
            assert self.workflow_populator.wait_for_invocation(None, invocation_id) == "scheduled"
            assert (
                self.workflow_populator.wait_for_invocation(None, subworkflow_invocation_id, assert_ok=False)
                == "cancelled"
            )
            (message,) = self.workflow_populator.get_invocation(subworkflow_invocation_id)["messages"]
            assert message["reason"] == "cancelled_on_review"
            assert not self.dataset_populator.history_jobs_for_tool(history_id, "cat1")

    def test_rejected_pause_in_subworkflow_cancels_parent_waiting_for_its_outputs(self):
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(PAUSED_SUBWORKFLOW_WITH_OUTPUT, history_id)
            self._review_pause(subworkflow_invocation_id, action=False)
            assert self.workflow_populator.wait_for_invocation(None, invocation_id, assert_ok=False) == "cancelled"
            (message,) = self.workflow_populator.get_invocation(invocation_id)["messages"]
            assert message["reason"] == "cancelled_on_review"
            assert (
                self.workflow_populator.wait_for_invocation(None, subworkflow_invocation_id, assert_ok=False)
                == "cancelled"
            )
            (message,) = self.workflow_populator.get_invocation(subworkflow_invocation_id)["messages"]
            assert message["reason"] == "cancelled_on_review"

    def test_failure_in_subworkflow_recorded_on_subworkflow_invocation(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  data_input: data
steps:
  nested:
    in:
      inner_input: data_input
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      steps:
        fails:
          tool_id: cat1
          in:
            input1: inner_input
          when: $("not_a_boolean")
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": {"src": "hda", "id": hda["id"]}}
            )
            assert self.workflow_populator.wait_for_invocation(None, invocation_id, assert_ok=False) == "failed"
            (message,) = self.workflow_populator.get_invocation(invocation_id)["messages"]
            assert message["reason"] == "when_not_boolean"
            assert message["workflow_step_index_path"] == [1]

            subworkflow_invocation = self.workflow_populator.get_invocation(
                self._subworkflow_invocation_id(invocation_id)
            )
            assert subworkflow_invocation["state"] == "failed", subworkflow_invocation
            (subworkflow_message,) = subworkflow_invocation["messages"]
            assert subworkflow_message["reason"] == "when_not_boolean"
            assert subworkflow_message["workflow_step_id"] == message["workflow_step_id"]

    def test_cancelled_subworkflow_cancels_parent_waiting_for_its_outputs(self):
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(PAUSED_SUBWORKFLOW_WITH_OUTPUT, history_id)
            self.workflow_populator.cancel_invocation(subworkflow_invocation_id)
            assert self.workflow_populator.wait_for_invocation(None, invocation_id, assert_ok=False) == "cancelled"
            (message,) = self.workflow_populator.get_invocation(invocation_id)["messages"]
            assert message["reason"] == "user_request"
            assert not self.dataset_populator.history_jobs_for_tool(history_id, "cat1")

    def test_cancelled_subworkflow_without_outputs_leaves_parent(self):
        # The parent has what it needs from the subworkflow, so it finishes without the steps
        # that are left in the cancelled subworkflow invocation.
        with self.dataset_populator.test_history() as history_id:
            invocation_id, subworkflow_invocation_id = self._invoke_paused(PAUSED_SUBWORKFLOW, history_id)
            self.workflow_populator.cancel_invocation(subworkflow_invocation_id)
            # It is not completed, that takes a completed subworkflow invocation.
            assert self.workflow_populator.wait_for_invocation(None, invocation_id) == "scheduled"
            assert (
                self.workflow_populator.wait_for_invocation(None, subworkflow_invocation_id, assert_ok=False)
                == "cancelled"
            )
            assert not self.dataset_populator.history_jobs_for_tool(history_id, "cat1")

    def _invoke_paused(
        self, workflow: str, history_id: str, should_run: bool = True, wait_for_pause: bool = True
    ) -> tuple[str, str]:
        """Invoke the workflow and return the ids of its invocation and of its subworkflow invocation."""
        workflow_id = self.workflow_populator.upload_yaml_workflow(workflow)
        hda = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"0": should_run, "1": {"src": "hda", "id": hda["id"]}}
        )
        subworkflow_invocation_id = self._subworkflow_invocation_id(invocation_id)
        if wait_for_pause:
            self._pause_step(subworkflow_invocation_id)
        return invocation_id, subworkflow_invocation_id

    def _subworkflow_invocation_id(self, invocation_id: str) -> str:
        def subworkflow_invocation_id():
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            for step in invocation["steps"]:
                if step["workflow_step_label"] == "nested":
                    return step["subworkflow_invocation_id"]
            return None

        return wait_on(subworkflow_invocation_id, "the subworkflow step to be invoked")

    def _pause_step(self, subworkflow_invocation_id: str) -> dict:
        def pause_step():
            invocation = self.workflow_populator.get_invocation(subworkflow_invocation_id, step_details=True)
            for step in invocation["steps"]:
                if step["workflow_step_label"] == "pause":
                    return step
            return None

        return wait_on(pause_step, "the subworkflow to reach its pause step")

    def _review_pause(self, subworkflow_invocation_id: str, action: bool = True) -> None:
        pause_step = self._pause_step(subworkflow_invocation_id)
        response = self._put(
            f"invocations/{subworkflow_invocation_id}/steps/{pause_step['id']}", data={"action": action}, json=True
        )
        self._assert_status_code_is(response, 200)


def _fail_in_database(session) -> None:
    """Fail like a statement timeout or a deadlock does.

    The database rejects the row, and the failed flush leaves the session unusable. The invocation
    cannot be marked as failed then, so the scheduler tries it again.
    """
    session.add(WorkflowInvocationStep())
    session.flush()
