"""
Modules used in building workflows
"""

import json
import logging
import math
import re
from collections import defaultdict
from collections.abc import (
    Callable,
    Collection,
    Iterable,
)
from enum import StrEnum
from typing import (
    Any,
    cast,
    get_args,
    NamedTuple,
    NotRequired,
    Protocol,
    TYPE_CHECKING,
    TypeAlias,
)

from typing_extensions import (
    TypedDict,
)

from galaxy import (
    exceptions,
    model,
)
from galaxy.datatypes.data import Directory
from galaxy.exceptions import (
    RequestParameterInvalidException,
    ToolInputsNotReadyException,
    ToolMissingException,
)
from galaxy.job_execution.actions.post import (
    ActionBox,
    step_input_references,
    STEP_INPUT_VALUES_ARGUMENT,
)
from galaxy.job_execution.compute_environment import ComputeEnvironment
from galaxy.managers.credentials import _build_user_credentials_query
from galaxy.managers.tool_source import get_or_create_tool_source
from galaxy.model import (
    DatasetInstance,
    DynamicTool,
    HistoryDatasetCollectionAssociation,
    Job,
    PostJobAction,
    ToolRequest,
    Workflow,
    WorkflowInvocation,
    WorkflowInvocationStep,
    WorkflowOutput,
    WorkflowStep,
    WorkflowStepConnection,
)
from galaxy.model.base import ensure_object_added_to_session
from galaxy.model.dataset_collections.adapters import PromoteCollectionElementToCollectionAdapter
from galaxy.model.dataset_collections.type_description import COLLECTION_TYPE_DESCRIPTION_FACTORY
from galaxy.model.dataset_collections.types.sample_sheet_util import validate_column_definitions
from galaxy.objectstore import ObjectStorePopulator
from galaxy.schema.credentials import (
    CredentialsContext,
    SelectedGroup,
    ServiceCredentialsContext,
)
from galaxy.schema.invocation import (
    CancelReason,
    FailureReason,
    InvocationCancellationReviewFailed,
    InvocationCancellationUserRequest,
    InvocationFailureCollectionFailed,
    InvocationFailureDatasetFailed,
    InvocationFailureExpressionEvaluationFailed,
    InvocationFailureOutputNotFound,
    InvocationFailureStepInputDeleted,
    InvocationFailureWhenNotBoolean,
    InvocationFailureWorkflowParameterInvalid,
    InvocationUnexpectedFailure,
)
from galaxy.tool_util.cwl.util import set_basename_and_derived_properties
from galaxy.tool_util.parameters import (
    fill_static_defaults,
    from_workflow_execution_state,
    JobInternalToolState,
    MappedCollectionInput,
    RequestInternalDereferencedToolState,
    RequestInternalToolState,
    RequestInternalToWorkflowStateError,
    ToolParameterBundleModel,
    validate_against_model,
    visit_input_values_with_path,
    VISITOR_NO_REPLACEMENT,
)
from galaxy.tool_util.parser import get_input_source
from galaxy.tool_util.parser.output_objects import (
    ToolExpressionOutput,
    ToolOutput,
    ToolOutputCollection,
)
from galaxy.tool_util.toolbox.base import ToolLike
from galaxy.tool_util_models.dynamic_tool_models import (
    DynamicToolCreatePayload,
    DynamicUnprivilegedToolCreatePayload,
)
from galaxy.tools import (
    DatabaseOperationTool,
    DefaultToolState,
    get_safe_version,
    get_safe_version_tool,
    Tool,
)
from galaxy.tools._types import (
    ParameterValidationErrorsT,
    ToolStateJobInstanceT,
)
from galaxy.tools.execute import (
    execute,
    MappingParameters,
    PartialJobExecution,
)
from galaxy.tools.execution_helpers import filter_output
from galaxy.tools.expressions import (
    do_eval,
    resolve_isolation_command,
)
from galaxy.tools.job_parameters import DATA_MANAGER_MODE
from galaxy.tools.parameters import (
    check_param,
    params_from_strings,
    params_to_incoming,
    params_to_strings,
    populate_state,
    ToolInputsT,
    visit_input_values,
    without_repeat_indexes,
)
from galaxy.tools.parameters.basic import (
    BaseDataToolParameter,
    BooleanToolParameter,
    DataCollectionToolParameter,
    DataToolParameter,
    FloatToolParameter,
    HiddenToolParameter,
    IntegerToolParameter,
    parameter_types,
    ParameterValueError,
    raw_to_galaxy,
    SelectToolParameter,
    TextToolParameter,
    ToolParameter,
)
from galaxy.tools.parameters.grouping import (
    Conditional,
    ConditionalWhen,
    DroppedCaseValuesT,
    Repeat,
)
from galaxy.tools.parameters.meta import to_decoded_json
from galaxy.tools.parameters.options import ParameterOption
from galaxy.tools.parameters.populate_model import populate_model
from galaxy.tools.parameters.workflow_utils import (
    ConnectedValue,
    is_runtime_value,
    NO_REPLACEMENT,
    NoReplacement,
    runtime_to_json,
    workflow_building_modes,
)
from galaxy.tools.parameters.wrapped import make_dict_copy
from galaxy.tools.runtime import (
    dataset_path,
    input_extra_files_path,
)
from galaxy.util import (
    listify,
    unicodify,
)
from galaxy.util.bunch import Bunch
from galaxy.util.expressions import ExpressionContext
from galaxy.util.json import safe_loads
from galaxy.util.rules_dsl import RuleSet
from galaxy.util.tool_shed.common_util import get_tool_shed_url_from_tool_shed_registry
from galaxy.util.tool_version import remove_version_from_guid
from galaxy.workflow.map_over import (
    MapOverPlanner,
)
from galaxy.workflow.scheduling_dependencies import (
    DependencyType,
    SchedulingDependency,
    ToolInputsNotReadyWithDependencies,
    unpopulated_collection_dependencies,
)
from galaxy.workflow.workflow_parameter_input_definitions import (
    check_validators,
    get_default_parameter,
    INPUT_PARAMETER_TYPES,
    numeric_bounds_inverted,
    numeric_default_changes_when_parsed,
    numeric_default_error,
    NumericBounds,
    split_numeric_bounds,
    validators_from_form,
    validators_to_form,
)

if TYPE_CHECKING:
    from galaxy.managers.context import (
        ProvidesAppContext,
        ProvidesHistoryContext,
    )
    from galaxy.model.dataset_collections import matching
    from galaxy.schema.invocation import InvocationMessageUnion
    from galaxy.structured_app import StructuredApp
    from galaxy.work.context import WorkRequestContext
    from galaxy.workflow.run import WorkflowProgress

log = logging.getLogger(__name__)

# Key into Tool state to describe invocation-specific runtime properties.
RUNTIME_STEP_META_STATE_KEY = "__STEP_META_STATE__"
# Key into step runtime state dict describing invocation-specific post job
# actions (i.e. PJA specified at runtime on top of the workflow-wide defined
# ones.
RUNTIME_POST_JOB_ACTIONS_KEY = "__POST_JOB_ACTIONS__"

POSSIBLE_PARAMETER_TYPES: tuple[INPUT_PARAMETER_TYPES] = get_args(INPUT_PARAMETER_TYPES)


class OptionDict(TypedDict):
    label: str
    value: str
    selected: bool


class InputDescription(TypedDict):
    """One input description as returned by ``WorkflowModule.get_all_inputs``."""

    name: str
    label: str
    input_type: str  # "dataset", "dataset_collection" or "parameter"
    multiple: bool
    optional: NotRequired[bool]
    # PauseModule supplies the bare string "input" and get_filter_set()
    # compares against that string form, so both shapes are load-bearing.
    extensions: NotRequired[list[str] | str]
    # dataset_collection inputs
    collection_type: NotRequired[str | None]
    collection_types: NotRequired[list[str] | None]
    # parameter inputs
    type: NotRequired[str]
    # subworkflow inputs
    input_subworkflow_step_id: NotRequired[int]


class InputConnection(Protocol):
    """Anything naming a connected step input, e.g. a ``WorkflowStepConnection``."""

    @property
    def input_name(self) -> str: ...


class ConnectedInputName(NamedTuple):
    """Connection known only by input name, before step connections exist."""

    input_name: str


class ConditionalStepWhen(BooleanToolParameter):
    pass


ExpressionJsonValue: TypeAlias = None | bool | int | float | str | list | dict

# Values accepted while connecting workflow outputs and defaults to tool inputs.
StepInputReplacement: TypeAlias = (
    NoReplacement
    | model.HistoryItem
    | model.DatasetCollectionElement
    | PromoteCollectionElementToCollectionAdapter
    | ExpressionJsonValue
)


# Workflow schedulers may temporarily see a just-written expression.json as missing
# or empty on shared filesystems. Bound retries by dataset update time so permanently
# malformed datasets eventually fail.
EXPRESSION_JSON_GRACE_PERIOD_SECONDS = 60


def read_expression_json(
    dataset_instance: model.DatasetInstance, step: WorkflowStep | None = None
) -> ExpressionJsonValue:
    """Return the value stored in an ``expression.json`` dataset.

    With a workflow step, delay a recent missing or invalid dataset and fail once its
    grace period elapses. Other read errors, and all errors without a step, propagate
    unchanged.
    """
    try:
        with open(dataset_instance.get_file_name()) as f:
            # safe_loads preserves non-container JSON values as their source text.
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError) as e:
        if step is None:
            # Job-side callers do not handle workflow-control exceptions.
            raise
        # str(e) can contain the dataset path, keep that out of the invocation message.
        problem = e.msg if isinstance(e, json.JSONDecodeError) else "file not found"
        details = f"Contents of expression.json dataset {dataset_instance.id} could not be read: {problem}"
        log.exception("%s. Dataset was last updated at %s.", details, dataset_instance.update_time)
        # A dataset without a known update time counts as old, so that a permanently
        # unreadable dataset can never delay the invocation indefinitely.
        recently_updated = (
            dataset_instance.update_time is not None
            and dataset_instance.seconds_since_updated < EXPRESSION_JSON_GRACE_PERIOD_SECONDS
        )
        if recently_updated:
            raise DelayedWorkflowEvaluation(why=details)
        raise FailWorkflowEvaluation(
            why=InvocationUnexpectedFailure(
                reason=FailureReason.unexpected_failure,
                details=details,
                workflow_step_id=step.id,
            )
        )


def replace_expression_json_dataset(
    replacement: StepInputReplacement, step: WorkflowStep | None = None
) -> StepInputReplacement:
    """Resolve a non-data parameter connected to an ``expression.json`` output to its value.

    Anything not backed by an ``expression.json`` dataset is returned unchanged.
    """
    dataset_instance: model.DatasetInstance | None = None
    if isinstance(replacement, model.DatasetCollectionElement):
        dataset_instance = replacement.hda
    elif isinstance(replacement, model.DatasetInstance):
        dataset_instance = replacement
    if dataset_instance is not None and dataset_instance.extension == "expression.json":
        return read_expression_json(dataset_instance, step=step)
    return replacement


def format_step_input_reference(value: Any) -> str:
    """Format the value of a step input referenced as ``$(inputs.name)`` in a rename."""
    if value is None or value is NO_REPLACEMENT:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (model.HistoryDatasetAssociation, model.HistoryDatasetCollectionAssociation)):
        return value.name or ""
    if isinstance(value, list):
        return ",".join(format_step_input_reference(item) for item in value)
    return str(value)


def to_cwl(
    value,
    hda_references,
    step: WorkflowStep | None = None,
    compute_environment: ComputeEnvironment | None = None,
    shell_quotable: bool = False,
    element_identifiers: dict[DatasetInstance, str] | None = None,
):
    element_identifier = None
    if isinstance(value, NoReplacement):
        value = None
    if isinstance(value, model.HistoryDatasetCollectionAssociation):
        value = value.collection
    if isinstance(value, model.DatasetCollectionElement):
        element_identifier = value.element_identifier
        value = value.element_object
    if isinstance(value, model.HistoryDatasetAssociation):
        assert value.dataset is not None
        # I think the following two checks are needed but they may
        # not be needed.
        if step:
            if not value.dataset.in_ready_state():
                why = f"dataset [{value.id}] is needed for valueFrom expression and is non-ready"
                raise DelayedWorkflowEvaluation(
                    why=why, dependencies=[SchedulingDependency(DependencyType.HDA, value.id)]
                )
            if not value.is_ok:
                raise FailWorkflowEvaluation(
                    why=InvocationFailureDatasetFailed(
                        reason=FailureReason.dataset_failed, hda_id=value.id, workflow_step_id=step.id
                    )
                )
            if value.dataset.purged:
                raise FailWorkflowEvaluation(
                    why=InvocationFailureDatasetFailed(
                        reason=FailureReason.dataset_failed, hda_id=value.id, workflow_step_id=step.id
                    )
                )
        if value.ext == "expression.json":
            return read_expression_json(value, step=step)
        else:
            hda_references.append(value)
            properties: dict[str, Any] = {
                "class": "File",
                "location": f"step_input://{len(hda_references)}",
                "format": value.extension,
            }
            if value.has_deferred_data:
                # As in runtimeify, the tool consumes the source URI and there is no local path.
                if not (source_uri := value.deferred_source_uri):
                    raise ValueError(f"Deferred dataset {value.id} has no source to read it from")
                properties["location"] = source_uri
            else:
                # The same path as runtimeify and $input.path give.
                properties["path"] = dataset_path(value, compute_environment, shell_quotable=shell_quotable)
                properties["extra_files_path"] = input_extra_files_path(value, compute_environment)
            if isinstance(value.datatype, Directory):
                properties["class"] = "Directory"
                properties["listing"] = []
            set_basename_and_derived_properties(properties, value.dataset.created_from_basename or value.name)
            if element_identifier:
                properties["element_identifier"] = element_identifier
            elif element_identifiers is not None:
                # Passed by the UDT evaluator only; falls back to the dataset name like Cheetah.
                properties["element_identifier"] = element_identifiers.get(value) or value.name
            return properties
    elif isinstance(value, model.DatasetCollection):
        if value.collection_type == "list":
            return [
                to_cwl(
                    dce,
                    hda_references=hda_references,
                    step=step,
                    compute_environment=compute_environment,
                    shell_quotable=shell_quotable,
                    element_identifiers=element_identifiers,
                )
                for dce in value.dataset_elements
            ]
        else:
            # Could be record or nested lists
            rval = {}
            for element in value.elements:
                rval[element.element_identifier] = to_cwl(
                    element,
                    hda_references=hda_references,
                    step=step,
                    compute_environment=compute_environment,
                    shell_quotable=shell_quotable,
                    element_identifiers=element_identifiers,
                )
            return rval
    elif isinstance(value, list):
        return [
            to_cwl(
                v,
                hda_references=hda_references,
                step=step,
                compute_environment=compute_environment,
                shell_quotable=shell_quotable,
                element_identifiers=element_identifiers,
            )
            for v in value
        ]
    elif is_runtime_value(value):
        return None
    elif isinstance(value, dict):
        # Nested tool state, such as conditionals
        return {
            k: to_cwl(
                v,
                hda_references=hda_references,
                step=step,
                compute_environment=compute_environment,
                shell_quotable=shell_quotable,
                element_identifiers=element_identifiers,
            )
            for k, v in value.items()
        }
    else:
        return value


def from_cwl(value, hda_references, progress: "WorkflowProgress"):
    # TODO: turn actual files into HDAs here ... somehow I suppose. Things with
    # file:// locations for instance.
    if isinstance(value, dict) and "class" in value and "location" in value:
        if value["class"] == "File":
            # This is going to re-file -> HDA this each iteration I think, not a good
            # implementation.
            return progress.raw_to_galaxy(value)
        assert value["location"].startswith("step_input://"), f"Invalid location {value}"
        return hda_references[int(value["location"][len("step_input://") :]) - 1]
    elif isinstance(value, dict):
        raise NotImplementedError()
    else:
        return value


def evaluate_value_from_expressions(progress, step, execution_state, extra_step_state):
    when_expression = step.when_expression
    value_from_expressions = {}

    if execution_state:
        for key in execution_state.inputs.keys():
            step_input = step.inputs_by_name.get(key)
            if step_input and step_input.value_from is not None:
                value_from_expressions[key] = step_input.value_from

    if not value_from_expressions and when_expression is None:
        return {}

    hda_references: list[model.HistoryDatasetAssociation] = []

    step_state = {}
    for key, value in extra_step_state.items():
        step_state[key] = to_cwl(value, hda_references=hda_references, step=step)
    if execution_state:
        for key, value in execution_state.inputs.items():
            step_state[key] = to_cwl(value, hda_references=hda_references, step=step)

    if when_expression is not None:
        if when_expression == "${inputs.when}":
            # Fallback for workflows defined on 23.0
            when_expression = "$(inputs.when)"
        isolation_command = resolve_isolation_command(
            progress.module_injector.trans.app.config.expression_evaluation_isolation_command
        )
        try:
            as_cwl_value = do_eval(
                when_expression,
                step_state,
                sandbox_command=isolation_command,
            )
        except Exception:
            # Exception contains script and traceback, which could be helpful for debugging workflows,
            # but both could conceivably contain secrets.
            # CWL has a secret hint that should cause values to be sanitized,
            # but Galaxy does not, so we can't really display anything here at this point.
            # In any case I believe the CWL secret hint can be bypassed if the value is passed on
            # to another step input that doesn't have the secret set.
            # Complicated stuff, ignore for now.
            raise FailWorkflowEvaluation(
                InvocationFailureExpressionEvaluationFailed(
                    reason=FailureReason.expression_evaluation_failed, workflow_step_id=step.id
                )
            )
        when_value = from_cwl(as_cwl_value, hda_references=hda_references, progress=progress)
        if not isinstance(when_value, bool):
            raise FailWorkflowEvaluation(
                InvocationFailureWhenNotBoolean(
                    reason=FailureReason.when_not_boolean,
                    workflow_step_id=step.id,
                    details=f"Type is: {when_value.__class__.__name__}",
                )
            )
        return when_value


class WorkflowModule:
    label: str
    type: str
    name: str

    def __init__(self, trans: "ProvidesHistoryContext", content_id=None, view_only: bool = False, **kwds):
        self.trans = trans
        self.content_id = content_id
        # Built to describe a step, never to run it, see ``ToolModule``.
        self.view_only = view_only
        self.state = DefaultToolState()
        # parameters the step gave no value for that got their default; set by check_and_update_state
        self.filled_defaults: dict[str, Any] = {}
        # Conditionals whose stored values recovering the state dropped; they are saved as stored until corrected.
        # None for modules that do not report them, see ``ToolModule``.
        self.dropped_case_values: DroppedCaseValuesT | None = None

    # ---- Creating modules from various representations ---------------------

    @classmethod
    def from_dict(Class, trans: "ProvidesHistoryContext", d, **kwds):
        module = Class(trans, **kwds)
        input_connections = d.get("input_connections", {})
        module.recover_state(d.get("tool_state"), input_connections=input_connections, **kwds)
        module.label = d.get("label")
        return module

    @classmethod
    def from_workflow_step(Class, trans: "ProvidesHistoryContext", step, **kwds):
        module = Class(trans, **kwds)
        module.recover_state(step.tool_inputs, from_tool_form=False)
        module.label = step.label
        return module

    # ---- Saving in various forms ------------------------------------------

    def save_to_step(self, step, detached: bool = False) -> None:
        step.type = self.type
        step.tool_inputs = self.get_state()

    # ---- General attributes -----------------------------------------------

    def get_type(self):
        return self.type

    def get_name(self):
        return self.name

    def get_version(self):
        return None

    def get_content_id(self):
        """If this component has an identifier external to the step (such
        as a tool or another workflow) return the identifier for that content.
        """
        return None

    def get_tooltip(self, static_path=""):
        return None

    # ---- Configuration time -----------------------------------------------

    def get_state(self, nested=True):
        """Return a serializable representation of the persistable state of
        the step.
        """
        return self._encode_state(nested, self.dropped_case_values)

    def _encode_state(self, nested: bool, dropped_case_values: DroppedCaseValuesT | None = None):
        if inputs := self.get_inputs():
            try:
                return self.state.encode(
                    Bunch(inputs=inputs), self.trans.app, nested=nested, dropped_case_values=dropped_case_values
                )
            except ValueError:
                log.warning("Tool state invalid for workflow module", exc_info=True)
                # Always preferable to save unmodified and continue, I think ... we're explicit about alterations when retrieving any workflow,
                # and it is what we do if we don't have the tool installed (assuming this is a tool).
                pass
        return self.state.inputs

    def get_export_state(self):
        return self.get_state(nested=True)

    def get_tool_state(self):
        """Return the state for the workflow editor and refactoring, with the cases selected for dropped values.

        Saving it accepts the corrections that the upgrade messages report.
        """
        return self._encode_state(nested=False)

    def recover_state(self, state, **kwds):
        """Recover tool state (as self.state and self.state.inputs) from dictionary describing
        configuration state (potentially from persisted step state).

        Sub-classes should supply a `default_state` method which contains the
        initial state `dict` with key, value pairs for all available attributes.

        Input parameter state may be a typed dictionary or a tool state dictionary generated by
        the web client (if from_tool_form in kwds is True).

        If classes need to distinguish between typed clean dictionary representations
        of state and the state generated for tool form (with extra nesting logic in the
        state for conditionals, un-typed string parameters, etc...) they should
        override the step_state_to_tool_state method to make this transformation.
        """
        from_tool_form = kwds.get("from_tool_form", False)
        if not from_tool_form:
            # I've never seen state here be none except for unit tests so 'or {}' below may only be
            # needed due to test bugs. Doesn't hurt anything though.
            state = self.step_state_to_tool_state(state or {})

        self.state = DefaultToolState()
        if inputs := self.get_inputs():
            self.state.decode(state, Bunch(inputs=inputs), self.trans.app, self.dropped_case_values)
        else:
            inputs = safe_loads(state) or {}
            self.validate_state(inputs)
            self.state.inputs = inputs

    def populate_state_from_tool_form(
        self, incoming: ToolStateJobInstanceT, errors: ParameterValidationErrorsT
    ) -> dict[str, Any]:
        """Validate tool form ``incoming`` against get_inputs() and recover the resulting state."""
        state: dict[str, Any] = {}
        populate_state(self.trans, self.get_inputs(), incoming, state, errors=errors, check=True)
        self.recover_state(state, from_tool_form=True)
        return state

    def validate_state(self, inputs: dict[str, Any]) -> None:
        """If get_inputs() return None, validate the inputs dictionary directly bypassing ToolForm stuff."""
        return None

    def step_state_to_tool_state(self, state):
        return state

    def get_errors(self, **kwargs):
        """This returns a step related error message as string or None"""
        return None

    def get_inputs(self):
        """This returns inputs displayed in the workflow editor"""
        return {}

    def get_all_inputs(self, data_only=False, connectable_only=False) -> list[InputDescription]:
        return []

    def get_data_inputs(self) -> list[InputDescription]:
        """Get configure time data input descriptions."""
        return self.get_all_inputs(data_only=True)

    def get_all_outputs(self, data_only=False):
        return []

    def get_data_outputs(self):
        return self.get_all_outputs(data_only=True)

    def get_post_job_actions(self, incoming):
        return {}

    def check_and_update_state(self):
        """
        If the state is not in sync with the current implementation of the
        module, try to update. Returns a list of messages to be displayed
        """

    def add_dummy_datasets(self, connections: Iterable[InputConnection] | None = None, steps=None):
        """Replace connected inputs with placeholder/dummy values."""

    def get_config_form(self, step=None):
        """Serializes input parameters of a module into input dictionaries."""
        return {"title": self.name, "inputs": [param.to_dict(self.trans) for param in self.get_inputs().values()]}

    # ---- Run time ---------------------------------------------------------

    def get_runtime_state(self) -> DefaultToolState:
        raise TypeError("Abstract method")

    def get_runtime_inputs(self, step, connections: Iterable[WorkflowStepConnection] | None = None):
        """Used internally by modules and when displaying inputs in workflow
        editor and run workflow templates.
        """
        return {}

    def compute_runtime_state(
        self, trans: "ProvidesHistoryContext", step=None, step_updates=None, replace_default_values=False
    ):
        """Determine the runtime state (potentially different from self.state
        which describes configuration state). This (again unlike self.state) is
        currently always a `DefaultToolState` object.

        If `step_updates` is `None`, this is likely for rendering the run form
        for instance and no runtime properties are available and state must be
        solely determined by the default runtime state described by the step.

        If `step_updates` are available they describe the runtime properties
        supplied by the workflow runner.
        """
        state = self.get_runtime_state()
        if replace_default_values and step:
            state.inputs = step.state.inputs
        step_errors = {}

        if step is not None:

            def update_value(input, context, prefixed_name, **kwargs):
                step_input = step.get_input(prefixed_name)
                if step_input is None:
                    return NO_REPLACEMENT

                if replace_default_values and step_input.default_value_set:
                    input_value = step_input.default_value
                    if isinstance(input, BaseDataToolParameter):
                        assert trans.history is not None
                        input_value = raw_to_galaxy(trans.app, trans.history, input_value)
                    return input_value

                return NO_REPLACEMENT

            visit_input_values(
                self.get_runtime_inputs(step, connections=step.output_connections),
                state.inputs,
                update_value,
                no_replacement_value=NO_REPLACEMENT,
            )

        if step_updates:

            def update_value(input, context, prefixed_name, **kwargs):
                if prefixed_name in step_updates:
                    value, error = check_param(
                        trans, input, step_updates.get(prefixed_name), context, simple_errors=False
                    )
                    if error is not None:
                        step_errors[prefixed_name] = error
                    return value
                return NO_REPLACEMENT

            visit_input_values(
                self.get_runtime_inputs(step), state.inputs, update_value, no_replacement_value=NO_REPLACEMENT
            )

        return state, step_errors

    def encode_runtime_state(self, step, runtime_state: DefaultToolState):
        """Takes the computed runtime state and serializes it during run request creation."""
        return runtime_state.encode(Bunch(inputs=self.get_runtime_inputs(step)), self.trans.app)

    def decode_runtime_state(self, step, runtime_state):
        """Takes the serialized runtime state and decodes it when running the workflow."""
        state = DefaultToolState()
        state.decode(runtime_state, Bunch(inputs=self.get_runtime_inputs(step)), self.trans.app)
        return state

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step,
        use_cached_job: bool = False,
    ) -> bool | None:
        """Execute the given workflow invocation step.

        Use the supplied workflow progress object to track outputs, find
        inputs, etc....

        Return a False if there is additional processing required to
        on subsequent workflow scheduling runs, None or True means the workflow
        step executed properly.
        """
        raise TypeError("Abstract method")

    def do_invocation_step_action(self, step, action):
        """Update or set the workflow invocation state action - generic
        extension point meant to allows users to interact with interactive
        workflow modules. The action object returned from this method will
        be attached to the WorkflowInvocationStep and be available the next
        time the workflow scheduler visits the workflow.
        """
        raise exceptions.RequestParameterInvalidException(
            "Attempting to perform invocation step action on module that does not support actions."
        )

    def recover_mapping(self, invocation_step, progress):
        """Re-populate progress object with information about connections
        from previously executed steps recorded via invocation_steps.
        """
        outputs = {}

        for output_dataset_assoc in invocation_step.output_datasets:
            outputs[output_dataset_assoc.output_name] = output_dataset_assoc.dataset

        for output_dataset_collection_assoc in invocation_step.output_dataset_collections:
            outputs[output_dataset_collection_assoc.output_name] = output_dataset_collection_assoc.dataset_collection

        progress.set_step_outputs(invocation_step, outputs, already_persisted=True)

    def get_informal_replacement_parameters(self, step) -> list[str]:
        """Return a list of informal replacement parameters.

        If replacement is handled via formal workflow inputs - do not include it in this list.
        """

        return []

    def plan_map_over(
        self, progress: "WorkflowProgress", step: WorkflowStep, all_inputs: list[InputDescription]
    ) -> "matching.MatchingCollections | None":
        """Build the map-over plan for this step.

        See :mod:`galaxy.workflow.map_over` for the model and the algorithm.
        """
        return MapOverPlanner(self.trans).plan_map_over(progress, step, all_inputs)


def is_null_or_skipped(value: Any, step: WorkflowStep) -> bool:
    """Whether a replacement is a skipped or null output: no replacement, or an expression.json dataset holding null."""
    if value is NO_REPLACEMENT:
        return True
    if isinstance(value, model.HistoryDatasetAssociation):
        return value.is_null_expression(read_value=lambda dataset: read_expression_json(dataset, step=step))
    return False


def subworkflow_output_label(workflow_output: WorkflowOutput) -> str:
    """Return the name of a subworkflow output on the subworkflow step that runs it."""
    return workflow_output.label or f"{workflow_output.workflow_step.order_index}:{workflow_output.output_name}"


def wait_for_elements(
    hdca: model.HistoryDatasetCollectionAssociation, input_step_id: int | None, output_step_id: int | None
) -> None:
    """Delay a step that needs the elements of a collection until it has them, fail the step if it never will."""
    if hdca.collection.populated:
        return
    if not hdca.waiting_for_elements:
        # If we are not waiting for elements, there was some
        # problem creating the collection. Collection will never
        # be populated.
        # We want to be certain of this however, so refresh attribute ...
        hdca.collection.expire_populated_state()
        # ... and repeat check to avoid race condition
        if not hdca.collection.populated:
            raise FailWorkflowEvaluation(
                why=InvocationFailureCollectionFailed(
                    reason=FailureReason.collection_failed,
                    hdca_id=hdca.id,
                    workflow_step_id=input_step_id,
                    dependent_workflow_step_id=output_step_id,
                )
            )
    raise DelayedWorkflowEvaluation(
        why=f"dependent collection [{hdca.id}] not yet populated with datasets",
        dependencies=unpopulated_collection_dependencies(hdca.collection),
    )


def subworkflow_step_outputs(step: WorkflowStep, subworkflow_progress: "WorkflowProgress") -> dict[str, Any]:
    """Return the outputs of a subworkflow step from the progress of its subworkflow invocation."""
    assert step.subworkflow
    outputs = {}
    for workflow_output in step.subworkflow.workflow_outputs:
        try:
            replacement = subworkflow_progress.get_replacement_workflow_output(workflow_output)
        except KeyError:
            raise FailWorkflowEvaluation(
                why=InvocationFailureOutputNotFound(
                    reason=FailureReason.output_not_found,
                    workflow_step_id=workflow_output.workflow_step_id,
                    output_name=workflow_output.output_name,
                    dependent_workflow_step_id=step.id,
                )
            )
        outputs[subworkflow_output_label(workflow_output)] = replacement
    return outputs


def workflow_step_name(step: WorkflowStep) -> str:
    """Return the step label, a legacy input step's name, or its 1-based position."""
    name = step.label
    if not name and step.is_input_type and step.tool_inputs:
        name = step.tool_inputs.get("name")
    return str(name or step.order_index + 1)


def subworkflow_input_default(step: WorkflowStep, input_step: WorkflowStep) -> Any:
    """Return the default that subworkflow ``step`` passes to its ``input_step``, or ``NO_REPLACEMENT``.

    Only a parameter input gets one, looked up by the input's label. Data defaults are out of scope.
    A null default doesn't count for a required input.
    """
    step_input = step.inputs_by_name.get(input_step.label)
    if (
        input_step.type != "parameter_input"
        or not step_input
        or not step_input.default_value_set
        or (step_input.default_value is None and not input_step.input_optional)
    ):
        return NO_REPLACEMENT
    return step_input.default_value


def disconnected_required_subworkflow_inputs(step: WorkflowStep, subworkflow: Workflow) -> list[WorkflowStep]:
    """Return the required input steps of ``subworkflow`` without a default that ``step`` doesn't connect."""
    connected_input_step_ids = {connection.input_subworkflow_step_id for connection in step.input_connections}
    default_not_set = object()
    return [
        input_step
        for input_step in subworkflow.input_steps
        if input_step.id not in connected_input_step_ids
        and not input_step.input_optional
        and input_step.get_input_default_value(default_not_set) is default_not_set
        and subworkflow_input_default(step, input_step) is NO_REPLACEMENT
    ]


def disconnected_subworkflow_inputs_message(input_steps: list[WorkflowStep]) -> str:
    input_names = ", ".join(f"'{workflow_step_name(input_step)}'" for input_step in input_steps)
    return f"Subworkflow has disconnected required input {input_names}"


def _missing_element_failure(
    step: WorkflowStep, input_name: str, element_identifier: str | None
) -> InvocationFailureOutputNotFound | InvocationUnexpectedFailure:
    """Build the failure for a map-over element of ``input_name`` that holds no dataset or collection."""
    if connections := step.input_connections_by_name.get(input_name):
        connection = connections[0]
        return InvocationFailureOutputNotFound(
            reason=FailureReason.output_not_found,
            workflow_step_id=step.id,
            output_name=connection.output_name,
            dependent_workflow_step_id=connection.output_step_id,
        )
    return InvocationUnexpectedFailure(
        reason=FailureReason.unexpected_failure,
        workflow_step_id=step.id,
        details=f"Collection element '{element_identifier}' provided for input '{input_name}' is empty.",
    )


class SubWorkflowModule(WorkflowModule):
    # Two step improvements to build runtime inputs for subworkflow modules
    # - First pass verify nested workflow doesn't have an RuntimeInputs
    # - Second pass actually turn RuntimeInputs into inputs if possible.
    type = "subworkflow"
    name = "Subworkflow"
    _modules: list[Any] | None = None
    subworkflow: Workflow

    def __init__(self, trans: "ProvidesHistoryContext", content_id=None, **kwds):
        super().__init__(trans, content_id, **kwds)
        self.post_job_actions: dict[str, Any] | None = None

    @classmethod
    def from_dict(Class, trans: "ProvidesHistoryContext", d, **kwds):
        module = super().from_dict(trans, d, **kwds)
        detached = kwds.get("detached", False)
        if "subworkflow" in d:
            assert not detached  # dry run requires content_id
            module.subworkflow = d["subworkflow"]
        elif "content_id" in d:
            workflow_manager = trans.app.workflow_manager
            if detached:
                # A dry run may preview another user's workflow that saving would copy, see upgrade_subworkflow.
                module.subworkflow = workflow_manager.get_accessible_workflow(trans, d["content_id"])
            else:
                module.subworkflow = workflow_manager.get_owned_workflow(trans, d["content_id"])
        else:
            raise Exception("Step associated subworkflow could not be found.")
        return module

    @classmethod
    def from_workflow_step(Class, trans: "ProvidesHistoryContext", step, **kwds):
        module = super().from_workflow_step(trans, step, **kwds)
        module.subworkflow = step.subworkflow
        return module

    def save_to_step(self, step, detached=False):
        step.type = self.type
        step.subworkflow = self.subworkflow
        if not detached:
            ensure_object_added_to_session(step, object_in_session=self.subworkflow)

    def get_name(self):
        if hasattr(self.subworkflow, "name"):
            return self.subworkflow.name
        return self.name

    def get_all_inputs(self, data_only=False, connectable_only=False) -> list[InputDescription]:
        """Get configure time data input descriptions."""
        # Filter subworkflow steps and get inputs
        inputs: list[InputDescription] = []
        if hasattr(self.subworkflow, "input_steps"):
            for step in self.subworkflow.input_steps:
                name = step.label
                if not name:
                    step_module = module_factory.from_workflow_step(self.trans, step, view_only=self.view_only)
                    name = f"{step.order_index}:{step_module.get_name()}"
                input = InputDescription(
                    input_subworkflow_step_id=step.order_index,
                    name=name,
                    label=name,
                    multiple=False,
                    extensions=["data"],
                    input_type=step.input_type,
                )
                step_type = step.type
                if step_type == "data_collection_input":
                    input["collection_type"] = step.tool_inputs.get("collection_type") if step.tool_inputs else None
                if step_type == "parameter_input":
                    input["type"] = step.tool_inputs["parameter_type"]
                    input["multiple"] = bool(step.tool_inputs.get("multiple", False))
                input["optional"] = step.tool_inputs.get("optional", False)
                inputs.append(input)
        return inputs

    def get_modules(self):
        if self._modules is None:
            self._modules = [
                module_factory.from_workflow_step(self.trans, step, view_only=self.view_only)
                for step in self.subworkflow.steps
            ]
        return self._modules

    @property
    def version_changes(self) -> list[str]:
        version_changes = []
        for m in self.get_modules():
            if hasattr(m, "version_changes"):
                version_changes.extend(m.version_changes)
        return version_changes

    def check_and_update_state(self):
        modules = self.get_modules()
        states = [m.check_and_update_state() for m in modules]
        self.filled_defaults = {f"Step {i + 1}": m.filled_defaults for i, m in enumerate(modules) if m.filled_defaults}
        # TODO: key ("Step N:") is not currently consumed in UI
        return {f"Step {i + 1}": upgrade_message for i, upgrade_message in enumerate(states) if upgrade_message} or None

    def get_errors(self, **kwargs):
        errors1 = (module.get_errors(include_tool_id=True) for module in self.get_modules())
        errors2 = [e for e in errors1 if e]
        if any(errors2):
            return errors2
        return None

    def get_all_outputs(self, data_only=False):
        outputs = []
        self.post_job_actions = {}
        if hasattr(self.subworkflow, "workflow_outputs"):
            from galaxy.managers.workflows import WorkflowContentsManager

            app = cast("StructuredApp", self.trans.app)
            workflow_contents_manager = WorkflowContentsManager(app, app.trs_proxy)
            subworkflow_dict = workflow_contents_manager._workflow_to_dict_editor(
                trans=self.trans,
                stored=self.subworkflow.stored_workflow,
                workflow=self.subworkflow,
                tooltip=False,
                is_subworkflow=True,
            )
            for order_index in sorted(subworkflow_dict["steps"]):
                step = subworkflow_dict["steps"][order_index]
                data_outputs = step["outputs"]
                for workflow_output in step["workflow_outputs"]:
                    label = workflow_output["label"]
                    if not label:
                        label = f"{order_index}:{workflow_output['output_name']}"
                    workflow_output_uuid = workflow_output.get("uuid") or object()
                    for data_output in data_outputs:
                        data_output_uuid = data_output.get("uuid") or object()
                        if (
                            data_output["name"] == workflow_output["output_name"]
                            or data_output_uuid == workflow_output_uuid
                        ):
                            change_datatype_action = step["post_job_actions"].get(
                                f"ChangeDatatypeAction{data_output['name']}"
                            )
                            if change_datatype_action:
                                self.post_job_actions[f"ChangeDatatypeAction{label}"] = change_datatype_action
                            data_output["name"] = label
                            # That's the right data_output
                            break
                    else:
                        # This can happen when importing workflows with missing tools.
                        # We can't raise an exception here, as that would prevent loading
                        # the workflow.
                        # This is also listed when opening such a workflow in the workflow editor.
                        log.warning(
                            f"Workflow output '{workflow_output['output_name']}' defined, but not listed among data outputs"
                        )
                        continue

                    outputs.append(data_output)
        return outputs

    def get_post_job_actions(self, incoming):
        return self.post_job_actions

    def get_content_id(self):
        return self.trans.security.encode_id(self.subworkflow.id)

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step: WorkflowInvocationStep,
        use_cached_job: bool = False,
    ) -> bool | None:
        """Execute the given workflow step in the given workflow invocation.
        Use the supplied workflow progress object to track outputs, find
        inputs, etc...
        """
        step = invocation_step.workflow_step
        # The subworkflow invocation receives only connected inputs, so only those can be mapped over.
        # Evaluating an unconnected input would materialize its data default into the history on every
        # scheduling pass while this step is delayed.
        subworkflow_inputs = self.get_all_inputs()
        all_inputs = [
            input_dict for input_dict in subworkflow_inputs if input_dict["name"] in step.input_connections_by_name
        ]
        all_inputs_by_name: dict[str | None, InputDescription] = {
            input_dict["name"]: input_dict for input_dict in subworkflow_inputs
        }
        collection_info = self.plan_map_over(progress, step, all_inputs)

        if collection_info:
            iteration_elements_iter = collection_info.slice_collections()
        else:
            if progress.when_values:
                # If we have more than one item in when_values it must have come from an expression.json
                # collection, so we'd have a collection_info instance ... I think.
                assert len(progress.when_values) == 1, "Got more than 1 when value, this shouldn't be possible"
            iteration_elements_iter = [(None, progress.when_values[0] if progress.when_values else None)]

        when_values: list[bool | None] = []
        for iteration_elements, when_value in iteration_elements_iter:
            if when_value is False or not step.when_expression:
                # We're skipping this step (when==False) or we keep
                # the current when_value if there is no explicit when_expression on this step.
                when_values.append(when_value)
            else:
                # Got a conditional step and we could potentially run it,
                # so we have to build the step state and evaluate the expression
                extra_step_state = {}
                for step_input in step.inputs:
                    step_input_name = step_input.name
                    if iteration_elements and step_input_name in iteration_elements:  # noqa: B023
                        value = iteration_elements[step_input_name]  # noqa: B023
                    elif step_input.connections:
                        value = progress.replacement_for_connection(step_input.connections[0], is_data=True)
                    elif input_dict := all_inputs_by_name.get(step_input_name):
                        # What the subworkflow receives for this input.
                        input_step = self.subworkflow.step_by_index(input_dict["input_subworkflow_step_id"])
                        value = subworkflow_input_default(step, input_step)
                    else:
                        # Read raw, so this doesn't materialize a data default.
                        value = progress.replacement_for_step_input_default(trans, step, step_input_name, is_data=False)
                    extra_step_state[step_input_name] = value

                when_values.append(
                    evaluate_value_from_expressions(
                        progress, step, execution_state={}, extra_step_state=extra_step_state
                    )
                )
        if collection_info:
            collection_info.when_values = when_values

        subworkflow_invoker = progress.subworkflow_invoker(
            trans,
            step,
            use_cached_job=use_cached_job,
            subworkflow_collection_info=collection_info,
            when_values=when_values,
        )
        subworkflow_invocation = subworkflow_invoker.workflow_invocation
        if subworkflow_invocation.state in (
            WorkflowInvocation.states.CANCELLING,
            WorkflowInvocation.states.CANCELLED,
        ):
            # No more steps are scheduled in a cancelled subworkflow invocation.
            if invocation_step.state == WorkflowInvocationStep.states.SCHEDULED:
                return None
            # This step still waits for outputs of it, so this invocation cannot finish either.
            raise CancelWorkflowEvaluation(
                why=InvocationCancellationUserRequest(reason=CancelReason.user_request),
            )
        try:
            subworkflow_invoker.invoke()
        except CancelWorkflowEvaluation as e:
            # For example a pause step of the subworkflow was rejected.
            if subworkflow_invocation.cancel():
                subworkflow_invocation.add_message(e.why)
            if invocation_step.state == WorkflowInvocationStep.states.SCHEDULED:
                # This invocation recorded the outputs of the subworkflow, so it goes on without
                # the steps that are left in the subworkflow.
                return None
            raise
        except FailWorkflowEvaluation as e:
            # The failure fails this invocation. The scheduler does not schedule the subworkflow
            # invocation on its own, so record on it why it stopped.
            subworkflow_invocation.fail()
            subworkflow_invocation.add_message(e.why)
            raise
        subworkflow_progress = subworkflow_invoker.progress
        progress.record_subworkflow_delays(subworkflow_progress)
        if subworkflow_invoker.has_unscheduled_steps:
            # Only this step knows how the subworkflow is mapped over and whether it is skipped,
            # so the subworkflow is invoked from here again until all its steps are scheduled.
            progress.has_unscheduled_subworkflow = True
        if invocation_step.state == WorkflowInvocationStep.states.SCHEDULED:
            # An earlier scheduling iteration recorded the outputs of the subworkflow.
            return None
        jobs_left_to_schedule = subworkflow_progress.maximum_jobs_to_schedule_or_none
        if (
            subworkflow_invoker.has_unscheduled_steps
            and jobs_left_to_schedule is not None
            and jobs_left_to_schedule <= 0
        ):
            # The subworkflow stopped at the job limit of this scheduling iteration, so it has steps
            # it did not reach and that have no outputs yet. Like a tool step that stops at the limit
            # this step becomes ready.
            return False
        progress.set_step_outputs(invocation_step, subworkflow_step_outputs(step, subworkflow_progress))
        return None

    def recover_mapping(self, invocation_step: WorkflowInvocationStep, progress: "WorkflowProgress"):
        super().recover_mapping(invocation_step, progress)
        # The invocation step only stores datasets and collections. The subworkflow invocation
        # holds the other outputs of the subworkflow, such as a parameter it passes on.
        outputs = progress.outputs[invocation_step.workflow_step_id]
        subworkflow_invocation = progress.workflow_invocation.get_subworkflow_invocation_for_step(
            invocation_step.workflow_step
        )
        for output_value in subworkflow_invocation.output_values:
            outputs.setdefault(subworkflow_output_label(output_value.workflow_output), output_value.value)

    def get_runtime_state(self):
        state = DefaultToolState()
        state.inputs = {}
        return state

    def get_runtime_inputs(self, step, connections: Iterable[WorkflowStepConnection] | None = None):
        inputs = {}
        for step in self.subworkflow.steps:
            if step.type == "tool":
                assert isinstance(step.module, ToolModule)
                tool = step.module.tool
                if tool is None:
                    raise ToolMissingException("Tool in subworkflow missing.", tool_id=step.module.tool_id)
                tool_inputs = step.module.state

                def callback(input, prefixed_name, prefixed_label, value=None, **kwds):
                    # All data parameters are represented as runtime values, skip them
                    # here.
                    if input.type in ["data", "data_collection"]:
                        return

                    if is_runtime_value(value) and runtime_to_json(value)["__class__"] != "ConnectedValue":
                        input_name = f"{step.order_index}|{prefixed_name}"  # noqa: B023
                        inputs[input_name] = InputProxy(input, input_name)

                visit_input_values(tool.inputs, tool_inputs.inputs, callback)

        return inputs

    def get_informal_replacement_parameters(self, step) -> list[str]:
        """Return a list of replacement parameters."""
        replacement_parameters = set()

        formal_parameters = set()
        for step in self.subworkflow.input_steps:
            if step.label:
                formal_parameters.add(step.label)

        for subworkflow_step in self.subworkflow.steps:
            module = subworkflow_step.module
            assert module

            for replacement_parameter in module.get_informal_replacement_parameters(subworkflow_step):
                if replacement_parameter not in formal_parameters:
                    replacement_parameters.add(replacement_parameter)

        return list(replacement_parameters)


class InputProxy:
    """Provide InputParameter-interfaces over inputs but renamed for workflow context."""

    def __init__(self, input, prefixed_name):
        self.input = input
        self.prefixed_name = prefixed_name

    @property
    def name(self):
        return self.prefixed_name

    @property
    def label(self):
        return self.prefixed_name

    def to_dict(self, *args, **kwds):
        as_dict = self.input.to_dict(*args, **kwds)
        as_dict["name"] = self.prefixed_name
        return as_dict


def optional_param(optional=None):
    bool_source = dict(name="optional", label="Optional", type="boolean", checked=optional)
    optional_value = BooleanToolParameter(None, bool_source)
    return optional_value


def format_param(trans: "ProvidesAppContext", formats):
    formats_val = "" if not formats else ",".join(formats)
    source = dict(
        type="text",
        label="Format(s)",
        name="format",
        value=formats_val,
        optional=True,
        options=formats,
        help="Leave empty to auto-generate filtered list at runtime based on connections.",
    )
    source["options"] = [{"value": v, "label": v} for v in trans.app.datatypes_registry.datatypes_by_extension.keys()]
    format_value = TextToolParameter(None, source)
    return format_value


class InputModuleState(TypedDict, total=False):
    optional: bool
    format: list[str]
    tag: str


class InputModule(WorkflowModule):
    default_optional = False

    def get_runtime_state(self):
        state = DefaultToolState()
        state.inputs = dict(input=NO_REPLACEMENT)
        return state

    def get_all_inputs(self, data_only=False, connectable_only=False) -> list[InputDescription]:
        return []

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step,
        use_cached_job: bool = False,
    ) -> bool | None:
        invocation = invocation_step.workflow_invocation
        step = invocation_step.workflow_step
        input_value = step.state.inputs["input"]
        if input_value is NO_REPLACEMENT:
            default_value = step.get_input_default_value(NO_REPLACEMENT)
            if default_value is not NO_REPLACEMENT:
                assert trans.history is not None
                input_value = raw_to_galaxy(trans.app, trans.history, default_value)

        step_outputs = dict(output=input_value)

        # Web controller may set copy_inputs_to_history, API controller always sets
        # inputs.
        if progress.copy_inputs_to_history:
            for input_dataset_hda in list(step_outputs.values()):
                content_type = input_dataset_hda.history_content_type
                if content_type == "dataset":
                    new_hda = input_dataset_hda.copy()
                    invocation.history.add_dataset(new_hda)
                    step_outputs["input_ds_copy"] = new_hda
                elif content_type == "dataset_collection":
                    new_hdca = input_dataset_hda.copy()
                    invocation.history.add_dataset_collection(new_hdca)
                    step_outputs["input_ds_copy"] = new_hdca
                else:
                    raise Exception("Unknown history content encountered")
        progress.set_outputs_for_input(invocation_step, step_outputs)
        return None

    def recover_mapping(self, invocation_step: WorkflowInvocationStep, progress: "WorkflowProgress"):
        super().recover_mapping(invocation_step, progress)
        progress.set_outputs_for_input(
            invocation_step, progress.outputs.get(invocation_step.workflow_step_id), already_persisted=True
        )

    def get_export_state(self):
        return self._parse_state_into_dict()

    def _parse_state_into_dict(self):
        inputs = self.state.inputs
        rval: InputModuleState = {}
        if "optional" in inputs:
            optional = bool(inputs["optional"])
        else:
            optional = self.default_optional
        rval["optional"] = optional
        if "format" in inputs:
            formats: list[str] | None = listify(inputs["format"])
        else:
            formats = None
        if formats:
            rval["format"] = formats
        if "tag" in inputs:
            tag = inputs["tag"]
        else:
            tag = None
        rval["tag"] = tag
        return rval

    def step_state_to_tool_state(self, state):
        state = safe_loads(state)
        if "format" in state:
            formats = state["format"]
            if formats:
                formats = ",".join(listify(formats))
                state["format"] = formats
        state = json.dumps(state)
        return state

    def save_to_step(self, step, detached=False):
        step.type = self.type
        step.tool_inputs = self._parse_state_into_dict()


class InputDataModule(InputModule):
    type = "data_input"
    name = "Input dataset"

    def get_all_outputs(self, data_only=False):
        parameter_def = self._parse_state_into_dict()
        format_def = parameter_def.get("format")
        optional = parameter_def["optional"]
        if format_def is None:
            extensions = ["input"]
        else:
            extensions = listify(format_def)
        return [dict(name="output", extensions=extensions, optional=optional)]

    def get_filter_set(self, connections=None):
        filter_set = set()  # Use a set to ensure unique extensions
        if connections:
            for oc in connections:
                for ic in oc.input_step.module.get_data_inputs():
                    if "extensions" in ic and ic["extensions"] != "input" and ic["name"] == oc.input_name:
                        filter_set.update(ic["extensions"])
        if not filter_set:
            filter_set = {"data"}
        return ", ".join(sorted(filter_set))

    def get_runtime_inputs(self, step, connections: Iterable[WorkflowStepConnection] | None = None):
        parameter_def = self._parse_state_into_dict()
        optional = parameter_def["optional"]
        tag = parameter_def["tag"]
        formats = parameter_def.get("format")
        if not formats:
            formats = self.get_filter_set(connections)
        else:
            formats = ",".join(listify(formats))
        data_src = dict(
            name="input", label=self.label, multiple=False, type="data", format=formats, tag=tag, optional=optional
        )
        default_unset = object()
        default = step.get_input_default_value(default_unset)
        if default is not default_unset:
            data_src["default"] = default
            # A default supplies the value when the input is omitted. Tool data
            # parameters cannot themselves be both optional and have a default.
            data_src["optional"] = False
        input_param = DataToolParameter(None, data_src, self.trans)
        return dict(input=input_param)

    def get_inputs(self):
        parameter_def = self._parse_state_into_dict()
        tag = parameter_def["tag"]
        tag_source = dict(
            name="tag",
            label="Tag filter",
            type="text",
            optional="true",
            value=tag,
            help="Tags to automatically filter inputs",
        )
        input_tag = TextToolParameter(None, tag_source)
        optional = parameter_def["optional"]
        inputs = {}
        inputs["optional"] = optional_param(optional)
        inputs["format"] = format_param(self.trans, parameter_def.get("format"))
        inputs["tag"] = input_tag
        return inputs


class InputDataCollectionModule(InputModule):
    type = "data_collection_input"
    name = "Input dataset collection"
    default_collection_type = "list"
    collection_type = default_collection_type

    def get_inputs(self):
        # migrated to frontend
        return {}

    def validate_state(self, state: dict[str, Any]) -> None:
        collection_type = state.get("collection_type")
        fields = state.get("fields")
        if collection_type:
            collection_type_description = COLLECTION_TYPE_DESCRIPTION_FACTORY.for_collection_type(
                collection_type,
                fields=fields,
            )
            collection_type_description.validate()
        if column_definitions := state.get("column_definitions"):
            validate_column_definitions(column_definitions)
        return None

    def get_runtime_inputs(self, step, connections: Iterable[WorkflowStepConnection] | None = None):
        parameter_def = self._parse_state_into_dict()
        collection_type = parameter_def["collection_type"]
        optional = parameter_def["optional"]
        tag = parameter_def["tag"]
        collection_param_source = dict(
            name="input",
            label=self.label,
            type="data_collection",
            collection_type=collection_type,
            tag=tag,
            optional=optional,
        )
        if "column_definitions" in parameter_def:
            collection_param_source["column_definitions"] = parameter_def["column_definitions"]
        if "fields" in parameter_def:
            collection_param_source["fields"] = parameter_def["fields"]
        if formats := parameter_def.get("format"):
            collection_param_source["format"] = ",".join(listify(formats))
        # TODO: this needs to land up part of DataCollectionToolParameter
        input_param = DataCollectionToolParameter(None, collection_param_source, self.trans)
        return dict(input=input_param)

    def get_all_outputs(self, data_only=False):
        parameter_def = self._parse_state_into_dict()
        format_def = parameter_def.get("format")
        optional = parameter_def["optional"]
        if format_def is None:
            extensions = ["input"]
        else:
            extensions = listify(format_def)
        return [
            dict(
                name="output",
                extensions=extensions,
                collection=True,
                collection_type=parameter_def.get("collection_type", self.default_collection_type),
                optional=optional,
            )
        ]

    def _parse_state_into_dict(self):
        state_as_dict = super()._parse_state_into_dict()
        if "collection_type" in (inputs := self.state.inputs):
            collection_type = inputs["collection_type"]
        else:
            collection_type = self.default_collection_type
        if "column_definitions" in inputs:
            column_definitions = inputs["column_definitions"]
        else:
            column_definitions = None
        if "fields" in inputs:
            fields = inputs["fields"]
        else:
            fields = None
        state_as_dict["collection_type"] = collection_type
        state_as_dict["fields"] = fields
        state_as_dict["column_definitions"] = column_definitions
        return state_as_dict


def _is_default_option(value, default_value) -> bool:
    """Whether a select option starts selected for a parameter default (any entry of a list default)."""
    if isinstance(default_value, list):
        return value in default_value
    return default_value is not None and value == default_value


def _parameter_def_list_to_options(parameter_value, default_value=None) -> list[OptionDict]:
    options: list[OptionDict] = []
    for item in parameter_value:
        if isinstance(item, dict):
            value = item["value"]
            label = item["label"] if "label" in item else value
        else:
            value = label = item
        options.append({"label": label, "value": value, "selected": _is_default_option(value, default_value)})
    return options


class InputParameterModule(WorkflowModule):
    POSSIBLE_PARAMETER_TYPES = POSSIBLE_PARAMETER_TYPES
    type = "parameter_input"
    name = "Input parameter"
    default_parameter_type = "text"
    default_optional = False
    default_default_value = None
    parameter_type = default_parameter_type
    optional = default_optional
    default_value = default_default_value

    def recover_state(self, state, **kwds):
        super().recover_state(state, **kwds)
        if kwds.get("from_tool_form", False):
            return
        # Decoding parses the default as the input's type. A default that parsing would change stays as saved,
        # so it is reported by get_errors and exported unchanged.
        saved_state = safe_loads(state)
        if "default" in saved_state and numeric_default_changes_when_parsed(
            saved_state["parameter_type"], saved_state["default"]
        ):
            specify_default = self.state.inputs["parameter_definition"]["optional"]["specify_default"]
            specify_default["default"] = saved_state["default"]

    def populate_state_from_tool_form(
        self, incoming: ToolStateJobInstanceT, errors: ParameterValidationErrorsT
    ) -> dict[str, Any]:
        # The default value field is shaped by the definition being edited (e.g. ``multiple``),
        # so recover that definition before validating against it.
        super().populate_state_from_tool_form(incoming, {})
        state = super().populate_state_from_tool_form(incoming, errors)
        parameter_def = self._parse_state_into_dict()
        if isinstance(parameter_def.get("default"), list) and not parameter_def.get("multiple"):
            errors.setdefault("parameter_definition|optional|specify_default|default", "a single value is required")
        return state

    def get_inputs(self):
        parameter_def = self._parse_state_into_dict()
        parameter_type = parameter_def["parameter_type"]
        select_source = dict(name="parameter_type", label="Parameter type", type="select", value=parameter_type)
        select_source["options"] = [
            {"value": "text", "label": "Text"},
            {"value": "integer", "label": "Integer"},
            {"value": "float", "label": "Float"},
            {"value": "boolean", "label": "Boolean (True or False)"},
            {"value": "color", "label": "Color"},
            {"value": "directory_uri", "label": "Directory URI"},
        ]
        input_parameter_type = SelectToolParameter(None, select_source)
        # encode following loop in description above instead
        for i, option in enumerate(input_parameter_type.static_options):
            option = list(option)
            if option[1] == parameter_type:
                # item 0 is option description, item 1 is value, item 2 is "selected"
                option[2] = True
                input_parameter_type.static_options[i] = tuple(option)

        parameter_type_cond = Conditional("parameter_definition")
        parameter_type_cond.test_param = input_parameter_type
        cases = []

        bounds, _ = split_numeric_bounds(parameter_def)
        if bounds and numeric_bounds_inverted(bounds):
            bounds = None
        for param_type in POSSIBLE_PARAMETER_TYPES:
            default_parameter = get_default_parameter(
                param_type,
                multiple=param_type == parameter_type and bool(parameter_def.get("multiple")),
                bounds=bounds if param_type == parameter_type else None,
            )

            optional_value = optional_param()
            optional_cond = Conditional("optional")
            optional_cond.test_param = optional_value

            when_this_type = ConditionalWhen()
            when_this_type.value = param_type
            when_this_type.inputs = {}
            when_this_type.inputs["optional"] = optional_cond

            specify_default_source = dict(
                name="specify_default",
                label="Specify a default value",
                type="boolean",
            )
            specify_default = BooleanToolParameter(None, specify_default_source)
            specify_default_cond = Conditional("specify_default")
            specify_default_cond.test_param = specify_default

            when_specify_default_true = ConditionalWhen()
            when_specify_default_true.value = "true"
            when_specify_default_true.inputs = {}
            when_specify_default_true.inputs["default"] = default_parameter

            when_specify_default_false = ConditionalWhen()
            when_specify_default_false.value = "false"
            when_specify_default_false.inputs = {}

            specify_default_cond_cases = [when_specify_default_true, when_specify_default_false]
            specify_default_cond.cases = specify_default_cond_cases

            when_true = ConditionalWhen()
            when_true.value = "true"
            when_true.inputs = {"default": specify_default_cond}

            when_false = ConditionalWhen()
            when_false.value = "false"
            # This is only present for backwards compatibility,
            # We don't need this conditional since you can set
            # a default value for optional and required parameters.
            # TODO: version the state and upgrade it to a simpler version
            when_false.inputs = {"default": specify_default_cond}

            optional_cases = [when_true, when_false]
            optional_cond.cases = optional_cases

            def regex_validator_definition():
                add_validators_repeat = Repeat("validators")
                add_validators_repeat.title = "Add validator to restrict valid input"
                add_validators_repeat.min = 0
                add_validators_repeat.max = math.inf
                add_validators_repeat.inputs = {
                    "regex_match": TextToolParameter(
                        None,
                        {
                            "optional": False,
                            "name": "regex_match",
                            "label": "Specify regular expression",
                            "help": "Provided [regular expression](gxhelp://programming.python.reg.ex) must match input value for input to be valid",
                            "help_format": "markdown",
                        },
                    ),
                    "regex_doc": TextToolParameter(
                        None,
                        {
                            "optional": False,
                            "name": "regex_doc",
                            "label": "Specify a message",
                            "help": "This message will be shown if the regular does not match the input",
                        },
                    ),
                    "regex_negate": BooleanToolParameter(
                        None,
                        {
                            "name": "regex_negate",
                            "label": "Reject values matching this expression",
                            "help": "If set, input values matching the regular expression are invalid",
                        },
                    ),
                }

                return add_validators_repeat

            if param_type == "text":
                specify_multiple_source = dict(
                    name="multiple",
                    label="Allow multiple selection",
                    help="Only applies when connected to multi-select parameter(s)",
                    type="boolean",
                )

                specify_multiple = BooleanToolParameter(None, specify_multiple_source)

                # Insert multiple option as first option, which is determined by dictionary insert order
                when_this_type.inputs = {
                    "multiple": specify_multiple,
                    "validators": regex_validator_definition(),
                    **when_this_type.inputs,
                }

                restrict_how_source: dict[str, str | list[dict[str, str | bool]]] = dict(
                    name="how", label="Restrict Text Values?", type="select"
                )
                restrict_how_source["options"] = [
                    {
                        "value": "none",
                        "label": "Do not specify restrictions (default).",
                    },
                    {
                        "value": "onConnections",
                        "label": "Attempt restriction based on connections.",
                    },
                    {
                        "value": "staticRestrictions",
                        "label": "Provide list of all possible values.",
                    },
                    {
                        "value": "staticSuggestions",
                        "label": "Provide list of suggested values.",
                    },
                ]
                restrictions_cond = Conditional("restrictions")
                restrictions_how = SelectToolParameter(None, restrict_how_source)
                restrictions_cond.test_param = restrictions_how

                when_restrict_none = ConditionalWhen()
                when_restrict_none.value = "none"
                when_restrict_none.inputs = {}

                when_restrict_connections = ConditionalWhen()
                when_restrict_connections.value = "onConnections"
                when_restrict_connections.inputs = {}

                when_restrict_static_restrictions = ConditionalWhen()
                when_restrict_static_restrictions.value = "staticRestrictions"
                when_restrict_static_restrictions.inputs = {}

                when_restrict_static_suggestions = ConditionalWhen()
                when_restrict_static_suggestions.value = "staticSuggestions"
                when_restrict_static_suggestions.inputs = {}

                # Repeats don't work - so use common separated list for now.

                # Use both restrictions and suggestions as each other's default so value preserved.
                restrictions_list = parameter_def.get("restrictions") or parameter_def.get("suggestions")
                if restrictions_list is None:
                    restrictions_list = []
                restriction_values = self._parameter_option_def_to_tool_form_str(restrictions_list)
                restrictions_source = dict(
                    name="restrictions",
                    label="Restricted Values",
                    value=restriction_values,
                    help="Comma-separated list of all permitted values",
                )
                restrictions = TextToolParameter(None, restrictions_source)

                suggestions_source = dict(
                    name="suggestions",
                    label="Suggested Values",
                    value=restriction_values,
                    help="Comma-separated list of some potential values",
                )
                suggestions = TextToolParameter(None, suggestions_source)

                when_restrict_static_restrictions.inputs["restrictions"] = restrictions
                when_restrict_static_suggestions.inputs["suggestions"] = suggestions

                restrictions_cond_cases = [
                    when_restrict_none,
                    when_restrict_connections,
                    when_restrict_static_restrictions,
                    when_restrict_static_suggestions,
                ]
                restrictions_cond.cases = restrictions_cond_cases
                when_this_type.inputs["restrictions"] = restrictions_cond

            if param_type in ("integer", "float"):
                specify_multiple = BooleanToolParameter(
                    None,
                    dict(
                        name="multiple",
                        label="Allow multiple values",
                        help="Only applies when connected to parameter(s) accepting multiple values, such as multiple column selections",
                        type="boolean",
                    ),
                )
                when_this_type.inputs = {"multiple": specify_multiple, **when_this_type.inputs}
            if param_type == "integer":
                when_this_type.inputs["min"] = IntegerToolParameter(
                    None,
                    {
                        "name": "min",
                        "optional": True,
                        "value": parameter_def.get("min", ""),
                        "label": "Set a minimum value for this input",
                    },
                )
                when_this_type.inputs["max"] = IntegerToolParameter(
                    None,
                    {
                        "name": "max",
                        "optional": True,
                        "value": parameter_def.get("max", ""),
                        "label": "Set a maximum value for this input",
                    },
                )
            if param_type == "float":
                when_this_type.inputs["min"] = FloatToolParameter(
                    None,
                    {
                        "name": "min",
                        "optional": True,
                        "value": parameter_def.get("min", ""),
                        "label": "Set a minimum value for this input",
                    },
                )
                when_this_type.inputs["max"] = FloatToolParameter(
                    None,
                    {
                        "name": "max",
                        "optional": True,
                        "value": parameter_def.get("max", ""),
                        "label": "Set a maximum value for this input",
                    },
                )
            if param_type == "directory_uri":
                when_this_type.inputs["validators"] = regex_validator_definition()
            when_this_type.inputs["extra_validators"] = HiddenToolParameter(
                None, {"name": "extra_validators", "value": ""}
            )

            cases.append(when_this_type)

        parameter_type_cond.cases = cases
        return {"parameter_definition": parameter_type_cond}

    def get_config_form(self, step=None):
        """Serializes input parameters of a module into input dictionaries."""
        group_inputs: list[dict[str, Any]] = []
        populate_model(self.trans, self.get_inputs(), self.state.inputs, group_inputs)
        return {"title": self.name, "inputs": group_inputs}

    def restrict_options(self, step, connections: Iterable[WorkflowStepConnection], default_value):
        try:
            static_options: list[list[ParameterOption]] = []
            # Retrieve possible runtime options for 'select' type inputs
            for connection in connections:
                # Well this isn't a great assumption...
                assert connection.input_step
                module = connection.input_step.module
                assert isinstance(module, (ToolModule, SubWorkflowModule))
                if isinstance(module, ToolModule):
                    assert module.tool
                    tool_inputs = module.tool.inputs  # may not be set, but we're catching the Exception below.

                    def callback(input, prefixed_name, context, **kwargs):
                        if prefixed_name != connection.input_name:  # noqa: B023
                            return
                        if isinstance(input, SelectToolParameter):
                            static_options.append(input.get_display_options(self.trans, context))

                    visit_input_values(tool_inputs, module.state.inputs, callback)
                elif isinstance(module, SubWorkflowModule):
                    subworkflow_input_name = connection.input_name
                    for step in module.subworkflow.input_steps:
                        if step.input_type == "parameter" and step.label == subworkflow_input_name:
                            # static_options are raw tuples, convert to ParameterOption namedtuples
                            # to match ToolModule path and support intersection logic
                            static_options.append(
                                [
                                    ParameterOption(*o)
                                    for o in step.module.get_runtime_inputs(step, connections=step.output_connections)[
                                        "input"
                                    ].static_options
                                ]
                            )

            options: list[OptionDict] | None = None
            if static_options and len(static_options) == 1:
                # If we are connected to a single option, just use it as is so order is preserved cleanly and such.
                options = [
                    {"label": o[0], "value": o[1], "selected": _is_default_option(o[1], default_value)}
                    for o in static_options[0]
                ]
            elif static_options:
                # Intersection based on values of multiple option connections.
                intxn_vals = set.intersection(*({option.value for option in options} for options in static_options))
                intxn_opts = {option for options in static_options for option in options if option.value in intxn_vals}
                collapsed_labels = defaultdict(set)  # Collapse labels with same values
                for option in intxn_opts:
                    collapsed_labels[option.value].add(option.name)
                options = [
                    {
                        "label": ", ".join(labels),
                        "value": value,
                        "selected": _is_default_option(value, default_value),
                    }
                    for value, labels in collapsed_labels.items()
                ]
                options.sort(key=lambda x: x["label"])

            return options
        except Exception:
            log.debug("Failed to generate options for text parameter, falling back to free text.", exc_info=True)

    def get_errors(self, **kwargs):
        return self._definition_error(check_default_range=True)

    def get_run_form_warning(self) -> str | None:
        """The step error to show with the input on the run form.

        The run form's number fields report a value outside the input's bounds themselves, so an out-of-range
        default is left to them.
        """
        return self._definition_error(check_default_range=False)

    def _definition_error(self, check_default_range: bool) -> str | None:
        parameter_def = self._parse_state_into_dict()
        bounds, _ = split_numeric_bounds(parameter_def)
        if bounds and (inverted_bounds_error := self._inverted_bounds_error(bounds)):
            return inverted_bounds_error
        return self._default_error(parameter_def, check_range=check_default_range)

    def _input_name(self) -> str:
        return f"Workflow input '{self.label}'" if self.label else "A workflow input"

    def _inverted_bounds_error(self, bounds: NumericBounds) -> str | None:
        if not numeric_bounds_inverted(bounds):
            return None
        return f"{self._input_name()} has a minimum ({bounds['min']}) greater than its maximum ({bounds['max']})."

    def _default_error(self, parameter_def: dict[str, Any], check_range: bool) -> str | None:
        reason = numeric_default_error(parameter_def, check_range=check_range)
        if reason is None:
            return None
        return f"{self._input_name()} has an invalid default value ({parameter_def['default']}): {reason}."

    def get_runtime_inputs(self, step, connections: Iterable[WorkflowStepConnection] | None = None):
        parameter_def = self._parse_state_into_dict()
        parameter_type = parameter_def["parameter_type"]
        optional = parameter_def["optional"]
        default_value_set = "default" in parameter_def
        default_value = parameter_def.get("default", self.default_default_value)
        if parameter_type not in POSSIBLE_PARAMETER_TYPES:
            raise ValueError("Invalid parameter type for workflow parameters encountered.")

        # Optional parameters for tool input source definition.
        parameter_kwds: dict[str, Any] = {}
        if "multiple" in parameter_def:
            parameter_kwds["multiple"] = parameter_def["multiple"]

        is_text = parameter_type == "text"
        if is_text and default_value is not None and parameter_def.get("multiple"):
            default_values = default_value if isinstance(default_value, list) else [default_value]
            if any(not isinstance(value, str) for value in default_values):
                raise ParameterValueError("the attribute 'value' must be text", "input")
        restricted_inputs = False

        # Really is just an attempt - tool module may not be available (small problem), get_options may really depend on other
        # values we are not setting, so this isn't great. Be sure to just fallback to text in this case.
        attemptRestrictOnConnections = is_text and parameter_def.get("restrictOnConnections") and connections
        if attemptRestrictOnConnections:
            connections = cast(Iterable[WorkflowStepConnection], connections)
            restricted_options = self.restrict_options(step, connections=connections, default_value=default_value)
            if restricted_options is not None:
                restricted_inputs = True
                parameter_kwds["options"] = restricted_options

        if is_text and not restricted_inputs and parameter_def.get("restrictions"):
            restriction_values = parameter_def.get("restrictions")
            parameter_kwds["options"] = _parameter_def_list_to_options(restriction_values, default_value)
            restricted_inputs = True

        # Pass bounds as min/max so the run form gets them; the parameter adds an equivalent implicit range validator.
        bounds, validators = split_numeric_bounds(parameter_def)
        if bounds:
            if inverted_bounds_error := self._inverted_bounds_error(bounds):
                raise RequestParameterInvalidException(inverted_bounds_error)
            parameter_kwds.update(bounds)
        if validators:
            parameter_kwds["validators"] = validators

        client_parameter_type = parameter_type
        if restricted_inputs:
            client_parameter_type = "select"

        parameter_class = parameter_types[client_parameter_type]

        if default_value_set:
            if client_parameter_type != "select":
                parameter_kwds["value"] = default_value
            if parameter_type == "boolean":
                parameter_kwds["checked"] = default_value

        if is_text and parameter_def.get("suggestions") is not None:
            suggestion_values = parameter_def.get("suggestions")
            parameter_kwds["options"] = _parameter_def_list_to_options(suggestion_values)

        input_source_dict = dict(
            name="input", label=self.label, type=client_parameter_type, optional=optional, **parameter_kwds
        )
        input_source = get_input_source(input_source_dict, trusted=False)
        input = parameter_class(None, input_source)
        if isinstance(input, SelectToolParameter):
            input.default_to_first_option = False
        return dict(input=input)

    def get_runtime_state(self):
        state = DefaultToolState()
        state.inputs = dict(input=NO_REPLACEMENT)
        return state

    def get_all_outputs(self, data_only=False):
        if data_only:
            return []

        parameter_def = self._parse_state_into_dict()
        return [
            dict(
                name="output",
                label=self.label,
                type=parameter_def.get("parameter_type"),
                optional=parameter_def["optional"],
                multiple=parameter_def.get("multiple", False),
                parameter=True,
            )
        ]

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step: "WorkflowInvocationStep",
        use_cached_job: bool = False,
    ) -> bool | None:
        input_value = self.get_input_value(progress, invocation_step)
        input_param = self.get_runtime_inputs(self)["input"]
        # TODO: raise DelayedWorkflowEvaluation if replacement not ready ? Need test
        try:
            is_unset_optional = input_value is NO_REPLACEMENT and input_param.optional
            if not is_unset_optional and not isinstance(
                input_value,
                (
                    model.DatasetInstance,
                    model.HistoryDatasetCollectionAssociation,
                    model.DatasetCollection,
                    model.DatasetCollectionElement,
                ),
            ):
                # We could attempt to turn expression.json datasets back into validatable values,
                # but then we'd have to delay scheduling until they are ready. workflow parmater value validators are
                # likely most important for parent workflows, where they run on primitive values.
                input_param.validate(input_value, trans)
        except ValueError as e:
            details = str(e)
            if isinstance(e, ParameterValueError):
                # Match run_request.py: name the step, not the runtime parameter "input".
                details = f"{self.label or invocation_step.workflow_step.order_index + 1}: {e.message_suffix}"
            raise FailWorkflowEvaluation(
                why=InvocationFailureWorkflowParameterInvalid(
                    reason=FailureReason.workflow_parameter_invalid,
                    workflow_step_id=invocation_step.workflow_step.id,
                    details=details,
                )
            )
        step_outputs = dict(output=input_value)
        progress.set_outputs_for_input(invocation_step, step_outputs)
        return None

    def get_input_value(self, progress: "WorkflowProgress", invocation_step: "WorkflowInvocationStep"):
        step = invocation_step.workflow_step
        if step.id in progress.inputs_by_step_id:
            input_value = progress.inputs_by_step_id[step.id]
        else:
            assert step.state
            input_value = step.state.inputs["input"]
        if input_value is NO_REPLACEMENT:
            default_value = step.get_input_default_value(NO_REPLACEMENT)
            # TODO: look at parameter type and infer if value should be a dictionary
            # instead. Guessing only field parameter types in CWL branch would have
            # default as dictionary like this.
            if not isinstance(default_value, dict):
                default_value = {"value": default_value}
            input_value = default_value.get("value", NO_REPLACEMENT)
        return input_value

    def recover_mapping(self, invocation_step: "WorkflowInvocationStep", progress: "WorkflowProgress"):
        input_value = self.get_input_value(progress, invocation_step)
        step_outputs = dict(output=input_value)
        progress.set_outputs_for_input(invocation_step, step_outputs, already_persisted=True)

    def step_state_to_tool_state(self, state):
        state = safe_loads(state)
        if not isinstance(state, dict) or "parameter_type" not in state:
            raise RequestParameterInvalidException(
                f"Workflow parameter input step state must define 'parameter_type', got {state!r}"
            )
        parameter_type = state["parameter_type"]
        default_set, default_value = False, None
        if "default" in state:
            default_set = True
            default_value = state["default"]
        multiple = state.get("multiple")
        source_validators = state.get("validators")
        restrictions = state.get("restrictions")
        restrictOnConnections = state.get("restrictOnConnections")
        suggestions = state.get("suggestions")
        restrictions_how = "none"
        if restrictions is not None:
            restrictions_how = "staticRestrictions"
        if suggestions is not None:
            restrictions_how = "staticSuggestions"
        elif restrictOnConnections:
            restrictions_how = "onConnections"

        state = {
            "parameter_definition": {
                "parameter_type": parameter_type,
                "optional": {"optional": str(state.get("optional", False))},
            }
        }
        if multiple is not None:
            state["parameter_definition"]["multiple"] = multiple
        if source_validators is not None:
            # the form definition can change from Galaxy to Galaxy fairly freely, but the source validators are persisted
            # and need to be consistent - here we convert the persisted/YAML tool definition version to the "tool form" version.
            state["parameter_definition"].update(validators_to_form(parameter_type, source_validators))
        state["parameter_definition"]["restrictions"] = {}
        state["parameter_definition"]["restrictions"]["how"] = restrictions_how

        if restrictions_how == "staticRestrictions":
            state["parameter_definition"]["restrictions"]["restrictions"] = self._parameter_option_def_to_tool_form_str(
                restrictions
            )
        if restrictions_how == "staticSuggestions":
            state["parameter_definition"]["restrictions"]["suggestions"] = self._parameter_option_def_to_tool_form_str(
                suggestions
            )
        if default_set:
            state["parameter_definition"]["optional"]["specify_default"] = {}
            state["parameter_definition"]["optional"]["specify_default"]["specify_default"] = True
            state["parameter_definition"]["optional"]["specify_default"]["default"] = default_value
        state = json.dumps(state)
        return state

    def _parameter_option_def_to_tool_form_str(self, parameter_def):
        return ",".join(f"{o['value']}:{o['label']}" if isinstance(o, dict) else o for o in parameter_def)

    def get_export_state(self):
        export_state = self._parse_state_into_dict()
        return export_state

    def _parse_state_into_dict(self):
        inputs = self.state.inputs
        rval = {}
        # 19.0X tool state...
        if "parameter_type" in inputs:
            rval.update({"parameter_type": inputs["parameter_type"], "optional": False})
        # expanded tool state...
        elif "parameter_definition" in inputs:
            parameters_def = inputs["parameter_definition"]
            if "optional" in parameters_def:
                optional_state = parameters_def["optional"]
                optional = bool(optional_state["optional"])
                if "specify_default" in optional_state and bool(optional_state["specify_default"]["specify_default"]):
                    rval["default"] = optional_state["specify_default"]["default"]
            else:
                optional = False
            if "multiple" in parameters_def:
                rval["multiple"] = parameters_def["multiple"]
            rval["validators"] = validators_from_form(parameters_def)
            restrictions_cond_values = parameters_def.get("restrictions")
            if restrictions_cond_values:

                def _string_to_parameter_def_option(str_value):
                    items = []
                    for option_part in str_value.split(","):
                        option_part = option_part.strip()
                        if ":" not in option_part:
                            items.append(option_part)
                        else:
                            value, label = option_part.split(":", 1)
                            items.append({"value": value, "label": label})
                    return items

                # how better be in here.
                how = restrictions_cond_values["how"]
                if how == "none":
                    pass
                elif how == "onConnections":
                    rval["restrictOnConnections"] = True
                elif how == "staticRestrictions":
                    restriction_values = restrictions_cond_values["restrictions"]
                    rval.update({"restrictions": _string_to_parameter_def_option(restriction_values)})
                elif how == "staticSuggestions":
                    suggestion_values = restrictions_cond_values["suggestions"]
                    rval.update({"suggestions": _string_to_parameter_def_option(suggestion_values)})
                else:
                    log.warning("Unknown restriction conditional type encountered for workflow parameter.")

            rval.update({"parameter_type": parameters_def["parameter_type"], "optional": optional})
        else:
            rval.update({"parameter_type": self.default_parameter_type, "optional": self.default_optional})
        return rval

    def save_to_step(self, step, detached=False):
        step.type = self.type
        tool_inputs = self._parse_state_into_dict()
        try:
            check_validators(tool_inputs["parameter_type"], tool_inputs.get("validators", []))
        except ValueError as e:
            label = f"'{self.label}'" if self.label else "(unlabeled)"
            raise exceptions.RequestParameterInvalidException(
                f"Invalid validator on workflow parameter input {label}: {e}"
            )
        step.tool_inputs = tool_inputs


class PauseModule(WorkflowModule):
    """Initially this module will unconditionally pause a workflow - will aim
    to allow conditional pausing later on.
    """

    type = "pause"
    name = "Pause for dataset review"

    def get_all_inputs(self, data_only=False, connectable_only=False) -> list[InputDescription]:
        input = InputDescription(
            name="input",
            label="Dataset for Review",
            multiple=False,
            extensions="input",
            input_type="dataset",
        )
        return [input] if not data_only else []

    def get_all_outputs(self, data_only=False):
        return [dict(name="output", label="Reviewed Dataset", extensions=["input"])]

    def get_runtime_state(self):
        state = DefaultToolState()
        state.inputs = {}
        return state

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step,
        use_cached_job: bool = False,
    ) -> bool | None:
        step = invocation_step.workflow_step
        progress.mark_step_outputs_delayed(step, why="executing pause step")
        return None

    def recover_mapping(self, invocation_step, progress):
        if invocation_step:
            step = invocation_step.workflow_step
            action = invocation_step.action
            if action:
                connection = step.input_connections_by_name["input"][0]
                replacement = progress.replacement_for_connection(connection)
                progress.set_step_outputs(invocation_step, {"output": replacement})
                return
            elif action is False:
                raise CancelWorkflowEvaluation(
                    why=InvocationCancellationReviewFailed(
                        reason=CancelReason.cancelled_on_review, workflow_step_id=step.id
                    )
                )
        delayed_why = "workflow paused at this step waiting for review"
        dependencies = []
        if invocation_step:
            dependencies.append(SchedulingDependency(DependencyType.WORKFLOW_INVOCATION_STEP, invocation_step.id))
        raise DelayedWorkflowEvaluation(why=delayed_why, dependencies=dependencies)

    def do_invocation_step_action(self, step, action):
        """Update or set the workflow invocation state action - generic
        extension point meant to allows users to interact with interactive
        workflow modules. The action object returned from this method will
        be attached to the WorkflowInvocationStep and be available the next
        time the workflow scheduler visits the workflow.
        """
        return bool(action)


class PickValueModule(WorkflowModule):
    """Workflow module that selects among conditional branch outputs.

    Accepts N inputs from conditional steps and produces a single output
    based on the configured selection mode. Supports first_non_null,
    first_or_skip, the_only_non_null, and all_non_null modes.
    """

    type = "pick_value"
    name = "Pick Value"

    MODES = ("first_non_null", "first_or_skip", "the_only_non_null", "all_non_null")

    def __init__(self, trans: "ProvidesHistoryContext", content_id=None, **kwds):
        super().__init__(trans, content_id=content_id, **kwds)
        self.post_job_actions: dict[str, Any] = {}

    @classmethod
    def from_dict(Class, trans: "ProvidesHistoryContext", d, **kwds):
        module = super().from_dict(trans, d, **kwds)
        module.post_job_actions = d.get("post_job_actions", {})
        return module

    @classmethod
    def from_workflow_step(Class, trans: "ProvidesHistoryContext", step, **kwds):
        module = super().from_workflow_step(trans, step, **kwds)
        module.post_job_actions = {}
        for pja in step.post_job_actions:
            module.post_job_actions[pja.action_type + pja.output_name] = pja
        return module

    def get_post_job_actions(self, incoming):
        return self.post_job_actions

    def get_inputs(self):
        # State managed by frontend Vue component, not backend forms
        return {}

    def validate_state(self, inputs: dict[str, Any]) -> None:
        mode = inputs.get("mode")
        if mode and mode not in self.MODES:
            raise ValueError(f"Invalid pick_value mode: {mode}")

    def get_export_state(self):
        return self._get_state_dict()

    def _get_state_dict(self):
        mode = self.state.inputs.get("mode", "first_non_null")
        num_inputs = self.state.inputs.get("num_inputs", 2)
        return {"mode": mode, "num_inputs": num_inputs}

    def save_to_step(self, step, detached=False):
        step.type = self.type
        step.tool_inputs = self._get_state_dict()
        for k, v in self.post_job_actions.items():
            pja = self._to_pja(k, v, step)
            if not detached:
                self.trans.sa_session.add(pja)

    @property
    def _num_inputs(self):
        """Number of input terminals — at least 2, grows with connections."""
        num_from_state = self.state.inputs.get("num_inputs", 2)
        num_from_connections = 0
        if hasattr(self, "workflow_step") and self.workflow_step:
            num_from_connections = len(self.workflow_step.input_connections_by_name)
        return max(2, num_from_state, num_from_connections)

    def get_all_inputs(self, data_only=False, connectable_only=False) -> list[InputDescription]:
        inputs: list[InputDescription] = []
        # N connected terminals + 1 empty terminal for grow-on-connect
        for i in range(self._num_inputs + 1):
            inputs.append(
                InputDescription(
                    name=f"input_{i}",
                    label=f"Input {i}",
                    multiple=False,
                    extensions=["input"],
                    input_type="dataset",
                    optional=True,
                )
            )
        return inputs

    def get_all_outputs(self, data_only=False):
        mode = self.state.inputs.get("mode", "first_non_null")
        if mode == "all_non_null":
            return [
                dict(
                    name="output",
                    label="Picked values",
                    extensions=["input"],
                    collection=True,
                    collection_type="list",
                )
            ]
        return [
            dict(
                name="output",
                label="Picked value",
                extensions=["input"],
            )
        ]

    def get_runtime_state(self):
        state = DefaultToolState()
        state.inputs = {}
        return state

    def _pick_from_replacements(self, trans: "ProvidesHistoryContext", invocation_step, mode, replacements):
        """Apply pick logic to a list of replacement values. Returns the picked output."""
        step = invocation_step.workflow_step
        non_null = [r for r in replacements if not is_null_or_skipped(r, step)]

        if mode == "first_non_null":
            if not non_null:
                raise FailWorkflowEvaluation(
                    why=InvocationFailureExpressionEvaluationFailed(
                        reason=FailureReason.expression_evaluation_failed,
                        workflow_step_id=step.id,
                    )
                )
            return non_null[0]

        elif mode == "first_or_skip":
            if not non_null:
                return self._create_skipped_output(trans, invocation_step)
            return non_null[0]

        elif mode == "the_only_non_null":
            if len(non_null) != 1:
                raise FailWorkflowEvaluation(
                    why=InvocationFailureExpressionEvaluationFailed(
                        reason=FailureReason.expression_evaluation_failed,
                        workflow_step_id=step.id,
                    )
                )
            return non_null[0]

        elif mode == "all_non_null":
            return self._create_collection_from_list(trans, invocation_step, non_null)

        else:
            raise ValueError(f"Unknown pick_value mode: {mode}")

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step,
        use_cached_job: bool = False,
    ) -> bool | None:
        step = invocation_step.workflow_step
        mode = step.tool_inputs.get("mode", "first_non_null") if step.tool_inputs else "first_non_null"
        all_inputs = self.get_all_inputs()

        self._ensure_inputs_ready(trans, progress, step, mode, all_inputs)

        if collection_info := self.plan_map_over(progress, step, all_inputs):
            output = self._execute_mapped(trans, invocation_step, mode, all_inputs, collection_info)
        else:
            # Gather replacements from each named input terminal, in order
            replacements = []
            for input_dict in all_inputs:
                replacement = progress.replacement_for_input(trans, step, input_dict)
                if replacement is not NO_REPLACEMENT:
                    replacements.append(replacement)
            output = self._pick_from_replacements(trans, invocation_step, mode, replacements)

        progress.set_step_outputs(invocation_step, {"output": output})
        self._apply_post_job_actions(trans, step, output, progress.effective_replacement_dict())
        return None

    def _ensure_inputs_ready(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        step: WorkflowStep,
        mode: str,
        all_inputs: list[InputDescription],
    ) -> None:
        """Delay until the inputs that could be picked are produced.

        Picking reads the inputs, and the output aliases the picked dataset (so post job
        actions would mutate it). first_* modes stop at the first ready non-null dataset.
        """
        stops_at_first_value = mode in ("first_non_null", "first_or_skip")
        for input_dict in all_inputs:
            replacement = progress.replacement_for_input(trans, step, input_dict, require_ready=True)
            if (
                stops_at_first_value
                and isinstance(replacement, model.HistoryDatasetAssociation)
                and not is_null_or_skipped(replacement, step)
            ):
                return

    def _execute_mapped(self, trans: "ProvidesHistoryContext", invocation_step, mode, all_inputs, collection_info):
        """Execute pick_value mapped over collection inputs."""
        invocation = invocation_step.workflow_invocation
        history = invocation.history

        # Build a map of input_name -> input_dict for quick lookup
        input_names = {d["name"] for d in all_inputs}

        per_element_outputs: list[tuple[str, Any]] = []
        for iteration_elements, _when_value in collection_info.slice_collections():
            # For each slice, extract per-element replacements
            replacements = []
            for input_dict in all_inputs:
                name = input_dict["name"]
                if iteration_elements and name in iteration_elements:
                    dce = iteration_elements[name]
                    replacement = dce.hda if hasattr(dce, "hda") and dce.hda else dce.child_collection
                else:
                    # Input not part of the mapped collection — not connected
                    replacement = NO_REPLACEMENT
                if replacement is not NO_REPLACEMENT:
                    replacements.append(replacement)

            element_output = self._pick_from_replacements(trans, invocation_step, mode, replacements)
            # Track the identifier from the first mapped input for naming
            first_mapped = (
                next(
                    (iteration_elements[n] for n in sorted(iteration_elements) if n in input_names),
                    None,
                )
                if iteration_elements
                else None
            )
            identifier = first_mapped.element_identifier if first_mapped else str(len(per_element_outputs))
            per_element_outputs.append((identifier, element_output))

        # Build the output collection from per-element outputs
        return self._create_mapped_output_collection(trans, history, mode, per_element_outputs)

    def _create_skipped_output(self, trans: "ProvidesHistoryContext", invocation_step):
        """Create a skipped HDA for first_or_skip when all inputs are null."""
        invocation = invocation_step.workflow_invocation
        history = invocation.history
        hda = model.HistoryDatasetAssociation(
            name="Pick Value - skipped",
            history=history,
            create_dataset=True,
            flush=False,
        )
        history.add_dataset(hda)
        object_store_populator = ObjectStorePopulator(trans.app, trans.user)
        hda.set_skipped(object_store_populator, replace_dataset=False)
        trans.sa_session.add(hda)
        # The callers reference the HDA by id
        trans.sa_session.flush()
        return hda

    def _create_collection_from_list(self, trans: "ProvidesHistoryContext", invocation_step, hdas):
        """Create an HDCA from a list of non-null HDAs for all_non_null mode."""
        invocation = invocation_step.workflow_invocation
        history = invocation.history
        elements = []
        for i, hda in enumerate(hdas):
            elements.append(
                dict(
                    name=str(i),
                    src="hda",
                    id=hda.id,
                )
            )
        collection_manager = trans.app.dataset_collection_manager
        hdca = collection_manager.create(
            trans,
            history,
            name="Pick Value - all non-null",
            collection_type="list",
            element_identifiers=elements,
        )
        return hdca

    def _create_mapped_output_collection(self, trans: "ProvidesHistoryContext", history, mode, per_element_outputs):
        """Create an implicit output collection from per-element pick results.

        For single-value modes (first_non_null, etc.), creates a flat list of HDAs.
        For all_non_null mode, creates a list:list where each element is a sub-collection.
        """
        collection_manager = trans.app.dataset_collection_manager
        if mode == "all_non_null":
            # Each element is an HDCA — build list:list
            elements = []
            for identifier, hdca in per_element_outputs:
                elements.append(
                    dict(
                        name=identifier,
                        src="hdca",
                        id=hdca.id,
                    )
                )
            return collection_manager.create(
                trans,
                history,
                name="Pick Value - mapped all non-null",
                collection_type="list:list",
                element_identifiers=elements,
            )
        else:
            # Each element is an HDA — build flat list
            elements = []
            for identifier, hda in per_element_outputs:
                elements.append(
                    dict(
                        name=identifier,
                        src="hda",
                        id=hda.id,
                    )
                )
            return collection_manager.create(
                trans,
                history,
                name="Pick Value - mapped",
                collection_type="list",
                element_identifiers=elements,
            )

    def _apply_post_job_actions(self, trans: "ProvidesAppContext", step, output, replacement_dict):
        """Apply post job actions directly to module output via ActionBox.

        Uses execute_on_mapped_over which operates on step_outputs dict
        rather than requiring a Job object. Skipped outputs are left untouched.
        """
        if is_null_or_skipped(output, step):
            return
        step_outputs = {"output": output}
        step_inputs: dict[str, Any] = {}
        for pja in step.post_job_actions:
            ActionBox.execute_on_mapped_over(trans, trans.sa_session, pja, step_inputs, step_outputs, replacement_dict)

    @staticmethod
    def _to_pja(key, value, step):
        if isinstance(value, PostJobAction):
            return value
        if not isinstance(value, dict):
            raise TypeError(f"Expected PostJobAction or dict for PJA '{key}', got {type(value)}")
        return PostJobAction(
            value["action_type"],
            step,
            value.get("output_name"),
            value.get("action_arguments"),
        )


class WorkflowToolRequestState(StrEnum):
    """Validity of the request_internal captured for a tool step.

    Persisted on ``ToolRequest.request_state``. Distinct from
    ``ToolRequest.state`` (the async lifecycle column).
    """

    NOT_VALIDATED = "not_validated"
    VALIDATED = "validated"
    VALIDATION_FAILED = "validation_failed"


def _mapped_inputs_from_collection_info(collection_info) -> dict[str, MappedCollectionInput]:
    """Reduce a MatchingCollections to source-neutral per-input map-over descriptors.

    The workflow path only ever links collections (linked=True); cross-product
    map-over is not produced here.
    """
    mapped: dict[str, MappedCollectionInput] = {}
    collections = getattr(collection_info, "collections", None)
    if not collections:
        return mapped
    subcollection_types = getattr(collection_info, "subcollection_types", None) or {}
    for input_name, item in collections.items():
        src = "dce" if isinstance(item, model.DatasetCollectionElement) else "hdca"
        subcollection_type = subcollection_types.get(input_name)
        map_over_type = getattr(subcollection_type, "collection_type", None)
        mapped[input_name] = MappedCollectionInput(
            src=src,
            id=item.id,
            map_over_type=map_over_type,
            linked=True,
        )
    return mapped


def _capture_workflow_tool_request_state(
    trans: "ProvidesAppContext",
    tool,
    step,
    collection_info,
    history,
    resolve_execution_state: Callable[[Any], Any],
    param_combinations: list[dict[str, Any]],
) -> tuple[
    RequestInternalDereferencedToolState | None,
    list[JobInternalToolState] | None,
    ToolRequest | None,
]:
    """Synthesize + validate request_internal for a workflow tool step and
    persist it as a :class:`ToolRequest` row.

    Best-effort and execution-neutral: any failure returns
    ``(None, None, None)`` so the standard ``execute.py`` path simply runs
    without a ToolRequest linkage. Never raises — workflows legitimately
    execute effective state a tool-request validator would reject.

    Outcome taxonomy (consumers in :mod:`galaxy.managers.workflow_request_state`
    only trust ``ToolRequest.request_state == "validated"``; the structural
    payload is preserved on ``validation_failed`` so the History Graph still
    sees input refs):
      - skipped conditional step -> no ToolRequest minted (no request to record)
      - converter guard or meta-model rejection -> minted with
        ``request_state="validation_failed"`` and the structural payload, quiet
      - anything else -> minted with ``request_state="validation_failed"``,
        log.warning (capture-code defect, surfaced rather than swallowed)
    """
    parameters = getattr(tool, "parameters", None)
    if parameters is None:
        return None, None, None
    request_internal: RequestInternalToolState | None = None
    validated_template: RequestInternalDereferencedToolState | None = None
    validated_combinations: list[JobInternalToolState] | None = None
    request_state = WorkflowToolRequestState.NOT_VALIDATED
    try:
        parameter_bundle = ToolParameterBundleModel(parameters=parameters)
        mapped_inputs = _mapped_inputs_from_collection_info(collection_info)

        # Whole-step request template: resolve every connection once with no
        # map-over slicing (rederived from the step, never a representative
        # job). Mapped inputs are overwritten by the converter from
        # collection_info, so their resolved value is irrelevant - null them
        # before projection so a parent collection sitting at a data parameter
        # does not trip state serialization. collection_info names them by
        # their flat path, so look them up by path at any depth.
        resolved_state, _, _ = resolve_execution_state(None)
        template_inputs = visit_input_values_with_path(
            parameter_bundle,
            JobInternalToolState(resolved_state.inputs),
            lambda parameter, value, path: None if path in mapped_inputs else VISITOR_NO_REPLACEMENT,
        )
        # to_decoded_json maps resolved model objects -> {src, id} (the same
        # projection expand_meta_parameters_async uses to build job_internal);
        # params_to_json_internal would emit the legacy value_to_basic shape.
        template_json = to_decoded_json(template_inputs)
        request_internal = from_workflow_execution_state(template_json, mapped_inputs, parameter_bundle)
        validated_template = RequestInternalDereferencedToolState(request_internal.input_state)
        validated_template.validate(parameter_bundle, f"{tool.id} (request internal model)")

        # Per-job leg, in lockstep with the workflow's own param_combinations
        # (zipped by position in execute.py); no re-expansion.
        validated_combinations = []
        # The model depends only on the tool and can take a second to build, so build it once for all jobs.
        job_internal_model = JobInternalToolState.lazy_parameter_model_for(
            parameter_bundle, name=f"{tool.id} (job internal model)"
        )
        for param_combination in param_combinations:
            job_json = without_repeat_indexes(to_decoded_json(param_combination))
            job_json.pop("__when_value__", None)
            job_json = fill_static_defaults(job_json, parameter_bundle, tool.profile)
            job_internal = JobInternalToolState(job_json)
            validate_against_model(job_internal_model(), job_internal.input_state)
            validated_combinations.append(job_internal)
        request_state = WorkflowToolRequestState.VALIDATED
    except SkipWorkflowStepEvaluation:
        # Conditional step whose `when` resolved falsy: nothing to capture.
        return None, None, None
    except (RequestInternalToWorkflowStateError, exceptions.RequestParameterInvalidException) as e:
        log.debug(
            "Workflow tool request state invalid for tool %s: %s",
            getattr(tool, "id", "?"),
            unicodify(e),
        )
        request_state = WorkflowToolRequestState.VALIDATION_FAILED
        validated_combinations = None
    except Exception as e:
        # Capture-code defect, not workflow-invalid state. Drop the partial
        # payload so no ToolRequest is minted.
        log.warning(
            "Unexpected error capturing workflow tool request state for tool %s: %s",
            getattr(tool, "id", "?"),
            unicodify(e),
            exc_info=True,
        )
        return None, None, None

    # No structural payload to record — fail open, no ToolRequest.
    if request_internal is None:
        return None, None, None

    # Persistence is best-effort and execution-neutral: an exception here
    # (e.g. ``tool.tool_source.to_string()`` on a tool with no serializable
    # source, or a unique-constraint race we cannot recover) must not abort
    # workflow scheduling. Savepoint scopes the flush so a failure rolls back
    # to clean transaction state instead of poisoning the outer session.
    # begin_nested() flushes everything already pending in the session before
    # it emits SAVEPOINT, and a failure there rolls back the whole transaction.
    # Flush that unrelated scheduler state here, outside the best-effort block,
    # so its errors reach the scheduler instead of being reported as a
    # ToolRequest failure on a session that can no longer be used.
    trans.sa_session.flush()
    try:
        with trans.sa_session.no_autoflush, trans.sa_session.begin_nested():
            tool_source = get_or_create_tool_source(trans.sa_session, tool)
            tool_request = ToolRequest()
            tool_request.request = request_internal.input_state
            tool_request.tool_source = tool_source
            tool_request.history = history
            # `state` is the async-submission lifecycle (NEW/SUBMITTED/FAILED)
            # and does not apply to workflow-minted records; left NULL so
            # consumers can distinguish "captured workflow state" from
            # "pending async submission".
            tool_request.request_state = request_state.value
            trans.sa_session.add(tool_request)
    except Exception as e:
        log.warning(
            "Failed to persist ToolRequest for workflow tool step %s: %s",
            getattr(tool, "id", "?"),
            unicodify(e),
            exc_info=True,
        )
        return None, None, None
    _log_workflow_tool_request_state(trans, tool, step, collection_info, request_state)
    return validated_template, validated_combinations, tool_request


def _log_workflow_tool_request_state(
    trans: "ProvidesAppContext", tool, step, collection_info, request_state: WorkflowToolRequestState
) -> None:
    mapped_over = bool(getattr(collection_info, "collections", None))
    log.info(
        "workflow tool request state: tool_id=%s step=%s mapped_over=%s state=%s",
        getattr(tool, "id", "?"),
        getattr(step, "order_index", "?"),
        mapped_over,
        request_state.value,
    )
    execution_timer_factory = getattr(trans.app, "execution_timer_factory", None)
    statsd_client = getattr(execution_timer_factory, "galaxy_statsd_client", None)
    if statsd_client is not None:
        statsd_client.incr(f"galaxy.workflow_tool_request_state.{request_state.value}")


class StepInputFormDefault(NamedTuple):
    """A step input default that the editor's tool form shows as a parameter value."""

    name: str
    param: ToolParameter
    parent: dict[str, Any]
    value: Any


def step_input_form_defaults(
    inputs: ToolInputsT,
    state_inputs: dict[str, Any],
    defaults: dict[str, Any],
    connected_input_names: Collection[str],
    app,
) -> list[StepInputFormDefault]:
    """Find the step input defaults that the editor's tool form shows as parameter values.

    These are defaults on parameters that are not data inputs, are not connected, do not change
    other inputs (as conditional test parameters do) and are not set to a runtime value, and that
    the parameter can convert. ``value`` is the default as the saved form state decodes it.
    """
    form_defaults: list[StepInputFormDefault] = []
    if not defaults:
        return form_defaults

    def collect(input, prefixed_name, parent, value, **kwargs):
        if (
            prefixed_name not in defaults
            or prefixed_name in connected_input_names
            or isinstance(input, BaseDataToolParameter)
            or input.refresh_on_change
            or is_runtime_value(value)
        ):
            return
        try:
            # Round trip like the tool state, so a text or select default of 7 matches the form's "7".
            param = {input.name: input}
            saved = params_to_strings(param, {input.name: defaults[prefixed_name]}, app)
            default = params_from_strings(param, saved, app)[input.name]
        except Exception:
            return
        form_defaults.append(StepInputFormDefault(prefixed_name, input, parent, default))

    visit_input_values(inputs, state_inputs, collect)
    return form_defaults


def same_form_value(form_value: Any, default: Any) -> bool:
    """Compare a tool form value with a step input default, both decoded as the saved tool state.

    An empty value (``None`` or ``""``) matches the other empty value, as the form may submit either.
    """
    if form_value in (None, "") and default in (None, ""):
        return True
    return form_value == default


class ToolModule(WorkflowModule):
    type = "tool"
    name = "Tool"

    def __init__(
        self,
        trans: "ProvidesHistoryContext",
        tool_id,
        tool_version=None,
        exact_tools=True,
        tool_uuid=None,
        step_user_defined_tool: DynamicTool | None = None,
        **kwds,
    ):
        super().__init__(trans, content_id=tool_id, **kwds)
        self.tool_id = tool_id
        self.tool_version = str(tool_version) if tool_version else None
        self.tool_uuid = tool_uuid
        self.tool: Tool | None = None
        # ``toolbox_or_none`` because Celery workers run without a toolbox
        # (they build a toolbox-less ``GalaxyManagerApplication``); the plain
        # ``toolbox`` property asserts and would abort store export there.
        if trans.app.toolbox_or_none:
            tool_like: ToolLike | None = None
            if trans.user and tool_uuid:
                tool_like = trans.app.toolbox.get_unprivileged_tool_or_none(trans.user, tool_uuid=tool_uuid)
            if not tool_like and self.view_only and step_user_defined_tool is not None:
                # Whoever can view a workflow can view its steps, but only the owner of a
                # user-defined tool can look it up. Describe the step with the tool it stores.
                # This grants nothing: ``execute`` refuses view-only modules, and the tool
                # still denies ``allow_user_access`` to everyone but its owner.
                tool_like = trans.app.toolbox.dynamic_tool_to_tool(step_user_defined_tool)
            elif not tool_like:
                tool_like = trans.app.toolbox.get_tool(
                    tool_id, tool_version=tool_version, exact=exact_tools, tool_uuid=tool_uuid
                )
                if exact_tools and self.tool_version and not tool_uuid:
                    # A different version stays only for the workflow-safe update check
                    # below, which swaps it or drops it.
                    named_tool = trans.app.toolbox.get_tool_at_version(tool_id, self.tool_version)
                    if named_tool or (tool_like and str(tool_like.version) == self.tool_version):
                        tool_like = named_tool
            if tool_like:
                self.tool = trans.app.toolbox.materialize_tool(tool_like, reason="validation")
        if self.tool:
            current_tool_version = str(self.tool.version)
            if self.tool_version and self.tool_version != current_tool_version:
                # Prefer the workflow-safe update over the newest version, exact or not.
                safe_tool = get_safe_version_tool(trans.app.toolbox, self.tool, self.tool_version)
                if safe_tool:
                    self.tool = trans.app.toolbox.materialize_tool(safe_tool, reason="validation")
                elif exact_tools:
                    log.info(
                        f"Exact tool specified during workflow module creation for [{tool_id}] but couldn't find correct version [{tool_version}]."
                    )
                    self.tool = None
        self.post_job_actions: dict[str, Any] = {}
        self.runtime_post_job_actions: dict[str, Any] = {}
        self.workflow_outputs: list[dict[str, Any]] = []
        self.version_changes: list[str] = []

    # ---- Creating modules from various representations ---------------------

    @classmethod
    def resolve_tool_uuid(Class, trans: "ProvidesHistoryContext", d):
        """Resolve embedded tools with the user's permissions, creating and committing them if needed."""
        tool_id = d.get("content_id") or d.get("tool_id")
        tool_uuid = d.get("tool_uuid")
        tool_representation = d.get("tool_representation")
        if tool_representation and tool_representation.get("class") == "GalaxyUserTool":
            # Reuse a tool owned by this user, or create a private copy of the
            # embedded definition when importing another user's workflow.
            if trans.user is None:
                raise exceptions.InsufficientPermissionsException("User is not allowed to run unprivileged tools")
            if not (tool_uuid and trans.app.toolbox.get_unprivileged_tool_or_none(trans.user, tool_uuid=tool_uuid)):
                unprivileged_request = DynamicUnprivilegedToolCreatePayload(representation=tool_representation)
                dynamic_tool = trans.app.dynamic_tool_manager.create_unprivileged_tool(trans.user, unprivileged_request)
                tool_uuid = dynamic_tool.uuid
        elif tool_representation and tool_id is None and tool_uuid is None:
            if not trans.user_is_admin:
                raise exceptions.AdminRequiredException("Only admin users can create tools dynamically.")
            create_request = DynamicToolCreatePayload(src="representation", representation=tool_representation)
            dynamic_tool = trans.app.dynamic_tool_manager.create_tool(create_request)
            tool_uuid = dynamic_tool.uuid
        return tool_uuid

    @classmethod
    def from_dict(Class, trans: "ProvidesHistoryContext", d, **kwds):
        tool_id = d.get("content_id") or d.get("tool_id")
        tool_version = d.get("tool_version")
        if tool_version:
            tool_version = str(tool_version)
        tool_uuid = Class.resolve_tool_uuid(trans, d)
        if tool_version == "latest":
            # Resolve to the actual latest installed version via lineage rather than matching the exact GUID.
            # This mirrors what &version=latest does in the tool form.
            tool_version = None
            if tool_id:
                tool_id = remove_version_from_guid(tool_id) or tool_id
            kwds = dict(kwds, exact_tools=False)
        if tool_id is None and tool_uuid is None:
            raise exceptions.RequestParameterInvalidException(f"No content id could be located for for step [{d}]")
        module = super().from_dict(trans, d, tool_id=tool_id, tool_version=tool_version, tool_uuid=tool_uuid, **kwds)
        # Steps that embed ``tool_representation`` are exported workflows, which may carry any
        # tool_id, and still import. A step that references a user-defined tool only by uuid
        # must name it consistently.
        if (
            tool_id is not None
            and tool_uuid is not None
            and not d.get("tool_representation")
            and module.tool
            and module.tool.is_unprivileged_tool
            and tool_id != module.tool.id
        ):
            raise exceptions.RequestParameterInvalidException(
                f"tool_id '{tool_id}' does not match user-defined tool {tool_uuid} (id '{module.tool.id}'); "
                f"omit tool_id or pass '{module.tool.id}' when referencing a tool by tool_uuid"
            )
        module.post_job_actions = d.get("post_job_actions", {})
        module.workflow_outputs = d.get("workflow_outputs", [])
        if module.tool:
            message = ""
            if tool_id != module.tool_id:
                message += f"The tool (id '{tool_id}') specified in this step is not available. Using the tool with id {module.tool_id} instead."
            if d.get("tool_version", "Unspecified") != module.get_version():
                message += f"{tool_id}: using version '{module.get_version()}' instead of version '{d.get('tool_version', 'Unspecified')}' specified in this workflow."
            if message:
                log.debug(message)
                module.version_changes.append(message)
        return module

    @classmethod
    def from_workflow_step(Class, trans: "ProvidesHistoryContext", step, **kwds):
        tool_id = step.effective_tool_id
        tool_version = step.tool_version
        tool_uuid = step.tool_uuid
        kwds["exact_tools"] = False
        if kwds.get("view_only"):
            kwds["step_user_defined_tool"] = step.user_defined_tool
        module = super().from_workflow_step(
            trans, step, tool_id=tool_id, tool_version=tool_version, tool_uuid=tool_uuid, **kwds
        )
        module.workflow_outputs = step.workflow_outputs
        module.post_job_actions = {}
        for pja in step.post_job_actions:
            module.post_job_actions[pja.action_type] = pja
        if module.tool:
            message = ""
            if tool_id and (
                tool_id != module.tool.id or step.tool_version and step.tool_version != module.tool.version
            ):  # This means the exact version of the tool is not installed. We inform the user.
                old_tool_shed = tool_id.split("/repos/")[0]
                if (
                    old_tool_shed not in module.tool.id
                ):  # Only display the following warning if the tool comes from a different tool shed
                    old_tool_shed_url = get_tool_shed_url_from_tool_shed_registry(trans.app, old_tool_shed)
                    if (
                        not old_tool_shed_url
                    ):  # a tool from a different tool_shed has been found, but the original tool shed has been deactivated
                        old_tool_shed_url = f"http://{old_tool_shed}"  # let's just assume it's either http, or a http is forwarded to https.
                    old_url = f"{old_tool_shed_url}/view/{module.tool.repository_owner}/{module.tool.repository_name}/"
                    new_url = f"{module.tool.sharable_url}/{module.tool.changeset_revision}/"
                    new_tool_shed_url = new_url.split("/view")[0]
                    message += f'The tool \'{module.tool.name}\', version {tool_version} by the owner {module.tool.repository_owner} installed from <a href="{old_url}" target="_blank">{old_tool_shed_url}</a> is not available. '
                    message += f'A derivation of this tool installed from <a href="{new_url}" target="_blank">{new_tool_shed_url}</a> will be used instead. '
            if step.tool_version and (
                step.tool_version != module.tool.version and not get_safe_version(module.tool, step.tool_version)
            ):
                message += f"<span title=\"tool id '{tool_id}'\">Using version '{module.tool.version}' instead of version '{step.tool_version}' specified in this workflow. "
            if message:
                log.debug(message)
                module.version_changes.append(message)
        else:
            log.warning(f"The tool '{tool_id}' is missing. Cannot build workflow module.")
        return module

    # ---- Saving in various forms ------------------------------------------

    def save_to_step(self, step: WorkflowStep, detached=False):
        super().save_to_step(step, detached=detached)
        step.tool_id = self.tool_id
        if self.tool:
            step.tool_version = self.get_version()
        else:
            step.tool_version = self.tool_version
        if tool_uuid := getattr(self, "tool_uuid", None):
            tool = self.trans.app.toolbox.get_tool(tool_uuid=tool_uuid, user=self.trans.user)
            if tool:
                tool = self.trans.app.toolbox.materialize_tool(tool, reason="serialization")
                if tool.dynamic_tool:
                    # Set the relationship, not just the foreign key, so unsaved steps (refactor
                    # dry runs) can resolve the tool through it.
                    step.dynamic_tool = self.trans.sa_session.get(DynamicTool, tool.dynamic_tool_id)
                    if tool.is_unprivileged_tool:
                        # Identified by ``dynamic_tool``, see ``WorkflowStep.effective_tool_id``.
                        step.tool_id = None
        for k, v in self.post_job_actions.items():
            pja = self.__to_pja(k, v, step)
            if not detached:
                self.trans.sa_session.add(pja)

    # ---- General attributes ------------------------------------------------

    def get_name(self):
        return self.tool.name if self.tool else self.tool_id

    def get_content_id(self):
        return self.tool.id if self.tool else self.tool_id

    def get_version(self):
        return self.tool.version if self.tool else self.tool_version

    def get_tooltip(self, static_path=None):
        if self.tool and self.tool.raw_help and self.tool.raw_help.format == "restructuredtext":
            assert self.trans.url_builder is not None
            host_url = self.trans.url_builder("/")
            static_path = self.trans.url_builder(static_path) if static_path else ""
            return self.tool.render_help(host_url=host_url, static_path=static_path)

    # ---- Configuration time -----------------------------------------------

    def get_errors(self, include_tool_id=False, **kwargs):
        if not self.tool:
            if include_tool_id:
                return f"{self.tool_id} is not installed"
            else:
                return "Tool is not installed"

    def get_inputs(self):
        return self.tool.inputs if self.tool else {}

    def get_all_inputs(self, data_only=False, connectable_only=False) -> list[InputDescription]:
        if data_only and connectable_only:
            raise Exception("Must specify at most one of data_only and connectable_only as True.")

        inputs: list[InputDescription] = []
        if self.tool:

            def callback(input, prefixed_name, prefixed_label, value=None, **kwargs):
                visible = not hasattr(input, "hidden") or not input.hidden
                input_type = input.type
                is_data = isinstance(input, DataToolParameter) or isinstance(input, DataCollectionToolParameter)
                is_connectable = is_runtime_value(value) and runtime_to_json(value)["__class__"] == "ConnectedValue"
                if data_only:
                    skip = not visible or not is_data
                elif connectable_only:
                    skip = not visible or not (is_data or is_connectable)
                elif isinstance(input, HiddenToolParameter):
                    skip = False
                else:
                    skip = not visible
                if not skip:
                    if isinstance(input, DataToolParameter):
                        inputs.append(
                            InputDescription(
                                name=prefixed_name,
                                label=prefixed_label,
                                multiple=input.multiple,
                                extensions=input.extensions,
                                optional=input.optional,
                                input_type="dataset",
                            )
                        )
                    elif isinstance(input, DataCollectionToolParameter):
                        raw_collection_types = input.collection_types
                        if not raw_collection_types:
                            # we have some "" strings in the database and coming from the form
                            # that we should probably want to represent as a None.
                            raw_collection_types = None
                        inputs.append(
                            InputDescription(
                                name=prefixed_name,
                                label=prefixed_label,
                                multiple=input.multiple,
                                input_type="dataset_collection",
                                collection_types=raw_collection_types,
                                optional=input.optional,
                                extensions=input.extensions,
                            )
                        )
                    else:
                        inputs.append(
                            InputDescription(
                                name=prefixed_name,
                                label=prefixed_label,
                                multiple=isinstance(input, SelectToolParameter) and input.multiple,
                                input_type="parameter",
                                optional=getattr(input, "optional", False),
                                type=input_type,
                            )
                        )

            visit_input_values(self.tool.inputs, self.state.inputs, callback)
        return inputs

    def get_all_outputs(self, data_only=False):
        data_outputs = []
        if self.tool:
            for name, tool_output in self.tool.outputs.items():
                if filter_output(self.tool, tool_output, self.state.inputs):
                    continue
                extra_kwds: dict[str, Any] = {}
                if isinstance(tool_output, ToolExpressionOutput):
                    extra_kwds["parameter"] = True
                if isinstance(tool_output, ToolOutputCollection):
                    extra_kwds["collection"] = True
                    collection_type = tool_output.structure.collection_type
                    if not collection_type and tool_output.structure.collection_type_from_rules:
                        rule_param = tool_output.structure.collection_type_from_rules
                        if rule_param in self.state.inputs:
                            rules = self.state.inputs[rule_param]
                            if rules:
                                rule_set = RuleSet(rules)
                                collection_type = rule_set.collection_type
                    extra_kwds["collection_type"] = collection_type
                    extra_kwds["collection_type_source"] = tool_output.structure.collection_type_source
                    formats: list[str | None] = ["input"]  # TODO: fix
                elif (
                    isinstance(tool_output, (ToolOutput, ToolExpressionOutput, ToolOutputCollection))
                    and tool_output.format_source is not None
                ):
                    formats = ["input"]  # default to special name "input" which remove restrictions on connections
                else:
                    assert isinstance(tool_output, (ToolOutput, ToolExpressionOutput))
                    formats = [tool_output.format]
                for change_format_model in tool_output.change_format:
                    format = change_format_model["format"]
                    if format and format not in formats:
                        formats.append(format)
                if tool_output.label:
                    try:
                        extra_kwds["label"] = self.tool.render_output_label(
                            tool_output.label,
                            make_dict_copy(self.state.inputs),
                            "input dataset(s)",
                            tool_state=self.state.inputs,
                        )
                    except Exception:
                        pass
                data_outputs.append(
                    dict(name=name, extensions=formats, type=tool_output.output_type, optional=False, **extra_kwds)
                )
        return data_outputs

    def get_config_form(self, step=None):
        if self.tool:
            self.add_dummy_datasets(connections=step and step.input_connections)
            incoming: dict[str, str] = {}
            params_to_incoming(incoming, self.tool.inputs, self.state.inputs, self.trans.app)
            return self.tool.to_json(self.trans, incoming, workflow_building_mode=True)

    def check_and_update_state(self):
        if self.tool:
            # Parameters that only lacked a value get their default and are not upgrade problems, unless the tool
            # version changed: then they may be new or renamed parameters, so they stay upgrade messages.
            self.filled_defaults = {}
            messages = self.tool.check_and_update_param_values(
                self.state.inputs,
                self.trans,
                workflow_building_mode=True,
                filled_defaults=None if self.version_changes else self.filled_defaults,
            )
            for selector, dropped in (self.dropped_case_values or {}).items():
                keys = ", ".join(f"'{name}'" for name in dropped.names)
                # Galaxy reports a selector that matches no case itself, until the state holds the replacement.
                reason = (
                    messages.get(selector, "The stored selector is missing or matches no case.")
                    if dropped.selected_case is None
                    else f"No value is stored for this selector, so '{dropped.selected_case}' is used."
                )
                messages[selector] = f"{reason} Stored values that are not used: {keys}."
            return messages

    def add_dummy_datasets(self, connections: Iterable[InputConnection] | None = None, steps=None):
        if self.tool:
            if connections:
                # Store connections by input name
                input_connections_by_name = {conn.input_name: conn for conn in connections}
            else:
                input_connections_by_name = {}

            # Any input needs to have value RuntimeValue or obtain the value from connected steps
            def callback(input, prefixed_name, context, **kwargs):
                input_type = input.type
                is_data = input_type in ["data", "data_collection"]
                if (
                    is_data
                    and connections is not None
                    and steps is not None
                    and self.trans.workflow_building_mode is workflow_building_modes.USE_HISTORY
                ):
                    if prefixed_name in input_connections_by_name:
                        return ConnectedValue()
                    else:
                        return input.get_initial_value(self.trans, context)
                elif (is_data and connections is None) or prefixed_name in input_connections_by_name:
                    return ConnectedValue()

            # Connected selectors still need a concrete case when saving tool state.
            visit_input_values(self.tool.inputs, self.state.inputs, callback, replace_conditional_test_values=False)
        else:
            raise ToolMissingException(f"Tool {self.tool_id} missing. Cannot add dummy datasets.", tool_id=self.tool_id)

    def get_post_job_actions(self, incoming):
        return ActionBox.handle_incoming(incoming)

    # ---- Run time ---------------------------------------------------------

    def recover_state(self, state, **kwds):
        """Recover state `dict` from simple dictionary describing configuration
        state (potentially from persisted step state).

        Sub-classes should supply a `default_state` method which contains the
        initial state `dict` with key, value pairs for all available attributes.
        """
        self.dropped_case_values = {}
        super().recover_state(state, **kwds)
        if kwds.get("fill_defaults", False) and self.tool:
            self.compute_runtime_state(self.trans, step=None, step_updates=None)
            self.augment_tool_state_for_input_connections(**kwds)
            self.tool.check_and_update_param_values(self.state.inputs, self.trans, workflow_building_mode=True)
        elif self.tool and kwds.get("input_connections"):
            # Without the repeat instance a connection targets, the connection is dropped at runtime
            # with no error - so this cannot depend on fill_defaults.
            self.augment_tool_state_for_input_connections(**kwds)

    def augment_tool_state_for_input_connections(self, **kwds):
        """Update tool state to accommodate specified input connections.

        Top-level and conditional inputs will automatically get populated with connected
        data outputs at runtime, but if there are not enough repeat instances in the tool
        state - the runtime replacement code will never visit the input elements it needs
        to in order to connect the data parameters to the tool state. This code then
        populates the required repeat instances in the tool state in order for these
        instances to be visited and inputs properly connected at runtime. I believe
        this should be run before check_and_update_param_values in recover_state so non-data
        parameters are properly populated with default values. The need to populate
        defaults is why this is done here instead of at runtime - but this might also
        be needed at runtime at some point (for workflows installed before their corresponding
        tools?).

        See the test case test_inputs_to_steps for an example of a workflow test
        case that exercises this code.
        """

        if self.tool is None:
            raise ToolMissingException(
                f"Tool {self.tool_id} missing. Cannot augment tool state for input connections.",
                tool_id=self.tool_id,
            )

        # Ensure any repeats defined only by input_connections are populated.
        input_connections = kwds.get("input_connections", {})
        expected_replacement_keys = input_connections.keys()

        def augment(expected_replacement_key, inputs_states, tool_inputs):
            if "|" not in expected_replacement_key:
                return

            prefix, rest = expected_replacement_key.split("|", 1)
            if "_" not in prefix:
                return

            repeat_name, index = prefix.rsplit("_", 1)
            if not index.isdigit():
                return

            index = int(index)
            repeat = tool_inputs.get(repeat_name)
            if not isinstance(repeat, Repeat):
                return

            if repeat_name not in inputs_states:
                inputs_states[repeat_name] = []

            repeat_values = inputs_states[repeat_name]
            while index >= len(repeat_values):
                if kwds.get("fill_defaults", False):
                    repeat_instance_state = {"__index__": len(repeat_values)}
                else:
                    # Nothing else fills a new instance without fill_defaults.
                    repeat_instance_state = repeat.get_initial_instance(
                        self.trans, ExpressionContext(inputs_states), len(repeat_values)
                    )
                repeat_values.append(repeat_instance_state)

            # The instance may already exist from an earlier key, e.g. outer_0|inner_1|x after outer_0|inner_0|x.
            augment(rest, repeat_values[index], repeat.inputs)

        for expected_replacement_key in expected_replacement_keys:
            augment(expected_replacement_key, self.state.inputs, self.tool.inputs)

    def get_runtime_state(self):
        state = DefaultToolState()
        state.inputs = self.state.inputs
        return state

    def get_runtime_inputs(self, step, connections: Iterable[WorkflowStepConnection] | None = None):
        return self.get_inputs()

    def show_step_input_defaults(self, defaults: dict[str, Any], connected_input_names: Collection[str]) -> None:
        """Write the step input defaults that replace the tool state at run time into the tool form state."""
        if self.tool is None:
            return
        for form_default in step_input_form_defaults(
            self.tool.inputs, self.state.inputs, defaults, connected_input_names, self.trans.app
        ):
            form_default.parent[form_default.param.name] = form_default.value

    def step_input_defaults_changed_in_form(
        self, defaults: dict[str, Any], connected_input_names: Collection[str]
    ) -> set[str]:
        """Return the names of the step input defaults whose tool form value the user changed."""
        if self.tool is None:
            return set()
        return {
            form_default.name
            for form_default in step_input_form_defaults(
                self.tool.inputs, self.state.inputs, defaults, connected_input_names, self.trans.app
            )
            if not same_form_value(form_default.parent.get(form_default.param.name), form_default.value)
        }

    def compute_runtime_state(
        self, trans: "ProvidesHistoryContext", step=None, step_updates=None, replace_default_values=False
    ):
        # Warning: This method destructively modifies existing step state.
        if self.tool:
            step_errors = {}
            state = self.state
            state, step_errors = super().compute_runtime_state(
                trans, step, step_updates, replace_default_values=replace_default_values
            )
            if step_updates:
                # Values that the request supplies together with their selector are used, so they are not reported.
                self.dropped_case_values = {
                    selector: dropped
                    for selector, dropped in (self.dropped_case_values or {}).items()
                    if not step_updates.keys() >= {selector, *dropped.names}
                }
                self.runtime_post_job_actions = step_updates.get(RUNTIME_POST_JOB_ACTIONS_KEY, {})
                step_metadata_runtime_state = self.__step_meta_runtime_state()
                if step_metadata_runtime_state:
                    state.inputs[RUNTIME_STEP_META_STATE_KEY] = step_metadata_runtime_state
            return state, step_errors
        else:
            raise ToolMissingException(
                f"Tool {self.tool_id} missing. Cannot compute runtime state.", tool_id=self.tool_id
            )

    def decode_runtime_state(self, step, runtime_state):
        """Take runtime state from persisted invocation and convert it
        into a DefaultToolState object for use during workflow invocation.
        """
        if self.tool:
            state = super().decode_runtime_state(step, runtime_state)
            if RUNTIME_STEP_META_STATE_KEY in runtime_state:
                self.__restore_step_meta_runtime_state(json.loads(runtime_state[RUNTIME_STEP_META_STATE_KEY]))
            return state
        else:
            raise ToolMissingException(
                f"Tool {self.tool_id} missing. Cannot recover runtime state.", tool_id=self.tool_id
            )

    def execute(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step: "WorkflowInvocationStep",
        use_cached_job: bool = False,
    ) -> bool | None:
        if self.view_only:
            # ``self.tool`` may be a user-defined tool the user doesn't own.
            raise exceptions.InternalServerError("A workflow module built for viewing cannot execute its step.")
        invocation = invocation_step.workflow_invocation
        step = invocation_step.workflow_step
        tool_id = step.effective_tool_id
        tool = trans.app.toolbox.get_tool(
            tool_id, tool_version=self.get_version(), tool_uuid=step.tool_uuid, user=trans.user
        )
        if tool is None:
            raise ToolMissingException(f"Tool {tool_id} missing. Cannot execute workflow step.", tool_id=tool_id)
        tool = trans.app.toolbox.materialize_tool(tool, reason="execution")
        if not tool.is_workflow_compatible:
            # Invocation requests are checked on submit; this catches tools changed after scheduling.
            message = f"Specified tool [{tool.id}] in step {step.order_index + 1} is not workflow-compatible."
            raise exceptions.MessageException(message)
        if any(step_input.default_value_set for step_input in step.inputs):
            # Replacing default values creates a history dataset for each data default. A delayed step
            # runs again on the next scheduling pass, so delay before that while connected inputs are not ready.
            for input_dict in self.get_all_inputs():
                if input_dict["name"] in step.input_connections_by_name:
                    progress.replacement_for_input(trans, step, input_dict)
        self.state, step_errors = self.compute_runtime_state(
            trans, step, step_updates=progress.param_map.get(step.id), replace_default_values=True
        )
        if step_errors:
            failure = self._build_step_error_failure(trans, step, step_errors, progress)
            raise FailWorkflowEvaluation(why=failure)
        step.state = self.state
        tool_state = step.state
        assert tool_state is not None
        tool_inputs = tool.inputs.copy()
        # Only tool inputs and the data manager mode become job parameters. The stored step
        # state can hold other keys, e.g. inputs of another version of the tool, and the
        # runtime step metadata.
        tool_state.inputs = {
            name: value for name, value in tool_state.inputs.items() if name in tool_inputs or name == DATA_MANAGER_MODE
        }

        all_inputs = self.get_all_inputs()

        all_inputs_by_name = {}
        for input_dict in all_inputs:
            all_inputs_by_name[input_dict["name"]] = input_dict
        collection_info = self.plan_map_over(progress, step, all_inputs)
        step_input_values = self._referenced_step_input_values(trans, progress, step, all_inputs_by_name)

        param_combinations = []
        if collection_info:
            iteration_elements_iter = collection_info.slice_collections()
        else:
            if progress.when_values:
                assert len(progress.when_values) == 1, "Got more than 1 when value, this shouldn't be possible"
            iteration_elements_iter = [(None, progress.when_values[0] if progress.when_values else None)]

        resource_parameters = invocation.resource_parameters

        def _resolve_execution_state(iteration_elements):
            """Resolve one execution state from the step.

            ``iteration_elements`` is a map-over slice, or ``None`` to resolve
            the whole step unexpanded (every connection -> its full upstream
            object). Behavior for a slice is identical to the prior inline
            loop body.
            """
            execution_state = tool_state.copy()
            # TODO: Move next step into copy()
            execution_state.inputs = make_dict_copy(execution_state.inputs)

            expected_replacement_keys = set(step.input_connections_by_name.keys())
            found_replacement_keys = set()

            # Connect up
            def callback(input, prefixed_name: str, **kwargs):
                input_dict = all_inputs_by_name[prefixed_name]

                replacement: StepInputReplacement = NO_REPLACEMENT
                if iteration_elements and prefixed_name in iteration_elements:
                    replacement = iteration_elements[prefixed_name]
                    if isinstance(replacement, model.DatasetCollectionElement) and replacement.element_object is None:
                        # The job that should have created this element filtered the output out.
                        # Fail before any job of this step is created.
                        raise FailWorkflowEvaluation(
                            why=_missing_element_failure(step, prefixed_name, replacement.element_identifier)
                        )
                    # When mapping flat collections over paired_or_unpaired via
                    # single_datasets, wrap each element in an adapter so the
                    # tool sees a paired_or_unpaired collection.
                    if (
                        collection_info
                        and isinstance(replacement, model.DatasetCollectionElement)
                        and not replacement.child_collection
                    ):
                        mapping_type = collection_info.subcollection_mapping_type(prefixed_name)
                        if (
                            hasattr(mapping_type, "collection_type")
                            and mapping_type.collection_type == "single_datasets"
                        ):
                            replacement = PromoteCollectionElementToCollectionAdapter(replacement)
                else:
                    replacement = progress.replacement_for_input(trans, step, input_dict)

                if replacement is not NO_REPLACEMENT:
                    if not isinstance(input, BaseDataToolParameter):
                        # Probably a parameter that can be replaced
                        replacement = replace_expression_json_dataset(replacement, step)
                    found_replacement_keys.add(prefixed_name)

                    # bool cast should be fine, can only have true/false on ConditionalStepWhen
                    # also terrible of course and it's not needed for API requests
                    if isinstance(input, ConditionalStepWhen) and bool(replacement) is False:
                        raise SkipWorkflowStepEvaluation

                return replacement

            try:
                # Replace DummyDatasets with historydatasetassociations
                visit_input_values(
                    tool_inputs,
                    execution_state.inputs,
                    callback,
                    no_replacement_value=NO_REPLACEMENT,
                    replace_optional_connections=True,
                )
            except KeyError as k:
                message = f"Error due to input mapping of '{unicodify(k)}' in tool '{tool.id}'.  A common cause of this is conditional outputs that cannot be determined until runtime, please review workflow step {step.order_index + 1}."
                raise exceptions.MessageException(message)
            return execution_state, found_replacement_keys, expected_replacement_keys

        for iteration_elements, when_value in iteration_elements_iter:
            execution_state, found_replacement_keys, expected_replacement_keys = _resolve_execution_state(
                iteration_elements
            )

            if step.when_expression and when_value is not False:
                extra_step_state = {}
                for step_input in step.inputs:
                    step_input_name = step_input.name
                    if step_input_name in execution_state.inputs:
                        continue
                    if step_input_name in all_inputs_by_name:
                        if step_input_name and "|" in step_input_name:
                            # Nested tool inputs have flat connection names but are already represented
                            # by their nested shape in the execution state.
                            continue
                        if iteration_elements and step_input_name in iteration_elements:  # noqa: B023
                            value = iteration_elements[step_input_name]  # noqa: B023
                        else:
                            value = progress.replacement_for_input(trans, step, all_inputs_by_name[step_input_name])
                    else:
                        if iteration_elements and step_input_name in iteration_elements:  # noqa: B023
                            value = iteration_elements[step_input_name]  # noqa: B023
                        elif step_input.connections:
                            value = progress.replacement_for_connection(step_input.connections[0], is_data=True)
                        else:
                            value = step_input.default_value if step_input.default_value_set else None
                    extra_step_state[step_input_name] = value

                if when_value is not False:
                    when_value = evaluate_value_from_expressions(
                        progress, step, execution_state=execution_state, extra_step_state=extra_step_state
                    )
            if when_value is not None:
                # Track this more formally ?
                execution_state.inputs["__when_value__"] = when_value

            unmatched_input_connections = expected_replacement_keys - found_replacement_keys
            if unmatched_input_connections:
                log.warning(f"Failed to use input connections for inputs [{unmatched_input_connections}]")

            param_combinations.append(execution_state.inputs)

        # One ToolRequest row per step execution (the whole map-over, Batch
        # form), never per-iteration. Linkage to the resulting Jobs (and
        # output ICJ collections) happens in execute.py via the standard
        # tool_request thread.
        (
            validated_param_template,
            validated_param_combinations,
            tool_request,
        ) = _capture_workflow_tool_request_state(
            trans,
            tool,
            step,
            collection_info,
            invocation.history,
            _resolve_execution_state,
            param_combinations,
        )

        complete = False
        # A step skips the jobs it already created. It has some when it resumes after a capped
        # scheduling iteration. It also has some, and is still new, when an earlier scheduling
        # attempt failed after committing the jobs but before committing the step as scheduled.
        recorded_job_indexes: set[int] = set()
        if collection_info:
            implicit_collection_jobs = invocation_step.implicit_collection_jobs
            if implicit_collection_jobs is not None:
                recorded_job_indexes = implicit_collection_jobs.recorded_order_indexes()
        elif invocation_step.job is not None:
            # A step that is not mapped over has one job.
            recorded_job_indexes = {0}
        completed_jobs: dict[int, Job | None] = tool.completed_jobs(
            trans,
            use_cached_job,
            param_combinations,
            recorded_job_indexes=recorded_job_indexes,
        )
        try:
            mapping_params = MappingParameters(
                tool_state.inputs,
                param_combinations,
                validated_param_template,
                validated_param_combinations,
            )
            if use_cached_job:
                mapping_params.param_template["__use_cached_job__"] = use_cached_job
            max_num_jobs = progress.maximum_jobs_to_schedule_or_none

            validate_outputs = False
            for pja in step.post_job_actions:
                if pja.action_type == "ValidateOutputsAction":
                    validate_outputs = True

            credentials_context = self._resolve_credentials_context(tool)
            execution_tracker = execute(
                trans=trans,
                tool=tool,
                mapping_params=mapping_params,
                history=invocation.history,
                tool_request=tool_request,
                collection_info=collection_info,
                workflow_invocation_uuid=invocation.uuid.hex if invocation.uuid else None,
                invocation_step=invocation_step,
                max_num_jobs=max_num_jobs,
                validate_outputs=validate_outputs,
                job_callback=lambda job: self._handle_post_job_actions(
                    step, job, progress.effective_replacement_dict(), step_input_values
                ),
                completed_jobs=completed_jobs,
                recorded_job_indexes=recorded_job_indexes,
                workflow_resource_parameters=resource_parameters,
                credentials_context=credentials_context,
            )
            complete = True
        except PartialJobExecution as pje:
            execution_tracker = pje.execution_tracker

        except ToolInputsNotReadyException as exc:
            delayed_why = f"tool [{tool.id}] inputs are not ready, this special tool requires inputs to be ready"
            dependencies = exc.dependencies if isinstance(exc, ToolInputsNotReadyWithDependencies) else ()
            raise DelayedWorkflowEvaluation(why=delayed_why, dependencies=dependencies) from exc

        progress.record_executed_job_count(len(execution_tracker.successful_jobs))
        step_outputs: dict[str, model.HistoryDatasetCollectionAssociation | model.HistoryDatasetAssociation] = {}
        if collection_info:
            step_outputs.update(execution_tracker.implicit_collections)
        else:
            step_outputs.update(execution_tracker.output_datasets)
            step_outputs.update(execution_tracker.output_collections)
        progress.set_step_outputs(invocation_step, step_outputs, already_persisted=not invocation_step.is_new)

        if collection_info:
            # Inputs by prefixed name (``queries_0|input2``) for #{input} in new names, with mapped-over
            # inputs as their collections.
            step_inputs: dict[str, Any] = {}

            def add_input(input: ToolParameter, prefixed_name: str, value: Any, **kwargs: Any) -> None:
                if prefixed_name in collection_info.collections:
                    # Mapped-over input, named after its collection below.
                    return
                if not (isinstance(input, DataToolParameter) and isinstance(value, list)):
                    step_inputs[prefixed_name] = value
                    return
                # Name multiple="true" data inputs like a job's input datasets (galaxy.tools.actions):
                # ``name`` for the first dataset, and ``name1``, ``name2``, ... for each one.
                step_inputs[prefixed_name] = value[0] if value else None
                for i, item in enumerate(value, start=1):
                    step_inputs[f"{prefixed_name}{i}"] = item

            # Without jobs (empty collection) there are only placeholders in the step's tool state to read.
            if execution_tracker.param_combinations:
                visit_input_values(tool_inputs, execution_tracker.param_combinations[0], add_input)
            step_inputs.update(collection_info.collections)

            self._handle_mapped_over_post_job_actions(
                step, step_inputs, step_outputs, progress.effective_replacement_dict(), step_input_values
            )
            if progress.when_values == [False] and not progress.subworkflow_collection_info:
                # Step skipped entirely. We hide the output to avoid confusion.
                # Could be revisited if we have a nice visual way to say these are skipped ?
                for output in step_outputs.values():
                    if isinstance(output, (model.HistoryDatasetAssociation, model.HistoryDatasetCollectionAssociation)):
                        output.visible = False

        if execution_tracker.execution_errors:
            # TODO: formalize into InvocationFailure ?
            message = f"Failed to create {len(execution_tracker.execution_errors)} job(s) for workflow step {step.order_index + 1}: {str(execution_tracker.execution_errors[0])}"
            for error in execution_tracker.execution_errors:
                # try first to raise a structured invocation error message
                if isinstance(error, exceptions.ToolInputsNotOKException) and error.src == "hda":
                    raise FailWorkflowEvaluation(
                        why=InvocationFailureDatasetFailed(
                            reason=FailureReason.dataset_failed,
                            hda_id=error.id,
                            workflow_step_id=step.id,
                        )
                    )
            raise exceptions.MessageException(message)

        return complete

    @staticmethod
    def _build_step_error_failure(trans: "ProvidesHistoryContext", step, step_errors, progress):
        """Build the appropriate invocation failure message for step parameter errors.

        Inspects the ParameterValueError objects to determine whether the error
        is due to a deleted dataset/collection input or a generic validation failure.
        """
        for error in step_errors.values():
            if isinstance(error, ParameterValueError):
                pv = error.parameter_value
                if isinstance(pv, DatasetInstance) and pv.deleted:
                    return InvocationFailureStepInputDeleted(
                        reason=FailureReason.step_input_deleted,
                        workflow_step_id=step.id,
                        hda_id=pv.id,
                        details=str(error),
                    )
                if isinstance(pv, HistoryDatasetCollectionAssociation) and pv.deleted:
                    return InvocationFailureStepInputDeleted(
                        reason=FailureReason.step_input_deleted,
                        workflow_step_id=step.id,
                        hdca_id=pv.id,
                        details=str(error),
                    )
        return InvocationFailureWorkflowParameterInvalid(
            reason=FailureReason.workflow_parameter_invalid,
            workflow_step_id=step.id,
            details=str({k: str(v) for k, v in step_errors.items()}),
        )

    def _effective_post_job_actions(self, step, step_input_values: dict[str, str] | None = None):
        effective_post_job_actions = step.post_job_actions[:]
        for key, value in self.runtime_post_job_actions.items():
            effective_post_job_actions.append(self.__to_pja(key, value, None))
        if step_input_values:
            effective_post_job_actions = [
                self._resolve_rename_step_input_references(pja, step_input_values) for pja in effective_post_job_actions
            ]
        return effective_post_job_actions

    def _referenced_step_input_values(
        self,
        trans: "ProvidesHistoryContext",
        progress: "WorkflowProgress",
        step: WorkflowStep,
        all_inputs_by_name: dict[str, InputDescription],
    ) -> dict[str, str]:
        """Resolve the step inputs that rename actions reference with ``$(inputs.name)``.

        Raises ``DelayedWorkflowEvaluation`` until a referenced parameter's value is known.
        """
        referenced: set[str] = set()
        for pja in self._effective_post_job_actions(step):
            if pja.action_type == "RenameDatasetAction":
                referenced.update(step_input_references((pja.action_arguments or {}).get("newname") or ""))
        values: dict[str, str] = {}
        for name in referenced:
            replacement: Any = None
            if (tool_input := all_inputs_by_name.get(name)) is not None:
                # A tool input resolves as the tool sees it: from its connection or the step's tool
                # state. Data inputs don't wait for the upstream job, as for any data connection.
                replacement = progress.replacement_for_input(trans, step, tool_input)
                if tool_input["input_type"] in ("dataset", "dataset_collection"):
                    values[name] = format_step_input_reference(replacement)
                    continue
                replacement = replace_expression_json_dataset(replacement, step)
            elif connections := step.input_connections_by_name.get(name):
                # Resolved like a connected tool parameter: wait for the value, then read it.
                replacement = progress.replacement_for_connection(connections[0], is_data=False, optional=True)
                replacement = replace_expression_json_dataset(replacement, step)
            elif (step_input := step.inputs_by_name.get(name)) and step_input.default_value_set:
                replacement = step_input.default_value
            if isinstance(replacement, model.HistoryDatasetCollectionAssociation) and any(
                # Skipped elements of a data collection are stored as expression.json too.
                instance.extension == "expression.json" and not instance.is_skipped
                for instance in replacement.collection.dataset_instances
            ):
                # One name for the whole step can't hold a value per element.
                raise FailWorkflowEvaluation(
                    why=InvocationFailureWorkflowParameterInvalid(
                        reason=FailureReason.workflow_parameter_invalid,
                        workflow_step_id=step.id,
                        details=f"$(inputs.{name}) in a rename takes a single value, but a collection of values is connected to '{name}'",
                    )
                )
            values[name] = format_step_input_reference(replacement)
        return values

    def _resolve_rename_step_input_references(self, pja: PostJobAction, step_input_values: dict[str, str]):
        if pja.action_type != "RenameDatasetAction":
            return pja
        # A transient copy carries the values, so the stored action keeps the reference for the next invocation.
        # The rename leaves names it doesn't reference alone, so every rename action gets all the values.
        action_arguments = {**(pja.action_arguments or {}), STEP_INPUT_VALUES_ARGUMENT: step_input_values}
        return PostJobAction(pja.action_type, None, pja.output_name, action_arguments)

    def _handle_mapped_over_post_job_actions(
        self, step, step_inputs, step_outputs, replacement_dict, step_input_values: dict[str, str]
    ):
        ActionBox.apply_to_mapped_over(
            self.trans,
            self.trans.sa_session,
            self._effective_post_job_actions(step, step_input_values),
            step_inputs,
            step_outputs,
            replacement_dict,
        )

    def _resolve_credentials_context(self, tool: "Tool") -> CredentialsContext | None:
        """Auto-resolve the user's current credentials for a tool in workflow execution."""
        if not tool.credentials:
            return None
        trans = self.trans
        if not trans.user:
            return None
        stmt = _build_user_credentials_query(
            user_id=trans.user.id,
            source_type="tool",
            source_id=tool.id,
            current_group_only=True,
        )
        results = trans.sa_session.execute(stmt).tuples().all()
        if not results:
            return None
        encode = trans.security.encode_id
        seen = {}
        for user_cred, group, _cred in results:
            key = (user_cred.id, user_cred.name, user_cred.version)
            if key not in seen:
                seen[key] = ServiceCredentialsContext(
                    user_credentials_id=encode(user_cred.id),
                    name=user_cred.name,
                    version=user_cred.version,
                    selected_group=SelectedGroup(
                        id=encode(group.id),
                        name=group.name,
                    ),
                )
        return CredentialsContext(root=list(seen.values()))

    def _handle_post_job_actions(self, step, job, replacement_dict, step_input_values: dict[str, str]):
        # Create new PJA associations with the created job, to be run on completion.
        # PJA Parameter Replacement (only applies to immediate actions-- rename specifically, for now)
        # Pass along replacement dict with the execution of the PJA so we don't have to modify the object.

        # Combine workflow and runtime post job actions into the effective post
        # job actions for this execution.
        ActionBox.apply_to_job(
            self.trans.app,
            self.trans.sa_session,
            self._effective_post_job_actions(step, step_input_values),
            job,
            replacement_dict,
            execute_all_now=isinstance(self.tool, DatabaseOperationTool),
        )

    def __restore_step_meta_runtime_state(self, step_runtime_state):
        if RUNTIME_POST_JOB_ACTIONS_KEY in step_runtime_state:
            self.runtime_post_job_actions = step_runtime_state[RUNTIME_POST_JOB_ACTIONS_KEY]

    def __step_meta_runtime_state(self):
        """Build a dictionary a of meta-step runtime state (state about how
        the workflow step - not the tool state) to be serialized with the Tool
        state.
        """
        return {RUNTIME_POST_JOB_ACTIONS_KEY: self.runtime_post_job_actions}

    def __to_pja(self, key, value, step):
        if "output_name" in value:
            output_name = value["output_name"]
        else:
            output_name = None
        if "action_arguments" in value:
            action_arguments = value["action_arguments"]
        else:
            action_arguments = None
        return PostJobAction(value["action_type"], step, output_name, action_arguments)

    def get_informal_replacement_parameters(self, step: WorkflowStep) -> list[str]:
        """Return the ``${...}`` names in rename actions, the only actions that substitute them at runtime."""
        replacement_parameters = set()
        for pja in step.post_job_actions:
            if pja.action_type == "RenameDatasetAction":
                newname = (pja.action_arguments or {}).get("newname") or ""
                replacement_parameters.update(re.findall(r"\$\{(.+?)\}", unicodify(newname)))

        return list(replacement_parameters)


class WorkflowModuleFactory:
    def __init__(self, module_types: dict[str, type[WorkflowModule]]):
        self.module_types = module_types

    def from_dict(self, trans: "ProvidesHistoryContext", d, **kwargs) -> WorkflowModule:
        """
        Return module initialized from the data in dictionary `d`.
        """
        type = d["type"]
        assert (
            type in self.module_types
        ), f"Unexpected workflow step type [{type}] not found in [{self.module_types.keys()}]"
        return self.module_types[type].from_dict(trans, d, **kwargs)

    def from_workflow_step(self, trans: "ProvidesHistoryContext", step: WorkflowStep, **kwargs) -> WorkflowModule:
        """
        Return module initialized from the WorkflowStep object `step`.
        """
        type = step.type
        assert type
        return self.module_types[type].from_workflow_step(trans, step, **kwargs)


module_types = dict(
    data_input=InputDataModule,
    data_collection_input=InputDataCollectionModule,
    parameter_input=InputParameterModule,
    pause=PauseModule,
    pick_value=PickValueModule,
    tool=ToolModule,
    subworkflow=SubWorkflowModule,
)
module_factory = WorkflowModuleFactory(module_types)


class DelayedWorkflowEvaluation(Exception):
    def __init__(
        self,
        why=None,
        dependencies: Iterable[SchedulingDependency] = (),
        *,
        inherited: bool = False,
    ):
        self.why = why
        self.dependencies = list(dependencies)
        # The step is delayed because another step of the invocation is delayed;
        # that step's dependency covers this one.
        self.inherited = inherited


class CancelWorkflowEvaluation(Exception):
    def __init__(self, why: "InvocationMessageUnion"):
        self.why = why


class FailWorkflowEvaluation(Exception):
    def __init__(self, why: "InvocationMessageUnion"):
        self.why = why


class SkipWorkflowStepEvaluation(Exception):
    pass


class WorkflowModuleInjector:
    """Injects workflow step objects from the ORM with appropriate module and
    module generated/influenced state."""

    def __init__(self, trans: "ProvidesHistoryContext", allow_tool_state_corrections=False):
        self.trans = trans
        self.allow_tool_state_corrections = allow_tool_state_corrections

    def inject(self, step: WorkflowStep, step_args=None, steps=None, allow_tool_state_corrections=False, **kwargs):
        """Pre-condition: `step` is an ORM object coming from the database, if
        supplied `step_args` is the representation of the inputs for that step
        supplied via web form.

        Post-condition: The supplied `step` has new non-persistent attributes
        useful during workflow invocation. These include 'upgrade_messages',
        'state', 'input_connections_by_name', and 'module'.

        If step_args is provided from a web form this is applied to generate
        'state' else it is just obtained from the database.
        """
        step.upgrade_messages = {}
        step.filled_defaults = {}

        # Make connection information available on each step by input name.
        step.setup_input_connections_by_name()

        # Populate module.
        module = step.module = module_factory.from_workflow_step(self.trans, step, **kwargs)

        # Any connected input needs to have value DummyDataset (these
        # are not persisted so we need to do it every time)
        module.add_dummy_datasets(connections=step.input_connections, steps=steps)

        # Populate subworkflow components
        if step.type == "subworkflow":
            subworkflow_param_map = step_args or {}
            unjsonified_subworkflow_param_map = {}
            for key, value in subworkflow_param_map.items():
                unjsonified_subworkflow_param_map[int(key)] = value

            subworkflow = step.subworkflow
            assert subworkflow
            populate_module_and_state(
                self.trans,
                subworkflow,
                param_map=unjsonified_subworkflow_param_map,
                allow_tool_state_corrections=allow_tool_state_corrections,
                view_only=kwargs.get("view_only", False),
            )

    def inject_all(self, workflow: Workflow, param_map=None, ignore_tool_missing_exception=False, **kwargs):
        param_map = param_map or {}
        for step in workflow.steps:
            step_args = param_map.get(step.id, {})
            try:
                self.inject(step, steps=workflow.steps, step_args=step_args, **kwargs)
            except ToolMissingException:
                if not ignore_tool_missing_exception:
                    raise

    def compute_runtime_state(self, step: WorkflowStep, step_args=None):
        assert step.module, "module must be injected before computing runtime state"
        try:
            state, step_errors = step.module.compute_runtime_state(self.trans, step, step_args)
        except ParameterValueError as e:
            raise step_cannot_run_exception(step, e) from e
        step.state = state

        # Fix any missing parameters
        step.upgrade_messages = step.module.check_and_update_state()
        step.filled_defaults = step.module.filled_defaults

        return step_errors


def step_cannot_run_exception(
    step: WorkflowStep, error: ParameterValueError
) -> exceptions.RequestParameterInvalidException:
    """Report a stored step definition (such as an invalid default) that keeps the workflow from running."""
    step_name = step.label or str(step.order_index + 1)
    return exceptions.RequestParameterInvalidException(
        f"Workflow step '{step_name}' cannot be run: {error.message_suffix}"
    )


def populate_module_and_state(
    trans: "ProvidesHistoryContext",
    workflow: Workflow,
    param_map,
    allow_tool_state_corrections=False,
    module_injector=None,
    view_only: bool = False,
):
    """Used by API but not web controller, walks through a workflow's steps
    and populates transient module and state attributes on each.
    """
    if module_injector is None:
        module_injector = WorkflowModuleInjector(trans, allow_tool_state_corrections)
    module_injector.inject_all(workflow, param_map=param_map, view_only=view_only)
    for step in workflow.steps:
        step_args = param_map.get(step.id, {})
        step_errors = module_injector.compute_runtime_state(step, step_args=step_args)
        if step_errors:
            raise exceptions.MessageException(
                "Error computing workflow step runtime state",
                err_data={step.order_index: {k: str(v) for k, v in step_errors.items()}},
            )
        if step.upgrade_messages:
            if allow_tool_state_corrections:
                log.debug('Workflow step "%i" had upgrade messages: %s', step.id, step.upgrade_messages)
            else:
                raise exceptions.MessageException(
                    "Workflow step has upgrade messages", err_data={step.order_index: step.upgrade_messages}
                )
