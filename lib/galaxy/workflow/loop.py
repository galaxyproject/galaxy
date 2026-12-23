"""Workflow loops: a subworkflow step that runs its subworkflow once per iteration.

The step's ``when`` expression is evaluated before every iteration on the input object of the
iteration about to run. Inputs named in the loop take the output of the previous iteration that
their rule names, all other inputs keep the value they had in the first iteration. All iterations
belong to one child invocation, each as a ``WorkflowInvocationLoopRound``. The scheduler side is
``galaxy.workflow.loop_run``.
"""

import re
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)
from enum import StrEnum
from typing import (
    Any,
    TYPE_CHECKING,
)

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
    ValidationError,
)

from galaxy import model
from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.schema.invocation import (
    FailureReason,
    InvocationFailureLoopFailed,
    InvocationFailureOutputNotFound,
)
from galaxy.tools.expressions.evaluation import (
    ExpressionTemplateError,
    validate_expression_template,
)
from galaxy.tools.parameters.workflow_utils import NO_REPLACEMENT
from galaxy.workflow.modules import (
    DelayedWorkflowEvaluation,
    FailWorkflowEvaluation,
    is_null_or_skipped,
    STEP_OUTPUT_DELAYED,
    subworkflow_output_label,
    wait_for_elements,
    workflow_step_name,
)
from galaxy.workflow.scheduling_dependencies import dataset_dependencies

if TYPE_CHECKING:
    from galaxy.model import (
        Workflow,
        WorkflowStep,
    )

MAX_LOOP_NESTING_DEPTH = 4
# ``inputs.name`` or ``inputs["name"]`` in an expression.
INPUT_REFERENCE = re.compile(r"""inputs(?:\.([A-Za-z_]\w*)|\[\s*["']([^"']+)["']\s*\])""")


class LoopPickValue(StrEnum):
    first_non_null = "first_non_null"
    the_only_non_null = "the_only_non_null"
    all_non_null = "all_non_null"


class LoopLinkMerge(StrEnum):
    merge_nested = "merge_nested"
    merge_flattened = "merge_flattened"


class LoopInput(BaseModel):
    """How a loop input gets its value for the next iteration, as CWL v1.3 ``LoopInput``.

    The value is the output named by ``output_source`` (null without one); with a list of
    outputs, ``pick_value`` picks one of their values; ``default`` replaces a null or skipped
    value; then ``value_from`` computes the value, with ``self`` bound to that value and
    ``inputs`` to the input object of the iteration that just ran.
    """

    model_config = ConfigDict(extra="forbid")

    output_source: str | list[str] | None = Field(
        None, description="Label, or list of labels, of the subworkflow outputs fed back into this input."
    )
    link_merge: LoopLinkMerge | None = Field(None, description="How the values of a list of outputs are merged.")
    pick_value: LoopPickValue | None = Field(None, description="How one value is picked among a list of outputs.")
    default: Any = Field(None, description="Value used when the fed-back value is null or skipped.")
    value_from: str | None = Field(None, description="Expression that computes the value for the next iteration.")

    @model_validator(mode="after")
    def _has_a_value(self) -> "LoopInput":
        if self.output_source is None and self.default is None and self.value_from is None:
            raise ValueError("a loop input needs outputSource (output_source), default or valueFrom (value_from)")
        return self


class LoopOutputMethod(StrEnum):
    last_iteration = "last_iteration"
    all_iterations = "all_iterations"


class WorkflowLoop(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inputs: dict[str, LoopInput] = Field(min_length=1)
    output_method: LoopOutputMethod = LoopOutputMethod.last_iteration


def parse_loop(value: Any) -> WorkflowLoop:
    try:
        return WorkflowLoop.model_validate(value)
    except ValidationError as e:
        raise RequestParameterInvalidException(f"Invalid loop definition: {e}")


def workflow_has_loop(workflow: "Workflow") -> bool:
    return any(
        step.loop is not None or (step.subworkflow is not None and workflow_has_loop(step.subworkflow))
        for step in workflow.steps
    )


def loop_nesting_depth(workflow: "Workflow") -> int:
    depth = 0
    for step in workflow.steps:
        if step.subworkflow is not None:
            depth = max(depth, (step.loop is not None) + loop_nesting_depth(step.subworkflow))
    return depth


def check_loops_enabled(enabled: bool) -> None:
    if not enabled:
        raise ConfigDoesNotAllowException(
            "This workflow contains a loop, but workflow loops are not enabled on this Galaxy server."
        )


def validate_workflow_loops(workflow: "Workflow", enabled: bool) -> None:
    """Refuse loops this server cannot run, in ``workflow`` and its subworkflows."""
    if not workflow_has_loop(workflow):
        return
    check_loops_enabled(enabled)
    if loop_nesting_depth(workflow) > MAX_LOOP_NESTING_DEPTH:
        raise RequestParameterInvalidException(f"Workflow loops may be nested at most {MAX_LOOP_NESTING_DEPTH} deep.")
    _validate_steps(workflow)


def _validate_steps(workflow: "Workflow") -> None:
    for step in workflow.steps:
        if step.loop is not None:
            _validate_loop_step(step)
        if step.subworkflow is not None:
            _validate_steps(step.subworkflow)


def _validate_loop_step(step: "WorkflowStep") -> None:
    name = workflow_step_name(step)
    if step.type != "subworkflow" or step.subworkflow is None:
        raise RequestParameterInvalidException(f"Step {name}: a loop is only allowed on a subworkflow step.")
    loop = parse_loop(step.loop)
    subworkflow_inputs = {input_step.label: input_step for input_step in step.subworkflow.input_steps}
    for step_input in step.inputs:
        input_step = subworkflow_inputs.get(step_input.name)
        if step_input.default_value_set and input_step is not None and input_step.type != "parameter_input":
            raise RequestParameterInvalidException(
                f"Step {name}: a default on input '{step_input.name}' of a loop step, a dataset or collection input, "
                "is not supported."
            )
        if step_input.value_from is not None and input_step is None:
            # Its result is recorded on the subworkflow input it feeds, so that it is evaluated once.
            raise RequestParameterInvalidException(
                f"Step {name}: a valueFrom (value_from) on input '{step_input.name}' of a loop step, which is not "
                "an input of the subworkflow, is not supported yet."
            )
    if not step.when_expression:
        raise RequestParameterInvalidException(f"Step {name}: a loop step needs a 'when' expression.")
    # An expression sees the input object of an iteration; the first one holds the connected inputs
    # and those with a default or a value_from on the step.
    connected_inputs: set[str | None] = {connection.input_name for connection in step.input_connections} | {
        step_input.name
        for step_input in step.inputs
        if (step_input.default_value_set and step_input.default_value is not None) or step_input.value_from is not None
    }
    if unconnected := _unconnected_reference(str(step.when_expression), connected_inputs):
        raise RequestParameterInvalidException(
            f"Step {name}: the 'when' expression uses input '{unconnected}', which is not connected."
        )
    if loop.output_method == LoopOutputMethod.all_iterations:
        for workflow_output in step.subworkflow.workflow_outputs:
            if _is_parameter_output(workflow_output.workflow_step, workflow_output.output_name):
                raise RequestParameterInvalidException(
                    f"Step {name}: output '{subworkflow_output_label(workflow_output)}' is a parameter; "
                    "collecting parameters of all iterations is not supported yet."
                )
    input_labels = set(subworkflow_inputs)
    # Outputs are named as the subworkflow step and the loop at run time name them: "N:output_name" when unlabelled.
    output_labels = {subworkflow_output_label(workflow_output) for workflow_output in step.subworkflow.workflow_outputs}
    for input_name, rule in loop.inputs.items():
        if input_name not in input_labels:
            raise RequestParameterInvalidException(
                f"Step {name}: loop input '{input_name}' is not an input of the subworkflow."
            )
        sources = rule.output_source if isinstance(rule.output_source, list) else [rule.output_source]
        for source in sources:
            if source is not None and source not in output_labels:
                raise RequestParameterInvalidException(
                    f"Step {name}: the outputSource (output_source) of loop input '{input_name}' names '{source}', "
                    "which is not an output of the subworkflow."
                )
        _validate_several_sources(name, input_name, rule)
        if rule.default is not None:
            _validate_loop_default(name, input_name, subworkflow_inputs[input_name], rule.default)
        if rule.value_from is not None:
            try:
                validate_expression_template(rule.value_from, "loop value_from")
            except ExpressionTemplateError as e:
                raise RequestParameterInvalidException(f"Step {name}: loop input '{input_name}': {e}")
            if unconnected := _unconnected_reference(rule.value_from, connected_inputs):
                raise RequestParameterInvalidException(
                    f"Step {name}: the valueFrom (value_from) of loop input '{input_name}' uses input '{unconnected}', "
                    "which is not connected."
                )


def _is_parameter_output(step: "WorkflowStep", output_name: str | None) -> bool:
    """Whether a step output is known, before running, to be a parameter value rather than a dataset or collection.

    Follows subworkflow outputs into their subworkflow and a pick_value step to what it picks
    from; an output whose kind is not known here is checked when the loop runs.
    """
    if step.type == "parameter_input":
        return True
    if step.type == "subworkflow" and step.subworkflow is not None:
        return any(
            subworkflow_output_label(inner_output) == output_name
            and _is_parameter_output(inner_output.workflow_step, inner_output.output_name)
            for inner_output in step.subworkflow.workflow_outputs
        )
    if step.type == "pick_value" and (step.tool_inputs or {}).get("mode") != "all_non_null":
        return any(
            _is_parameter_output(connection.output_step, connection.output_name)
            for connection in step.input_connections
        )
    return False


def _validate_several_sources(step_name: str, input_name: str, rule: LoopInput) -> None:
    prefix = f"Step {step_name}: loop input '{input_name}'"
    if not isinstance(rule.output_source, list):
        if rule.link_merge is not None or rule.pick_value is not None:
            raise RequestParameterInvalidException(
                f"{prefix}: linkMerge (link_merge) and pickValue (pick_value) need a list of outputs to feed it from."
            )
        return
    if len(rule.output_source) < 2:
        raise RequestParameterInvalidException(
            f"{prefix}: a list of outputs to feed it from needs two or more; name a single output without a list."
        )
    if rule.link_merge == LoopLinkMerge.merge_flattened:
        raise RequestParameterInvalidException(
            f"{prefix}: linkMerge (link_merge) 'merge_flattened' is not supported yet."
        )
    if rule.pick_value not in (LoopPickValue.first_non_null, LoopPickValue.the_only_non_null):
        raise RequestParameterInvalidException(
            f"{prefix}: several outputs to feed it from need pickValue (pick_value) 'first_non_null' or 'the_only_non_null'; "
            "otherwise the value would be a list of the outputs' values, which no dataset, collection "
            "or parameter input can take yet."
        )


def _unconnected_reference(expression: str, connected_inputs: set[str | None]) -> str | None:
    for match in INPUT_REFERENCE.finditer(expression):
        input_name = match.group(1) or match.group(2)
        if input_name not in connected_inputs:
            return input_name
    return None


_PARAMETER_DEFAULT_TYPES: dict[str, tuple[type, ...]] = {
    "integer": (int,),
    "float": (int, float),
    "boolean": (bool,),
    "text": (str,),
}


def _validate_loop_default(step_name: str, input_name: str, subworkflow_input: "WorkflowStep", default: Any) -> None:
    if subworkflow_input.type != "parameter_input":
        raise RequestParameterInvalidException(
            f"Step {step_name}: a default for loop input '{input_name}', a dataset or collection input, is not supported."
        )
    parameter_type = (subworkflow_input.tool_inputs or {}).get("parameter_type")
    expected = _PARAMETER_DEFAULT_TYPES.get(parameter_type or "")
    # bool is an int in Python, but not an integer or float parameter value.
    if expected and (not isinstance(default, expected) or (isinstance(default, bool) and bool not in expected)):
        raise RequestParameterInvalidException(
            f"Step {step_name}: the default {default!r} of loop input '{input_name}' is not a valid {parameter_type} value."
        )


def loop_failure(step: "WorkflowStep", details: str) -> FailWorkflowEvaluation:
    return FailWorkflowEvaluation(
        why=InvocationFailureLoopFailed(reason=FailureReason.loop_failed, workflow_step_id=step.id, details=details)
    )


def collect_rounds(
    step: "WorkflowStep", rounds_by_sample: list[list[dict[str, Any]]], skipped_outputs: dict[str, Any]
) -> dict[str, tuple[str, list[model.DatasetCollection]]]:
    """Collect each output of all rounds of every sample into new lists, in round order.

    Returns the collection type of the lists and the list of each sample, by output. Element
    identifiers are the numbers of the rounds. A dataset output gives a ``list``, a collection
    output of type T a ``list:T`` of the rounds' collections. The elements are the rounds' own
    datasets and collections, not copies: deleting or purging one of them affects the element. A
    skipped output is an element too, an expression.json dataset holding null, which a downstream
    step mapping over the list receives. Without rounds the lists are empty, ``list:T`` if the
    skipped first round's output is a collection of type T and a plain ``list`` otherwise.

    Every output is checked before any list is built, so a failure leaves nothing behind.
    """
    assert step.subworkflow
    element_types: dict[str, str | None] = {}
    values_by_label: dict[str, list[list[Any]]] = {}
    for workflow_output in step.subworkflow.workflow_outputs:
        label = subworkflow_output_label(workflow_output)
        values = [[outputs.get(label, NO_REPLACEMENT) for outputs in rounds] for rounds in rounds_by_sample]
        types: set[str | None] = set()
        for rounds in values:
            for index, value in enumerate(rounds):
                if isinstance(value, model.HistoryDatasetAssociation):
                    types.add(None)
                elif isinstance(value, model.HistoryDatasetCollectionAssociation):
                    types.add(value.collection.collection_type)
                else:
                    raise loop_failure(
                        step, f"Loop iteration {index} has no dataset or collection for output '{label}'."
                    )
        if len(types) > 1:
            raise loop_failure(
                step, f"Output '{label}' is a different kind of dataset or collection between iterations."
            )
        if types:
            element_types[label] = types.pop()
        elif isinstance(skipped := skipped_outputs.get(label), model.HistoryDatasetCollectionAssociation):
            element_types[label] = skipped.collection.collection_type
        else:
            element_types[label] = None
        values_by_label[label] = values
    collected = {}
    for label, values in values_by_label.items():
        element_type = element_types[label]
        collection_type = "list" if element_type is None else f"list:{element_type}"
        collected[label] = (
            collection_type,
            [
                _collection(collection_type, [(str(index), _element(value)) for index, value in enumerate(rounds)])
                for rounds in values
            ],
        )
    return collected


def mapped_collection(structure: Any, elements: Iterator[Any], element_type: str | None) -> model.DatasetCollection:
    """Build the collection of one output of all samples, in the structure of the mapped-over collections.

    ``elements`` holds each sample's dataset, or its collection of type ``element_type``.
    """
    collection_type = structure.collection_type_description.collection_type
    return _collection(
        f"{collection_type}:{element_type}" if element_type else collection_type,
        [
            (identifier, next(elements) if child.is_leaf else mapped_collection(child, elements, element_type))
            for identifier, child in structure.children
        ],
    )


def _element(value: Any) -> Any:
    return value.collection if isinstance(value, model.HistoryDatasetCollectionAssociation) else value


def _collection(collection_type: str, elements: list[tuple[str, Any]]) -> model.DatasetCollection:
    collection = model.DatasetCollection(collection_type=collection_type, element_count=len(elements))
    for index, (identifier, element) in enumerate(elements):
        model.DatasetCollectionElement(
            collection=collection, element=element, element_index=index, element_identifier=identifier
        )
    return collection


def output_shown(step: "WorkflowStep", output_name: str) -> bool:
    """Whether a step output is shown: unless its workflow marks outputs and not this one, as the editor hides them."""
    workflow_outputs = list(step.workflow.workflow_outputs) if step.workflow else []
    return not workflow_outputs or any(
        workflow_output.workflow_step is step and workflow_output.output_name == output_name
        for workflow_output in workflow_outputs
    )


def read_inputs(expression: str, inputs: dict[str, Any]) -> dict[str, Any]:
    """Return the inputs that ``expression`` reads, all of them when that can't be told.

    Reading a dataset waits for its job, so an expression gets only those it names.
    """
    if re.search(r"\binputs\b", INPUT_REFERENCE.sub("", expression)):
        return dict(inputs)
    names = {match.group(1) or match.group(2) for match in INPUT_REFERENCE.finditer(expression)}
    if not names <= inputs.keys():
        return dict(inputs)
    return {name: inputs[name] for name in inputs if name in names}


def next_iteration_inputs(
    step: "WorkflowStep",
    loop: WorkflowLoop,
    previous_inputs: dict[str, Any],
    previous_outputs: dict[str, Any],
    evaluate_value_from: Callable[[str, dict[str, Any], Any], Any],
) -> dict[str, Any]:
    """Return the input object of the next iteration from that of the iteration that just ran.

    For each looped input, in the order of CWL v1.3 ``LoopInput``: the output its rule names
    (null without one, null and skipped values passed on), the rule's ``default`` if that value
    is null or skipped, then ``value_from`` with ``self`` bound to the value and ``inputs`` to
    ``previous_inputs``. Inputs without a rule keep their value.
    """
    inputs = dict(previous_inputs)
    for input_name, rule in loop.inputs.items():
        value: Any = None
        if isinstance(rule.output_source, list):
            values = (_previous_output(step, previous_outputs, source) for source in rule.output_source)
            value = _pick_value(step, input_name, rule.pick_value, values)
        elif rule.output_source is not None:
            value = _previous_output(step, previous_outputs, rule.output_source)
        if rule.default is not None and _is_null(value, step):
            value = rule.default
        if rule.value_from is not None:
            value = evaluate_value_from(rule.value_from, previous_inputs, value)
        inputs[input_name] = value
    return inputs


def _previous_output(step: "WorkflowStep", previous_outputs: dict[str, Any], source: str) -> Any:
    if source not in previous_outputs:
        raise output_not_found(step, source)
    value = previous_outputs[source]
    if value is STEP_OUTPUT_DELAYED:
        raise DelayedWorkflowEvaluation(why=f"output [{source}] of the loop has not been created yet", inherited=True)
    return value


def output_not_found(step: "WorkflowStep", output_name: str) -> FailWorkflowEvaluation:
    return FailWorkflowEvaluation(
        why=InvocationFailureOutputNotFound(
            reason=FailureReason.output_not_found,
            workflow_step_id=step.id,
            output_name=output_name,
            dependent_workflow_step_id=step.id,
        )
    )


def _pick_value(step: "WorkflowStep", input_name: str, pick_value: LoopPickValue | None, values: Iterable[Any]) -> Any:
    """Pick the value of several outputs, as CWL ``pickValue`` on a list of sources merged with ``merge_nested``.

    Null is decided as for a pick_value step, so a collection output is never null: the collection
    of a skipped mapped-over branch is picked, where CWL would see null. Values after the one picked are not read.
    """
    non_null = []
    for value in values:
        if not _is_null(value, step):
            non_null.append(value)
            if pick_value != LoopPickValue.the_only_non_null:
                break
    if not non_null:
        raise loop_failure(step, f"Loop input '{input_name}': every output it is fed from is null.")
    if pick_value == LoopPickValue.the_only_non_null and len(non_null) > 1:
        raise loop_failure(
            step,
            f"Loop input '{input_name}': more than one output it is fed from is not null, the_only_non_null needs one.",
        )
    return non_null[0]


def _is_null(value: Any, step: "WorkflowStep") -> bool:
    # A skipped job's outputs are expression.json datasets holding null, as for a pick_value step. An output that
    # an inner loop is still to fill in may become a copy of one.
    if (
        isinstance(value, model.HistoryDatasetAssociation)
        and value.is_pending_or_paused
        and (value.extension == "expression.json" or value.is_unfilled_loop_output)
    ):
        raise DelayedWorkflowEvaluation(dependencies=dataset_dependencies(value))
    return value is None or is_null_or_skipped(value, step)


def check_feedback(
    step: "WorkflowStep", loop: WorkflowLoop, first_inputs: dict[str, Any], next_inputs: dict[str, Any]
) -> None:
    """Refuse fed-back values the next iteration cannot take.

    A dataset collection input must get a collection, other inputs must not, and a fed-back
    collection must keep the collection type, the element identifiers and their order of the
    first iteration's collection. Null and skipped values are passed on.
    """
    assert step.subworkflow
    subworkflow_inputs = {input_step.label: input_step for input_step in step.subworkflow.input_steps}
    for input_name, rule in loop.inputs.items():
        value = next_inputs[input_name]
        if value is None or value is NO_REPLACEMENT:
            continue
        is_collection = isinstance(value, model.HistoryDatasetCollectionAssociation)
        if subworkflow_inputs[input_name].type == "data_collection_input" and not is_collection:
            raise loop_failure(
                step, f"Loop input '{input_name}' takes a dataset collection, output '{rule.output_source}' is not one."
            )
        if subworkflow_inputs[input_name].type != "data_collection_input" and is_collection:
            raise loop_failure(
                step,
                f"Loop input '{input_name}' does not take a dataset collection, output '{rule.output_source}' is one.",
            )
        first_value = first_inputs.get(input_name)
        if is_collection and isinstance(first_value, model.HistoryDatasetCollectionAssociation):
            wait_for_elements(value, step.id, step.id)
            if _collection_shape(value.collection) != _collection_shape(first_value.collection):
                raise loop_failure(
                    step,
                    f"Loop input '{input_name}' must keep its collection type, element identifiers and their order.",
                )


def _collection_shape(collection: model.DatasetCollection) -> tuple[Any, ...]:
    return (
        collection.collection_type,
        tuple(
            (
                element.element_identifier,
                _collection_shape(element.child_collection) if element.child_collection else None,
            )
            for element in collection.elements
        ),
    )
