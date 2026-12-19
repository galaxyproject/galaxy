import contextlib
import logging
import uuid
from collections.abc import MutableMapping
from dataclasses import replace
from typing import (
    Any,
    Optional,
    TYPE_CHECKING,
)

from boltons.iterutils import get_path
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from typing_extensions import Protocol

from galaxy import model
from galaxy.exceptions import MessageException
from galaxy.model import (
    WorkflowInvocation,
    WorkflowInvocationOutputValue,
    WorkflowInvocationStep,
)
from galaxy.model.base import ensure_object_added_to_session
from galaxy.model.dataset_collections.readiness import dataset_readiness
from galaxy.model.orm.now import now
from galaxy.schema.invocation import (
    CancelReason,
    FAILURE_REASONS_EXPECTED,
    FailureReason,
    InvocationCancellationHistoryDeleted,
    InvocationFailureDatasetFailed,
    InvocationFailureJobFailed,
    InvocationFailureOutputNotFound,
    InvocationUnexpectedFailure,
    InvocationWarningWorkflowOutputNotFound,
    WarningReason,
)
from galaxy.tools.expressions import (
    ExpressionWorker,
    ExpressionWorkers,
)
from galaxy.tools.parameters.basic import raw_to_galaxy
from galaxy.tools.parameters.workflow_utils import (
    is_runtime_value,
    NO_REPLACEMENT,
    NoReplacement,
)
from galaxy.tools.parameters.wrapped import nested_key_to_path
from galaxy.util import ExecutionTimer
from galaxy.workflow import modules
from galaxy.workflow.loop import workflow_has_loop
from galaxy.workflow.loop_run import (
    LoopRun,
    LoopScope,
)
from galaxy.workflow.run_request import (
    workflow_request_to_run_config,
    workflow_run_config_to_request,
    WorkflowRunConfig,
)
from galaxy.workflow.scheduling_dependencies import (
    DependencyType,
    SchedulingDependencies,
    SchedulingDependency,
    unpopulated_collection_dependencies,
)

if TYPE_CHECKING:
    from galaxy.managers.context import ProvidesHistoryContext
    from galaxy.model import (
        Workflow,
        WorkflowOutput,
        WorkflowStep,
        WorkflowStepConnection,
    )
    from galaxy.model.dataset_collections.matching import MatchingCollections
    from galaxy.work.context import WorkRequestContext
    from galaxy.workflow.scheduling_manager import WorkflowSchedulingManager

log = logging.getLogger(__name__)

WorkflowOutputsType = dict[int, Any]


# Entry point for core workflow scheduler.
def schedule(
    trans: "WorkRequestContext",
    workflow: "Workflow",
    workflow_run_config: WorkflowRunConfig,
    workflow_invocation: WorkflowInvocation,
    expression_workers: ExpressionWorkers | None = None,
) -> SchedulingDependencies:
    _outputs, _workflow_invocation, scheduling_dependencies = __invoke(
        trans, workflow, workflow_run_config, workflow_invocation, expression_workers=expression_workers
    )
    return scheduling_dependencies


def __invoke(
    trans: "WorkRequestContext",
    workflow: "Workflow",
    workflow_run_config: WorkflowRunConfig,
    workflow_invocation: WorkflowInvocation | None = None,
    populate_state: bool = False,
    expression_workers: ExpressionWorkers | None = None,
) -> tuple[WorkflowOutputsType, WorkflowInvocation, SchedulingDependencies]:
    """Run the supplied workflow in the supplied target_history."""
    if populate_state:
        modules.populate_module_and_state(
            trans,
            workflow,
            workflow_run_config.param_map,
            allow_tool_state_corrections=workflow_run_config.allow_tool_state_corrections,
        )

    invoker = WorkflowInvoker(
        trans,
        workflow,
        workflow_run_config,
        workflow_invocation=workflow_invocation,
        expression_workers=expression_workers,
    )
    workflow_invocation = invoker.workflow_invocation
    outputs = {}
    try:
        outputs = invoker.invoke()
    except modules.CancelWorkflowEvaluation as e:
        if workflow_invocation.cancel():
            workflow_invocation.add_message(e.why)
    except modules.FailWorkflowEvaluation as e:
        workflow_invocation.fail()
        workflow_invocation.add_message(e.why)
    except MessageException as e:
        # Convention for safe message we can show to users
        workflow_invocation.fail()
        failure = InvocationUnexpectedFailure(reason=FailureReason.unexpected_failure, details=str(e))
        workflow_invocation.add_message(failure)
    except Exception:
        # Could potentially be large and/or contain raw ids or other secrets, don't add details
        log.exception("Failed to execute scheduled workflow.")
        # Running workflow invocation in background, just mark
        # persistent workflow invocation as failed.
        failure = InvocationUnexpectedFailure(reason=FailureReason.unexpected_failure)
        workflow_invocation.fail()
        workflow_invocation.add_message(failure)

    scheduling_dependencies = invoker.progress.scheduling_dependencies()

    # Be sure to update state of workflow_invocation.
    trans.sa_session.add(workflow_invocation)
    trans.sa_session.commit()

    return outputs, workflow_invocation, scheduling_dependencies


def queue_invoke(
    trans: "ProvidesHistoryContext",
    workflow: "Workflow",
    workflow_run_config: WorkflowRunConfig,
    workflow_scheduling_manager: "WorkflowSchedulingManager",
    request_params: dict[str, Any] | None = None,
    populate_state: bool = True,
    flush: bool = True,
) -> WorkflowInvocation:
    request_params = request_params or {}
    if populate_state:
        modules.populate_module_and_state(
            trans,
            workflow,
            workflow_run_config.param_map,
            allow_tool_state_corrections=workflow_run_config.allow_tool_state_corrections,
        )
    workflow_invocation = workflow_run_config_to_request(trans, workflow_run_config, workflow)
    workflow_invocation.workflow = workflow
    if trans.app.config.enable_notification_system or trans.app.config.smtp_server:
        workflow_invocation.request_notifications()
    initial_state = model.WorkflowInvocation.states.NEW
    if workflow_run_config.requires_materialization:
        initial_state = model.WorkflowInvocation.states.REQUIRES_MATERIALIZATION
    return workflow_scheduling_manager.queue(
        workflow_invocation, request_params, flush=flush, initial_state=initial_state
    )


class WorkflowInvoker:
    progress: "WorkflowProgress"

    def __init__(
        self,
        trans: "WorkRequestContext",
        workflow: "Workflow",
        workflow_run_config: WorkflowRunConfig,
        workflow_invocation: WorkflowInvocation | None = None,
        progress: Optional["WorkflowProgress"] = None,
        expression_workers: ExpressionWorkers | None = None,
    ) -> None:
        self.trans = trans
        self.workflow = workflow
        self.workflow_invocation: WorkflowInvocation
        if progress is not None:
            assert workflow_invocation is None
            workflow_invocation = progress.workflow_invocation

        if workflow_invocation is None:
            invocation_uuid = uuid.uuid1()

            workflow_invocation = WorkflowInvocation()
            workflow_invocation.workflow = self.workflow

            # In one way or another, following attributes will become persistent
            # so they are available during delayed/revisited workflow scheduling.
            workflow_invocation.uuid = invocation_uuid
            workflow_invocation.history = workflow_run_config.target_history

        self.workflow_invocation = workflow_invocation

        module_injector = modules.WorkflowModuleInjector(trans)
        if progress is None:
            progress = WorkflowProgress(
                self.workflow_invocation,
                workflow_run_config.inputs,
                module_injector,
                param_map=workflow_run_config.param_map,
                jobs_per_scheduling_iteration=getattr(
                    trans.app.config, "maximum_workflow_jobs_per_scheduling_iteration", -1
                ),
                copy_inputs_to_history=workflow_run_config.copy_inputs_to_history,
                use_cached_job=workflow_run_config.use_cached_job,
                replacement_dict=workflow_run_config.replacement_dict,
                expression_workers=expression_workers,
            )
        self.progress = progress

    def invoke(self) -> dict[int, Any]:
        workflow_invocation = self.workflow_invocation
        loop_scope = self.progress.loop_scope
        config = self.trans.app.config
        maximum_duration = getattr(config, "maximum_workflow_invocation_duration", -1)
        if maximum_duration > 0 and workflow_invocation.seconds_since_created > maximum_duration:
            log.debug(
                f"Workflow invocation [{workflow_invocation.id}] exceeded maximum number of seconds allowed for scheduling [{maximum_duration}], failing."
            )
            workflow_invocation.set_state(model.WorkflowInvocation.states.FAILED)
            workflow_invocation.fail_loops()
            # All jobs ran successfully, so we can save now
            self.trans.sa_session.add(workflow_invocation)

            # Not flushing in here, because web controller may create multiple
            # invocations.
            return self.progress.outputs

        if workflow_invocation.history.deleted:
            raise modules.CancelWorkflowEvaluation(
                why=InvocationCancellationHistoryDeleted(
                    reason=CancelReason.history_deleted, history_id=workflow_invocation.history_id
                )
            )

        remaining_steps = self.progress.remaining_steps()
        delayed_steps = False
        max_jobs_per_iteration_reached = False

        # Pre-populate outputs for all input steps so subworkflows can access them
        for step in self.workflow_invocation.workflow.steps:
            if step.is_input_type:
                self.progress._ensure_input_step_outputs_populated(step)

        for step, workflow_invocation_step in remaining_steps:
            max_jobs_to_schedule = self.progress.maximum_jobs_to_schedule_or_none
            if max_jobs_to_schedule is not None and max_jobs_to_schedule <= 0:
                max_jobs_per_iteration_reached = True
                self.progress.more_work = True
                break
            step_delayed = False
            step_timer = ExecutionTimer()
            try:
                self.__check_implicitly_dependent_steps(step)

                if not workflow_invocation_step:
                    workflow_invocation_step = WorkflowInvocationStep()
                    workflow_invocation_step.workflow_invocation = workflow_invocation
                    ensure_object_added_to_session(workflow_invocation_step, object_in_session=workflow_invocation)
                    workflow_invocation_step.workflow_step = step
                    workflow_invocation_step.state = "new"

                    if loop_scope:
                        # Not added to ``steps``, which would load the step records of all rounds.
                        workflow_invocation_step.loop_round = loop_scope.loop_round
                    else:
                        workflow_invocation.steps.append(workflow_invocation_step)
                    self.progress.record_step_invocation(workflow_invocation_step)

                jobs_scheduled_before_step = self.progress.jobs_scheduled_this_iteration
                incomplete_or_none = self._invoke_step(workflow_invocation_step)
                if incomplete_or_none is False:
                    step_delayed = delayed_steps = True
                    workflow_invocation_step.state = "ready"
                    if self.progress.jobs_scheduled_this_iteration > jobs_scheduled_before_step:
                        # The step created jobs but hit the per-iteration cap.
                        # The scheduler only revisits an invocation promptly
                        # when its history or steps changed, and jobs whose
                        # outputs are all filtered out add nothing to the
                        # history, so record the progress on the step.
                        workflow_invocation_step.update_time = now()
                    self.progress.mark_step_outputs_delayed(step, why="Not all jobs scheduled for state.")
                    self.progress.more_work = True
                else:
                    workflow_invocation_step.state = "scheduled"
            except modules.DelayedWorkflowEvaluation as de:
                step_delayed = delayed_steps = True
                if de.step_outputs is None:
                    self.progress.mark_step_outputs_delayed(step, why=de.why)
                else:
                    # Steps after this one may use what it has created so far.
                    self.progress.outputs[step.id] = de.step_outputs
                    if workflow_invocation_step:
                        workflow_invocation_step.state = "ready"
                self.progress.record_delay(de)
            except Exception as e:
                log_function = log.error
                failure_details = []
                if isinstance(e, modules.FailWorkflowEvaluation):
                    if e.why.reason in FAILURE_REASONS_EXPECTED:
                        log_function = log.info
                    failure_details.append(f"reason={e.why.reason}")
                    if hasattr(e.why, "output_name") and e.why.output_name:
                        failure_details.append(f"output_name={e.why.output_name}")
                    if hasattr(e.why, "dependent_workflow_step_id") and e.why.dependent_workflow_step_id:
                        failure_details.append(f"dependent_step_id={e.why.dependent_workflow_step_id}")
                    if hasattr(e.why, "workflow_step_id") and e.why.workflow_step_id:
                        failure_details.append(f"failed_step_id={e.why.workflow_step_id}")
                    if hasattr(e.why, "details") and e.why.details:
                        failure_details.append(f"details={e.why.details}")
                else:
                    failure_details.append(f"{type(e).__name__}: {str(e)}")
                failure_reason = ", ".join(failure_details) if failure_details else "unknown"

                log_function(
                    "Failed to schedule %s for %s, problem occurred on %s. Failure reason: %s",
                    self.workflow_invocation.log_str(),
                    self.workflow_invocation.workflow.log_str(),
                    step.log_str(),
                    failure_reason,
                )
                if isinstance(e, modules.FailWorkflowEvaluation):
                    # If this step is a subworkflow, prepend its ID to the path
                    if step.type == "subworkflow":
                        error_dict = e.why.model_dump()
                        current_path = error_dict.get("workflow_step_index_path") or []
                        current_path.append(step.order_index)
                        error_dict["workflow_step_index_path"] = current_path
                        error_class = type(e.why)
                        e.why = error_class(**error_dict)
                if isinstance(e, MessageException):
                    # This is the highest level at which we can inject the step id
                    # to provide some more context to the exception.
                    raise modules.FailWorkflowEvaluation(
                        why=InvocationUnexpectedFailure(
                            reason=FailureReason.unexpected_failure, details=str(e), workflow_step_id=step.id
                        )
                    )
                raise

            if not step_delayed:
                log.debug(f"Workflow step {step.id} of invocation {workflow_invocation.id} invoked {step_timer}")

        if delayed_steps or max_jobs_per_iteration_reached:
            state = model.WorkflowInvocation.states.READY
        else:
            state = model.WorkflowInvocation.states.SCHEDULED
        self.progress.fully_scheduled = state == model.WorkflowInvocation.states.SCHEDULED
        if loop_scope:
            # One round of a loop body says nothing about the state of the body's invocation.
            return self.progress.outputs
        workflow_invocation.set_state(state)

        # All jobs ran successfully, so we can save now
        self.trans.sa_session.add(workflow_invocation)

        # Not flushing in here, because web controller may create multiple
        # invocations.
        return self.progress.outputs

    def __check_implicitly_dependent_steps(self, step):
        """Method will delay the workflow evaluation if implicitly dependent
        steps (steps dependent but not through an input->output way) are not
        yet complete.
        """
        for input_connection in step.input_connections:
            if input_connection.non_data_connection:
                output_id = input_connection.output_step.id
                self.__check_implicitly_dependent_step(output_id, step.id)

    def __check_implicitly_dependent_step(self, output_id: int, step_id: int):
        step_invocation = self.progress.step_invocation_for_step_id(output_id)

        # No steps created yet - have to delay evaluation.
        if not step_invocation:
            delayed_why = f"depends on step [{output_id}] but that step has not been invoked yet"
            raise modules.DelayedWorkflowEvaluation(why=delayed_why, inherited=True)

        if step_invocation.state != "scheduled":
            delayed_why = f"depends on step [{output_id}] job has not finished scheduling yet"
            raise modules.DelayedWorkflowEvaluation(delayed_why, inherited=True)

        # TODO: Handle implicit dependency on stuff like pause steps.
        for job in step_invocation.jobs:
            # At least one job in incomplete.
            if not job.finished:
                delayed_why = (
                    f"depends on step [{output_id}] but one or more jobs created from that step have not finished yet"
                )
                raise modules.DelayedWorkflowEvaluation(
                    why=delayed_why,
                    dependencies=[SchedulingDependency(DependencyType.JOB, job.id)],
                )

            if job.state != job.states.OK:
                raise modules.FailWorkflowEvaluation(
                    why=InvocationFailureJobFailed(
                        reason=FailureReason.job_failed,
                        job_id=job.id,
                        workflow_step_id=step_id,
                        dependent_workflow_step_id=output_id,
                    )
                )

    def _invoke_step(self, invocation_step: WorkflowInvocationStep) -> bool | None:
        assert invocation_step.workflow_step.module
        try:
            incomplete_or_none = invocation_step.workflow_step.module.execute(
                self.trans,
                self.progress,
                invocation_step,
                use_cached_job=self.progress.use_cached_job,
            )
        finally:
            self.progress.forget_element_identifiers()
        return incomplete_or_none


STEP_OUTPUT_DELAYED = modules.STEP_OUTPUT_DELAYED


class ModuleInjector(Protocol):
    trans: "ProvidesHistoryContext"

    def inject(self, step, step_args=None, steps=None, **kwargs):
        pass

    def inject_all(self, workflow: "Workflow", param_map=None, ignore_tool_missing_exception=True, **kwargs):
        pass

    def compute_runtime_state(self, step, step_args=None):
        pass


def _is_filtered_tool_output(connection: "WorkflowStepConnection") -> bool:
    module = connection.output_step.module
    output_name = connection.output_name
    if output_name is None or not isinstance(module, modules.ToolModule) or not module.tool:
        return False
    output = module.tool.outputs.get(output_name)
    return output is not None and bool(output.filters)


class WorkflowProgress:
    def __init__(
        self,
        workflow_invocation: WorkflowInvocation,
        inputs_by_step_id: dict[int, Any],
        module_injector: ModuleInjector,
        param_map: dict[int, dict[str, Any]],
        jobs_per_scheduling_iteration: int = -1,
        copy_inputs_to_history: bool = False,
        use_cached_job: bool = False,
        replacement_dict: dict[str, str] | None = None,
        subworkflow_collection_info=None,
        when_values=None,
        loop_scope: LoopScope | None = None,
        parent: Optional["WorkflowProgress"] = None,
        expression_workers: ExpressionWorkers | None = None,
    ) -> None:
        self.outputs: dict[int, Any] = {}
        self.loop_scope = loop_scope
        # Runs the expressions of a loop, instead of a worker process for each of them.
        self.expression_worker: ExpressionWorker | None = parent.expression_worker if parent else None
        # Keeps that worker for the next pass.
        self.expression_workers: ExpressionWorkers | None = parent.expression_workers if parent else expression_workers
        # The invocation that the monitor scheduled in this pass.
        self.scheduled_invocation_id: int | None = parent.scheduled_invocation_id if parent else workflow_invocation.id
        # Whether only the parent invocation's step can schedule this invocation, and not the monitor.
        self.scheduled_by_parent: bool = loop_scope is not None or (parent is not None and parent.scheduled_by_parent)
        # Whether the last pass scheduled all steps.
        self.fully_scheduled = False
        self._step_invocations: dict[int, WorkflowInvocationStep] | None = None
        self._round_values: dict[int, WorkflowInvocationOutputValue] = {}
        self._identified_datasets: list[model.HistoryDatasetAssociation] = []
        self.tracked_dependencies: set[SchedulingDependency] = set()
        self.untracked_delays: list[str] = []
        self.more_work = False
        self.module_injector = module_injector
        self.workflow_invocation: WorkflowInvocation = workflow_invocation
        self.inputs_by_step_id = inputs_by_step_id
        self.param_map = param_map
        self.jobs_per_scheduling_iteration = jobs_per_scheduling_iteration
        self.jobs_scheduled_this_iteration = 0
        self.copy_inputs_to_history = copy_inputs_to_history
        self.use_cached_job = use_cached_job
        self.replacement_dict = replacement_dict or {}
        self.runtime_replacements: dict[str, str] = {}
        self.subworkflow_collection_info = subworkflow_collection_info
        self.subworkflow_structure = subworkflow_collection_info.structure if subworkflow_collection_info else None
        self.when_values = when_values

    @property
    def maximum_jobs_to_schedule_or_none(self) -> int | None:
        if self.jobs_per_scheduling_iteration > 0:
            return self.jobs_per_scheduling_iteration - self.jobs_scheduled_this_iteration
        else:
            return None

    def record_executed_job_count(self, job_count: int) -> None:
        self.jobs_scheduled_this_iteration += job_count

    def remaining_steps(
        self,
    ) -> list[tuple["WorkflowStep", WorkflowInvocationStep | None]]:
        steps = self.workflow_invocation.workflow.steps
        if self.loop_scope:
            return self._remaining_steps_of_round(steps, self.loop_scope)
        # Previously computed and persisted step states.
        step_states = self.workflow_invocation.step_states_by_step_id()

        # TODO: Wouldn't a generator be much better here so we don't have to reason about
        # steps we are no where near ready to schedule?
        remaining_steps = []
        step_invocations_by_id = self.step_invocations_by_step_id()
        self.module_injector.inject_all(self.workflow_invocation.workflow, param_map=self.param_map)
        for step in steps:
            step_id = step.id
            self._prepare_step(step, step_states)

            invocation_step = step_invocations_by_id.get(step_id, None)
            if invocation_step and invocation_step.state == "scheduled":
                self._recover_mapping(invocation_step)
            else:
                remaining_steps.append((step, invocation_step))
        return remaining_steps

    def _prepare_step(self, step: "WorkflowStep", step_states: dict[int, Any]) -> None:
        step_id = step.id
        step_args = self.param_map.get(step_id, {})
        self.module_injector.compute_runtime_state(step, step_args=step_args)
        if step_id not in step_states:
            # Can this ever happen?
            public_message = f"Workflow invocation has no step state for step {step.order_index + 1}"
            log.error(f"{public_message}. State is known for these step ids: {list(step_states.keys())}.")
            raise MessageException(public_message)
        runtime_state = step_states[step_id].value
        assert step.module
        step.state = step.module.decode_runtime_state(step, runtime_state)

    def _remaining_steps_of_round(
        self, steps: "list[WorkflowStep]", loop_scope: LoopScope
    ) -> list[tuple["WorkflowStep", WorkflowInvocationStep | None]]:
        workflow = self.workflow_invocation.workflow
        # The steps of a loop body have the same state in every round.
        prepared_for, _ = loop_scope.prepared.get(workflow.id, (None, None))
        if prepared_for != self.workflow_invocation.id:
            step_states = self.workflow_invocation.step_states_by_step_id()
            self.module_injector.inject_all(workflow, param_map=self.param_map)
            for step in steps:
                self._prepare_step(step, step_states)
            # A commit in the middle of the pass expires ``workflow.steps``; the modules are lost with the steps.
            loop_scope.prepared[workflow.id] = (self.workflow_invocation.id, list(steps))
        session = self.module_injector.trans.sa_session
        self._round_values = {
            value.workflow_step_id: value
            for value in session.scalars(
                select(WorkflowInvocationOutputValue).where(
                    WorkflowInvocationOutputValue.workflow_invocation_id == self.workflow_invocation.id,
                    WorkflowInvocationOutputValue.loop_round_id == loop_scope.loop_round.id,
                )
            )
        }
        remaining_steps = []
        step_invocations_by_id = self.step_invocations_by_step_id()
        for step in steps:
            invocation_step = step_invocations_by_id.get(step.id)
            if invocation_step and invocation_step.state == "scheduled":
                self._recover_mapping(invocation_step)
            else:
                remaining_steps.append((step, invocation_step))
        return remaining_steps

    def step_invocations_by_step_id(self) -> dict[int, WorkflowInvocationStep]:
        """Return the step records of the invocation, or of the round of a loop body."""
        if not self.loop_scope:
            return self.workflow_invocation.step_invocations_by_step_id()
        if self._step_invocations is None:
            statement = (
                select(WorkflowInvocationStep)
                .where(
                    WorkflowInvocationStep.workflow_invocation_id == self.workflow_invocation.id,
                    WorkflowInvocationStep.loop_round_id == self.loop_scope.loop_round.id,
                )
                .options(
                    selectinload(WorkflowInvocationStep.output_datasets),
                    selectinload(WorkflowInvocationStep.output_dataset_collections),
                )
            )
            session = self.module_injector.trans.sa_session
            self._step_invocations = {record.workflow_step_id: record for record in session.scalars(statement)}
        return self._step_invocations

    def step_invocation_for_step_id(self, step_id: int) -> WorkflowInvocationStep | None:
        if self.loop_scope:
            return self.step_invocations_by_step_id().get(step_id)
        return self.workflow_invocation.step_invocation_for_step_id(step_id)

    def record_step_invocation(self, invocation_step: WorkflowInvocationStep) -> None:
        if self.loop_scope:
            self.step_invocations_by_step_id()[invocation_step.workflow_step.id] = invocation_step

    def element_identifier(self, step_id: int) -> str | None:
        """Return the identifier with which tools see the datasets of a step, in the body of a mapped-over loop.

        As if the tools were mapped over the samples of the loop.
        """
        if not self.loop_scope:
            return None
        return self.loop_scope.input_identifiers.get(step_id, self.loop_scope.element_identifier)

    def forget_element_identifiers(self) -> None:
        """Take the identifiers off the datasets again, which other steps see with another one or none."""
        for hda in self._identified_datasets:
            if hasattr(hda, "element_identifier"):
                del hda.element_identifier
        self._identified_datasets.clear()

    def replacement_for_input(
        self,
        trans: "ProvidesHistoryContext",
        step: "WorkflowStep",
        input_dict: modules.InputDescription,
        require_ready: bool = False,
    ) -> modules.StepInputReplacement:
        replacement: modules.StepInputReplacement = NO_REPLACEMENT
        prefixed_name = input_dict["name"]
        multiple = input_dict["multiple"]
        is_data = input_dict["input_type"] in ["dataset", "dataset_collection"]
        optional = input_dict.get("optional", False)
        if prefixed_name in step.input_connections_by_name:
            connection = step.input_connections_by_name[prefixed_name]
            if input_dict["input_type"] == "dataset" and multiple:
                temp = [
                    self.replacement_for_connection(c, require_ready=require_ready, optional=optional)
                    for c in connection
                ]
                temp = [r for r in temp if r is not NO_REPLACEMENT]
                # If replacement is just one dataset collection, replace tool
                # input_dict with dataset collection - tool framework will extract
                # datasets properly.
                if len(temp) == 1:
                    if isinstance(temp[0], model.HistoryDatasetCollectionAssociation):
                        replacement = temp[0]
                    else:
                        replacement = temp
                elif temp:
                    replacement = temp
            else:
                replacement = self.replacement_for_connection(
                    connection[0], is_data=is_data, require_ready=require_ready, optional=optional
                )
        elif (
            step.state
            and (state_input := get_path(step.state.inputs, nested_key_to_path(prefixed_name), None))
            and not is_runtime_value(state_input)
        ):
            # workflow submitted with step parameters populates state directly
            # via populate_module_and_state
            replacement = state_input
        else:
            replacement = self.replacement_for_step_input_default(trans, step, prefixed_name, is_data=is_data)
        return replacement

    def replacement_for_step_input_default(
        self, trans: "ProvidesHistoryContext", step: "WorkflowStep", input_name: str | None, is_data: bool
    ) -> modules.StepInputReplacement:
        """Return the default set on ``step``'s input ``input_name``, or ``NO_REPLACEMENT``."""
        step_input = step.inputs_by_name.get(input_name)
        if not step_input or not step_input.default_value_set:
            return NO_REPLACEMENT
        if is_data:
            assert trans.history is not None
            return raw_to_galaxy(trans.app, trans.history, step_input.default_value)
        return step_input.default_value

    def replacement_for_connection(
        self,
        connection: "WorkflowStepConnection",
        is_data: bool = True,
        require_ready: bool = False,
        optional: bool = False,
    ):
        output_step_id = connection.output_step.id
        output_name = connection.output_name
        if output_step_id not in self.outputs:
            raise modules.FailWorkflowEvaluation(
                why=InvocationFailureOutputNotFound(
                    reason=FailureReason.output_not_found,
                    workflow_step_id=connection.input_step_id,
                    output_name=output_name,
                    dependent_workflow_step_id=output_step_id,
                )
            )
        step_outputs = self.outputs[output_step_id]
        if step_outputs is STEP_OUTPUT_DELAYED:
            delayed_why = f"dependent step [{output_step_id}] delayed, so this step must be delayed"
            raise modules.DelayedWorkflowEvaluation(why=delayed_why, inherited=True)
        try:
            replacement = step_outputs[output_name]
            if replacement is STEP_OUTPUT_DELAYED:
                delayed_why = f"output [{output_name}] of step [{output_step_id}] has not been created yet"
                raise modules.DelayedWorkflowEvaluation(why=delayed_why, inherited=True)
        except KeyError:
            if optional and _is_filtered_tool_output(connection):
                # The tool's output filter left this output uncreated. An optional
                # input treats that like an unconnected input.
                return NO_REPLACEMENT
            raise modules.FailWorkflowEvaluation(
                why=InvocationFailureOutputNotFound(
                    reason=FailureReason.output_not_found,
                    workflow_step_id=connection.input_step_id,
                    output_name=output_name,
                    dependent_workflow_step_id=output_step_id,
                )
            )
        if isinstance(replacement, NoReplacement):
            return NO_REPLACEMENT
        if isinstance(replacement, MutableMapping) and replacement.get("__class__") == "NoReplacement":
            return NO_REPLACEMENT
        if isinstance(replacement, model.HistoryDatasetCollectionAssociation):
            modules.wait_for_elements(replacement, connection.input_step_id, output_step_id)

        if isinstance(replacement, model.HistoryDatasetAssociation):
            element_identifier = self.element_identifier(output_step_id)
            if element_identifier is not None:
                replacement.element_identifier = element_identifier  # type: ignore[attr-defined]
                self._identified_datasets.append(replacement)

        if isinstance(replacement, model.DatasetCollection):
            raise NotImplementedError
        # Data connections normally don't wait - the job queue orders them. Modules that
        # read or mutate data while scheduling opt in with require_ready.
        if (not is_data or require_ready) and isinstance(
            replacement, (model.HistoryDatasetAssociation, model.HistoryDatasetCollectionAssociation)
        ):

            def not_yet_available(dataset_instance: model.DatasetInstance) -> bool:
                return dataset_instance.is_pending_or_paused if require_ready else dataset_instance.is_pending

            if isinstance(replacement, model.HistoryDatasetAssociation):
                if not_yet_available(replacement):
                    raise modules.DelayedWorkflowEvaluation(
                        dependencies=[
                            SchedulingDependency(DependencyType.HDA, replacement.id, dataset_readiness(replacement))
                        ]
                    )
                if not is_data and not replacement.is_ok:
                    raise modules.FailWorkflowEvaluation(
                        why=InvocationFailureDatasetFailed(
                            reason=FailureReason.dataset_failed,
                            hda_id=replacement.id,
                            workflow_step_id=connection.input_step_id,
                            dependent_workflow_step_id=output_step_id,
                        )
                    )
            else:
                if not replacement.collection.populated:
                    raise modules.DelayedWorkflowEvaluation(
                        dependencies=unpopulated_collection_dependencies(replacement.collection)
                    )
                pending = False
                pending_dataset_instance = None
                for dataset_instance in replacement.dataset_instances:
                    if not_yet_available(dataset_instance):
                        pending = True
                        pending_dataset_instance = dataset_instance
                    elif not is_data and not dataset_instance.is_ok:
                        raise modules.FailWorkflowEvaluation(
                            why=InvocationFailureDatasetFailed(
                                reason=FailureReason.dataset_failed,
                                hda_id=dataset_instance.id,
                                workflow_step_id=connection.input_step_id,
                                dependent_workflow_step_id=output_step_id,
                            )
                        )
                if pending:
                    assert pending_dataset_instance is not None
                    raise modules.DelayedWorkflowEvaluation(
                        dependencies=[
                            SchedulingDependency(
                                DependencyType.HDA,
                                pending_dataset_instance.id,
                                dataset_readiness(pending_dataset_instance),
                            )
                        ]
                    )

        return replacement

    def get_replacement_workflow_output(self, workflow_output: "WorkflowOutput"):
        step = workflow_output.workflow_step
        output_name = workflow_output.output_name
        step_outputs = self.outputs[step.id]
        if step_outputs is STEP_OUTPUT_DELAYED or step_outputs[output_name] is STEP_OUTPUT_DELAYED:
            delayed_why = f"depends on workflow output [{output_name}] but that output has not been created yet"
            raise modules.DelayedWorkflowEvaluation(why=delayed_why, inherited=True)
        else:
            return step_outputs[output_name]

    def set_outputs_for_input(
        self,
        invocation_step: WorkflowInvocationStep,
        outputs: dict[str, Any] | None = None,
        already_persisted: bool = False,
    ) -> None:
        step = invocation_step.workflow_step

        if outputs is None:
            outputs = {}

        # Check if we have a pre-populated value from _ensure_input_step_outputs_populated
        # This takes precedence over values from step.state.inputs for input steps
        # Only use pre-populated values when inputs_by_step_id was available during pre-population
        if step.is_input_type and self.inputs_by_step_id and step.id in self.outputs:
            pre_populated = self.outputs.get(step.id)
            if isinstance(pre_populated, dict) and "output" in pre_populated:
                outputs["output"] = pre_populated["output"]

        # Output not yet set
        if "output" not in outputs:
            if self.inputs_by_step_id:
                step_id = step.id
                if step_id not in self.inputs_by_step_id:
                    default_value = step.get_input_default_value(NO_REPLACEMENT)
                    outputs["output"] = default_value
                elif self.inputs_by_step_id[step_id] is not None or "output" not in outputs:
                    outputs["output"] = self.inputs_by_step_id[step_id]
            else:
                # When inputs_by_step_id is None (e.g., during recovery), use default
                outputs["output"] = step.get_input_default_value(NO_REPLACEMENT)

        if step.label and step.type == "parameter_input" and "output" in outputs:
            output_value = outputs["output"]
            if output_value is not NO_REPLACEMENT:
                self.runtime_replacements[step.label] = str(modules.replace_expression_json_dataset(output_value, step))
        invocation = invocation_step.workflow_invocation
        # In a loop body, the inputs of a round are on the step records of the round's input steps.
        if not self.loop_scope and not invocation.has_input_for_step(step.id):
            content = outputs.get("output", NO_REPLACEMENT)
            if content is not NO_REPLACEMENT:
                log.debug("Adding input for step %s: %s", step.id, content)
                invocation.add_input(content, step.id)
        self.set_step_outputs(invocation_step, outputs, already_persisted=already_persisted)

    def effective_replacement_dict(self):
        replacement_dict = {}
        for key, value in self.replacement_dict.items():
            replacement_dict[key] = value
        for key, value in self.runtime_replacements.items():
            if key not in replacement_dict:
                replacement_dict[key] = value
        return replacement_dict

    def set_step_outputs(
        self, invocation_step: WorkflowInvocationStep, outputs: dict[str, Any], already_persisted: bool = False
    ) -> None:
        step = invocation_step.workflow_step
        output_value = self._round_values.get(step.id) if self.loop_scope else invocation_step.output_value
        if output_value:
            assert output_value.workflow_output and output_value.workflow_output.output_name
            outputs[output_value.workflow_output.output_name] = output_value.value
        self.outputs[step.id] = outputs
        if not already_persisted:
            for output_name, output_object in outputs.items():
                if hasattr(output_object, "history_content_type"):
                    invocation_step.add_output(output_name, output_object)
                    if self.loop_scope and self.loop_scope.element_identifier is not None and not step.is_input_type:
                        # As the elements of a mapped-over step.
                        output_object.visible = False
            for workflow_output in step.workflow_outputs:
                assert workflow_output.output_name
                output_name = workflow_output.output_name
                if output_name not in outputs:
                    invocation_step.workflow_invocation.add_message(
                        InvocationWarningWorkflowOutputNotFound(
                            reason=WarningReason.workflow_output_not_found,
                            workflow_step_id=step.id,
                            output_name=output_name,
                        )
                    )
                    message = f"Failed to find expected workflow output [{output_name}] in step outputs [{outputs}]"
                    log.debug(message)
                    continue
                output = outputs[output_name]
                self._record_workflow_output(
                    step,
                    workflow_output,
                    output=output,
                )

    def add_step_outputs(self, invocation_step: WorkflowInvocationStep, outputs: dict[str, Any]) -> None:
        """Record outputs of a step that creates its outputs at different times."""
        step = invocation_step.workflow_step
        for output_name, output_object in outputs.items():
            if hasattr(output_object, "history_content_type"):
                invocation_step.add_output(output_name, output_object)
        for workflow_output in step.workflow_outputs:
            if workflow_output.output_name in outputs and not self._has_output_value(workflow_output):
                self._record_workflow_output(step, workflow_output, outputs[workflow_output.output_name])

    def _has_output_value(self, workflow_output: "WorkflowOutput") -> bool:
        statement = select(WorkflowInvocationOutputValue.id).where(
            WorkflowInvocationOutputValue.workflow_invocation_id == self.workflow_invocation.id,
            WorkflowInvocationOutputValue.workflow_output_id == workflow_output.id,
            WorkflowInvocationOutputValue.loop_round_id == (self.loop_scope.loop_round.id if self.loop_scope else None),
        )
        return self.module_injector.trans.sa_session.scalar(statement.limit(1)) is not None

    def _record_workflow_output(self, step: "WorkflowStep", workflow_output: "WorkflowOutput", output: Any) -> None:
        if output is NO_REPLACEMENT:
            output = {"__class__": "NoReplacement"}
        if self.loop_scope:
            # Datasets and collections are on the step record; the invocation's outputs are those of the loop.
            if not hasattr(output, "history_content_type"):
                output_value = WorkflowInvocationOutputValue(
                    workflow_invocation_id=self.workflow_invocation.id,
                    workflow_step_id=step.id,
                    workflow_output_id=workflow_output.id,
                    loop_round_id=self.loop_scope.loop_round.id,
                    value=output,
                )
                self.module_injector.trans.sa_session.add(output_value)
            return
        self.workflow_invocation.add_output(workflow_output, step, output)

    def mark_step_outputs_delayed(self, step: "WorkflowStep", why: str | None = None) -> None:
        if why:
            message = f"Marking step {step.id} outputs of invocation {self.workflow_invocation.id} delayed ({why})"
            log.debug(message)
        self.outputs[step.id] = STEP_OUTPUT_DELAYED

    def _subworkflow_invocation(self, step: "WorkflowStep") -> WorkflowInvocation:
        workflow_invocation = self.workflow_invocation
        subworkflow_invocation = workflow_invocation.get_subworkflow_invocation_for_step(step)
        if subworkflow_invocation is None:
            assert step.order_index
            raise MessageException(f"Failed to find persisted subworkflow invocation for step [{step.order_index + 1}]")
        return subworkflow_invocation

    def _ensure_input_step_outputs_populated(self, step: "WorkflowStep") -> None:
        """Pre-populate outputs for input steps that haven't executed yet.

        Input steps have no dependencies, so their output value can be determined
        immediately. This allows subworkflows to access parent input values before
        the input step formally executes.
        """
        if not step.is_input_type or step.id in self.outputs:
            return

        # Check if step already executed - if so, skip pre-population
        step_invocations = self.step_invocations_by_step_id()
        if step.id in step_invocations:
            invocation_step = step_invocations[step.id]
            if invocation_step.state == "scheduled":
                return

        # Determine output value from inputs_by_step_id or default
        outputs = {}
        if step.id not in self.inputs_by_step_id:
            default_value = step.get_input_default_value(NO_REPLACEMENT)
            # For parameter_input steps, unwrap {"src": "json", "value": X}
            # dicts to just X — matching the unwrap logic in
            # InputParameterModule.get_input_value().
            if step.type == "parameter_input" and isinstance(default_value, dict):
                default_value = default_value.get("value", default_value)
            outputs["output"] = default_value
        else:
            outputs["output"] = self.inputs_by_step_id[step.id]

        self.outputs[step.id] = outputs

    def subworkflow_invoker(
        self,
        trans: "WorkRequestContext",
        step: "WorkflowStep",
        use_cached_job: bool = False,
        subworkflow_collection_info=None,
        when_values=None,
        value_from_values: dict[str | None, Any] | None = None,
    ) -> WorkflowInvoker:
        subworkflow_invocation = self._subworkflow_invocation(step)
        subworkflow_invocation.handler = self.workflow_invocation.handler
        # The monitor would schedule the invocation without its round, or without what it is mapped over,
        # and a loop would then run other samples.
        scheduled_by_parent = self.scheduled_by_parent or bool(
            subworkflow_collection_info and step.subworkflow and workflow_has_loop(step.subworkflow)
        )
        loop_scope = self.loop_scope
        if loop_scope:
            identifiers = {
                connection.input_subworkflow_step_id: self.element_identifier(connection.output_step_id)
                for connection in step.input_connections
                if connection.input_subworkflow_step_id is not None
            }
            loop_scope = replace(loop_scope, input_identifiers=identifiers)
        if not scheduled_by_parent:
            subworkflow_invocation.scheduler = self.workflow_invocation.scheduler
        workflow_run_config = workflow_request_to_run_config(subworkflow_invocation, use_cached_job)
        subworkflow_progress = self.subworkflow_progress(
            subworkflow_invocation,
            step,
            workflow_run_config.param_map,
            subworkflow_collection_info=subworkflow_collection_info,
            when_values=when_values,
            value_from_values=value_from_values,
            loop_scope=loop_scope,
        )
        subworkflow_progress.scheduled_by_parent = scheduled_by_parent
        subworkflow_invocation = subworkflow_progress.workflow_invocation
        return WorkflowInvoker(
            trans,
            workflow=subworkflow_invocation.workflow,
            workflow_run_config=workflow_run_config,
            progress=subworkflow_progress,
        )

    def subworkflow_progress(
        self,
        subworkflow_invocation: WorkflowInvocation,
        step: "WorkflowStep",
        param_map: dict,
        subworkflow_collection_info=None,
        when_values=None,
        input_overrides: dict[int, Any] | None = None,
        value_from_values: dict[str | None, Any] | None = None,
        loop_scope: LoopScope | None = None,
        jobs_per_scheduling_iteration: int = -1,
    ) -> "WorkflowProgress":
        """Build the progress of ``step``'s subworkflow.

        ``value_from_values`` holds the results of ``step``'s input ``value_from`` expressions by
        input name; they replace what the matching subworkflow inputs would otherwise receive.
        """
        subworkflow = subworkflow_invocation.workflow
        if disconnected_input_steps := modules.disconnected_required_subworkflow_inputs(step, subworkflow):
            raise modules.FailWorkflowEvaluation(
                InvocationUnexpectedFailure(
                    reason=FailureReason.unexpected_failure,
                    workflow_step_id=step.id,
                    details=modules.disconnected_subworkflow_inputs_message(disconnected_input_steps),
                )
            )
        subworkflow_inputs = {}
        for input_subworkflow_step in subworkflow.input_steps:
            subworkflow_step_id = input_subworkflow_step.id
            if input_overrides and subworkflow_step_id in input_overrides:
                subworkflow_inputs[subworkflow_step_id] = input_overrides[subworkflow_step_id]
                continue
            input_connections = step.input_connections
            for input_connection in input_connections:
                if input_connection.input_subworkflow_step_id == subworkflow_step_id:
                    is_parameter = input_subworkflow_step.type == "parameter_input"
                    is_data = input_connection.output_step.type != "parameter_input" and not is_parameter
                    replacement = self.replacement_for_connection(
                        input_connection,
                        is_data=is_data,
                    )
                    if is_parameter and input_subworkflow_step.label:
                        # Read expression.json now so an unreadable file delays this step,
                        # not just the inner input step while other inner steps run. The
                        # value is discarded; the labeled inner input step stores it.
                        modules.replace_expression_json_dataset(replacement, step)
                    subworkflow_inputs[subworkflow_step_id] = replacement
                    break
            else:
                default = modules.subworkflow_input_default(step, input_subworkflow_step)
                if default is not NO_REPLACEMENT:
                    subworkflow_inputs[subworkflow_step_id] = default
            if value_from_values and input_subworkflow_step.label in value_from_values:
                subworkflow_inputs[subworkflow_step_id] = value_from_values[input_subworkflow_step.label]

        return WorkflowProgress(
            subworkflow_invocation,
            subworkflow_inputs,
            self.module_injector,
            param_map=param_map,
            jobs_per_scheduling_iteration=jobs_per_scheduling_iteration,
            use_cached_job=self.use_cached_job,
            replacement_dict=self.replacement_dict,
            subworkflow_collection_info=subworkflow_collection_info,
            when_values=when_values,
            loop_scope=loop_scope,
            parent=self,
        )

    def execute_loop(
        self,
        trans: "WorkRequestContext",
        invocation_step: WorkflowInvocationStep,
        collection_info: "MatchingCollections | None",
        body_inputs: "list[modules.InputDescription]",
        use_cached_job: bool = False,
    ) -> None:
        loop_run = LoopRun(trans, self, invocation_step, collection_info, body_inputs, use_cached_job=use_cached_job)
        if self.expression_worker:
            loop_run.run()
            return
        # One worker for the loops of the invocation that the monitor scheduled and the subworkflows inside
        # them: their expressions are all those of one workflow, run for one user.
        with (
            self.expression_workers.lease(self.scheduled_invocation_id)
            if self.expression_workers
            else contextlib.closing(ExpressionWorker())
        ) as self.expression_worker:
            try:
                loop_run.run()
            finally:
                self.expression_worker = None

    def loop_round_invoker(
        self,
        trans: "WorkRequestContext",
        step: "WorkflowStep",
        subworkflow_invocation: WorkflowInvocation,
        loop_scope: LoopScope,
        input_overrides: dict[int, Any],
        when_values: list[bool | None] | None,
        use_cached_job: bool = False,
    ) -> WorkflowInvoker:
        """Return the invoker of one round of a loop step."""
        workflow_run_config = workflow_request_to_run_config(subworkflow_invocation, use_cached_job)
        remaining_jobs = self.maximum_jobs_to_schedule_or_none
        progress = self.subworkflow_progress(
            subworkflow_invocation,
            step,
            workflow_run_config.param_map,
            when_values=when_values,
            input_overrides=input_overrides,
            loop_scope=loop_scope,
            jobs_per_scheduling_iteration=-1 if remaining_jobs is None else remaining_jobs,
        )
        return WorkflowInvoker(
            trans,
            workflow=subworkflow_invocation.workflow,
            workflow_run_config=workflow_run_config,
            progress=progress,
        )

    def invocation_stopping(self, trans: "WorkRequestContext") -> bool:
        # Cancelling only sets the state; read it again so a cancel that arrived during
        # this scheduling pass is seen before another round is created.
        state = trans.sa_session.scalar(
            select(WorkflowInvocation.state).where(WorkflowInvocation.id == self.scheduled_invocation_id)
        )
        return state in (
            WorkflowInvocation.states.CANCELLING,
            WorkflowInvocation.states.CANCELLED,
            WorkflowInvocation.states.FAILED,
        )

    def raw_to_galaxy(self, value: dict):
        trans = self.module_injector.trans
        assert trans.history is not None
        return raw_to_galaxy(trans.app, trans.history, value)

    def _recover_mapping(self, step_invocation: WorkflowInvocationStep) -> None:
        assert step_invocation.workflow_step.module
        try:
            step_invocation.workflow_step.module.recover_mapping(step_invocation, self)
        except modules.DelayedWorkflowEvaluation as de:
            self.mark_step_outputs_delayed(step_invocation.workflow_step, de.why)
            self.record_delay(de)

    def record_delay(self, delay: modules.DelayedWorkflowEvaluation) -> None:
        if delay.dependencies:
            self.tracked_dependencies.update(delay.dependencies)
        elif not delay.inherited:
            self.untracked_delays.append(delay.why or "no reason given")

    def record_subworkflow_delays(self, subworkflow_progress: "WorkflowProgress") -> None:
        self.tracked_dependencies.update(subworkflow_progress.tracked_dependencies)
        self.untracked_delays.extend(subworkflow_progress.untracked_delays)
        self.more_work = self.more_work or subworkflow_progress.more_work

    def scheduling_dependencies(self) -> SchedulingDependencies:
        return SchedulingDependencies(
            tracked=frozenset(self.tracked_dependencies),
            untracked=tuple(self.untracked_delays),
            more_work=self.more_work,
        )


__all__ = ("queue_invoke", "WorkflowRunConfig")
