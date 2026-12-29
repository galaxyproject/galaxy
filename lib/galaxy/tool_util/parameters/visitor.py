from collections.abc import Iterable
from typing import (
    Any,
    cast,
    TypeVar,
)

from typing_extensions import Protocol

from galaxy.tool_util_models.parameters import (
    ConditionalParameterModel,
    ConditionalWhen,
    simple_input_models,
    ToolParameterBundle,
    ToolParameterT,
)
from .state import ToolState


class VisitorNoReplacement:
    pass


class VisitorUndefined:
    pass


class UnknownStateKeyError(ValueError):
    """Tool state holds keys that no parameter model describes."""

    def __init__(self, state_paths: list[str]) -> None:
        self.state_paths = state_paths
        super().__init__(f"No parameter is defined for: {', '.join(state_paths)}")


VISITOR_NO_REPLACEMENT = VisitorNoReplacement()
VISITOR_UNDEFINED = VisitorUndefined()


class Callback(Protocol):
    def __call__(self, parameter: ToolParameterT, value: Any):
        pass


class PathCallback(Protocol):
    def __call__(self, parameter: ToolParameterT, value: Any, path: str):
        pass


def visit_input_values(
    input_models: ToolParameterBundle,
    tool_state: ToolState,
    callback: Callback,
    no_replacement_value=VISITOR_NO_REPLACEMENT,
    allow_unknown_keys: bool = True,
) -> dict[str, Any]:
    """Rebuild ``tool_state`` with the values ``callback`` replaces.

    State keys that no parameter model describes are left out of the result,
    or raise ``UnknownStateKeyError`` if ``allow_unknown_keys`` is false. In
    that mode a repeat, section or conditional value of the wrong shape raises
    ``ValueError``.
    """
    return visit_input_values_with_path(
        input_models,
        tool_state,
        lambda parameter, value, path: callback(parameter, value),
        no_replacement_value=no_replacement_value,
        allow_unknown_keys=allow_unknown_keys,
    )


def visit_input_values_with_path(
    input_models: ToolParameterBundle,
    tool_state: ToolState,
    callback: PathCallback,
    no_replacement_value=VISITOR_NO_REPLACEMENT,
    allow_unknown_keys: bool = True,
) -> dict[str, Any]:
    """Like :func:`visit_input_values`, but also pass the callback each parameter's flat path.

    The path is the name Galaxy gives an input when matching collections for a map-over, e.g.
    ``cond|input1`` or ``repeat_0|input1``.
    """
    return _visit_input_values(
        simple_input_models(input_models.parameters),
        tool_state.input_state,
        callback=callback,
        no_replacement_value=no_replacement_value,
        allow_unknown_keys=allow_unknown_keys,
    )


def _visit_input_values(
    input_models: Iterable[ToolParameterT],
    input_values: dict[str, Any],
    callback: PathCallback,
    no_replacement_value=VISITOR_NO_REPLACEMENT,
    allow_unknown_keys: bool = True,
    prefix: str | None = None,
    conditional_test_name: str | None = None,
) -> dict[str, Any]:
    input_models = list(input_models)
    if not allow_unknown_keys:
        known_keys = {model.name for model in input_models}
        if conditional_test_name is not None:
            known_keys.add(conditional_test_name)
        if unknown_keys := sorted(set(input_values) - known_keys):
            raise UnknownStateKeyError([flat_state_path(key, prefix) for key in unknown_keys])

    def _callback(name: str, old_values: dict[str, Any], new_values: dict[str, Any], path: str):
        input_value = old_values.get(name, VISITOR_UNDEFINED)
        if input_value is VISITOR_UNDEFINED:
            return
        if (replacement := callback(model, input_value, path)) != no_replacement_value:
            new_values[name] = replacement
        else:
            new_values[name] = input_value

    new_input_values: dict[str, Any] = {}
    for model in input_models:
        name = model.name
        input_value = input_values.get(name, VISITOR_UNDEFINED)
        if input_value is VISITOR_UNDEFINED:
            continue

        path = flat_state_path(name, prefix)
        if model.parameter_type == "gx_repeat":
            repeat_parameters = model.parameters
            if not allow_unknown_keys:
                _check_repeat_shape(input_value, path)
            repeat_values = cast(list, input_value)
            new_repeat_values = []
            for index, repeat_instance_values in enumerate(repeat_values):
                new_repeat_values.append(
                    _visit_input_values(
                        repeat_parameters,
                        repeat_instance_values,
                        callback,
                        no_replacement_value=no_replacement_value,
                        allow_unknown_keys=allow_unknown_keys,
                        prefix=f"{path}_{index}",
                    )
                )
            new_input_values[name] = new_repeat_values
        elif model.parameter_type == "gx_section":
            section_parameters = model.parameters
            if not allow_unknown_keys:
                _check_dict_shape(input_value, "section", path)
            section_values = cast(dict, input_value)
            new_section_values = _visit_input_values(
                section_parameters,
                section_values,
                callback,
                no_replacement_value=no_replacement_value,
                allow_unknown_keys=allow_unknown_keys,
                prefix=path,
            )
            new_input_values[name] = new_section_values
        elif model.parameter_type == "gx_conditional":
            test_parameter = model.test_parameter
            test_parameter_name = test_parameter.name

            if not allow_unknown_keys:
                _check_dict_shape(input_value, "conditional", path)
            conditional_values = cast(dict, input_value)
            when: ConditionalWhen = _select_which_when(model, conditional_values)
            new_conditional_values = _visit_input_values(
                when.parameters,
                conditional_values,
                callback,
                no_replacement_value=no_replacement_value,
                allow_unknown_keys=allow_unknown_keys,
                prefix=path,
                conditional_test_name=test_parameter_name,
            )
            if test_parameter_name in conditional_values:
                _callback(
                    test_parameter_name,
                    conditional_values,
                    new_conditional_values,
                    flat_state_path(test_parameter_name, path),
                )
            new_input_values[name] = new_conditional_values
        else:
            _callback(name, input_values, new_input_values, path)
    return new_input_values


def _check_dict_shape(value: Any, kind: str, state_path: str) -> None:
    if not isinstance(value, dict):
        raise ValueError(f"The value of {kind} '{state_path}' must be a dictionary, got: {value!r}")


def _check_repeat_shape(value: Any, state_path: str) -> None:
    if not isinstance(value, list) or not all(isinstance(instance, dict) for instance in value):
        raise ValueError(f"The value of repeat '{state_path}' must be a list of dictionaries, got: {value!r}")


def _select_which_when(conditional: ConditionalParameterModel, state: dict) -> ConditionalWhen:
    test_parameter = conditional.test_parameter
    test_parameter_name = test_parameter.name
    explicit_test_value = state.get(test_parameter_name)
    test_value = validate_explicit_conditional_test_value(test_parameter_name, explicit_test_value)
    for when in conditional.whens:
        if test_value is None and when.is_default_when:
            return when
        elif test_value == when.discriminator:
            return when
    else:
        raise Exception(f"Invalid conditional test value ({explicit_test_value}) for parameter ({test_parameter_name})")


def flat_state_path(has_name: str | ToolParameterT, prefix: str | None = None) -> str:
    """Given a parameter name or model and an optional prefix, give 'flat' name for parameter in tree."""
    if hasattr(has_name, "name"):
        name = cast(ToolParameterT, has_name).name
    else:
        name = has_name
    return name if prefix is None else f"{prefix}|{name}"


KVT = TypeVar("KVT")


def keys_starting_with(flat_tree: dict[str, KVT], flat_state_path: str) -> dict[str, KVT]:
    subset: dict[str, KVT] = {}
    for key, value in flat_tree.items():
        if key.startswith(flat_state_path):
            subset[key] = value
    return subset


def repeat_inputs_to_array(flat_state_path: str, inputs: dict[str, KVT]) -> list[dict[str, KVT]]:
    repeat_inputs = keys_starting_with(inputs, flat_state_path + "_")
    highest_count = -1
    for key in repeat_inputs.keys():
        repeat_num_str = key[len(flat_state_path) + 1 :].split("|")[0]
        try:
            repeat_num = int(repeat_num_str)
            if repeat_num > highest_count:
                highest_count = repeat_num
        except ValueError:
            continue

    params: list[dict[str, KVT]] = []
    for _ in range(highest_count + 1):
        instance_params: dict[str, KVT] = {}
        params.append(instance_params)
    for key, value in repeat_inputs.items():
        repeat_num_str = key[len(flat_state_path) + 1 :].split("|")[0]
        try:
            repeat_num = int(repeat_num_str)
            params[repeat_num][key] = value
        except ValueError:
            continue
    return params


def validate_explicit_conditional_test_value(test_parameter_name: str, value: Any) -> str | bool | None:
    if value is not None and not isinstance(value, (str, bool)):
        raise Exception(f"Invalid conditional test value ({value}) for parameter ({test_parameter_name})")
    return value
