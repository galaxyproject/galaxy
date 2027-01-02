import json
import logging
import uuid
from dataclasses import dataclass
from typing import (
    Any,
    TYPE_CHECKING,
)

from pydantic import ValidationError

from galaxy import exceptions
from galaxy.exceptions.utils import validation_error_to_message_exception
from galaxy.managers.hdas import (
    dereference_input_to_hda,
    dereference_input_to_hdca,
)
from galaxy.model import (
    EffectiveOutput,
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    InputWithRequest,
    LibraryDataset,
    LibraryDatasetDatasetAssociation,
    WorkflowInvocation,
    WorkflowInvocationCompletionWatch,
    WorkflowRequestInputParameter,
    WorkflowRequestStepState,
)
from galaxy.model.base import ensure_object_added_to_session
from galaxy.model.dereference import validate_sample_sheet_metadata
from galaxy.security.validate_user_input import validate_preferred_object_store_id
from galaxy.tool_util_models.parameters import (
    DataOrCollectionRequest,
    DataOrCollectionRequestAdapter,
    DataRequestCollectionUri,
    DataRequestHda,
    DataRequestHdca,
    DataRequestLd,
    DataRequestLdda,
    DataRequestUri,
    FileRequestUri,
)
from galaxy.tools.parameters.basic import ParameterValueError
from galaxy.tools.parameters.meta import expand_workflow_inputs
from galaxy.tools.parameters.workflow_utils import NO_REPLACEMENT
from galaxy.workflow.modules import (
    disconnected_required_subworkflow_inputs,
    disconnected_subworkflow_inputs_message,
    InputModule,
    InputParameterModule,
    module_factory,
    populate_module_and_state,
    step_cannot_run_exception,
    workflow_step_name,
    WorkflowModule,
)
from galaxy.workflow.resources import get_resource_mapper_function

if TYPE_CHECKING:
    from galaxy.managers.context import ProvidesHistoryContext
    from galaxy.model import (
        Workflow,
        WorkflowStep,
    )

INPUT_STEP_TYPES = ["data_input", "data_collection_input", "parameter_input"]

log = logging.getLogger(__name__)


class WorkflowRunConfig:
    """Wrapper around all the ways a workflow execution can be parameterized.

    :param target_history: History to execute workflow in.
    :type target_history: galaxy.model.History.

    :param replacement_dict: Workflow level parameters used for renaming post
        job actions.
    :type replacement_dict: dict

    :param copy_inputs_to_history: Should input data parameters be copied to
        target_history. (Defaults to False)
    :type copy_inputs_to_history: bool

    :param inputs: Map from step ids to dict's containing HDA for these steps.
    :type inputs: dict

    :param requires_materialization: True if an input requires materialization before
                                     the workflow is scheduled.

    :param inputs_by: How inputs maps to inputs (datasets/collections) to workflows
                      steps - by unencoded database id ('step_id'), index in workflow
                      'step_index' (independent of database), or by input name for
                      that step ('name').
    :type inputs_by: str

    :param param_map: Override step parameters - should be dict with step id keys and
                      tool param name-value dicts as values.
    :type param_map: dict
    """

    def __init__(
        self,
        target_history: "History",
        replacement_dict: dict[str, Any] | None = None,
        inputs: dict[int, Any] | None = None,
        param_map: dict[int, Any] | None = None,
        allow_tool_state_corrections: bool = False,
        copy_inputs_to_history: bool = False,
        use_cached_job: bool = False,
        resource_params: dict[int, Any] | None = None,
        requires_materialization: bool = False,
        preferred_object_store_id: str | None = None,
        preferred_outputs_object_store_id: str | None = None,
        preferred_intermediate_object_store_id: str | None = None,
        effective_outputs: list[EffectiveOutput] | None = None,
        on_complete: list[dict[str, Any]] | None = None,
    ) -> None:
        self.target_history = target_history
        self.replacement_dict = replacement_dict or {}
        self.copy_inputs_to_history = copy_inputs_to_history
        self.inputs = inputs or {}
        self.param_map = param_map or {}
        self.resource_params = resource_params or {}
        self.allow_tool_state_corrections = allow_tool_state_corrections
        self.use_cached_job = use_cached_job
        self.requires_materialization = requires_materialization
        self.preferred_object_store_id = preferred_object_store_id
        self.preferred_outputs_object_store_id = preferred_outputs_object_store_id
        self.preferred_intermediate_object_store_id = preferred_intermediate_object_store_id
        self.effective_outputs = effective_outputs
        self.on_complete = on_complete


def _normalize_inputs(steps: list["WorkflowStep"], inputs: dict[str, Any], inputs_by: str) -> dict[int, Any]:
    normalized_inputs = {}
    for step in steps:
        if step.type not in INPUT_STEP_TYPES:
            continue
        possible_input_keys = []
        for inputs_by_el in inputs_by.split("|"):
            if inputs_by_el == "step_id":
                possible_input_keys.append(str(step.id))
            elif inputs_by_el == "step_index":
                possible_input_keys.append(str(step.order_index))
            elif inputs_by_el == "step_uuid":
                possible_input_keys.append(str(step.uuid))
            elif inputs_by_el == "name":
                label = step.effective_label
                if label:
                    possible_input_keys.append(label)
            else:
                raise exceptions.MessageException(
                    "Workflow cannot be run because unexpected inputs_by value specified."
                )
        inputs_key = None
        for possible_input_key in possible_input_keys:
            if possible_input_key in inputs:
                inputs_key = possible_input_key

        default_not_set = object()
        default_value = step.get_input_default_value(default_not_set)
        has_default = default_value is not default_not_set
        optional = step.input_optional
        # Need to be careful here to make sure 'default' has correct type - not sure how to do that
        # but asserting 'optional' is definitely a bool and not a String->Bool or something is a good
        # start to ensure tool state is being preserved and loaded in a type safe way.
        assert isinstance(has_default, bool)
        assert isinstance(optional, bool)
        has_input_value = inputs_key and inputs[inputs_key] is not None
        if not has_input_value and not has_default and not optional:
            message = f"Workflow cannot be run because input step '{step.id}' ({step.label}) is not optional and no input provided."
            raise exceptions.MessageException(message)
        if inputs_key:
            normalized_inputs[step.id] = inputs[inputs_key]
    return normalized_inputs


def _normalize_step_parameters(
    steps: list["WorkflowStep"], param_map: dict, legacy: bool = False, already_normalized: bool = False
) -> dict:
    """Take a complex param_map that can reference parameters by
    step_id in the new flexible way or in the old one-parameter
    per step fashion or by tool id and normalize the parameters so
    everything is referenced by a numeric step id.
    """
    normalized_param_map = {}
    for step in steps:
        if already_normalized:
            param_dict = param_map.get(str(step.order_index), {})
        else:
            param_dict = _step_parameters(step, param_map, legacy=legacy)
        if step.type == "subworkflow" and param_dict:
            if not already_normalized:
                raise exceptions.RequestParameterInvalidException(
                    "Specifying subworkflow step parameters requires already_normalized to be specified as true."
                )
            subworkflow_param_dict: dict[str, dict[str, str]] = {}
            for key, value in param_dict.items():
                step_index, param_name = key.split("|", 1)
                if step_index not in subworkflow_param_dict:
                    subworkflow_param_dict[step_index] = {}
                subworkflow_param_dict[step_index][param_name] = value
            assert step.subworkflow
            param_dict = _normalize_step_parameters(
                step.subworkflow.steps, subworkflow_param_dict, legacy=legacy, already_normalized=already_normalized
            )
        if param_dict:
            if step.type == "parameter_input" and "input" not in param_dict:
                raise exceptions.RequestParameterInvalidException(
                    f"{workflow_step_name(step)}: legacy workflow parameter inputs must specify an 'input' value. "
                    "Prefer passing the parameter value directly in 'inputs'."
                )
            normalized_param_map[step.id] = param_dict
    return normalized_param_map


def _step_parameters(step: "WorkflowStep", param_map: dict, legacy: bool = False) -> dict:
    """
    Update ``step`` parameters based on the user-provided ``param_map`` dict.

    ``param_map`` should be structured as follows::

      PARAM_MAP = {STEP_ID_OR_UUID: PARAM_DICT, ...}
      PARAM_DICT = {NAME: VALUE, ...}

    For backwards compatibility, the following (deprecated) format is
    also supported for ``param_map``::

      PARAM_MAP = {TOOL_ID: PARAM_DICT, ...}

    in which case PARAM_DICT affects all steps with the given tool id.
    If both by-tool-id and by-step-id specifications are used, the
    latter takes precedence.

    Finally (again, for backwards compatibility), PARAM_DICT can also
    be specified as::

      PARAM_DICT = {'param': NAME, 'value': VALUE}

    Note that this format allows only one parameter to be set per step.
    """
    param_dict = param_map.get(step.effective_tool_id, {}).copy()
    if legacy:
        param_dict.update(param_map.get(str(step.id), {}))
    else:
        param_dict.update(param_map.get(str(step.order_index), {}))
    if step_uuid := step.uuid:
        uuid_params = param_map.get(str(step_uuid), {})
        param_dict.update(uuid_params)
    if param_dict:
        if "param" in param_dict and "value" in param_dict:
            param_dict[param_dict["param"]] = param_dict["value"]
            del param_dict["param"]
            del param_dict["value"]
    # Inputs can be nested dict, but Galaxy tool code wants nesting of keys (e.g.
    # cond1|moo=4 instead of cond1: {moo: 4} ).
    new_params = _flatten_step_params(param_dict)
    return new_params


def _flatten_step_params(param_dict: dict, prefix: str = "") -> dict:
    # TODO: Temporary work around until tool code can process nested data
    # structures. This should really happen in there so the tools API gets
    # this functionality for free and so that repeats can be handled
    # properly. Also the tool code walks the tool inputs so it nows what is
    # a complex value object versus something that maps to child parameters
    # better than the hack or searching for src and id here.
    new_params = {}
    for key in list(param_dict.keys()):
        if prefix:
            effective_key = f"{prefix}|{key}"
        else:
            effective_key = key
        value = param_dict[key]
        if isinstance(value, dict) and (not ("src" in value and "id" in value) and key != "__POST_JOB_ACTIONS__"):
            new_params.update(_flatten_step_params(value, effective_key))
        else:
            new_params[effective_key] = value
    return new_params


def _get_target_history(
    trans: "ProvidesHistoryContext", workflow: "Workflow", payload: dict[str, Any]
) -> History | str:
    """Return the requested existing history, or the base name for new histories."""
    history_name = payload.get("new_history_name", None)
    history_id = payload.get("history_id", None)
    history_param = payload.get("history", None)
    if [history_name, history_id, history_param].count(None) < 2:
        raise exceptions.RequestParameterInvalidException(
            "Specified workflow target history multiple ways - at most one of 'history', 'history_id', and 'new_history_name' may be specified."
        )
    if history_param:
        if history_param.startswith("hist_id="):
            history_id = history_param[8:]
        else:
            history_name = history_param
    if history_id:
        history_manager = trans.app.history_manager
        return history_manager.get_mutable(
            trans.security.decode_id(history_id), trans.user, current_history=trans.history
        )
    return history_name or f"History from {workflow.name} workflow"


def _new_history_name(base_name: str, ids: list[str]) -> str:
    nids = len(ids)
    if nids == 1:
        return f"{base_name} on {ids[0]}"
    elif nids > 1:
        return f"{base_name} on {', '.join(ids[0:-1])} and {ids[-1]}"
    return base_name


DataInputContent = HistoryDatasetAssociation | HistoryDatasetCollectionAssociation | LibraryDatasetDatasetAssociation
UriDataRequest = DataRequestCollectionUri | DataRequestUri | FileRequestUri


@dataclass
class _ResolvedDataInput:
    """A data input request checked against its step, before anything is added to a history."""

    request: DataOrCollectionRequest
    # None for URI requests, which are dereferenced into the target history
    content: DataInputContent | None

    @property
    def requires_materialization(self) -> bool:
        return isinstance(self.request, UriDataRequest) and not self.request.deferred


def _get_data_input_content(
    trans: "ProvidesHistoryContext",
    step: "WorkflowStep",
    data_request: DataRequestHda | DataRequestLdda | DataRequestLd | DataRequestHdca,
) -> DataInputContent:
    sa_session = trans.sa_session
    decoded_id = trans.security.decode_id(data_request.id)
    content: DataInputContent | None
    if isinstance(data_request, DataRequestHdca):
        content = sa_session.get(HistoryDatasetCollectionAssociation, decoded_id)
        if content is not None:
            content = trans.app.dataset_collection_manager.get_dataset_collection_instance(trans, "history", decoded_id)
    elif isinstance(data_request, DataRequestLd):
        library_dataset = sa_session.get(LibraryDataset, decoded_id)
        content = library_dataset.library_dataset_dataset_association if library_dataset else None
    elif isinstance(data_request, DataRequestLdda):
        content = sa_session.get(LibraryDatasetDatasetAssociation, decoded_id)
    else:
        content = sa_session.get(HistoryDatasetAssociation, decoded_id)
    if content is None:
        raise exceptions.ObjectNotFound(
            f"{workflow_step_name(step)}: workflow input '{data_request.id}' ({data_request.src}) not found"
        )
    if not isinstance(content, HistoryDatasetCollectionAssociation) and not trans.user_is_admin:
        dataset = content.dataset
        if dataset is None or not trans.app.security_agent.can_access_dataset(trans.get_current_user_roles(), dataset):
            raise exceptions.ItemAccessibilityException(
                f"{workflow_step_name(step)}: invalid workflow input '{data_request.id}' specified"
            )
    return content


def _resolve_data_input(
    trans: "ProvidesHistoryContext", step: "WorkflowStep", module: InputModule, input_dict: Any
) -> _ResolvedDataInput:
    try:
        data_request = DataOrCollectionRequestAdapter.validate_python(input_dict)
    except ValidationError as e:
        raise validation_error_to_message_exception(e)
    content: DataInputContent | None = None
    try:
        if isinstance(data_request, (DataRequestLdda, DataRequestHda, DataRequestLd, DataRequestHdca)):
            content = _get_data_input_content(trans, step, data_request)
            module.validate_input_content(content)
        elif isinstance(data_request, DataRequestCollectionUri):
            validate_sample_sheet_metadata(data_request)
            module.validate_input_type(data_request.collection_type)
        elif isinstance(data_request, (DataRequestUri, FileRequestUri)):
            module.validate_input_type(None)
        else:
            raise exceptions.RequestParameterInvalidException(
                f"Unknown workflow input source for '{step.id}' specified."
            )
    except ParameterValueError as e:
        raise exceptions.RequestParameterInvalidException(f"{workflow_step_name(step)}: {e.message_suffix}")
    return _ResolvedDataInput(request=data_request, content=content)


def _add_data_input_to_history(
    trans: "ProvidesHistoryContext", resolved: _ResolvedDataInput, history: History, add_to_history: bool
) -> HistoryDatasetAssociation | HistoryDatasetCollectionAssociation | InputWithRequest:
    """Return the content to record for a resolved input, adding it to ``history`` as requested."""
    data_request = resolved.request
    if isinstance(data_request, DataRequestCollectionUri):
        hdca_input = dereference_input_to_hdca(trans, data_request, history)
        return InputWithRequest(input=hdca_input, request=data_request.model_dump(mode="json"))
    if isinstance(data_request, (DataRequestUri, FileRequestUri)):
        hda_input = dereference_input_to_hda(trans, data_request, history)
        return InputWithRequest(input=hda_input, request=data_request.model_dump(mode="json"))
    content = resolved.content
    assert content is not None
    if isinstance(content, LibraryDatasetDatasetAssociation):
        content = content.to_history_dataset_association(history, add_to_history=add_to_history)
    if add_to_history and content.history != history:
        if isinstance(content, HistoryDatasetCollectionAssociation):
            content = content.copy(element_destination=history, flush=False)
            copied_hdas = content.dataset_instances
        else:
            content = content.copy(copy_tags=content.tags, flush=False)
            copied_hdas = [content]
        history.stage_addition(content)
        history.charge_added_datasets(copied_hdas)
    return content


def _validate_resource_params(
    trans: "ProvidesHistoryContext", workflow: "Workflow", resource_params: dict[str, Any]
) -> None:
    # quick attempt to validate parameters, just handle select options now since is what
    # is needed for DTD - arbitrary plugins can define arbitrary logic at runtime in the
    # destination function. In the future this should be extended to allow arbitrary
    # pluggable validation.
    resource_mapper_function = get_resource_mapper_function(trans.app)
    # TODO: Do we need to do anything with the stored_workflow or can this be removed.
    resource_parameters = resource_mapper_function(trans=trans, stored_workflow=None, workflow=workflow)
    for resource_parameter in resource_parameters:
        if resource_parameter.get("type") == "select":
            name = resource_parameter.get("name")
            if name in resource_params:
                value = resource_params[name]
                valid_option = False
                # TODO: How should be handle the case where no selection is made by the user
                # This can happen when there is a select on the page but the user has no options to select
                # Here I have the validation pass it through. An alternative may be to remove the parameter if
                # it is None.
                if value is None:
                    valid_option = True
                else:
                    for option_elem in resource_parameter.get("data"):
                        option_value = option_elem.get("value")
                        if value == option_value:
                            valid_option = True
                if not valid_option:
                    raise exceptions.RequestParameterInvalidException(f"Invalid value for parameter '{name}' found.")


def _validate_replacement_params(replacement_dict: dict[str, Any]) -> None:
    for name, value in replacement_dict.items():
        if not isinstance(value, str):
            raise exceptions.RequestParameterInvalidException(
                f"Replacement parameter '{name}' must be a string, got {type(value).__name__}"
            )


def _validate_subworkflow_input_connections(workflow: "Workflow", step_path: tuple[str, ...] = ()) -> None:
    for step in workflow.steps:
        if step.type != "subworkflow":
            continue
        subworkflow = step.subworkflow
        assert subworkflow
        subworkflow_step_path = (*step_path, workflow_step_name(step))
        disconnected_input_steps = disconnected_required_subworkflow_inputs(step, subworkflow)
        if disconnected_input_steps:
            raise exceptions.RequestParameterInvalidException(
                f"{' > '.join(subworkflow_step_path)}: {disconnected_subworkflow_inputs_message(disconnected_input_steps)}"
            )
        _validate_subworkflow_input_connections(subworkflow, subworkflow_step_path)


def build_workflow_run_configs(
    trans: "ProvidesHistoryContext", workflow: "Workflow", payload: dict[str, Any]
) -> list[WorkflowRunConfig]:
    allow_tool_state_corrections = payload.get("allow_tool_state_corrections", False)
    use_cached_job = payload.get("use_cached_job", False)

    # Sanity checks.
    if len(workflow.steps) == 0:
        raise exceptions.MessageException("Workflow cannot be run because it does not have any steps")
    if workflow.has_cycles:
        raise exceptions.MessageException("Workflow cannot be run because it contains cycles")
    _validate_subworkflow_input_connections(workflow)

    if "step_parameters" in payload and "parameters" in payload:
        raise exceptions.RequestParameterInvalidException(
            "Cannot specify both legacy parameters and step_parameters attributes."
        )
    if payload.get("inputs") is not None and payload.get("ds_map"):
        raise exceptions.RequestParameterInvalidException("Cannot specify both legacy ds_map and input attributes.")

    if payload.get("effective_outputs"):
        raise exceptions.RequestParameterInvalidException(
            "Cannot declare effective outputs on invocation in this fashion."
        )

    preferred_object_store_id = payload.get("preferred_object_store_id")
    preferred_outputs_object_store_id = payload.get("preferred_outputs_object_store_id")
    preferred_intermediate_object_store_id = payload.get("preferred_intermediate_object_store_id")
    split_object_store_config = bool(
        preferred_outputs_object_store_id is not None or preferred_intermediate_object_store_id is not None
    )
    if split_object_store_config and preferred_object_store_id:
        raise exceptions.RequestParameterInvalidException(
            "May specify either 'preferred_object_store_id' or one/both of 'preferred_outputs_object_store_id' and 'preferred_intermediate_object_store_id' but not both"
        )
    for object_store_id in (
        preferred_object_store_id,
        preferred_outputs_object_store_id,
        preferred_intermediate_object_store_id,
    ):
        if object_store_id:
            validation_error = validate_preferred_object_store_id(trans.user, trans.app.object_store, object_store_id)
            if validation_error:
                raise exceptions.RequestParameterInvalidException(validation_error)

    add_to_history = not payload.get("no_add_to_history", False)
    legacy = payload.get("legacy", False)
    already_normalized = payload.get("parameters_normalized", False)
    raw_parameters = payload.get("parameters") or {}
    replacement_dict = payload.get("replacement_params") or {}
    resource_params = payload.get("resource_params") or {}
    unexpanded_param_map = _normalize_step_parameters(
        workflow.steps, raw_parameters, legacy=legacy, already_normalized=already_normalized
    )
    unexpanded_inputs = payload.get("inputs", None)
    inputs_by = payload.get("inputs_by", None)
    # New default is to reference steps by index of workflow step
    # which is intrinsic to the workflow and independent of the state
    # of Galaxy at the time of workflow import.
    default_inputs_by = "step_index|step_uuid"
    inputs_by = inputs_by or default_inputs_by

    if unexpanded_inputs is None:
        # Default to legacy behavior - read ds_map and reference steps
        # by unencoded step id (a raw database id).
        unexpanded_inputs = payload.get("ds_map", {})
        if legacy:
            default_inputs_by = "step_id|step_uuid"
        inputs_by = inputs_by or default_inputs_by
    else:
        unexpanded_inputs = unexpanded_inputs or {}

    expanded_params, expanded_param_keys, expanded_inputs = expand_workflow_inputs(
        unexpanded_param_map, unexpanded_inputs
    )
    if not payload.get("batch") and len(expanded_params) != 1:
        raise exceptions.RequestParameterInvalidException("Must specify 'batch' to use batch parameters.")

    # Validate the whole request before creating histories or adding anything to them.
    target_history = _get_target_history(trans, workflow, payload)
    _validate_replacement_params(replacement_dict)
    if resource_params:
        _validate_resource_params(trans, workflow, resource_params)

    steps_by_id = workflow.steps_by_id
    # Input modules built once per step and kept off step.module; populate once per distinct param_map.
    input_modules: dict[int, WorkflowModule] = {}
    validated_param_maps: list[dict[int, Any]] = []
    validated_requests: list[tuple[dict[int, Any], dict[int, Any]]] = []
    for param_map, inputs in zip(expanded_params, expanded_inputs):
        if inputs or not already_normalized:
            normalized_inputs = _normalize_inputs(workflow.steps, inputs, inputs_by)
        else:
            # Only allow dumping IDs directly into JSON database instead of properly recording the
            # inputs with referential integrity if parameters are already normalized (coming from tool form).
            normalized_inputs = {}

        if param_map:
            # disentangle raw parameter dictionaries into formal request structures if we can
            # to setup proper WorkflowRequestToInputDatasetAssociation, WorkflowRequestToInputDatasetCollectionAssociation
            # and WorkflowRequestInputStepParameter objects.
            for step in workflow.steps:
                normalized_key = step.id
                if step.type == "parameter_input":
                    if normalized_key in param_map:
                        value = param_map.pop(normalized_key)
                        normalized_inputs[normalized_key] = value["input"]

        for key, input_value in list(normalized_inputs.items()):
            if input_value is None:
                continue
            step = steps_by_id[key]
            if key not in input_modules:
                input_modules[key] = module_factory.from_workflow_step(trans, step)
            module = input_modules[key]
            if isinstance(module, InputParameterModule):
                if isinstance(input_value, dict):
                    raise exceptions.RequestParameterInvalidException(
                        f"{workflow_step_name(step)}: workflow parameter inputs cannot be dictionaries. "
                        "Pass the parameter value directly in 'inputs', without a 'parameter_value' wrapper."
                    )
                try:
                    input_param = module.get_runtime_inputs(step)["input"]
                except ParameterValueError as e:
                    raise step_cannot_run_exception(step, e) from e
                try:
                    normalized_inputs[key] = module.validate_input_value(trans, input_param, input_value)
                except ParameterValueError as e:
                    raise exceptions.RequestParameterInvalidException(f"{workflow_step_name(step)}: {e.message_suffix}")
            else:
                assert isinstance(module, InputModule)
                normalized_inputs[key] = _resolve_data_input(trans, step, module, input_value)
        if param_map not in validated_param_maps:
            populate_module_and_state(
                trans, workflow, param_map, allow_tool_state_corrections=allow_tool_state_corrections
            )
            validated_param_maps.append(param_map)
        validated_requests.append((param_map, normalized_inputs))

    requires_materialization: bool = False
    run_configs = []
    for (param_map, normalized_inputs), param_keys in zip(validated_requests, expanded_param_keys):
        if isinstance(target_history, History):
            history = target_history
        else:
            history = History(user=trans.user, name=_new_history_name(target_history, param_keys))
            trans.sa_session.add(history)
            trans.sa_session.commit()
        for key, value in normalized_inputs.items():
            if isinstance(value, _ResolvedDataInput):
                normalized_inputs[key] = _add_data_input_to_history(trans, value, history, add_to_history)
                requires_materialization = requires_materialization or value.requires_materialization
        history.add_pending_items()
        run_configs.append(
            WorkflowRunConfig(
                target_history=history,
                replacement_dict=replacement_dict,
                inputs=normalized_inputs,
                param_map=param_map,
                allow_tool_state_corrections=allow_tool_state_corrections,
                use_cached_job=use_cached_job,
                resource_params=resource_params,
                requires_materialization=requires_materialization,
                preferred_object_store_id=preferred_object_store_id,
                preferred_outputs_object_store_id=preferred_outputs_object_store_id,
                preferred_intermediate_object_store_id=preferred_intermediate_object_store_id,
                on_complete=payload.get("on_complete"),
            )
        )

    return run_configs


def workflow_run_config_to_request(
    trans: "ProvidesHistoryContext", run_config: WorkflowRunConfig, workflow: "Workflow"
) -> WorkflowInvocation:
    param_types = WorkflowRequestInputParameter.types

    workflow_invocation = WorkflowInvocation()
    workflow_invocation.uuid = uuid.uuid1()
    workflow_invocation.history = run_config.target_history
    workflow_invocation.state = WorkflowInvocation.states.NEW
    workflow_invocation.on_complete = run_config.on_complete
    if run_config.on_complete:
        workflow_invocation.completion_watch = WorkflowInvocationCompletionWatch()
    ensure_object_added_to_session(workflow_invocation, object_in_session=run_config.target_history)

    def add_parameter(name: str, value: str, type: WorkflowRequestInputParameter.types) -> None:
        parameter = WorkflowRequestInputParameter(
            name=name,
            value=value,
            type=type,
        )
        workflow_invocation.input_parameters.append(parameter)

    steps_by_id = {}
    for step in workflow.steps:
        steps_by_id[step.id] = step
        assert step.module
        assert step.state
        serializable_runtime_state = step.module.encode_runtime_state(step, step.state)

        step_state = WorkflowRequestStepState()
        step_state.workflow_step = step
        log.info(f"Creating a step_state for step.id {step.id}")
        step_state.value = serializable_runtime_state
        workflow_invocation.step_states.append(step_state)

        if step.type == "subworkflow":
            subworkflow = step.subworkflow
            assert subworkflow
            effective_outputs: list[EffectiveOutput] | None = None
            if run_config.preferred_intermediate_object_store_id or run_config.preferred_outputs_object_store_id:
                step_outputs = step.workflow_outputs
                effective_outputs = []
                for step_output in step_outputs:
                    subworkflow_output = subworkflow.workflow_output_for(step_output.output_name)
                    if subworkflow_output is not None:
                        output_dict = EffectiveOutput(
                            output_name=subworkflow_output.output_name, step_id=subworkflow_output.workflow_step_id
                        )
                        effective_outputs.append(output_dict)
            subworkflow_run_config = WorkflowRunConfig(
                target_history=run_config.target_history,
                replacement_dict=run_config.replacement_dict,
                copy_inputs_to_history=False,
                use_cached_job=run_config.use_cached_job,
                inputs={},
                param_map=run_config.param_map.get(step.order_index),
                allow_tool_state_corrections=run_config.allow_tool_state_corrections,
                resource_params=run_config.resource_params,
                preferred_object_store_id=run_config.preferred_object_store_id,
                preferred_intermediate_object_store_id=run_config.preferred_intermediate_object_store_id,
                preferred_outputs_object_store_id=run_config.preferred_outputs_object_store_id,
                effective_outputs=effective_outputs,
            )
            subworkflow_invocation = workflow_run_config_to_request(
                trans,
                subworkflow_run_config,
                subworkflow,
            )
            workflow_invocation.attach_subworkflow_invocation_for_step(
                step,
                subworkflow_invocation,
            )

    replacement_dict = run_config.replacement_dict
    for name, value in replacement_dict.items():
        add_parameter(
            name=name,
            value=value,
            type=param_types.REPLACEMENT_PARAMETERS,
        )
    for step_id, content in run_config.inputs.items():
        if content is not NO_REPLACEMENT:
            workflow_invocation.add_input(content, step_id)
    for step_id, param_dict in run_config.param_map.items():
        add_parameter(
            name=str(step_id),
            value=json.dumps(param_dict),
            type=param_types.STEP_PARAMETERS,
        )

    resource_parameters = run_config.resource_params
    for key, value in resource_parameters.items():
        add_parameter(str(key), value, param_types.RESOURCE_PARAMETERS)
    add_parameter(
        "copy_inputs_to_history", "true" if run_config.copy_inputs_to_history else "false", param_types.META_PARAMETERS
    )
    add_parameter("use_cached_job", "true" if run_config.use_cached_job else "false", param_types.META_PARAMETERS)
    for param in [
        "preferred_object_store_id",
        "preferred_outputs_object_store_id",
        "preferred_intermediate_object_store_id",
    ]:
        value = getattr(run_config, param)
        if value:
            add_parameter(param, value, param_types.META_PARAMETERS)
    if run_config.effective_outputs is not None:
        # empty list needs to come through here...
        add_parameter("effective_outputs", json.dumps(run_config.effective_outputs), param_types.META_PARAMETERS)

    return workflow_invocation


def workflow_request_to_run_config(
    workflow_invocation: WorkflowInvocation, use_cached_job: bool = False
) -> WorkflowRunConfig:
    param_types = WorkflowRequestInputParameter.types
    history = workflow_invocation.history
    replacement_dict = {}
    inputs: dict[
        int, HistoryDatasetAssociation | HistoryDatasetCollectionAssociation | str | int | float | bool | None
    ] = {}
    param_map = {}
    resource_params = {}
    copy_inputs_to_history = None
    # Preferred object store IDs - either split or join.
    preferred_object_store_id = None
    preferred_outputs_object_store_id = None
    preferred_intermediate_object_store_id = None
    effective_outputs = None
    for parameter in workflow_invocation.input_parameters:
        parameter_type = parameter.type

        if parameter_type == param_types.REPLACEMENT_PARAMETERS:
            replacement_dict[parameter.name] = parameter.value
        elif parameter_type == param_types.META_PARAMETERS:
            if parameter.name == "copy_inputs_to_history":
                copy_inputs_to_history = parameter.value == "true"
            if parameter.name == "use_cached_job":
                use_cached_job = parameter.value == "true"
            if parameter.name == "preferred_object_store_id":
                preferred_object_store_id = parameter.value
            if parameter.name == "preferred_outputs_object_store_id":
                preferred_outputs_object_store_id = parameter.value
            if parameter.name == "preferred_intermediate_object_store_id":
                preferred_intermediate_object_store_id = parameter.value
            if parameter.name == "effective_outputs":
                effective_outputs = json.loads(parameter.value)
        elif parameter_type == param_types.RESOURCE_PARAMETERS:
            resource_params[parameter.name] = parameter.value
        elif parameter_type == param_types.STEP_PARAMETERS:
            param_map[int(parameter.name)] = json.loads(parameter.value)
    for dataset_input_association in workflow_invocation.input_datasets:
        assert dataset_input_association.workflow_step_id
        inputs[dataset_input_association.workflow_step_id] = dataset_input_association.dataset
    for collection_input_association in workflow_invocation.input_dataset_collections:
        assert collection_input_association.workflow_step_id
        inputs[collection_input_association.workflow_step_id] = collection_input_association.dataset_collection
    for input_association in workflow_invocation.input_step_parameters:
        parameter_value = input_association.parameter_value
        inputs[input_association.workflow_step_id] = parameter_value
        step_label = input_association.workflow_step.label
        if step_label and step_label not in replacement_dict:
            replacement_dict[step_label] = str(parameter_value)
    if copy_inputs_to_history is None:
        raise exceptions.InconsistentDatabase(
            "Failed to find copy_inputs_to_history parameter loading workflow_invocation from database."
        )
    workflow_run_config = WorkflowRunConfig(
        target_history=history,
        replacement_dict=replacement_dict,
        inputs=inputs,
        param_map=param_map,
        copy_inputs_to_history=copy_inputs_to_history,
        use_cached_job=use_cached_job,
        resource_params=resource_params,
        preferred_object_store_id=preferred_object_store_id,
        preferred_outputs_object_store_id=preferred_outputs_object_store_id,
        preferred_intermediate_object_store_id=preferred_intermediate_object_store_id,
        effective_outputs=effective_outputs,
    )
    return workflow_run_config
