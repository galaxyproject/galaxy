import abc
import logging
import os
import shutil
import tempfile
from typing import (
    NamedTuple,
)

from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import DetachedInstanceError

from galaxy.datatypes.data import (
    Data,
    Directory,
)
from galaxy.datatypes.registry import Registry
from galaxy.datatypes.sniff import (
    convert_function,
    FilePrefix,
    guess_ext,
    should_convert_text,
    stream_url_to_file,
)
from galaxy.exceptions import (
    ObjectAttributeInvalidException,
    ObjectNotFound,
)
from galaxy.files import (
    ConfiguredFileSources,
    OptionalUserContext,
)
from galaxy.files.uris import UriDirectoryReader
from galaxy.model import (
    Dataset,
    DatasetCollection,
    DatasetCollectionElement,
    DatasetSource,
    DescribesHash,
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    LibraryDatasetDatasetAssociation,
    required_object_session,
    TRANSFORM_ACTIONS,
    User,
)
from galaxy.objectstore import (
    ObjectStore,
    ObjectStorePopulator,
    persist_extra_files_for_dataset,
)
from galaxy.util.hash_util import verify_hash
from .dereference import get_replacement_dataset

log = logging.getLogger(__name__)

_MATERIALIZATION_FAILED = "Failed to materialize deferred dataset with exception"


class MaterializationFailed(Exception):
    """A deferred dataset could not be materialized."""


def _persist_extra_files(object_store: ObjectStore, dataset: Dataset, extra_files_path: str) -> None:
    """Push ``extra_files_path`` to the object store; on failure, remove what was already pushed."""
    extra_files_path_name = dataset.extra_files_path_name_from(object_store)
    try:
        persist_extra_files_for_dataset(object_store, extra_files_path, dataset, extra_files_path_name)
    except Exception:
        try:
            if object_store.exists(dataset, extra_dir=extra_files_path_name, dir_only=True):
                object_store.delete(dataset, entire_dir=True, extra_dir=extra_files_path_name, dir_only=True)
        except ObjectNotFound:
            pass
        raise


class TransientDatasetPaths(NamedTuple):
    external_filename: str
    external_extra_files_path: str
    metadata_files_dir: str


class TransientPathMapper:
    @abc.abstractmethod
    def transient_paths_for(self, old_dataset: Dataset) -> TransientDatasetPaths:
        """Map dataset to transient paths for detached HDAs.

        Decide external_filename and external_extra_files_path that the supplied dataset's
        materialized dataset should have its files written to.
        """


class SimpleTransientPathMapper(TransientPathMapper):
    def __init__(self, staging_directory: str):
        self._staging_directory = staging_directory

    def transient_paths_for(self, old_dataset: Dataset) -> TransientDatasetPaths:
        external_filename_basename = f"dataset_{old_dataset.uuid}.dat"
        external_filename = os.path.join(self._staging_directory, external_filename_basename)
        external_extras_basename = f"dataset_{old_dataset.uuid}_files"
        external_extras = os.path.join(self._staging_directory, external_extras_basename)
        return TransientDatasetPaths(external_filename, external_extras, self._staging_directory)


class DatasetInstanceMaterializer:
    """This class is responsible for ensuring dataset instances are not deferred."""

    def __init__(
        self,
        attached: bool,
        datatypes_registry: Registry,
        object_store_populator: ObjectStorePopulator | None = None,
        transient_path_mapper: TransientPathMapper | None = None,
        file_sources: ConfiguredFileSources | None = None,
        sa_session: Session | None = None,
        user_context: OptionalUserContext = None,
        raise_on_failure: bool = False,
    ):
        """Constructor for DatasetInstanceMaterializer.

        If attached is true, these objects should be created in a supplied object store.
        If not, this class produces transient HDAs with external_filename and
        external_extra_files_path set.

        ``user_context`` is forwarded to file source operations so that access
        controls (``requires_roles`` / ``requires_groups``) are enforced when
        materializing from ``gxfiles://`` URIs.

        ``datatypes_registry`` enables content sniffing for deferred datasets whose
        extension is ``"auto"``.

        With ``raise_on_failure``, a dataset that cannot be materialized raises instead
        of being returned in the error state, so callers stop at the first failure.
        """
        self._attached = attached
        self._transient_path_mapper = transient_path_mapper
        self._object_store_populator = object_store_populator
        self._file_sources = file_sources
        self._sa_session = sa_session
        self._user_context = user_context
        self._datatypes_registry = datatypes_registry
        self._previously_materialized: dict[int, HistoryDatasetAssociation] = {}
        self._raise_on_failure = raise_on_failure

    def ensure_materialized(
        self,
        dataset_instance: HistoryDatasetAssociation | LibraryDatasetDatasetAssociation,
        target_history: History | None = None,
        in_place: bool = False,
    ) -> HistoryDatasetAssociation:
        """Create a new detached dataset instance from the supplied instance.

        There will be times we want it usable as is without an objectstore and times
        we want to place it in an objectstore.
        """
        attached = self._attached
        dataset = dataset_instance.dataset
        assert dataset is not None
        if dataset.state != Dataset.states.DEFERRED and isinstance(dataset_instance, HistoryDatasetAssociation):
            return dataset_instance

        if dataset_instance.id in self._previously_materialized and isinstance(
            dataset_instance, HistoryDatasetAssociation
        ):
            # If we have already materialized this dataset, return the previously materialized instance.
            return self._previously_materialized[dataset_instance.id]

        materialized_dataset_hashes = [h.copy() for h in dataset.hashes]
        if in_place:
            materialized_dataset = dataset
            materialized_dataset.state = Dataset.states.OK
        else:
            materialized_dataset = Dataset()
            materialized_dataset.state = Dataset.states.OK
            materialized_dataset.deleted = False
            materialized_dataset.purged = False
            copied_sources = [s.copy() for s in dataset.sources]
            for source in copied_sources:
                if source.requested_transform is None and source.transform is not None:
                    # legacy dataset being copied, new paradigm is to treat transform as
                    # what happened and requested_transform as what should happen - so lets
                    # swap these in this new dataset.
                    source.requested_transform = source.transform  # type: ignore[assignment]

                # we have not applied any transforms yet, so we can clear these
                source.transform = None

                # lets ensure we record we thought through requested_transform - so we use
                # an empty list instead of None.
                source.requested_transform = source.requested_transform or []

            materialized_dataset.sources = copied_sources
            materialized_dataset.hashes = materialized_dataset_hashes
        target_source = self._find_closest_dataset_source(dataset)
        datatype = dataset_instance.datatype
        directory_datatype = datatype if isinstance(datatype, Directory) else None
        transient_paths = None
        replacement_dataset: HistoryDatasetAssociation | None = None

        exception_materializing: Exception | None = None
        history = target_history
        if history is None and isinstance(dataset_instance, HistoryDatasetAssociation):
            try:
                history = dataset_instance.history
            except DetachedInstanceError:
                history = None

        if attached:
            object_store_populator = self._object_store_populator
            assert object_store_populator
            object_store = object_store_populator.object_store
            store_by = object_store.get_store_by(dataset)
            sa_session = self._sa_session
            if sa_session is None:
                sa_session = required_object_session(dataset_instance)
            if store_by == "id":
                # we need a flush...
                sa_session.add(materialized_dataset)
                sa_session.commit()
            object_store_populator.set_dataset_object_store_id(materialized_dataset)
            user: User | None = None
            if history:
                user = history.user
            replacement_dataset = get_replacement_dataset(
                session=sa_session,
                user=user,
                dataset_sources=materialized_dataset.sources,
                dataset_hashes=materialized_dataset.hashes,
                extension=dataset_instance.extension,
                object_store_id=materialized_dataset.object_store_id,
                created_from_basename=materialized_dataset.created_from_basename,
            )
            if not replacement_dataset:
                try:
                    with tempfile.TemporaryDirectory(prefix="gx_materialize") as staging_directory:
                        extra_files_path = os.path.join(staging_directory, "extra_files")
                        path = self._stream_dataset(
                            target_source, datatype, dataset_instance, materialized_dataset, extra_files_path
                        )
                        object_store.update_from_file(materialized_dataset, file_name=path)
                        if directory_datatype is not None:
                            _persist_extra_files(object_store, materialized_dataset, extra_files_path)
                    materialized_dataset.set_size()
                except Exception as e:
                    exception_materializing = e
        else:
            transient_path_mapper = self._transient_path_mapper
            assert transient_path_mapper
            transient_paths = transient_path_mapper.transient_paths_for(dataset)
            # TODO: optimize this by streaming right to this path...
            # TODO: take into account transform and ensure we are and are not modifying the file as appropriate.
            try:
                path = self._stream_dataset(
                    target_source,
                    datatype,
                    dataset_instance,
                    materialized_dataset,
                    transient_paths.external_extra_files_path,
                )
                if directory_datatype is not None:
                    materialized_dataset.external_extra_files_path = transient_paths.external_extra_files_path
                shutil.move(path, transient_paths.external_filename)
                materialized_dataset.external_filename = transient_paths.external_filename
            except Exception as e:
                exception_materializing = e

        if exception_materializing is not None and self._raise_on_failure:
            # An attached dataset may already be committed in the ok state.
            materialized_dataset.state = Dataset.states.ERROR
            raise MaterializationFailed(
                f"{_MATERIALIZATION_FAILED}: {exception_materializing}"
            ) from exception_materializing

        materialized_dataset_instance: HistoryDatasetAssociation
        if not in_place:
            materialized_dataset_instance = HistoryDatasetAssociation(
                create_dataset=False,  # is the default but lets make this really clear...
                history=history,
            )
        else:
            assert isinstance(dataset_instance, HistoryDatasetAssociation)
            materialized_dataset_instance = dataset_instance
        if exception_materializing is not None:
            materialized_dataset.state = Dataset.states.ERROR
        if attached:
            sa_session = self._sa_session
            if sa_session is None:
                sa_session = required_object_session(dataset_instance)
            sa_session.add(materialized_dataset_instance)
        if not in_place:
            source_instance = replacement_dataset or dataset_instance
            materialized_dataset_instance.copy_from(
                source_instance,
                new_dataset=replacement_dataset and replacement_dataset.dataset or materialized_dataset,
                include_tags=attached,
                include_metadata=attached,
            )
            materialized_dataset_instance.name = dataset_instance.name
            if not attached:
                # A detached instance has no session and is never persisted, so it can't own MetadataFile
                # rows; it reads the source's.
                materialized_dataset_instance._metadata = source_instance._metadata
        elif replacement_dataset:
            materialized_dataset_instance.dataset = replacement_dataset.dataset
            materialized_dataset_instance.dataset_id = replacement_dataset.dataset_id
            # Only attached materialization finds a replacement. Copy its metadata files into rows this
            # instance owns, as copy_from() does, so purging the replacement keeps them.
            materialized_dataset_instance.metadata = replacement_dataset.metadata
        if exception_materializing is not None:
            # Set after copy_from, which would otherwise replace it with the source's info.
            error_msg = f"{_MATERIALIZATION_FAILED}: {exception_materializing}"
            materialized_dataset_instance.info = error_msg
            log.error(error_msg)
        if replacement_dataset:
            # we have checked that we don't need to regenerate metadata in the get_replacement_dataset call
            materialized_dataset_instance.metadata_deferred = False
            return materialized_dataset_instance
        # Without a file, setting metadata can raise and hide why the materialization failed.
        require_metadata_regeneration = exception_materializing is None and (
            materialized_dataset_instance.has_metadata_files
            or materialized_dataset_instance.metadata_deferred
            # Directory metadata (e.g. the Zarr format) can only be read from the materialized files.
            or directory_datatype is not None
        )
        if require_metadata_regeneration:
            materialized_dataset_instance.init_meta()
            if transient_paths:
                metadata_tmp_files_dir = transient_paths.metadata_files_dir
            else:
                # If metadata_tmp_files_dir is set we generate a MetadataTempFile,
                # which we don't want when we're generating an attached materialized dataset instance
                metadata_tmp_files_dir = None
            materialized_dataset_instance.set_meta(metadata_tmp_files_dir=metadata_tmp_files_dir)
            materialized_dataset_instance.metadata_deferred = False
        self._previously_materialized[dataset_instance.id] = materialized_dataset_instance
        return materialized_dataset_instance

    def _sniff_deferred_extension(
        self,
        path: str,
        dataset_instance: HistoryDatasetAssociation | LibraryDatasetDatasetAssociation,
    ) -> None:
        """Resolve ``extension="auto"`` once the deferred source is streamed to ``path``.

        A deferred fetch/upload with no explicit ``ext`` is registered as ``auto`` because
        the content is not available to sniff at request time. ``path`` is the first point
        the bytes exist locally, so we sniff here while materializing.
        """
        if dataset_instance.extension != "auto":
            return
        sniffed = guess_ext(path, self._datatypes_registry.sniff_order)
        if sniffed and sniffed != "auto":
            dataset_instance.extension = sniffed

    def _stream_dataset(
        self,
        target_source: DatasetSource,
        datatype: Data,
        dataset_instance: HistoryDatasetAssociation | LibraryDatasetDatasetAssociation,
        dataset: Dataset,
        extra_files_path: str,
    ) -> str:
        """Stream the source to a local primary file and return its path.

        Directory datatypes also download their files into ``extra_files_path``.
        """
        if isinstance(datatype, Directory):
            return self._stream_directory_source(target_source, datatype, extra_files_path)
        path = self._stream_source(target_source, datatype, dataset)
        self._sniff_deferred_extension(path, dataset_instance)
        return path

    def _stream_directory_source(self, target_source: DatasetSource, datatype: Directory, extra_files_path: str) -> str:
        """Download a directory dataset's files into ``extra_files_path``; return its empty primary file."""
        source_uri = target_source.source_uri
        if source_uri is None:
            raise Exception("Cannot stream from dataset source without specified source_uri")
        reader = UriDirectoryReader(source_uri, file_sources=self._file_sources, user_context=self._user_context)
        os.makedirs(extra_files_path, exist_ok=True)
        try:
            datatype.materialize_extra_files(reader, extra_files_path)
        except Exception:
            # Do not leave a partial download behind.
            shutil.rmtree(extra_files_path, ignore_errors=True)
            raise
        # Next to the extra files, so it is cleaned up with them.
        with tempfile.NamedTemporaryFile(
            prefix="gx_directory_primary", dir=os.path.dirname(extra_files_path), delete=False
        ) as primary_file:
            return primary_file.name

    def _stream_source(self, target_source: DatasetSource, datatype, dataset: Dataset) -> str:
        source_uri = target_source.source_uri
        if source_uri is None:
            raise Exception("Cannot stream from dataset source without specified source_uri")
        path = stream_url_to_file(source_uri, file_sources=self._file_sources, user_context=self._user_context)
        if target_source.hashes:
            for source_hash in target_source.hashes:
                _validate_hash(path, source_hash, "downloaded file")

        requested_transforms = target_source.requested_transform or []
        applied_transforms: TRANSFORM_ACTIONS = []
        to_posix_lines = False
        spaces_to_tabs = False
        datatype_groom = False
        for transform_action in requested_transforms:
            action = transform_action["action"]
            if action == "to_posix_lines":
                to_posix_lines = True
            elif action == "spaces_to_tabs":
                spaces_to_tabs = True
            elif action == "datatype_groom":
                datatype_groom = True
            else:
                raise Exception(f"Failed to materialize dataset, unknown transformation action {action} applied.")
        if to_posix_lines or spaces_to_tabs:
            file_prefix = FilePrefix(path)
            # deferred sources are never decompressed, so compressed content must be left untouched
            if should_convert_text(file_prefix, is_compressed=bool(file_prefix.compressed_format)):
                convert_fxn = convert_function(to_posix_lines, spaces_to_tabs)
                convert_result = convert_fxn(path, False)
                assert convert_result.converted_path
                path = convert_result.converted_path
                if convert_result.converted_newlines:
                    applied_transforms.append({"action": "to_posix_lines"})
                if convert_result.converted_regex:
                    # TODO: rename this converted_regex nonsense to converted_spaces to match upload
                    # utility used in data_fetch.py.
                    applied_transforms.append({"action": "spaces_to_tabs"})
        if datatype_groom and datatype.dataset_content_needs_grooming(path):
            datatype.groom_dataset_content(path)
            applied_transforms.append(
                {
                    "action": "datatype_groom",
                    "datatype_ext": datatype.file_ext,
                    "datatype_class": datatype.__class__.__name__,
                }
            )

            # Grooming is not reproducible (e.g. temporary paths in BAM headers), so invalidate hashes
            dataset.hashes = []

        if dataset.hashes:
            for dataset_hash in dataset.hashes:
                _validate_hash(path, dataset_hash, "dataset contents")

        for materialized_source in dataset.sources:
            materialized_source.transform = applied_transforms
        return path

    def _find_closest_dataset_source(self, dataset: Dataset) -> DatasetSource:
        best_source = None
        for source in dataset.sources:
            if source.extra_files_path:
                continue
            best_source = source
            break
        if best_source is None:
            # TODO: implement test case...
            raise ObjectAttributeInvalidException("dataset does not contain any valid dataset sources")
        return best_source


CollectionInputT = HistoryDatasetCollectionAssociation | DatasetCollectionElement


def materialize_collection_input(
    collection_input: CollectionInputT, materializer: DatasetInstanceMaterializer
) -> CollectionInputT:
    if isinstance(collection_input, HistoryDatasetCollectionAssociation):
        return materialize_collection_instance(collection_input, materializer)
    else:
        return _materialize_collection_element(collection_input, materializer)


def materialize_collection_instance(
    hdca: HistoryDatasetCollectionAssociation, materializer: DatasetInstanceMaterializer
) -> HistoryDatasetCollectionAssociation:
    if materializer._attached:
        raise NotImplementedError("Materializing collections to attached collections unimplemented")

    if not hdca.has_deferred_data:
        return hdca

    materialized_instance = HistoryDatasetCollectionAssociation()
    materialized_instance.name = hdca.name
    materialized_instance.collection = _materialize_collection(hdca.collection, materializer)
    # TODO: tags
    return materialized_instance


def _materialize_collection(
    dataset_collection: DatasetCollection, materializer: DatasetInstanceMaterializer
) -> DatasetCollection:
    materialized_collection = DatasetCollection()

    materialized_elements = []
    for element in dataset_collection.elements:
        materialized_elements.append(_materialize_collection_element(element, materializer))
    materialized_collection.elements = materialized_elements
    return materialized_collection


def _materialize_collection_element(
    element: DatasetCollectionElement, materializer: DatasetInstanceMaterializer
) -> DatasetCollectionElement:
    materialized_object: DatasetCollection | HistoryDatasetAssociation | LibraryDatasetDatasetAssociation
    if element.is_collection:
        assert element.child_collection
        materialized_object = _materialize_collection(element.child_collection, materializer)
    else:
        element_object = element.dataset_instance
        assert element_object
        materialized_object = materializer.ensure_materialized(element_object)
    materialized_element = DatasetCollectionElement(
        element=materialized_object,
        element_index=element.element_index,
        element_identifier=element.element_identifier,
        columns=element.columns,
    )
    return materialized_element


def materializer_factory(
    attached: bool,
    datatypes_registry: Registry,
    object_store: ObjectStore | None = None,
    object_store_populator: ObjectStorePopulator | None = None,
    transient_path_mapper: TransientPathMapper | None = None,
    transient_directory: str | None = None,
    file_sources: ConfiguredFileSources | None = None,
    sa_session: Session | None = None,
    user_context: OptionalUserContext = None,
    raise_on_failure: bool = False,
) -> DatasetInstanceMaterializer:
    if object_store_populator is None and object_store is not None:
        object_store_populator = ObjectStorePopulator(object_store, None)
    if transient_path_mapper is None and transient_directory is not None:
        transient_path_mapper = SimpleTransientPathMapper(transient_directory)
    return DatasetInstanceMaterializer(
        attached,
        datatypes_registry,
        object_store_populator=object_store_populator,
        transient_path_mapper=transient_path_mapper,
        file_sources=file_sources,
        sa_session=sa_session,
        user_context=user_context,
        raise_on_failure=raise_on_failure,
    )


def _validate_hash(path: str, describes_hash: DescribesHash, what: str) -> None:
    if (hash_value := describes_hash.hash_value) is not None:
        verify_hash(path, hash_func_name=describes_hash.hash_func_name, hash_value=hash_value)
