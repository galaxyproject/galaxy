"""Integration tests for History Janitor: the admin API, a sweep end to end, and "keep this history"."""

from datetime import timedelta
from pathlib import Path
from typing import (
    Any,
    ClassVar,
)

from sqlalchemy import (
    delete,
    text,
)

from galaxy.model import HistoryJanitorRun
from galaxy.util import now
from galaxy_test.base.populators import (
    DatasetPopulator,
    wait_on,
)
from galaxy_test.driver.integration_util import IntegrationTestCase

STALE_DAYS = 1
BACKDATE_DAYS = 10
PAST_DAYS = 30
HTTP_FORBIDDEN = 403
HTTP_BAD_REQUEST = 400
JANITOR_NOTIFICATION_CATEGORY = "history_janitor"


class JanitorIntegrationBase(IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = False
    require_admin_user = True
    janitor_mode: ClassVar[str]
    email_dir: ClassVar[str]

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls.email_dir = cls._test_driver.mkdtemp()
        config["email_from"] = "galaxy-noreply@example.com"
        config["smtp_server"] = f"mock_emails_to_path://{cls.email_dir}"
        config["enable_celery_tasks"] = True
        config["enable_notification_system"] = True
        config["janitor"] = {
            "enable": True,
            "mode": cls.janitor_mode,
            "stale_days": STALE_DAYS,
            "grace_days": 2,
            "reminder_days": 1,
            "purge_days": 1,
            "send_reports": False,
        }

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        for email in Path(self.email_dir).iterdir():
            email.unlink()

    def _backdate_history(self, encoded_history_id: str, days: int = BACKDATE_DAYS) -> None:
        """Make a history look untouched for ``days``: rewrite its update time and its audit rows."""
        history_id = self._decode_id(encoded_history_id)
        old = now() - timedelta(days=days)
        session = self._app.model.session
        session.execute(
            text("UPDATE history SET update_time = :old WHERE id = :history_id"),
            {"old": old, "history_id": history_id},
        )
        # The history_audit trigger just added a row with the current time. Replace all audit rows with one
        # in the past (updating them in place would collide on the primary key).
        session.execute(text("DELETE FROM history_audit WHERE history_id = :history_id"), {"history_id": history_id})
        session.execute(
            text("INSERT INTO history_audit (history_id, update_time) VALUES (:history_id, :old)"),
            {"old": old, "history_id": history_id},
        )
        session.commit()
        session.expire_all()

    def _simulate_scheduled_enforce_sweep(self) -> None:
        """A manual enforce sweep sends no warnings until a scheduled one has started the enforce period."""
        past = now() - timedelta(days=PAST_DAYS)
        session = self._app.model.session
        session.add(
            HistoryJanitorRun(
                kind="sweep",
                mode="enforce",
                started_at=past,
                finished_at=past + timedelta(minutes=1),
                triggered_by=None,
            )
        )
        session.commit()

    def _run_task(self, task: str = "sweep", mode: str | None = None):
        query = f"task={task}" + (f"&mode={mode}" if mode else "")
        return self._post(f"janitor/run?{query}")

    def _run_task_and_wait(self, task: str = "sweep", mode: str | None = None) -> None:
        response = self._run_task(task, mode)
        self._assert_status_code_is_ok(response)
        assert self.dataset_populator.wait_on_task(response)

    def _janitor_notifications(self) -> list[dict[str, Any]]:
        response = self._get("notifications")
        self._assert_status_code_is_ok(response)
        return [n for n in response.json() if n["category"] == JANITOR_NOTIFICATION_CATEGORY]

    def _scheduled_deletion_time(self, history_id: str) -> str | None:
        response = self._get(f"histories/{history_id}", data={"keys": "scheduled_deletion_time"})
        self._assert_status_code_is_ok(response)
        return response.json()["scheduled_deletion_time"]


class TestJanitorEnforceIntegration(JanitorIntegrationBase):
    janitor_mode = "enforce"

    def test_status_enabled_for_admin(self):
        response = self._get("janitor/status")
        self._assert_status_code_is_ok(response)
        status = response.json()
        assert status["enabled"] is True
        assert status["disabled_reason"] is None
        assert status["config"]["mode"] == "enforce"
        assert status["config"]["stale_days"] == STALE_DAYS

    def test_status_forbidden_for_non_admin(self):
        with self._different_user("janitor_non_admin@bx.psu.edu"):
            response = self._get("janitor/status")
            self._assert_status_code_is(response, HTTP_FORBIDDEN)
            response = self._post("janitor/run?task=sweep")
            self._assert_status_code_is(response, HTTP_FORBIDDEN)
            response = self._post("janitor/test_notification?kind=notice")
            self._assert_status_code_is(response, HTTP_FORBIDDEN)

    def test_test_notification_returns_notification_id(self):
        response = self._post("janitor/test_notification?kind=notice")
        self._assert_status_code_is_ok(response)
        notification_id = response.json()["notification_id"]
        assert notification_id
        notifications = self._get("notifications").json()
        assert notification_id in {n["id"] for n in notifications}

    def test_sweep_warns_and_keep_cancels(self):
        with self._different_user("janitor_user@bx.psu.edu"):
            history_id = self.dataset_populator.new_history("Stale history for janitor")
            self._backdate_history(history_id)
            assert self._scheduled_deletion_time(history_id) is None
        self._simulate_scheduled_enforce_sweep()

        self._run_task_and_wait("sweep")

        with self._different_user("janitor_user@bx.psu.edu"):
            notifications = wait_on(lambda: self._janitor_notifications() or None, "janitor notification")
            warnings = [n for n in notifications if n["content"]["kind"] == "warning"]
            assert len(warnings) == 1
            content = warnings[0]["content"]
            assert content["stale_days"] == STALE_DAYS
            assert [h["id"] for h in content["histories"]] == [history_id]
            assert content["histories"][0]["scheduled_date"]

            assert self._scheduled_deletion_time(history_id) is not None

            keep_response = self._put(f"histories/{history_id}/keep")
            self._assert_status_code_is(keep_response, 204)
            assert self._scheduled_deletion_time(history_id) is None

        status = self._get("janitor/status").json()
        assert status["last_sweep"]["manual"] is True
        assert status["last_sweep"]["mode"] == "enforce"

    def test_manual_enforce_sweep_without_scheduled_sweep_sends_no_warning(self):
        # The server is shared by the tests in this class: forget any simulated scheduled sweep.
        session = self._app.model.session
        session.execute(delete(HistoryJanitorRun))
        session.commit()
        with self._different_user("janitor_user_no_period@bx.psu.edu"):
            history_id = self.dataset_populator.new_history("Stale history, no enforce period")
            self._backdate_history(history_id)
        self._run_task_and_wait("sweep")
        with self._different_user("janitor_user_no_period@bx.psu.edu"):
            assert self._janitor_notifications() == []
            assert self._scheduled_deletion_time(history_id) is None

    def test_manual_run_in_weaker_mode_is_accepted(self):
        self._run_task_and_wait("sweep", mode="dry_run")

    def test_unknown_task_rejected(self):
        response = self._run_task("bogus")
        assert response.status_code in (HTTP_BAD_REQUEST, 422)


class TestJanitorWarnOnlyIntegration(JanitorIntegrationBase):
    janitor_mode = "warn_only"

    def test_run_in_stronger_mode_is_rejected(self):
        response = self._run_task("sweep", mode="enforce")
        self._assert_status_code_is(response, HTTP_BAD_REQUEST)

    def test_run_in_configured_mode_is_accepted(self):
        self._run_task_and_wait("sweep", mode="warn_only")

    def test_warn_only_sweep_sends_notice_without_deletion_date(self):
        with self._different_user("janitor_warn_only_user@bx.psu.edu"):
            history_id = self.dataset_populator.new_history("Stale history, warn only")
            self._backdate_history(history_id)
        self._run_task_and_wait("sweep")
        with self._different_user("janitor_warn_only_user@bx.psu.edu"):
            notifications = wait_on(lambda: self._janitor_notifications() or None, "janitor notice")
            assert [n["content"]["kind"] for n in notifications] == ["notice"]
            assert self._scheduled_deletion_time(history_id) is None
