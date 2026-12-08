"""State machine tests for History Janitor, with a controlled clock."""

from datetime import (
    datetime,
    timedelta,
)
from typing import (
    Any,
    cast,
)

from sqlalchemy import (
    delete,
    func,
    insert,
    select,
    Table,
    update,
)

from galaxy.config.janitor import (
    JanitorConfig,
    JanitorMode,
)
from galaxy.managers.histories import HistoryManager
from galaxy.managers.janitor import HistoryJanitorManager
from galaxy.managers.notification import NotificationManager
from galaxy.model import (
    GalaxySession,
    Group,
    History,
    HistoryAudit,
    HistoryJanitor,
    HistoryJanitorRun,
    HistoryJanitorState,
    HistoryUserShareAssociation,
    Notification,
    User,
    UserGroupAssociation,
    UserNotificationAssociation,
)
from galaxy.util import now as util_now
from .base import BaseTestCase

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
STALE_DAYS = 30
OLD = timedelta(days=STALE_DAYS + 10)


def content(notification: Notification) -> dict[str, Any]:
    return cast(dict[str, Any], notification.content)


class JanitorTestCase(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.app.config.enable_notification_system = True
        self.app.config.galaxy_infrastructure_url = "https://galaxy.test"
        self.history_manager = self.app[HistoryManager]
        self.configure()
        self.t0 = util_now().replace(microsecond=0)
        self.user = self.user_manager.create(email="owner@example.org", username="owner", password="password")

    def configure(self, **overrides: Any) -> None:
        settings: dict[str, Any] = dict(
            enable=True,
            mode="enforce",
            stale_days=STALE_DAYS,
            grace_days=14,
            reminder_days=7,
            purge_days=7,
            send_reports=False,
        )
        settings.update(overrides)
        config = self.app.config
        config.janitor_config = JanitorConfig(**settings)
        config.janitor_enabled = True
        config.janitor_disabled_reason = None
        self.notification_manager = NotificationManager(self.trans.sa_session, config)
        self.janitor = HistoryJanitorManager(
            self.trans.sa_session, config, self.notification_manager, self.history_manager, self.app.security
        )

    # ---- helpers -------------------------------------------------------------------

    @property
    def session(self):
        return self.trans.sa_session

    def stale_history(self, user: User | None = None, age: timedelta = OLD, name: str = "old") -> History:
        history = History(user=user or self.user, name=name)
        self.session.add(history)
        self.session.commit()
        self.set_update_time(history, self.t0 - age)
        return history

    def set_update_time(self, history: History, when: datetime) -> None:
        self.session.execute(delete(HistoryAudit).where(HistoryAudit.history_id == history.id))
        self.session.execute(insert(cast(Table, HistoryAudit.__table__)).values(history_id=history.id, update_time=when))
        self.session.commit()
        self.session.expire_all()

    def touch(self, history: History, when: datetime) -> None:
        self.session.execute(insert(cast(Table, HistoryAudit.__table__)).values(history_id=history.id, update_time=when))
        self.session.commit()
        self.session.expire_all()

    def sweep(self, when: datetime, mode: str | None = None, triggered_by: int | None = None):
        run = self.janitor.run_sweep(
            now=when,
            mode=JanitorMode(mode) if mode else None,
            manual=triggered_by is not None,
            triggered_by=triggered_by,
        )
        self.session.expire_all()
        return run

    def process(self, when: datetime):
        run = self.janitor.run_process(now=when)
        self.session.expire_all()
        return run

    def dispatch_all(self, status: str = "sent") -> int:
        """Simulate the notification dispatcher: mark pending janitor notifications sent."""
        pending = list(
            self.session.scalars(
                select(Notification.id).where(
                    Notification.dispatched.is_(False), Notification.category == "history_janitor"
                )
            )
        )
        if pending:
            self.session.execute(update(Notification).where(Notification.id.in_(pending)).values(dispatched=True))
            self.session.execute(
                update(UserNotificationAssociation)
                .where(UserNotificationAssociation.notification_id.in_(pending))
                .values(email_status=status)
            )
            self.session.commit()
        return len(pending)

    def records(self, history: History | None = None) -> list[HistoryJanitor]:
        stmt = select(HistoryJanitor).order_by(HistoryJanitor.id)
        if history is not None:
            stmt = stmt.where(HistoryJanitor.history_id == history.id)
        return list(self.session.scalars(stmt))

    def record(self, history: History) -> HistoryJanitor:
        records = self.records(history)
        assert records, f"no janitor record for history {history.id}"
        return records[-1]

    def messages(self, kind: str | None = None) -> list[Notification]:
        notifications = list(
            self.session.scalars(
                select(Notification).where(Notification.category == "history_janitor").order_by(Notification.id)
            )
        )
        if kind:
            notifications = [n for n in notifications if content(n)["kind"] == kind]
        return notifications

    def refreshed(self, history: History) -> History:
        self.session.expire_all()
        refreshed = self.session.get(History, history.id)
        assert refreshed is not None
        return refreshed

    def warn_and_dispatch(self, history: History) -> HistoryJanitor:
        """Scheduled enforce sweep at t0, warning dispatched and recorded at t0 + 1h."""
        self.sweep(self.t0)
        self.dispatch_all()
        self.process(self.t0 + HOUR)
        return self.record(history)


class TestSelection(JanitorTestCase):
    def test_only_stale_histories_are_warned(self):
        stale = self.stale_history()
        fresh = self.stale_history(age=timedelta(days=STALE_DAYS - 5), name="fresh")
        self.sweep(self.t0)
        assert self.record(stale).state == HistoryJanitorState.warned
        assert self.records(fresh) == []

    def test_one_message_per_user_listing_every_history(self):
        h1 = self.stale_history(name="one")
        h2 = self.stale_history(name="two")
        other_user = self.user_manager.create(email="other@example.org", username="other", password="password")
        self.stale_history(user=other_user, name="three")
        self.sweep(self.t0)
        messages = self.messages("warning")
        assert len(messages) == 2
        mine = [m for m in messages if {h["name"] for h in content(m)["histories"]} == {"one", "two"}]
        assert len(mine) == 1
        assert self.record(h1).warning_notification_id == self.record(h2).warning_notification_id == mine[0].id
        assert mine[0].variant == "urgent"

    def test_exemptions(self):
        published = self.stale_history(name="published")
        published.published = True
        shared = self.stale_history(name="shared")
        other_user = self.user_manager.create(email="other@example.org", username="other", password="password")
        self.session.add(HistoryUserShareAssociation(history=shared, user=other_user))
        importable = self.stale_history(name="importable")
        importable.importable = True
        archived = self.stale_history(name="archived")
        archived.archived = True
        deleted = self.stale_history(name="deleted")
        deleted.deleted = True
        anonymous = History(name="anonymous")
        self.session.add(anonymous)
        self.session.commit()
        for history in (published, shared, importable, archived, deleted, anonymous):
            self.set_update_time(history, self.t0 - OLD)
        plain = self.stale_history(name="plain")

        self.sweep(self.t0)
        warned = {r.history_id for r in self.records()}
        assert warned == {plain.id}

    def test_exempt_group_and_admins(self):
        group = Group(name="Immortal Histories")
        self.session.add(group)
        immortal_user = self.user_manager.create(email="immortal@example.org", username="immortal", password="password")
        self.session.add(UserGroupAssociation(immortal_user, group))
        self.session.commit()
        immortal = self.stale_history(user=immortal_user, name="immortal")
        admin_history = self.stale_history(user=self.admin_user, name="admin's")
        plain = self.stale_history(name="plain")
        self.configure(exempt_group="Immortal Histories", exempt_admins=True)
        self.sweep(self.t0)
        warned = {r.history_id for r in self.records()}
        assert immortal.id not in warned
        assert admin_history.id not in warned
        assert plain.id in warned

    def test_min_size_and_max_warnings_per_run_oldest_first(self):
        oldest = self.stale_history(age=OLD + 20 * DAY, name="oldest")
        middle = self.stale_history(age=OLD + 10 * DAY, name="middle")
        newest = self.stale_history(age=OLD, name="newest")
        self.configure(max_warnings_per_run=2)
        self.sweep(self.t0)
        assert {r.history_id for r in self.records()} == {oldest.id, middle.id}
        self.sweep(self.t0 + 7 * DAY)
        assert self.record(newest).state == HistoryJanitorState.warned

        self.configure(min_size=1)
        empty = self.stale_history(name="empty")
        self.sweep(self.t0 + 14 * DAY)
        assert self.records(empty) == []


class TestEnforceTimeline(JanitorTestCase):
    def test_full_cycle(self):
        history = self.stale_history()
        record = self.warn_and_dispatch(history)
        assert record.warning_dispatched_at == self.t0 + HOUR
        assert record.scheduled_deletion_at == self.t0 + HOUR + 14 * DAY

        # Reminder due at warning dispatch + grace - reminder = t0 + 1h + 7d.
        self.process(self.t0 + 7 * DAY)
        assert self.messages("reminder") == []
        self.process(self.t0 + 7 * DAY + HOUR)
        assert len(self.messages("reminder")) == 1
        self.dispatch_all()
        self.process(self.t0 + 7 * DAY + 2 * HOUR)
        record = self.record(history)
        assert record.reminder_dispatched_at == self.t0 + 7 * DAY + 2 * HOUR
        # max(t0+1h+14d, t0+7d+2h+7d)
        assert record.scheduled_deletion_at == self.t0 + 14 * DAY + 2 * HOUR

        self.process(self.t0 + 14 * DAY + HOUR)
        assert not self.refreshed(history).deleted
        self.process(self.t0 + 14 * DAY + 2 * HOUR)
        record = self.record(history)
        assert record.state == HistoryJanitorState.deleted
        assert self.refreshed(history).deleted
        deleted_messages = self.messages("deleted")
        assert len(deleted_messages) == 1
        assert content(deleted_messages[0])["histories"][0]["scheduled_date"]

        self.process(self.t0 + 21 * DAY + HOUR)
        assert self.record(history).state == HistoryJanitorState.deleted
        self.process(self.t0 + 21 * DAY + 2 * HOUR)
        record = self.record(history)
        assert record.state == HistoryJanitorState.purged
        assert record.closed_at is not None
        assert self.refreshed(history).purged

    def test_weekly_sweeps_with_short_grace(self):
        self.configure(grace_days=7, reminder_days=3)
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.process(self.t0 + 4 * DAY + HOUR)
        assert len(self.messages("reminder")) == 1
        self.dispatch_all()
        self.process(self.t0 + 4 * DAY + 2 * HOUR)
        self.process(self.t0 + 7 * DAY + 2 * HOUR)
        assert self.record(history).state == HistoryJanitorState.deleted

    def test_no_deletion_while_undispatched_and_flagged_after_a_day(self):
        history = self.stale_history()
        self.sweep(self.t0)
        run = self.process(self.t0 + 30 * DAY)
        assert not self.refreshed(history).deleted
        assert run is not None
        assert run.stats["counts"]["undispatched_notifications"] == 1

    def test_no_deletion_before_reminder_dispatched(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.process(self.t0 + 7 * DAY + HOUR)  # reminder created, never dispatched
        self.process(self.t0 + 30 * DAY)
        assert not self.refreshed(history).deleted

    def test_late_reminder_pushes_deletion(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        # Beat was down until day 13: the reminder goes out late.
        self.process(self.t0 + 13 * DAY)
        self.dispatch_all()
        self.process(self.t0 + 13 * DAY + HOUR)
        record = self.record(history)
        assert record.scheduled_deletion_at == self.t0 + 20 * DAY + HOUR
        self.process(self.t0 + 15 * DAY)
        assert not self.refreshed(history).deleted
        self.process(self.t0 + 20 * DAY + HOUR)
        assert self.refreshed(history).deleted

    def test_dispatch_time_stamped_once_and_only_when_email_status_known(self):
        history = self.stale_history()
        self.sweep(self.t0)
        self.session.execute(update(Notification).values(dispatched=True))
        self.session.commit()
        self.process(self.t0 + HOUR)
        assert self.record(history).warning_dispatched_at is None
        self.session.execute(update(UserNotificationAssociation).values(email_status="sent"))
        self.session.commit()
        self.process(self.t0 + 2 * HOUR)
        assert self.record(history).warning_dispatched_at == self.t0 + 2 * HOUR
        self.process(self.t0 + 3 * HOUR)
        assert self.record(history).warning_dispatched_at == self.t0 + 2 * HOUR

    def test_scheduled_deletion_never_moves_earlier(self):
        history = self.stale_history()
        record = self.warn_and_dispatch(history)
        record.scheduled_deletion_at = self.t0 + 40 * DAY
        self.session.commit()
        self.process(self.t0 + 7 * DAY + HOUR)
        self.dispatch_all()
        self.process(self.t0 + 7 * DAY + 2 * HOUR)
        assert self.record(history).scheduled_deletion_at == self.t0 + 40 * DAY

    def test_reminders_off(self):
        self.configure(reminder_days=0)
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.process(self.t0 + 14 * DAY + HOUR)
        assert self.messages("reminder") == []
        assert self.refreshed(history).deleted

    def test_purge_days_zero_closes_deleted_record(self):
        self.configure(reminder_days=0, purge_days=0)
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.process(self.t0 + 14 * DAY + HOUR)
        record = self.record(history)
        assert record.state == HistoryJanitorState.deleted
        assert record.closed_at is not None
        self.process(self.t0 + 60 * DAY)
        assert not self.refreshed(history).purged

    def test_deletion_cap_spreads_batch(self):
        self.configure(reminder_days=0, max_deletions_per_day=2)
        histories = [self.stale_history(name=f"h{i}") for i in range(5)]
        self.sweep(self.t0)
        self.dispatch_all()
        self.process(self.t0 + HOUR)
        run = self.process(self.t0 + 14 * DAY + HOUR)
        assert sum(bool(self.refreshed(h).deleted) for h in histories) == 2
        assert run.stats["deletion_cap_reached"]
        self.process(self.t0 + 14 * DAY + 2 * HOUR)
        assert sum(bool(self.refreshed(h).deleted) for h in histories) == 2
        self.process(self.t0 + 15 * DAY + 2 * HOUR)
        assert sum(bool(self.refreshed(h).deleted) for h in histories) == 4
        # Deferred 3, 3 and 1 times: the report gives the backlog left, not the sum.
        report = self.janitor.build_report(self.sweep(self.t0 + 15 * DAY + 3 * HOUR))
        assert "held back by max_deletions_per_day: 1\n" in report
        assert "Histories deleted: 4\n" in report
        self.process(self.t0 + 16 * DAY + 3 * HOUR)
        assert sum(bool(self.refreshed(h).deleted) for h in histories) == 5

    def test_empty_process_runs_not_recorded(self):
        assert self.process(self.t0) is None
        runs = self.session.scalars(select(HistoryJanitorRun).where(HistoryJanitorRun.kind == "process")).all()
        assert runs == []


class TestReconcile(JanitorTestCase):
    def test_touched_after_warning(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.touch(history, self.t0 + 2 * DAY)
        self.process(self.t0 + 14 * DAY + HOUR)
        assert not self.refreshed(history).deleted
        self.sweep(self.t0 + 7 * DAY)
        assert self.record(history).state == HistoryJanitorState.touched

    def test_current_history_is_not_exempt(self):
        """Switching to a warned history to look at it doesn't keep it."""
        self.configure(reminder_days=0)
        history = self.stale_history()
        self.session.add(GalaxySession(user=self.user, current_history=history, is_valid=True))
        self.session.commit()
        self.warn_and_dispatch(history)
        assert self.record(history).state == HistoryJanitorState.warned
        self.process(self.t0 + 14 * DAY + HOUR)
        assert self.refreshed(history).deleted

    def test_keep_closes_record_immediately(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        assert self.janitor.scheduled_deletion_time(history) is not None
        self.janitor.keep(self.refreshed(history), now=self.t0 + 2 * DAY)
        assert self.record(history).state == HistoryJanitorState.touched
        assert self.janitor.scheduled_deletion_time(self.refreshed(history)) is None
        # The kept history is not stale any more, so the next sweep doesn't warn it again.
        self.sweep(self.t0 + 7 * DAY)
        assert len(self.records(history)) == 1

    def test_restored_after_deletion(self):
        self.configure(reminder_days=0)
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.process(self.t0 + 14 * DAY + HOUR)
        history = self.refreshed(history)
        history.deleted = False
        self.session.commit()
        self.process(self.t0 + 21 * DAY + 2 * HOUR)
        assert self.record(history).state == HistoryJanitorState.restored
        assert not self.refreshed(history).purged

    def test_exemption_added_mid_cycle(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        history = self.refreshed(history)
        history.published = True
        self.session.commit()
        # Publishing updates the history row too; set the audit back so only the exemption counts.
        self.set_update_time(history, self.t0 - OLD)
        self.process(self.t0 + 14 * DAY + HOUR)
        assert not self.refreshed(history).deleted

    def test_deleted_externally(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        history = self.refreshed(history)
        history.deleted = True
        self.session.commit()
        self.sweep(self.t0 + 7 * DAY)
        assert self.record(history).state == HistoryJanitorState.closed_external


class TestModes(JanitorTestCase):
    def test_dry_run_writes_only_run_record(self):
        self.configure(mode="dry_run")
        self.stale_history()
        run = self.sweep(self.t0)
        assert self.records() == []
        assert self.messages() == []
        assert run.stats["counts"]["would_warn_histories"] == 1
        assert run.stats["counts"]["would_warn_users"] == 1

    def test_warn_only_one_notice_per_cycle_no_deletion(self):
        self.configure(mode="warn_only")
        history = self.stale_history()
        self.sweep(self.t0)
        record = self.record(history)
        assert record.state == HistoryJanitorState.notified
        notices = self.messages("notice")
        assert len(notices) == 1
        assert content(notices[0])["histories"][0]["scheduled_date"] is None
        self.dispatch_all()
        self.process(self.t0 + HOUR)
        record = self.record(history)
        assert record.warning_dispatched_at == self.t0 + HOUR
        assert record.scheduled_deletion_at is None
        self.sweep(self.t0 + 7 * DAY)
        self.process(self.t0 + 60 * DAY)
        assert len(self.messages()) == 1
        assert not self.refreshed(history).deleted
        assert self.janitor.scheduled_deletion_time(history) is None

    def test_warn_only_to_enforce_lapses_notices_and_warns_afresh(self):
        self.configure(mode="warn_only")
        history = self.stale_history()
        self.sweep(self.t0)
        self.configure(mode="enforce")
        self.sweep(self.t0 + 7 * DAY)
        records = self.records(history)
        assert [r.state for r in records] == [HistoryJanitorState.lapsed, HistoryJanitorState.warned]
        assert len(self.messages("warning")) == 1

    def test_pause_lapses_old_warnings(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.configure(mode="warn_only")
        self.sweep(self.t0 + 7 * DAY)
        # The warning lapses and, still stale, the history gets a notice instead.
        assert [r.state for r in self.records(history)] == [HistoryJanitorState.lapsed, HistoryJanitorState.notified]
        self.configure(mode="enforce")
        self.sweep(self.t0 + 30 * DAY)
        assert [r.state for r in self.records(history)][:2] == [HistoryJanitorState.lapsed] * 2
        record = self.record(history)
        assert record.state == HistoryJanitorState.warned
        assert record.warned_at == self.t0 + 30 * DAY
        # The new warning starts a full grace period.
        self.dispatch_all()
        self.process(self.t0 + 30 * DAY + HOUR)
        self.process(self.t0 + 31 * DAY)
        assert not self.refreshed(history).deleted

    def test_pause_through_dry_run_lapses_old_warnings(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.configure(mode="dry_run")
        self.sweep(self.t0 + 7 * DAY)
        assert self.record(history).state == HistoryJanitorState.warned
        self.configure(mode="enforce")
        self.sweep(self.t0 + 30 * DAY)
        assert [r.state for r in self.records(history)] == [HistoryJanitorState.lapsed, HistoryJanitorState.warned]

    def test_manual_dry_run_does_not_reset_enforce_period(self):
        history = self.stale_history()
        self.warn_and_dispatch(history)
        since = self.janitor.enforce_since()
        self.sweep(self.t0 + 2 * DAY, mode="dry_run", triggered_by=self.admin_user.id)
        assert self.janitor.enforce_since() == since
        self.sweep(self.t0 + 7 * DAY)
        assert self.record(history).state == HistoryJanitorState.warned

    def test_manual_run_without_user_is_still_manual(self):
        # The bootstrap admin key has no user row, so its runs have no triggered_by.
        self.stale_history()
        run = self.janitor.run_sweep(now=self.t0, mode=JanitorMode.enforce, manual=True)
        assert run is not None
        assert run.manual and run.triggered_by is None
        assert self.janitor.enforce_since() is None
        assert self.messages() == []
        assert "(manual run)" in self.janitor.build_report(run)

    def test_manual_enforce_sweep_before_period_sends_nothing(self):
        self.stale_history()
        run = self.sweep(self.t0, mode="enforce", triggered_by=self.admin_user.id)
        assert self.messages() == []
        assert run.stats["notes"]

    def test_manual_run_cannot_exceed_configured_mode(self):
        self.configure(mode="warn_only")
        try:
            self.sweep(self.t0, mode="enforce", triggered_by=self.admin_user.id)
        except Exception as e:
            assert "configured mode" in str(e)
        else:
            raise AssertionError("expected an error")


class TestBouncedEmail(JanitorTestCase):
    def test_failures_counted_but_not_blocking_by_default(self):
        self.configure(reminder_days=0)
        history = self.stale_history()
        self.sweep(self.t0)
        self.dispatch_all(status="failed")
        run = self.process(self.t0 + HOUR)
        assert run.stats["counts"]["email_failures"] == 1
        assert self.record(history).email_failures == 1
        self.process(self.t0 + 14 * DAY + HOUR)
        assert self.refreshed(history).deleted

    def test_rewarn_then_proceed_without_email(self):
        self.configure(reminder_days=0, skip_on_bounced_email=True, bounced_email_retries=2)
        history = self.stale_history()
        when = self.t0
        self.sweep(when)
        for attempt in range(1, 3):
            self.dispatch_all(status="failed")
            self.process(when + HOUR)
            record = self.record(history)
            assert record.state == HistoryJanitorState.awaiting_rewarn
            assert record.scheduled_deletion_at is None
            assert record.email_failures == attempt
            when += 7 * DAY
            self.sweep(when)
            assert self.record(history).state == HistoryJanitorState.warned
        assert len(self.records(history)) == 1
        assert len(self.messages("warning")) == 3
        # Third failure: retries used up, the in-app notification stands.
        self.dispatch_all(status="failed")
        run = self.process(when + HOUR)
        record = self.record(history)
        assert record.state == HistoryJanitorState.warned
        assert record.scheduled_deletion_at == when + HOUR + 14 * DAY
        assert history.id in run.stats["proceeded_without_email"]
        report = self.janitor.build_report(self.sweep(when + 2 * HOUR))
        assert f"- {history.name} (id {history.id}), owner {history.user.email}" in report
        self.process(when + 14 * DAY + 2 * HOUR)
        assert self.refreshed(history).deleted

    def test_fixed_address_resumes_normal_flow(self):
        self.configure(reminder_days=0, skip_on_bounced_email=True)
        history = self.stale_history()
        self.sweep(self.t0)
        self.dispatch_all(status="skipped")
        self.process(self.t0 + HOUR)
        self.sweep(self.t0 + 7 * DAY)
        self.dispatch_all(status="sent")
        self.process(self.t0 + 7 * DAY + HOUR)
        record = self.record(history)
        assert record.state == HistoryJanitorState.warned
        assert record.scheduled_deletion_at == self.t0 + 21 * DAY + HOUR


class TestPruningAndReports(JanitorTestCase):
    def test_pruning_closed_records_and_runs(self):
        self.configure(closed_records_keep_days=30)
        history = self.stale_history()
        self.warn_and_dispatch(history)
        # Touched late enough that it isn't stale again by the last sweep.
        self.touch(history, self.t0 + 50 * DAY)
        self.sweep(self.t0 + 7 * DAY)
        assert self.record(history).state == HistoryJanitorState.touched
        open_history = self.stale_history(name="still open")
        self.sweep(self.t0 + 8 * DAY)
        self.sweep(self.t0 + 60 * DAY)
        assert self.records(history) == []
        assert self.record(open_history).closed_at is None
        # The run that starts the enforce period is kept.
        assert self.janitor.enforce_since() == self.t0

    def test_null_keep_days_keeps_everything(self):
        self.configure(closed_records_keep_days=None)
        history = self.stale_history()
        self.sweep(self.t0)
        self.touch(history, self.t0 + DAY)
        self.sweep(self.t0 + 7 * DAY)
        self.sweep(self.t0 + 1000 * DAY)
        # The closed record survives; the history, stale again, has a new cycle.
        assert self.records(history)[0].state == HistoryJanitorState.touched

    def test_report_includes_process_runs_since_previous_sweep(self):
        self.configure(reminder_days=0)
        history = self.stale_history()
        self.warn_and_dispatch(history)
        self.process(self.t0 + 14 * DAY + HOUR)
        run = self.sweep(self.t0 + 21 * DAY)
        report = self.janitor.build_report(run)
        assert "Histories deleted: 1" in report
        assert "Histories warned" not in report

    def test_dry_run_report_lists_users(self):
        self.configure(mode="dry_run")
        self.stale_history()
        run = self.sweep(self.t0)
        report = self.janitor.build_report(run)
        assert "owner@example.org: 1 histories" in report
        assert report.startswith("History Janitor report for galaxy.test\n")


class TestSampleMessages(JanitorTestCase):
    def test_samples_list_stale_example_histories(self):
        # The admin's own, freshly updated history must not appear in the sample.
        self.stale_history(user=self.admin_user, age=timedelta(days=1), name="admin's real history")
        for kind in ("notice", "warning", "reminder", "deleted"):
            notification = self.janitor.send_test_notification(self.admin_user, kind)
            histories = content(notification)["histories"]
            assert [h["name"] for h in histories] == ["Example: RNA-seq analysis", "Example: variant calling"]
            for history in histories:
                assert datetime.fromisoformat(history["update_time"]) < util_now() - timedelta(days=STALE_DAYS)
                assert history["size"] > 0
                assert (history["scheduled_date"] is None) == (kind == "notice")
        assert self.records() == []


class TestLockAndDisabled(JanitorTestCase):
    def test_disabled_janitor_does_nothing(self):
        self.app.config.janitor_enabled = False
        self.stale_history()
        assert self.sweep(self.t0) is None
        assert self.records() == []
        count = self.session.scalar(select(func.count(HistoryJanitorRun.id)))
        assert count == 0
