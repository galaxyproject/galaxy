"""Integration tests for user event targets and the send_event workflow completion hook."""

import json

from pytest_httpserver import HTTPServer

from galaxy.event_targets import delivery
from galaxy.managers import workflow_completion
from galaxy_test.base.api import UsesCeleryTasks
from galaxy_test.base.populators import (
    DatasetPopulator,
    wait_on,
    WorkflowPopulator,
)
from galaxy_test.base.workflow_fixtures import WORKFLOW_SIMPLE_CAT_TWICE
from galaxy_test.driver.integration_util import (
    ConfiguresDatabaseVault,
    IntegrationTestCase,
)
from .test_workflow_completion_hooks import (
    WORKFLOW_FIRST_JOB_FAILS,
    WORKFLOW_SLOW_CAT,
)

SIGNING_SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
EVENT_TARGET_TEMPLATES = [
    {
        "id": "webhook",
        "version": 0,
        "name": "Webhook",
        "description": "A signed webhook",
        "variables": [{"name": "url", "type": "string", "help": "Where events are sent"}],
        "secrets": [{"name": "signing_secret", "help": "Shared with the receiver"}],
        "configuration": {
            "type": "http",
            "url": "{{ variables.url }}",
            "signing_secret": "{{ secrets.signing_secret }}",
        },
    },
    {
        "id": "github_dispatch",
        "version": 0,
        "name": "GitHub repository dispatch",
        "description": "Repository dispatch events",
        "variables": [{"name": "repository", "type": "string", "help": "<owner>/<repo>"}],
        "secrets": [{"name": "token", "help": "GitHub token"}],
        "configuration": {
            "type": "github_dispatch",
            "repository": "{{ variables.repository }}",
            "event_type": "galaxy-invocation-complete",
            "token": "{{ secrets.token }}",
        },
    },
]


class BaseEventTargetsIntegrationTestCase(IntegrationTestCase, ConfiguresDatabaseVault, UsesCeleryTasks):
    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        UsesCeleryTasks.handle_galaxy_config_kwds(config)
        cls._configure_database_vault(config)
        config["event_target_templates"] = EVENT_TARGET_TEMPLATES
        # The stand-in receivers of these tests listen on localhost.
        config["fetch_url_allowlist"] = "127.0.0.1"

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def _create_target(self, template_id: str, variables: dict, secrets: dict, name: str = "my target") -> dict:
        payload = {
            "name": name,
            "template_id": template_id,
            "template_version": 0,
            "variables": variables,
            "secrets": secrets,
        }
        response = self._post("event_target_instances", data=payload, json=True)
        self._assert_status_code_is(response, 200)
        return response.json()


class TestEventTargetsApi(BaseEventTargetsIntegrationTestCase):
    def test_templates_index(self):
        response = self._get("event_target_templates")
        self._assert_status_code_is(response, 200)
        assert {(t["id"], t["type"]) for t in response.json()} == {
            ("webhook", "http"),
            ("github_dispatch", "github_dispatch"),
        }

    def test_crud(self):
        target = self._create_target(
            "webhook", {"url": "http://127.0.0.1:9/hook"}, {"signing_secret": "secret"}, name="my webhook"
        )
        assert target["type"] == "http"
        assert target["variables"] == {"url": "http://127.0.0.1:9/hook"}
        assert target["secrets"] == ["signing_secret"]
        uuid = target["uuid"]

        index = self._get("event_target_instances").json()
        assert [t["uuid"] for t in index] == [uuid]

        response = self._put(f"event_target_instances/{uuid}", data={"name": "renamed"}, json=True)
        self._assert_status_code_is(response, 200)
        assert self._get(f"event_target_instances/{uuid}").json()["name"] == "renamed"

        status = self._get(f"event_target_instances/{uuid}/test").json()
        assert status["template_definition"]["state"] == "ok"
        assert status["template_settings"]["state"] == "ok"

        with self._different_user("other_event_target_user@bx.psu.edu"):
            self._assert_status_code_is(self._get(f"event_target_instances/{uuid}"), 403)
            assert self._get("event_target_instances").json() == []

        self._assert_status_code_is(self._delete(f"event_target_instances/{uuid}"), 204)
        assert self._get(f"event_target_instances/{uuid}").json()["purged"]

    def test_test_reports_invalid_repository(self):
        payload = {
            "name": "bad",
            "template_id": "github_dispatch",
            "template_version": 0,
            "variables": {"repository": "not a repository"},
            "secrets": {"token": "t"},
        }
        status = self._post("event_target_instances/test", data=payload, json=True).json()
        assert status["template_settings"]["state"] == "not_ok"
        assert "<owner>/<repo>" in status["template_settings"]["message"]

    def test_invocation_requires_an_active_target_of_the_user(self):
        target = self._create_target("webhook", {"url": "http://127.0.0.1:9/hook"}, {"signing_secret": "s"})
        with self.dataset_populator.test_history() as history_id:
            with self._different_user("other_event_target_user@bx.psu.edu"):
                other_target = self._create_target(
                    "webhook", {"url": "http://127.0.0.1:9/hook"}, {"signing_secret": "s"}
                )
            self._assert_invocation_refused(history_id, {"target": other_target["uuid"]}, "You have no event target")
            self._put(f"event_target_instances/{target['uuid']}", data={"active": False}, json=True)
            self._assert_invocation_refused(history_id, {"target": target["uuid"]}, "is not active")
            self._assert_invocation_refused(history_id, {"target": target["uuid"], "url": "x"}, "Unknown")
            self._assert_invocation_refused(history_id, {"target": "not-a-uuid"}, "named by their UUID")

    def _assert_invocation_refused(self, history_id: str, send_event: dict, message: str):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"history_id": history_id, "on_complete": [{"send_event": send_event}]},
        )
        self._assert_status_code_is(response, 400)
        assert message in response.json()["err_msg"]


class TestSendEventCompletionHook(BaseEventTargetsIntegrationTestCase):
    """The send_event hook reports invocations that complete, fail or are cancelled to a user's event target."""

    def setUp(self):
        super().setUp()
        # The server runs in this process, so a local stand-in can receive the events.
        self.receiver = HTTPServer(host="127.0.0.1")
        self.receiver.expect_request("/hook", method="POST").respond_with_data("", status=204)
        self.receiver.expect_request("/repos/galaxyproject/idc/dispatches", method="POST").respond_with_data(
            "", status=204
        )
        self.receiver.start()
        self._github_api_url = delivery.GITHUB_API_URL
        delivery.GITHUB_API_URL = self.receiver.url_for("").rstrip("/")

    def tearDown(self):
        delivery.GITHUB_API_URL = self._github_api_url
        self.receiver.clear()
        if self.receiver.is_running():
            self.receiver.stop()
        super().tearDown()

    def _webhook_target(self) -> str:
        target = self._create_target(
            "webhook", {"url": self.receiver.url_for("/hook")}, {"signing_secret": SIGNING_SECRET}
        )
        return target["uuid"]

    def _github_target(self) -> str:
        target = self._create_target("github_dispatch", {"repository": "galaxyproject/idc"}, {"token": "test-token"})
        return target["uuid"]

    def _on_complete(self, target: str):
        return [{"send_event": {"target": target, "payload": {"request": "data-managers/example/1.0.yaml"}}}]

    def _wait_for_event(self, invocation_id, requests=1):
        def sent():
            completion = self.workflow_populator.get_invocation_completion(invocation_id)
            if completion and "send_event" in completion["hooks_executed"]:
                return completion
            return None

        completion = wait_on(sent, "send_event hook to run", timeout=60)
        assert len(self.receiver.log) == requests
        request, _ = self.receiver.log[-1]
        return completion, request

    def test_webhook_when_first_job_fails(self):
        target = self._webhook_target()
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_FIRST_JOB_FAILS,
                history_id=history_id,
                assert_ok=False,
                wait=True,
                extra_invocation_kwds={"on_complete": self._on_complete(target)},
            )
            completion, request = self._wait_for_event(summary.invocation_id)

        body = request.get_data()
        signature = delivery.standard_webhooks_signature(
            SIGNING_SECRET, request.headers["webhook-id"], int(request.headers["webhook-timestamp"]), body
        )
        assert request.headers["webhook-signature"] == signature
        assert request.headers["webhook-id"] == f"workflow-invocation-{summary.invocation_id}-completed"
        event = json.loads(body)
        assert event["type"] == "workflow_invocation.completed"
        assert event["payload"] == {"request": "data-managers/example/1.0.yaml"}
        assert event["data"]["invocation_id"] == summary.invocation_id
        assert event["data"]["invocation_state"] == "failed"
        assert event["data"]["history_id"] == history_id
        assert event["data"]["job_state_summary"] == completion["job_state_summary"] == {"error": 1, "ok": 1}

    def test_github_dispatch_when_cancelled_after_running_job_is_deleted(self):
        target = self._github_target()
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_SLOW_CAT,
                test_data={"input1": "hello world"},
                history_id=history_id,
                wait=False,
                extra_invocation_kwds={"on_complete": self._on_complete(target)},
            )

            def running_job():
                jobs = self._get("jobs", {"invocation_id": summary.invocation_id}).json()
                return next((job for job in jobs if job["state"] == "running"), None)

            wait_on(running_job, "workflow job to run", timeout=60)
            self.workflow_populator.cancel_invocation(summary.invocation_id)
            completion, request = self._wait_for_event(summary.invocation_id)

        assert completion["job_state_summary"] == {"deleted": 1}
        assert request.headers["Authorization"] == "Bearer test-token"
        dispatch = json.loads(request.get_data())
        assert dispatch["event_type"] == "galaxy-invocation-complete"
        assert dispatch["client_payload"]["request"] == "data-managers/example/1.0.yaml"
        galaxy = dispatch["client_payload"]["galaxy"]
        assert galaxy["event"] == "workflow_invocation.completed"
        assert galaxy["invocation_state"] == "cancelled"
        assert galaxy["job_state_summary"] == {"deleted": 1}

    def test_event_is_retried_after_the_target_was_unavailable(self):
        target = self._webhook_target()
        # The target fails every request of the hook's first attempt, so the Celery task retries the hook.
        for _ in range(delivery.MAX_ATTEMPTS):
            self.receiver.expect_oneshot_request("/hook", method="POST").respond_with_data("", status=503)
        retry_base_delay = workflow_completion.COMPLETION_HOOK_RETRY_BASE_DELAY
        workflow_completion.COMPLETION_HOOK_RETRY_BASE_DELAY = 1
        try:
            with self.dataset_populator.test_history() as history_id:
                summary = self.workflow_populator.run_workflow(
                    WORKFLOW_FIRST_JOB_FAILS,
                    history_id=history_id,
                    assert_ok=False,
                    wait=True,
                    extra_invocation_kwds={"on_complete": self._on_complete(target)},
                )
                completion, _ = self._wait_for_event(summary.invocation_id, requests=delivery.MAX_ATTEMPTS + 1)
        finally:
            workflow_completion.COMPLETION_HOOK_RETRY_BASE_DELAY = retry_base_delay

        assert completion["hooks_failed"] == []
        assert completion["hook_errors"] == {}

    def test_deleted_target_is_reported_as_a_failed_hook(self):
        target = self._webhook_target()
        with self.dataset_populator.test_history() as history_id:
            summary = self.workflow_populator.run_workflow(
                WORKFLOW_SLOW_CAT,
                test_data={"input1": "hello world"},
                history_id=history_id,
                wait=False,
                extra_invocation_kwds={"on_complete": self._on_complete(target)},
            )
            self._assert_status_code_is(self._delete(f"event_target_instances/{target}"), 204)
            self.workflow_populator.cancel_invocation(summary.invocation_id)

            def failed():
                completion = self.workflow_populator.get_invocation_completion(summary.invocation_id)
                if completion and "send_event" in completion["hooks_failed"]:
                    return completion
                return None

            completion = wait_on(failed, "send_event hook to fail", timeout=60)

        assert "not active" in completion["hook_errors"]["send_event"]
        assert self.receiver.log == []
