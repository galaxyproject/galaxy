"""History Janitor admin API, and the owner's "Keep this history" action."""

import logging
from datetime import (
    datetime,
    timedelta,
    timezone,
)

from fastapi import (
    Query,
    Response,
    status,
)

from galaxy.celery.helpers import async_task_summary
from galaxy.config.janitor import JanitorMode
from galaxy.exceptions import RequestParameterInvalidException
from galaxy.managers.context import ProvidesUserContext
from galaxy.managers.histories import HistoryManager
from galaxy.managers.janitor import (
    HistoryJanitorManager,
    PROCESS,
    SWEEP,
)
from galaxy.model import HistoryJanitorRun
from galaxy.schema.janitor import (
    JanitorMessageKindLiteral,
    JanitorModeLiteral,
    JanitorRunListResponse,
    JanitorRunResponse,
    JanitorStatusResponse,
    JanitorTaskKind,
    JanitorTestNotificationResponse,
)
from galaxy.schema.schema import AsyncTaskResultSummary
from galaxy.webapps.galaxy.api import (
    depends,
    DependsOnTrans,
    Router,
)
from galaxy.webapps.galaxy.api.common import HistoryIDPathParam

log = logging.getLogger(__name__)

router = Router(tags=["janitor"])


def _run_response(run: HistoryJanitorRun | None) -> JanitorRunResponse | None:
    if run is None:
        return None
    return JanitorRunResponse(
        id=run.id,
        kind=run.kind,
        mode=run.mode,
        started_at=run.started_at,
        finished_at=run.finished_at,
        manual=run.manual,
        stats=run.stats,
        error=run.error,
    )


def _real_user_id(trans: ProvidesUserContext) -> int | None:
    """The calling admin's user id, or ``None`` for the bootstrap admin key, which has no user row."""
    user = trans.user
    if user is None or getattr(user, "bootstrap_admin_user", False):
        return None
    user_id: int = user.id
    return user_id


def _next_sweep(manager: HistoryJanitorManager) -> datetime | None:
    if not manager.enabled:
        return None
    from celery.schedules import crontab

    parsed = manager.config.crontab()
    utc_schedule = crontab(
        minute=parsed._orig_minute,
        hour=parsed._orig_hour,
        day_of_week=parsed._orig_day_of_week,
        day_of_month=parsed._orig_day_of_month,
        month_of_year=parsed._orig_month_of_year,
        nowfun=lambda: datetime.now(timezone.utc),
    )
    now = datetime.now(timezone.utc)
    next_run: datetime = now + utc_schedule.remaining_estimate(now) + timedelta(seconds=30)
    return next_run.replace(second=0, microsecond=0, tzinfo=None)


@router.cbv
class FastAPIJanitor:
    manager: HistoryJanitorManager = depends(HistoryJanitorManager)
    history_manager: HistoryManager = depends(HistoryManager)

    @router.get(
        "/api/janitor/status",
        summary="History Janitor's effective config, or why it is off, and its latest runs.",
        require_admin=True,
    )
    def get_status(self) -> JanitorStatusResponse:
        manager = self.manager
        return JanitorStatusResponse(
            enabled=manager.enabled,
            disabled_reason=getattr(manager.app_config, "janitor_disabled_reason", None),
            config=manager.config.model_dump(mode="json"),
            enforce_since=manager.enforce_since(),
            next_sweep=_next_sweep(manager),
            last_sweep=_run_response(manager.last_run(SWEEP)),
            last_process=_run_response(manager.last_run(PROCESS)),
            open_records=manager.open_record_counts(),
        )

    @router.get(
        "/api/janitor/runs",
        summary="History Janitor run history, newest first.",
        require_admin=True,
    )
    def list_runs(
        self,
        kind: JanitorTaskKind | None = Query(None, description="Only runs of this task."),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=500),
    ) -> JanitorRunListResponse:
        runs, total = self.manager.runs(kind, offset, limit)
        return JanitorRunListResponse(total=total, runs=[_run_response(run) for run in runs])

    @router.post(
        "/api/janitor/run",
        summary="Queue a History Janitor task to run now.",
        require_admin=True,
    )
    def run_task(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        task: JanitorTaskKind = Query(..., description="Which task to run."),
        mode: JanitorModeLiteral | None = Query(
            None, description="Mode to run in: the configured mode or a weaker one. Defaults to the configured mode."
        ),
    ) -> AsyncTaskResultSummary:
        """Runs take the same lock as scheduled runs. Manual runs never start or break an enforce period."""
        self.manager.ensure_enabled()
        effective = self.manager.effective_mode(JanitorMode(mode) if mode else None)
        from galaxy.celery.tasks import (
            janitor_process,
            janitor_sweep,
        )

        celery_task = janitor_sweep if task == SWEEP else janitor_process
        result = celery_task.delay(mode=effective.value, manual=True, triggered_by=_real_user_id(trans))
        return async_task_summary(result)

    @router.post(
        "/api/janitor/test_notification",
        summary="Send yourself a sample History Janitor message.",
        require_admin=True,
    )
    def test_notification(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        kind: JanitorMessageKindLiteral = Query(..., description="Which message to send."),
    ) -> JanitorTestNotificationResponse:
        self.manager.ensure_enabled()
        if _real_user_id(trans) is None:
            raise RequestParameterInvalidException(
                "Sample messages are sent to the calling admin; use a real admin account, not the bootstrap admin key."
            )
        assert trans.user is not None
        notification = self.manager.send_test_notification(trans.user, kind)
        return JanitorTestNotificationResponse(notification_id=notification.id)

    @router.put(
        "/api/histories/{history_id}/keep",
        summary="Keep this history: record an update so that History Janitor does not delete it.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def keep(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> Response:
        """Counts as an update to the history, so any pending deletion warning is cancelled."""
        history = self.history_manager.get_owned(history_id, trans.user)
        self.history_manager.error_unless_mutable(history)
        self.manager.keep(history)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
