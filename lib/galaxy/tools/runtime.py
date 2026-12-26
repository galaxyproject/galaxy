import os
import re
from collections.abc import (
    Callable,
    Iterable,
)
from typing import (
    Any,
    Literal,
    Optional,
    TYPE_CHECKING,
)

from galaxy.datatypes.data import Directory
from galaxy.exceptions import RequestParameterInvalidException
from galaxy.model import (
    DatasetCollection,
    DatasetCollectionElement,
    DatasetInstance,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    InpDataDictT,
    tag_strings,
)
from galaxy.tool_util.cwl.util import set_basename_and_derived_properties
from galaxy.tool_util_models.parameters import (
    build_collection_model_for_type,
    DataCollectionInternalJsonBase,
    DataCollectionRequestInternal,
    DataInternalJson,
    DataJobInternalT,
    DataRequestInternalDce,
    DataRequestInternalHda,
    DataRequestInternalHdca,
    DatasetCollectionElementReference,
    ReferenceDataInternalJson,
)

if TYPE_CHECKING:
    from galaxy.job_execution.compute_environment import ComputeEnvironment
    from galaxy.structured_app import MinimalToolApp


# Type aliases for callbacks
DatasetToRuntimeJson = Callable[[DataJobInternalT], DataInternalJson]
CollectionToRuntimeJson = Callable[[DataCollectionRequestInternal, str | None], DataCollectionInternalJsonBase]

# Input dataset collections - HDCAs (from job.input_dataset_collections) or DCEs
# (from job.input_dataset_collection_elements for subcollection mapping). A parameter
# given several collections records each of them under the same name.
InpDataCollectionsT = Iterable[HistoryDatasetCollectionAssociation | DatasetCollectionElement]

# Characters that would end or escape a single- or double-quoted value on a command line,
# plus line breaks, which XML tool command cleanup turns into spaces, and the operators that
# start another command or a redirection where a tool leaves the path unquoted.
COMMAND_LINE_UNSAFE = re.compile(r"[\"'$`\\\x00\r\n;&|<>]")


def dataset_path(
    dataset: DatasetInstance,
    compute_environment: Optional["ComputeEnvironment"] = None,
    io_type: Literal["input", "output"] = "input",
    shell_quotable: bool = False,
) -> str:
    """Return where a tool finds a dataset's data on disk.

    This is the dataset's file, or for directory datatypes the folder holding
    their content (see ``Directory.content_path``). YAML tools get this as
    ``path`` and XML tools as ``$input.path``.

    Raises ``ValueError`` for a deferred dataset, which is passed to the tool
    as its source URI. With ``shell_quotable``, for a command line that pastes
    the path in unescaped, also raises for content in a folder whose name
    cannot be quoted there.
    """
    if dataset.has_deferred_data:
        raise ValueError(f"Dataset {dataset.id} is deferred and has no path on disk, the tool reads its source URI")
    is_output = io_type == "output"
    datatype = dataset.datatype
    if isinstance(datatype, Directory):
        if is_output:
            # New outputs have their content at the root, whatever store_root metadata_source copied.
            output_path: str = (
                compute_environment.output_extra_files_rewrite(dataset) if compute_environment else None
            ) or dataset.extra_files_path
            return output_path
        # An older dataset may keep its content in a wrapper folder it recorded, named
        # after whatever it was uploaded as.
        content_root = datatype.content_root(dataset)
        if shell_quotable and COMMAND_LINE_UNSAFE.search(content_root):
            raise ValueError(
                f"Dataset {dataset.id} keeps its content in a folder named {content_root!r}, which cannot be passed to a tool"
            )
        extra_files_path = compute_environment.input_extra_files_rewrite(dataset) if compute_environment else None
        return datatype.content_path(dataset, extra_files_path)
    rewrite = None
    if compute_environment is not None:
        if is_output:
            rewrite = compute_environment.output_path_rewrite(dataset)
        else:
            rewrite = compute_environment.input_path_rewrite(dataset)
    return rewrite or dataset.get_file_name()


def input_extra_files_path(
    dataset: DatasetInstance,
    compute_environment: Optional["ComputeEnvironment"] = None,
) -> str | None:
    """Return where a tool finds an input dataset's extra files on disk, if it has any.

    YAML tools get this as ``extra_files_path`` and XML tools as
    ``$input.extra_files_path``.
    """
    if compute_environment is not None:
        return compute_environment.input_extra_files_path(dataset)
    extra_files_path: str = dataset.extra_files_path
    return extra_files_path if os.path.exists(extra_files_path) else None


def secondary_files_json(
    dataset: DatasetInstance,
    basename: str,
    compute_environment: Optional["ComputeEnvironment"] = None,
) -> list[dict[str, Any]]:
    """Describe a dataset's index files for a tool input that asked for them.

    The rewrite is what makes Pulsar stage a metadata file, so call this only
    for inputs that want the index.

    Raises ``RequestParameterInvalidException`` if the datatype has an index and
    this dataset doesn't. A deferred dataset passed to the tool as its source URI
    has no local files, and so no index.
    """
    if dataset.has_deferred_data:
        return []
    datatype = dataset.datatype
    secondary_files: dict[str, dict[str, Any]] = {}
    for metadata_name in datatype.secondary_file_suffixes:
        if not (metadata_file := dataset.metadata.get(metadata_name)):
            continue
        local_path = metadata_file.get_file_name()
        suffix = datatype.secondary_file_suffix(metadata_name, local_path)
        if suffix in secondary_files:
            continue
        rewrite = (
            compute_environment.input_metadata_rewrite(dataset, metadata_name, metadata_file)
            if compute_environment
            else None
        )
        secondary_file: dict[str, Any] = {"class": "File", "path": rewrite or local_path, "format": suffix.lstrip(".")}
        set_basename_and_derived_properties(secondary_file, f"{basename}{suffix}")
        secondary_files[suffix] = secondary_file
    if datatype.secondary_file_suffixes and not secondary_files:
        raise RequestParameterInvalidException(
            f"Dataset '{dataset.name}' has no index, which the tool needs. "
            "Check that the dataset's metadata was set correctly, or auto-detect it again."
        )
    return list(secondary_files.values())


def is_list_like(collection_type: str) -> bool:
    """Returns True if this collection type has array elements.

    List-like types: list, sample_sheet
    Record-like types: paired, paired_or_unpaired, record
    """
    first_segment = collection_type.split(":")[0]
    return first_segment in ("list", "sample_sheet")


def setup_for_reference_data(
    app: "MinimalToolApp",
    compute_environment: Optional["ComputeEnvironment"],
    trusted: bool,
) -> Callable[[str, str], ReferenceDataInternalJson]:
    """Set up a callback turning a selected tool data table entry into its dataset-like runtime form."""

    def adapt_reference_data(table_name: str, value: str) -> ReferenceDataInternalJson:
        table = app.tool_data_tables.get(table_name)
        if table is None:
            raise ValueError(f"Data table {table_name} is not configured")
        if not table.readable_by(trusted=trusted):
            raise ValueError(f"Data table {table_name} is not available to user-defined tools")
        entry = next((row for row in table.get_named_fields_list() if row.get("value") == value), None)
        if entry is None:
            raise ValueError(f"Data table {table_name} has no entry with value {value}")
        path = entry.get("path")
        properties: dict[str, Any] = {
            "class": "ReferenceData",
            "source": {"table": table_name, "value": value},
            "metadata": {k: v for k, v in entry.items() if isinstance(k, str) and k not in ("value", "path")},
        }
        if path is not None:
            properties["path"] = (compute_environment and compute_environment.unstructured_path_rewrite(path)) or path
            set_basename_and_derived_properties(properties, os.path.basename(path.rstrip(os.sep)))
        return ReferenceDataInternalJson(**properties)

    return adapt_reference_data


def setup_for_runtimeify(
    app: "MinimalToolApp",
    compute_environment: Optional["ComputeEnvironment"],
    input_datasets: InpDataDictT,
    input_dataset_collections: InpDataCollectionsT = (),
    shell_quotable: bool = False,
    element_identifiers: dict[DatasetInstance, str] | None = None,
    secondary_file_datasets: set[DatasetInstance] | None = None,
):
    """Set up callbacks for runtimeify to convert tool state to runtime representations.

    ``shell_quotable`` requires dataset paths that can be quoted on a command line (see ``dataset_path``).
    ``element_identifiers`` maps job input datasets to the element identifiers they were mapped over with.
    ``secondary_file_datasets`` are the job input datasets whose inputs asked for their index files.

    Returns:
        Tuple of (hda_references, adapt_dataset, adapt_collection, adapt_collection_datasets)
    """
    hda_references: list[HistoryDatasetAssociation] = []
    element_identifiers = element_identifiers or {}
    secondary_file_datasets = secondary_file_datasets or set()

    # The request names the dataset the user picked. The job may have received that dataset,
    # an implicit conversion of it, or both when parameters accepting different formats share it.
    hdas_by_id: dict[int, tuple[DatasetInstance, int]] = {}
    conversions_by_parent_id: dict[int, dict[int, tuple[DatasetInstance, int]]] = {}
    for i, d in enumerate(input_datasets.values()):
        if d is None:
            continue
        hdas_by_id[d.id] = (d, i)
        for assoc in d.implicitly_converted_parent_datasets:
            if assoc.parent_hda is not None:
                conversions_by_parent_id.setdefault(assoc.parent_hda.id, {})[d.id] = (d, i)

    def find_input(hda_id: int, extensions: list[str]) -> tuple[DatasetInstance, int]:
        candidates = list(conversions_by_parent_id.get(hda_id, {}).values())
        if hda_id in hdas_by_id:
            candidates.insert(0, hdas_by_id[hda_id])
        if not candidates:
            raise ValueError(f"Could not find HDA for dataset id {hda_id}")
        if len(candidates) > 1:
            # Same order as the tool action's choice: the dataset itself, then a conversion.
            registry = app.datatypes_registry
            accepted = [d for d in map(registry.get_datatype_by_extension, extensions) if d is not None]
            for candidate in candidates:
                if candidate[0].datatype.matches_any(accepted):
                    return candidate
        return candidates[0]

    # Build separate lookups for HDCAs and DCEs
    hdcas_by_id: dict[int, HistoryDatasetCollectionAssociation] = {}
    dces_by_id: dict[int, DatasetCollectionElement] = {}

    for value in input_dataset_collections:
        if isinstance(value, HistoryDatasetCollectionAssociation):
            hdcas_by_id[value.id] = value
        elif isinstance(value, DatasetCollectionElement):
            dces_by_id[value.id] = value

    def adapt_dataset(value: DataJobInternalT, extensions: list[str]) -> DataInternalJson:
        if isinstance(value, DatasetCollectionElementReference):
            dce = dces_by_id.get(value.id)
            if not dce:
                raise ValueError(f"DCE {value.id} not found")
            dce_hda = dce.hda
            if not dce_hda:
                raise ValueError(f"DCE {value.id} does not reference an HDA")
            # Resolve to HDA but preserve element_identifier for output naming
            # and collection traceability
            result = adapt_dataset(DataRequestInternalHda(src="hda", id=dce_hda.id), extensions)
            return DataInternalJson(
                **{**result.model_dump(by_alias=True), "element_identifier": dce.element_identifier}
            )
        hda_entry, index = find_input(value.id, extensions)
        assert hda_entry.dataset is not None
        is_directory = isinstance(hda_entry.datatype, Directory)
        properties: dict[str, Any] = {
            "class": "Directory" if is_directory else "File",
            "location": f"step_input://{index}",
            "format": hda_entry.extension,
            # Measure only a size that is unknown: a deferred dataset has no local file, and remote
            # evaluation has no object store, so a recorded size (0 included) is used as is.
            "size": hda_entry.dataset.get_size(
                calculate_size=hda_entry.dataset.file_size is None and not hda_entry.has_deferred_data
            ),
            "listing": [],
        }
        if hda_entry.has_deferred_data:
            # Not materialized: the tool consumes the source URI and there is no local path.
            if not (source_uri := hda_entry.deferred_source_uri):
                raise ValueError(f"Deferred dataset {hda_entry.id} has no source to read it from")
            properties["location"] = source_uri
        else:
            properties["path"] = dataset_path(hda_entry, compute_environment, shell_quotable=shell_quotable)
            properties["extra_files_path"] = input_extra_files_path(hda_entry, compute_environment)
        set_basename_and_derived_properties(properties, hda_entry.dataset.created_from_basename or hda_entry.name)
        # Like Cheetah's ``element_identifier``, fall back to the dataset name outside a collection.
        properties["element_identifier"] = element_identifiers.get(hda_entry) or hda_entry.name
        if hda_entry in secondary_file_datasets:
            properties["secondaryFiles"] = secondary_files_json(hda_entry, properties["basename"], compute_environment)
        return DataInternalJson(**properties)

    def adapt_collection(
        value: DataCollectionRequestInternal,
        collection_type: str | None,
        extensions: list[str],
    ) -> DataCollectionInternalJsonBase:
        """Convert a collection request to runtime representation.

        Args:
            value: Collection request with src ("hdca" or "dce") and id
            collection_type: Expected collection type from parameter definition
            extensions: Extensions the collection parameter accepts for its elements

        Returns:
            Runtime representation dict with class, name, collection_type, tags, elements
        """

        def adapt_element(element: DataJobInternalT) -> DataInternalJson:
            return adapt_dataset(element, extensions)

        # Handle DCE reference (subcollection mapping scenario)
        if value.src == "dce":
            dce = dces_by_id.get(value.id)
            if not dce:
                raise ValueError(f"DCE {value.id} not found")
            return _adapt_from_dce(dce, adapt_element, compute_environment)

        # Handle HDCA reference (direct collection input)
        if hdca := hdcas_by_id.get(value.id):
            return _adapt_from_hdca(hdca, adapt_element, compute_environment)

        raise ValueError(f"Collection {value.id} not found (src={value.src})")

    def adapt_collection_datasets(
        value: DataRequestInternalHdca | DataRequestInternalDce, extensions: list[str]
    ) -> list[DataInternalJson]:
        """Expand a collection given to a multiple data parameter into its datasets, in element order.

        A collection element reference may also name a single dataset, for a multiple data
        parameter mapped over a list.
        """
        collection: DatasetCollection | None
        if isinstance(value, DataRequestInternalDce):
            dce = dces_by_id.get(value.id)
            if not dce:
                raise ValueError(f"DCE {value.id} not found")
            if not dce.is_collection:
                return [adapt_dataset(DatasetCollectionElementReference(src="dce", id=value.id), extensions)]
            collection = dce.child_collection
        elif hdca := hdcas_by_id.get(value.id):
            collection = hdca.collection
        else:
            raise ValueError(f"Collection {value.id} not found (src={value.src})")
        assert collection is not None
        datasets = []
        for element in collection.dataset_elements:
            hda = element.element_object
            assert hda is not None
            result = adapt_dataset(DataRequestInternalHda(src="hda", id=hda.id), extensions)
            datasets.append(result.model_copy(update={"element_identifier": element.element_identifier}))
        return datasets

    return hda_references, adapt_dataset, adapt_collection, adapt_collection_datasets


def _adapt_from_hdca(
    hdca: HistoryDatasetCollectionAssociation,
    adapt_dataset: DatasetToRuntimeJson,
    compute_environment: Optional["ComputeEnvironment"],
) -> DataCollectionInternalJsonBase:
    """Adapt an HDCA (direct collection input scenario)."""
    return collection_to_runtime(
        hdca.collection,
        name=hdca.name,
        tags=hdca.make_tag_string_list(),
        adapt_dataset=adapt_dataset,
        compute_environment=compute_environment,
    )


def _adapt_from_dce(
    dce: DatasetCollectionElement,
    adapt_dataset: DatasetToRuntimeJson,
    compute_environment: Optional["ComputeEnvironment"],
) -> DataCollectionInternalJsonBase:
    """Adapt a DatasetCollectionElement (subcollection mapping scenario).

    Note: Only auto-propagated tags are available in this scenario.
    Full HDCA tags are on the parent collection, not passed to individual jobs.
    """
    assert dce.child_collection is not None
    return collection_to_runtime(
        dce.child_collection,
        name=dce.element_identifier,
        tags=tag_strings(dce.auto_propagated_tags),
        adapt_dataset=adapt_dataset,
        compute_environment=compute_environment,
        columns=dce.columns,  # pass columns for sample_sheet:* types
    )


def collection_to_runtime(
    collection: DatasetCollection,
    name: str | None,
    tags: list[str],
    adapt_dataset: DatasetToRuntimeJson,
    compute_environment: Optional["ComputeEnvironment"],
    columns: list | None = None,
) -> DataCollectionInternalJsonBase:
    """Convert DatasetCollection to validated typed runtime model."""
    raw = _build_collection_runtime_dict(collection, name, tags, adapt_dataset, compute_environment, columns)
    return _validate_collection_runtime_dict(raw)


def _validate_collection_runtime_dict(raw: dict[str, Any]) -> DataCollectionInternalJsonBase:
    """Parse raw dict into appropriate typed collection runtime model.

    Routes to the correct model based on collection_type via build_collection_model_for_type,
    which handles both leaf types and nested types with precise inner type validation.
    """
    ct = raw.get("collection_type", "")
    if (model := build_collection_model_for_type(ct)) is not None:
        return model.model_validate(raw)
    raise ValueError(f"Cannot build runtime model for collection_type: '{ct}'")


def _build_collection_runtime_dict(
    collection: DatasetCollection,
    name: str | None,
    tags: list[str],
    adapt_dataset: DatasetToRuntimeJson,
    compute_environment: Optional["ComputeEnvironment"],
    columns: list | None = None,  # from parent DCE for sample_sheet elements
) -> dict[str, Any]:
    """Convert DatasetCollection to runtime representation.

    Args:
        collection: The DatasetCollection to convert
        name: Name for the collection (from HDCA or element_identifier)
        tags: Tags list (from HDCA or auto_propagated_tags)
        adapt_dataset: Callback to convert individual datasets
        compute_environment: Compute environment for path rewriting
        columns: Optional columns from parent DCE (for sample_sheet)

    Returns:
        Runtime representation dict with class, name, collection_type, tags, elements
    """
    elements_list_like = is_list_like(collection.collection_type)

    if elements_list_like:
        # List-like: elements is array
        elements: Any = []
        for dce in sorted(collection.elements, key=lambda e: e.element_index or 0):
            elements.append(_element_to_runtime(dce, adapt_dataset, compute_environment))
    else:
        # Record-like: elements is object
        elements = {}
        for dce in collection.elements:
            elements[dce.element_identifier] = _element_to_runtime(dce, adapt_dataset, compute_environment)

    result: dict[str, Any] = {
        "class": "Collection",
        "name": name,
        "collection_type": collection.collection_type,
        "tags": tags,
        "elements": elements,
    }

    # Add special metadata where present
    if hasattr(collection, "column_definitions") and collection.column_definitions:
        result["column_definitions"] = collection.column_definitions
    if hasattr(collection, "fields") and collection.fields:
        result["fields"] = collection.fields
    if columns is not None:
        result["columns"] = columns
    if collection.collection_type == "paired_or_unpaired":
        result["has_single_item"] = len(collection.elements) == 1

    return result


def _element_to_runtime(
    element: DatasetCollectionElement,
    adapt_dataset: DatasetToRuntimeJson,
    compute_environment: Optional["ComputeEnvironment"],
) -> dict[str, Any]:
    """Convert a single collection element to runtime representation."""
    if element.is_collection:
        assert element.child_collection is not None
        return _build_collection_runtime_dict(
            element.child_collection,
            name=element.element_identifier,
            tags=tag_strings(element.auto_propagated_tags),
            adapt_dataset=adapt_dataset,
            compute_environment=compute_environment,
            columns=element.columns,  # pass columns for sample_sheet:* types
        )
    else:
        hda = element.element_object
        assert hda is not None
        request = DataRequestInternalHda(src="hda", id=hda.id)
        result = adapt_dataset(request).model_dump(by_alias=True)
        result["element_identifier"] = element.element_identifier
        # Add columns for sample_sheet leaf elements
        if element.columns:
            result["columns"] = element.columns
        return result
