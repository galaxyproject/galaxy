import pytest

from galaxy.exceptions import MessageException
from galaxy.model.dataset_collections import (
    matching,
    query,
    registry,
    structure,
    type_description,
)

TYPE_REGISTRY = registry.DatasetCollectionTypesRegistry()
TYPE_DESCRIPTION_FACTORY = type_description.CollectionTypeDescriptionFactory(TYPE_REGISTRY)


def test_pairs_match():
    assert_can_match(pair_instance(), pair_instance())


def test_lists_of_same_cardinality_match():
    assert_can_match(list_instance(), list_instance())


def test_nested_lists_match():
    nested_list = nested_list = example_list_of_paired_datasets()
    assert_can_match(nested_list, nested_list)


def test_different_types_cannot_match():
    assert_cannot_match(list_instance(), pair_instance())
    assert_cannot_match(pair_instance(), list_instance())


def test_lists_of_different_cardinality_do_not_match():
    list_1 = list_instance(ids=["data1", "data2"])
    list_2 = list_instance(ids=["data1", "data2", "data3"])
    assert_cannot_match(list_1, list_2)
    assert_cannot_match(list_2, list_1)


@pytest.mark.parametrize("other_type", ["list", "list:paired", "list:list"])
@pytest.mark.parametrize("empty_first", [True, False])
def test_empty_list_does_not_match_other_structure(other_type, empty_first):
    empty_list = list_instance(ids=[])
    # A list with elements, or a nested collection that is empty as well.
    other = list_instance() if other_type == "list" else collection_instance(other_type, [])
    items = (empty_list, other) if empty_first else (other, empty_list)
    with pytest.raises(MessageException, match="Cannot match collection types"):
        matching.MatchingCollections.for_collections(build_collections_to_match(*items), TYPE_DESCRIPTION_FACTORY)


def test_empty_lists_match():
    assert_can_match(list_instance(ids=[]), list_instance(ids=[]))


def test_valid_collection_subcollection_matching():
    flat_list = list_instance(ids=["data1", "data2", "data3"])
    nested_list = example_list_of_paired_datasets()
    assert_cannot_match(flat_list, nested_list)
    assert_cannot_match(nested_list, flat_list)
    assert_can_match((nested_list, "paired"), flat_list)


# Sibling matching is symmetric: paired and paired_or_unpaired can be
# zipped under a common map-over regardless of arrival order. The
# substitution-rejection sentiment (paired_or_unpaired cannot be
# substituted *where paired is required*) is a connection-time concern
# tested in test_type_descriptions.py::test_paired_accepts_relation.
def test_paired_and_paired_or_unpaired_match_symmetric():
    paired = pair_instance()
    optional_paired = paired_or_unpaired_pair_instance()
    assert_can_match(optional_paired, paired)
    assert_can_match(paired, optional_paired)


def test_paired_or_unpaired_with_one_element_rejected_against_paired():
    """Cardinality safety: 1-element paired_or_unpaired cannot zip with 2-element paired."""
    paired = pair_instance()
    one_element_optional = collection_instance(
        collection_type="paired_or_unpaired",
        elements=[hda_element("unpaired")],
    )
    assert_cannot_match(paired, one_element_optional)
    assert_cannot_match(one_element_optional, paired)


def test_structure_of_empty_list_is_empty_tree():
    """Mapping over an empty list still has a structure, so it can produce an empty output collection."""
    to_match = build_collections_to_match(list_instance(ids=[]))
    matched = matching.MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)
    assert matched is not None
    mapped_structure = matched.structure
    assert isinstance(mapped_structure, structure.Tree)
    assert mapped_structure.children == []
    assert mapped_structure.collection_type_description.collection_type == "list"


def test_structure_of_unenumerated_collection():
    """A collection mapped over its own type gives an unenumerated structure of that type."""
    to_match = build_collections_to_match((pair_instance(), "paired"))
    matched = matching.MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)
    assert matched is not None
    mapped_structure = matched.structure
    assert isinstance(mapped_structure, structure.UninitializedTree)
    assert mapped_structure.collection_type_description.collection_type == "paired"


def test_query_can_match_list_to_list():
    flat_list = list_instance(ids=["data1", "data2", "data3"])
    q = query.HistoryQuery.from_collection_types(["list"], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(flat_list) is False
    assert q.direct_match(flat_list) is True


def test_query_can_match_list_of_paireds_to_paired():
    list_of_paired_datasets = example_list_of_paired_datasets()
    q = query.HistoryQuery.from_collection_types(["paired"], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(list_of_paired_datasets).collection_type == "paired"


def test_query_can_match_list_of_lists_to_paired():
    list_of_lists = example_list_of_lists()
    q = query.HistoryQuery.from_collection_types(["paired"], TYPE_DESCRIPTION_FACTORY)
    assert not q.can_map_over(list_of_lists)
    assert not q.direct_match(list_of_lists)


def test_query_can_match_list_of_lists_to_list():
    list_of_lists = example_list_of_lists()
    q = query.HistoryQuery.from_collection_types(["list"], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(list_of_lists).collection_type == "list"
    assert not q.direct_match(list_of_lists)


def test_query_can_match_list_of_paireds_to_list_or_paired():
    list_of_paired_datasets = example_list_of_paired_datasets()
    q = query.HistoryQuery.from_collection_types(["list", "paired"], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(list_of_paired_datasets).collection_type == "paired"
    assert q.direct_match(list_of_paired_datasets) is False


def test_query_can_match_list_of_lists_to_list_or_paired():
    list_of_lists = example_list_of_lists()
    q = query.HistoryQuery.from_collection_types(["list", "paired"], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(list_of_lists).collection_type == "list"
    assert q.direct_match(list_of_lists) is False


def test_query_map_over_type_of_list_of_paireds_over_paired_or_unpaired():
    q = query.HistoryQuery.from_collection_types(["paired_or_unpaired"], TYPE_DESCRIPTION_FACTORY)
    assert q.map_over_type(example_list_of_paired_datasets()) == "paired"
    assert q.map_over_type(example_list_of_lists()) == "single_datasets"


def test_query_map_over_type_of_list_of_lists_over_list_paired_or_unpaired():
    q = query.HistoryQuery.from_collection_types(["list:paired_or_unpaired"], TYPE_DESCRIPTION_FACTORY)
    assert q.map_over_type(example_list_of_lists()) == "list"


def test_query_map_over_type_none_without_map_over():
    q = query.HistoryQuery.from_collection_types(["list:list"], TYPE_DESCRIPTION_FACTORY)
    assert q.map_over_type(example_list_of_lists()) is None


def test_query_cannot_map_list_of_lists_over_sample_sheet():
    list_of_lists = example_list_of_lists()
    q = query.HistoryQuery.from_collection_types(
        ["sample_sheet", "sample_sheet:paired_or_unpaired"], TYPE_DESCRIPTION_FACTORY
    )
    assert not q.can_map_over(list_of_lists)


def test_query_maps_list_of_lists_over_list_not_sample_sheet():
    list_of_lists = example_list_of_lists()
    q = query.HistoryQuery.from_collection_types(["sample_sheet", "list"], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(list_of_lists).collection_type == "list"


def test_query_always_direct_match_if_no_collection_type_on_input_specified():
    list_of_lists = example_list_of_lists()
    q = query.HistoryQuery.from_collection_types([], TYPE_DESCRIPTION_FACTORY)
    assert q.can_map_over(list_of_lists) is False
    assert q.direct_match(list_of_lists) is True


def assert_can_match(*items):
    to_match = build_collections_to_match(*items)
    matching.MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)


def assert_cannot_match(*items):
    to_match = build_collections_to_match(*items)
    threw_exception = False
    try:
        matching.MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY)
    except Exception:
        threw_exception = True
    assert threw_exception


def build_collections_to_match(*items):
    to_match = matching.CollectionsToMatch()

    for i, item in enumerate(items):
        if isinstance(item, tuple):
            collection_instance, subcollection_type = item
        else:
            collection_instance, subcollection_type = item, None
        to_match.add(f"input_{i}", collection_instance, subcollection_type)
    return to_match


def example_list_of_paired_datasets():
    return list_instance(
        elements=[
            pair_element("data1"),
            pair_element("data2"),
            pair_element("data3"),
        ],
        collection_type="list:paired",
    )


def example_list_of_lists():
    return list_instance(
        elements=[
            list_instance(),
            list_instance(),
        ],
        collection_type="list:list",
    )


def pair_element(element_identifier):
    return collection_element(element_identifier, pair_instance().collection)


def list_element(element_identifier, list_collection=None):
    return collection_element(element_identifier, list_collection or list_instance().collection)


def list_of_lists_instance():
    return list_instance(
        elements=[
            list_element("outer1"),
            list_element("outer2"),
        ]
    )


def pair_instance():
    paired_collection_instance = collection_instance(
        collection_type="paired",
        elements=[
            hda_element("left"),
            hda_element("right"),
        ],
    )
    return paired_collection_instance


def list_paired_instance():
    return list_instance(
        elements=[
            pair_element("data1"),
            pair_element("data2"),
            pair_element("data3"),
        ],
        collection_type="list:paired",
    )


def list_of_paired_and_unpaired_instance():
    return collection_instance(
        collection_type="list:paired_or_unpaired",
        elements=[
            collection_element(
                "el1",
                collection(
                    "paired_or_unpaired",
                    [
                        hda_element("forward"),
                        hda_element("reverse"),
                    ],
                ),
            ),
            collection_element(
                "el2",
                collection(
                    "paired_or_unpaired",
                    [
                        hda_element("unpaired"),
                    ],
                ),
            ),
        ],
    )


def paired_or_unpaired_pair_instance():
    paired_collection_instance = collection_instance(
        collection_type="paired_or_unpaired",
        elements=[
            hda_element("forward"),
            hda_element("reverse"),
        ],
    )
    return paired_collection_instance


def list_instance(collection_type="list", elements=None, ids=None):
    if not elements:
        if ids is None:
            ids = ["data1", "data2"]
        elements = [hda_element(_) for _ in ids]
    list_collection_instance = collection_instance(collection_type=collection_type, elements=elements)
    return list_collection_instance


class MockCollectionInstance:
    def __init__(self, collection_type, elements):
        self.collection = MockCollection(collection_type, elements)


class MockCollection:
    def __init__(self, collection_type, elements):
        self.collection_type = collection_type
        self.elements = elements
        self.populated = True
        self.column_definitions = None

    def __getitem__(self, index):
        return self.elements[index]


class MockCollectionElement:
    def __init__(self, element_identifier, collection):
        self.element_identifier = element_identifier
        self.child_collection = collection
        self.hda = None
        self.columns = None


class MockHDAElement:
    def __init__(self, element_identifier):
        self.element_identifier = element_identifier
        self.child_collection = False
        self.hda = object()
        self.columns = None


collection_instance = MockCollectionInstance
collection = MockCollection
collection_element = MockCollectionElement
hda_element = MockHDAElement
