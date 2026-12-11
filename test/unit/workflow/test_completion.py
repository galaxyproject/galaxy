"""Unit tests for workflow completion detection logic."""

import inspect
import logging
from datetime import timedelta
from typing import cast

import pytest
from celery.exceptions import Retry
from sqlalchemy import (
    event,
    select,
)
from sqlalchemy.orm import Session

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.celery import tasks
from galaxy.managers import workflow_completion
from galaxy.managers.notification import NotificationManager
from galaxy.managers.workflow_completion import WorkflowCompletionManager
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.schema.states import (
    InvocationState,
    InvocationStepState,
    JobState,
)
from galaxy.structured_app import MinimalManagerApp
from galaxy.util.bunch import Bunch
from galaxy.workflow import completion_monitor
from galaxy.workflow.completion_hooks import (
    WorkflowCompletionHookError,
    WorkflowCompletionHookRegistry,
)
from galaxy.workflow.completion_hooks.export import ExportToFileSourceHook
from galaxy.workflow.completion_monitor import WorkflowCompletionMonitor


class TestWorkflowInvocationStepIsComplete:
    """Tests for WorkflowInvocationStep.is_complete model property."""

    def test_step_without_jobs_in_scheduled_state_is_complete(self):
        """Input/parameter steps without jobs are complete when scheduled."""
        step = model.WorkflowInvocationStep()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "data_input"
        step.workflow_step = workflow_step
        step.state = InvocationStepState.SCHEDULED

        assert step.is_complete is True

    def test_step_without_jobs_in_new_state_is_not_complete(self):
        """Input steps in NEW state are not complete."""
        step = model.WorkflowInvocationStep()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "data_input"
        step.workflow_step = workflow_step
        step.state = InvocationStepState.NEW

        assert step.is_complete is False

    def test_step_with_all_ok_jobs_is_complete(self):
        """Tool step with all OK jobs is complete."""
        job = model.Job()
        job.state = JobState.OK

        step = model.WorkflowInvocationStep()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"
        step.workflow_step = workflow_step
        step.job = job

        assert step.is_complete is True

    def test_step_with_running_job_is_not_complete(self):
        """Tool step with a running job is not complete."""
        job = model.Job()
        job.state = JobState.RUNNING

        step = model.WorkflowInvocationStep()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"
        step.workflow_step = workflow_step
        step.job = job

        assert step.is_complete is False

    def test_step_with_error_job_is_complete(self):
        """Tool step with error job is still complete (error is terminal)."""
        job = model.Job()
        job.state = JobState.ERROR

        step = model.WorkflowInvocationStep()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"
        step.workflow_step = workflow_step
        step.job = job

        assert step.is_complete is True


class TestWorkflowInvocationIsComplete:
    """Tests for WorkflowInvocation.is_complete model property."""

    def test_invocation_not_in_scheduled_state_is_not_complete(self):
        """Invocations not in SCHEDULED state are not complete."""
        invocation = model.WorkflowInvocation()
        invocation.state = InvocationState.NEW

        assert invocation.is_complete is False

    def test_scheduled_invocation_with_all_complete_steps_is_complete(self):
        """Scheduled invocation with all steps complete is complete."""
        job = model.Job()
        job.state = JobState.OK

        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"

        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step
        step.job = job

        invocation = model.WorkflowInvocation()
        invocation.state = InvocationState.SCHEDULED
        invocation.steps.append(step)

        assert invocation.is_complete is True

    def test_scheduled_invocation_with_incomplete_step_is_not_complete(self):
        """Scheduled invocation with running job is not complete."""
        job = model.Job()
        job.state = JobState.RUNNING

        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"

        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step
        step.job = job

        invocation = model.WorkflowInvocation()
        invocation.state = InvocationState.SCHEDULED
        invocation.steps.append(step)

        assert invocation.is_complete is False


class TestComputeRecursiveJobStateSummary:
    """Tests for WorkflowInvocation.compute_recursive_job_state_summary method."""

    def test_empty_invocation_returns_empty_dict(self):
        """Invocation with no jobs returns empty summary."""
        workflow_step = model.WorkflowStep()
        workflow_step.type = "data_input"

        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step

        invocation = model.WorkflowInvocation()
        invocation.state = InvocationState.SCHEDULED
        invocation.steps.append(step)

        summary = invocation.compute_recursive_job_state_summary()
        assert summary == {}

    def test_counts_job_states_correctly(self):
        """Job states are counted correctly."""
        job1 = model.Job()
        job1.state = JobState.OK.value
        job2 = model.Job()
        job2.state = JobState.OK.value
        job3 = model.Job()
        job3.state = JobState.ERROR.value

        workflow_step1 = model.WorkflowStep()
        workflow_step1.type = "tool"
        workflow_step2 = model.WorkflowStep()
        workflow_step2.type = "tool"
        workflow_step3 = model.WorkflowStep()
        workflow_step3.type = "tool"

        step1 = model.WorkflowInvocationStep()
        step1.workflow_step = workflow_step1
        step1.job = job1

        step2 = model.WorkflowInvocationStep()
        step2.workflow_step = workflow_step2
        step2.job = job2

        step3 = model.WorkflowInvocationStep()
        step3.workflow_step = workflow_step3
        step3.job = job3

        invocation = model.WorkflowInvocation()
        invocation.state = InvocationState.SCHEDULED
        invocation.steps.append(step1)
        invocation.steps.append(step2)
        invocation.steps.append(step3)

        summary = invocation.compute_recursive_job_state_summary()
        assert summary == {"ok": 2, "error": 1}


class TestNestedWorkflowCompletion:
    @pytest.fixture
    def completion_tree(self):
        app = MockApp()
        session = app.model.context
        invocations = []
        for _ in range(3):
            workflow = model.Workflow()
            invocation = model.WorkflowInvocation()
            invocation.workflow = workflow
            invocation.state = InvocationState.SCHEDULED.value
            invocation.handler = "handler_a"
            session.add(invocation)
            invocations.append(invocation)

        for parent, child in zip(invocations, invocations[1:]):
            workflow_step = model.WorkflowStep()
            workflow_step.order_index = 0
            workflow_step.type = "subworkflow"
            workflow_step.subworkflow = child.workflow
            parent.workflow.steps.append(workflow_step)

            step = model.WorkflowInvocationStep()
            step.workflow_step = workflow_step
            step.state = InvocationStepState.SCHEDULED.value
            parent.steps.append(step)

            association = model.WorkflowInvocationToSubworkflowInvocationAssociation()
            association.workflow_step = workflow_step
            association.subworkflow_invocation = child
            parent.subworkflow_invocations.append(association)

        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"
        invocations[-1].workflow.steps.append(workflow_step)
        workflow_step.order_index = 0
        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step
        step.job = model.Job()
        step.job.state = JobState.OK.value
        invocations[-1].steps.append(step)
        session.commit()
        return WorkflowCompletionManager(cast(MinimalManagerApp, app)), invocations

    def test_parent_waits_for_recorded_subworkflow_completion(self, completion_tree):
        manager, invocations = completion_tree
        for parent in invocations[:-1]:
            assert manager.check_and_record_completion(parent.id) is None
            assert parent.state == InvocationState.SCHEDULED.value
            assert manager.get_completion(parent.id) is None

        for invocation in reversed(invocations):
            completion = manager.check_and_record_completion(invocation.id)
            assert completion is not None
            assert invocation.state == InvocationState.COMPLETED.value
            assert completion.job_state_summary == {"ok": 1}

    def test_waiting_parents_do_not_fill_completion_batch(self, completion_tree):
        manager, invocations = completion_tree
        for invocation in reversed(invocations):
            assert manager.poll_pending_completions(limit=1, handler="handler_a") == [invocation.id]
            assert manager.check_and_record_completion(invocation.id) is not None

        assert manager.poll_pending_completions(limit=1, handler="handler_a") == []

    def test_parent_completes_after_rescheduling_completed_subworkflow(self, completion_tree):
        manager, invocations = completion_tree
        child = invocations[-1]
        assert manager.check_and_record_completion(child.id) is not None

        # Scheduling the parent's subworkflow step runs the child's invoker again.
        child.set_state(InvocationState.SCHEDULED)
        manager.sa_session.commit()

        assert child.state == InvocationState.COMPLETED.value
        for invocation in reversed(invocations[:-1]):
            assert manager.poll_pending_completions(limit=1, handler="handler_a") == [invocation.id]
            assert manager.check_and_record_completion(invocation.id) is not None


class TestWorkflowCompletionManagerHandlerFiltering:
    """Tests for WorkflowCompletionManager.poll_pending_completions handler filtering."""

    def test_poll_pending_completions_filters_by_handler(self):
        """poll_pending_completions should only return invocations for the specified handler."""
        app = MockApp()
        session = app.model.context

        # Create a user and workflow (required for invocations)
        user = model.User(email="test@test.com", password="password")
        session.add(user)

        stored_workflow = model.StoredWorkflow()
        stored_workflow.user = user
        workflow = model.Workflow()
        stored_workflow.latest_workflow = workflow
        workflow.stored_workflow = stored_workflow
        session.add(stored_workflow)
        session.flush()

        # Create invocations with different handlers and SCHEDULED state
        inv1 = model.WorkflowInvocation()
        inv1.workflow = workflow
        inv1.state = InvocationState.SCHEDULED.value
        inv1.handler = "handler_a"

        inv2 = model.WorkflowInvocation()
        inv2.workflow = workflow
        inv2.state = InvocationState.SCHEDULED.value
        inv2.handler = "handler_a"

        inv3 = model.WorkflowInvocation()
        inv3.workflow = workflow
        inv3.state = InvocationState.SCHEDULED.value
        inv3.handler = "handler_b"

        session.add_all([inv1, inv2, inv3])
        session.commit()

        # Create the completion manager and test filtering
        completion_manager = WorkflowCompletionManager(cast(MinimalManagerApp, app))

        # Poll with handler_a - should return 2 invocations
        handler_a_pending = completion_manager.poll_pending_completions(handler="handler_a")
        assert len(handler_a_pending) == 2
        assert inv1.id in handler_a_pending
        assert inv2.id in handler_a_pending
        assert inv3.id not in handler_a_pending

        # Poll with handler_b - should return only 1 invocation
        handler_b_pending = completion_manager.poll_pending_completions(handler="handler_b")
        assert len(handler_b_pending) == 1
        assert inv3.id in handler_b_pending

        # Poll with a non-existent handler - should return empty
        other_pending = completion_manager.poll_pending_completions(handler="nonexistent_handler")
        assert len(other_pending) == 0

        # Poll without handler filtering - should return all 3
        all_pending = completion_manager.poll_pending_completions(handler=None)
        assert len(all_pending) == 3

    def test_poll_pending_completions_excludes_non_scheduled_invocations(self):
        """poll_pending_completions should only return SCHEDULED invocations."""
        app = MockApp()
        session = app.model.context

        user = model.User(email="test2@test.com", password="password")
        session.add(user)

        stored_workflow = model.StoredWorkflow()
        stored_workflow.user = user
        workflow = model.Workflow()
        stored_workflow.latest_workflow = workflow
        workflow.stored_workflow = stored_workflow
        session.add(stored_workflow)
        session.flush()

        # Create invocations with different states, same handler
        inv_scheduled = model.WorkflowInvocation()
        inv_scheduled.workflow = workflow
        inv_scheduled.state = InvocationState.SCHEDULED.value
        inv_scheduled.handler = "handler_a"

        inv_new = model.WorkflowInvocation()
        inv_new.workflow = workflow
        inv_new.state = InvocationState.NEW.value
        inv_new.handler = "handler_a"

        inv_ready = model.WorkflowInvocation()
        inv_ready.workflow = workflow
        inv_ready.state = InvocationState.READY.value
        inv_ready.handler = "handler_a"

        session.add_all([inv_scheduled, inv_new, inv_ready])
        session.commit()

        completion_manager = WorkflowCompletionManager(cast(MinimalManagerApp, app))

        # Only the SCHEDULED invocation should be returned
        pending = completion_manager.poll_pending_completions(handler="handler_a")
        assert len(pending) == 1
        assert inv_scheduled.id in pending


class TestMappedWorkflowCompletion:
    @pytest.fixture
    def mapped_invocation(self):
        app = MockApp()
        session = app.model.context
        workflow = model.Workflow()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"
        workflow_step.order_index = 0
        workflow.steps.append(workflow_step)
        invocation = model.WorkflowInvocation()
        invocation.workflow = workflow
        invocation.state = InvocationState.SCHEDULED.value
        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step
        step.state = InvocationStepState.SCHEDULED.value
        step.implicit_collection_jobs = model.ImplicitCollectionJobs(populated_state="ok")
        invocation.steps.append(step)
        session.add(invocation)
        session.commit()
        return app, invocation

    def test_notification_watch_registration_commits_with_workflow_completion(self, mapped_invocation):
        app, invocation = mapped_invocation
        app.config.enable_notification_system = False
        app.config.enable_celery_tasks = False
        app.config.smtp_server = "smtp.example.org"
        app.config.galaxy_infrastructure_url = "https://galaxy.example.org"
        app.config.workflow_completion_monitor_sleep = 0.1
        app[NotificationManager] = NotificationManager(app[galaxy_scoped_session], app.config)
        app.notification_manager = app[NotificationManager]
        session = app.model.context
        invocation.history = model.History(user=model.User(email="user@example.org", password="password"))
        invocation.on_complete = [{"send_notification": {}}]
        session.commit()
        invocation_id = invocation.id
        manager = WorkflowCompletionManager(app)
        monitor = WorkflowCompletionMonitor(app, manager, WorkflowCompletionHookRegistry(app))

        def fail_insert(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO run_notification_request"):
                raise RuntimeError("notification watch insert failed")

        event.listen(app.model.engine, "before_cursor_execute", fail_insert)
        try:
            with pytest.raises(RuntimeError, match="notification watch insert failed"):
                monitor._check_invocation(invocation_id)
        finally:
            event.remove(app.model.engine, "before_cursor_execute", fail_insert)
        assert manager.get_completion(invocation_id) is None
        assert invocation.state == InvocationState.SCHEDULED.value
        assert list(session.scalars(select(model.Notification))) == []

        monitor._check_invocation(invocation_id)
        monitor._check_invocation(invocation_id)
        completion = manager.get_completion(invocation_id)
        assert completion is not None
        assert completion.hooks_executed == ["send_notification"]
        [request] = session.scalars(select(model.RunNotificationRequest)).all()
        assert request.workflow_invocation_id == invocation_id
        assert not request.completed
        assert list(session.scalars(select(model.Notification))) == []

    def test_completion_and_summary_do_not_load_mapped_jobs(self, mapped_invocation):
        app, invocation = mapped_invocation
        session = app.model.context
        for index in range(1000):
            association = model.ImplicitCollectionJobsJobAssociation()
            association.order_index = index
            association.job = model.Job()
            association.job.state = JobState.OK.value if index else JobState.ERROR.value
            invocation.steps[0].implicit_collection_jobs.jobs.append(association)
        session.commit()
        invocation_id = invocation.id
        session.expunge_all()

        def reject_job_load(session, instance):
            assert not isinstance(instance, model.Job), "Completion polling must not materialize mapped jobs"

        event.listen(session(), "loaded_as_persistent", reject_job_load)
        try:
            manager = WorkflowCompletionManager(cast(MinimalManagerApp, app))
            completion = manager.check_and_record_completion(invocation_id)
            assert completion is not None
            assert completion.job_state_summary == {"error": 1, "ok": 999}
            assert manager.check_and_record_completion(invocation_id) is None
        finally:
            event.remove(session(), "loaded_as_persistent", reject_job_load)

    @pytest.mark.parametrize("state", [JobState.RUNNING, JobState.DELETING, JobState.PAUSED, JobState.SKIPPED])
    def test_waits_for_unsettled_jobs(self, mapped_invocation, state):
        app, invocation = mapped_invocation
        association = model.ImplicitCollectionJobsJobAssociation()
        association.order_index = 0
        association.job = model.Job()
        association.job.state = state.value
        invocation.steps[0].implicit_collection_jobs.jobs.append(association)
        app.model.context.commit()
        assert invocation.is_complete is (state in (JobState.PAUSED, JobState.SKIPPED))

    def test_cached_jobs_do_not_complete_until_map_is_populated(self, mapped_invocation):
        app, invocation = mapped_invocation
        collection_jobs = invocation.steps[0].implicit_collection_jobs
        collection_jobs.populated_state = "new"
        association = model.ImplicitCollectionJobsJobAssociation()
        association.order_index = 0
        association.job = model.Job()
        association.job.state = JobState.OK.value
        collection_jobs.jobs.append(association)
        app.model.context.commit()
        assert not invocation.is_complete
        collection_jobs.populated_state = "ok"
        app.model.context.commit()
        assert invocation.is_complete

    def test_monitor_reaches_completions_beyond_a_full_batch_of_running_invocations(self, mapped_invocation):
        app, invocation = mapped_invocation
        session = app.model.context
        workflow = invocation.workflow
        invocation.handler = "handler_a"
        # This invocation and the next 99 remain unfinished.
        invocation.steps[0].implicit_collection_jobs.populated_state = "new"
        for _ in range(99):
            waiting = model.WorkflowInvocation()
            waiting.workflow = workflow
            waiting.handler = "handler_a"
            waiting.state = InvocationState.SCHEDULED.value
            step = model.WorkflowInvocationStep()
            step.workflow_step = workflow.steps[0]
            step.state = InvocationStepState.NEW.value
            waiting.steps.append(step)
            session.add(waiting)
        ready = model.WorkflowInvocation()
        ready.workflow = workflow
        ready.handler = "handler_a"
        ready.state = InvocationState.SCHEDULED.value
        session.add(ready)
        session.commit()
        first_id, ready_id = invocation.id, ready.id
        app.config.server_name = "handler_a"
        app.config.workflow_completion_monitor_sleep = 5
        manager = WorkflowCompletionManager(cast(MinimalManagerApp, app))
        registry = WorkflowCompletionHookRegistry(cast(MinimalManagerApp, app))
        monitor = WorkflowCompletionMonitor(cast(MinimalManagerApp, app), manager, registry)

        monitor._monitor_step()
        assert manager.get_completion(ready_id) is None
        monitor._monitor_step()
        assert manager.get_completion(ready_id) is not None

        # Reach the end, wrap, and pick up a previously unfinished invocation.
        monitor._monitor_step()
        first = session.get(model.WorkflowInvocation, first_id)
        first.steps[0].implicit_collection_jobs.populated_state = "ok"
        session.commit()
        monitor._monitor_step()
        assert manager.get_completion(first_id) is not None


class TestMarkHookExecuted:
    def test_every_executed_hook_is_stored(self):
        app = MockApp()
        session = app.model.context
        invocation = model.WorkflowInvocation()
        invocation.workflow = model.Workflow()
        invocation.state = InvocationState.COMPLETED.value
        completion = model.WorkflowInvocationCompletion(workflow_invocation=invocation, hooks_executed=[])
        session.add(completion)
        session.commit()
        invocation_id = invocation.id
        manager = WorkflowCompletionManager(cast(MinimalManagerApp, app))

        for hook_name in ("export_to_file_source", "send_notification", "export_to_file_source"):
            assert manager.mark_hook_executed(invocation_id, hook_name)
            session.remove()

        assert manager.is_hook_executed(invocation_id, "send_notification")
        stored = manager.get_completion(invocation_id)
        assert stored and stored.hooks_executed == ["export_to_file_source", "send_notification"]


class WatchedInvocation:
    def __init__(self, monkeypatch, state=InvocationState.SCHEDULED, job_state=JobState.RUNNING, watch=True):
        self.app = app = MockApp(workflow_completion_monitor_sleep=5)
        app.config.server_name = "handler_a"
        app.config.enable_notification_system = False
        app.config.smtp_server = False
        self.session = session = app.model.context
        workflow = model.Workflow()
        workflow_step = model.WorkflowStep()
        workflow_step.type = "tool"
        workflow_step.order_index = 0
        workflow.steps.append(workflow_step)
        invocation = model.WorkflowInvocation()
        invocation.workflow = workflow
        invocation.handler = "handler_a"
        invocation.state = state.value
        invocation.history = model.History(user=model.User(email="watch@example.org", password="password"))
        invocation.on_complete = [{"export_to_file_source": {"target_uri": "gxfiles://test/"}}]
        if watch:
            invocation.completion_watch = model.WorkflowInvocationCompletionWatch()
        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step
        step.state = InvocationStepState.SCHEDULED.value
        step.job = model.Job()
        step.job.state = job_state.value
        invocation.steps.append(step)
        session.add(invocation)
        session.commit()
        self.invocation_id = invocation.id
        self.job_id = step.job.id
        self.queued: list[dict] = []
        monkeypatch.setattr(completion_monitor, "execute_workflow_completion_hook", Bunch(delay=self._queue))
        self.manager = WorkflowCompletionManager(cast(MinimalManagerApp, app))
        self.monitor = WorkflowCompletionMonitor(
            cast(MinimalManagerApp, app), self.manager, WorkflowCompletionHookRegistry(cast(MinimalManagerApp, app))
        )

    def _queue(self, **kwds):
        self.queued.append(kwds)

    def step(self):
        # The monitor removes the scoped session after each step, so objects are loaded again afterwards.
        self.monitor._monitor_step()

    @property
    def invocation(self) -> model.WorkflowInvocation:
        invocation = self.session.get(model.WorkflowInvocation, self.invocation_id)
        assert invocation
        return invocation

    @property
    def job(self) -> model.Job:
        job = self.session.get(model.Job, self.job_id)
        assert job
        return job

    def completion(self) -> model.WorkflowInvocationCompletion:
        completion = self.invocation.completion
        assert completion
        return completion

    def finished(self) -> bool:
        return self.invocation.completion_watch is None

    def run_queued(self, registry=None, last_attempt=False) -> list[bool]:
        """Run the queued hook tasks, with hooks that succeed unless ``registry`` says otherwise.

        Returns whether each task asked to be retried.
        """
        queued, self.queued = self.queued, []
        retries = []
        for task in queued:
            retries.append(self.run(task, registry, last_attempt=last_attempt))
        return retries

    def run(self, task, registry=None, last_attempt=False) -> bool:
        retry = self.manager.execute_hook(
            hook_registry=cast(WorkflowCompletionHookRegistry, registry or FakeHookRegistry()),
            last_attempt=last_attempt,
            **task,
        )
        self.session.remove()
        return retry


class FakeHookRegistry:
    def __init__(self, error: WorkflowCompletionHookError | None = None):
        self.error = error
        self.executed: list[str] = []

    def execute_hook(self, name, completion):
        if self.error:
            raise self.error
        self.executed.append(name)


class ParallelMarkRegistry:
    """Does not apply its hook, while a parallel task marks another hook of the invocation as executed."""

    def __init__(self, bind):
        self.bind = bind

    def execute_hook(self, name, completion):
        with Session(bind=self.bind) as other:
            parallel = other.get(model.WorkflowInvocationCompletion, completion.id)
            assert parallel
            parallel.hooks_executed = [*(parallel.hooks_executed or []), "send_notification"]
            other.commit()


class FakeCeleryTask:
    def __init__(self, retries: int):
        self.request = Bunch(retries=retries)
        self.retried: list[tuple[int, int]] = []

    def retry(self, countdown, max_retries):
        self.retried.append((countdown, max_retries))
        return Retry()


def patch_failing_hook_task(monkeypatch, retries: int) -> FakeCeleryTask:
    """Run the hook task as its ``retries``-th retry, with a hook that does not run."""
    celery_task = FakeCeleryTask(retries)
    monkeypatch.setattr(tasks, "current_task", celery_task)
    registry = FakeHookRegistry(WorkflowCompletionHookError("No token"))
    monkeypatch.setattr(tasks, "WorkflowCompletionHookRegistry", lambda app: registry)
    return celery_task


def run_hook_task(watched: WatchedInvocation, task: dict) -> None:
    """Run the body of the hook's Celery task, without the wrapper that needs a Galaxy app and worker."""
    task_body = inspect.unwrap(tasks.execute_workflow_completion_hook.run)
    task_body(workflow_completion_manager=watched.manager, app=watched.app, **task)
    watched.session.remove()


class TestCompletionWatch:
    @pytest.mark.parametrize("state", [InvocationState.FAILED, InvocationState.CANCELLED])
    def test_terminated_invocation_completes_once_created_jobs_settle(self, monkeypatch, state):
        watched = WatchedInvocation(monkeypatch, state=state)
        watched.step()
        assert watched.invocation.completion is None
        assert watched.queued == []
        assert not watched.finished()

        watched.job.state = JobState.ERROR.value
        watched.session.commit()
        watched.step()
        invocation = watched.invocation
        completion = invocation.completion
        assert completion is not None
        assert completion.job_state_summary == {"error": 1}
        assert invocation.state == state.value
        assert watched.queued == [{"invocation_id": invocation.id, "hook_name": "export_to_file_source"}]
        assert watched.finished()
        watched.step()
        assert len(watched.queued) == 1

    def test_unwatched_terminated_invocation_is_not_touched(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, state=InvocationState.FAILED, job_state=JobState.OK, watch=False)
        assert watched.manager.poll_terminated_watches(handler="handler_a") == []
        watched.step()
        assert watched.invocation.completion is None
        assert watched.queued == []

    def test_watched_invocation_of_other_handler_is_not_polled(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, state=InvocationState.FAILED, job_state=JobState.OK)
        assert watched.manager.poll_terminated_watches(handler="handler_b") == []

    def test_completed_invocation_queues_hooks_once(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        invocation = watched.invocation
        assert invocation.completion is not None
        assert invocation.state == InvocationState.COMPLETED.value
        assert watched.queued == [{"invocation_id": invocation.id, "hook_name": "export_to_file_source"}]
        assert watched.finished()
        watched.step()
        assert len(watched.queued) == 1

    def test_every_hook_that_ran_counts(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        invocation = watched.invocation
        invocation.on_complete = [
            {"export_to_file_source": {"target_uri": "gxfiles://test/"}},
            {"send_notification": {}},
        ]
        watched.session.commit()
        watched.session.remove()
        watched.step()
        assert [task["hook_name"] for task in watched.queued] == ["export_to_file_source", "send_notification"]
        registry = FakeHookRegistry()
        assert watched.run_queued(registry) == [False, False]
        assert registry.executed == ["export_to_file_source", "send_notification"]
        assert watched.completion().hooks_executed == ["export_to_file_source", "send_notification"]

    def test_permanent_error_is_not_retried(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        [task] = watched.queued
        error = WorkflowCompletionHookError("Repository not found", permanent=True)
        assert watched.run_queued(FakeHookRegistry(error)) == [False]
        completion = watched.completion()
        assert completion.hooks_failed == ["export_to_file_source"]
        assert completion.hook_errors == {"export_to_file_source": "Repository not found"}
        # A failed hook is not run again, by a duplicate task for example.
        registry = FakeHookRegistry()
        assert not watched.run(task, registry)
        assert registry.executed == []

    def test_error_is_recorded_until_the_hook_runs(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        [task] = watched.queued
        assert watched.run_queued(FakeHookRegistry(WorkflowCompletionHookError("No token"))) == [True]
        completion = watched.completion()
        assert completion.hooks_failed is None
        assert completion.hook_errors == {"export_to_file_source": "No token"}
        assert not watched.run(task)
        completion = watched.completion()
        assert completion.hooks_executed == ["export_to_file_source"]
        assert completion.hook_errors == {}

    def test_last_attempt_gives_up(self, monkeypatch, caplog):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        with caplog.at_level(logging.ERROR):
            retries = watched.run_queued(FakeHookRegistry(WorkflowCompletionHookError("No token")), last_attempt=True)
        assert retries == [False]
        completion = watched.completion()
        assert completion.hooks_failed == ["export_to_file_source"]
        assert completion.hook_errors == {"export_to_file_source": "No token"}
        assert "Giving up on hook 'export_to_file_source'" in caplog.text

    def test_hook_that_does_not_apply_keeps_a_parallel_mark(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        [task] = watched.queued
        assert not watched.run(task, ParallelMarkRegistry(watched.session.get_bind()))
        assert sorted(watched.completion().hooks_executed or []) == ["export_to_file_source", "send_notification"]

    def test_hook_error_keeps_a_parallel_error(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        # The completion is loaded before another task records its hook's error.
        completion = watched.completion()
        with Session(bind=watched.session.get_bind()) as other:
            parallel = other.get(model.WorkflowInvocationCompletion, completion.id)
            assert parallel
            parallel.hook_errors = {"send_notification": "No SMTP server"}
            other.commit()
        watched.manager.record_hook_error(watched.invocation_id, "export_to_file_source", "No token", permanent=False)
        watched.session.remove()
        assert watched.completion().hook_errors == {
            "send_notification": "No SMTP server",
            "export_to_file_source": "No token",
        }

    def test_action_no_longer_offered_is_recorded_as_failed(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.invocation.on_complete = [{"removed_action": {}}]
        watched.session.commit()
        watched.session.remove()
        watched.step()
        assert [task["hook_name"] for task in watched.queued] == ["removed_action"]
        assert watched.run_queued(WorkflowCompletionHookRegistry(cast(MinimalManagerApp, watched.app))) == [False]
        completion = watched.completion()
        assert completion.hooks_failed == ["removed_action"]
        assert completion.hook_errors == {"removed_action": "Completion action 'removed_action' is not available"}

    @pytest.mark.parametrize("retries, countdown", [(0, 60), (3, 480), (4, 900)])
    def test_task_retries_a_hook_that_did_not_run(self, monkeypatch, retries, countdown):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        [task] = watched.queued
        celery_task = patch_failing_hook_task(monkeypatch, retries)
        with pytest.raises(Retry):
            run_hook_task(watched, task)
        assert celery_task.retried == [(countdown, workflow_completion.MAX_COMPLETION_HOOK_RETRIES)]
        assert watched.completion().hooks_failed is None

    def test_task_gives_up_after_the_last_retry(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, job_state=JobState.OK)
        watched.step()
        [task] = watched.queued
        celery_task = patch_failing_hook_task(monkeypatch, workflow_completion.MAX_COMPLETION_HOOK_RETRIES)
        run_hook_task(watched, task)
        assert celery_task.retried == []
        assert watched.completion().hooks_failed == ["export_to_file_source"]

    def test_retry_delays_stay_below_the_rabbitmq_consumer_timeout(self):
        delays = [
            workflow_completion.completion_hook_retry_delay(retries)
            for retries in range(workflow_completion.MAX_COMPLETION_HOOK_RETRIES)
        ]
        assert max(delays) < timedelta(minutes=30).total_seconds()

    def test_terminated_parent_does_not_wait_for_subworkflow_invocation(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, state=InvocationState.CANCELLED, job_state=JobState.DELETED)
        parent = watched.invocation
        child = model.WorkflowInvocation()
        child.workflow = model.Workflow()
        child.history = parent.history
        child.state = InvocationState.CANCELLING.value
        workflow_step = model.WorkflowStep()
        workflow_step.type = "subworkflow"
        workflow_step.order_index = 1
        workflow_step.subworkflow = child.workflow
        parent.workflow.steps.append(workflow_step)
        step = model.WorkflowInvocationStep()
        step.workflow_step = workflow_step
        step.state = InvocationStepState.SCHEDULED.value
        parent.steps.append(step)
        association = model.WorkflowInvocationToSubworkflowInvocationAssociation()
        association.workflow_step = workflow_step
        association.subworkflow_invocation = child
        parent.subworkflow_invocations.append(association)
        child_step = model.WorkflowInvocationStep()
        child_step.workflow_step = model.WorkflowStep()
        child_step.workflow_step.type = "tool"
        child_step.workflow_step.order_index = 0
        child.workflow.steps.append(child_step.workflow_step)
        child_step.job = model.Job()
        child_step.job.state = JobState.RUNNING.value
        child.steps.append(child_step)
        watched.session.commit()
        child_id, child_job_id = child.id, child_step.job.id

        watched.step()
        assert watched.invocation.completion is None
        child_job = watched.session.get(model.Job, child_job_id)
        assert child_job
        child_job.state = JobState.DELETED.value
        watched.session.commit()
        watched.step()
        completion = watched.completion()
        assert completion.job_state_summary == {"deleted": 2}
        reloaded_child = watched.session.get(model.WorkflowInvocation, child_id)
        assert reloaded_child and reloaded_child.state == InvocationState.CANCELLING.value

    def test_export_is_not_applicable_to_failed_invocations(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, state=InvocationState.FAILED, job_state=JobState.OK)
        watched.step()
        hook = ExportToFileSourceHook(cast(MinimalManagerApp, watched.app))
        assert not hook.is_applicable(watched.completion())

    def test_failed_invocation_registers_requested_notification(self, monkeypatch):
        watched = WatchedInvocation(monkeypatch, state=InvocationState.FAILED, job_state=JobState.ERROR)
        watched.app.config.smtp_server = True
        watched.invocation.on_complete = [{"send_notification": {}}]
        watched.session.commit()
        watched.session.remove()
        watched.step()
        completion = watched.completion()
        assert completion.hooks_executed == ["send_notification"]
        assert watched.invocation.notification_request is not None
        assert watched.queued == []
        watched.step()
        assert watched.finished()
