"""
Manager for workflow invocation completion detection and recording.

This module provides the WorkflowCompletionManager class which handles:
- Checking if workflow invocations have completed
- Recording completion details in the database
- Polling for invocations that need completion checks
"""

import logging
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm.scoping import scoped_session

from galaxy.model import (
    Job,
    WorkflowInvocation,
    WorkflowInvocationCompletion,
    WorkflowInvocationCompletionWatch,
    WorkflowInvocationToSubworkflowInvocationAssociation,
)
from galaxy.schema.states import InvocationState
from galaxy.structured_app import MinimalManagerApp
from galaxy.workflow.completion_hooks.base import WorkflowCompletionHookError

if TYPE_CHECKING:
    from galaxy.workflow.completion_hooks import WorkflowCompletionHookRegistry

log = logging.getLogger(__name__)

# Invocations that will not schedule further steps without having completed.
TERMINATED_INVOCATION_STATES = (InvocationState.FAILED.value, InvocationState.CANCELLED.value)

# Hooks that did not run are retried after 1, 2, 4, 8 and 15 minutes, then given up on. A worker holds a
# task waiting for its retry without acknowledging it, so each delay stays below RabbitMQ's default
# consumer timeout of 30 minutes.
MAX_COMPLETION_HOOK_RETRIES = 5
COMPLETION_HOOK_RETRY_BASE_DELAY = 60
COMPLETION_HOOK_MAX_RETRY_DELAY = 15 * 60


def completion_hook_retry_delay(retries: int) -> int:
    """Seconds to wait before running a hook again that has already been retried ``retries`` times."""
    return min(COMPLETION_HOOK_RETRY_BASE_DELAY << retries, COMPLETION_HOOK_MAX_RETRY_DELAY)


class WorkflowCompletionManager:
    """
    Manages workflow completion detection and recording.

    This manager checks workflow invocations for completion (all jobs in terminal
    states) and records completion details including job state summaries.
    """

    def __init__(self, app: MinimalManagerApp):
        self.app = app

    @property
    def sa_session(self) -> scoped_session:
        return self.app.model.context

    def check_and_record_completion(
        self, invocation_id: int, *, commit: bool = True
    ) -> WorkflowInvocationCompletion | None:
        """
        Check if invocation is complete and record completion if so.

        This method is idempotent - if the invocation already has a completion
        record, it will not create a duplicate.

        Args:
            invocation_id: The ID of the workflow invocation to check.
            commit: If false, the caller commits completion together with any related work.

        Returns:
            The WorkflowInvocationCompletion record if newly completed,
            None if already completed or not yet complete.
        """
        session = self.sa_session

        # Use select to get fresh data from database
        stmt = select(WorkflowInvocation).where(WorkflowInvocation.id == invocation_id)
        invocation = session.execute(stmt).scalar_one_or_none()
        if not invocation:
            return None

        # Already completed - don't create duplicate record
        if invocation.completion is not None:
            return None

        # Check if complete
        if not invocation.is_complete:
            return None

        # Record completion
        job_summary = invocation.compute_recursive_job_state_summary()
        completion = WorkflowInvocationCompletion(
            workflow_invocation_id=invocation.id,
            job_state_summary=job_summary,
            hooks_executed=[],
        )

        # Update invocation state to COMPLETED
        invocation.state = InvocationState.COMPLETED.value

        session.add(completion)
        self._drop_completion_watch(invocation)
        if commit:
            session.commit()
        else:
            session.flush()
        log.info("Recorded completion for invocation %d, job_summary=%s", invocation_id, job_summary)

        return completion

    def record_terminated_completion(
        self, invocation: WorkflowInvocation, *, commit: bool = True
    ) -> WorkflowInvocationCompletion | None:
        """Record the completion of a failed or cancelled invocation once the jobs it created have settled.

        The invocation keeps its state. Steps that were never scheduled have no jobs to wait for, and a
        terminated parent does not wait for its subworkflow invocations to complete, only for their jobs.

        Returns:
            The new completion record, or None if the invocation is not terminated, already has a
            completion record, or still has unsettled jobs.
        """
        if invocation.completion is not None or invocation.state not in TERMINATED_INVOCATION_STATES:
            return None
        job_summary = invocation.compute_recursive_job_state_summary()
        if any(count and state not in Job.settled_states for state, count in job_summary.items()):
            return None
        completion = WorkflowInvocationCompletion(
            workflow_invocation=invocation,
            job_state_summary=job_summary,
            hooks_executed=[],
        )
        session = self.sa_session
        session.add(completion)
        self._drop_completion_watch(invocation)
        if commit:
            session.commit()
        else:
            session.flush()
        log.info(
            "Recorded completion for %s invocation %d, job_summary=%s", invocation.state, invocation.id, job_summary
        )
        return completion

    def _drop_completion_watch(self, invocation: WorkflowInvocation) -> None:
        """Delete the invocation's completion watch, which has no use once its completion is recorded."""
        if invocation.completion_watch is not None:
            self.sa_session.delete(invocation.completion_watch)

    def poll_terminated_watches(self, limit: int = 100, handler: str | None = None, after_id: int = 0) -> list[int]:
        """Find completion watches of failed and cancelled invocations, which may be due for their completion.

        Args:
            limit: Maximum number of watch IDs to return.
            handler: If provided, only return watches of invocations assigned to this handler.
            after_id: Resume polling after this watch ID.

        Returns:
            List of watch IDs to process.
        """
        stmt = (
            select(WorkflowInvocationCompletionWatch.id)
            .join(WorkflowInvocation, WorkflowInvocation.id == WorkflowInvocationCompletionWatch.workflow_invocation_id)
            .where(
                WorkflowInvocationCompletionWatch.id > after_id,
                WorkflowInvocation.state.in_(TERMINATED_INVOCATION_STATES),
            )
        )
        if handler is not None:
            stmt = stmt.where(WorkflowInvocation.handler == handler)
        stmt = stmt.order_by(WorkflowInvocationCompletionWatch.id).limit(limit)
        return list(self.sa_session.execute(stmt).scalars())

    def execute_hook(
        self,
        invocation_id: int,
        hook_name: str,
        hook_registry: "WorkflowCompletionHookRegistry",
        *,
        last_attempt: bool,
    ) -> bool:
        """Run a hook for a completed invocation and record whether it ran.

        Args:
            invocation_id: The ID of the workflow invocation.
            hook_name: The name of the hook to run.
            hook_registry: The registry to run the hook with.
            last_attempt: If the hook does not run, give up on it instead of asking to try again.

        Returns:
            True if the hook did not run and should be tried again later.
        """
        completion = self.get_completion(invocation_id)
        if not completion:
            log.warning("No completion record found for invocation %d", invocation_id)
            return False
        if hook_name in (completion.hooks_executed or []) or hook_name in (completion.hooks_failed or []):
            log.debug("Hook '%s' already ran or failed for invocation %d", hook_name, invocation_id)
            return False
        try:
            hook_registry.execute_hook(hook_name, completion)
        except WorkflowCompletionHookError as e:
            self.sa_session.rollback()
            give_up = e.permanent or last_attempt
            if give_up and not e.permanent:
                log.error("Giving up on hook '%s' for invocation %d after its last attempt", hook_name, invocation_id)
            self.record_hook_error(invocation_id, hook_name, str(e), permanent=give_up)
            return not give_up
        self.mark_hook_executed(invocation_id, hook_name)
        log.info("Successfully executed hook '%s' for invocation %d", hook_name, invocation_id)
        return False

    def record_hook_error(self, invocation_id: int, hook_name: str, error: str, *, permanent: bool) -> None:
        """Record why a hook did not run, and if ``permanent``, that it will not be run again."""
        session = self.sa_session
        completion = session.execute(
            select(WorkflowInvocationCompletion)
            .where(WorkflowInvocationCompletion.workflow_invocation_id == invocation_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if completion:
            completion.hook_errors = {**(completion.hook_errors or {}), hook_name: error}
            if permanent and hook_name not in (hooks_failed := completion.hooks_failed or []):
                completion.hooks_failed = [*hooks_failed, hook_name]
        session.commit()

    def poll_pending_completions(self, limit: int = 100, handler: str | None = None, after_id: int = 0) -> list[int]:
        """
        Find invocations that are SCHEDULED but not yet recorded as complete.

        These are invocations that have had all their steps scheduled but
        haven't been checked for job completion yet. Parents are eligible only
        after their subworkflow invocations have completed.

        Args:
            limit: Maximum number of invocation IDs to return.
            handler: If provided, only return invocations assigned to this handler.
            after_id: Resume polling after this invocation ID.

        Returns:
            List of invocation IDs to check for completion.
        """
        stmt = (
            select(WorkflowInvocation.id)
            .outerjoin(
                WorkflowInvocationCompletion,
                WorkflowInvocation.id == WorkflowInvocationCompletion.workflow_invocation_id,
            )
            .where(WorkflowInvocation.state == InvocationState.SCHEDULED.value)
            .where(WorkflowInvocation.id > after_id)
            .where(WorkflowInvocationCompletion.id.is_(None))
            # Waiting parents must not fill the batch and prevent their children from being checked.
            .where(
                ~WorkflowInvocation.subworkflow_invocations.any(
                    WorkflowInvocationToSubworkflowInvocationAssociation.subworkflow_invocation.has(
                        WorkflowInvocation.state != InvocationState.COMPLETED.value
                    )
                )
            )
        )
        if handler is not None:
            stmt = stmt.where(WorkflowInvocation.handler == handler)
        stmt = stmt.order_by(WorkflowInvocation.id).limit(limit)
        session = self.sa_session
        return list(session.execute(stmt).scalars())

    def get_completion(self, invocation_id: int) -> WorkflowInvocationCompletion | None:
        """
        Get the completion record for an invocation.

        Args:
            invocation_id: The ID of the workflow invocation.

        Returns:
            The WorkflowInvocationCompletion record if it exists, None otherwise.
        """
        stmt = select(WorkflowInvocationCompletion).where(
            WorkflowInvocationCompletion.workflow_invocation_id == invocation_id
        )
        session = self.sa_session
        return session.execute(stmt).scalar_one_or_none()

    def mark_hook_executed(self, invocation_id: int, hook_name: str) -> bool:
        """
        Mark a hook as executed for an invocation.

        This is used to ensure idempotency - hooks won't be executed twice
        for the same invocation.

        Args:
            invocation_id: The ID of the workflow invocation.
            hook_name: The name of the hook that was executed.

        Returns:
            True if the hook was marked as executed (or already was),
            False if the completion record doesn't exist.
        """
        session = self.sa_session
        # Hooks of one invocation run in parallel tasks; the lock keeps one from overwriting another's mark.
        stmt = (
            select(WorkflowInvocationCompletion)
            .where(WorkflowInvocationCompletion.workflow_invocation_id == invocation_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        completion = session.execute(stmt).scalar_one_or_none()
        if not completion:
            return False

        hooks_executed = completion.hooks_executed or []
        hook_errors = completion.hook_errors or {}
        if hook_name in hooks_executed and hook_name not in hook_errors:
            # Nothing to write; end the transaction to release the row lock.
            session.rollback()
            return True
        # New containers: the JSON columns do not track changes made to the stored values in place.
        if hook_name not in hooks_executed:
            completion.hooks_executed = [*hooks_executed, hook_name]
        if hook_name in hook_errors:
            completion.hook_errors = {name: error for name, error in hook_errors.items() if name != hook_name}
        session.commit()

        return True

    def is_hook_executed(self, invocation_id: int, hook_name: str) -> bool:
        """
        Check if a hook has already been executed for an invocation.

        Args:
            invocation_id: The ID of the workflow invocation.
            hook_name: The name of the hook to check.

        Returns:
            True if the hook has been executed, False otherwise.
        """
        completion = self.get_completion(invocation_id)
        if not completion:
            return False

        hooks_executed = completion.hooks_executed or []
        return hook_name in hooks_executed
