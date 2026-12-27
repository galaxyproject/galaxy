from typing import (
    Any,
    cast,
)

import pytest

from galaxy import model
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.model import (
    WorkflowStep,
    WorkflowStepConnection,
)
from galaxy.model.dataset_collections.mapping_axes import (
    AxisLevels,
    InputBinding,
    MappingAxis,
    WhenValues,
)
from galaxy.model.dataset_collections.mapping_axis_ids import LiteralAxisId
from galaxy.model.dataset_collections.matching import (
    CollectionsToMatch,
    MatchingCollections,
)
from galaxy.model.dataset_collections.structure import get_structure
from galaxy.model.dataset_collections.type_description import CollectionTypeDescriptionFactory
from galaxy.util.bunch import Bunch
from galaxy.workflow.map_over import MapOverPlanner
from galaxy.workflow.modules import InputDescription
from galaxy.workflow.run import WorkflowProgress

TYPE_DESCRIPTION_FACTORY = CollectionTypeDescriptionFactory()
DATASET_INPUT = InputDescription(name="input", label="input", input_type="dataset", multiple=False)
MULTIPLE_DATASETS_INPUT = InputDescription(name="input", label="input", input_type="dataset", multiple=True)


def _collection(collection_type: str, elements: dict[str, Any]) -> model.DatasetCollection:
    """Build a transient collection, with a dict for each nested collection and None for each dataset."""
    collection = model.DatasetCollection(collection_type=collection_type)
    for index, (identifier, children) in enumerate(elements.items()):
        if children is None:
            element: Any = model.HistoryDatasetAssociation(name=identifier)
        else:
            element = _collection(collection_type.split(":", 1)[1], children)
        model.DatasetCollectionElement(
            collection=collection, element=element, element_identifier=identifier, element_index=index
        )
    return collection


def _hdca(collection_type: str, elements: dict[str, Any]) -> model.HistoryDatasetCollectionAssociation:
    return model.HistoryDatasetCollectionAssociation(collection=_collection(collection_type, elements))


def _list(size: int) -> model.HistoryDatasetCollectionAssociation:
    return _hdca("list", {f"element{index}": None for index in range(size)})


def _nested_list(*sizes: int) -> model.HistoryDatasetCollectionAssociation:
    """A list of lists with these numbers of elements."""
    return _hdca(
        "list:list",
        {f"outer{index}": {f"inner{index}": None for index in range(size)} for index, size in enumerate(sizes)},
    )


def _map_over(
    hdca: model.HistoryDatasetCollectionAssociation, subcollection_type: str | None = None
) -> MatchingCollections:
    collections_to_match = CollectionsToMatch()
    collections_to_match.add(
        "input", hdca, subcollection_type=subcollection_type, axis_id=LiteralAxisId(value="subworkflow")
    )
    matched = MatchingCollections.for_collections(collections_to_match, TYPE_DESCRIPTION_FACTORY)
    assert matched
    return matched


def _plan_in_subworkflow(
    outer: MatchingCollections,
    data: model.HistoryDatasetCollectionAssociation,
    input_description: InputDescription,
    along_outer: bool = True,
    output_axes: tuple[MappingAxis, ...] | None = None,
) -> MatchingCollections | None:
    """Plan a step with one input, connected to ``data``, in a subworkflow invocation mapped over ``outer``.

    ``data`` is an input of the subworkflow, and ``along_outer`` says whether that is mapped over. With
    ``output_axes`` it is the output of an earlier step in the subworkflow, created along those axes.
    """
    inherited_levels = outer.bindings["input"].levels if along_outer else ()
    source_step = WorkflowStep()
    source_step.id = 1
    step = WorkflowStep()
    connection = WorkflowStepConnection()
    connection.output_step = source_step
    connection.output_name = "output"
    connection.input_step_input = step.get_or_add_input(input_description["name"])
    collection_manager = Bunch(
        collection_type_descriptions=TYPE_DESCRIPTION_FACTORY,
        match_collections=lambda to_match: MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY),
    )
    trans = cast(ProvidesHistoryContext, Bunch(app=Bunch(dataset_collection_manager=collection_manager)))
    progress = cast(
        WorkflowProgress,
        Bunch(
            subworkflow_collection_info=outer,
            workflow_invocation=Bunch(id=1),
            inherited_input_levels={} if output_axes else {source_step.id: inherited_levels},
            mapping_axes_for_output=lambda step_id, output_name, hydrator: output_axes,
            replacement_for_input=lambda trans, step, input_dict: data,
        ),
    )
    return MapOverPlanner(trans).plan_map_over(progress, step, [input_description])


def _when_values_in_subworkflow(
    outer_hdca: model.HistoryDatasetCollectionAssociation,
    outer_when_values: WhenValues,
    data: model.HistoryDatasetCollectionAssociation,
    input_description: InputDescription = DATASET_INPUT,
    along_outer: bool = True,
) -> WhenValues:
    """The ``when`` value of each execution of a step in a conditional subworkflow mapped over ``outer_hdca``."""
    outer = _map_over(outer_hdca)
    outer.when_values = outer_when_values
    plan = _plan_in_subworkflow(outer, data, input_description, along_outer)
    assert plan
    return [when_value for _elements, when_value in plan.slice_collections()]


def test_nested_collection_in_empty_subworkflow_map_over_has_no_slices():
    empty = _hdca("list:list:paired", {})
    tool_input = InputDescription(
        name="input", label="input", input_type="dataset_collection", multiple=False, collection_types=["paired"]
    )
    plan = _plan_in_subworkflow(_map_over(empty, "paired"), empty, tool_input)
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list:list"
    assert list(plan.slice_collections()) == []


def test_unmapped_collection_in_empty_subworkflow_map_over_is_not_mapped_over():
    outer = _map_over(_hdca("list", {}))
    unmapped = _hdca("list:list", {"outer1": {"inner1": None}, "outer2": {"inner1": None}})
    subworkflow_input = InputDescription(
        name="input", label="input", input_type="dataset_collection", multiple=False, collection_type="list:list"
    )
    plan = _plan_in_subworkflow(outer, unmapped, subworkflow_input, along_outer=False)
    assert plan
    assert list(plan.slice_collections()) == []


def test_when_values_of_nested_list_follow_its_elements():
    data = _nested_list(2, 3)
    when_values: WhenValues = [True, False, False, True, False]
    assert _when_values_in_subworkflow(data, when_values, data) == when_values


def test_when_value_covers_every_deeper_element():
    assert _when_values_in_subworkflow(_list(2), [True, False], _nested_list(2, 3)) == [True, True, False, False, False]


def test_when_value_of_element_that_is_an_empty_list():
    assert _when_values_in_subworkflow(_list(3), [True, True, False], _nested_list(1, 0, 2)) == [True, False, False]


def test_step_consuming_an_inner_list_runs_for_every_subworkflow_execution():
    """The subworkflow runs per dataset, so the step sees each inner list once for every dataset in it."""
    data = _nested_list(2, 1)
    outer = _map_over(data)
    outer.when_values = [True, False, True]
    outer.bindings["input"] = InputBinding(data, (AxisLevels(0, 0, 1),))
    plan = _plan_in_subworkflow(outer, data, MULTIPLE_DATASETS_INPUT)
    assert plan
    assert [
        (elements["input"].element_identifier, when_value) for elements, when_value in plan.slice_collections()
    ] == [
        ("outer0", True),
        ("outer0", False),
        ("outer1", True),
    ]


@pytest.mark.parametrize("outer_size, inner_size", [(2, 3), (3, 2)])
def test_unrelated_list_is_mapped_over_in_every_subworkflow_execution(outer_size, inner_size):
    when_values: WhenValues = [index == 0 for index in range(outer_size)]
    expected = [when_value for when_value in when_values for _ in range(inner_size)]
    outer_list, inner_list = _list(outer_size), _list(inner_size)
    assert _when_values_in_subworkflow(outer_list, when_values, inner_list, along_outer=False) == expected


def test_subworkflow_input_that_is_mapped_over_to_datasets_gives_each_execution_one_dataset():
    data = _nested_list(2, 1)
    plan = _plan_in_subworkflow(_map_over(data), data, MULTIPLE_DATASETS_INPUT)
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list:list"
    assert [elements["input"].element_identifier for elements, _when_value in plan.slice_collections()] == [
        "inner0",
        "inner1",
        "inner0",
    ]


@pytest.mark.parametrize("size", [0, 2])
def test_unrelated_list_is_consumed_whole_in_every_subworkflow_execution(size):
    plan = _plan_in_subworkflow(_map_over(_list(size)), _list(3), MULTIPLE_DATASETS_INPUT, along_outer=False)
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list"
    assert [elements for elements, _when_value in plan.slice_collections()] == [{}] * size


@pytest.mark.parametrize("types", [{"collection_type": "paired"}, {"collection_types": ["paired"]}])
def test_step_consumes_the_pair_of_its_subworkflow_execution(types):
    pairs = _hdca("list:paired", {name: {"forward": None, "reverse": None} for name in ("a", "b")})
    paired_input = InputDescription(
        name="input", label="input", input_type="dataset_collection", multiple=False, **types
    )
    plan = _plan_in_subworkflow(_map_over(pairs, "paired"), pairs, paired_input)
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list"
    assert [elements["input"].element_identifier for elements, _when_value in plan.slice_collections()] == ["a", "b"]


def test_step_maps_over_the_pair_of_its_subworkflow_execution():
    """The subworkflow is mapped over the datasets with another input, and takes each pair whole with this one."""
    pairs = _hdca("list:paired", {"a": {"forward": None, "reverse": None}})
    outer = _map_over(pairs)
    outer.bindings["input"] = InputBinding(pairs, (AxisLevels(0, 0, 1),))
    plan = _plan_in_subworkflow(outer, pairs, DATASET_INPUT)
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list:paired:paired"
    assert [elements["input"].element_identifier for elements, _when_value in plan.slice_collections()] == [
        "forward",
        "reverse",
        "forward",
        "reverse",
    ]


def test_ragged_output_of_an_earlier_step_is_consumed_whole():
    """The axis was refined for the earlier step, but this step runs once per subworkflow execution."""
    outer = _map_over(_list(2))
    ragged = _nested_list(3, 1)
    structure = get_structure(ragged.collection, TYPE_DESCRIPTION_FACTORY.for_collection_type("list:list"))
    refined_axis = MappingAxis(structure, outer.mapping_axes[0].id)
    plan = _plan_in_subworkflow(outer, ragged, MULTIPLE_DATASETS_INPUT, output_axes=(refined_axis,))
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list"
    assert [elements["input"].element_identifier for elements, _when_value in plan.slice_collections()] == [
        "outer0",
        "outer1",
    ]
