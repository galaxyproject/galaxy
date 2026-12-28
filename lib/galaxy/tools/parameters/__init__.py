"""
Classes encapsulating Galaxy tool parameters.
"""

import re
from collections.abc import Iterator
from json import dumps
from typing import (
    Any,
    cast,
)

from boltons.iterutils import remap

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.model import (
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
)
from galaxy.util import unicodify
from galaxy.util.expressions import ExpressionContext
from galaxy.util.json import safe_loads
from .basic import (
    ColumnListParameter,
    DataCollectionToolParameter,
    DataToolParameter,
    DirectoryUriToolParameter,
    ParameterValueError,
    SelectToolParameter,
    TextToolParameter,
    ToolParameter,
)
from .grouping import (
    Conditional,
    DroppedCaseValuesT,
    Group,
    Repeat,
    Section,
    UploadDataset,
    value_from_basic,
    value_to_basic,
)
from .workflow_utils import (
    is_runtime_value,
    NoReplacement,
    runtime_to_json,
)
from .wrapped import flat_to_nested_state
from .._types import (
    InputFormatT,
    ParameterValidationErrorsT,
    ToolStateDumpedToJsonInternalT,
    ToolStateDumpedToJsonT,
    ToolStateDumpedToStringsT,
    ToolStateJobInstancePopulatedT,
    ToolStateJobInstanceT,
)

REPLACE_ON_TRUTHY = object()

# Some tools use the code tag and access the code base, expecting certain tool parameters to be available here.
__all__ = ("DataCollectionToolParameter", "DataToolParameter", "SelectToolParameter")

ToolInputsT = dict[str, Group | ToolParameter]


def visit_input_values(
    inputs,
    input_values,
    callback,
    name_prefix="",
    label_prefix="",
    parent_prefix="",
    context=None,
    no_replacement_value=REPLACE_ON_TRUTHY,
    replace_optional_connections=False,
    allow_case_inference=False,
    unset_value=None,
    replace_conditional_test_values=True,
):
    """
    Given a tools parameter definition (`inputs`) and a specific set of
    parameter `values`, call `callback` for each non-grouping parameter,
    passing the parameter object, value, a constructed unique name,
    and a display label.

    If the callback returns a value, it will be replace the old value.
    Set ``replace_conditional_test_values=False`` to visit conditional selectors
    without replacing their values, preserving the selected cases for serialization.

    >>> from galaxy.util import XML
    >>> from galaxy.util.bunch import Bunch
    >>> from galaxy.tools.parameters.basic import TextToolParameter, BooleanToolParameter
    >>> from galaxy.tools.parameters.grouping import Repeat
    >>> a = TextToolParameter(None, XML('<param name="a"/>'))
    >>> b = Repeat('b')
    >>> c = TextToolParameter(None, XML('<param name="c"/>'))
    >>> d = Repeat('d')
    >>> e = TextToolParameter(None, XML('<param name="e"/>'))
    >>> f = Conditional('f')
    >>> g = BooleanToolParameter(None, XML('<param name="g"/>'))
    >>> h = TextToolParameter(None, XML('<param name="h"/>'))
    >>> i = TextToolParameter(None, XML('<param name="i"/>'))
    >>> j = TextToolParameter(None, XML('<param name="j"/>'))
    >>> b.title = 'b'
    >>> b.inputs = dict([ ('c', c), ('d', d) ])
    >>> d.title = 'd'
    >>> d.inputs = dict([ ('e', e), ('f', f) ])
    >>> f.test_param = g
    >>> f.cases = [Bunch(value='true', inputs= {'h': h}), Bunch(value='false', inputs= { 'i': i })]
    >>>
    >>> def visitor(input, value, prefix, prefixed_name, prefixed_label, error, **kwargs):
    ...     print('name=%s, prefix=%s, prefixed_name=%s, prefixed_label=%s, value=%s' % (input.name, prefix, prefixed_name, prefixed_label, value))
    ...     if error:
    ...         print(error)
    >>> inputs = dict([('a', a),('b', b)])
    >>> nested = dict([('a', 1), ('b', [dict([('c', 3), ('d', [dict([ ('e', 5), ('f', dict([ ('g', True), ('h', 7)]))])])])])])
    >>> visit_input_values(inputs, nested, visitor)
    name=a, prefix=, prefixed_name=a, prefixed_label=a, value=1
    name=c, prefix=b_0|, prefixed_name=b_0|c, prefixed_label=b 1 > c, value=3
    name=e, prefix=b_0|d_0|, prefixed_name=b_0|d_0|e, prefixed_label=b 1 > d 1 > e, value=5
    name=g, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f|g, prefixed_label=b 1 > d 1 > g, value=True
    name=h, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f|h, prefixed_label=b 1 > d 1 > h, value=7
    >>> params_from_strings(inputs, params_to_strings(inputs, nested, None), None)['b'][0]['d'][0]['f']['g'] is True
    True

    >>> # Conditional test parameter value does not match any case, warning is shown and child values are not visited
    >>> f.test_param = j
    >>> nested['b'][0]['d'][0]['f']['j'] = 'j'
    >>> visit_input_values(inputs, nested, visitor)
    name=a, prefix=, prefixed_name=a, prefixed_label=a, value=1
    name=c, prefix=b_0|, prefixed_name=b_0|c, prefixed_label=b 1 > c, value=3
    name=e, prefix=b_0|d_0|, prefixed_name=b_0|d_0|e, prefixed_label=b 1 > d 1 > e, value=5
    name=j, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f|j, prefixed_label=b 1 > d 1 > j, value=j
    The selected case is unavailable/invalid.

    >>> # Test parameter missing in state, value error
    >>> del nested['b'][0]['d'][0]['f']['j']
    >>> visit_input_values(inputs, nested, visitor)
    name=a, prefix=, prefixed_name=a, prefixed_label=a, value=1
    name=c, prefix=b_0|, prefixed_name=b_0|c, prefixed_label=b 1 > c, value=3
    name=e, prefix=b_0|d_0|, prefixed_name=b_0|d_0|e, prefixed_label=b 1 > d 1 > e, value=5
    name=j, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f|j, prefixed_label=b 1 > d 1 > j, value=None
    No value found for 'b 1 > d 1 > j'.

    >>> # Conditional parameter missing in state, value error
    >>> del nested['b'][0]['d'][0]['f']
    >>> visit_input_values(inputs, nested, visitor)
    name=a, prefix=, prefixed_name=a, prefixed_label=a, value=1
    name=c, prefix=b_0|, prefixed_name=b_0|c, prefixed_label=b 1 > c, value=3
    name=e, prefix=b_0|d_0|, prefixed_name=b_0|d_0|e, prefixed_label=b 1 > d 1 > e, value=5
    name=j, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f|j, prefixed_label=b 1 > d 1 > j, value=None
    No value found for 'b 1 > d 1 > j'.

    >>> # Conditional input name has changed e.g. due to tool changes, key error
    >>> f.name = 'f_1'
    >>> visit_input_values(inputs, nested, visitor)
    name=a, prefix=, prefixed_name=a, prefixed_label=a, value=1
    name=c, prefix=b_0|, prefixed_name=b_0|c, prefixed_label=b 1 > c, value=3
    name=e, prefix=b_0|d_0|, prefixed_name=b_0|d_0|e, prefixed_label=b 1 > d 1 > e, value=5
    name=j, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f_1|j, prefixed_label=b 1 > d 1 > j, value=None
    No value found for 'b 1 > d 1 > j'.

    >>> # Other parameters are missing in state
    >>> nested = dict([('b', [dict([( 'd', [dict([('f', dict([('g', True), ('h', 7)]))])])])])])
    >>> visit_input_values(inputs, nested, visitor)
    name=a, prefix=, prefixed_name=a, prefixed_label=a, value=None
    No value found for 'a'.
    name=c, prefix=b_0|, prefixed_name=b_0|c, prefixed_label=b 1 > c, value=None
    No value found for 'b 1 > c'.
    name=e, prefix=b_0|d_0|, prefixed_name=b_0|d_0|e, prefixed_label=b 1 > d 1 > e, value=None
    No value found for 'b 1 > d 1 > e'.
    name=j, prefix=b_0|d_0|, prefixed_name=b_0|d_0|f_1|j, prefixed_label=b 1 > d 1 > j, value=None
    No value found for 'b 1 > d 1 > j'.
    """

    def callback_helper(
        input, input_values, name_prefix, label_prefix, parent_prefix, context=None, error=None, replace_value=True
    ):
        value = input_values.get(input.name, unset_value)
        args = {
            "input": input,
            "parent": input_values,
            "value": value,
            "prefixed_name": f"{name_prefix}{input.name}",
            "prefixed_label": f"{label_prefix}{input.label or input.name}",
            "prefix": parent_prefix,
            "context": context,
            "error": error,
        }
        if input.name not in input_values:
            args["error"] = f"No value found for '{args.get('prefixed_label')}'."
        new_value = callback(**args)
        if not replace_value:
            return

        # is this good enough ? feels very ugh
        if isinstance(new_value, list) and len(new_value) == 1 and isinstance(new_value[0], NoReplacement):
            # Single unspecified value in multiple="true" input with a single null input, pretend it's a singular value
            new_value = no_replacement_value
        if isinstance(new_value, list):
            # Maybe mixed input, I guess tool defaults don't really make sense here ?
            # Would e.g. be default dataset in multiple="true" input, you wouldn't expect the default to be inserted
            # if other inputs are connected and provided.
            new_value = [item if not isinstance(item, NoReplacement) else None for item in new_value]

        if no_replacement_value is REPLACE_ON_TRUTHY:
            replace = bool(new_value)
        else:
            replace = not isinstance(new_value, NoReplacement) and new_value != no_replacement_value
        if replace:
            input_values[input.name] = new_value
        elif replace_optional_connections:
            # Only used in workflow context.
            # If we reach here the callback returned no_replacement_value,
            # meaning the connected step did not produce a value (e.g. an
            # omitted optional parameter_input).  Only replace sentinel
            # values (ConnectedValue, RuntimeValue, NO_REPLACEMENT) with
            # the tool parameter's own default — preserve valid tool-state
            # values for unconnected inputs.
            if isinstance(value, NoReplacement) or is_runtime_value(value):
                if hasattr(input, "value"):
                    input_values[input.name] = input.value
                else:
                    input_values[input.name] = None

    def get_current_case(input, input_values):
        test_parameter = input.test_param
        test_parameter_name = test_parameter.name
        try:
            if test_parameter_name not in input_values and allow_case_inference:
                return input.get_current_case(test_parameter.get_initial_value(None, input_values))
            else:
                return input.get_current_case(input_values[test_parameter_name])
        except (KeyError, ValueError):
            return -1

    context = ExpressionContext(input_values, context)
    payload = {
        "context": context,
        "no_replacement_value": no_replacement_value,
        "replace_optional_connections": replace_optional_connections,
        "allow_case_inference": allow_case_inference,
        "unset_value": unset_value,
        "replace_conditional_test_values": replace_conditional_test_values,
    }
    for input in inputs.values():
        if isinstance(input, Repeat) or isinstance(input, UploadDataset):
            values = input_values[input.name] = input_values.get(input.name, [])
            for i, d in enumerate(values):
                d["__index__"] = i
                new_name_prefix = name_prefix + f"{input.name}_{i}|"
                new_label_prefix = label_prefix + f"{input.title} {i + 1} > "
                visit_input_values(
                    input.inputs,
                    d,
                    callback,
                    new_name_prefix,
                    new_label_prefix,
                    parent_prefix=new_name_prefix,
                    **payload,
                )
        elif isinstance(input, Conditional):
            values = input_values[input.name] = input_values.get(input.name, {})
            new_name_prefix = f"{name_prefix + input.name}|"
            if not isinstance(values, dict):
                raise RequestParameterInvalidException(
                    f"Invalid value '{values}' submitted for conditional parameter '{name_prefix + input.name}'."
                )
            case_error = None if get_current_case(input, values) >= 0 else "The selected case is unavailable/invalid."
            callback_helper(
                input.test_param,
                values,
                new_name_prefix,
                label_prefix,
                parent_prefix=name_prefix,
                context=context,
                error=case_error,
                replace_value=replace_conditional_test_values,
            )
            if input.test_param.name not in values:
                # The callback left a conditional absent from the state without a selector
                # (e.g. the injected __job_resource group on import). Select the default case
                # so the state stays serializable: Conditional.value_to_basic needs the selector.
                # A selector with dynamic options has no default without a transaction.
                initial_value = input.test_param.get_initial_value(None, context)
                if initial_value is not None:
                    values[input.test_param.name] = initial_value
            current_case = get_current_case(input, values)
            if current_case >= 0:
                visit_input_values(
                    input.cases[current_case].inputs,
                    values,
                    callback,
                    new_name_prefix,
                    label_prefix,
                    parent_prefix=name_prefix,
                    **payload,
                )
        elif isinstance(input, Section):
            values = input_values[input.name] = input_values.get(input.name, {})
            new_name_prefix = f"{name_prefix + input.name}|"
            visit_input_values(
                input.inputs, values, callback, new_name_prefix, label_prefix, parent_prefix=name_prefix, **payload
            )
        else:
            callback_helper(
                input, input_values, name_prefix, label_prefix, parent_prefix=parent_prefix, context=context
            )


def collect_directory_uris(
    inputs: ToolInputsT,
    input_values: ToolStateJobInstancePopulatedT,
) -> set[str]:
    """Collect the values of every ``directory_uri`` parameter (file source write destinations)."""
    uris: set[str] = set()

    def _collect(input, value, **kwargs):
        if isinstance(input, DirectoryUriToolParameter) and isinstance(value, str) and value:
            uris.add(value)

    visit_input_values(inputs, input_values, _collect)
    return uris


# A path segment is (name, is_repeat); repeat segments take an index (``name_0``).
_InputPathT = tuple[tuple[str, bool], ...]


def _data_input_paths(
    inputs, qualified: _InputPathT = (), legacy: _InputPathT = ()
) -> Iterator[tuple[_InputPathT, _InputPathT]]:
    """Yield the qualified and legacy paths of every data and collection input.

    Legacy paths drop conditional and section names, as the ``prefix`` passed by
    ``visit_input_values`` does.
    """
    for input in inputs.values():
        if isinstance(input, Repeat):
            segment = ((input.name, True),)
            yield from _data_input_paths(input.inputs, qualified + segment, legacy + segment)
        elif isinstance(input, Conditional):
            for case in input.cases:
                yield from _data_input_paths(case.inputs, qualified + ((input.name, False),), legacy)
        elif isinstance(input, Section):
            yield from _data_input_paths(input.inputs, qualified + ((input.name, False),), legacy)
        elif isinstance(input, (DataToolParameter, DataCollectionToolParameter)):
            segment = ((input.name, False),)
            yield qualified + segment, legacy + segment


def _input_path_pattern(path: _InputPathT) -> str:
    return r"\|".join(re.escape(name) + (r"_(\d+)" if is_repeat else "") for name, is_repeat in path)


def qualify_legacy_data_input_reference(inputs, reference: str) -> str | None:
    """Return the qualified name for a bare legacy reference to a nested data or collection input.

    Return ``None`` if ``reference`` is already qualified or names no nested input.
    """
    paths = list(_data_input_paths(inputs))
    if any(re.fullmatch(_input_path_pattern(qualified), reference) for qualified, _ in paths):
        return None
    for qualified, legacy in paths:
        if qualified == legacy:
            continue
        match = re.fullmatch(_input_path_pattern(legacy), reference)
        if match:
            indices = iter(match.groups())
            return "|".join(f"{name}_{next(indices)}" if is_repeat else name for name, is_repeat in qualified)
    return None


def check_param(
    trans, param: ToolParameter, incoming_value, param_values, simple_errors: bool = True
) -> tuple[Any, str | ValueError | None]:
    """
    Check the value of a single parameter `param`. The value in
    `incoming_value` is converted from its HTML encoding and validated.
    The `param_values` argument contains the processed values of
    previous parameters (this may actually be an ExpressionContext
    when dealing with grouping scenarios).
    """
    value = incoming_value
    error: str | ValueError | None = None
    try:
        if trans.workflow_building_mode:
            if is_runtime_value(value):
                return runtime_to_json(value), None
        value = param.from_json(value, trans, param_values)
        param.validate(value, trans)
    except ValueError as e:
        if simple_errors:
            error = unicodify(e)
        else:
            error = e
    return value, error


def params_to_json_internal(
    params: ToolInputsT, param_values: ToolStateJobInstancePopulatedT, app
) -> ToolStateDumpedToJsonInternalT:
    """Return ToolStateDumpedToJsonT for supplied validated and populated parameters."""
    return cast(
        ToolStateDumpedToJsonInternalT, params_to_strings(params, param_values, app, nested=True, use_security=False)
    )


def params_to_json(params: ToolInputsT, param_values: ToolStateJobInstancePopulatedT, app) -> ToolStateDumpedToJsonT:
    """Return ToolStateDumpedToJsonT for supplied validated and populated parameters."""
    return cast(ToolStateDumpedToJsonT, params_to_strings(params, param_values, app, nested=True, use_security=True))


def params_to_strings(
    params: ToolInputsT,
    param_values: ToolStateJobInstancePopulatedT,
    app,
    nested=False,
    use_security=False,
    dropped_case_values: DroppedCaseValuesT | None = None,
) -> ToolStateDumpedToJsonT | ToolStateDumpedToJsonInternalT | ToolStateDumpedToStringsT:
    """
    Convert a dictionary of parameter values to a dictionary of strings
    suitable for persisting. The `value_to_basic` method of each parameter
    is called to convert its value to basic types, the result of which
    is then json encoded (this allowing complex nested parameters and
    such). If `nested` this will remain as a sort of JSON-ifiable dictionary
    (ToolStateDumpedToJsonT), otherwise these will dumped into strings of the
    JSON (ToolStateDumpedToStringsT). If use_security is False, this will return
    object references with decoded (integer) IDs, otherwise they will be encoded
    strings.
    """
    rval = {}
    for key, value in param_values.items():
        if key in params:
            value = value_to_basic(params[key], value, app, use_security, dropped_case_values)
        rval[key] = value if nested or value is None else str(dumps(value, sort_keys=True))
    return rval


def params_from_strings(
    params: dict[str, Group | ToolParameter],
    param_values,
    app,
    ignore_errors=False,
    dropped_case_values: DroppedCaseValuesT | None = None,
) -> dict:
    """
    Convert a dictionary of strings as produced by `params_to_strings`
    back into parameter values (decode the json representation and then
    allow each parameter to convert the basic types into the parameters
    preferred form).
    """
    rval = {}
    param_values = param_values or {}
    for key, value in param_values.items():
        param = params.get(key)
        if not param or not (param.type == "text" and value == "null"):
            # safe_loads attempts to handle some, but not all divergent handling
            # between JSON types and python types. TODO: We should let the
            # parameters handle all conversion, since they know what is an
            # appropriate coercion between types. e.g 'false' should be a string
            # in a text parameter, while it should be a boolean in a boolean parameter.
            # This would resolve a lot of back and forth in the various to/from methods.
            value = safe_loads(value)
        if param:
            try:
                # if ignore_error is true we return the value unmodified
                value = value_from_basic(param, value, app, ignore_errors, dropped_case_values)
            except ParameterValueError:
                if not ignore_errors:
                    raise
                # A runtime value for a hidden parameter, e.g. in the state of an old workflow step. It can't be
                # set at runtime, so leave it out and let check_and_update_param_values fill in the default.
                continue
        rval[key] = value
    return rval


def without_repeat_indexes(state: Any) -> Any:
    """Return a copy of ``state`` without the ``__index__`` that :func:`visit_input_values` adds to repeat instances."""
    return remap(state, visit=lambda path, key, value: key != "__index__")


def params_to_incoming(incoming, inputs, input_values, app, name_prefix=""):
    """
    Given a tool's parameter definition (`inputs`) and a specific set of
    parameter `input_values` objects, populate `incoming` with the html values.

    Useful for e.g. the rerun function.
    """
    for input in inputs.values():
        if isinstance(input, Repeat) or isinstance(input, UploadDataset):
            for d in input_values[input.name]:
                index = d["__index__"]
                new_name_prefix = name_prefix + f"{input.name}_{index}|"
                params_to_incoming(incoming, input.inputs, d, app, new_name_prefix)
        elif isinstance(input, Conditional):
            values = input_values[input.name]
            new_name_prefix = f"{name_prefix + input.name}|"
            incoming[new_name_prefix + input.test_param.name] = values[input.test_param.name]
            current = input.find_current_case_from_state(values)
            if current is None:
                # No case matches the selector; the tool form reports it as invalid.
                continue
            params_to_incoming(incoming, input.cases[current].inputs, values, app, new_name_prefix)
        elif isinstance(input, Section):
            values = input_values[input.name]
            new_name_prefix = f"{name_prefix + input.name}|"
            params_to_incoming(incoming, input.inputs, values, app, new_name_prefix)
        else:
            value = input_values.get(input.name)
            incoming[name_prefix + input.name] = value


def update_dataset_ids(input_values, translate_values, src):
    def replace_dataset_ids(path, key, value):
        """Exchanges dataset_ids (HDA, LDA, HDCA, not Dataset) in input_values with dataset ids used in job."""
        current_case = input_values
        if key == "id":
            for p in path:
                if isinstance(current_case, (list, dict)):
                    current_case = current_case[p]
            if src == current_case.get("src"):
                return key, translate_values.get(current_case["id"], value)
        return key, value

    return remap(input_values, visit=replace_dataset_ids)


def _runtime_values_to_json(state):
    """Replace ``RuntimeValue`` objects in ``state`` with their JSON representation.

    ``check_param`` does this for every value it validates, which is what keeps
    populated state JSON serializable. The state a conditional falls back to when
    its case cannot be resolved comes straight from ``get_initial_value``, so it
    never reaches ``check_param`` and has to be converted here instead.
    """

    def replace_runtime_values(path, key, value):
        if is_runtime_value(value):
            value = runtime_to_json(value)
        return key, value

    return remap(state, visit=replace_runtime_values)


def populate_state(
    request_context,
    inputs: ToolInputsT,
    incoming: ToolStateJobInstanceT,
    state: ToolStateJobInstancePopulatedT,
    errors: ParameterValidationErrorsT | None = None,
    context=None,
    check=True,
    simple_errors=True,
    input_format: InputFormatT = "legacy",
):
    """
    Populates nested state dict from incoming parameter values.
    """
    if errors is None:
        errors = {}
    if input_format == "legacy":
        _populate_state_legacy(
            request_context,
            inputs,
            incoming,
            state,
            errors=errors,
            context=context,
            check=check,
            simple_errors=simple_errors,
        )
        return
    elif input_format == "21.01":
        context = ExpressionContext(state, context)
        for input in inputs.values():
            input_name = input.name
            group_state = state[input_name] = input.get_initial_value(request_context, context)
            if isinstance(input, Repeat):
                repeat_incoming = incoming.get(input_name) or []
                if repeat_incoming and (len(repeat_incoming) > input.max or len(repeat_incoming) < input.min):
                    errors[input_name] = "The number of repeat elements is outside the range specified by the tool."
                else:
                    del group_state[:]
                    for rep in repeat_incoming:
                        new_state: ToolStateJobInstancePopulatedT = {}
                        group_state.append(new_state)
                        repeat_errors: ParameterValidationErrorsT = {}
                        populate_state(
                            request_context,
                            input.inputs,
                            rep,
                            new_state,
                            repeat_errors,
                            context=context,
                            check=check,
                            simple_errors=simple_errors,
                            input_format=input_format,
                        )
                        if repeat_errors:
                            errors[input_name] = repeat_errors

            elif isinstance(input, Conditional):
                test_param = input.test_param
                assert test_param is not None
                incoming_group_state = incoming.get(input_name, {})
                if test_param.name in incoming_group_state:
                    test_param_value = incoming_group_state.get(test_param.name)
                else:
                    test_param_value = group_state.get(test_param.name)
                value, error = (
                    check_param(request_context, test_param, test_param_value, context, simple_errors=simple_errors)
                    if check
                    else [test_param_value, None]
                )
                case_populated = False
                if error:
                    errors[test_param.name] = error
                else:
                    try:
                        current_case = input.get_current_case(value)
                        group_state = state[input_name] = {}
                        cast_errors: ParameterValidationErrorsT = {}
                        incoming_for_conditional = cast(ToolStateJobInstanceT, incoming.get(input_name) or {})
                        populate_state(
                            request_context,
                            input.cases[current_case].inputs,
                            incoming_for_conditional,
                            group_state,
                            cast_errors,
                            context=context,
                            check=check,
                            simple_errors=simple_errors,
                            input_format=input_format,
                        )
                        if cast_errors:
                            errors[input_name] = cast_errors
                        case_populated = True
                    except Exception:
                        errors[test_param.name] = "The selected case is unavailable/invalid."
                if not case_populated and check:
                    group_state = state[input.name] = _runtime_values_to_json(group_state)
                group_state[test_param.name] = value

            elif isinstance(input, Section):
                section_errors: ParameterValidationErrorsT = {}
                incoming_for_state = cast(ToolStateJobInstanceT, incoming.get(input_name) or {})
                populate_state(
                    request_context,
                    input.inputs,
                    incoming_for_state,
                    group_state,
                    section_errors,
                    context=context,
                    check=check,
                    simple_errors=simple_errors,
                    input_format=input_format,
                )
                if section_errors:
                    errors[input_name] = section_errors

            elif isinstance(input, UploadDataset):
                raise NotImplementedError

            else:
                assert isinstance(input, ToolParameter)
                param_value = _get_incoming_value(incoming, input_name, state.get(input_name))
                value, error = (
                    check_param(request_context, input, param_value, context, simple_errors=simple_errors)
                    if check
                    else [param_value, None]
                )
                if error:
                    errors[input_name] = error
                state[input_name] = value
    else:
        raise RequestParameterInvalidException(
            f"Input format {input_format} not recognized; input_format must be either legacy or 21.01."
        )


def _populate_state_legacy(
    request_context,
    inputs: ToolInputsT,
    incoming: ToolStateJobInstanceT,
    state: ToolStateJobInstancePopulatedT,
    errors: ParameterValidationErrorsT,
    prefix="",
    context=None,
    check=True,
    simple_errors=True,
):
    if context is None:
        context = flat_to_nested_state(incoming)
    context = ExpressionContext(state, context)
    for input in inputs.values():
        state[input.name] = input.get_initial_value(request_context, context)
        key = prefix + input.name
        group_state = state[input.name]
        group_prefix = f"{key}|"
        if isinstance(input, Repeat):
            rep_index = 0
            del group_state[:]
            while True:
                rep_prefix = f"{key}_{rep_index}"
                rep_min_default = input.default if input.default > input.min else input.min
                if (
                    not any(incoming_key.startswith(rep_prefix) for incoming_key in incoming.keys())
                    and rep_index >= rep_min_default
                ):
                    break
                if rep_index < input.max:
                    new_state: ToolStateJobInstancePopulatedT = {"__index__": rep_index}
                    group_state.append(new_state)
                    _populate_state_legacy(
                        request_context,
                        input.inputs,
                        incoming,
                        new_state,
                        errors,
                        prefix=f"{rep_prefix}|",
                        context=context,
                        check=check,
                        simple_errors=simple_errors,
                    )
                rep_index += 1
        elif isinstance(input, Conditional):
            test_param = input.test_param
            assert test_param is not None
            if input.value_ref and not input.value_ref_in_group:
                test_param_key = prefix + test_param.name
            else:
                test_param_key = group_prefix + test_param.name
            test_param_value = incoming.get(test_param_key, group_state.get(test_param.name))
            value, error = (
                check_param(
                    request_context,
                    test_param,
                    test_param_value,
                    context,
                    simple_errors=simple_errors,
                )
                if check
                else [test_param_value, None]
            )
            case_populated = False
            if error:
                errors[test_param_key] = error
            else:
                try:
                    current_case = input.get_current_case(value)
                    group_state = state[input.name] = cast(ToolStateJobInstancePopulatedT, {})
                    _populate_state_legacy(
                        request_context,
                        input.cases[current_case].inputs,
                        incoming,
                        group_state,
                        errors,
                        prefix=group_prefix,
                        context=context,
                        check=check,
                        simple_errors=simple_errors,
                    )
                    case_populated = True
                except Exception:
                    errors[test_param_key] = "The selected case is unavailable/invalid."
            if not case_populated and check:
                group_state = state[input.name] = _runtime_values_to_json(group_state)
            group_state[test_param.name] = value
        elif isinstance(input, Section):
            _populate_state_legacy(
                request_context,
                input.inputs,
                incoming,
                group_state,
                errors,
                prefix=group_prefix,
                context=context,
                check=check,
                simple_errors=simple_errors,
            )
        elif isinstance(input, UploadDataset):
            file_count = input.get_file_count(request_context, context)
            while len(group_state) > file_count:
                del group_state[-1]
            while file_count > len(group_state):
                new_state_upload: ToolStateJobInstancePopulatedT = {"__index__": len(group_state)}
                for upload_item in input.inputs.values():
                    new_state_upload[upload_item.name] = upload_item.get_initial_value(request_context, context)
                group_state.append(new_state_upload)
            for rep_index, rep_state in enumerate(group_state):
                rep_index = rep_state.get("__index__", rep_index)
                rep_prefix = f"{key}_{rep_index}|"
                _populate_state_legacy(
                    request_context,
                    input.inputs,
                    incoming,
                    rep_state,
                    errors,
                    prefix=rep_prefix,
                    context=context,
                    check=check,
                    simple_errors=simple_errors,
                )
        else:
            assert isinstance(input, ToolParameter)
            param_value = _get_incoming_value(incoming, key, state.get(input.name))
            value, error = (
                check_param(request_context, input, param_value, context, simple_errors=simple_errors)
                if check
                else [param_value, None]
            )
            if error:
                errors[key] = error
            state[input.name] = value


def populate_state_async(
    request_context,
    inputs: ToolInputsT,
    incoming: ToolStateJobInstanceT,
    state: ToolStateJobInstancePopulatedT,
    errors: ParameterValidationErrorsT,
    context=None,
):
    context = ExpressionContext(state, context)
    for input in inputs.values():
        input_name = input.name
        group_state = state[input_name] = input.get_initial_value(request_context, context)
        if isinstance(input, Repeat):
            repeat_incoming = incoming[input_name]
            if len(repeat_incoming) > input.max or len(repeat_incoming) < input.min:
                errors[input_name] = "The number of repeat elements is outside the range specified by the tool."
            else:
                del group_state[:]
                for rep in repeat_incoming:
                    new_state: ToolStateJobInstancePopulatedT = {}
                    group_state.append(new_state)
                    repeat_errors: ParameterValidationErrorsT = {}
                    populate_state_async(
                        request_context,
                        input.inputs,
                        rep,
                        new_state,
                        repeat_errors,
                        context=context,
                    )
                    if repeat_errors:
                        errors[input_name] = repeat_errors

        elif isinstance(input, Conditional):
            test_param = cast(ToolParameter, input.test_param)
            test_param_value = incoming.get(input_name, {}).get(test_param.name)
            value, error = check_param(request_context, test_param, test_param_value, context)
            if error:
                errors[test_param.name] = error
            else:
                try:
                    current_case = input.get_current_case(value)
                    group_state = state[input_name] = {}
                    cast_errors: ParameterValidationErrorsT = {}
                    populate_state_async(
                        request_context,
                        input.cases[current_case].inputs,
                        cast(ToolStateJobInstanceT, incoming.get(input_name)),
                        group_state,
                        cast_errors,
                        context=context,
                    )
                    if cast_errors:
                        errors[input_name] = cast_errors
                except Exception:
                    errors[test_param.name] = "The selected case is unavailable/invalid."
            group_state[test_param.name] = value

        elif isinstance(input, Section):
            section_errors: ParameterValidationErrorsT = {}
            populate_state_async(
                request_context,
                input.inputs,
                cast(ToolStateJobInstanceT, incoming.get(input_name)),
                group_state,
                section_errors,
                context=context,
            )
            if section_errors:
                errors[input_name] = section_errors

        elif isinstance(input, UploadDataset):
            raise NotImplementedError

        else:
            assert isinstance(input, ToolParameter)
            param_value = _get_incoming_value(incoming, input_name, state.get(input_name))
            value, error = check_param(request_context, input, param_value, context, simple_errors=False)
            if error:
                errors[input_name] = error
            state[input_name] = value

            def to_internal_single(value):
                if isinstance(value, HistoryDatasetCollectionAssociation):
                    return {"src": "hdca", "id": value.id}
                elif isinstance(value, HistoryDatasetAssociation):
                    return {"src": "hda", "id": value.id}
                else:
                    # tests and such to confirm we need DCE, LDDA, etc...
                    return value

            def to_internal(value):
                if isinstance(value, list):
                    return [to_internal_single(v) for v in value]
                else:
                    return to_internal_single(value)

            if input_name not in incoming:
                if isinstance(input, ColumnListParameter):
                    if isinstance(value, str):
                        incoming[input_name] = int(value)
                    elif isinstance(value, list):
                        incoming[input_name] = [int(v) for v in value]
                    else:
                        incoming[input_name] = value
                elif isinstance(input, TextToolParameter):
                    # see behavior of tools in test_tools.py::test_null_to_text_tools
                    # these parameters act as empty string in this context
                    if value is None and not input.optional:
                        incoming[input_name] = ""
                    else:
                        incoming[input_name] = value
                else:
                    incoming[input_name] = to_internal(value)


def fill_dynamic_defaults(
    request_context,
    inputs: ToolInputsT,
    job_tool_state: ToolStateJobInstanceT,
    params: ToolStateJobInstancePopulatedT,
    context=None,
):
    """
    Expands incoming parameters with default values.
    """
    context = ExpressionContext(job_tool_state, job_tool_state)
    for input in inputs.values():
        input_name = input.name
        if isinstance(input, Repeat):
            for rep, rep_params in enumerate(job_tool_state[input_name]):
                fill_dynamic_defaults(
                    request_context,
                    input.inputs,
                    rep_params,
                    params[input_name][rep],
                    context=context,
                )

        elif isinstance(input, Conditional):
            test_param = cast(ToolParameter, input.test_param)
            test_param_value = job_tool_state.get(input_name, {}).get(test_param.name)
            try:
                current_case = input.get_current_case(test_param_value)
                fill_dynamic_defaults(
                    request_context,
                    input.cases[current_case].inputs,
                    cast(ToolStateJobInstanceT, job_tool_state.get(input_name)),
                    cast(ToolStateJobInstancePopulatedT, params.get(input_name)),
                    context=context,
                )
            except Exception:
                raise Exception("The selected case is unavailable/invalid.")

        elif isinstance(input, Section):
            fill_dynamic_defaults(
                request_context,
                input.inputs,
                cast(ToolStateJobInstanceT, job_tool_state.get(input_name)),
                cast(ToolStateJobInstancePopulatedT, params.get(input_name)),
                context=context,
            )

        elif isinstance(input, UploadDataset):
            raise NotImplementedError

        else:
            if input_name not in job_tool_state and input_name in params:
                if isinstance(input, ColumnListParameter):
                    if isinstance(params[input_name], str):
                        job_tool_state[input_name] = int(params[input_name])
                    elif isinstance(params[input_name], list):
                        job_tool_state[input_name] = [int(v) for v in params[input_name]]
                    else:
                        job_tool_state[input_name] = params[input_name]
                elif isinstance(input, DataCollectionToolParameter):
                    data_collection = params[input_name]
                    if data_collection:
                        job_tool_state[input_name] = {
                            "src": "hdca",
                            "id": data_collection.id,
                        }
                else:
                    job_tool_state[input_name] = params[input_name]


def _get_incoming_value(incoming, key, default):
    """
    Fetch value from incoming dict directly or check special nginx upload
    created variants of this key.
    """
    if f"__{key}__is_composite" in incoming:
        composite_keys = incoming[f"__{key}__keys"].split()
        value = {}
        for composite_key in composite_keys:
            value[composite_key] = incoming[f"{key}_{composite_key}"]
        return value
    else:
        return incoming.get(key, default)
