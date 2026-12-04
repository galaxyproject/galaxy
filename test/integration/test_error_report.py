"""Integration tests for user error reporting."""

import json
import os
import string

from galaxy_test.base.populators import (
    DatasetPopulator,
    WorkflowPopulator,
)
from galaxy_test.driver import integration_util

JSON_ERROR_REPORTS = """
- type: json
  verbose: true
  user_submission: true
  directory: ${reports_directory}
"""

MOCK_EMAIL_ERROR_REPORTS = """
- type: email
  verbose: true
  user_submission: true
"""

SIMPLE_WORKFLOW = """
class: GalaxyWorkflow
inputs:
  input1: data
steps: {}
"""


class TestUnconfiguredErrorReportIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def test_configuration_disables_error_reports_by_default(self):
        response = self._get("configuration")
        self._assert_status_code_is(response, 200)
        config = response.json()
        assert config["enable_user_error_reports"] is False
        assert config["enable_user_invocation_error_reports"] is False

    def test_unconfigured_job_error_report_returns_danger_message(self):
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_populator.run_detect_errors(history_id, 6, "my stdout", "my stderr")
            job_id = response["jobs"][0]["id"]
            dataset_result = response["outputs"][0]
            report_response = self.dataset_populator.report_job_error_raw(job_id, dataset_result["id"])
            self._assert_status_code_is(report_response, 200)
            job_report = report_response.json()
            assert len(job_report["messages"]) == 1
            assert job_report["messages"][0][1] == "danger"
            assert "Mail is not configured" in job_report["messages"][0][0]

    def test_unconfigured_invocation_error_report_returns_danger_message(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                SIMPLE_WORKFLOW,
                test_data={"input1": "hello world"},
                history_id=history_id,
            )
            inv_response = self._post(
                f"invocations/{summary.invocation_id}/error",
                data={"invocation_id": summary.invocation_id, "message": "invocation failed"},
                json=True,
            )
            self._assert_status_code_is(inv_response, 200)
            inv_report = inv_response.json()
            assert len(inv_report["messages"]) == 1
            assert inv_report["messages"][0][1] == "danger"
            assert "Mail is not configured" in inv_report["messages"][0][0]


class TestErrorReportIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    reports_directory: str
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        reports_directory = cls._test_driver.mkdtemp()
        cls.reports_directory = reports_directory
        template = string.Template(JSON_ERROR_REPORTS)
        reports_yaml = template.safe_substitute({"reports_directory": reports_directory})
        reports_conf = os.path.join(reports_directory, "error_report.yml")
        with open(reports_conf, "w") as f:
            f.write(reports_yaml)
        config["error_report_file"] = reports_conf

    def test_configuration_flags_for_json_plugin(self):
        response = self._get("configuration")
        self._assert_status_code_is(response, 200)
        config = response.json()
        assert config["enable_user_error_reports"] is True
        assert config["enable_user_invocation_error_reports"] is False

    def test_basic_tool_error(self):
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_populator.run_detect_errors(history_id, 6, "my stdout", "my stderr")
            job_id = response["jobs"][0]["id"]
            dataset_result = response["outputs"][0]
            report_response = self.dataset_populator.report_job_error_raw(job_id, dataset_result["id"])
            self._assert_status_code_is(report_response, 200)
            report = report_response.json()
            assert len(report["messages"]) == 1
            assert report["messages"][0][1] == "success"
            assert len(os.listdir(self.reports_directory)) == 2
            error_json = self.read_error_report(job_id)
            error_dict = json.loads(error_json)
            assert error_dict["exit_code"] == 6

    def test_tool_error_custom_message_and_email(self):
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_populator.run_detect_errors(history_id, 6, "my stdout", "my stderr")
            job_id = response["jobs"][0]["id"]
            dataset_result = response["outputs"][0]
            report_response = self.dataset_populator.report_job_error_raw(
                job_id, dataset_result["id"], "some new details", "notreal@galaxyproject.org"
            )
            self._assert_status_code_is(report_response, 200)
            report = report_response.json()
            assert len(report["messages"]) == 1
            assert report["messages"][0][1] == "success"
            error_json = self.read_error_report(job_id)
            error_dict = json.loads(error_json)
            assert error_dict["exit_code"] == 6
            assert error_dict["message"] == "some new details"
            assert error_dict["email"] == "notreal@galaxyproject.org"

    def read_error_report(self, job_id: str):
        app = self._app
        job_id_decoded = app.security.decode_id(job_id)
        with open(os.path.join(self.reports_directory, str(job_id_decoded))) as f:
            return f.read()


class TestErrorEmailReportIntegration(integration_util.IntegrationTestCase, integration_util.ConfiguresMockEmails):
    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        reports_conf = os.path.join(cls._test_driver.mkdtemp(), "error_report.yml")
        with open(reports_conf, "w") as f:
            f.write(MOCK_EMAIL_ERROR_REPORTS)
        config["error_report_file"] = reports_conf
        cls._configure_mock_emails(config)
        config["error_email_to"] = "jsonfiles@thefilesystem.org"

    def test_configuration_flags_for_email_plugin(self):
        response = self._get("configuration")
        self._assert_status_code_is(response, 200)
        config = response.json()
        assert config["enable_user_error_reports"] is True
        assert config["enable_user_invocation_error_reports"] is True

    def test_tool_error_custom_message_and_email(self):
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_populator.run_detect_errors(history_id, 6, "my stdout", "my stderr")
            job_id = response["jobs"][0]["id"]
            dataset_result = response["outputs"][0]
            report_response = self.dataset_populator.report_job_error_raw(
                job_id, dataset_result["id"], "some new details", "notreal@galaxyproject.org"
            )
            self._assert_status_code_is(report_response, 200)
            report = report_response.json()
            assert report["messages"] == [["Your error report has been sent", "success"]]
            error_dict = self._read_mock_email()
            assert error_dict["to"] == "jsonfiles@thefilesystem.org, notreal@galaxyproject.org"
            assert error_dict["subject"] == "Galaxy tool error report from notreal@galaxyproject.org (detect_errors)"
            assert "<h1>Galaxy Tool Error Report</h1>" in error_dict["html"]

    def test_invocation_error_report_returns_success_message(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                SIMPLE_WORKFLOW,
                test_data={"input1": "hello world"},
                history_id=history_id,
            )
            inv_response = self._post(
                f"invocations/{summary.invocation_id}/error",
                data={
                    "invocation_id": summary.invocation_id,
                    "message": "workflow failed",
                    "email": "notreal@galaxyproject.org",
                },
                json=True,
            )
            self._assert_status_code_is(inv_response, 200)
            assert inv_response.json() == {"messages": [["Your workflow error report has been sent", "success"]]}
            error_dict = self._read_mock_email()
            assert error_dict["to"] == "jsonfiles@thefilesystem.org, notreal@galaxyproject.org"
            assert "<h1>Galaxy Workflow Run Error Report</h1>" in error_dict["html"]
