import pytest

from galaxy.model.dataset_collections.structure import (
    get_structure,
    Tree,
    UninitializedTree,
)
from galaxy.model.dataset_collections.type_description import CollectionTypeDescriptionFactory
from .test_matching import (
    list_instance,
    list_of_lists_instance,
    list_of_paired_and_unpaired_instance,
    list_paired_instance,
    pair_instance,
)

factory = CollectionTypeDescriptionFactory()


def test_get_structure_simple():
    paired_type_description = factory.for_collection_type("paired")
    tree = get_structure(pair_instance().collection, paired_type_description)
    assert isinstance(tree, Tree)
    assert len(tree.children) == 2
    assert tree.children[0][0] == "left"  # why not forward?
    assert tree.children[0][1].is_leaf


def test_get_structure_list_paired_over_paired():
    paired_type_description = factory.for_collection_type("list:paired")
    tree = get_structure(list_paired_instance().collection, paired_type_description, "paired")
    assert tree.collection_type_description.collection_type == "list"
    assert isinstance(tree, Tree)
    assert len(tree.children) == 3
    assert tree.children[0][0] == "data1"
    assert tree.children[0][1].is_leaf


def test_get_structure_list_of_lists():
    list_of_lists_type_description = factory.for_collection_type("list:list")
    tree = get_structure(list_of_lists_instance().collection, list_of_lists_type_description)
    assert tree.collection_type_description.collection_type == "list:list"
    assert isinstance(tree, Tree)
    assert len(tree.children) == 2
    assert tree.children[0][0] == "outer1"
    assert not tree.children[0][1].is_leaf


def test_get_structure_list_of_lists_over_list():
    list_of_lists_type_description = factory.for_collection_type("list:list")
    tree = get_structure(list_of_lists_instance().collection, list_of_lists_type_description, "list")
    assert tree.collection_type_description.collection_type == "list"
    assert isinstance(tree, Tree)
    assert len(tree.children) == 2
    assert tree.children[0][0] == "outer1"
    assert tree.children[0][1].is_leaf


def test_get_structure_list_paired_or_unpaired():
    list_pair_or_unpaired_description = factory.for_collection_type("list:paired_or_unpaired")
    tree = get_structure(list_of_paired_and_unpaired_instance().collection, list_pair_or_unpaired_description)
    assert tree.collection_type_description.collection_type == "list:paired_or_unpaired"
    assert isinstance(tree, Tree)
    assert len(tree.children) == 2
    assert tree.children[0][0] == "el1"
    assert not tree.children[0][1].is_leaf


def test_get_structure_list_paired_or_unpaired_over_paired_or_unpaired():
    list_pair_or_unpaired_description = factory.for_collection_type("list:paired_or_unpaired")
    tree = get_structure(
        list_of_paired_and_unpaired_instance().collection, list_pair_or_unpaired_description, "paired_or_unpaired"
    )
    assert tree.collection_type_description.collection_type == "list"
    assert isinstance(tree, Tree)
    assert len(tree.children) == 2
    assert tree.children[0][0] == "el1"
    assert tree.children[0][1].is_leaf


def test_tree_compatible_shape_sample_sheet_list_symmetric():
    """Tree.compatible_shape must be symmetric and shape-only.

    By the time matching runs (matching.py:65, execute.py:575) both sides
    have already passed connection-time edge validation. Two collections
    of equal shape and cardinality must match regardless of which sibling
    input was processed first as ``linked_structure``.
    """
    sample_sheet_td = factory.for_collection_type("sample_sheet")
    list_td = factory.for_collection_type("list")
    ss_tree = get_structure(list_instance(collection_type="sample_sheet").collection, sample_sheet_td)
    list_tree = get_structure(list_instance(collection_type="list").collection, list_td)
    assert ss_tree.compatible_shape(list_tree)
    assert list_tree.compatible_shape(ss_tree)


def test_tree_compatible_shape_sample_sheet_paired_list_paired_symmetric():
    """Same symmetry one rank deeper."""
    ss_paired_td = factory.for_collection_type("sample_sheet:paired")
    list_paired_td = factory.for_collection_type("list:paired")
    ss = list_paired_instance()
    ss.collection.collection_type = "sample_sheet:paired"
    ss_tree = get_structure(ss.collection, ss_paired_td)
    list_tree = get_structure(list_paired_instance().collection, list_paired_td)
    assert ss_tree.compatible_shape(list_tree)
    assert list_tree.compatible_shape(ss_tree)


def test_get_structure_list_of_lists_over_single_datasests():
    list_of_lists_type_description = factory.for_collection_type("list:list")
    tree = get_structure(list_of_lists_instance().collection, list_of_lists_type_description, "single_datasets")
    assert tree.collection_type_description.collection_type == "list:list"
    assert isinstance(tree, Tree)
    assert len(tree.children) == 2
    assert tree.children[0][0] == "outer1"
    assert not tree.children[0][1].is_leaf


def test_walking_a_nested_structure():
    paired_and_unpaired = list_of_paired_and_unpaired_instance().collection
    tree = get_structure(paired_and_unpaired, factory.for_collection_type("list:paired_or_unpaired"))
    assert tree.rank == 2
    assert list(tree.walk_coordinates()) == [(0, 0), (0, 1), (1, 0)]
    elements = [
        elements["input"].element_identifier for elements in tree.walk_collections({"input": paired_and_unpaired})
    ]
    assert elements == ["forward", "reverse", "unpaired"]


def test_unenumerated_tree_of_another_type_is_not_compatible():
    unenumerated_pair = UninitializedTree(factory.for_collection_type("paired"))
    enumerated_list = get_structure(list_instance().collection, factory.for_collection_type("list"))
    assert not enumerated_list.compatible_shape(unenumerated_pair)


def test_unenumerated_tree_rejects_element_queries():
    """Cardinality, walking and shape need known children; asking anyway is a programming error."""
    uninitialized = UninitializedTree(factory.for_collection_type("list"))
    enumerated = get_structure(list_instance().collection, factory.for_collection_type("list"))
    with pytest.raises(NotImplementedError, match="children are not known"):
        _ = len(uninitialized)
    with pytest.raises(NotImplementedError, match="children are not known"):
        next(uninitialized.walk_collections({}))
    with pytest.raises(NotImplementedError, match="children are not known"):
        uninitialized.compatible_shape(enumerated)
    with pytest.raises(NotImplementedError, match="children are not known"):
        enumerated.compatible_shape(uninitialized)


def test_refines_compares_the_shared_outer_levels():
    list_of_pairs = get_structure(list_paired_instance().collection, factory.for_collection_type("list:paired"))
    three = get_structure(list_instance(ids=["1", "2", "3"]).collection, factory.for_collection_type("list"))
    two = get_structure(list_instance(ids=["1", "2"]).collection, factory.for_collection_type("list"))
    assert list_of_pairs.refines(three)
    assert list_of_pairs.refines(list_of_pairs)
    assert not list_of_pairs.refines(two)
    assert not three.refines(list_of_pairs)


def test_refines_compares_types_if_children_are_unknown():
    list_of_pairs = UninitializedTree(factory.for_collection_type("list:paired"))
    assert list_of_pairs.refines(UninitializedTree(factory.for_collection_type("list")))
    assert not list_of_pairs.refines(UninitializedTree(factory.for_collection_type("paired")))
