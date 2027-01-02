"""
Once state information has been calculated, handle actually executing tools
from various states, tracking results, and building implicit dataset
collections from matched collections.
"""

import collections
import logging
import typing
from abc import abstractmethod
from collections.abc import (
    Callable,
    Sequence,
)
from typing import (
    Any,
    NamedTuple,
    TypeAlias,
)

from boltons.iterutils import remap
from packaging.version import Version
from sqlalchemy import select

from galaxy import model
from galaxy.datatypes.data import DatatypeConverterNotFoundException
from galaxy.exceptions import (
    ToolInputsNotOKException,
    ToolInputsNotReadyException,
)
from galaxy.job_execution.actions.post import ActionBox
from galaxy.model import (
    RunNotificationRequest,
    ToolExecution,
    ToolRequest,
)
from galaxy.model.dataset_collections.matching import MatchingCollections
from galaxy.model.dataset_collections.structure import (
    get_collection,
    get_structure,
    tool_output_to_structure,
)
from galaxy.schema.credentials import CredentialsContext
from galaxy.tool_util.parameters.convert import replace_batches_with_job_values
from galaxy.tool_util.parameters.state import (
    JobInternalToolState,
    RequestInternalDereferencedToolState,
)
from galaxy.tool_util.parser import ToolOutputCollectionPart
from galaxy.tools.execution_helpers import (
    filter_output,
    implicitly_converted_dataset,
    on_text_for_dataset_and_collections,
    ToolExecutionCache,
    UNRESOLVED_EXTENSIONS,
)
from galaxy.tools.job_parameters import DATA_MANAGER_MODE
from galaxy.tools.output_planning import ImplicitOutputPlan
from galaxy.tools.parameters import visit_input_values
from galaxy.tools.parameters.basic import DataToolParameter
from galaxy.tools.parameters.workflow_utils import (
    is_runtime_value,
    NO_REPLACEMENT,
)
from galaxy.util.json import swap_inf_nan
from galaxy.workflow.scheduling_dependencies import (
    ToolInputsNotReadyWithDependencies,
    unpopulated_collection_dependencies,
)
from ._types import (
    ToolRequestT,
    ToolStateJobInstancePopulatedT,
)

if typing.TYPE_CHECKING:
    from galaxy.managers.context import ProvidesHistoryContext
    from galaxy.tools import Tool

log = logging.getLogger(__name__)

SINGLE_EXECUTION_SUCCESS_MESSAGE = "Tool ${tool_id} created job ${job_id}"
BATCH_EXECUTION_MESSAGE = "Created ${job_count} job(s) for tool ${tool_id} request"


CompletedJobsT = dict[int, model.Job | None]
JobCallbackT: TypeAlias = Callable
SetJobParamsT: TypeAlias = Callable[[dict[str, Any]], None]
WorkflowResourceParametersT = dict[str, Any]
DatasetCollectionElementsSliceT = dict[str, model.DatasetCollectionElement]
DEFAULT_USE_CACHED_JOB = False
# Raised before a conversion job is created.
CONVERSION_NOT_POSSIBLE_EXCEPTIONS = (
    model.NoConverterException,
    model.ConverterDependencyException,
    DatatypeConverterNotFoundException,
)
DEFAULT_PREFERRED_OBJECT_STORE_ID: str | None = None
DEFAULT_RERUN_REMAP_JOB_ID: int | None = None
DEFAULT_JOB_CALLBACK: JobCallbackT | None = None
DEFAULT_DATASET_COLLECTION_ELEMENTS: DatasetCollectionElementsSliceT | None = None
DEFAULT_SET_OUTPUT_HID: bool = True


class PartialJobExecution(Exception):
    def __init__(self, execution_tracker: "ExecutionTracker"):
        self.execution_tracker = execution_tracker


class MappingParameters(NamedTuple):
    # the raw request - might correspond to multiple jobs
    param_template: ToolRequestT
    # parameters corresponding to individual job
    param_combinations: list[ToolStateJobInstancePopulatedT]
    # schema driven parameters
    # model validated tool request - might correspond to multiple jobs
    validated_param_template: RequestInternalDereferencedToolState | None = None
    # validated job parameters for individual jobs
    validated_param_combinations: list[JobInternalToolState] | None = None

    def ensure_validated(self):
        assert self.validated_param_template is not None
        assert self.validated_param_combinations is not None

    def example_params(self, trans: "ProvidesHistoryContext") -> ToolStateJobInstancePopulatedT:
        """Representative per-job params for output-structure determination.

        Normally returns ``param_combinations[0]``. When the request
        produces zero jobs (e.g. mapping over an empty collection),
        falls back to a resolved copy of ``param_template``: batch
        wrappers and raw ``{"src", "id"}`` refs are replaced with
        HDCA/DCE ORM objects. Raises :class:`~galaxy.exceptions.ToolInputsNotReadyException`
        if a referenced collection exists but is not populated yet, so
        the scheduler retries instead of surfacing the cryptic
        "Referenced input parameter is not a collection." error.
        """
        if self.param_combinations:
            return self.param_combinations[0]
        return _resolve_template(self.param_template, trans)


def _resolve_template(template: ToolRequestT, trans: "ProvidesHistoryContext") -> ToolStateJobInstancePopulatedT:
    return {key: _resolve_template_value(value, trans) for key, value in template.items()}


def _resolve_template_value(value: Any, trans: "ProvidesHistoryContext") -> Any:
    if isinstance(value, dict):
        values = value.get("values")
        if (
            isinstance(values, list)
            and values
            and isinstance(values[0], dict)
            and "src" in values[0]
            and "id" in values[0]
        ):
            return _resolve_collection_ref(values[0], trans, raw_fallback=value)
        if "src" in value and "id" in value:
            return _resolve_collection_ref(value, trans, raw_fallback=value)
        return {k: _resolve_template_value(v, trans) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_template_value(v, trans) for v in value]
    return value


def _resolve_collection_ref(
    ref: dict[str, Any],
    trans: "ProvidesHistoryContext",
    raw_fallback: Any,
) -> model.HistoryDatasetCollectionAssociation | model.DatasetCollectionElement | Any:
    src = ref.get("src")
    rid = ref.get("id")
    if rid is None or src not in ("hdca", "dce"):
        return raw_fallback
    decoded = rid if isinstance(rid, int) else trans.security.decode_id(rid)
    sa_session = trans.sa_session
    if src == "hdca":
        hdca = sa_session.get(model.HistoryDatasetCollectionAssociation, decoded)
        if hdca is None:
            return raw_fallback
        if not hdca.collection.populated_optimized:
            raise ToolInputsNotReadyWithDependencies(
                "An input collection is not populated.",
                dependencies=unpopulated_collection_dependencies(hdca.collection),
            )
        return hdca
    dce = sa_session.get(model.DatasetCollectionElement, decoded)
    if dce is None or dce.child_collection is None:
        return raw_fallback
    if not dce.child_collection.populated_optimized:
        raise ToolInputsNotReadyWithDependencies(
            "An input collection is not populated.",
            dependencies=unpopulated_collection_dependencies(dce.child_collection),
        )
    return dce


def execute_async(
    trans: "ProvidesHistoryContext",
    tool: "Tool",
    mapping_params: MappingParameters,
    history: model.History,
    tool_request: ToolRequest,
    completed_jobs: CompletedJobsT | None = None,
    rerun_remap_job_id: int | None = None,
    preferred_object_store_id: str | None = None,
    credentials_context: CredentialsContext | None = None,
    collection_info: MatchingCollections | None = None,
    workflow_invocation_uuid: str | None = None,
    invocation_step: model.WorkflowInvocationStep | None = None,
    max_num_jobs: int | None = None,
    job_callback: Callable | None = None,
    workflow_resource_parameters: dict[str, Any] | None = None,
    validate_outputs: bool = False,
    post_job_actions: list[model.PostJobAction] | None = None,
) -> "ExecutionTracker":
    """The tool request/async version of execute."""
    completed_jobs = completed_jobs or {}
    mapping_params.ensure_validated()
    return _execute(
        trans,
        tool,
        mapping_params,
        history,
        tool_request,
        rerun_remap_job_id,
        preferred_object_store_id,
        credentials_context,
        collection_info,
        workflow_invocation_uuid,
        invocation_step,
        max_num_jobs,
        job_callback,
        completed_jobs,
        workflow_resource_parameters,
        validate_outputs,
        post_job_actions=post_job_actions,
    )


def execute(
    trans: "ProvidesHistoryContext",
    tool: "Tool",
    mapping_params: MappingParameters,
    history: model.History,
    tool_request: ToolRequest | None = None,
    tool_execution: ToolExecution | None = None,
    rerun_remap_job_id: int | None = DEFAULT_RERUN_REMAP_JOB_ID,
    preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
    credentials_context: CredentialsContext | None = None,
    collection_info: MatchingCollections | None = None,
    workflow_invocation_uuid: str | None = None,
    invocation_step: model.WorkflowInvocationStep | None = None,
    max_num_jobs: int | None = None,
    job_callback: JobCallbackT | None = DEFAULT_JOB_CALLBACK,
    completed_jobs: CompletedJobsT | None = None,
    recorded_job_indexes: set[int] | None = None,
    workflow_resource_parameters: WorkflowResourceParametersT | None = None,
    validate_outputs: bool = False,
    post_job_actions: list[model.PostJobAction] | None = None,
) -> "ExecutionTracker":
    """
    Execute a tool and return object containing summary (output data, number of
    failures, etc...).

    :param post_job_actions: the changes asked for the outputs of the run
    """
    completed_jobs = completed_jobs or {}
    return _execute(
        trans,
        tool,
        mapping_params,
        history,
        tool_request,
        rerun_remap_job_id,
        preferred_object_store_id,
        credentials_context,
        collection_info,
        workflow_invocation_uuid,
        invocation_step,
        max_num_jobs,
        job_callback,
        completed_jobs,
        workflow_resource_parameters,
        validate_outputs,
        recorded_job_indexes,
        post_job_actions=post_job_actions,
        tool_execution=tool_execution,
    )


def _execute(
    trans: "ProvidesHistoryContext",
    tool: "Tool",
    mapping_params: MappingParameters,
    history: model.History,
    tool_request: ToolRequest | None,
    rerun_remap_job_id: int | None,
    preferred_object_store_id: str | None,
    credentials_context: CredentialsContext | None,
    collection_info: MatchingCollections | None,
    workflow_invocation_uuid: str | None,
    invocation_step: model.WorkflowInvocationStep | None,
    max_num_jobs: int | None,
    job_callback: Callable | None,
    completed_jobs: dict[int, model.Job | None],
    workflow_resource_parameters: dict[str, Any] | None,
    validate_outputs: bool,
    recorded_job_indexes: set[int] | None = None,
    post_job_actions: list[model.PostJobAction] | None = None,
    tool_execution: ToolExecution | None = None,
) -> "ExecutionTracker":
    if max_num_jobs is not None:
        assert invocation_step is not None
    if rerun_remap_job_id:
        assert invocation_step is None

    all_jobs_timer = tool.app.execution_timer_factory.get_timer(
        "internals.galaxy.tools.execute.job_batch", BATCH_EXECUTION_MESSAGE
    )

    if invocation_step is None:
        execution_tracker: ExecutionTracker = ToolExecutionTracker(
            trans,
            tool,
            mapping_params,
            collection_info,
            completed_jobs=completed_jobs,
            post_job_actions=post_job_actions,
        )
    else:
        execution_tracker = WorkflowStepExecutionTracker(
            trans,
            tool,
            mapping_params,
            collection_info,
            invocation_step,
            completed_jobs=completed_jobs,
            recorded_job_indexes=recorded_job_indexes,
        )
    execution_cache = ToolExecutionCache(trans)

    validated_template = mapping_params.validated_param_template

    def tool_execution_for(job_state: dict[str, Any], tool_request: ToolRequest) -> ToolExecution:
        nonlocal tool_execution
        assert validated_template
        request_state = validated_template.input_state
        new_execution = ToolExecution(
            tool_source=tool_request.tool_source,
            history=history,
            tool_request=tool_request,
            tool_state=swap_inf_nan(
                request_state if collection_info else replace_batches_with_job_values(request_state, job_state)
            ),
            tool_state_validated=True,
        )
        trans.sa_session.add(new_execution)
        if collection_info:
            # The jobs of a map-over share its output collections and so their execution.
            tool_execution = new_execution
        return new_execution

    def on_job_created(job: model.Job) -> None:
        if job_callback:
            job_callback(job)
        # After the job callback, so the changes asked for the run win over those of a workflow step.
        execution_tracker.apply_post_job_actions_to_job(job)

    def set_job_params(params: dict[str, Any]) -> None:
        """Set the parameters every job of this execution gets on top of its own state."""
        request_state = mapping_params.param_template
        if DATA_MANAGER_MODE in request_state:
            params[DATA_MANAGER_MODE] = request_state[DATA_MANAGER_MODE]
        if "__use_cached_job__" in request_state:
            params["__use_cached_job__"] = request_state["__use_cached_job__"]
        if workflow_invocation_uuid:
            params["__workflow_invocation_uuid__"] = workflow_invocation_uuid
        elif "__workflow_invocation_uuid__" in params:
            # Only workflow invocation code gets to set this, ignore user supplied
            # values or rerun parameters.
            del params["__workflow_invocation_uuid__"]
        if workflow_resource_parameters:
            params["__workflow_resource_params__"] = workflow_resource_parameters
        elif "__workflow_resource_params__" in params:
            # Only workflow invocation code gets to set this, ignore user supplied
            # values or rerun parameters.
            del params["__workflow_resource_params__"]
        if validate_outputs:
            params["__validate_outputs__"] = True

    def execute_single_job(execution_slice: "ExecutionSlice", completed_job: model.Job | None, skip: bool = False):
        job_timer = tool.app.execution_timer_factory.get_timer(
            "internals.galaxy.tools.execute.job_single", SINGLE_EXECUTION_SUCCESS_MESSAGE
        )
        params = execution_slice.param_combination
        set_job_params(params)
        job, result = tool.handle_single_execution(
            trans,
            rerun_remap_job_id,
            execution_slice,
            history,
            execution_cache,
            completed_job,
            collection_info,
            on_job_created,
            preferred_object_store_id,
            credentials_context=credentials_context,
            flush_job=False,
            skip=skip,
        )
        if job:
            if tool_request:
                job.tool_request = tool_request
            if execution_slice.validated_param_combination:
                tool_state = swap_inf_nan(execution_slice.validated_param_combination.input_state)
                job.tool_state = tool_state
            if tool_execution:
                job.tool_execution = tool_execution
            elif tool_request and validated_template and execution_slice.validated_param_combination:
                job.tool_execution = tool_execution_for(
                    execution_slice.validated_param_combination.input_state, tool_request
                )
            log.debug(job_timer.to_str(tool_id=tool.id, job_id=job.id))
            execution_tracker.record_success(execution_slice, job, result)
            # associate dataset instances with the job that creates them
            if result:
                instance_types = (model.HistoryDatasetAssociation, model.LibraryDatasetDatasetAssociation)
                datasets = [pair[1] for pair in result if type(pair[1]) in instance_types]
                if datasets:
                    job_datasets[job] = datasets
        else:
            execution_tracker.record_error(result)

    tool_action = tool.tool_action
    if check_inputs_ready := getattr(tool_action, "check_inputs_ready", None):
        for params in execution_tracker.param_combinations:
            # This will throw an exception if the tool is not ready.
            try:
                check_inputs_ready(
                    tool,
                    trans,
                    params,
                    history,
                    execution_cache=execution_cache,
                    collection_info=collection_info,
                )
            except ToolInputsNotOKException as e:
                execution_tracker.record_error(e)

    execution_tracker.ensure_implicit_collections_populated(
        history, mapping_params.param_template, tool_request, set_job_params
    )
    job_count = len(execution_tracker.param_combinations)
    recorded_jobs_to_enqueue = execution_tracker.recorded_jobs_to_enqueue()

    jobs_executed = 0
    has_remaining_jobs = False
    execution_slice = None
    job_datasets: dict[str, list[model.DatasetInstance]] = {}  # job: list of dataset instances created by job

    for execution_slice in execution_tracker.new_execution_slices():
        if max_num_jobs is not None and jobs_executed >= max_num_jobs:
            has_remaining_jobs = True
            break
        else:
            slice_params = execution_slice.param_combination
            if isinstance(slice_params, JobInternalToolState):
                slice_params = slice_params.input_state

            skip = slice_params.pop("__when_value__", None) is False
            # Slices skipped by the tracker make the loop position differ from job_index.
            try:
                execute_single_job(execution_slice, completed_jobs.get(execution_slice.job_index), skip=skip)
            except ToolInputsNotReadyException:
                # Earlier slices of a workflow step already built their jobs. Queue them and
                # schedule the remaining slices in a later iteration, as for a capped iteration.
                if invocation_step is None or not execution_tracker.successful_jobs:
                    raise
                has_remaining_jobs = True
                break
            history = execution_slice.history or history
            jobs_executed += 1

    if execution_slice and history:
        history.add_pending_items()
    execution_tracker.apply_mapped_over_post_job_actions()
    tool_id = tool.id
    job_manager = tool.app.job_manager
    fetch_with_celery = tool_id == "__DATA_FETCH__" and tool.app.config.is_fetch_with_celery_enabled()
    # No handler picks up a job that is committed without a handler, so the handler is
    # assigned in the transaction that creates the jobs.
    enqueue_before_commit = not fetch_with_celery and job_manager.enqueue_within_transaction
    # Jobs that an earlier scheduling attempt recorded without a handler are queued with the new ones.
    jobs_to_enqueue = [*recorded_jobs_to_enqueue, *execution_tracker.successful_jobs]
    if enqueue_before_commit:
        try:
            # The handler assignment log names the job by id.
            trans.sa_session.flush()
            for job in jobs_to_enqueue:
                job_manager.enqueue(job, tool=tool, flush=False)
        except Exception:
            # The caller may commit this session while handling the error.
            trans.sa_session.rollback()
            raise
    # Make sure collections, implicit jobs etc are flushed even if there are no precreated output datasets
    trans.sa_session.commit()

    for job2 in jobs_to_enqueue:
        if fetch_with_celery:
            job_id = job2.id
            from galaxy.celery.tasks import (
                fetch_data,
                finish_job,
                set_job_metadata,
                setup_fetch_data,
            )

            #  task_user_id parameter is used to do task user rate limiting. It is only passed
            #  to first task in chain because it is only necessary to rate limit the first
            #  task in a chain.
            raw_tool_source, tool_source_class = tool.to_raw_tool_source()
            async_result = (
                setup_fetch_data.s(
                    job_id,
                    raw_tool_source=raw_tool_source,
                    task_user_id=getattr(trans.user, "id", None),
                    tool_source_class=tool_source_class,
                )
                | fetch_data.s(job_id=job_id)
                | set_job_metadata.s(
                    extended_metadata_collection="extended" in tool.app.config.metadata_strategy,
                    job_id=job_id,
                ).set(
                    link_error=finish_job.si(
                        job_id=job_id,
                        raw_tool_source=raw_tool_source,
                        tool_source_class=tool_source_class,
                    )
                )
                | finish_job.si(job_id=job_id, raw_tool_source=raw_tool_source, tool_source_class=tool_source_class)
            )()
            job2.set_runner_external_id(async_result.task_id)
            continue
        if not enqueue_before_commit:
            # The in-memory queue of this process gets the id of a committed job.
            job_manager.enqueue(job2, tool=tool, flush=False)
        trans.log_event(f"Added job to the job queue, id: {str(job2.id)}", tool_id=tool_id)
    trans.sa_session.commit()

    if has_remaining_jobs:
        raise PartialJobExecution(execution_tracker)
    else:
        execution_tracker.finalize_dataset_collections(trans)

    log.debug(all_jobs_timer.to_str(job_count=job_count, tool_id=tool.id))
    return execution_tracker


class ExecutionSlice:
    job_index: int
    param_combination: ToolStateJobInstancePopulatedT
    dataset_collection_elements: DatasetCollectionElementsSliceT | None
    validated_param_combination: JobInternalToolState | None = None
    history: model.History | None

    def __init__(
        self,
        job_index: int,
        param_combination: ToolStateJobInstancePopulatedT,
        validated_param_combination: JobInternalToolState | None = None,
        dataset_collection_elements: DatasetCollectionElementsSliceT | None = DEFAULT_DATASET_COLLECTION_ELEMENTS,
    ):
        self.job_index = job_index
        self.param_combination = param_combination
        self.validated_param_combination = validated_param_combination
        self.dataset_collection_elements = dataset_collection_elements
        self.history = None


ExecutionErrorsT = str | Exception


class ExecutionTracker:
    execution_errors: list[ExecutionErrorsT]
    successful_jobs: list[model.Job]
    output_datasets: list[tuple[str, model.HistoryDatasetAssociation]]
    output_collections: list[tuple[str, model.HistoryDatasetCollectionAssociation]]
    implicit_collections: dict[str, model.HistoryDatasetCollectionAssociation]

    def __init__(
        self,
        trans: "ProvidesHistoryContext",
        tool: "Tool",
        mapping_params: MappingParameters,
        collection_info: MatchingCollections | None,
        completed_jobs: CompletedJobsT | None = None,
        post_job_actions: list[model.PostJobAction] | None = None,
    ):
        # Known ahead of time...
        self.trans = trans
        self.tool = tool
        self.mapping_params = mapping_params
        self.collection_info = collection_info
        self.completed_jobs = completed_jobs
        # The changes asked for the outputs of the run
        self.post_job_actions = post_job_actions or []

        self._on_text: str | None = None

        # Populated as we go...
        self.failed_jobs = 0
        self.execution_errors = []

        self.successful_jobs = []
        self.output_datasets = []
        self.output_collections = []

        self.implicit_collections = {}
        # Tracked separately from the implicit collections, a step whose
        # outputs are all filtered out has none but still records its jobs.
        self._implicit_collection_jobs: model.ImplicitCollectionJobs | None = None

    @property
    def param_combinations(self) -> list[ToolStateJobInstancePopulatedT]:
        return self.mapping_params.param_combinations

    @property
    def validated_param_combinations(self) -> Sequence[JobInternalToolState | None]:
        if self.mapping_params.validated_param_combinations is not None:
            return self.mapping_params.validated_param_combinations
        else:
            return [None for _ in self.param_combinations]

    @property
    def example_params(self):
        return self.mapping_params.example_params(self.trans)

    @property
    def job_count(self):
        return len(self.param_combinations)

    def record_error(self, error):
        self.failed_jobs += 1
        message = "There was a failure executing a job for tool [%s] - %s"
        log.warning(message, self.tool.id, error)
        self.execution_errors.append(error)

    def apply_tags(self, tag_handler, user, tags: list[str]) -> None:
        tags_str = ",".join(tags)
        for _, hda in self.output_datasets:
            tag_handler.apply_item_tags(user=user, item=hda, tags_str=tags_str, flush=False)
        for _, hdca in self.output_collections:
            tag_handler.apply_item_tags(user=user, item=hdca, tags_str=tags_str, flush=False)
        for hdca in self.implicit_collections.values():
            tag_handler.apply_item_tags(user=user, item=hdca, tags_str=tags_str, flush=False)

    def apply_post_job_actions_to_job(self, job: model.Job) -> None:
        """Apply the changes asked for the outputs of the run to one of its new jobs."""
        post_job_actions = ActionBox.requested_for_jobs(
            self.post_job_actions, mapping_over=self.collection_info is not None
        )
        if post_job_actions:
            ActionBox.apply_requested_to_job(
                self.trans.app,
                self.trans.sa_session,
                post_job_actions,
                job,
                execute_all_now=self.tool.runs_post_job_actions_at_creation,
            )

    def apply_mapped_over_post_job_actions(self) -> None:
        """Run the post job actions that apply to the implicit collections of a mapped-over run."""
        post_job_actions = self.post_job_actions
        if not post_job_actions or not self.implicit_collections:
            return
        collection_info = self.collection_info
        assert collection_info
        # Inputs by prefixed name (``cond|input2``) for #{input} in new names, with mapped-over inputs as
        # their collections.
        step_inputs: dict[str, Any] = {}

        def add_input(prefixed_name: str, value: Any, **kwargs: Any) -> None:
            step_inputs[prefixed_name] = value

        visit_input_values(self.tool.inputs, self.example_params, add_input)
        step_inputs.update(collection_info.collections)
        ActionBox.apply_to_mapped_over(
            self.trans, self.trans.sa_session, post_job_actions, step_inputs, self.implicit_collections
        )

    def request_completion_notification(self, user, history) -> None:
        if not (self.trans.app.config.enable_notification_system or self.trans.app.config.smtp_server):
            return
        if user is None:
            raise Exception("Anonymously run jobs cannot request completion notifications.")
        collection_jobs = self.implicit_collection_jobs
        if collection_jobs is not None:
            self.trans.sa_session.add(
                RunNotificationRequest(
                    user=user,
                    history=history,
                    implicit_collection_jobs=collection_jobs,
                )
            )
        else:
            for job in self.successful_jobs:
                self.trans.sa_session.add(RunNotificationRequest(user=user, history=job.history, job=job))

    @staticmethod
    def _collection_info_to_collection_hids_element_ids(
        items: list[model.DatasetCollectionElement | model.HistoryDatasetCollectionAssociation],
    ) -> tuple[list[int], list[str]]:
        element_ids = []
        collection_hids = []
        for item in items:
            if isinstance(item, model.DatasetCollectionElement):
                assert item.element_identifier is not None
                element_ids.append(item.element_identifier)
            else:
                assert item.hid is not None
                collection_hids.append(item.hid)
        return collection_hids, element_ids

    @property
    def on_text(self) -> str | None:
        collection_info = self.collection_info
        if self._on_text is None and collection_info is not None:
            collection_hids, element_ids = self._collection_info_to_collection_hids_element_ids(
                collection_info.collections.values()
            )
            self._on_text = on_text_for_dataset_and_collections(
                collection_hids=collection_hids, element_ids=element_ids
            )
        return self._on_text

    def output_name(
        self, trans: "ProvidesHistoryContext", history, params, output, incoming: dict[str, Any] | None = None
    ):
        on_text = self.on_text

        try:
            output_collection_name = self.tool.tool_action.get_output_name(
                output,
                dataset=None,
                tool=self.tool,
                on_text=on_text,
                trans=trans,
                history=history,
                params=params,
                incoming=incoming,
                job_params=None,
            )
        except Exception:
            output_collection_name = f"{self.tool.name} across {on_text}"

        return output_collection_name

    def sliced_input_collection_structure(self, input_name):
        unqualified_recurse = Version(str(self.tool.profile)) < Version("26.0") and "|" not in input_name

        def find_collection(input_dict, input_name, path_prefix=""):
            for key, value in input_dict.items():
                if key == input_name:
                    return value, f"{path_prefix}{key}"
                if isinstance(value, dict):
                    if "|" in input_name:
                        prefix, rest_input_name = input_name.split("|", 1)
                        if key == prefix:
                            return find_collection(value, rest_input_name, f"{path_prefix}{key}|")
                    elif unqualified_recurse:
                        # Looking for "input1" instead of "cond|input1" for instance.
                        # See discussion on https://github.com/galaxyproject/galaxy/issues/6157.
                        unqualified_match, qualified_path = find_collection(value, input_name, f"{path_prefix}{key}|")
                        if unqualified_match:
                            return unqualified_match, qualified_path
            return None, None

        input_collection, qualified_name = find_collection(self.example_params, input_name)
        if input_collection is None:
            raise Exception("Failed to find referenced collection in inputs.")

        if not hasattr(input_collection, "collection"):
            raise Exception("Referenced input parameter is not a collection.")

        collection_type_description = (
            self.trans.app.dataset_collection_manager.collection_type_descriptions.for_collection_type(
                get_collection(input_collection).collection_type
            )
        )
        subcollection_mapping_type = None
        if self.is_implicit_input(qualified_name):
            collection_info = self.collection_info
            assert collection_info
            subcollection_mapping_type = collection_info.subcollection_mapping_type(qualified_name)

        return get_structure(
            get_collection(input_collection),
            collection_type_description,
            leaf_subcollection_type=subcollection_mapping_type,
        )

    def _structure_for_output(self, trans: "ProvidesHistoryContext", tool_output):
        collection_info = self.collection_info
        assert collection_info
        structure = collection_info.structure
        if hasattr(tool_output, "default_identifier_source"):
            # Switch the structure for outputs if the output specified a default_identifier_source
            collection_type_descriptions = trans.app.dataset_collection_manager.collection_type_descriptions

            source_collection = collection_info.collections.get(tool_output.default_identifier_source)
            if source_collection:
                collection_type_description = collection_type_descriptions.for_collection_type(
                    source_collection.collection.collection_type
                )
                _structure = structure.for_dataset_collection(
                    source_collection.collection, collection_type_description=collection_type_description
                )
                if structure.compatible_shape(_structure):
                    structure = _structure

        return structure

    def _mapped_output_structure(self, trans: "ProvidesHistoryContext", tool_output):
        collections_manager = trans.app.dataset_collection_manager
        output_structure = tool_output_to_structure(
            self.sliced_input_collection_structure, tool_output, collections_manager
        )
        # self.collection_info.structure - the mapping structure with default_identifier_source
        # used to determine the identifiers to use.
        mapping_structure = self._structure_for_output(trans, tool_output)
        # Output structure may not be known, but input structure must be,
        # otherwise this step of the workflow shouldn't have been scheduled
        # or the tool should not have been executable on this input.
        mapped_output_structure = mapping_structure.multiply(output_structure)
        return mapped_output_structure

    def ensure_implicit_collections_populated(
        self, history, params, tool_request: ToolRequest | None, set_job_params: SetJobParamsT
    ):
        if not self.collection_info:
            return

        history = history or self.tool.get_default_history_by_trans(self.trans)
        # params = param_combinations[0] if param_combinations else mapping_params.param_template
        self.precreate_output_collections(history, params, tool_request, set_job_params)

    def plan_implicit_outputs(
        self, history, params, set_job_params: SetJobParamsT | None = None
    ) -> dict[str, ImplicitOutputPlan]:
        """Name and structure of the output collections this mapped-over run creates, by output name.

        The output filters are evaluated on the inputs the first job gets. A run passes ``set_job_params``,
        and inputs that job would convert are converted, which starts the conversion with the parameters
        the job starts it with. Without it, as for the outputs preview, which creates nothing, they are
        left unconverted.
        """
        # params is just one sample tool param execution with parallelized
        # collection replaced with a specific dataset. Need to replace this
        # with the collection and wrap everything up so can evaluate output
        # label.
        collection_info = self.collection_info
        assert collection_info
        trans = self.trans
        # Replace datasets with source collections for labelling outputs.
        params = {**params, **collection_info.collections}

        # trying to guess these filters at the collection levell is tricky because
        # the filter condition could vary from element to element. Just do best we
        # we can for now.
        example_params = self.example_params.copy()

        # walk through and optional replace runtime values with None, assume they
        # would have been replaced by now if they were going to be set.
        def replace_optional_runtime_values(path, key, value):
            if is_runtime_value(value):
                return key, None
            return key, value

        example_params = remap(example_params, visit=replace_optional_runtime_values)
        label_state = None
        if self.tool.output_labels_read_tool_state:
            # Populated state for labels that read tool inputs, with each mapped-over
            # input showing the collection it was mapped over. collection_info.collections
            # is keyed by the prefixed names visit_input_values produces.
            label_state = remap(example_params)
            visit_input_values(
                self.tool.inputs,
                label_state,
                lambda prefixed_name, **kwargs: collection_info.collections.get(prefixed_name, NO_REPLACEMENT),
                no_replacement_value=NO_REPLACEMENT,
            )

        if set_job_params:
            # Like a job, so that a conversion started here is the one the first job starts otherwise.
            set_job_params(example_params)
        example_params.pop("__when_value__", None)
        self._replace_data_inputs_with_job_datasets(example_params, history, convert=set_job_params is not None)
        plans = {}
        for output_name, output in self.tool.outputs.items():
            if filter_output(self.tool, output, example_params):
                continue
            plans[output_name] = ImplicitOutputPlan(
                output=output,
                name=self.output_name(trans, history, params, output, incoming=label_state),
                structure=self._mapped_output_structure(trans, output),
            )
        return plans

    def precreate_output_collections(
        self, history, params, tool_request: ToolRequest | None, set_job_params: SetJobParamsT
    ):
        trans = self.trans
        plans = self.plan_implicit_outputs(history, params, set_job_params)
        collection_instances = {}
        implicit_inputs = self.implicit_inputs
        implicit_collection_jobs = model.ImplicitCollectionJobs()
        for output_name, plan in plans.items():
            collection_instance = trans.app.dataset_collection_manager.precreate_dataset_collection_instance(
                trans=trans,
                parent=history,
                name=plan.name,
                structure=plan.structure,
                implicit_inputs=implicit_inputs,
                implicit_output_name=output_name,
                completed_collection=self.completed_jobs,
            )
            collection_instance.implicit_collection_jobs = implicit_collection_jobs
            collection_instances[output_name] = collection_instance
            if tool_request:
                assoc = model.ToolRequestImplicitCollectionAssociation()
                assoc.tool_request = tool_request
                assoc.dataset_collection = collection_instance
                assoc.output_name = output_name
                tool_request.implicit_collections.append(assoc)
            trans.sa_session.add(collection_instance)
        trans.sa_session.add(implicit_collection_jobs)
        # Needed to flush the association created just above with
        # job.add_output_dataset_collection.
        trans.sa_session.commit()
        self.implicit_collections = collection_instances
        self._implicit_collection_jobs = implicit_collection_jobs

    def _replace_data_inputs_with_job_datasets(
        self, params: dict[str, Any], history: model.History | None, convert: bool
    ) -> None:
        """Replace the data inputs in ``params`` with the datasets a job gets for them.

        A workflow step maps over collection elements, and a job gets the dataset
        of its element. If an input does not accept the format of a dataset, a job
        gets the implicit conversion of that dataset. An output filter that reads
        an input, e.g. ``input.ext``, gives the same result as in the jobs only on
        these datasets. On a collection element it fails, which keeps the output.
        Without ``convert``, inputs are left unconverted and no conversion is started.
        """
        use_cached_job = params.get("__use_cached_job__", False)

        def job_dataset(param: DataToolParameter, value: Any) -> Any:
            if isinstance(value, model.DatasetCollectionElement) and value.hda:
                if value.hda.ext in UNRESOLVED_EXTENSIONS:
                    # A step delayed after this keeps its output collections, and its jobs
                    # get the resolved datatype. Leave the element, which keeps the outputs.
                    return value
                value = value.hda
            if convert and isinstance(value, model.DatasetInstance):
                try:
                    value = implicitly_converted_dataset(
                        self.trans, value, param.formats, params, history, use_cached_job
                    )
                except CONVERSION_NOT_POSSIBLE_EXCEPTIONS as e:
                    # The job that gets this input fails on the same error and reports it.
                    log.debug("Cannot convert an input of tool %s for its output filters: %s", self.tool.id, e)
            return value

        def visitor(input, value, **kwargs):
            if not isinstance(input, DataToolParameter):
                return None
            if isinstance(value, list):
                return [job_dataset(input, v) for v in value]
            return job_dataset(input, value)

        visit_input_values(self.tool.inputs, params, visitor)

    @property
    def implicit_collection_jobs(self) -> model.ImplicitCollectionJobs | None:
        if self._implicit_collection_jobs is not None:
            return self._implicit_collection_jobs
        if self.implicit_collections:
            first_collection = next(iter(self.implicit_collections.values()))
            implicit_collection_jobs: model.ImplicitCollectionJobs | None = first_collection.implicit_collection_jobs
            return implicit_collection_jobs
        return None

    def _copied_from_implicit_collections(self, trans) -> dict[str, model.HistoryDatasetCollectionAssociation]:
        """Return the implicit collections this map-over copied, by output name.

        Each job must be copied from the same-order-index job of one earlier map-over.
        """
        implicit_collection_jobs = self.implicit_collection_jobs
        if implicit_collection_jobs is None or not self.mapping_params.param_template.get("__use_cached_job__"):
            return {}
        copied_from_job_ids = implicit_collection_jobs.job_attribute_by_order_index("copied_from_job_id")
        if not copied_from_job_ids or None in copied_from_job_ids.values():
            return {}
        source_job = trans.sa_session.get(model.Job, next(iter(copied_from_job_ids.values())))
        if source_job is None:
            return {}
        source_collections = {
            assoc.name: assoc.dataset_collection_instance for assoc in source_job.output_dataset_collection_instances
        }
        source_implicit_collection_jobs = {hdca.implicit_collection_jobs for hdca in source_collections.values()}
        if len(source_implicit_collection_jobs) != 1:
            return {}
        source_icj = source_implicit_collection_jobs.pop()
        if source_icj is None:
            return {}
        if source_icj.job_attribute_by_order_index("id") != copied_from_job_ids:
            return {}
        return source_collections

    def finalize_dataset_collections(self, trans: "ProvidesHistoryContext"):
        # TODO: this probably needs to be reworked some, we should have the collection methods
        # return a list of changed objects to add to the session and flush and we should only
        # be finalizing collections to a depth of self.collection_info.structure. So for instance
        # if you are mapping a list over a tool that dynamically generates lists - we won't actually
        # know the structure of the inner list until after its job is complete.
        implicit_collection_jobs = self.implicit_collection_jobs
        if self.failed_jobs > 0:
            if implicit_collection_jobs is not None:
                implicit_collection_jobs.populated_state = "failed"
                trans.sa_session.add(implicit_collection_jobs)
            for implicit_collection in self.implicit_collections.values():
                implicit_collection.collection.handle_population_failed(
                    "One or more jobs failed during dataset initialization."
                )
                trans.sa_session.add(implicit_collection.collection)
        else:
            if implicit_collection_jobs is not None:
                implicit_collection_jobs.populated_state = "ok"
                trans.sa_session.add(implicit_collection_jobs)
            # If every job of this map-over was copied from the jobs of an
            # earlier map-over, the HDCA has effectively been copied. The jobs
            # may have been created over several scheduling iterations, so this
            # looks at all recorded jobs rather than the ones created here.
            completed_collections = self._copied_from_implicit_collections(trans)
            for implicit_collection in self.implicit_collections.values():
                collection_info = self.collection_info
                assert collection_info
                implicit_collection.collection.finalize(
                    collection_type_description=collection_info.structure.collection_type_description
                )

                # Mark implicit HDCA as copied
                implicit_output_name = implicit_collection.implicit_output_name
                completed_implicit_collection = (
                    implicit_collection and implicit_output_name and completed_collections.get(implicit_output_name)
                )
                if completed_implicit_collection:
                    implicit_collection.copied_from_history_dataset_collection_association_id = (
                        completed_implicit_collection.id
                    )

                trans.sa_session.add(implicit_collection.collection)

        trans.sa_session.commit()

    @property
    def implicit_inputs(self):
        collection_info = self.collection_info
        assert collection_info
        implicit_inputs = list(collection_info.collections.items())
        return implicit_inputs

    def is_implicit_input(self, input_name):
        collection_info = self.collection_info
        assert collection_info
        return input_name in collection_info.collections

    def walk_implicit_collections(self):
        collection_info = self.collection_info
        assert collection_info
        return collection_info.structure.walk_collections(
            {k: get_collection(v) for k, v in self.implicit_collections.items()}
        )

    def new_execution_slices(self):
        if self.collection_info is None:
            for job_index, (param_combination, validated_param_combination) in enumerate(
                zip(self.param_combinations, self.validated_param_combinations)
            ):
                yield ExecutionSlice(job_index, param_combination, validated_param_combination)
        else:
            yield from self.new_collection_execution_slices()

    def record_success(self, execution_slice, job, outputs):
        # TODO: successful_jobs need to be inserted in the correct place...
        self.successful_jobs.append(job)
        self.output_datasets.extend(outputs)
        for job_output in job.output_dataset_collection_instances:
            self.output_collections.append((job_output.name, job_output.dataset_collection_instance))
        for output_name, collection_instance in self.implicit_collections.items():
            job.add_output_dataset_collection(output_name, collection_instance)
        if (implicit_collection_jobs := self.implicit_collection_jobs) is not None:
            job_assoc = model.ImplicitCollectionJobsJobAssociation()
            job_assoc.order_index = execution_slice.job_index
            job_assoc.implicit_collection_jobs = implicit_collection_jobs
            job_assoc.job = job
            self.trans.sa_session.add(job_assoc)

    @abstractmethod
    def new_collection_execution_slices(self):
        pass

    def recorded_jobs_to_enqueue(self) -> list[model.Job]:
        """Return the jobs an earlier execution recorded but did not hand to a job handler."""
        return []


# Seperate these because workflows need to track their jobs belong to the invocation
# in the database immediately and they can be recovered.
class ToolExecutionTracker(ExecutionTracker):
    def __init__(
        self,
        trans: "ProvidesHistoryContext",
        tool: "Tool",
        mapping_params: MappingParameters,
        collection_info: MatchingCollections | None,
        completed_jobs: CompletedJobsT | None = None,
        post_job_actions: list[model.PostJobAction] | None = None,
    ):
        super().__init__(
            trans,
            tool,
            mapping_params,
            collection_info,
            completed_jobs=completed_jobs,
            post_job_actions=post_job_actions,
        )

        # New to track these things for tool output API response in the tool case,
        # in the workflow case we just write stuff to the database and forget about
        # it.
        self.outputs_by_output_name: dict[str, list[model.DatasetInstance | model.DatasetCollection]] = (
            collections.defaultdict(list)
        )

    def record_success(self, execution_slice, job, outputs):
        super().record_success(execution_slice, job, outputs)
        for output_name, output_dataset in outputs:
            if ToolOutputCollectionPart.is_named_collection_part_name(output_name):
                # Skip known collection outputs, these will be covered by
                # output collections.
                continue
            self.outputs_by_output_name[output_name].append(output_dataset)
        for job_output in job.output_dataset_collections:
            self.outputs_by_output_name[job_output.name].append(job_output.dataset_collection)

    def new_collection_execution_slices(self):
        for job_index, (
            param_combination,
            validated_param_combination,
            (dataset_collection_elements, _when_value),
        ) in enumerate(
            zip(self.param_combinations, self.validated_param_combinations, self.walk_implicit_collections())
        ):
            completed_job = self.completed_jobs and self.completed_jobs[job_index]
            if not completed_job:
                for dataset_collection_element in dataset_collection_elements.values():
                    assert dataset_collection_element.element_object is None

            yield ExecutionSlice(job_index, param_combination, validated_param_combination, dataset_collection_elements)


class WorkflowStepExecutionTracker(ExecutionTracker):
    def __init__(
        self,
        trans: "ProvidesHistoryContext",
        tool: "Tool",
        mapping_params: MappingParameters,
        collection_info: MatchingCollections | None,
        invocation_step: model.WorkflowInvocationStep,
        completed_jobs: CompletedJobsT | None = None,
        recorded_job_indexes: set[int] | None = None,
    ):
        super().__init__(trans, tool, mapping_params, collection_info, completed_jobs=completed_jobs)
        self.invocation_step = invocation_step
        self.recorded_job_indexes = recorded_job_indexes or set()
        recorded_job = invocation_step.job
        if not collection_info and self.recorded_job_indexes and recorded_job is not None:
            # An earlier scheduling attempt created the job of this step and failed before the step
            # was scheduled. The step is not mapped over, so that job is its only job, and its
            # outputs are the outputs of the step.
            self.output_datasets = [(assoc.name, assoc.dataset) for assoc in recorded_job.output_datasets]
            self.output_collections = [
                (assoc.name, assoc.dataset_collection_instance)
                for assoc in recorded_job.output_dataset_collection_instances
            ]

    def record_success(self, execution_slice, job, outputs):
        super().record_success(execution_slice, job, outputs)
        if not self.collection_info:
            for output_name, output in outputs:
                self.invocation_step.add_output(output_name, output)
            self.invocation_step.job = job

    def new_execution_slices(self):
        if self.collection_info is None and self.recorded_job_indexes:
            # The one job of a step that is not mapped over exists already.
            return
        yield from super().new_execution_slices()

    def recorded_jobs_to_enqueue(self) -> list[model.Job]:
        # Jobs are committed before they are handed to a job handler. A scheduling attempt that
        # fails in between leaves jobs that no handler picks up, and the next attempt does not
        # create them again. A job handler is assigned in the database unless jobs are tracked in
        # memory, where a job is queued right away and has no handler in the database.
        if not self.recorded_job_indexes or not self.trans.app.config.track_jobs_in_database:
            return []
        stmt = select(model.Job).where(model.Job.state == model.Job.states.NEW, model.Job.handler.is_(None))
        if self.collection_info:
            job_association = model.ImplicitCollectionJobsJobAssociation
            stmt = (
                stmt.join(job_association, job_association.job_id == model.Job.id)
                .where(job_association.implicit_collection_jobs_id == self.invocation_step.implicit_collection_jobs_id)
                .order_by(job_association.order_index)
            )
        else:
            stmt = stmt.where(model.Job.id == self.invocation_step.job_id)
        return list(self.trans.sa_session.scalars(stmt))

    def new_collection_execution_slices(self):
        # A scheduling iteration capped by max_num_jobs leaves the remaining
        # slices for later iterations. Skip the slices that earlier iterations
        # already turned into jobs. Their output elements are populated, but a
        # job cache hit would otherwise yield them again, so a capped
        # iteration would never get past the first batch.
        for job_index, (
            param_combination,
            validated_param_combination,
            (dataset_collection_elements, _when_value),
        ) in enumerate(
            zip(self.param_combinations, self.validated_param_combinations, self.walk_implicit_collections())
        ):
            if job_index in self.recorded_job_indexes:
                continue
            completed_job = self.completed_jobs and self.completed_jobs[job_index]
            if not completed_job:
                found_result = False
                for dataset_collection_element in dataset_collection_elements.values():
                    if dataset_collection_element.element_object is not None:
                        found_result = True
                        break
                if found_result:
                    continue

            yield ExecutionSlice(job_index, param_combination, validated_param_combination, dataset_collection_elements)

    def ensure_implicit_collections_populated(
        self, history, params, tool_request: ToolRequest | None, set_job_params: SetJobParamsT
    ):
        if not self.collection_info:
            return

        history = history or self.tool.get_default_history_by_trans(self.trans)
        # A step delayed after precreating its output collections stays new, so reuse
        # the collections of that attempt instead of adding another set to the history.
        if self.invocation_step.is_new and not self.invocation_step.output_dataset_collections:
            self.precreate_output_collections(history, params, tool_request, set_job_params)
            for output_name, implicit_collection in self.implicit_collections.items():
                self.invocation_step.add_output(output_name, implicit_collection)
        else:
            collections = {}
            for output_assoc in self.invocation_step.output_dataset_collections:
                implicit_collection = output_assoc.dataset_collection
                assert hasattr(implicit_collection, "history_content_type")  # make sure it is an HDCA and not a DC
                collections[output_assoc.output_name] = output_assoc.dataset_collection
            self.implicit_collections = collections
            self._implicit_collection_jobs = self.invocation_step.implicit_collection_jobs
        self.invocation_step.implicit_collection_jobs = self.implicit_collection_jobs


__all__ = ("execute",)
