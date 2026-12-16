"""Integration tests for workflow completion hooks.

These tests verify that workflow completion hooks execute correctly,
including the export_to_file_source hook that exports completed
workflow invocations to a configured file source.
"""

import json
import os
import zipfile

from sqlalchemy import select

from galaxy.model import WorkflowInvocationCompletion
from galaxy_test.base.api import UsesCeleryTasks
from galaxy_test.base.populators import (
    DatasetPopulator,
    wait_on,
    WorkflowPopulator,
)
from galaxy_test.base.workflow_fixtures import WORKFLOW_SIMPLE_CAT_TWICE
from galaxy_test.driver.integration_setup import PosixFileSourceSetup
from galaxy_test.driver.integration_util import IntegrationTestCase

# The first job fails, and the second step needs its output's structure to be scheduled.
WORKFLOW_FIRST_JOB_FAILS = """
class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  apply:
    tool_id: __APPLY_RULES__
    in:
      input: job_props/list_output
    state:
      rules:
        rules:
          - type: add_column_metadata
            value: identifier0
        mapping:
          - type: list_identifiers
            columns: [0]
"""

WORKFLOW_SLOW_CAT = """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  slow_cat:
    tool_id: cat_data_and_sleep
    state:
      sleep_time: 300
    in:
      input1: input1
"""


class TestWorkflowCompletionExportHook(PosixFileSourceSetup, IntegrationTestCase, UsesCeleryTasks):
    """Integration tests for the export_to_file_source completion hook."""

    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        UsesCeleryTasks.handle_galaxy_config_kwds(config)
        config["instance_access_url"] = "https://galaxy.example.org"

    def setUp(self):
        super().setUp()
        self._write_file_fixtures()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def test_hook_errors_are_only_shown_to_the_owner(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_SIMPLE_CAT_TWICE,
                test_data={"input1": "hello world"},
                history_id=history_id,
                wait=True,
            )
            self.workflow_populator.wait_for_invocation_and_completion(summary.invocation_id, timeout=60)
            # An error can quote what a hook's target answered, e.g. a webhook receiver's response.
            session = self._app.model.session
            completion = session.scalars(
                select(WorkflowInvocationCompletion).where(
                    WorkflowInvocationCompletion.workflow_invocation_id
                    == self._app.security.decode_id(summary.invocation_id)
                )
            ).one()
            completion.hook_errors = {"send_notification": "the target responded 500: internal details"}
            session.commit()
            self.dataset_populator.make_public(history_id)

            owner_completion = self.workflow_populator.get_invocation_completion(summary.invocation_id)
            assert owner_completion is not None
            assert owner_completion["hook_errors"] == {
                "send_notification": "the target responded 500: internal details"
            }
            with self._different_user("completion_viewer@bx.psu.edu"):
                completion_response = self._get(f"invocations/{summary.invocation_id}/completion")
                self._assert_status_code_is(completion_response, 200)
                assert completion_response.json()["hook_errors"] == {}

    def test_export_to_file_source_on_completion(self):
        """Test that export_to_file_source hook exports invocation when workflow completes."""
        export_filename = "test_export.rocrate.zip"
        target_uri = f"gxfiles://posix_test/{export_filename}"

        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_SIMPLE_CAT_TWICE,
                test_data={"input1": "hello world"},
                history_id=history_id,
                wait=True,
                assert_ok=True,
                extra_invocation_kwds={
                    "on_complete": [
                        {
                            "export_to_file_source": {
                                "target_uri": target_uri,
                                "format": "rocrate.zip",
                                "include_files": True,
                            }
                        }
                    ],
                },
            )

            # Wait for invocation to reach completed state
            self.workflow_populator.wait_for_invocation_and_completion(summary.invocation_id, timeout=60)

            # Wait for the export file to appear (hook execution is async via Celery)
            export_path = os.path.join(self.root_dir, export_filename)

            def check_export_exists():
                return export_path if os.path.exists(export_path) else None

            wait_on(check_export_exists, "export file to be created", timeout=60)

            # Verify the export file exists and is a valid zip
            assert os.path.exists(export_path), f"Export file not found at {export_path}"
            assert zipfile.is_zipfile(export_path), f"Export file is not a valid zip: {export_path}"

            # Verify the zip contains expected rocrate metadata
            with zipfile.ZipFile(export_path, "r") as zf:
                names = zf.namelist()
                datasets = [n for n in names if n.startswith("datasets/") and not n.endswith("/")]
                assert len(datasets) == 2, f"Expected 2 datasets, got {len(datasets)}: {datasets}"
                assert "ro-crate-metadata.json" in names, f"Missing ro-crate-metadata.json in {names}"

    def test_failed_invocation_completes_without_export(self):
        export_filename = "failed.rocrate.zip"
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_FIRST_JOB_FAILS,
                history_id=history_id,
                assert_ok=False,
                wait=True,
                extra_invocation_kwds={"on_complete": self._export_on_complete(export_filename)},
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id)
            completion = self._wait_for_hook(summary.invocation_id)

        assert invocation["state"] == "failed"
        # The ok job is __APPLY_RULES__: its model operation creates a job in the scheduling pass that then
        # fails the invocation because its input is in the error state.
        assert completion["job_state_summary"] == {"error": 1, "ok": 1}
        # The export of a failed invocation would be partial, so the hook does not apply.
        assert not os.path.exists(os.path.join(self.root_dir, export_filename))

    def test_cancelled_invocation_completes_after_running_job_is_deleted(self):
        export_filename = "cancelled.rocrate.zip"
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_SLOW_CAT,
                test_data={"input1": "hello world"},
                history_id=history_id,
                wait=False,
                extra_invocation_kwds={"on_complete": self._export_on_complete(export_filename)},
            )

            def running_job():
                jobs = self._get("jobs", {"invocation_id": summary.invocation_id}).json()
                return next((job for job in jobs if job["state"] == "running"), None)

            job = wait_on(running_job, "workflow job to run", timeout=60)
            self.workflow_populator.cancel_invocation(summary.invocation_id)
            completion = self._wait_for_hook(summary.invocation_id)
            invocation = self.workflow_populator.get_invocation(summary.invocation_id)
            job = self.dataset_populator.get_job_details(job["id"]).json()

        assert invocation["state"] == "cancelled"
        assert job["state"] == "deleted"
        # The completion waited for the running job to be deleted.
        assert completion["job_state_summary"] == {"deleted": 1}
        assert not os.path.exists(os.path.join(self.root_dir, export_filename))

    def _export_on_complete(self, export_filename):
        return [{"export_to_file_source": {"target_uri": f"gxfiles://posix_test/{export_filename}"}}]

    def _wait_for_hook(self, invocation_id):
        def hook_ran():
            completion = self.workflow_populator.get_invocation_completion(invocation_id)
            if completion and "export_to_file_source" in completion["hooks_executed"]:
                return completion
            return None

        return wait_on(hook_ran, "export_to_file_source hook to run", timeout=60)

    def test_bco_export_links_to_instance_access_url(self):
        export_filename = "test_export.bco.json"

        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_SIMPLE_CAT_TWICE,
                test_data={"input1": "hello world"},
                history_id=history_id,
                wait=True,
                assert_ok=True,
                extra_invocation_kwds={
                    "on_complete": [
                        {
                            "export_to_file_source": {
                                "target_uri": f"gxfiles://posix_test/{export_filename}",
                                "format": "bco.json",
                            }
                        }
                    ],
                },
            )
            self.workflow_populator.wait_for_invocation_and_completion(summary.invocation_id, timeout=60)

            export_path = os.path.join(self.root_dir, export_filename)
            wait_on(lambda: os.path.exists(export_path) or None, "export file to be created", timeout=60)

            with open(export_path) as f:
                bco = json.load(f)
            assert bco["object_id"] == f"https://galaxy.example.org/api/invocations/{summary.invocation_id}"
