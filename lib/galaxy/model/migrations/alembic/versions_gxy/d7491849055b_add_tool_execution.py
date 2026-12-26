"""add tool_execution table and job.tool_execution_id

Revision ID: d7491849055b
Revises: ee1d1a3bdc65
Create Date: 2026-12-21 12:00:00.000000

"""

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import (
    Connection,
    Row,
)

from galaxy.model.custom_types import JSONType
from galaxy.model.database_object_names import (
    build_foreign_key_name,
    build_index_name,
)
from galaxy.model.migrations.util import (
    add_column,
    create_foreign_key,
    create_index,
    create_table,
    drop_column,
    drop_index,
    drop_table,
    transaction,
)

# revision identifiers, used by Alembic.
revision = "d7491849055b"
down_revision = "ee1d1a3bdc65"
branch_labels = None
depends_on = None

table_name = "tool_execution"
job_table_name = "job"
job_column_name = "tool_execution_id"
job_index_name = build_index_name(job_table_name, job_column_name)
job_foreign_key_name = build_foreign_key_name(job_table_name, job_column_name)
batch_size = 1000

tool_request_table = sa.table(
    "tool_request",
    sa.column("id", sa.Integer),
    sa.column("tool_source_id", sa.Integer),
    sa.column("history_id", sa.Integer),
    sa.column("request", JSONType),
    sa.column("state", sa.String),
    sa.column("request_state", sa.String),
)
job_table = sa.table(
    job_table_name,
    sa.column("id", sa.Integer),
    sa.column("tool_request_id", sa.Integer),
    sa.column("tool_state", sa.JSON().with_variant(JSONB, "postgresql")),
    sa.column("create_time", sa.DateTime),
    sa.column(job_column_name, sa.Integer),
)
icj_job_table = sa.table(
    "implicit_collection_jobs_job_association",
    sa.column("job_id", sa.Integer),
    sa.column("implicit_collection_jobs_id", sa.Integer),
)
invocation_step_table = sa.table(
    "workflow_invocation_step",
    sa.column("id", sa.Integer),
    sa.column("job_id", sa.Integer),
    sa.column("implicit_collection_jobs_id", sa.Integer),
)
tool_execution_table = sa.Table(
    table_name,
    sa.MetaData(),
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("create_time", sa.DateTime),
    sa.Column("update_time", sa.DateTime),
    sa.Column("tool_source_id", sa.Integer),
    sa.Column("history_id", sa.Integer),
    sa.Column("tool_request_id", sa.Integer),
    sa.Column("workflow_invocation_step_id", sa.Integer),
    sa.Column("tool_state", sa.JSON().with_variant(JSONB, "postgresql")),
    sa.Column("tool_state_validated", sa.Boolean),
)
job_link_table = sa.Table(
    "tool_execution_backfill_job",
    sa.MetaData(),
    sa.Column("job_id", sa.Integer, primary_key=True),
    sa.Column("execution_id", sa.Integer, nullable=False),
    prefixes=["TEMPORARY"],
)


def upgrade() -> None:
    with transaction():
        create_table(
            table_name,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("create_time", sa.DateTime),
            sa.Column("update_time", sa.DateTime),
            sa.Column("tool_source_id", sa.Integer, sa.ForeignKey("tool_source.id"), index=True, nullable=False),
            sa.Column("history_id", sa.Integer, sa.ForeignKey("history.id"), index=True, nullable=False),
            sa.Column("tool_request_id", sa.Integer, sa.ForeignKey("tool_request.id"), index=True),
            sa.Column(
                "workflow_invocation_step_id",
                sa.Integer,
                sa.ForeignKey("workflow_invocation_step.id"),
                index=True,
                unique=True,
            ),
            sa.Column("tool_state", sa.JSON().with_variant(JSONB, "postgresql")),
            sa.Column("tool_state_validated", sa.Boolean, nullable=False, default=False),
        )
        add_column(job_table_name, sa.Column(job_column_name, sa.Integer, default=None))
        create_foreign_key(job_foreign_key_name, job_table_name, table_name, [job_column_name], ["id"])
        create_index(job_index_name, job_table_name, [job_column_name])
        _backfill()


def downgrade() -> None:
    with transaction():
        drop_index(job_index_name, job_table_name)
        drop_column(job_table_name, job_column_name)
        drop_table(table_name)


def _backfill() -> None:
    connection = op.get_bind()
    job_link_table.create(connection)
    last_id = 0
    has_more = True
    while has_more:
        tool_requests = connection.execute(
            sa.select(tool_request_table)
            .where(tool_request_table.c.id > last_id)
            .order_by(tool_request_table.c.id)
            .limit(batch_size)
        ).all()
        if tool_requests:
            _backfill_batch(connection, tool_requests)
            last_id = tool_requests[-1].id
        has_more = len(tool_requests) == batch_size
    job_link_table.drop(connection)


def _backfill_batch(connection: Connection, tool_requests: Sequence[Row[Any]]) -> None:
    in_batch = job_table.c.tool_request_id.between(tool_requests[0].id, tool_requests[-1].id)
    jobs_by_request: dict[int, list[Row[Any]]] = {}
    for job in connection.execute(
        sa.select(job_table.c.id, job_table.c.tool_request_id, job_table.c.tool_state, job_table.c.create_time)
        .where(in_batch)
        .order_by(job_table.c.id)
    ):
        jobs_by_request.setdefault(job.tool_request_id, []).append(job)
    minted_ids = [tool_request.id for tool_request in tool_requests if tool_request.state is None]
    invocation_steps = _invocation_steps(connection, minted_ids)
    executions = _existing_executions(connection, set(invocation_steps.values()))
    pending: list[tuple[dict[str, Any], list[int]]] = []
    pending_by_step: dict[int, int] = {}
    links: list[dict[str, int]] = []
    for tool_request in tool_requests:
        jobs = jobs_by_request.get(tool_request.id, [])
        if jobs:
            request = tool_request.request if isinstance(tool_request.request, dict) else None
            if tool_request.state is None:
                invocation_step_id = invocation_steps.get(tool_request.id)
                job_ids = [job.id for job in jobs]
                if invocation_step_id in executions:
                    links.extend(
                        {"job_id": job_id, "execution_id": executions[invocation_step_id]} for job_id in job_ids
                    )
                elif invocation_step_id in pending_by_step:
                    pending[pending_by_step[invocation_step_id]][1].extend(job_ids)
                else:
                    if invocation_step_id is not None:
                        pending_by_step[invocation_step_id] = len(pending)
                    execution = _execution(
                        tool_request, None, invocation_step_id, request, tool_request.request_state == "validated", jobs
                    )
                    pending.append((execution, job_ids))
            else:
                grouped_jobs: dict[str, tuple[Any, list[Row[Any]]]] = {}
                for job in jobs:
                    step_state = request if job.tool_state is None else _effective_step_state(request, job.tool_state)
                    key = json.dumps(step_state, sort_keys=True)
                    grouped_jobs.setdefault(key, (step_state, []))[1].append(job)
                for step_state, step_jobs in grouped_jobs.values():
                    execution = _execution(
                        tool_request, tool_request.id, None, step_state, step_state is not None, step_jobs
                    )
                    pending.append((execution, [job.id for job in step_jobs]))
    if pending:
        execution_ids = connection.execute(
            sa.insert(tool_execution_table).returning(tool_execution_table.c.id, sort_by_parameter_order=True),
            [execution for execution, _ in pending],
        ).scalars()
        for execution_id, (_, job_ids) in zip(execution_ids, pending):
            links.extend({"job_id": job_id, "execution_id": execution_id} for job_id in job_ids)
    if links:
        connection.execute(sa.insert(job_link_table), links)
        connection.execute(
            sa.update(job_table)
            .where(in_batch)
            .values(
                tool_execution_id=sa.select(job_link_table.c.execution_id)
                .where(job_link_table.c.job_id == job_table.c.id)
                .scalar_subquery()
            )
        )
        connection.execute(sa.delete(job_link_table))


def _invocation_steps(connection: Connection, tool_request_ids: list[int]) -> dict[int, int]:
    invocation_steps: dict[int, int] = {}
    if tool_request_ids:
        minted = job_table.c.tool_request_id.in_(tool_request_ids)
        for statement in _invocation_step_statements(minted):
            for tool_request_id, invocation_step_id in connection.execute(statement):
                invocation_steps[tool_request_id] = min(
                    invocation_step_id, invocation_steps.get(tool_request_id, invocation_step_id)
                )
    return invocation_steps


def _invocation_step_statements(minted: Any) -> tuple[Any, Any]:
    by_job = (
        sa.select(job_table.c.tool_request_id, invocation_step_table.c.id)
        .join(job_table, job_table.c.id == invocation_step_table.c.job_id)
        .where(minted)
    )
    by_collection_jobs = (
        sa.select(job_table.c.tool_request_id, invocation_step_table.c.id)
        .join(
            icj_job_table,
            icj_job_table.c.implicit_collection_jobs_id == invocation_step_table.c.implicit_collection_jobs_id,
        )
        .join(job_table, job_table.c.id == icj_job_table.c.job_id)
        .where(minted)
    )
    return by_job, by_collection_jobs


def _existing_executions(connection: Connection, invocation_step_ids: set[int]) -> dict[int, int]:
    executions: dict[int, int] = {}
    if invocation_step_ids:
        executions = {
            row.workflow_invocation_step_id: row.id
            for row in connection.execute(
                sa.select(tool_execution_table.c.id, tool_execution_table.c.workflow_invocation_step_id).where(
                    tool_execution_table.c.workflow_invocation_step_id.in_(sorted(invocation_step_ids))
                )
            )
        }
    return executions


def _execution(
    tool_request: Row[Any],
    tool_request_id: int | None,
    invocation_step_id: int | None,
    tool_state: Any,
    validated: bool,
    jobs: list[Row[Any]],
) -> dict[str, Any]:
    create_times = [job.create_time for job in jobs if job.create_time is not None]
    create_time = min(create_times) if create_times else None
    return {
        "create_time": create_time,
        "update_time": create_time,
        "tool_source_id": tool_request.tool_source_id,
        "history_id": tool_request.history_id,
        "tool_request_id": tool_request_id,
        "workflow_invocation_step_id": invocation_step_id,
        "tool_state": tool_state,
        "tool_state_validated": bool(validated),
    }


def _is_collection_batch(batch: dict[str, Any]) -> bool:
    return any(isinstance(value, dict) and value.get("src") in ("hdca", "dce") for value in batch.get("values", []))


def _batches(state: Any) -> list[dict[str, Any]]:
    if isinstance(state, dict) and state.get("__class__") == "Batch":
        return [state]
    if isinstance(state, dict):
        return [batch for value in state.values() for batch in _batches(value)]
    if isinstance(state, list):
        return [batch for value in state for batch in _batches(value)]
    return []


def _effective_step_state(request_state: Any, job_state: Any) -> Any:
    mapped_linked = any(
        _is_collection_batch(batch) and batch.get("linked", True) is not False for batch in _batches(request_state)
    )

    def step_state(request_value: Any, job_value: Any) -> Any:
        if isinstance(request_value, dict) and request_value.get("src") == "url" and isinstance(job_value, dict):
            return job_value
        if isinstance(request_value, dict) and request_value.get("__class__") == "Batch":
            linked = request_value.get("linked", True) is not False
            keep = _is_collection_batch(request_value) or (mapped_linked and linked)
            return request_value if keep else job_value
        if isinstance(request_value, dict):
            job_dict = job_value if isinstance(job_value, dict) else {}
            return {key: step_state(value, job_dict.get(key)) for key, value in request_value.items()}
        if isinstance(request_value, list):
            job_list = job_value if isinstance(job_value, list) else []
            return [
                step_state(value, job_list[index] if index < len(job_list) else None)
                for index, value in enumerate(request_value)
            ]
        return request_value

    return step_state(request_state, job_state)
