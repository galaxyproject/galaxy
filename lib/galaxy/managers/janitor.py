"""History Janitor: warn about, delete and purge stale histories.

Two Celery tasks drive this manager:

- ``janitor_sweep`` (cron ``janitor.schedule``): reconcile open records, lapse records
  from other modes or earlier enforce periods, re-send bounced warnings, find newly
  stale histories and notify or warn their owners, prune closed records, and email the
  admin report.
- ``janitor_process`` (hourly): record when janitor notifications were dispatched,
  then send reminders and delete and purge histories when they fall due.

Every public method takes ``now`` so tests can control time. A record is open while
``closed_at`` is null.
"""

import logging
from collections import defaultdict
from collections.abc import (
    Iterable,
    Iterator,
)
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import (
    datetime,
    timedelta,
)
from typing import (
    Any,
    cast,
)
from urllib.parse import urlparse

from sqlalchemy import (
    and_,
    delete,
    exists,
    func,
    or_,
    select,
    true,
)
from sqlalchemy.engine import Engine
from sqlalchemy.sql.elements import ColumnElement

from galaxy import util
from galaxy.config import GalaxyAppConfiguration
from galaxy.config.janitor import (
    JanitorConfig,
    JanitorMode,
    MODE_STRENGTH,
)
from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.managers.histories import HistoryManager
from galaxy.managers.notification import (
    EmailStatus,
    NotificationManager,
)
from galaxy.model import (
    GalaxySession,
    Group,
    History,
    HistoryJanitor,
    HistoryJanitorRun,
    HistoryJanitorState,
    HistoryUserShareAssociation,
    Notification,
    User,
    UserGroupAssociation,
    UserNotificationAssociation,
)
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.schema.notifications import (
    HistoryJanitorHistoryItem,
    HistoryJanitorMessageKind,
    HistoryJanitorNotificationContent,
    InternalNotificationCreateData,
    NotificationCreateRequest,
    NotificationRecipients,
    NotificationVariant,
    PersonalNotificationCategory,
)
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.util import now as util_now

log = logging.getLogger(__name__)

# First key of the PostgreSQL advisory lock shared by both janitor tasks ("HJAN").
JANITOR_LOCK_KEY = 0x484A414E
NOTIFICATION_SOURCE = "history_janitor"
SWEEP = "sweep"
PROCESS = "process"
BATCH_SIZE = 500
# A janitor notification still undispatched after this long is flagged in the report.
UNDISPATCHED_ALERT_AFTER = timedelta(hours=24)
NOTICE_EXPIRES_AFTER = timedelta(days=30)
# Warnings and reminders expire this long after the (estimated) deletion date.
WARNING_EXPIRY_MARGIN = timedelta(days=30)
# How many users and histories a report lists by name.
REPORT_LIST_LIMIT = 50
DEFERRED_BY_CAP = "deletions_deferred_by_cap"
# Made-up histories listed in sample messages: (id, name, days past stale, size in bytes).
SAMPLE_HISTORIES = (
    (0, "Example: RNA-seq analysis", 120, 2_400_000_000),
    (0, "Example: variant calling", 45, 350_000_000),
)
WARNING_STATES = (HistoryJanitorState.warned, HistoryJanitorState.awaiting_rewarn)
FAILED_EMAIL_STATUSES = (EmailStatus.failed.value, EmailStatus.skipped.value)


class JanitorLockedError(Exception):
    """Another janitor task holds the lock."""


@dataclass
class LiveHistory:
    deleted: bool
    purged: bool
    update_time: datetime | None
    eligible: bool


class RunStats:
    """Counters and short lists recorded on a run and summed into the report."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = defaultdict(int)
        self.reconciled: dict[str, int] = defaultdict(int)
        self.failing_user_ids: set[int] = set()
        self.proceeded_without_email: set[int] = set()
        self.would_warn_users: dict[int, list[int]] = defaultdict(list)
        self.notes: list[str] = []
        self.deletion_cap_reached = False

    def did_something(self) -> bool:
        return any(self.counts.values()) or any(self.reconciled.values()) or self.deletion_cap_reached

    def to_dict(self) -> dict[str, Any]:
        return {
            "counts": dict(self.counts),
            "reconciled": dict(self.reconciled),
            "failing_user_ids": sorted(self.failing_user_ids),
            "proceeded_without_email": sorted(self.proceeded_without_email),
            "would_warn_users": {str(k): v for k, v in self.would_warn_users.items()},
            "deletion_cap_reached": self.deletion_cap_reached,
            "notes": self.notes,
        }


class HistoryJanitorManager:
    def __init__(
        self,
        sa_session: galaxy_scoped_session,
        config: GalaxyAppConfiguration,
        notification_manager: NotificationManager,
        history_manager: HistoryManager,
        security: IdEncodingHelper,
    ):
        self.sa_session = sa_session
        self.app_config = config
        self.notification_manager = notification_manager
        self.history_manager = history_manager
        self.security = security

    # ---- configuration -------------------------------------------------------------

    @property
    def config(self) -> JanitorConfig:
        return self.app_config.janitor_config

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.app_config, "janitor_enabled", False))

    def effective_mode(self, requested: JanitorMode | None) -> JanitorMode:
        configured = self.config.mode
        if requested is None:
            return configured
        if MODE_STRENGTH[requested] > MODE_STRENGTH[configured]:
            raise RequestParameterInvalidException(
                f"Cannot run in '{requested}' mode, the configured mode is '{configured}'."
            )
        return requested

    def ensure_enabled(self) -> None:
        if not self.enabled:
            reason = getattr(self.app_config, "janitor_disabled_reason", None) or "janitor.enable is false"
            raise ConfigDoesNotAllowException(f"History Janitor is not enabled: {reason}")

    # ---- locking -------------------------------------------------------------------

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the lock shared by both tasks, or raise ``JanitorLockedError``.

        PostgreSQL only: the lock is held on its own autocommit connection, because the
        session releases its connection at every commit. On SQLite, the single Celery
        beat scheduler keeps the tasks apart.
        """
        engine = self.sa_session.get_bind()
        assert isinstance(engine, Engine)
        if engine.dialect.name != "postgresql":
            yield
            return
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            if not connection.scalar(select(func.pg_try_advisory_lock(JANITOR_LOCK_KEY))):
                raise JanitorLockedError("Another History Janitor task is running")
            try:
                yield
            finally:
                connection.scalar(select(func.pg_advisory_unlock(JANITOR_LOCK_KEY)))

    # ---- runs ----------------------------------------------------------------------

    def run_sweep(
        self,
        now: datetime | None = None,
        mode: JanitorMode | None = None,
        manual: bool = False,
        triggered_by: int | None = None,
    ) -> HistoryJanitorRun | None:
        return self._run(SWEEP, now, mode, manual, triggered_by)

    def run_process(
        self,
        now: datetime | None = None,
        mode: JanitorMode | None = None,
        manual: bool = False,
        triggered_by: int | None = None,
    ) -> HistoryJanitorRun | None:
        return self._run(PROCESS, now, mode, manual, triggered_by)

    def _run(
        self, kind: str, now: datetime | None, mode: JanitorMode | None, manual: bool, triggered_by: int | None
    ) -> HistoryJanitorRun | None:
        if not self.enabled:
            log.debug("History Janitor is not enabled, skipping %s", kind)
            return None
        now = now or util_now()
        effective_mode = self.effective_mode(mode)
        try:
            with self.lock():
                return self._run_locked(kind, now, effective_mode, manual, triggered_by)
        except JanitorLockedError:
            log.info("History Janitor %s skipped: another janitor task holds the lock", kind)
            return None

    def _run_locked(
        self, kind: str, now: datetime, mode: JanitorMode, manual: bool, triggered_by: int | None
    ) -> HistoryJanitorRun | None:
        session = self.sa_session
        run = HistoryJanitorRun(
            kind=kind, started_at=now, mode=mode.value, manual=manual, triggered_by=triggered_by
        )
        session.add(run)
        session.commit()
        stats = RunStats()
        error = None
        try:
            if kind == SWEEP:
                self._sweep(run, stats, now, mode)
            else:
                self._process(stats, now, mode)
        except Exception as e:
            session.rollback()
            log.exception("History Janitor %s failed", kind)
            error = util.unicodify(e)
        run = session.get(HistoryJanitorRun, run.id) or run
        run.stats = stats.to_dict()
        run.error = error
        run.finished_at = util_now()
        if kind == PROCESS and not manual and not error and not stats.did_something():
            # Keep the table free of empty hourly rows.
            session.delete(run)
            session.commit()
            return None
        session.commit()
        if kind == SWEEP and self.config.send_reports:
            try:
                self.send_report(run)
            except Exception:
                log.exception("Could not send the History Janitor report")
        return run

    # ---- enforce period ------------------------------------------------------------

    def enforce_since(self) -> datetime | None:
        """Start of the current unbroken run of scheduled ``enforce`` sweeps.

        Manual runs are ignored, so a manual dry run neither starts nor breaks a period.
        """
        R = HistoryJanitorRun
        scheduled_sweep = and_(R.kind == SWEEP, R.manual.is_(False))
        last_other = select(func.max(R.started_at)).where(scheduled_sweep, R.mode != JanitorMode.enforce.value)
        last_other_time = self.sa_session.scalar(last_other)
        stmt = select(func.min(R.started_at)).where(scheduled_sweep, R.mode == JanitorMode.enforce.value)
        if last_other_time is not None:
            stmt = stmt.where(R.started_at > last_other_time)
        return self.sa_session.scalar(stmt)

    # ---- selection -----------------------------------------------------------------

    def _live_update_time(self) -> ColumnElement[Any]:
        # History.update_time is the latest history_audit entry; fall back to the
        # history row's own column if the audit table has none.
        return func.coalesce(History.update_time, History.__table__.c.update_time)

    def _eligibility_filters(self) -> list[Any]:
        """Conditions a history must meet to be handled at all: not exempt, not anyone's current history.

        Requires ``User`` joined on ``History.user_id``.
        """
        config = self.config
        current_history = (
            select(GalaxySession.current_history_id)
            .where(GalaxySession.user_id == History.user_id)
            .order_by(GalaxySession.update_time.desc(), GalaxySession.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        filters: list[Any] = [
            History.user_id.is_not(None),
            User.deleted.is_not(true()),
            User.purged.is_not(true()),
            History.archived.is_not(true()),
            func.coalesce(current_history, -1) != History.id,
        ]
        if config.exempt_published:
            filters.append(History.published.is_not(true()))
        if config.exempt_shared:
            filters.append(History.importable.is_not(true()))
            filters.append(~exists().where(HistoryUserShareAssociation.history_id == History.id))
        if config.exempt_group:
            filters.append(
                ~exists()
                .where(
                    UserGroupAssociation.user_id == History.user_id,
                    UserGroupAssociation.group_id == Group.id,
                    Group.name == config.exempt_group,
                    Group.deleted.is_not(true()),
                )
                .correlate(History)
            )
        if config.exempt_admins and self.app_config.admin_users_list:
            filters.append(User.email.not_in(self.app_config.admin_users_list))
        if config.min_size:
            filters.append(cast(Any, History.disk_size) >= config.min_size)
        return filters

    def _select_candidates(self, now: datetime, limit: int | None) -> list[int]:
        """Stale, eligible histories with no open record, oldest first."""
        live = self._live_update_time()
        open_record = exists().where(HistoryJanitor.history_id == History.id, HistoryJanitor.closed_at.is_(None))
        stmt = (
            select(History.id)
            .join(User, User.id == History.user_id)
            .where(
                History.deleted.is_not(true()),
                History.purged.is_not(true()),
                live < now - timedelta(days=self.config.stale_days),
                ~open_record,
                *self._eligibility_filters(),
            )
            .order_by(live.asc(), History.id.asc())
        )
        if limit:
            stmt = stmt.limit(limit)
        return list(self.sa_session.scalars(stmt))

    def _live_histories(self, history_ids: Iterable[int]) -> dict[int, LiveHistory]:
        ids = list(history_ids)
        live: dict[int, LiveHistory] = {}
        for chunk in _chunks(ids):
            rows = self.sa_session.execute(
                select(History.id, History.deleted, History.purged, self._live_update_time()).where(
                    History.id.in_(chunk)
                )
            )
            eligible = set(
                self.sa_session.scalars(
                    select(History.id)
                    .join(User, User.id == History.user_id)
                    .where(History.id.in_(chunk), *self._eligibility_filters())
                )
            )
            for history_id, deleted, purged, update_time in rows:
                live[history_id] = LiveHistory(bool(deleted), bool(purged), update_time, history_id in eligible)
        return live

    def _history_details(self, history_ids: list[int]) -> dict[int, tuple[str, datetime, int]]:
        details: dict[int, tuple[str, datetime, int]] = {}
        for chunk in _chunks(history_ids):
            rows = self.sa_session.execute(
                select(History.id, History.name, self._live_update_time(), cast(Any, History.disk_size)).where(
                    History.id.in_(chunk)
                )
            )
            for history_id, name, update_time, size in rows:
                details[history_id] = (name or "Unnamed history", update_time, int(size or 0))
        return details

    # ---- reconciling ---------------------------------------------------------------

    def _recheck_state(self, record: HistoryJanitor, live: LiveHistory | None) -> HistoryJanitorState | None:
        """The state a record should close in, or ``None`` if it still stands."""
        if live is None or live.purged:
            return HistoryJanitorState.closed_external
        if record.state == HistoryJanitorState.deleted:
            return None if live.deleted else HistoryJanitorState.restored
        if live.deleted:
            return HistoryJanitorState.closed_external
        if live.update_time is not None and live.update_time > record.history_update_time:
            return HistoryJanitorState.touched
        if not live.eligible:
            return HistoryJanitorState.touched
        return None

    def _recheck(
        self, records: list[HistoryJanitor], stats: RunStats, now: datetime, dry_run: bool
    ) -> list[HistoryJanitor]:
        """Close records whose history changed; return those that still stand."""
        live = self._live_histories(record.history_id for record in records)
        standing = []
        for record in records:
            new_state = self._recheck_state(record, live.get(record.history_id))
            if new_state is None:
                standing.append(record)
                continue
            stats.reconciled[new_state.value] += 1
            if not dry_run:
                self._close(record, new_state, now)
        return standing

    def _close(self, record: HistoryJanitor, state: HistoryJanitorState, now: datetime) -> None:
        record.state = state.value
        record.closed_at = now

    def _open_records(self, *conditions: Any) -> Iterator[list[HistoryJanitor]]:
        """Open records matching ``conditions``, in batches by id."""
        last_id = 0
        while True:
            batch = list(
                self.sa_session.scalars(
                    select(HistoryJanitor)
                    .where(HistoryJanitor.closed_at.is_(None), HistoryJanitor.id > last_id, *conditions)
                    .order_by(HistoryJanitor.id)
                    .limit(BATCH_SIZE)
                )
            )
            if not batch:
                return
            last_id = batch[-1].id
            yield batch

    # ---- sweep ---------------------------------------------------------------------

    def _sweep(self, run: HistoryJanitorRun, stats: RunStats, now: datetime, mode: JanitorMode) -> None:
        dry_run = mode == JanitorMode.dry_run
        session = self.sa_session
        enforce_since = self.enforce_since()

        # 1. Reconcile every open record.
        for batch in self._open_records():
            self._recheck(batch, stats, now, dry_run)
            if not dry_run:
                session.commit()

        # 2. Lapse records that don't belong to the current mode or enforce period.
        if not dry_run:
            self._lapse(stats, now, mode, enforce_since)

        budget = self.config.max_warnings_per_run or None
        if mode == JanitorMode.enforce and enforce_since is None:
            # Only a manual enforce sweep gets here: the period starts at the first scheduled one.
            stats.notes.append(
                "No warnings sent: the enforce period starts with the first scheduled enforce sweep."
            )
            budget = 0
        # 3. Re-send warnings whose email bounced.
        if mode == JanitorMode.enforce and self.config.skip_on_bounced_email and budget != 0:
            sent = self._rewarn(stats, now, budget)
            if budget is not None:
                budget -= sent
        # 4. Notice or warn newly stale histories.
        if budget != 0:
            self._notify_stale(stats, now, mode, budget)
        # 5. Prune closed records.
        if not dry_run:
            self._prune(stats, now, enforce_since)

    def _lapse(self, stats: RunStats, now: datetime, mode: JanitorMode, enforce_since: datetime | None) -> None:
        if mode == JanitorMode.enforce:
            conditions = [
                or_(
                    HistoryJanitor.state == HistoryJanitorState.notified,
                    and_(
                        HistoryJanitor.state.in_(WARNING_STATES),
                        HistoryJanitor.warned_at < (enforce_since or now),
                    ),
                )
            ]
        elif mode == JanitorMode.warn_only:
            conditions = [HistoryJanitor.state.in_(WARNING_STATES)]
        else:
            return
        for batch in self._open_records(*conditions):
            for record in batch:
                self._close(record, HistoryJanitorState.lapsed, now)
            stats.counts["lapsed"] += len(batch)
            self.sa_session.commit()

    def _rewarn(self, stats: RunStats, now: datetime, budget: int | None) -> int:
        """Send a fresh warning on each ``awaiting_rewarn`` record. Returns how many were sent."""
        sent = 0
        records: list[HistoryJanitor] = []
        for batch in self._open_records(HistoryJanitor.state == HistoryJanitorState.awaiting_rewarn):
            records.extend(batch)
        records.sort(key=lambda r: r.history_update_time)
        if budget is not None:
            records = records[:budget]
        by_user: dict[int, list[HistoryJanitor]] = defaultdict(list)
        for record in records:
            by_user[record.user_id].append(record)
        for user_id, user_records in by_user.items():
            for record in user_records:
                record.state = HistoryJanitorState.warned.value
                record.warned_at = now
                record.warning_dispatched_at = None
                record.reminded_at = None
                record.reminder_dispatched_at = None
                record.reminder_notification_id = None
                record.scheduled_deletion_at = None
            notification = self._send_message(user_id, "warning", user_records, now)
            for record in user_records:
                record.warning_notification_id = notification.id
            self.sa_session.commit()
            sent += len(user_records)
        stats.counts["rewarned"] += sent
        return sent

    def _notify_stale(self, stats: RunStats, now: datetime, mode: JanitorMode, budget: int | None) -> None:
        history_ids = self._select_candidates(now, budget)
        if not history_ids:
            return
        details = self._history_details(history_ids)
        owners = self._owners(history_ids)
        by_user: dict[int, list[int]] = defaultdict(list)
        for history_id in history_ids:
            by_user[owners[history_id]].append(history_id)

        if mode == JanitorMode.dry_run:
            stats.counts["would_warn_histories"] += len(history_ids)
            stats.counts["would_warn_users"] += len(by_user)
            stats.counts["would_warn_size"] += sum(details[h][2] for h in history_ids)
            for user_id, ids in list(by_user.items())[:REPORT_LIST_LIMIT]:
                stats.would_warn_users[user_id] = ids
            return

        kind: HistoryJanitorMessageKind = "notice" if mode == JanitorMode.warn_only else "warning"
        state = HistoryJanitorState.notified if kind == "notice" else HistoryJanitorState.warned
        for user_id, ids in by_user.items():
            records = [
                HistoryJanitor(
                    history_id=history_id,
                    user_id=user_id,
                    history_update_time=details[history_id][1],
                    state=state.value,
                    warned_at=now,
                )
                for history_id in ids
            ]
            self.sa_session.add_all(records)
            notification = self._send_message(user_id, kind, records, now, details=details)
            for record in records:
                record.warning_notification_id = notification.id
            self.sa_session.commit()
            stats.counts["notified" if kind == "notice" else "warned"] += len(records)
            stats.counts["users_messaged"] += 1

    def _owners(self, history_ids: list[int]) -> dict[int, int]:
        owners: dict[int, int] = {}
        for chunk in _chunks(history_ids):
            rows = self.sa_session.execute(select(History.id, History.user_id).where(History.id.in_(chunk)))
            owners.update({history_id: user_id for history_id, user_id in rows if user_id is not None})
        return owners

    def _prune(self, stats: RunStats, now: datetime, enforce_since: datetime | None) -> None:
        keep_days = self.config.closed_records_keep_days
        if keep_days is None:
            return
        cutoff = now - timedelta(days=keep_days)
        result = self.sa_session.execute(
            delete(HistoryJanitor).where(HistoryJanitor.closed_at.is_not(None), HistoryJanitor.closed_at < cutoff)
        )
        stats.counts["pruned_records"] += result.rowcount or 0  # type: ignore[attr-defined]
        run_filter = [HistoryJanitorRun.finished_at.is_not(None), HistoryJanitorRun.finished_at < cutoff]
        if enforce_since is not None:
            # Keep the run that starts the current enforce period.
            run_filter.append(HistoryJanitorRun.started_at != enforce_since)
        result = self.sa_session.execute(delete(HistoryJanitorRun).where(*run_filter))
        stats.counts["pruned_runs"] += result.rowcount or 0  # type: ignore[attr-defined]
        self.sa_session.commit()

    # ---- process -------------------------------------------------------------------

    def _process(self, stats: RunStats, now: datetime, mode: JanitorMode) -> None:
        dry_run = mode == JanitorMode.dry_run
        self._record_dispatches(stats, now, mode, dry_run)
        if mode == JanitorMode.warn_only:
            return
        enforce_since = self.enforce_since()
        if enforce_since is None:
            return
        self._remind(stats, now, enforce_since, dry_run)
        self._delete_due(stats, now, enforce_since, dry_run)
        if self.config.purge_days > 0:
            self._purge_due(stats, now, dry_run)

    def _record_dispatches(self, stats: RunStats, now: datetime, mode: JanitorMode, dry_run: bool) -> None:
        """Step 0: stamp dispatch times from ``Notification.dispatched`` and apply the bounce rules."""
        for which in ("warning", "reminder"):
            dispatched_col = getattr(HistoryJanitor, f"{which}_dispatched_at")
            notification_col = getattr(HistoryJanitor, f"{which}_notification_id")
            sent_col = HistoryJanitor.warned_at if which == "warning" else HistoryJanitor.reminded_at
            stmt = (
                select(HistoryJanitor, Notification.dispatched, UserNotificationAssociation.email_status)
                .outerjoin(Notification, Notification.id == notification_col)
                .outerjoin(
                    UserNotificationAssociation,
                    and_(
                        UserNotificationAssociation.notification_id == Notification.id,
                        UserNotificationAssociation.user_id == HistoryJanitor.user_id,
                    ),
                )
                .where(
                    HistoryJanitor.closed_at.is_(None),
                    HistoryJanitor.state.in_((HistoryJanitorState.notified, HistoryJanitorState.warned)),
                    dispatched_col.is_(None),
                    sent_col.is_not(None),
                )
                .order_by(HistoryJanitor.id)
            )
            undispatched_notifications: set[Any] = set()
            for record, dispatched, email_status in self.sa_session.execute(stmt):
                sent_at = record.warned_at if which == "warning" else record.reminded_at
                if not dispatched or email_status is None:
                    # Not sent yet, or the send is still in progress: wait for the next run.
                    if sent_at is not None and now - sent_at > UNDISPATCHED_ALERT_AFTER:
                        undispatched_notifications.add(getattr(record, f"{which}_notification_id") or record.id)
                    continue
                stats.counts["dispatches_recorded"] += 1
                failed = email_status in FAILED_EMAIL_STATUSES
                if failed:
                    stats.counts["email_failures"] += 1
                    stats.failing_user_ids.add(record.user_id)
                if dry_run:
                    continue
                setattr(record, f"{which}_dispatched_at", now)
                if failed:
                    record.email_failures += 1
                if record.state != HistoryJanitorState.warned:
                    continue
                if (
                    failed
                    and mode == JanitorMode.enforce
                    and self.config.skip_on_bounced_email
                ):
                    if record.email_failures <= self.config.bounced_email_retries:
                        record.state = HistoryJanitorState.awaiting_rewarn.value
                        record.warning_dispatched_at = None
                        record.reminded_at = None
                        record.reminder_dispatched_at = None
                        record.reminder_notification_id = None
                        record.scheduled_deletion_at = None
                        stats.counts["rewarn_queued"] += 1
                        continue
                    stats.proceeded_without_email.add(record.history_id)
                self._update_scheduled_deletion(record)
            stats.counts["undispatched_notifications"] += len(undispatched_notifications)
            if not dry_run:
                self.sa_session.commit()

    def _update_scheduled_deletion(self, record: HistoryJanitor) -> None:
        """Recompute the deletion date from the recorded dispatch times. It only ever moves later.

        The date is shown from the warning's dispatch on; with reminders on, deletion also
        waits for the reminder's dispatch (see ``_delete_due``).
        """
        if record.warning_dispatched_at is None:
            return
        scheduled = record.warning_dispatched_at + timedelta(days=self.config.grace_days)
        if self.config.reminder_days and record.reminder_dispatched_at is not None:
            scheduled = max(scheduled, record.reminder_dispatched_at + timedelta(days=self.config.reminder_days))
        if record.scheduled_deletion_at is None or scheduled > record.scheduled_deletion_at:
            record.scheduled_deletion_at = scheduled

    def _in_period(self, enforce_since: datetime) -> list[Any]:
        return [HistoryJanitor.state == HistoryJanitorState.warned, HistoryJanitor.warned_at >= enforce_since]

    def _remind(self, stats: RunStats, now: datetime, enforce_since: datetime, dry_run: bool) -> None:
        reminder_days = self.config.reminder_days
        if not reminder_days:
            return
        due_before = now - timedelta(days=self.config.grace_days - reminder_days)
        due: list[HistoryJanitor] = []
        for batch in self._open_records(
            *self._in_period(enforce_since),
            HistoryJanitor.warning_dispatched_at.is_not(None),
            HistoryJanitor.warning_dispatched_at <= due_before,
            HistoryJanitor.reminded_at.is_(None),
        ):
            due.extend(self._recheck(batch, stats, now, dry_run))
        if dry_run:
            stats.counts["would_remind"] += len(due)
            return
        self.sa_session.commit()
        by_user: dict[int, list[HistoryJanitor]] = defaultdict(list)
        for record in due:
            by_user[record.user_id].append(record)
        for user_id, records in by_user.items():
            for record in records:
                record.reminded_at = now
            notification = self._send_message(user_id, "reminder", records, now)
            for record in records:
                record.reminder_notification_id = notification.id
            self.sa_session.commit()
            stats.counts["reminded"] += len(records)

    def _deleted_in_last_day(self, now: datetime) -> int:
        return (
            self.sa_session.scalar(
                select(func.count(HistoryJanitor.id)).where(HistoryJanitor.deleted_at > now - timedelta(days=1))
            )
            or 0
        )

    def _delete_due(self, stats: RunStats, now: datetime, enforce_since: datetime, dry_run: bool) -> None:
        conditions = [
            *self._in_period(enforce_since),
            HistoryJanitor.scheduled_deletion_at.is_not(None),
            HistoryJanitor.scheduled_deletion_at <= now,
        ]
        if self.config.reminder_days:
            # Never delete before the reminder has been dispatched.
            conditions.append(HistoryJanitor.reminder_dispatched_at.is_not(None))
        cap = self.config.max_deletions_per_day
        allowed = max(cap - self._deleted_in_last_day(now), 0) if cap else None
        stmt = (
            select(HistoryJanitor)
            .where(HistoryJanitor.closed_at.is_(None), *conditions)
            .order_by(HistoryJanitor.scheduled_deletion_at, HistoryJanitor.id)
        )
        due = list(self.sa_session.scalars(stmt))
        if not due:
            return
        due = self._recheck(due, stats, now, dry_run)
        if allowed is not None and len(due) > allowed:
            stats.deletion_cap_reached = True
            stats.counts[DEFERRED_BY_CAP] += len(due) - allowed
            due = due[:allowed]
        if dry_run:
            stats.counts["would_delete"] += len(due)
            return
        self.sa_session.commit()
        by_user: dict[int, list[HistoryJanitor]] = defaultdict(list)
        for record in due:
            history = record.history
            try:
                size = int(history.disk_size or 0)
                self.history_manager.delete(history, flush=False)
                record.state = HistoryJanitorState.deleted.value
                record.deleted_at = now
                record.size_at_deletion = size
                if self.config.purge_days == 0:
                    # Nothing left for the janitor to do; purging is left to other cleanup.
                    record.closed_at = now
                self.sa_session.commit()
            except Exception:
                self.sa_session.rollback()
                log.exception("History Janitor could not delete history %s", record.history_id)
                self._mark_error(record.id, now)
                stats.counts["errors"] += 1
                continue
            stats.counts["deleted"] += 1
            stats.counts["deleted_size"] += size
            by_user[record.user_id].append(record)
        for user_id, records in by_user.items():
            try:
                self._send_message(user_id, "deleted", records, now)
                self.sa_session.commit()
            except Exception:
                self.sa_session.rollback()
                log.exception("History Janitor could not notify user %s of deleted histories", user_id)

    def _purge_due(self, stats: RunStats, now: datetime, dry_run: bool) -> None:
        cutoff = now - timedelta(days=self.config.purge_days)
        for batch in self._open_records(
            HistoryJanitor.state == HistoryJanitorState.deleted,
            HistoryJanitor.deleted_at <= cutoff,
        ):
            due = self._recheck(batch, stats, now, dry_run)
            if dry_run:
                stats.counts["would_purge"] += len(due)
                continue
            self.sa_session.commit()
            for record in due:
                try:
                    self.history_manager.purge(record.history, flush=False, allow_purge_by_system=True)
                    record.state = HistoryJanitorState.purged.value
                    record.purged_at = now
                    record.closed_at = now
                    self.sa_session.commit()
                    stats.counts["purged"] += 1
                except Exception:
                    self.sa_session.rollback()
                    log.exception("History Janitor could not purge history %s", record.history_id)
                    self._mark_error(record.id, now)
                    stats.counts["errors"] += 1

    def _mark_error(self, record_id: int, now: datetime) -> None:
        record = self.sa_session.get(HistoryJanitor, record_id)
        if record is not None:
            self._close(record, HistoryJanitorState.error, now)
            self.sa_session.commit()

    # ---- messages ------------------------------------------------------------------

    def _message_items(
        self,
        kind: HistoryJanitorMessageKind,
        records: list[HistoryJanitor],
        now: datetime,
        details: dict[int, tuple[str, datetime, int]] | None = None,
    ) -> list[HistoryJanitorHistoryItem]:
        details = details or self._history_details([r.history_id for r in records])
        items = []
        for record in records:
            name, update_time, size = details[record.history_id]
            if kind == "deleted" and record.size_at_deletion is not None:
                size = record.size_at_deletion
            items.append(
                HistoryJanitorHistoryItem(
                    id=self.security.encode_id(record.history_id),
                    name=name,
                    update_time=record.history_update_time or update_time,
                    size=size,
                    scheduled_date=self._scheduled_date(kind, record, now),
                )
            )
        return items

    def _scheduled_date(self, kind: HistoryJanitorMessageKind, record: HistoryJanitor, now: datetime) -> datetime | None:
        config = self.config
        if kind == "warning":
            return now + timedelta(days=config.grace_days)
        if kind == "reminder":
            earliest = now + timedelta(days=config.reminder_days)
            return max(record.scheduled_deletion_at or earliest, earliest)
        if kind == "deleted":
            if config.purge_days and record.deleted_at is not None:
                return record.deleted_at + timedelta(days=config.purge_days)
        return None

    def _expiration(self, kind: HistoryJanitorMessageKind, now: datetime) -> datetime:
        config = self.config
        if kind == "notice":
            return now + NOTICE_EXPIRES_AFTER
        if kind == "deleted":
            return now + timedelta(days=config.purge_days) + WARNING_EXPIRY_MARGIN
        return now + timedelta(days=config.grace_days) + WARNING_EXPIRY_MARGIN

    def _send_message(
        self,
        user_id: int,
        kind: HistoryJanitorMessageKind,
        records: list[HistoryJanitor],
        now: datetime,
        details: dict[int, tuple[str, datetime, int]] | None = None,
    ) -> Notification:
        content = HistoryJanitorNotificationContent(
            kind=kind,
            stale_days=self.config.stale_days,
            histories=self._message_items(kind, records, now, details),
            notice_message=self.config.notice_message,
            help_url=self.config.help_url,
        )
        return self._notify(user_id, content, now, self._expiration(kind, now))

    def _notify(
        self,
        user_id: int,
        content: HistoryJanitorNotificationContent,
        now: datetime,
        expiration_time: datetime,
        dispatch_now: bool = False,
    ) -> Notification:
        request = NotificationCreateRequest(
            recipients=NotificationRecipients.model_construct(user_ids=[user_id], group_ids=[], role_ids=[]),
            notification=InternalNotificationCreateData(
                source=NOTIFICATION_SOURCE,
                category=PersonalNotificationCategory.history_janitor,
                variant=NotificationVariant.urgent,
                publication_time=now,
                expiration_time=expiration_time,
                content=content,
            ),
            galaxy_url=self.app_config.galaxy_infrastructure_url,
            dispatch_now=dispatch_now,
        )
        notification, _ = self.notification_manager.send_notification_to_recipients(request)
        assert notification is not None
        return notification

    def send_test_notification(self, user: User, kind: HistoryJanitorMessageKind) -> Notification:
        """Send the calling admin a sample message of ``kind``, listing made-up example histories.

        The examples are stale, with realistic sizes, so the sample reads like a real message.
        Their links lead nowhere.
        """
        now = util_now()
        scheduled = {
            "notice": None,
            "warning": now + timedelta(days=self.config.grace_days),
            "reminder": now + timedelta(days=self.config.reminder_days),
            "deleted": now + timedelta(days=self.config.purge_days) if self.config.purge_days else None,
        }[kind]
        items = [
            HistoryJanitorHistoryItem(
                id=self.security.encode_id(example_id),
                name=name,
                update_time=now - timedelta(days=self.config.stale_days + days_past_stale),
                size=size,
                scheduled_date=scheduled,
            )
            for example_id, name, days_past_stale, size in SAMPLE_HISTORIES
        ]
        content = HistoryJanitorNotificationContent(
            kind=kind,
            stale_days=self.config.stale_days,
            histories=items,
            notice_message=self.config.notice_message,
            help_url=self.config.help_url,
        )
        # A short expiry, so the sample doesn't linger in the admin's notifications.
        return self._notify(user.id, content, now, now + timedelta(days=1), dispatch_now=True)

    # ---- reporting -----------------------------------------------------------------

    def report_recipients(self) -> list[str]:
        if self.config.report_emails:
            return list(self.config.report_emails)
        error_email_to = self.app_config.error_email_to
        return [error_email_to] if error_email_to else []

    def build_report(self, run: HistoryJanitorRun) -> str:
        """A plain-text report covering ``run`` and the process runs since the previous sweep."""
        R = HistoryJanitorRun
        previous_sweep_start = self.sa_session.scalar(
            select(func.max(R.started_at)).where(R.kind == SWEEP, R.id != run.id, R.started_at <= run.started_at)
        )
        process_stmt = select(R).where(R.kind == PROCESS, R.started_at <= run.started_at)
        if previous_sweep_start is not None:
            process_stmt = process_stmt.where(R.started_at > previous_sweep_start)
        process_runs = list(self.sa_session.scalars(process_stmt.order_by(R.started_at)))

        totals: dict[str, int] = defaultdict(int)
        reconciled: dict[str, int] = defaultdict(int)
        failing: set[int] = set()
        proceeded: set[int] = set()
        cap_reached = False
        errors = []
        notes: list[str] = []
        for r in [*process_runs, run]:
            stats = r.stats or {}
            for key, value in (stats.get("counts") or {}).items():
                totals[key] += value
            if r.kind == PROCESS:
                # Deferred histories are deferred again at every run until the cap allows them, so
                # summing would count them repeatedly: report the backlog left by the latest run.
                totals[DEFERRED_BY_CAP] = (stats.get("counts") or {}).get(DEFERRED_BY_CAP, 0)
            for key, value in (stats.get("reconciled") or {}).items():
                reconciled[key] += value
            failing.update(stats.get("failing_user_ids") or [])
            proceeded.update(stats.get("proceeded_without_email") or [])
            cap_reached = cap_reached or bool(stats.get("deletion_cap_reached"))
            notes.extend(stats.get("notes") or [])
            if r.error:
                errors.append(f"{r.kind} run {r.id} at {r.started_at:%Y-%m-%d %H:%M} UTC: {r.error}")

        lines = [
            f"History Janitor report for {self._site_name()}",
            f"Sweep {run.id} in {run.mode} mode, started {run.started_at:%Y-%m-%d %H:%M} UTC"
            + (" (manual run)" if run.manual else ""),
            f"Covers {len(process_runs)} recorded hourly process run(s) since "
            + (f"{previous_sweep_start:%Y-%m-%d %H:%M} UTC" if previous_sweep_start else "the first run"),
            "",
        ]
        labels = [
            ("notified", "Histories sent a stale-history notice"),
            ("warned", "Histories warned"),
            ("rewarned", "Warnings re-sent after a bounced email"),
            ("users_messaged", "Users messaged"),
            ("reminded", "Histories reminded"),
            ("deleted", "Histories deleted"),
            ("purged", "Histories purged"),
            ("lapsed", "Notices or warnings lapsed (mode or enforce period changed)"),
            ("would_warn_histories", "Dry run: histories that would be notified or warned"),
            ("would_warn_users", "Dry run: users who would be messaged"),
            ("would_remind", "Dry run: histories that would be reminded"),
            ("would_delete", "Dry run: histories that would be deleted"),
            ("would_purge", "Dry run: histories that would be purged"),
            ("email_failures", "Emails that failed or were skipped"),
            ("rewarn_queued", "Histories queued for a fresh warning after a bounced email"),
            ("undispatched_notifications", "Notifications undispatched after 24 hours"),
            (DEFERRED_BY_CAP, "History deletions held back by max_deletions_per_day"),
            ("pruned_records", "Closed records pruned"),
            ("pruned_runs", "Run records pruned"),
            ("errors", "Errors"),
        ]
        for key, label in labels:
            if totals.get(key):
                lines.append(f"{label}: {totals[key]}")
        if totals.get("deleted_size"):
            lines.append(f"Space in deleted histories: {util.nice_size(totals['deleted_size'])}")
        if totals.get("would_warn_size"):
            lines.append(f"Dry run: size of histories that would be notified or warned: {util.nice_size(totals['would_warn_size'])}")
        if reconciled:
            closed = ", ".join(f"{state}: {count}" for state, count in sorted(reconciled.items()))
            lines.append(f"Records closed on re-check: {closed}")
        if cap_reached:
            lines.append("The daily deletion cap (max_deletions_per_day) was reached.")
        if totals.get("undispatched_notifications"):
            lines.append(
                "Some janitor notifications have not been dispatched for over 24 hours. Check that Celery beat "
                "and the notification dispatcher are running; nothing is deleted until its messages are dispatched."
            )
        lines.extend(notes)
        if failing:
            lines += ["", "Users whose janitor emails failed:"]
            lines += [f"- {email}" for email in self._user_emails(sorted(failing)[:REPORT_LIST_LIMIT])]
        if proceeded:
            lines += [
                "",
                f"Histories that went ahead without email after their retries ran out: {len(proceeded)}",
            ]
            listed = sorted(proceeded)[:REPORT_LIST_LIMIT]
            owners = self._owners(listed)
            details = self._history_details(listed)
            owner_ids = sorted(set(owners.values()))
            emails = dict(zip(owner_ids, self._user_emails(owner_ids)))
            for history_id in listed:
                name = details[history_id][0] if history_id in details else "Unknown history"
                lines.append(f"- {name} (id {history_id}), owner {emails.get(owners.get(history_id), 'unknown')}")
        would_warn = (run.stats or {}).get("would_warn_users") or {}
        if would_warn:
            lines += ["", "Dry run: users who would be messaged (first entries):"]
            emails = dict(zip([int(u) for u in would_warn], self._user_emails([int(u) for u in would_warn])))
            details = self._history_details([h for ids in would_warn.values() for h in ids])
            for user_id, history_ids in would_warn.items():
                size = sum(details[h][2] for h in history_ids if h in details)
                lines.append(f"- {emails.get(int(user_id))}: {len(history_ids)} histories, {util.nice_size(size)}")
        if errors:
            lines += ["", "Errors:", *errors]
        if len(lines) <= 4:
            lines.append("Nothing to report.")
        return "\n".join(lines) + "\n"

    def _site_name(self) -> str:
        """The site's host name from galaxy_infrastructure_url, for the report."""
        url = self.app_config.galaxy_infrastructure_url
        return (urlparse(url).hostname if url else None) or "Galaxy"

    def _user_emails(self, user_ids: list[int]) -> list[str]:
        rows = self.sa_session.execute(select(User.id, User.email).where(User.id.in_(user_ids)))
        emails: dict[int, str] = {user_id: email for user_id, email in rows}
        return [emails.get(user_id, f"user {user_id}") for user_id in user_ids]

    def send_report(self, run: HistoryJanitorRun) -> None:
        body = self.build_report(run)
        log.info("History Janitor report:\n%s", body)
        recipients = self.report_recipients()
        if not recipients:
            log.warning(
                "History Janitor report not emailed: neither janitor.report_emails nor error_email_to is set"
            )
            return
        subject = f"[Galaxy] History Janitor report ({run.mode})"
        for recipient in recipients:
            util.send_mail(self.app_config.email_from, recipient, subject, body, self.app_config)

    # ---- status --------------------------------------------------------------------

    def last_run(self, kind: str) -> HistoryJanitorRun | None:
        return self.sa_session.scalars(
            select(HistoryJanitorRun)
            .where(HistoryJanitorRun.kind == kind)
            .order_by(HistoryJanitorRun.started_at.desc(), HistoryJanitorRun.id.desc())
            .limit(1)
        ).first()

    def runs(self, kind: str | None, offset: int, limit: int) -> tuple[list[HistoryJanitorRun], int]:
        stmt = select(HistoryJanitorRun)
        count_stmt = select(func.count(HistoryJanitorRun.id))
        if kind:
            stmt = stmt.where(HistoryJanitorRun.kind == kind)
            count_stmt = count_stmt.where(HistoryJanitorRun.kind == kind)
        stmt = stmt.order_by(HistoryJanitorRun.started_at.desc(), HistoryJanitorRun.id.desc()).offset(offset).limit(limit)
        return list(self.sa_session.scalars(stmt)), self.sa_session.scalar(count_stmt) or 0

    def open_record_counts(self) -> dict[str, int]:
        rows = self.sa_session.execute(
            select(HistoryJanitor.state, func.count(HistoryJanitor.id))
            .where(HistoryJanitor.closed_at.is_(None))
            .group_by(HistoryJanitor.state)
        )
        return {state: count for state, count in rows}

    # ---- users ---------------------------------------------------------------------

    def scheduled_deletion_time(self, history: History) -> datetime | None:
        """The deletion date shown to the owner, or ``None``.

        Set only for ``warned`` records in the current enforce period, so ``warn_only``
        notices never show a date.
        """
        if not self.enabled or self.config.mode != JanitorMode.enforce:
            return None
        record = self.sa_session.scalars(
            select(HistoryJanitor).where(
                HistoryJanitor.history_id == history.id,
                HistoryJanitor.closed_at.is_(None),
                HistoryJanitor.state == HistoryJanitorState.warned,
            )
        ).first()
        if record is None:
            return None
        enforce_since = self.enforce_since()
        if enforce_since is None or record.warned_at < enforce_since:
            return None
        if record.scheduled_deletion_at is not None:
            return record.scheduled_deletion_at
        # Not dispatched yet: the earliest possible date.
        return record.warned_at + timedelta(days=self.config.grace_days)

    def keep(self, history: History, now: datetime | None = None) -> None:
        """Record an update to ``history`` and close its open notice or warning as ``touched``.

        Updating the history row fires the history_audit trigger, which moves the
        history's ``update_time`` on, exactly as any other change would. Closing the
        record straight away removes the deletion banner without waiting for a sweep.
        """
        now = now or util_now()
        history._update_time = now
        for record in self.sa_session.scalars(
            select(HistoryJanitor).where(
                HistoryJanitor.history_id == history.id,
                HistoryJanitor.closed_at.is_(None),
                HistoryJanitor.state != HistoryJanitorState.deleted,
            )
        ):
            self._close(record, HistoryJanitorState.touched, now)
        self.sa_session.commit()


def _chunks(items: list[int], size: int = BATCH_SIZE) -> Iterator[list[int]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


__all__ = (
    "HistoryJanitorManager",
    "JanitorLockedError",
)
