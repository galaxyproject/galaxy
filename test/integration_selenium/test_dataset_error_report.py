from galaxy_test.driver.integration_util import ConfiguresMockEmails
from .framework import (
    managed_history,
    selenium_test,
    SeleniumIntegrationTestCase,
)

ERROR_EMAIL_TO = "galaxy-errors@example.com"
TOOL_STDERR = "error: column 9 does not exist"
REPORT_MESSAGE = "Filtered on a column my data does not have."


class TestDatasetErrorReportSeleniumIntegration(SeleniumIntegrationTestCase, ConfiguresMockEmails):
    ensure_registered = True
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls._configure_mock_emails(config)
        config["error_email_to"] = ERROR_EMAIL_TO

    @selenium_test
    @managed_history
    def test_report_error_from_history_item(self):
        response = self.dataset_populator.run_detect_errors(self.current_history_id(), 6, stderr=TOOL_STDERR)
        hid = response["outputs"][0]["hid"]
        self.history_panel_wait_for_hid_state(hid, "error")

        self.history_panel_item_show_error(hid)
        dataset_error = self.components.dataset_error
        assert dataset_error.tool_id.wait_for_text() == "detect_errors"
        assert "Exit code 6 (Bad input dataset)" in dataset_error.job_messages.wait_for_text()
        assert TOOL_STDERR in dataset_error.tool_stderr.wait_for_text()
        # The Issue Report form sits below the fold.
        self.scroll_into_view(self.components.email_report._.wait_for_visible())
        self.screenshot("dataset_error_report_form")

        result = self.submit_email_report(REPORT_MESSAGE)
        assert "Your error report has been sent" in result, result
        self.components.email_report._.wait_for_absent_or_hidden()
        self.screenshot("dataset_error_report_sent")

        user_email = self.get_user_email()
        email = self._read_mock_email()
        assert email["to"] == f"{ERROR_EMAIL_TO}, {user_email}"
        assert email["subject"] == f"Galaxy tool error report from {user_email} (detect_errors)"
        assert REPORT_MESSAGE in email["body"]
        assert TOOL_STDERR in email["body"]
