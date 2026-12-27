import pytest

from galaxy.exceptions import MessageException
from galaxy.model.dataset_collections.mapping_axes import (
    AxisLevels,
    InputBinding,
    MappingAxis,
    MappingPlan,
)
from galaxy.model.dataset_collections.mapping_axis_ids import (
    AxisComponent,
    LiteralAxisId,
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

LIST = LiteralAxisId(value="list")
OTHER_LIST = LiteralAxisId(value="other list")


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


def map_over(linked=None, unlinked=None, axis_id=None) -> MatchingCollections:
    """Plan mapping over collections, by input name. ``axis_id`` is the identity of the linked axis."""
    to_match = CollectionsToMatch()
    for input_name, collection in (linked or {}).items():
        to_match.add(input_name, collection, axis_id=axis_id)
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


def test_linked_inputs_cannot_have_different_axis_ids():
    to_match = CollectionsToMatch()
    to_match.add("a", list_instance(), axis_id=LIST)
    to_match.add("b", list_instance(), axis_id=OTHER_LIST)
    with pytest.raises(MessageException, match="Cannot match collection types"):
        MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)


def test_nested_plan_runs_in_every_outer_execution():
    outer = map_over(linked={"x": list_instance(ids=["x1", "x2"])}).with_when_values([True, False])
    nested = map_over(linked={"a": list_instance(ids=["a1", "a2", "a3"])}).nested_in(outer)
    assert len(nested.mapping_axes) == 2
    assert selected(nested, "a") == [("a1",), ("a2",), ("a3",)] * 2
    assert when_values(nested) == [True, True, True, False, False, False]
    assert collection_type(nested) == "list:list"


def test_axis_with_the_id_of_an_outer_axis_is_that_axis():
    source = list_instance(ids=["a1", "a2"])
    outer = map_over(linked={"x": source}, axis_id=LIST).with_when_values([True, False])
    nested = map_over(linked={"a": source}, axis_id=LIST).nested_in(outer)
    assert len(nested.mapping_axes) == 1
    assert selected(nested, "a") == [("a1",), ("a2",)]
    assert when_values(nested) == [True, False]


@pytest.mark.parametrize("axis_id", [None, OTHER_LIST])
def test_axis_without_the_id_of_an_outer_axis_is_independent(axis_id):
    """Even over the same collection, which can be connected to unrelated inputs."""
    source = list_instance(ids=["a1", "a2"])
    outer = map_over(linked={"x": source}, axis_id=LIST)
    nested = map_over(linked={"a": source}, axis_id=axis_id).nested_in(outer)
    assert len(nested.mapping_axes) == 2
    assert selected(nested, "a") == [("a1",), ("a2",)] * 2


def test_plan_without_inputs_nests_as_the_outer_executions():
    outer = map_over(linked={"x": list_instance(ids=["x1", "x2"])}).with_when_values([True, False])
    nested = MatchingCollections().nested_in(outer)
    assert nested.bindings == {}
    assert when_values(nested) == [True, False]


def test_step_over_the_outer_levels_of_an_axis_repeats_elements():
    source = nested_list_instance({"X": ["x1", "x2"], "Y": ["y1"]})
    outer = map_over(linked={"x": source}, axis_id=LIST)
    to_match = CollectionsToMatch()
    to_match.add("whole_inner_list", source, subcollection_type="list", axis_id=LIST)
    step = MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)
    assert step
    nested = step.nested_in(outer)
    assert len(nested.mapping_axes) == 1
    assert selected(nested, "whole_inner_list") == [("X",), ("X",), ("Y",)]


@pytest.mark.parametrize(
    "outer, step",
    [
        (nested_list_instance({"X": ["x1"], "Y": ["y1"]}), list_instance(ids=["X", "Y", "Z"])),
        (nested_list_instance({"X": ["x1", "x2"]}), nested_list_instance({"X": ["x1"]})),
        (list_instance(ids=["X"]), nested_list_instance({"X": ["x1"]})),
    ],
    ids=["extra element", "extra inner element", "more levels than the outer axis"],
)
def test_same_axis_with_a_different_shape_is_rejected(outer, step):
    with pytest.raises(MessageException, match="Cannot match collection types"):
        map_over(linked={"a": step}, axis_id=LIST).nested_in(map_over(linked={"x": outer}, axis_id=LIST))


def test_refined_axis_repeats_what_the_original_axis_selected():
    letters = list_instance(ids=["X", "Y"])
    split = nested_list_instance({"X": ["x1", "x2"], "Y": ["y1", "y2", "y3"]})
    plan = map_over(linked={"letter": letters}, axis_id=LIST).with_when_values([True, False])

    refined = plan.refine_axis(LIST, map_over(linked={"split": split}).structure)

    assert collection_type(refined) == "list:list"
    assert selected(refined, "letter") == [("X",), ("X",), ("Y",), ("Y",), ("Y",)]
    assert when_values(refined) == [True, True, False, False, False]
    assert selected(plan, "letter") == [("X",), ("Y",)]


def test_refining_an_axis_between_others():
    outer_axis, linked_axis = map_over(
        linked={"a": list_instance(ids=["a1", "a2"])},
        unlinked={"x": list_instance(ids=["X", "Y"])},
        axis_id=LIST,
    ).mapping_axes
    plan = MappingPlan([linked_axis, outer_axis], when_values=[True, False, False, True])
    split = map_over(linked={"split": nested_list_instance({"X": ["x1", "x2"], "Y": ["y1"]})}).structure
    assert when_values(plan.refine_axis(LIST, split)) == [True, False, True, False, False, True]


def test_refined_axis_can_have_an_element_without_deeper_elements():
    plan = map_over(linked={"letter": list_instance(ids=["X", "Y"])}, axis_id=LIST).with_when_values([True, False])
    split = map_over(linked={"split": nested_list_instance({"X": [], "Y": ["y1"]})}).structure
    refined = plan.refine_axis(LIST, split)
    assert selected(refined, "letter") == [("Y",)]
    assert when_values(refined) == [False]


def test_refining_an_empty_axis():
    plan = map_over(linked={"letter": list_instance(collection_type="list", ids=[])}, axis_id=LIST)
    refined = plan.refine_axis(LIST, map_over(linked={"split": nested_list_instance({})}).structure)
    assert list(refined.slice_collections()) == []
    assert collection_type(refined) == "list:list"


def test_refinement_without_all_the_original_elements_is_rejected():
    plan = map_over(linked={"letter": list_instance(ids=["X", "Y"])}, axis_id=LIST)
    split = map_over(linked={"split": nested_list_instance({"X": ["x1", "x2"]})}).structure
    with pytest.raises(MessageException, match="Cannot match collection types"):
        plan.refine_axis(LIST, split)


def test_input_bound_to_several_axes():
    source = nested_list_instance({"X": ["x1", "x2"], "Y": ["y1", "y2"]})
    outer = map_over(unlinked={"a": list_instance(ids=["a1", "a2"])}, linked={"b": list_instance(ids=["b1", "b2"])})
    levels = (AxisLevels(axis_index=0, start=0, stop=1), AxisLevels(axis_index=1, start=0, stop=1))
    plan = MappingPlan(outer.mapping_axes, {"a": InputBinding(source, levels)})
    assert selected(plan, "a") == [("x1",), ("x2",), ("y1",), ("y2",)]


def test_axis_is_its_own_component():
    assert MappingAxis(map_over(linked={"a": list_instance()}).structure).components == ()
    (axis,) = map_over(linked={"a": nested_list_instance({"X": ["x1"]})}, axis_id=LIST).mapping_axes
    assert axis.components == (AxisComponent(id=LIST, path_start=0, path_stop=2),)


def test_component_found_again_with_more_levels_replaces_the_old_one():
    structure = map_over(linked={"a": nested_list_instance({"X": ["x1"]})}).structure
    components = [
        AxisComponent(id=axis_id, path_start=0, path_stop=stop)
        for axis_id, stop in [(OTHER_LIST, 2), (OTHER_LIST, 1), (LIST, 1)]
    ]
    axis = MappingAxis(structure, LIST, tuple(components))
    assert axis.component(LIST) == AxisComponent(id=LIST, path_start=0, path_stop=2)
    assert axis.component(OTHER_LIST) == AxisComponent(id=OTHER_LIST, path_start=0, path_stop=2)
    assert len(axis.components) == 2
