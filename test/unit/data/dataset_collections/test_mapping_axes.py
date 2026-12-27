import pytest

from galaxy.model.dataset_collections.mapping_axes import (
    MappingAxis,
    MappingPlan,
)
from galaxy.model.dataset_collections.matching import (
    CollectionsToMatch,
    MatchingCollections,
)
from galaxy.model.dataset_collections.structure import UninitializedTree
from .test_matching import (
    collection_element,
    collection_instance,
    list_instance,
    TYPE_DESCRIPTION_FACTORY,
)


def nested_list_instance(elements):
    """A list of lists with these element identifiers."""
    return collection_instance(
        "list:list",
        [
            collection_element(
                identifier, collection_instance("list", list_instance(ids=ids).collection.elements).collection
            )
            for identifier, ids in elements.items()
        ],
    )


def map_over(linked=None, unlinked=None) -> MatchingCollections:
    """Plan mapping an execution over collections, by input name."""
    to_match = CollectionsToMatch()
    for input_name, collection in (linked or {}).items():
        to_match.add(input_name, collection)
    for input_name, collection in (unlinked or {}).items():
        to_match.add(input_name, collection, linked=False)
    plan = MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)
    assert plan
    return plan


def selected(plan: MappingPlan, *input_names: str):
    """The identifiers of the elements that each execution selects from the inputs."""
    return [
        tuple(elements[input_name].element_identifier for input_name in input_names)
        for elements, _when_value in plan.slice_collections()
    ]


def when_values(plan: MappingPlan):
    return [when_value for _elements, when_value in plan.slice_collections()]


def collection_type(plan: MappingPlan):
    return plan.structure.collection_type_description.collection_type


def test_linked_inputs_share_an_axis():
    plan = map_over(linked={"a": list_instance(ids=["a1", "a2"]), "b": list_instance(ids=["b1", "b2"])})
    assert len(plan.mapping_axes) == 1
    assert selected(plan, "a", "b") == [("a1", "b1"), ("a2", "b2")]
    assert collection_type(plan) == "list"


def test_unlinked_input_has_an_outer_axis_of_its_own():
    plan = map_over(
        linked={"a": list_instance(ids=["a1", "a2", "a3"]), "b": list_instance(ids=["b1", "b2", "b3"])},
        unlinked={"x": list_instance(ids=["x1", "x2"])},
    )
    assert len(plan.mapping_axes) == 2
    assert selected(plan, "x", "a", "b") == [
        ("x1", "a1", "b1"),
        ("x1", "a2", "b2"),
        ("x1", "a3", "b3"),
        ("x2", "a1", "b1"),
        ("x2", "a2", "b2"),
        ("x2", "a3", "b3"),
    ]
    assert collection_type(plan) == "list:list"


def test_nested_collection_is_one_axis():
    plan = map_over(linked={"a": nested_list_instance({"X": ["x1", "x2"], "Y": ["y1"]})})
    (axis,) = plan.mapping_axes
    assert axis.rank == 2
    assert list(axis.coordinates()) == [(0, 0), (0, 1), (1, 0)]
    assert selected(plan, "a") == [("x1",), ("x2",), ("y1",)]


def test_executions_are_in_the_order_of_the_output_structure():
    plan = map_over(
        linked={"a": nested_list_instance({"X": ["x1", "x2"], "Y": ["y1"]})},
        unlinked={"b": list_instance(ids=["b1", "b2"])},
    )
    leaves = [tuple(index for coordinate in execution for index in coordinate) for execution in plan.executions()]
    assert leaves == list(plan.structure.walk_coordinates())


def test_empty_axis_has_no_executions():
    plan = map_over(linked={"a": list_instance(ids=[])}, unlinked={"b": list_instance(ids=["b1", "b2"])})
    assert list(plan.slice_collections()) == []
    assert collection_type(plan) == "list:list"


@pytest.mark.parametrize("empty_first", [True, False])
def test_empty_axis_with_an_unenumerated_axis_has_no_executions(empty_first):
    (empty,) = map_over(linked={"a": list_instance(ids=[])}).mapping_axes
    unenumerated = MappingAxis(UninitializedTree(TYPE_DESCRIPTION_FACTORY.for_collection_type("paired")))
    plan = MappingPlan([empty, unenumerated] if empty_first else [unenumerated, empty])
    assert list(plan.slice_collections()) == []


def test_one_when_value_per_execution():
    plan = map_over(linked={"a": nested_list_instance({"X": ["x1", "x2"], "Y": ["y1"]})})
    assert when_values(plan) == [None, None, None]
    assert when_values(plan.with_when_values([True, False, True])) == [True, False, True]


def test_single_when_value_applies_to_every_execution():
    plan = map_over(linked={"a": list_instance(ids=["a1", "a2"])})
    assert when_values(plan.with_when_values([False])) == [False, False]


def test_wrong_number_of_when_values_is_an_error():
    plan = map_over(linked={"a": list_instance(ids=["a1", "a2"])})
    with pytest.raises(ValueError):
        when_values(plan.with_when_values([True, False, True]))


def test_setting_when_values_leaves_the_original_plan_alone():
    plan = map_over(linked={"a": list_instance(ids=["a1", "a2"])})
    plan.with_when_values([False])
    assert when_values(plan) == [None, None]
