import json

from sqlalchemy import select

from galaxy.model import (
    HistoryDatasetAssociation,
    Job,
    JobParameter,
)
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    WorkflowPopulator,
)
from galaxy_test.driver import integration_util


class TestJobCacheFiltering(integration_util.IntegrationTestCase):
    """Integration tests for job cache filtering based on HDA state."""

    dataset_populator: DatasetPopulator
    dataset_collection_populator: DatasetCollectionPopulator
    require_admin_user = True
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    @property
    def sa_session(self):
        return self._app.model.session

    def _set_hda_to_failed_metadata(self, hda_id: str) -> None:
        """Set an HDA to failed_metadata state by its encoded ID."""
        database_id = self._get(f"configuration/decode/{hda_id}").json()["decoded_id"]
        hda_model = self.sa_session.scalar(
            select(HistoryDatasetAssociation).where(HistoryDatasetAssociation.id == database_id)
        )
        assert hda_model
        hda_model.state = HistoryDatasetAssociation.states.FAILED_METADATA
        self.sa_session.add(hda_model)
        self.sa_session.commit()

    def _run_and_verify_cache_hit(self, tool_id: str, inputs: dict, history_id: str) -> str:
        """Run a tool twice and verify the second run uses the cached job.

        Returns the first job ID for reference.
        """
        first_run = self.dataset_populator.run_tool(
            tool_id=tool_id,
            inputs=inputs,
            history_id=history_id,
        )
        first_job_id = first_run["jobs"][0]["id"]
        self.dataset_populator.wait_for_job(first_job_id)

        cached_run = self.dataset_populator.run_tool(
            tool_id=tool_id,
            inputs=inputs,
            history_id=history_id,
            use_cached_job=True,
        )
        cached_job_id = cached_run["jobs"][0]["id"]
        self.dataset_populator.wait_for_job(cached_job_id)

        cached_job_details = self.dataset_populator.get_job_details(cached_job_id, full=True).json()
        assert cached_job_details["copied_from_job_id"] == first_job_id, "Second run should have used cached job"

        return first_job_id

    def _verify_cache_excluded_with_failed_metadata(self, tool_id: str, inputs: dict, history_id: str) -> None:
        """Verify that cache is not used when input HDA is in failed_metadata state."""
        third_run = self.dataset_populator.run_tool_raw(
            tool_id=tool_id,
            inputs=inputs,
            history_id=history_id,
            use_cached_job=True,
        ).json()

        # Either the tool fails with an error (expected for failed_metadata input),
        # or the job runs without using cache (no copied_from_job_id)
        if "errors" in third_run and third_run["errors"]:
            assert "failed_metadata" in str(third_run["errors"]), "Error should mention failed_metadata state"
        else:
            # Job ran successfully - verify cache was NOT used
            job_id = third_run["jobs"][0]["id"]
            job_details = self.dataset_populator.get_job_details(job_id, full=True).json()
            assert job_details.get("copied_from_job_id") is None, "Cache should NOT be used for failed_metadata input"

    def test_job_cache_excludes_failed_metadata_hda(self):
        """Test that job cache lookup excludes HDAs in failed_metadata state.

        When an HDA is in failed_metadata state, even if a previous job ran
        successfully with that same HDA data, the cache should not be used
        because the HDA is now in an invalid state.
        """
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="test content")
            hda_id = hda["id"]
            inputs = {"input1": {"src": "hda", "id": hda_id}}

            self._run_and_verify_cache_hit("cat1", inputs, history_id)
            self._set_hda_to_failed_metadata(hda_id)
            self._verify_cache_excluded_with_failed_metadata("cat1", inputs, history_id)

    def _run_dunder_section_workflow(self, workflow: dict, history_id: str, test_data=None) -> tuple[dict, str]:
        workflow_populator = WorkflowPopulator(self.galaxy_interactor)
        summary = workflow_populator.run_workflow(
            workflow, test_data=test_data, history_id=history_id, use_cached_job=True
        )
        invocation_jobs = self._get("jobs", data={"invocation_id": summary.invocation_id}).json()
        assert len(invocation_jobs) == 1
        job = self.dataset_populator.get_job_details(invocation_jobs[0]["id"], full=True).json()
        content = self.dataset_populator.get_history_dataset_content(
            history_id, dataset_id=job["outputs"]["output"]["id"]
        )
        return job, content

    def test_cache_preserves_dunder_section_parameters(self):
        with self.dataset_populator.test_history() as history_id:
            jobs = []
            for value in (1, 2, 2):
                workflow = {
                    "class": "GalaxyWorkflow",
                    "steps": {
                        "write_value": {
                            "tool_id": "cache_dunder_section",
                            "state": {"__q2galaxy__GUI__section__extra_opts__": {"value": value}},
                        }
                    },
                }
                job, content = self._run_dunder_section_workflow(workflow, history_id)
                jobs.append(job)
                assert content.strip() == str(value)

            assert jobs[0]["copied_from_job_id"] is None
            assert jobs[1]["copied_from_job_id"] is None
            assert jobs[2]["copied_from_job_id"] == jobs[1]["id"]

    def test_cache_preserves_dunder_section_data_inputs(self):
        with self.dataset_populator.test_history() as history_id:
            for content in ("A", "B"):
                workflow = {
                    "class": "GalaxyWorkflow",
                    "inputs": {"input1": {"type": "data"}},
                    "steps": {
                        "write_value": {
                            "tool_id": "cache_dunder_section",
                            "in": {"__q2galaxy__GUI__section__extra_opts__|input1": "input1"},
                        }
                    },
                }
                job, output = self._run_dunder_section_workflow(
                    workflow, history_id, test_data={"input1": f"{content}\n"}
                )
                assert job["copied_from_job_id"] is None
                assert output.splitlines() == ["1", content]

    def test_job_cache_excludes_failed_metadata_hdca_element(self):
        """Test that job cache lookup excludes HDCAs with elements in failed_metadata state.

        When a leaf HDA in an HDCA is in failed_metadata state, the cache should
        not return a match for that collection.
        """
        with self.dataset_populator.test_history() as history_id:
            create_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["content1\n", "content2\n"], wait=True
            ).json()
            hdca_id = create_response["output_collections"][0]["id"]

            hdca_details = self.dataset_populator.get_history_collection_details(history_id, content_id=hdca_id)
            first_element_hda_id = hdca_details["elements"][0]["object"]["id"]

            inputs = {"input1": {"src": "hdca", "id": hdca_id}}

            self._run_and_verify_cache_hit("cat_list", inputs, history_id)
            self._set_hda_to_failed_metadata(first_element_hda_id)
            self._verify_cache_excluded_with_failed_metadata("cat_list", inputs, history_id)

    def _save_current_cases(self, job_id: str, current_cases: dict) -> None:
        """Add ``__current_case__`` to a job's saved conditional values, as Galaxy 26.2 and older saved them.

        The job is recorded as run by Galaxy 26.2: the job search only looks for these keys in jobs from 26.2 and older.
        """

        def merge(value: dict, cases: dict) -> dict:
            return {
                **value,
                **{key: merge(value[key], case) if isinstance(case, dict) else case for key, case in cases.items()},
            }

        database_id = self._get(f"configuration/decode/{job_id}").json()["decoded_id"]
        parameters = self.sa_session.scalars(
            select(JobParameter).where(JobParameter.job_id == database_id, JobParameter.name.in_(current_cases))
        ).all()
        assert {parameter.name for parameter in parameters} == set(current_cases)
        for parameter in parameters:
            parameter.value = json.dumps(
                merge(json.loads(parameter.value), current_cases[parameter.name]), sort_keys=True
            )
        job = self.sa_session.get(Job, database_id)
        assert job
        job.galaxy_version = "26.2"
        self.sa_session.commit()

    def test_job_cache_matches_job_saved_with_current_case(self):
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="attached\n", wait=True)
            inputs = {
                "p1|use": True,
                "p2|use": False,
                "p3|use": False,
                "files|attach_files": True,
                "files|p4|use": True,
                "files|p4|file": {"src": "hda", "id": hda["id"]},
            }
            first_run = self.dataset_populator.run_tool("disambiguate_cond", inputs, history_id)
            first_job_id = first_run["jobs"][0]["id"]
            self.dataset_populator.wait_for_job(first_job_id, assert_ok=True)
            self._save_current_cases(
                first_job_id,
                {
                    "p1": {"__current_case__": 0},
                    "p2": {"__current_case__": 1},
                    "p3": {"__current_case__": 1},
                    "files": {"__current_case__": 0, "p4": {"__current_case__": 0}},
                },
            )

            cached_run = self.dataset_populator.run_tool("disambiguate_cond", inputs, history_id, use_cached_job=True)
            cached_job_id = cached_run["jobs"][0]["id"]
            self.dataset_populator.wait_for_job(cached_job_id, assert_ok=True)

            cached_job = self.dataset_populator.get_job_details(cached_job_id, full=True).json()
            assert cached_job["copied_from_job_id"] == first_job_id
