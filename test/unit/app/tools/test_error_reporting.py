import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from galaxy import model
from galaxy.app_unittest_utils import galaxy_mock
from galaxy.app_unittest_utils.tools_support import UsesApp
from galaxy.tools.error_reports import (
    ErrorPlugin,
    NULL_ERROR_PLUGIN,
)
from galaxy.tools.error_reports.plugins.email import EmailPlugin
from galaxy.tools.error_reports.plugins.github import GithubPlugin
from galaxy.tools.error_reports.plugins.gitlab import GitLabPlugin
from galaxy.tools.error_reports.plugins.json import JsonPlugin
from galaxy.tools.error_reports.plugins.sentry import SentryPlugin
from galaxy.tools.error_reports.plugins.slack import SlackPlugin
from galaxy.tools.errors import EmailErrorReporter
from galaxy.util import plugin_config
from galaxy.util.unittest import TestCase
from galaxy.workflow.errors import WorkflowEmailErrorReporter

# The email the user created their account with.
TEST_USER_EMAIL = "mockgalaxyuser@galaxyproject.org"
# The email the user supplied when submitting the error
TEST_USER_SUPPLIED_EMAIL = "fake@example.org"
TEST_SERVER_EMAIL_FROM = "email_from@galaxyproject.org"
TEST_SERVER_ERROR_EMAIL_TO = "admin@email.to"  # setup in mock config


class TestErrorReporter(TestCase, UsesApp):
    def setUp(self):
        self.setup_app()
        self.app.config.email_from = TEST_SERVER_EMAIL_FROM
        self.tmp_path = Path(tempfile.mkdtemp())
        self.email_path = self.tmp_path / "email.json"
        smtp_server = f"mock_emails_to_path://{self.email_path}"
        self.app.config.smtp_server = smtp_server
        self.app.workflow_manager = mock.MagicMock()

    def tearDown(self):
        shutil.rmtree(self.tmp_path)

    def test_basic(self):
        user, hda = self._setup_model_objects()

        email_path = self.email_path
        assert not email_path.exists()
        error_report = EmailErrorReporter(hda, self.app)
        error_report.send_report(user, email=TEST_USER_SUPPLIED_EMAIL, message="My custom message")
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        assert email_json["from"] == TEST_SERVER_EMAIL_FROM
        assert email_json["to"] == f"{TEST_SERVER_ERROR_EMAIL_TO}, {TEST_USER_SUPPLIED_EMAIL}"
        assert f"Galaxy tool error report from {TEST_USER_SUPPLIED_EMAIL}" == email_json["subject"]
        assert "cat1" in email_json["body"]
        assert "cat1" in email_json["html"]
        assert TEST_USER_EMAIL == email_json["reply_to"]

    def test_workflow_error_reporting(self):
        user, invocation, trans = self._setup_invocation_model_objects()

        email_path = self.email_path
        assert not email_path.exists()
        error_report = WorkflowEmailErrorReporter(invocation, self.app)
        error_report.send_report(user, email=TEST_USER_SUPPLIED_EMAIL, message="My custom message", trans=trans)
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        assert email_json["from"] == TEST_SERVER_EMAIL_FROM
        assert email_json["to"] == f"{TEST_SERVER_ERROR_EMAIL_TO}, {TEST_USER_SUPPLIED_EMAIL}"
        assert f"Galaxy workflow run error report from {TEST_USER_SUPPLIED_EMAIL}" == email_json["subject"]
        assert "Test Workflow" in email_json["body"]
        assert "Test Workflow" in email_json["html"]
        assert TEST_USER_EMAIL == email_json["reply_to"]

    def test_workflow_error_reporting_inaccessible_history(self):
        _, invocation, trans = self._setup_invocation_model_objects()
        other_user = model.User(email="otheruser@galaxyproject.org", password="mockpass2")
        self._commit_objects([other_user])

        email_path = self.email_path
        assert not email_path.exists()
        error_report = WorkflowEmailErrorReporter(invocation, self.app)
        self.app.workflow_manager.check_security.side_effect = Exception("Invocation is not accessible")  # type: ignore[attr-defined]
        error_report.send_report(other_user, email=TEST_USER_SUPPLIED_EMAIL, message="My custom message", trans=trans)
        # Same comment as in `test_hda_security`, but for accessibility of the invocation:
        # Without accessibility, the email still gets sent but the supplied email is ignored
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        assert email_json["from"] == TEST_SERVER_EMAIL_FROM
        assert email_json["to"] == f"{TEST_SERVER_ERROR_EMAIL_TO}"

    def test_hda_security(self, tmp_path):
        user, hda = self._setup_model_objects()
        error_report = EmailErrorReporter(hda, self.app)
        security_agent = self.app.security_agent
        private_role = security_agent.create_private_user_role(user)
        access_action = security_agent.permitted_actions.DATASET_ACCESS.action
        manage_action = security_agent.permitted_actions.DATASET_MANAGE_PERMISSIONS.action
        permissions = {access_action: [private_role], manage_action: [private_role]}
        security_agent.set_all_dataset_permissions(hda.dataset, permissions)

        other_user = model.User(email="otheruser@galaxyproject.org", password="mockpass2")
        self._commit_objects([other_user])
        security_agent = self.app.security_agent
        email_path = self.email_path
        assert not email_path.exists()
        error_report.send_report(other_user, email=TEST_USER_SUPPLIED_EMAIL, message="My custom message")
        # Without permissions, the email still gets sent but the supplied email is ignored
        # I'm not saying this is the right behavior but it is what the code does at the time of test
        # writing -John
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        assert "otheruser@galaxyproject.org" not in email_json["to"]

    def test_html_sanitization(self, tmp_path):
        user, hda = self._setup_model_objects()
        email_path = self.email_path
        assert not email_path.exists()
        error_report = EmailErrorReporter(hda, self.app)
        error_report.send_report(
            user, email=TEST_USER_SUPPLIED_EMAIL, message='My custom <a href="http://sneaky.com/">message</a>'
        )
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        html = email_json["html"]
        assert "&lt;a href=&#34;http://sneaky.com/&#34;&gt;message&lt;/a&gt;" in html

    def test_redact_user_details_in_bugreport(self, tmp_path):
        user, hda = self._setup_model_objects()

        email_path = self.email_path
        assert not email_path.exists()
        error_report = EmailErrorReporter(hda, self.app)
        error_report.send_report(
            user, email=TEST_USER_SUPPLIED_EMAIL, message="My custom message", redact_user_details_in_bugreport=True
        )
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        assert "The user redacted (user: 1) provided the following information:" in email_json["body"]
        assert (
            """The user <span style="font-family: monospace;">redacted (user: 1)</span> provided the following information:"""
            in email_json["html"]
        )

    def test_no_redact_user_details_in_bugreport(self, tmp_path):
        user, hda = self._setup_model_objects()

        email_path = self.email_path
        assert not email_path.exists()
        error_report = EmailErrorReporter(hda, self.app)
        error_report.send_report(
            user, email=TEST_USER_SUPPLIED_EMAIL, message="My custom message", redact_user_details_in_bugreport=False
        )
        assert email_path.exists()
        text = email_path.read_text()
        email_json = json.loads(text)
        assert (
            f"The user '{TEST_USER_EMAIL}' (providing preferred contact email '{TEST_USER_SUPPLIED_EMAIL}') provided the following information:"
            in email_json["body"]
        )
        assert (
            f"""The user <span style="font-family: monospace;">&#39;{TEST_USER_EMAIL}&#39; (providing preferred contact email &#39;{TEST_USER_SUPPLIED_EMAIL}&#39;)</span> provided the following information:"""
            in email_json["html"]
        )

    def _setup_model_objects(self):
        user = model.User(email=TEST_USER_EMAIL, password="mockpass")
        job = model.Job()
        job.tool_id = "cat1"
        job.history = model.History()
        job.user = user
        job.history.user = user
        hda = model.HistoryDatasetAssociation(history=job.history)
        hda.dataset = model.Dataset()
        hda.dataset.state = "ok"
        job.add_output_dataset("out1", hda)
        self._commit_objects([job, hda, user])
        return user, hda

    def _setup_invocation_model_objects(self):
        user = model.User(email=TEST_USER_EMAIL, password="mockpass")
        invocation = model.WorkflowInvocation()
        invocation.workflow = model.Workflow()
        invocation.workflow.name = "Test Workflow"
        invocation.workflow.stored_workflow = model.StoredWorkflow()
        invocation.workflow.stored_workflow.user = user
        invocation.history = model.History()
        invocation.history.user = user
        trans = galaxy_mock.MockTrans(app=self.app, history=invocation.history, user=user)
        self._commit_objects([user, invocation])
        return user, invocation, trans

    def _commit_objects(self, objects):
        session = self.app.model.context
        session.add_all(objects)
        session.commit()


class TestErrorPluginCapabilities(TestCase, UsesApp):
    def setUp(self):
        self.setup_app()
        self.app.config.redact_user_details_in_bugreport = False
        self.plugin_classes = {
            "email": EmailPlugin,
            "github": GithubPlugin,
            "gitlab": GitLabPlugin,
            "json": JsonPlugin,
            "sentry": SentryPlugin,
            "slack": SlackPlugin,
        }

    def _build_container(self, config_list):
        source = plugin_config.PluginConfigSource("dict", config_list)
        return ErrorPlugin(self.plugin_classes, source, app=self.app)

    def test_null_error_plugin_cannot_submit(self):
        assert NULL_ERROR_PLUGIN.can_submit_user_reports() is False
        assert NULL_ERROR_PLUGIN.can_submit_user_invocation_reports() is False

    def test_email_plugin_requires_smtp_and_error_email_to(self):
        self.app.config.smtp_server = None
        self.app.config.error_email_to = TEST_SERVER_ERROR_EMAIL_TO
        plugin = EmailPlugin(app=self.app, user_submission=True)
        assert plugin.can_submit() is False
        assert plugin.can_submit_invocation_report() is False

        container = self._build_container([{"type": "email", "user_submission": True}])
        assert container.can_submit_user_reports() is False
        assert container.can_submit_user_invocation_reports() is False

        self.app.config.smtp_server = "smtp.example.org"
        self.app.config.error_email_to = None
        assert plugin.can_submit() is False
        assert plugin.can_submit_invocation_report() is False
        assert container.can_submit_user_reports() is False
        assert container.can_submit_user_invocation_reports() is False

        self.app.config.error_email_to = TEST_SERVER_ERROR_EMAIL_TO
        assert plugin.can_submit() is True
        assert plugin.can_submit_invocation_report() is True
        assert container.can_submit_user_reports() is True
        assert container.can_submit_user_invocation_reports() is True

    def test_email_plugin_respects_user_submission_flag(self):
        self.app.config.smtp_server = "smtp.example.org"
        self.app.config.error_email_to = TEST_SERVER_ERROR_EMAIL_TO
        container = self._build_container([{"type": "email", "user_submission": False}])
        assert container.plugins[0].can_submit() is True
        assert container.plugins[0].can_submit_invocation_report() is True
        assert container.can_submit_user_reports() is False
        assert container.can_submit_user_invocation_reports() is False

    def test_github_plugin_capability(self):
        plugin = GithubPlugin.__new__(GithubPlugin)
        plugin.user_submission = True
        plugin.github = None
        assert plugin.can_submit() is False
        assert plugin.can_submit_invocation_report() is False

        plugin.github = mock.MagicMock()
        assert plugin.can_submit() is True
        assert plugin.can_submit_invocation_report() is False

    def test_gitlab_plugin_capability(self):
        plugin = GitLabPlugin.__new__(GitLabPlugin)
        plugin.user_submission = True
        plugin.gitlab = None
        plugin.gitlab_base_url = "https://gitlab.com"
        plugin.gitlab_private_token = ""
        assert plugin.can_submit() is False
        assert plugin.can_submit_invocation_report() is False

        plugin.gitlab_base_url = ""
        plugin.gitlab_private_token = "test-token"
        assert plugin.can_submit() is False
        assert plugin.can_submit_invocation_report() is False

        plugin.gitlab_base_url = "https://gitlab.com"
        plugin.gitlab_private_token = "test-token"
        assert plugin.can_submit() is True
        assert plugin.can_submit_invocation_report() is False

    def test_sentry_plugin_capability(self):
        with mock.patch("galaxy.tools.error_reports.plugins.sentry.sentry_sdk", mock.MagicMock()):
            self.app.config.sentry_dsn = None
            plugin = SentryPlugin(app=self.app, user_submission=True)
            assert plugin.can_submit() is False
            assert plugin.can_submit_invocation_report() is False

            container = self._build_container([{"type": "sentry", "user_submission": True}])
            assert container.can_submit_user_reports() is False
            assert container.can_submit_user_invocation_reports() is False

            self.app.config.sentry_dsn = ""
            assert plugin.can_submit() is False
            assert plugin.can_submit_invocation_report() is False
            assert container.can_submit_user_reports() is False
            assert container.can_submit_user_invocation_reports() is False

            self.app.config.sentry_dsn = "https://public@sentry.example.org/1"
            assert plugin.can_submit() is True
            assert plugin.can_submit_invocation_report() is False
            assert container.can_submit_user_reports() is True
            assert container.can_submit_user_invocation_reports() is False

    def test_slack_plugin_capability(self):
        unconfigured = SlackPlugin(app=self.app, user_submission=True)
        assert unconfigured.webhook_url == "https://localhost/"
        assert unconfigured.can_submit() is False
        assert unconfigured.can_submit_invocation_report() is False

        configured = SlackPlugin(
            app=self.app,
            user_submission=True,
            webhook_url="https://hooks.slack.com/services/T000/B000/XXXX",
        )
        assert configured.can_submit() is True
        assert configured.can_submit_invocation_report() is False

        container_unconfigured = self._build_container([{"type": "slack", "user_submission": True}])
        assert container_unconfigured.can_submit_user_reports() is False
        assert container_unconfigured.can_submit_user_invocation_reports() is False

        container_configured = self._build_container(
            [
                {
                    "type": "slack",
                    "user_submission": True,
                    "webhook_url": "https://hooks.slack.com/services/T000/B000/XXXX",
                }
            ]
        )
        assert container_configured.can_submit_user_reports() is True
        assert container_configured.can_submit_user_invocation_reports() is False

    def test_json_plugin_supports_job_reports_not_invocation_reports(self):
        tmp_dir = tempfile.mkdtemp()
        try:
            container = self._build_container([{"type": "json", "user_submission": True, "directory": tmp_dir}])
            assert container.plugins[0].can_submit() is True
            assert container.plugins[0].can_submit_invocation_report() is False
            assert container.can_submit_user_reports() is True
            assert container.can_submit_user_invocation_reports() is False
        finally:
            shutil.rmtree(tmp_dir)
