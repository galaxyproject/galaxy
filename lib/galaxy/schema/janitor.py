"""API models for History Janitor."""

from datetime import datetime
from typing import (
    Any,
    Literal,
)

from pydantic import Field

from galaxy.schema.fields import EncodedDatabaseIdField
from galaxy.schema.schema import Model

JanitorTaskKind = Literal["sweep", "process"]
JanitorModeLiteral = Literal["dry_run", "warn_only", "enforce"]
JanitorMessageKindLiteral = Literal["notice", "warning", "reminder", "deleted"]


class JanitorRunResponse(Model):
    id: EncodedDatabaseIdField = Field(..., title="ID", description="The encoded run ID.")
    kind: JanitorTaskKind = Field(..., title="Kind", description="Which task ran.")
    mode: JanitorModeLiteral = Field(..., title="Mode", description="The mode the task ran in.")
    started_at: datetime = Field(..., title="Started at")
    finished_at: datetime | None = Field(None, title="Finished at")
    manual: bool = Field(..., title="Manual", description="Whether an admin triggered this run.")
    stats: dict[str, Any] | None = Field(None, title="Stats", description="What the run did.")
    error: str | None = Field(None, title="Error")


class JanitorRunListResponse(Model):
    total: int = Field(..., title="Total", description="Total runs matching the filter.")
    runs: list[JanitorRunResponse]


class JanitorStatusResponse(Model):
    enabled: bool = Field(..., title="Enabled", description="Whether History Janitor is running.")
    disabled_reason: str | None = Field(
        None, title="Disabled reason", description="Why the janitor was switched off at startup, if it was."
    )
    config: dict[str, Any] = Field(..., title="Config", description="The effective janitor settings.")
    enforce_since: datetime | None = Field(
        None,
        title="Enforce since",
        description="Start of the current unbroken run of scheduled enforce sweeps, if any.",
    )
    next_sweep: datetime | None = Field(None, title="Next sweep", description="When the next scheduled sweep is due.")
    last_sweep: JanitorRunResponse | None = None
    last_process: JanitorRunResponse | None = None
    open_records: dict[str, int] = Field(
        default_factory=dict, title="Open records", description="Open janitor records by state."
    )


class JanitorTestNotificationResponse(Model):
    notification_id: EncodedDatabaseIdField = Field(..., title="Notification ID")
