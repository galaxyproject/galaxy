""" """

import base64
from typing import (
    Any,
)

import requests

from galaxy_test.base.api_asserts import assert_status_code_is_ok
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    skip_without_tool,
    WorkflowPopulator,
)
from ._framework import ApiTestCase


class TestToolExecution(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    @skip_without_tool("gx_int")
    def test_validation(self):
        with self.dataset_populator.test_history() as history_id:
            self._assert_request_validates("gx_int", history_id, {"parameter": 5})
            self._assert_request_invalid("gx_int", history_id, {"parameter": None})
            self._assert_request_invalid("gx_int", history_id, {"parameter": "5"})

    @skip_without_tool("gx_int")
    def test_execution(self):
        with self.dataset_populator.test_history() as history_id:
            response = self._run("gx_int", history_id, {"parameter": 5})
            assert_status_code_is_ok(response)
            response_json = response.json()
            tool_request_id = response_json.get("tool_request_id")
            task_result = response_json["task_result"]
            history_tool_requests = self.dataset_populator.get_history_tool_requests(history_id)
            assert tool_request_id in [tr["id"] for tr in history_tool_requests]
            self.dataset_populator.wait_on_task_object(task_result)
            state = self.dataset_populator.wait_on_tool_request(tool_request_id)
            assert state
            jobs = self.galaxy_interactor.jobs_for_tool_request(tool_request_id)
            self.dataset_populator.wait_for_jobs(jobs, assert_ok=True)

    @skip_without_tool("gx_data")
    def test_execution_with_src_urls(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            url = self._hello_url(test_http_server)
            response = self._run(
                "gx_data",
                history_id,
                {
                    "parameter": {
                        "src": "url",
                        "url": url,
                        "ext": "txt",
                    }
                },
            )
            assert_status_code_is_ok(response)
            response_json = response.json()
            tool_request_id = response_json.get("tool_request_id")
            task_result = response_json["task_result"]
            self.dataset_populator.wait_on_task_object(task_result)
            state = self.dataset_populator.wait_on_tool_request(tool_request_id)
            assert state, str(self.dataset_populator.get_tool_request(tool_request_id))
            jobs = self.galaxy_interactor.jobs_for_tool_request(tool_request_id)
            self.dataset_populator.wait_for_jobs(jobs, assert_ok=True)
            if len(jobs) != 1:
                raise Exception(f"Found incorrect number of jobs for tool request - was expecting a single job {jobs}")
            assert len(jobs) == 1, jobs
            job_id = jobs[0]["id"]
            job_outputs = self.galaxy_interactor.job_outputs(job_id)
            assert len(job_outputs) == 1
            job_output = job_outputs[0]
            assert job_output["name"] == "output"
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=job_output["dataset"])
            assert content == "Hello World!"

            # verify input was not left deferred and materialized before the job started
            input_dataset_details = self.dataset_populator.get_history_dataset_details(history_id, hid=1)
            assert input_dataset_details["state"] == "ok", input_dataset_details

    @skip_without_tool("gx_data")
    def test_execution_with_deferred_src_urls(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            url = self._hello_url(test_http_server)
            response = self._run(
                "gx_data",
                history_id,
                {
                    "parameter": {
                        "src": "url",
                        "url": url,
                        "ext": "txt",
                        "deferred": True,
                    }
                },
            )
            assert_status_code_is_ok(response)
            response_json = response.json()
            tool_request_id = response_json.get("tool_request_id")
            task_result = response_json["task_result"]
            self.dataset_populator.wait_on_task_object(task_result)
            state = self.dataset_populator.wait_on_tool_request(tool_request_id)
            assert state, str(self.dataset_populator.get_tool_request(tool_request_id))
            jobs = self.galaxy_interactor.jobs_for_tool_request(tool_request_id)
            self.dataset_populator.wait_for_jobs(jobs, assert_ok=True)
            if len(jobs) != 1:
                raise Exception(f"Found incorrect number of jobs for tool request - was expecting a single job {jobs}")
            assert len(jobs) == 1, jobs
            job_id = jobs[0]["id"]
            job_outputs = self.galaxy_interactor.job_outputs(job_id)
            assert len(job_outputs) == 1
            job_output = job_outputs[0]
            assert job_output["name"] == "output"
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=job_output["dataset"])
            assert content == "Hello World!"

            # verify input was left deferred and infer must have been materialized just for the job
            input_dataset_details = self.dataset_populator.get_history_dataset_details(history_id, hid=1)
            assert input_dataset_details["state"] == "deferred", input_dataset_details

    @skip_without_tool("gx_data_collection_list")
    def test_execution_with_deferred_list(self):
        with self.dataset_populator.test_history() as history_id:
            input_b64_1 = base64.b64encode(b"Hello World!\n").decode("utf-8")
            input_b64_2 = base64.b64encode(b"It is me - a collection!\n").decode("utf-8")
            response = self._run(
                "gx_data_collection_list",
                history_id,
                {
                    "parameter": {
                        "class": "Collection",
                        "collection_type": "list",
                        "elements": [
                            {
                                "class": "File",
                                "identifier": "mycoolelement",
                                "url": f"base64://{input_b64_1}",
                                "ext": "txt",
                                "deferred": True,
                            },
                            {
                                "class": "File",
                                "identifier": "mycoolelement2",
                                "url": f"base64://{input_b64_2}",
                                "ext": "txt",
                                "deferred": False,
                            },
                        ],
                    },
                },
            )
            assert_status_code_is_ok(response)
            response_json = response.json()
            tool_request_id = response_json.get("tool_request_id")
            task_result = response_json["task_result"]
            self.dataset_populator.wait_on_task_object(task_result)
            state = self.dataset_populator.wait_on_tool_request(tool_request_id)
            assert state, str(self.dataset_populator.get_tool_request(tool_request_id))
            jobs = self.galaxy_interactor.jobs_for_tool_request(tool_request_id)
            self.dataset_populator.wait_for_jobs(jobs, assert_ok=True)
            if len(jobs) != 1:
                raise Exception(f"Found incorrect number of jobs for tool request - was expecting a single job {jobs}")
            assert len(jobs) == 1, jobs
            job_id = jobs[0]["id"]
            job_outputs = self.galaxy_interactor.job_outputs(job_id)
            assert len(job_outputs) == 1
            job_output = job_outputs[0]
            assert job_output["name"] == "output"
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=job_output["dataset"])
            assert content == "Hello World!\nIt is me - a collection!\n"

    @skip_without_tool("gx_data_collection")
    def test_execution_with_deferred_nested_list(self):
        with self.dataset_populator.test_history() as history_id:
            input_b64_1 = base64.b64encode(b"Hello World!\n").decode("utf-8")
            input_b64_2 = base64.b64encode(b"It is me - a collection!\n").decode("utf-8")
            response = self._run(
                "gx_data_collection",
                history_id,
                {
                    "parameter": {
                        "class": "Collection",
                        "collection_type": "list:list",
                        "elements": [
                            {
                                # Why is this needed? Planemo doesn't require this class right?
                                # wait is it needed?
                                "class": "Collection",
                                "identifier": "outer_element",
                                "collection_type": "list",
                                "elements": [
                                    {
                                        "class": "File",
                                        "identifier": "mycoolelement",
                                        "url": f"base64://{input_b64_1}",
                                        "ext": "txt",
                                        "deferred": True,
                                    },
                                    {
                                        "class": "File",
                                        "identifier": "mycoolelement2",
                                        "url": f"base64://{input_b64_2}",
                                        "ext": "txt",
                                        "deferred": False,
                                    },
                                ],
                            }
                        ],
                    },
                },
            )
            assert_status_code_is_ok(response)
            response_json = response.json()
            tool_request_id = response_json.get("tool_request_id")
            task_result = response_json["task_result"]
            self.dataset_populator.wait_on_task_object(task_result)
            state = self.dataset_populator.wait_on_tool_request(tool_request_id)
            assert state, str(self.dataset_populator.get_tool_request(tool_request_id))
            jobs = self.galaxy_interactor.jobs_for_tool_request(tool_request_id)
            self.dataset_populator.wait_for_jobs(jobs, assert_ok=True)
            if len(jobs) != 1:
                raise Exception(f"Found incorrect number of jobs for tool request - was expecting a single job {jobs}")
            assert len(jobs) == 1, jobs
            job_id = jobs[0]["id"]
            job_outputs = self.galaxy_interactor.job_outputs(job_id)
            assert len(job_outputs) == 1
            job_output = job_outputs[0]
            assert job_output["name"] == "output"
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=job_output["dataset"])
            assert content == "Hello World!\nIt is me - a collection!\n"

    def _assert_request_validates(self, tool_id: str, history_id: str, inputs: dict[str, Any]):
        response = self._run(tool_id, history_id, inputs)
        assert response.status_code == 200

    @skip_without_tool("gx_data")
    def test_batch_request_records_one_tool_execution_per_job(self):
        with self.dataset_populator.test_history() as history_id:
            hdas = [self.dataset_populator.new_dataset(history_id, content=c, wait=True) for c in ("a", "b")]
            batch = {"__class__": "Batch", "values": [{"src": "hda", "id": hda["id"]} for hda in hdas]}
            tool_request_id = self._run_and_wait("gx_data", history_id, {"parameter": batch})
            executions = self._graph_tool_executions(history_id)
            assert len(executions) == 2, executions
            input_ids = set()
            for execution in executions:
                assert execution["tool_request_id"] == tool_request_id
                assert execution["tool_state_validated"] is True
                assert len(execution["jobs"]) == 1
                input_ids.add(execution["tool_state"]["parameter"]["id"])
            assert input_ids == {hda["id"] for hda in hdas}
            assert [tr["id"] for tr in self.dataset_populator.get_history_tool_requests(history_id)] == [
                tool_request_id
            ]

    @skip_without_tool("gx_data")
    def test_mapped_request_records_one_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a", "b"], wait=True
            ).json()["outputs"][0]
            batch = {"__class__": "Batch", "values": [{"src": "hdca", "id": hdca["id"]}]}
            tool_request_id = self._run_and_wait("gx_data", history_id, {"parameter": batch})
            (execution,) = self._graph_tool_executions(history_id)
            assert execution["tool_request_id"] == tool_request_id
            assert execution["tool_state"]["parameter"]["__class__"] == "Batch"
            assert len(execution["jobs"]) == 2

    @skip_without_tool("cat_data_and_sleep")
    def test_dataset_batch_linked_with_map_over_records_one_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a", "b"], wait=True
            ).json()["outputs"][0]
            hdas = [self.dataset_populator.new_dataset(history_id, content=c, wait=True) for c in ("x", "y")]
            inputs = {
                "input1": {"__class__": "Batch", "values": [{"src": "hdca", "id": hdca["id"]}]},
                "queries": [
                    {"input2": {"__class__": "Batch", "values": [{"src": "hda", "id": hda["id"]} for hda in hdas]}}
                ],
            }
            self._run_and_wait("cat_data_and_sleep", history_id, inputs)
            (execution,) = self._graph_tool_executions(history_id)
            assert execution["tool_state"]["input1"]["__class__"] == "Batch"
            assert execution["tool_state"]["queries"][0]["input2"]["__class__"] == "Batch"
            assert len(execution["jobs"]) == 2

    @skip_without_tool("cat_data_and_sleep")
    def test_unlinked_dataset_batch_with_map_over_records_one_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a", "b"], wait=True
            ).json()["outputs"][0]
            hdas = [self.dataset_populator.new_dataset(history_id, content=c, wait=True) for c in ("x", "y")]
            batch = {"__class__": "Batch", "linked": False, "values": [{"src": "hda", "id": hda["id"]} for hda in hdas]}
            inputs = {
                "input1": {"__class__": "Batch", "values": [{"src": "hdca", "id": hdca["id"]}]},
                "queries": [{"input2": batch}],
            }
            self._run_and_wait("cat_data_and_sleep", history_id, inputs)
            (execution,) = self._graph_tool_executions(history_id)
            assert execution["tool_state"]["queries"][0]["input2"] == batch

    @skip_without_tool("gx_data_collection")
    def test_batch_of_collections_records_one_tool_execution_per_job(self):
        with self.dataset_populator.test_history() as history_id:
            hdcas = [
                self.dataset_collection_populator.create_list_in_history(history_id, contents=[c], wait=True).json()[
                    "outputs"
                ][0]
                for c in ("a", "b")
            ]
            batch = {"__class__": "Batch", "values": [{"src": "hdca", "id": hdca["id"]} for hdca in hdcas]}
            self._run_and_wait("gx_data_collection", history_id, {"parameter": batch})
            executions = self._graph_tool_executions(history_id)
            assert [len(execution["jobs"]) for execution in executions] == [1, 1]
            input_ids = {execution["tool_state"]["parameter"]["id"] for execution in executions}
            assert input_ids == {hdca["id"] for hdca in hdcas}

    @skip_without_tool("cat_data_and_sleep")
    def test_unlinked_collections_record_one_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            hdcas = [
                self.dataset_collection_populator.create_list_in_history(
                    history_id, contents=contents, wait=True
                ).json()["outputs"][0]
                for contents in (["a", "b"], ["x", "y"])
            ]
            inputs = {
                "input1": {"__class__": "Batch", "linked": False, "values": [{"src": "hdca", "id": hdcas[0]["id"]}]},
                "queries": [
                    {
                        "input2": {
                            "__class__": "Batch",
                            "linked": False,
                            "values": [{"src": "hdca", "id": hdcas[1]["id"]}],
                        }
                    }
                ],
            }
            self._run_and_wait("cat_data_and_sleep", history_id, inputs)
            (execution,) = self._graph_tool_executions(history_id)
            assert len(execution["jobs"]) == 4

    @skip_without_tool("cat_data_and_sleep")
    def test_tool_execution_state_of_a_repeat_has_no_internal_keys(self):
        with self.dataset_populator.test_history() as history_id:
            hdas = [self.dataset_populator.new_dataset(history_id, content=c, wait=True) for c in ("x", "y")]
            inputs = {
                "input1": {"src": "hda", "id": hdas[0]["id"]},
                "queries": [{"input2": {"src": "hda", "id": hdas[1]["id"]}}],
            }
            self._run_and_wait("cat_data_and_sleep", history_id, inputs)
            (execution,) = self._graph_tool_executions(history_id)
            assert execution["tool_state"]["queries"] == inputs["queries"]
            assert execution["tool_state"]["input1"] == inputs["input1"]

    def test_workflow_step_records_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            self.workflow_populator.run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  cat:
    tool_id: cat1
    in:
      input1: input1
""",
                test_data={"input1": {"value": "1.bed", "type": "File"}},
                history_id=history_id,
            )
            (execution,) = self._graph_tool_executions(history_id)
            assert execution["tool_request_id"] is None
            assert execution["tool_state_validated"] is True
            assert execution["tool_state"]["input1"]["src"] == "hda"
            assert len(execution["jobs"]) == 1
            assert self.dataset_populator.get_history_tool_requests(history_id) == []

    def test_skipped_workflow_step_records_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            self.workflow_populator.run_workflow(
                """
class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  input1: data
steps:
  cat:
    tool_id: cat1
    in:
      input1: input1
      should_run: should_run
    when: $(inputs.should_run)
""",
                test_data={"input1": {"value": "1.bed", "type": "File"}, "should_run": {"value": False, "type": "raw"}},
                history_id=history_id,
                assert_ok=False,
            )
            (execution,) = self._graph_tool_executions(history_id)
            assert execution["tool_state"]["input1"]["src"] == "hda"
            assert execution["tool_state_validated"] is True
            (job,) = execution["jobs"]
            assert self.dataset_populator.get_job_details(job["id"]).json()["state"] == "skipped"

    def test_rerun_remaps_input_of_downstream_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            (paused_job,) = self._rerun_failed_upstream_job(
                history_id,
                """
class: GalaxyWorkflow
steps:
  props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  cat:
    tool_id: cat1
    in:
      input1: props/out_file1
""",
                {},
            )
            job_input = self.dataset_populator.get_job_details(paused_job["id"]).json()["inputs"]["input1"]
            execution = self._tool_execution_of_job(history_id, paused_job["id"])
            assert execution["tool_state"]["input1"] == {"src": "hda", "id": job_input["id"]}
            assert execution["tool_state_validated"] is True

    def test_rerun_remaps_shared_input_of_mapped_tool_execution(self):
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a\n", "b\n"], wait=True
            ).json()["outputs"][0]
            paused_jobs = self._rerun_failed_upstream_job(
                history_id,
                """
class: GalaxyWorkflow
inputs:
  input_list: collection
steps:
  props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  cat:
    tool_id: cat1
    in:
      input1: input_list
      queries_0|input2: props/out_file1
""",
                {"input_list": {"src": "hdca", "id": hdca["id"]}},
            )
            assert len(paused_jobs) == 2
            execution = self._tool_execution_of_job(history_id, paused_jobs[0]["id"])
            assert sorted(job["id"] for job in execution["jobs"]) == sorted(job["id"] for job in paused_jobs)
            for job in paused_jobs:
                job_input = self.dataset_populator.get_job_details(job["id"]).json()["inputs"]["queries_0|input2"]
                assert execution["tool_state"]["queries"][0]["input2"] == {"src": "hda", "id": job_input["id"]}
            assert execution["tool_state"]["input1"] == {
                "__class__": "Batch",
                "linked": True,
                "values": [{"src": "hdca", "id": hdca["id"]}],
            }

    @skip_without_tool("gx_int")
    def test_tool_execution_of_another_user_is_not_accessible(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_and_wait("gx_int", history_id, {"parameter": 5})
            (execution,) = self._graph_tool_executions(history_id)
            with self._different_user():
                response = self._get(f"tool_executions/{execution['id']}")
                assert response.status_code == 403, response.text

    def _run_and_wait(self, tool_id: str, history_id: str, inputs: dict[str, Any]) -> str:
        response = self._run(tool_id, history_id, inputs)
        assert_status_code_is_ok(response)
        tool_request_id = response.json()["tool_request_id"]
        assert self.dataset_populator.wait_on_tool_request(tool_request_id)
        jobs = self.galaxy_interactor.jobs_for_tool_request(tool_request_id)
        self.dataset_populator.wait_for_jobs(jobs, assert_ok=True)
        return tool_request_id

    def _rerun_failed_upstream_job(
        self, history_id: str, workflow: str, inputs: dict[str, Any]
    ) -> list[dict[str, Any]]:
        workflow_id = self.workflow_populator.upload_yaml_workflow(workflow)
        invocation_id = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs=inputs, inputs_by="name"
        ).json()["id"]
        self.workflow_populator.wait_for_workflow(workflow_id, invocation_id, history_id, assert_ok=False)
        jobs = self.workflow_populator.get_invocation_jobs(invocation_id)
        (failed_job,) = (job for job in jobs if job["tool_id"] == "job_properties")
        assert self.dataset_populator.wait_for_job(failed_job["id"]) == "error"
        paused_jobs = [job for job in jobs if job["tool_id"] == "cat1"]
        response = self._post(
            "jobs",
            data={
                "tool_id": "job_properties",
                "history_id": history_id,
                "inputs": {"thebool": False, "failbool": False},
                "rerun_remap_job_id": failed_job["id"],
            },
            json=True,
        )
        assert_status_code_is_ok(response)
        assert self.dataset_populator.wait_on_tool_request(response.json()["tool_request_id"])
        for job in paused_jobs:
            self.dataset_populator.wait_for_job(job["id"], assert_ok=True)
        return paused_jobs

    def _tool_execution_of_job(self, history_id: str, job_id: str) -> dict[str, Any]:
        (execution,) = (
            execution
            for execution in self._graph_tool_executions(history_id)
            if job_id in [job["id"] for job in execution["jobs"]]
        )
        return execution

    def _graph_tool_executions(self, history_id: str) -> list[dict[str, Any]]:
        graph = self.dataset_populator.get_history_graph(history_id)
        return [
            self.dataset_populator.get_tool_execution(node["id"])
            for node in graph["nodes"]
            if node["src"] == "tool_execution"
        ]

    def _assert_request_invalid(self, tool_id: str, history_id: str, inputs: dict[str, Any]):
        response = self._run(tool_id, history_id, inputs)
        assert response.status_code == 400

    def _hello_url(self, test_http_server) -> str:
        return test_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/planemo/7be1bf5b3971a43eaa73f483125bfb8cabf1c440/tests/data/hello.txt",
            body="Hello World!",
            content_type="text/plain",
        )

    def _run(self, tool_id: str, history_id: str, inputs: dict[str, Any]) -> requests.Response:
        return self.dataset_populator.tool_request_raw(tool_id, inputs, history_id)
