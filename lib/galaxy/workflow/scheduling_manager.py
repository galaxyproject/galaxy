import os
import time
from datetime import (
    datetime,
    timedelta,
)
from functools import partial
from typing import (
    NamedTuple,
    TYPE_CHECKING,
)

from sqlalchemy import (
    case,
    func,
    select,
)
from sqlalchemy.orm import Session

import galaxy.workflow.schedulers
from galaxy import model
from galaxy.exceptions import HandlerAssignmentError
from galaxy.jobs.handler import InvocationGrabber
from galaxy.model.base import check_database_connection
from galaxy.model.database_listener import HistoryUpdateWatch
from galaxy.model.dataset_collections.readiness import (
    readiness_snapshots,
    ReadinessSnapshot,
)
from galaxy.schema.invocation import (
    FailureReason,
    InvocationFailureDatasetFailed,
    InvocationUnexpectedFailure,
)
from galaxy.schema.states import InvocationState
from galaxy.schema.tasks import (
    MaterializeDatasetInstanceTaskRequest,
    RequestUser,
)
from galaxy.util import (
    now,
    plugin_config,
    unicodify,
)
from galaxy.util.custom_logging import get_logger
from galaxy.util.monitors import Monitors
from galaxy.util.xml_macros import load
from galaxy.web_stack.handlers import (
    ConfiguresHandlers,
    subscribe_to_handler_assignments,
)
from galaxy.web_stack.message import WorkflowSchedulingMessage
from galaxy.workflow.scheduling_dependencies import (
    DependencyType,
    SchedulingDependencies,
    SchedulingDependency,
)

if TYPE_CHECKING:
    from galaxy.structured_app import MinimalManagerApp
    from galaxy.util import Element
    from galaxy.workflow.schedulers import (
        ActiveWorkflowSchedulingPlugin,
        WorkflowSchedulingPlugin,
    )

log = get_logger(__name__)

DEFAULT_SCHEDULER_ID = "default"  # well actually this should be called DEFAULT_DEFAULT_SCHEDULER_ID...
DEFAULT_SCHEDULER_PLUGIN_TYPE = "core"
DEFAULT_SCHEDULER_BACKFILL_SECONDS = int(os.getenv("GALAXY_SCHEDULER_BACKFILL_SECONDS", 300))
# A scheduling attempt that raises is tried again. The delay before the next attempt starts at
# FAILED_ATTEMPT_DELAY_SECONDS and doubles with every attempt that fails in a row. The invocation
# is failed when MAX_FAILED_SCHEDULING_ATTEMPTS attempts failed in a row, a few seconds after the
# first one. That is enough for a deadlock or a statement timeout to pass.
MAX_FAILED_SCHEDULING_ATTEMPTS = 3
FAILED_ATTEMPT_DELAY_SECONDS = 1.0

EXCEPTION_MESSAGE_SHUTDOWN = "Exception raised while attempting to shutdown workflow scheduler."
EXCEPTION_MESSAGE_NO_SCHEDULERS = "Failed to defined workflow schedulers - no workflow schedulers defined."
EXCEPTION_MESSAGE_NO_DEFAULT_SCHEDULER = (
    "Failed to defined workflow schedulers - no workflow scheduler found for default id '%s'."
)
EXCEPTION_MESSAGE_DUPLICATE_SCHEDULERS = (
    "Failed to defined workflow schedulers - workflow scheduling plugin id '%s' duplicated."
)
EXCEPTION_MESSAGE_SERIALIZE = "Parallelization is not desired but handler assignment methods are non-deterministic. Set DB_PREASSIGN in workflow_schedulers_conf.xml."


class WorkflowSchedulingManager(ConfiguresHandlers):
    """A workflow scheduling manager based loosely on pattern established by
    ``galaxy.manager.JobManager``. Only schedules workflows on handler
    processes.
    """

    DEFAULT_BASE_HANDLER_POOLS = ("workflow-schedulers", "job-handlers")

    def __init__(self, app: "MinimalManagerApp") -> None:
        super().__init__(app)
        self.__handlers_configured: bool = False
        self.workflow_schedulers: dict[str, WorkflowSchedulingPlugin] = {}
        self.active_workflow_schedulers: dict[str, ActiveWorkflowSchedulingPlugin] = {}
        # Passive workflow schedulers won't need to be monitored I guess.

        self.request_monitor = None

        self.default_handler_id = None

        self.__plugin_classes = self.__plugins_dict()
        self.__init_schedulers()

        if self._is_workflow_handler():
            log.debug("Starting workflow schedulers")
            self.__start_schedulers()
            if self.active_workflow_schedulers:
                self.__start_request_monitor()

        # When assinging handlers to workflows being queued - use job_conf
        # if not explicit workflow scheduling handlers have be specified or
        # else use those explicit workflow scheduling handlers (on self).
        self.__handlers_config = self if self.__handlers_configured else app.job_config

        if not self._is_workflow_handler():
            # Process should not schedule workflows but should check for any unassigned to handlers
            self.__startup_recovery()

    def __startup_recovery(self) -> None:
        sa_session = self.app.model.context
        for invocation_id in model.WorkflowInvocation.poll_unhandled_workflow_ids(sa_session):
            log.info(
                "(%s) Handler unassigned at startup, resubmitting workflow invocation for assignment", invocation_id
            )
            workflow_invocation = sa_session.get(model.WorkflowInvocation, invocation_id)
            assert workflow_invocation is not None
            self._assign_handler(workflow_invocation)

    def _handle_setup_msg(self, workflow_invocation_id=None):
        sa_session = self.app.model.context
        workflow_invocation = sa_session.get(model.WorkflowInvocation, workflow_invocation_id)
        if workflow_invocation.handler is None:
            workflow_invocation.handler = self.app.config.server_name
            sa_session.add(workflow_invocation)
            sa_session.commit()
        else:
            log.warning(
                "(%s) Handler '%s' received setup message for workflow invocation but handler '%s' is"
                " already assigned, ignoring",
                workflow_invocation.id,
                self.app.config.server_name,
                workflow_invocation.handler,
            )

    def _is_workflow_handler(self):
        # If we have explicitly configured handlers, check them.
        # Else just make sure we are a job handler.
        if self.__handlers_configured:
            is_handler = self.is_handler
        else:
            is_handler = self.app.is_job_handler
        return is_handler

    def _queue_callback(self, workflow_invocation):
        # There isn't an in-memory queue for workflow schedulers, so if MEM_SELF is used just assign with the DB
        workflow_invocation.handler = self.app.config.server_name
        sa_session = self.app.model.context
        sa_session.add(workflow_invocation)
        sa_session.commit()

    def _message_callback(self, workflow_invocation):
        return WorkflowSchedulingMessage(task="setup", workflow_invocation_id=workflow_invocation.id)

    def _assign_handler(self, workflow_invocation: model.WorkflowInvocation, flush: bool = True) -> str:
        # Use random-ish integer history_id to produce a consistent index to pick
        # job handler with.
        random_index = workflow_invocation.history.id
        queue_callback = partial(self._queue_callback, workflow_invocation)
        message_callback = partial(self._message_callback, workflow_invocation)
        if self.app.config.parallelize_workflow_scheduling_within_histories:
            random_index = None
        return self.__handlers_config.assign_handler(
            workflow_invocation,
            configured=None,
            flush=flush,
            index=random_index,
            queue_callback=queue_callback,
            message_callback=message_callback,
        )

    def shutdown(self):
        exception = None
        for workflow_scheduler in self.workflow_schedulers.values():
            try:
                workflow_scheduler.shutdown()
            except Exception as e:
                exception = exception or e
                log.exception(EXCEPTION_MESSAGE_SHUTDOWN)
        if self.request_monitor:
            try:
                self.request_monitor.shutdown()
            except Exception as e:
                exception = exception or e
                log.exception("Failed to shutdown workflow request monitor.")

        if exception:
            raise exception

    def queue(
        self,
        workflow_invocation: model.WorkflowInvocation,
        request_params,
        flush: bool = True,
        initial_state: InvocationState | None = None,
    ):
        initial_state = initial_state or model.WorkflowInvocation.states.NEW
        workflow_invocation.set_state(initial_state)
        workflow_invocation.scheduler = request_params.get("scheduler", None) or self.default_scheduler_id
        sa_session = self.app.model.context
        sa_session.add(workflow_invocation)

        # Assign handler
        try:
            self._assign_handler(workflow_invocation, flush=flush)
        except HandlerAssignmentError:
            raise RuntimeError(f"Unable to set a handler for workflow invocation '{workflow_invocation.id}'")

        return workflow_invocation

    def __start_schedulers(self):
        for workflow_scheduler in self.workflow_schedulers.values():
            workflow_scheduler.startup(self.app)

    def __plugins_dict(self) -> dict[str, type["WorkflowSchedulingPlugin"]]:
        return plugin_config.plugins_dict(galaxy.workflow.schedulers, "plugin_type")

    @property
    def __stack_has_pool(self):
        # TODO: In the future it should be possible to map workflows to handlers based on workflow params. When that
        # happens, we'll need to defer pool checks until execution time.
        return any(map(self.app.application_stack.has_pool, self.DEFAULT_BASE_HANDLER_POOLS))

    def __init_schedulers(self):
        config_file = self.app.config.workflow_schedulers_config_file
        use_default_scheduler = False
        if not config_file or (
            not os.path.exists(config_file) and not self.app.config.is_set("workflow_schedulers_config_file")
        ):
            log.info("No workflow schedulers plugin config file defined, using default scheduler.")
            use_default_scheduler = True
        elif not os.path.exists(config_file):
            log.info(f"Cannot find workflow schedulers plugin config file '{config_file}', using default scheduler.")
            use_default_scheduler = True

        if use_default_scheduler:
            self.__init_default_scheduler()
        else:
            self.DEFAULT_BASE_HANDLER_POOLS = ("workflow-schedulers",)
            plugins_element = load(config_file).getroot()
            self.__init_schedulers_for_element(plugins_element)

        if not self.__handlers_configured and self.__stack_has_pool:
            # Stack has a pool for us so override inherited config and use the pool
            self.__init_handlers()
            self.__handlers_configured = True
        elif use_default_scheduler:
            self._set_default_handler_assignment_methods()

    def __init_default_scheduler(self):
        self.default_scheduler_id = DEFAULT_SCHEDULER_ID
        self.__init_plugin(DEFAULT_SCHEDULER_PLUGIN_TYPE)

    def __init_schedulers_for_element(self, plugins_element: "Element") -> None:
        plugins_kwds = {unicodify(k): unicodify(v) for k, v in plugins_element.items()}
        self.default_scheduler_id = plugins_kwds.get("default", DEFAULT_SCHEDULER_ID)
        for config_element in plugins_element:
            config_element_tag = config_element.tag
            if config_element_tag == "handlers":
                self.__init_handlers(config_element)

                # Determine the default handler(s)
                self.default_handler_id = self._get_default(
                    self.app.config, config_element, list(self.handlers.keys()), required=False
                )
            else:
                plugin_type = config_element_tag
                plugin_element = config_element
                # Configuring a scheduling plugin...
                plugin_kwds = {unicodify(k): unicodify(v) for k, v in plugin_element.items()}
                workflow_scheduler_id = plugin_kwds.get("id", None)
                self.__init_plugin(plugin_type, workflow_scheduler_id, **plugin_kwds)

        if not self.workflow_schedulers:
            raise Exception(EXCEPTION_MESSAGE_NO_SCHEDULERS)
        if self.default_scheduler_id not in self.workflow_schedulers:
            raise Exception(EXCEPTION_MESSAGE_NO_DEFAULT_SCHEDULER % self.default_scheduler_id)
        if (
            self.app.config.parallelize_workflow_scheduling_within_histories
            and not self.deterministic_handler_assignment
        ):
            if self.__handlers_configured:
                # There's an explicit configuration, the admin should fix it.
                raise Exception(EXCEPTION_MESSAGE_SERIALIZE)
            else:
                log.warning(EXCEPTION_MESSAGE_SERIALIZE)

    def __init_handlers(self, config_element=None):
        assert not self.__handlers_configured
        handling_config_dict = ConfiguresHandlers.xml_to_dict(self.app.config, config_element)
        self._init_handler_assignment_methods(handling_config_dict)
        self._init_handlers(handling_config_dict)
        if not self.handler_assignment_methods_configured:
            self._set_default_handler_assignment_methods()
        else:
            self.app.application_stack.init_job_handling(self)
        log.info("Workflow scheduling handler assignment method(s): %s", ", ".join(self.handler_assignment_methods))
        for tag, handlers in [(t, h) for t, h in self.handlers.items() if isinstance(h, list)]:
            log.info("Tag [%s] handlers: %s", tag, ", ".join(handlers))
        self.__handlers_configured = True

    def __init_plugin(self, plugin_type: str, workflow_scheduler_id: str | None = None, **kwds) -> None:
        workflow_scheduler_id = workflow_scheduler_id or self.default_scheduler_id

        if workflow_scheduler_id in self.workflow_schedulers:
            raise Exception(EXCEPTION_MESSAGE_DUPLICATE_SCHEDULERS % workflow_scheduler_id)

        workflow_scheduler = self.__plugin_classes[plugin_type](**kwds)
        self.workflow_schedulers[workflow_scheduler_id] = workflow_scheduler
        if isinstance(workflow_scheduler, galaxy.workflow.schedulers.ActiveWorkflowSchedulingPlugin):
            self.active_workflow_schedulers[workflow_scheduler_id] = workflow_scheduler

    def __start_request_monitor(self):
        self.request_monitor = WorkflowRequestMonitor(self.app, self)
        self.app.application_stack.register_postfork_function(self.request_monitor.start)


class InvocationUpdateSnapshot(NamedTuple):
    """State of an invocation as observed by its last scheduling attempt."""

    # Observed before the attempt schedules anything, so that changes committed
    # while it runs are seen by the next attempt.
    history_update_time: datetime | None
    step_update_time: datetime | None
    schedule_time: datetime
    pending: SchedulingDependencies | None = None


class FailedSchedulingAttempts(NamedTuple):
    attempts: int
    retry_time: datetime


class WorkflowRequestMonitor(Monitors):
    def __init__(self, app: "MinimalManagerApp", workflow_scheduling_manager: WorkflowSchedulingManager) -> None:
        self.app = app
        self.workflow_scheduling_manager = workflow_scheduling_manager
        self._init_monitor_thread(
            name="WorkflowRequestMonitor.monitor_thread", target=self.__monitor, config=app.config
        )
        self.invocation_grabber = None
        self.update_time_tracking_dict: dict[int, InvocationUpdateSnapshot] = {}
        self.failed_attempts: dict[int, FailedSchedulingAttempts] = {}
        backfill_seconds = (
            min(app.config.maximum_workflow_invocation_duration, DEFAULT_SCHEDULER_BACKFILL_SECONDS)
            if app.config.maximum_workflow_invocation_duration > 0
            else DEFAULT_SCHEDULER_BACKFILL_SECONDS
        )
        self.timedelta = timedelta(seconds=backfill_seconds)
        self_handler_tags = set(self.app.job_config.self_handler_tags)
        self_handler_tags.add(self.workflow_scheduling_manager.default_handler_id)
        self.self_handler_tags = self_handler_tags
        self.invocation_histories: HistoryUpdateWatch | None = None
        handler_assignment_method = InvocationGrabber.get_grabbable_handler_assignment_method(
            self.workflow_scheduling_manager.handler_assignment_methods
        )
        if handler_assignment_method:
            self.invocation_grabber = InvocationGrabber(
                app=app,
                handler_assignment_method=handler_assignment_method,
                max_grab=self.workflow_scheduling_manager.handler_max_grab,
                self_handler_tags=self_handler_tags,
                handler_tags=self_handler_tags,
            )

    def invocation_update_snapshot(self, invocation: model.WorkflowInvocation) -> InvocationUpdateSnapshot:
        return InvocationUpdateSnapshot(
            history_update_time=invocation.history.update_time,
            step_update_time=invocation.get_last_workflow_invocation_step_update_time(),
            schedule_time=now(),
        )

    def ready_to_schedule_more(
        self, invocation: model.WorkflowInvocation, snapshot: InvocationUpdateSnapshot, polling: bool = True
    ) -> bool:
        previous = self.update_time_tracking_dict.get(invocation.id)
        # Nothing tracked (e.g. after a restart): schedule so dependencies get captured.
        if previous is None or previous.pending is None:
            return True

        # Always allow scheduling if maximum duration has been exceeded,
        # so invoke() can fail the invocation with the appropriate state.
        maximum_duration = self.app.config.maximum_workflow_invocation_duration
        if maximum_duration > 0 and invocation.seconds_since_created > maximum_duration:
            return True

        # Fallback for a dependency that was missed or changed without leaving a trace.
        since_last_schedule = snapshot.schedule_time - previous.schedule_time
        if since_last_schedule > self.timedelta:
            log.debug(
                "Scheduling workflow invocation [%s] after %s seconds without scheduling.",
                invocation.id,
                since_last_schedule.total_seconds(),
            )
            return True

        pending = previous.pending
        if pending.more_work or pending.untracked:
            return True
        if pending.tracked and self._any_dependency_satisfied(pending.tracked, invocation):
            return True

        if not polling:
            # The update times below change with the scheduler's own commits and with every update of
            # a running job's outputs, so an iteration woken by such a change leaves them to the next poll.
            return False

        # Changes not tied to a tracked dependency, e.g. the history being deleted.
        # The update times are stamped when a transaction flushes but only become
        # visible when it commits, so compare them against the values the last
        # attempt observed.
        return (
            snapshot.history_update_time != previous.history_update_time
            or snapshot.step_update_time != previous.step_update_time
        )

    def _any_dependency_satisfied(
        self, dependencies: frozenset[SchedulingDependency], invocation: model.WorkflowInvocation
    ) -> bool:
        session = Session.object_session(invocation)
        if session is None:
            return True

        # A delayed step records one observed input, including paused states
        # and unresolved datatypes. Poll that dataset instead of its collection.
        input_dependencies: dict[int, set[ReadinessSnapshot]] = {}
        for dependency in dependencies:
            if dependency.dependency_type == DependencyType.HDA and dependency.readiness is not None:
                input_dependencies.setdefault(dependency.id, set()).add(dependency.readiness)
        if input_dependencies:
            current = readiness_snapshots(session, input_dependencies)
            for hda_id, recorded in input_dependencies.items():
                # A missing row or steps that recorded different snapshots also wake.
                if {current.get(hda_id)} != recorded:
                    return True

        # Group dependencies by type for batch queries
        job_ids = {d.id for d in dependencies if d.dependency_type == DependencyType.JOB}
        hda_ids = {d.id for d in dependencies if d.dependency_type == DependencyType.HDA and d.readiness is None}
        collection_ids = {d.id for d in dependencies if d.dependency_type == DependencyType.DATASET_COLLECTION}
        step_ids = {d.id for d in dependencies if d.dependency_type == DependencyType.WORKFLOW_INVOCATION_STEP}

        if job_ids:
            # Mirrors Job.finished, which is what delayed the step.
            finished_count = session.execute(
                select(func.count())
                .select_from(model.Job)
                .where(
                    model.Job.id.in_(job_ids),
                    model.Job.state.in_(model.Job.finished_states),
                )
            ).scalar()
            if finished_count:
                return True

        if hda_ids:
            # HDA.state = HDA._state if set, else Dataset.state
            ready_count = session.execute(
                select(func.count())
                .select_from(model.HistoryDatasetAssociation)
                .join(model.Dataset)
                .where(
                    model.HistoryDatasetAssociation.id.in_(hda_ids),
                    case(
                        (
                            model.HistoryDatasetAssociation._state.isnot(None),
                            model.HistoryDatasetAssociation._state,
                        ),
                        else_=model.Dataset.state,
                    ).notin_(model.Dataset.non_ready_states),
                )
            ).scalar()
            if ready_count:
                return True

        if collection_ids:
            # A collection that failed to populate must be rescheduled too, so the
            # invocation can fail instead of waiting forever.
            populated_count = session.execute(
                select(func.count())
                .select_from(model.DatasetCollection)
                .where(
                    model.DatasetCollection.id.in_(collection_ids),
                    model.DatasetCollection.populated_state != model.DatasetCollection.populated_states.NEW,
                )
            ).scalar()
            if populated_count:
                return True

        if step_ids:
            # Check if any tracked step has had its action set (e.g. pause step reviewed)
            action_count = session.execute(
                select(func.count())
                .select_from(model.WorkflowInvocationStep)
                .where(
                    model.WorkflowInvocationStep.id.in_(step_ids),
                    model.WorkflowInvocationStep.action.isnot(None),
                )
            ).scalar()
            if action_count:
                return True

        return False

    def __monitor(self):
        to_monitor = self.workflow_scheduling_manager.active_workflow_schedulers
        woken = False
        last_poll: float | None = None
        while self.monitor_running:
            try:
                if self.invocation_grabber:
                    self.invocation_grabber.grab_unhandled_items()

                monitor_step_timer = self.app.execution_timer_factory.get_timer(
                    "internal.galaxy.workflows.scheduling_manager.monitor_step",
                    "Workflow scheduling manager monitor step complete.",
                )
                # An iteration that a wake started early only attempts the invocations the wake may
                # concern, unless the last full iteration is a whole monitor sleep ago.
                iteration_start = time.monotonic()
                polling = (
                    not woken
                    or last_poll is None
                    or iteration_start - last_poll >= self.app.config.workflow_monitor_sleep
                )
                if polling:
                    last_poll = iteration_start
                active_invocations = {
                    workflow_scheduler_id: self.__active_invocations(workflow_scheduler_id)
                    for workflow_scheduler_id in to_monitor
                }
                updated_histories: frozenset[int] = frozenset()
                if self.invocation_histories:
                    # Before scheduling, so that a change made meanwhile wakes the next iteration.
                    self.invocation_histories.watch(
                        invocation.history_id
                        for invocations in active_invocations.values()
                        for invocation in invocations
                    )
                    updated_histories = self.invocation_histories.take_updated()
                for workflow_scheduler_id, workflow_scheduler in to_monitor.items():
                    if not self.monitor_running:
                        return

                    self.__schedule(
                        [
                            invocation.id
                            for invocation in active_invocations[workflow_scheduler_id]
                            if polling
                            or invocation.id not in self.update_time_tracking_dict
                            or invocation.history_id in updated_histories
                        ],
                        workflow_scheduler,
                        polling,
                    )
                log.trace(monitor_step_timer.to_str())
            except Exception:
                log.exception("An exception occured scheduling while scheduling workflows")
            woken = self._monitor_sleep(self.app.config.workflow_monitor_sleep)

    def __schedule(self, invocation_ids, workflow_scheduler, polling):
        for invocation_id in invocation_ids:
            log.debug("Attempting to schedule workflow invocation [%s]", invocation_id)
            self.__attempt_schedule(invocation_id, workflow_scheduler, polling)
            if not self.monitor_running:
                return

    def __attempt_materialize(self, workflow_invocation: model.WorkflowInvocation, session: Session) -> bool:
        try:
            inputs_to_materialize = workflow_invocation.inputs_requiring_materialization()
            for input_to_materialize in inputs_to_materialize:
                hda = input_to_materialize.hda
                user = RequestUser(user_id=workflow_invocation.history.user_id)
                task_request = MaterializeDatasetInstanceTaskRequest(
                    user=user,
                    history_id=workflow_invocation.history.id,
                    source="hda",
                    content=hda.id,
                )
                materialized_okay = self.app.hda_manager.materialize(task_request, session, in_place=True)
                if not materialized_okay:
                    workflow_invocation.fail()
                    assert input_to_materialize.input_dataset.workflow_step
                    workflow_invocation.add_message(
                        InvocationFailureDatasetFailed(
                            workflow_step_id=input_to_materialize.input_dataset.workflow_step.id,
                            reason=FailureReason.dataset_failed,
                            hda_id=hda.id,
                        )
                    )
                    session.add(workflow_invocation)
                    session.commit()
                    return False

            # place back into ready and let it proceed normally on next iteration?
            workflow_invocation.set_state(model.WorkflowInvocation.states.READY)
            session.add(workflow_invocation)
            session.commit()
            return True
        except Exception as e:
            log.exception(f"Failed to materialize dataset for workflow {workflow_invocation.id} - {e}")
            workflow_invocation.fail()
            failure = InvocationUnexpectedFailure(reason=FailureReason.unexpected_failure, details=str(e))
            workflow_invocation.add_message(failure)
            session.add(workflow_invocation)
            session.commit()
        return False

    def __attempt_schedule(self, invocation_id, workflow_scheduler, polling=True):
        with self.app.model.context() as session:
            check_database_connection(session)
            workflow_invocation = session.get(model.WorkflowInvocation, invocation_id)
            if workflow_invocation.state == workflow_invocation.states.REQUIRES_MATERIALIZATION:
                if not self.__attempt_materialize(workflow_invocation, session):
                    return None
                if self.app.config.workflow_scheduling_separate_materialization_iteration:
                    return None
            try:
                if workflow_invocation.state == workflow_invocation.states.CANCELLING:
                    workflow_invocation.cancel_invocation_steps()
                    workflow_invocation.mark_cancelled()
                    session.commit()
                    self.update_time_tracking_dict.pop(invocation_id, None)
                    self.failed_attempts.pop(invocation_id, None)
                    # An invocation this one is a subworkflow invocation of has to find out.
                    parent_invocation = workflow_invocation.get_parent_invocation()
                    while parent_invocation is not None:
                        self.update_time_tracking_dict.pop(parent_invocation.id, None)
                        parent_invocation = parent_invocation.get_parent_invocation()
                    return False

                if not workflow_invocation or not workflow_invocation.active:
                    self.update_time_tracking_dict.pop(invocation_id, None)
                    self.failed_attempts.pop(invocation_id, None)
                    return False

                failed_attempts = self.failed_attempts.get(invocation_id)
                if failed_attempts and now() < failed_attempts.retry_time:
                    return False

                parent_invocation = workflow_invocation.get_parent_invocation()
                if parent_invocation is not None:
                    states = model.WorkflowInvocation.states
                    if parent_invocation.state == states.FAILED:
                        # The parent is not going to schedule the steps that are left. It fails its
                        # subworkflow invocations when it fails, unless an earlier version of
                        # Galaxy failed it.
                        parent_invocation.fail_subworkflow_invocations()
                        session.commit()
                        return False
                    if parent_invocation.state not in (states.SCHEDULED, states.COMPLETED):
                        # A subworkflow invocation is scheduled by the subworkflow step of its
                        # parent. Only the parent knows how the subworkflow is mapped over and
                        # whether it is skipped.
                        return False
                    # The parent finished scheduling and left steps in this subworkflow invocation.
                    # It was started by a version of Galaxy that scheduled subworkflow invocations
                    # on their own as well, so finish it that way.

                # This ensures we're only ever working on the 'first' active
                # workflow invocation in a given history, to force sequential
                # activation.
                if self.app.config.history_local_serial_workflow_scheduling:
                    for i in workflow_invocation.history.workflow_invocations:
                        if i.active and i.id < workflow_invocation.id:
                            return False
                # Take the snapshot before scheduling so that anything committed while
                # scheduling is picked up by the next attempt.
                snapshot = self.invocation_update_snapshot(workflow_invocation)
                if self.ready_to_schedule_more(workflow_invocation, snapshot, polling):
                    pending = workflow_scheduler.schedule(workflow_invocation)
                    self.failed_attempts.pop(invocation_id, None)
                    self._log_untracked_delays(invocation_id, pending)
                    self.update_time_tracking_dict[invocation_id] = snapshot._replace(pending=pending)
                    log.debug("Workflow invocation [%s] scheduled", invocation_id)
                # A workflow was obtained and scheduled...
                return True
            except Exception:
                self.update_time_tracking_dict.pop(invocation_id, None)
                log.exception("Exception raised while attempting to schedule workflow request.")

        # The session of the failed attempt is closed, it may not be usable after a database error.
        self.__record_failed_attempt(invocation_id)
        return False

    def __record_failed_attempt(self, invocation_id: int) -> None:
        previous = self.failed_attempts.get(invocation_id)
        count = previous.attempts + 1 if previous else 1
        if count < MAX_FAILED_SCHEDULING_ATTEMPTS:
            delay = timedelta(seconds=FAILED_ATTEMPT_DELAY_SECONDS * 2 ** (count - 1))
            self.failed_attempts[invocation_id] = FailedSchedulingAttempts(attempts=count, retry_time=now() + delay)
            return
        self.failed_attempts.pop(invocation_id, None)
        try:
            with self.app.model.context() as session:
                workflow_invocation = session.get(model.WorkflowInvocation, invocation_id)
                # A cancelling invocation is left for the next attempt to cancel.
                if workflow_invocation and workflow_invocation.active:
                    log.error(
                        "Failing workflow invocation [%s] after %s scheduling attempts that failed in a row.",
                        invocation_id,
                        count,
                    )
                    workflow_invocation.fail()
                    workflow_invocation.add_message(
                        InvocationUnexpectedFailure(
                            reason=FailureReason.unexpected_failure,
                            details=f"Scheduling the workflow invocation failed {count} times in a row.",
                        )
                    )
                    session.commit()
        except Exception:
            log.exception("Failed to mark workflow invocation [%s] as failed.", invocation_id)

    def _log_untracked_delays(self, invocation_id: int, pending: SchedulingDependencies) -> None:
        if not pending.untracked:
            return
        previous = self.update_time_tracking_dict.get(invocation_id)
        if previous and previous.pending and previous.pending.untracked == pending.untracked:
            return
        log.warning(
            "Workflow invocation [%s] delayed for reasons that cannot be tracked, scheduling every iteration: %s",
            invocation_id,
            "; ".join(pending.untracked),
        )

    def __active_invocations(self, scheduler_id):
        handler = self.app.config.server_name
        return model.WorkflowInvocation.poll_active_workflows(
            self.app.model.engine,
            scheduler=scheduler_id,
            handler=handler,
        )

    def start(self):
        self._wake_on_database_changes()
        self.monitor_thread.start()

    def _wake_on_database_changes(self) -> None:
        """Schedule as soon as an invocation is assigned to this handler or the history of an active one is updated."""
        listener = self.app.database_change_listener
        subscribe_to_handler_assignments(
            listener,
            model.WorkflowInvocation.__tablename__,
            [self.app.config.server_name, *self.self_handler_tags],
            self.wake_monitor,
        )
        self.invocation_histories = HistoryUpdateWatch(listener, self.wake_monitor)

    def shutdown(self):
        self.shutdown_monitor()
