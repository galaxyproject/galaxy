from collections import defaultdict
from collections.abc import Sequence
from typing import (
    Optional,
    Self,
    TYPE_CHECKING,
    TypeAlias,
)

from pydantic import ValidationError

from galaxy.model import CollectionStateSummary
from galaxy.tool_util_models.parameters import (
    AdaptedDataCollectionPromoteCollectionElementToCollectionRequestInternal,
    AdaptedDataCollectionPromoteDatasetsToCollectionRequestInternal,
    AdaptedDataCollectionPromoteDatasetToCollectionRequestInternal,
    AdaptedDataCollectionRequestInternalTypeAdapter,
    AdaptedDataCollectionRequestTypeAdapter,
    AdapterElementRequestInternal,
    DataRequestInternalHda,
    DatasetCollectionElementReference,
)

if TYPE_CHECKING:
    from galaxy.model import (
        DatasetCollectionElement,
        HistoryDatasetAssociation,
    )
    from galaxy.tool_util_models.sample_sheet import SampleSheetColumnDefinitions

    AdapterElement: TypeAlias = "DatasetCollectionElement | TransientCollectionAdapterDatasetInstanceElement"


class CollectionAdapter:
    # wrap model objects with extra context to create psuedo or ephemeral
    # collections for tool processing code. Used across tool actions and
    # tool evaluation.

    @property
    def dataset_action_tuples(self):
        raise NotImplementedError()

    @property
    def dataset_states_and_extensions_summary(self):
        raise NotImplementedError()

    def refresh_dataset_states_and_extensions_summary(self):
        # Built from the adapted objects on every access, nothing is cached.
        return self.dataset_states_and_extensions_summary

    @property
    def dataset_instances(self):
        raise NotImplementedError()

    @property
    def elements(self) -> "Sequence[AdapterElement]":
        raise NotImplementedError()

    def to_adapter_model(self):
        # json kwds to recover state from database after the job has been
        # recorded
        raise NotImplementedError()

    @property
    def adapting(self):
        # return the the thing we're adapting for recording an actual link
        # in the database
        raise NotImplementedError()

    @property
    def collection(self) -> Self:
        # this object serves an adapter to the collection instance and to the collection,
        # may want to break this out someday. For now though just return self when asking for
        # the collection object.
        return self

    @property
    def collection_type(self) -> str:
        raise NotImplementedError()

    @property
    def populated_optimized(self) -> bool:
        # The adapted datasets are known up front, there are no elements left to discover.
        return True

    def unpopulated_collection_ids(self) -> list[int]:
        return []

    @property
    def column_definitions(self) -> Optional["SampleSheetColumnDefinitions"]:
        return None

    @property
    def element_count(self) -> int:
        return len(self.elements)

    @property
    def first_dataset_element(self) -> Optional["AdapterElement"]:
        return next(iter(self.elements), None)

    def __getitem__(self, key: int | str) -> "AdapterElement":
        # Same lookup and error message as DatasetCollection.__getitem__
        if isinstance(key, int):
            try:
                return self.elements[key]
            except IndexError:
                raise KeyError(f"Dataset collection has no element_index with key {key}.") from None
        for element in self.elements:
            if element.element_identifier == key:
                return element
        raise KeyError(f"Dataset collection has no element_identifier with key {key}.")


class DCECollectionAdapter(CollectionAdapter):
    # adapt a DatasetCollectionElement to act as collection.
    _dce: "DatasetCollectionElement"

    def __init__(self, dataset_collection_element: "DatasetCollectionElement"):
        self._dce = dataset_collection_element

    @property
    def dataset_action_tuples(self):
        if self._dce.child_collection:
            return self._dce.child_collection.dataset_action_tuples
        else:
            hda = self._dce.dataset_instance
            return [(permission.action, permission.role_id) for permission in hda.dataset.actions]

    @property
    def dataset_states_and_extensions_summary(self):
        if self._dce.child_collection:
            return self._dce.child_collection.dataset_states_and_extensions_summary
        else:
            hda = self._dce.dataset_instance
            dbkeys = [hda.dbkey] if hda.dbkey else []
            extensions = [hda.extension] if hda.extension else []
            states = {hda.dataset.state: 1} if hda.dataset.state else {}
            deleted = 1 if hda.deleted or (hda.dataset and hda.dataset.deleted) else 0
            purged = 1 if hda.purged else 0
            return CollectionStateSummary(
                dbkeys=dbkeys, extensions=extensions, states=states, deleted=deleted, purged=purged
            )

    def refresh_dataset_states_and_extensions_summary(self):
        if self._dce.child_collection:
            return self._dce.child_collection.refresh_dataset_states_and_extensions_summary()
        return self.dataset_states_and_extensions_summary

    @property
    def dataset_instances(self):
        return self._dce.dataset_instances

    @property
    def elements(self):
        if self._dce.child_collection:
            return self._dce.child_collection.elements
        else:
            return [self._dce]

    @property
    def populated_optimized(self) -> bool:
        if self._dce.child_collection:
            populated: bool = self._dce.child_collection.populated_optimized
            return populated
        return super().populated_optimized

    def unpopulated_collection_ids(self) -> list[int]:
        if self._dce.child_collection:
            return self._dce.child_collection.unpopulated_collection_ids()
        return super().unpopulated_collection_ids()

    @property
    def column_definitions(self) -> Optional["SampleSheetColumnDefinitions"]:
        if self._dce.child_collection:
            return self._dce.child_collection.column_definitions
        return super().column_definitions

    @property
    def first_dataset_element(self) -> Optional["AdapterElement"]:
        if self._dce.child_collection:
            return self._dce.child_collection.first_dataset_element
        return super().first_dataset_element

    @property
    def adapting(self):
        return self._dce

    @property
    def _adapting_src_dict(self):
        return {
            "src": "dce",
            "id": self._dce.id,
        }


class PromoteCollectionElementToCollectionAdapter(DCECollectionAdapter):
    # allow a singleton list element to act as paired_or_unpaired collection

    def to_adapter_model(self) -> AdaptedDataCollectionPromoteCollectionElementToCollectionRequestInternal:
        adapting_model = DatasetCollectionElementReference.model_validate(self._adapting_src_dict)
        return AdaptedDataCollectionPromoteCollectionElementToCollectionRequestInternal(
            src="CollectionAdapter",
            adapter_type="PromoteCollectionElementToCollection",
            adapting=adapting_model,
        )

    @property
    def collection_type(self) -> str:
        return "paired_or_unpaired"


class PromoteDatasetToCollection(CollectionAdapter):
    def __init__(self, hda: "HistoryDatasetAssociation", collection_type: str):
        assert collection_type in ["list", "paired_or_unpaired"]
        self._hda = hda
        self._collection_type = collection_type

    def to_adapter_model(self) -> AdaptedDataCollectionPromoteDatasetToCollectionRequestInternal:
        adapting = {
            "src": "hda",
            "id": self._hda.id,
        }
        adapting_model = DataRequestInternalHda.model_validate(adapting)
        return AdaptedDataCollectionPromoteDatasetToCollectionRequestInternal(
            src="CollectionAdapter",
            adapter_type="PromoteDatasetToCollection",
            collection_type=self._collection_type,
            adapting=adapting_model,
        )

    @property
    def dataset_action_tuples(self):
        hda = self._hda
        assert hda.dataset is not None
        return [(permission.action, permission.role_id) for permission in hda.dataset.actions]

    @property
    def dataset_states_and_extensions_summary(self):
        hda = self._hda
        dbkeys = [hda.dbkey] if hda.dbkey else []
        extensions = [hda.extension] if hda.extension else []
        assert hda.dataset is not None
        states = {hda.dataset.state: 1} if hda.dataset.state else {}
        deleted = 1 if hda.deleted or (hda.dataset and hda.dataset.deleted) else 0
        purged = 1 if hda.purged else 0
        return CollectionStateSummary(
            dbkeys=dbkeys, extensions=extensions, states=states, deleted=deleted, purged=purged
        )

    @property
    def dataset_instances(self):
        return [self._hda]

    @property
    def elements(self):
        identifier = self._hda.name
        if self._collection_type == "paired_or_unpaired":
            identifier = "unpaired"
        return [TransientCollectionAdapterDatasetInstanceElement(identifier, self._hda)]

    @property
    def adapting(self):
        return self._hda

    @property
    def collection_type(self) -> str:
        return self._collection_type


class PromoteDatasetsToCollection(CollectionAdapter):
    _collection_type: str
    _elements: list["TransientCollectionAdapterDatasetInstanceElement"]

    def __init__(self, elements: list["TransientCollectionAdapterDatasetInstanceElement"], collection_type: str):
        assert collection_type in ["paired", "paired_or_unpaired"]
        self._collection_type = collection_type
        self._elements = elements

    def to_adapter_model(self) -> AdaptedDataCollectionPromoteDatasetsToCollectionRequestInternal:
        element_models = []
        for element in self._elements:
            element_model = AdapterElementRequestInternal(
                src="hda",
                id=element.hda.id,
                name=element.element_identifier,
            )
            element_models.append(element_model)
        return AdaptedDataCollectionPromoteDatasetsToCollectionRequestInternal(
            src="CollectionAdapter",
            adapter_type="PromoteDatasetsToCollection",
            collection_type=self._collection_type,
            adapting=element_models,
        )

    @property
    def dataset_instances(self):
        return [e.dataset_instance for e in self._elements]

    @property
    def elements(self):
        return self._elements

    @property
    def element_object(self) -> Self:
        # this is a stand-in or adapter for a real collection so this might be the object?
        return self

    @property
    def dataset_action_tuples(self) -> list[tuple[str | None, int | None]]:
        tuples: list[tuple[str | None, int | None]] = []
        for hda in self.dataset_instances:
            tuples.extend((permission.action, permission.role_id) for permission in hda.dataset.actions)
        return tuples

    @property
    def dataset_states_and_extensions_summary(self):
        dbkeys = set()
        extensions = set()
        states: dict[str, int] = defaultdict(int)
        deleted = 0
        purged = 0
        for hda in self.dataset_instances:
            if hda.dbkey:
                dbkeys.add(hda.dbkey)
            if hda.extension:
                extensions.add(hda.extension)
            if hda.dataset.state:
                states[hda.dataset.state] += 1
            if hda.deleted or (hda.dataset and hda.dataset.deleted):
                deleted += 1
            if hda.purged:
                purged += 1
        return CollectionStateSummary(
            dbkeys=sorted(dbkeys), extensions=sorted(extensions), states=states, deleted=deleted, purged=purged
        )

    @property
    def adapting(self):
        return self._elements

    @property
    def collection_type(self) -> str:
        return self._collection_type


class TransientCollectionAdapterDatasetInstanceElement:
    def __init__(self, element_identifier, hda: "HistoryDatasetAssociation"):
        self.element_identifier = element_identifier
        self.child_collection = None
        self.hda = hda

    @property
    def element_object(self):
        return self.hda

    @property
    def dataset_instance(self):
        return self.hda

    @property
    def is_collection(self):
        return False

    @property
    def columns(self):
        return None


def recover_adapter(wrapped_object, adapter_model):
    adapter_type = adapter_model.adapter_type
    if adapter_type == "PromoteCollectionElementToCollection":
        return PromoteCollectionElementToCollectionAdapter(wrapped_object)
    elif adapter_type == "PromoteDatasetToCollection":
        return PromoteDatasetToCollection(wrapped_object, adapter_model.collection_type)
    elif adapter_type == "PromoteDatasetsToCollection":
        return PromoteDatasetsToCollection(wrapped_object, adapter_model.collection_type)
    else:
        raise Exception(f"Unknown collection adapter encountered {adapter_type}")


def validate_collection_adapter_src_dict(value):
    try:
        return AdaptedDataCollectionRequestInternalTypeAdapter.validate_python(value)
    except ValidationError:
        return AdaptedDataCollectionRequestTypeAdapter.validate_python(value)
