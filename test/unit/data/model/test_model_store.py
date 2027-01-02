"""Unit tests for importing and exporting data from model stores."""

import json
import os
import pathlib
import shutil
import sys
import tarfile
from tempfile import (
    mkdtemp,
    NamedTemporaryFile,
)
from typing import (
    Any,
    NamedTuple,
)
from uuid import uuid4

import pytest
from rocrate.rocrate import ROCrate
from rocrate_validator import (
    models,
    services,
)
from sqlalchemy import (
    event,
    select,
)

from galaxy import model
from galaxy.exceptions import MalformedContents
from galaxy.model import store
from galaxy.model.metadata import MetadataTempFile
from galaxy.model.scoped_session import galaxy_scoped_session as scoped_session
from galaxy.model.store import SessionlessContext
from galaxy.model.store.datasets_mapping import (
    CollectionMembership,
    DATASETS_MAPPING_FILENAME,
    mapping_row,
    MappingEntry,
)
from galaxy.model.unittest_utils import GalaxyDataTestApp
from galaxy.model.unittest_utils.store_fixtures import (
    deferred_hda_model_store_dict,
    one_hda_model_store_dict,
    one_ld_library_model_store_dict,
    TEST_HASH_FUNCTION,
    TEST_HASH_VALUE,
    TEST_SOURCE_URI,
)
from galaxy.objectstore.unittest_utils import Config as TestConfig
from galaxy.util.compression_utils import CompressedFile
from ..test_galaxy_mapping import (
    _invocation_for_workflow,
    _workflow_from_steps,
)

TESTCASE_DIRECTORY = pathlib.Path(__file__).parent
TEST_PATH_1 = TESTCASE_DIRECTORY / "1.txt"
TEST_PATH_2 = TESTCASE_DIRECTORY / "2.bed"
TEST_PATH_2_CONVERTED = TESTCASE_DIRECTORY / "2.txt"
DEFAULT_OBJECT_STORE_BY = "id"


def test_dataset_attribute_import_model_coerces_deleted_state():
    attributes = store.DatasetAttributeImportModel(state="deleted")

    assert attributes.state == model.Dataset.states.DISCARDED


def test_get_export_dataset_filename_truncates_long_name():
    long_name = "https___example.com_" + "a" * 2000 + ".fastq.gz"
    filename = store.get_export_dataset_filename(long_name, "fastqsanger.gz", "abcdef1234567890", conversion_key=None)
    assert len(filename.encode("utf-8")) <= 255
    assert filename.endswith("_abcdef1234567890.fastqsanger.gz")

    filename_conv = store.get_export_dataset_filename(
        long_name, "bam", "abcdef1234567890", conversion_key="0123456789abcdef"
    )
    assert len(filename_conv.encode("utf-8")) <= 255
    assert filename_conv.endswith("_abcdef1234567890_conversion_0123456789abcdef.bam")


def test_import_export_history():
    """Test a simple job import/export after decompressing an archive (like history import/export tool)."""
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)

    imported_history = _import_export_history(app, h, export_files="copy")

    _assert_simple_cat_job_imported(imported_history)


def test_import_export_history_failed_job():
    """Test a simple job import/export, make sure state is maintained correctly."""
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app, state="error")

    imported_history = _import_export_history(app, h, export_files="copy")

    _assert_simple_cat_job_imported(imported_history, state="error")


def test_import_export_history_hidden_false_with_hidden_dataset():
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)
    d2.visible = False
    app.commit()

    imported_history = _import_export_history(app, h, export_files="copy", include_hidden=False)
    assert d1.dataset.get_size() == imported_history.datasets[0].get_size()
    assert imported_history.datasets[1].get_size() == 0


def test_import_export_history_hidden_true_with_hidden_dataset():
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)
    d2.visible = False
    app.commit()

    imported_history = _import_export_history(app, h, export_files="copy", include_hidden=True)
    assert d1.dataset.get_size() == imported_history.datasets[0].get_size()
    assert d2.dataset.get_size() == imported_history.datasets[1].get_size()


def test_import_export_history_allow_discarded_data():
    """Test an export and import without exporting dataset file data.

    Experimental state that should result in 'discarded' datasets that are not
    deleted.
    """
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)

    import_options = store.ImportOptions(
        discarded_data=store.ImportDiscardedDataType.ALLOW,
    )
    imported_history = _import_export_history(app, h, export_files=None, import_options=import_options)
    assert imported_history.name == "imported from archive: Test History"

    datasets = imported_history.datasets
    assert len(datasets) == 2
    assert datasets[0].state == datasets[1].state == model.Dataset.states.DISCARDED
    assert datasets[0].deleted is False

    imported_job = datasets[1].creating_job
    assert imported_job
    assert imported_job.state == "ok"
    assert imported_job.output_datasets
    assert imported_job.output_datasets[0].dataset == datasets[1]


def _export_history_with_an_unreadable_output(export_directory):
    app = _mock_app()
    u, h, d1, d2, j = _setup_simple_cat_job(app)
    d1.name = "readable.bed"
    d2.name = "unreadable.bed"
    d2.peek = "UNREADABLE PEEK"
    d2.info = "UNREADABLE INFO"
    d2.blurb = "UNREADABLE BLURB"
    app.commit()

    with store.DirectoryModelExportStore(
        export_directory, app=app, export_files="copy", can_access_dataset=lambda instance: instance != d2
    ) as export_store:
        export_store.export_history(h)
    return app, u


def test_export_history_leaves_out_what_the_requester_cannot_access(tmp_path):
    _export_history_with_an_unreadable_output(tmp_path)

    exported = "\n".join(path.read_text(errors="replace") for path in tmp_path.rglob("*") if path.is_file())
    with open(TEST_PATH_1) as readable, open(TEST_PATH_2) as unreadable:
        assert readable.readline() in exported
        assert unreadable.readline() not in exported
    assert "UNREADABLE" not in exported
    # Its only output is unreadable, so the job is left out.
    assert json.loads((tmp_path / store.ATTRS_FILENAME_JOBS).read_text()) == []
    datasets = json.loads((tmp_path / store.ATTRS_FILENAME_DATASETS).read_text())
    provenance = json.loads((tmp_path / f"{store.ATTRS_FILENAME_DATASETS}.provenance").read_text())
    assert [d["name"] for d in datasets] == ["readable.bed"]
    assert [d["name"] for d in provenance] == ["unreadable.bed"]


def test_export_leaves_out_a_job_whose_output_collection_has_an_unreadable_element(tmp_path):
    app = _mock_app()
    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)
    d1, d2 = _create_datasets(app.model.context, h, 2)
    c1 = model.DatasetCollection(collection_type="list", populated=True)
    hc1 = model.HistoryDatasetCollectionAssociation(history=h, hid=3, collection=c1, name="split")
    dce1 = model.DatasetCollectionElement(collection=c1, element=d1, element_identifier="part1", element_index=0)
    dce2 = model.DatasetCollectionElement(collection=c1, element=d2, element_identifier="part2", element_index=1)
    j = model.Job()
    j.user = u
    j.tool_id = "split"
    j.state = "ok"
    j.add_output_dataset_collection("output", hc1)
    app.add_and_commit(h, d1, d2, c1, hc1, dce1, dce2, j)
    app.object_store.update_from_file(d1, file_name=TEST_PATH_1, create=True)
    app.object_store.update_from_file(d2, file_name=TEST_PATH_2, create=True)

    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", can_access_dataset=lambda instance: instance != d2
    ) as export_store:
        export_store.export_collection(hc1)

    assert json.loads((tmp_path / store.ATTRS_FILENAME_JOBS).read_text()) == []


def test_export_without_unreadable_content_imports_it_as_discarded(tmp_path):
    app, u = _export_history_with_an_unreadable_output(tmp_path)
    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)

    import_options = store.ImportOptions(discarded_data=store.ImportDiscardedDataType.ALLOW)
    _perform_import_from_directory(tmp_path, app, u, import_history, import_options=import_options)

    readable, unreadable = import_history.datasets
    assert readable.state == model.Dataset.states.OK
    assert unreadable.name == "unreadable.bed"
    assert unreadable.state == model.Dataset.states.DISCARDED
    assert unreadable.peek is None


def setup_history_with_implicit_conversion():
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)

    intermediate_ext = "bam"
    intermediate_implicit_hda = model.HistoryDatasetAssociation(
        extension=intermediate_ext, create_dataset=True, flush=False, history=h
    )
    intermediate_implicit_hda.hid = d2.hid
    convert_ext = "fasta"
    implicit_hda = model.HistoryDatasetAssociation(extension=convert_ext, create_dataset=True, flush=False, history=h)
    implicit_hda.hid = d2.hid
    # this adds and flushes the result...
    intermediate_implicit_hda.attach_implicitly_converted_dataset(app.model.context, implicit_hda, convert_ext)
    d2.attach_implicitly_converted_dataset(app.model.context, intermediate_implicit_hda, intermediate_ext)

    app.object_store.update_from_file(intermediate_implicit_hda.dataset, file_name=TEST_PATH_2_CONVERTED, create=True)
    app.object_store.update_from_file(implicit_hda.dataset, file_name=TEST_PATH_2_CONVERTED, create=True)

    assert len(h.active_datasets) == 4
    return app, h, implicit_hda


def test_import_export_history_with_implicit_conversion():
    app, h, _ = setup_history_with_implicit_conversion()
    imported_history = _import_export_history(app, h, export_files="copy", include_hidden=True)

    assert len(imported_history.active_datasets) == 4
    recovered_hda_2 = imported_history.active_datasets[1]
    assert recovered_hda_2.implicitly_converted_datasets
    intermediate_conversion = recovered_hda_2.implicitly_converted_datasets[0]
    assert intermediate_conversion.type == "bam"
    intermediate_hda = intermediate_conversion.dataset
    assert intermediate_hda.implicitly_converted_datasets
    final_conversion = intermediate_hda.implicitly_converted_datasets[0]

    assert final_conversion.type == "fasta"
    assert final_conversion.dataset == imported_history.active_datasets[-1]

    # implicit conversions have the same HID... ensure this property is recovered...
    assert imported_history.active_datasets[2].hid == imported_history.active_datasets[1].hid


def test_import_export_history_with_implicit_conversion_parents_purged():
    app, h, implicit_hda = setup_history_with_implicit_conversion()
    # Purge parents
    parent = implicit_hda.implicitly_converted_parent_datasets[0].parent_hda
    parent.dataset.purged = True
    grandparent = parent.implicitly_converted_parent_datasets[0].parent_hda
    grandparent.dataset.purged = True
    app.model.context.commit()
    imported_history = _import_export_history(app, h, export_files="copy", include_hidden=True)

    assert len(imported_history.active_datasets) == 2
    assert len(imported_history.datasets) == 4
    imported_implicit_hda = imported_history.active_datasets[1]
    assert imported_implicit_hda.extension == "fasta"

    # implicit conversions have the same HID... ensure this property is recovered...
    assert imported_implicit_hda.hid == implicit_hda.hid
    assert imported_implicit_hda.implicitly_converted_parent_datasets
    intermediate_implicit_conversion = imported_implicit_hda.implicitly_converted_parent_datasets[0]
    intermediate_hda = intermediate_implicit_conversion.parent_hda
    assert intermediate_hda.hid == implicit_hda.hid
    assert intermediate_hda.extension == "bam"
    assert intermediate_hda.implicitly_converted_datasets
    assert intermediate_hda.implicitly_converted_parent_datasets
    first_implicit_conversion = intermediate_hda.implicitly_converted_parent_datasets[0]
    source_hda = first_implicit_conversion.parent_hda
    assert source_hda.hid == implicit_hda.hid
    assert source_hda.extension == "txt"


def test_import_export_history_with_implicit_conversion_and_extra_files():
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)

    convert_ext = "fasta"
    implicit_hda = model.HistoryDatasetAssociation(extension=convert_ext, create_dataset=True, flush=False, history=h)
    implicit_hda.hid = d2.hid
    # this adds and flushes the result...
    d2.attach_implicitly_converted_dataset(app.model.context, implicit_hda, convert_ext)
    app.object_store.update_from_file(implicit_hda.dataset, file_name=TEST_PATH_2_CONVERTED, create=True)

    d2.dataset.create_extra_files_path()
    assert implicit_hda.dataset is not None
    implicit_hda.dataset.create_extra_files_path()

    app.write_primary_file(d2, "cool primary file 1")
    app.write_composite_file(d2, "cool composite file", "child_file")

    app.write_primary_file(implicit_hda, "cool primary file implicit")
    app.write_composite_file(implicit_hda, "cool composite file implicit", "child_file_converted")

    assert len(h.active_datasets) == 3
    imported_history = _import_export_history(app, h, export_files="copy", include_hidden=True)

    assert len(imported_history.active_datasets) == 3
    recovered_hda_2 = imported_history.active_datasets[1]
    assert recovered_hda_2.implicitly_converted_datasets
    imported_conversion = recovered_hda_2.implicitly_converted_datasets[0]
    assert imported_conversion.type == "fasta"
    assert imported_conversion.dataset == imported_history.active_datasets[2]

    # implicit conversions have the same HID... ensure this property is recovered...
    assert imported_history.active_datasets[2].hid == imported_history.active_datasets[1].hid

    _assert_extra_files_has_parent_directory_with_single_file_containing(
        imported_history.active_datasets[1], "child_file", "cool composite file"
    )

    _assert_extra_files_has_parent_directory_with_single_file_containing(
        imported_history.active_datasets[2], "child_file_converted", "cool composite file implicit"
    )


def test_import_export_bag_archive():
    """Test a simple job import/export using a BagIt archive."""
    dest_parent = mkdtemp()
    dest_export = os.path.join(dest_parent, "moo.tgz")

    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)

    with store.BagArchiveModelExportStore(
        dest_export, app=app, bag_archiver="tgz", export_files="copy"
    ) as export_store:
        export_store.export_history(h)

    model_store = store.BagArchiveImportModelStore(dest_export, app=app, user=u)
    with model_store.target_history(default_history=None) as imported_history:
        model_store.perform_import(imported_history)

    _assert_simple_cat_job_imported(imported_history)


def test_import_export_datasets():
    """Test a simple job import/export using a directory."""
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": False})
    u = h.user

    _perform_import_from_directory(temp_directory, app, u, import_history)

    datasets = import_history.datasets
    assert len(datasets) == 2
    imported_job = datasets[1].creating_job
    assert imported_job
    assert imported_job.output_datasets
    assert imported_job.output_datasets[0].dataset == datasets[1]

    assert imported_job.input_datasets
    assert imported_job.input_datasets[0].dataset == datasets[0]


def test_import_from_dict():
    fixture_context = setup_fixture_context_with_history()
    import_dict = one_hda_model_store_dict()
    perform_import_from_store_dict(fixture_context, import_dict)
    import_history = fixture_context.history

    datasets = import_history.datasets
    assert len(datasets) == 1
    imported_hda = datasets[0]
    assert imported_hda.name == "my cool name"
    assert imported_hda.hid == 1
    # it wasn't deleted going in but we delete discarded datasets by default
    assert imported_hda.state == "deferred"
    assert not imported_hda.deleted

    assert imported_hda.dataset is not None
    assert len(imported_hda.dataset.hashes) == 1
    assert len(imported_hda.dataset.sources) == 1
    assert imported_hda.dataset.created_from_basename == "dataset.txt"
    imported_dataset_hash = imported_hda.dataset.hashes[0]
    imported_dataset_source = imported_hda.dataset.sources[0]
    assert imported_dataset_hash.hash_function == TEST_HASH_FUNCTION
    assert imported_dataset_hash.hash_value == TEST_HASH_VALUE
    assert imported_dataset_source.source_uri == TEST_SOURCE_URI


def test_import_library_from_dict():
    fixture_context = setup_fixture_context_with_history()
    import_dict = one_ld_library_model_store_dict()
    import_options = store.ImportOptions()
    import_options.allow_library_creation = True
    perform_import_from_store_dict(fixture_context, import_dict, import_options=import_options)

    sa_session = fixture_context.sa_session
    all_libraries = sa_session.scalars(select(model.Library)).all()
    assert len(all_libraries) == 1, len(all_libraries)
    all_lddas = sa_session.scalars(select(model.LibraryDatasetDatasetAssociation)).all()
    assert len(all_lddas) == 1, len(all_lddas)


@pytest.mark.parametrize(
    "extension, expected_extension",
    [
        ("notadatatype", "data"),
        ("bed", "bed"),
        ("auto", "auto"),
    ],
)
def test_import_from_dict_unregistered_extension(extension, expected_extension):
    fixture_context = setup_fixture_context_with_history()
    import_dict = one_hda_model_store_dict()
    import_dict["datasets"][0]["extension"] = extension
    perform_import_from_store_dict(fixture_context, import_dict)
    assert fixture_context.history.datasets[0].extension == expected_extension


def test_import_library_from_dict_unregistered_extension():
    fixture_context = setup_fixture_context_with_history()
    import_dict = one_ld_library_model_store_dict()
    import_dict["datasets"][0]["extension"] = "not_a_registered_datatype"
    import_options = store.ImportOptions()
    import_options.allow_library_creation = True
    perform_import_from_store_dict(fixture_context, import_dict, import_options=import_options)
    ldda = fixture_context.sa_session.scalars(select(model.LibraryDatasetDatasetAssociation)).one()
    assert ldda.extension == "data"


@pytest.mark.parametrize(
    "keep_unregistered_extensions, expected_extension",
    [
        (False, "data"),
        # Job output imports leave the replacement, and its job message, to the job wrapper.
        (True, "not_a_registered_datatype"),
    ],
)
def test_import_edit_dataset_unregistered_extension(keep_unregistered_extensions, expected_extension):
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    datasets_metadata_path = os.path.join(temp_directory, store.ATTRS_FILENAME_DATASETS)
    with open(datasets_metadata_path) as f:
        datasets_metadata = json.load(f)
    datasets_metadata[0]["extension"] = "not_a_registered_datatype"
    with open(datasets_metadata_path, "w") as f:
        json.dump(datasets_metadata, f)

    import_options = store.ImportOptions(allow_edit=True, keep_unregistered_extensions=keep_unregistered_extensions)
    _perform_import_from_directory(temp_directory, app, h.user, import_history, import_options)

    assert h.datasets[0].extension == expected_extension


def test_import_allow_discarded():
    fixture_context = setup_fixture_context_with_history()
    import_dict = one_hda_model_store_dict(include_source=False)
    import_options = store.ImportOptions(
        discarded_data=store.ImportDiscardedDataType.ALLOW,
    )
    perform_import_from_store_dict(fixture_context, import_dict, import_options=import_options)
    import_history = fixture_context.history
    datasets = import_history.datasets
    assert len(datasets) == 1
    imported_hda = datasets[0]
    assert imported_hda.name == "my cool name"
    assert imported_hda.hid == 1
    # it wasn't deleted going in but we delete discarded datasets by default
    assert imported_hda.state == "discarded"
    assert not imported_hda.deleted
    assert not imported_hda.metadata_deferred


def test_import_deferred_metadata():
    fixture_context = setup_fixture_context_with_history()
    import_dict = deferred_hda_model_store_dict(metadata_deferred=True)
    import_options = store.ImportOptions(
        discarded_data=store.ImportDiscardedDataType.ALLOW,
    )
    perform_import_from_store_dict(fixture_context, import_dict, import_options=import_options)
    import_history = fixture_context.history
    datasets = import_history.datasets
    assert len(datasets) == 1
    imported_hda = datasets[0]
    assert imported_hda.name == "my cool name"
    assert imported_hda.hid == 1
    # it wasn't deleted going in but we delete discarded datasets by default
    assert imported_hda.state == "deferred"
    assert not imported_hda.deleted
    assert imported_hda.metadata_deferred


def test_import_library_require_permissions():
    """Verify library creation (import) is off by default."""
    app = _mock_app()
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")

    library = model.Library(name="my library 1", description="my library description", synopsis="my synopsis")
    root_folder = model.LibraryFolder(name="my library 1", description="folder description")
    library.root_folder = root_folder
    sa_session.add_all((library, root_folder))
    app.commit()

    temp_directory = mkdtemp()
    with store.DirectoryModelExportStore(temp_directory, app=app) as export_store:
        export_store.export_library(library)

    error_caught = False
    try:
        import_model_store = store.get_import_model_store_for_directory(temp_directory, app=app, user=u)
        import_model_store.perform_import()
    except AssertionError:
        # TODO: throw and catch a better exception...
        error_caught = True

    assert error_caught


def test_serialize_fetch_job_encodes_request_ids():
    app = _mock_app()
    job = model.Job()
    job.tool_id = "__DATA_FETCH__"
    request = {
        "targets": [
            {
                "destination": {"type": "library_folder", "library_folder_id": 3},
                "elements": [{"src": "pasted", "paste_content": "1 2 3", "object_id": 7}],
            }
        ]
    }
    job.add_parameter("request_json", json.dumps(json.dumps(request)))
    app.add_and_commit(job)

    exported = job.serialize(app.security, model.SerializationOptions(for_edit=False))
    target = json.loads(exported["params"]["request_json"])["targets"][0]
    assert target["destination"]["library_folder_id"] == app.security.encode_id(3, kind="model_export")
    assert target["elements"][0]["object_id"] == app.security.encode_id(7, kind="model_export")

    for_edit = job.serialize(app.security, model.SerializationOptions(for_edit=True))
    assert json.loads(for_edit["params"]["request_json"]) == request


def test_import_export_library(tmp_path):
    """Test basics of library, library folder, and library dataset import/export."""
    app = _mock_app()
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")

    library = model.Library(name="my library 1", description="my library description", synopsis="my synopsis")
    root_folder = model.LibraryFolder(name="my library 1", description="folder description")
    library.root_folder = root_folder
    sa_session.add_all((library, root_folder))
    app.commit()

    subfolder = model.LibraryFolder(name="sub folder 1", description="sub folder")
    root_folder.add_folder(subfolder)
    sa_session.add(subfolder)

    ld = model.LibraryDataset(folder=root_folder, name="my name", info="my library dataset")
    ldda = model.LibraryDatasetDatasetAssociation(create_dataset=True, flush=False)
    ld.library_dataset_dataset_association = ldda
    root_folder.add_library_dataset(ld)

    sa_session.add(ld)
    sa_session.add(ldda)

    app.commit()
    assert len(root_folder.datasets) == 1
    assert len(root_folder.folders) == 1

    with store.DirectoryModelExportStore(tmp_path, app=app) as export_store:
        export_store.export_library(library)

    import_model_store = store.get_import_model_store_for_directory(
        tmp_path, app=app, user=u, import_options=store.ImportOptions(allow_library_creation=True)
    )
    import_model_store.perform_import()

    all_libraries = sa_session.scalars(select(model.Library)).all()
    assert len(all_libraries) == 2, len(all_libraries)
    all_lddas = sa_session.scalars(select(model.LibraryDatasetDatasetAssociation)).all()
    assert len(all_lddas) == 2, len(all_lddas)

    new_library = [lib for lib in all_libraries if lib.id != library.id][0]
    assert new_library.name == "my library 1"
    assert new_library.description == "my library description"
    assert new_library.synopsis == "my synopsis"

    new_root = new_library.root_folder
    assert new_root
    assert new_root.name == "my library 1"

    assert len(new_root.folders) == 1
    assert len(new_root.datasets) == 1


def test_import_export_invocation():
    app = _mock_app()
    workflow_invocation = _setup_invocation(app)
    temp_directory = mkdtemp()
    with store.DirectoryModelExportStore(temp_directory, app=app) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)

    sa_session = app.model.context
    h2 = model.History(user=workflow_invocation.user)
    sa_session.add(h2)
    app.commit()

    import_model_store = store.get_import_model_store_for_directory(
        temp_directory, app=app, user=workflow_invocation.user, import_options=store.ImportOptions()
    )
    import_model_store.perform_import(history=h2)


def validate_crate_metadata(as_dict):
    assert as_dict["@context"] == "https://w3id.org/ro/crate/1.1/context"


def validate_has_pl_galaxy(ro_crate: ROCrate):
    programming_language = ro_crate.mainEntity.get("programmingLanguage")
    assert programming_language
    assert programming_language.id == "https://w3id.org/workflowhub/workflow-ro-crate#galaxy"
    assert programming_language.name == "Galaxy"
    assert programming_language.url == "https://galaxyproject.org/"


def validate_organize_action(ro_crate: ROCrate):
    organize_action = next((x for x in ro_crate.contextual_entities if x.type == "OrganizeAction"), None)
    assert organize_action


def validate_has_mit_license(ro_crate: ROCrate):
    found_license = False
    for e in ro_crate.get_entities():
        if e.id == "./":
            assert e["license"] == "MIT"
            found_license = True
    assert found_license


def validate_creators(ro_crate: ROCrate):
    """
    Validate that creators (Person and Organization) are correctly added.
    """
    creators = ro_crate.mainEntity.get("creator")
    assert creators, "No creators found in the RO-Crate"

    for creator in creators:
        assert creator["@type"] in {"Person", "Organization"}
        if creator["@type"] == "Person":
            assert "name" in creator
            assert "orcid" in creator or "identifier" in creator
            assert "email" in creator
        elif creator["@type"] == "Organization":
            assert "name" in creator
            assert "url" in creator


def validate_based_on(ro_crate: ROCrate):
    """Upstream works are linked via isBasedOn and credit their own creators, not the workflow's."""
    based_on = ro_crate.mainEntity.get("isBasedOn")
    assert based_on
    assert based_on[0].id == "https://doi.org/10.5281/zenodo.12192442"
    assert based_on[0].type == "SoftwareSourceCode"
    assert based_on[0]["name"] == "nf-core/demo"
    assert based_on[0]["version"] == "1.0.2"
    assert [creator["name"] for creator in based_on[0]["creator"]] == ["Carol"]
    assert "Carol" not in [creator["name"] for creator in ro_crate.mainEntity.get("creator")]
    assert [work["version"] for work in based_on] == ["1.0.2", "1.0.1", "1.0.0"]
    assert based_on[1].id == "https://github.com/nf-core/demo"


def validate_steps(ro_crate: ROCrate):
    """
    Validate that workflow steps (HowToStep) are correctly added.
    """
    steps = ro_crate.mainEntity.get("step")
    assert steps, "No steps found in the RO-Crate"

    for i, step in enumerate(steps, start=1):
        assert step["@type"] == "HowToStep"
        assert step["position"] == i
        assert "name" in step
        assert "description" in step or step["description"] is None


def validate_tools(ro_crate: ROCrate):
    """
    Validate that tools (SoftwareApplication) are correctly added.
    """
    tools = ro_crate.mainEntity.get("hasPart")
    assert tools, "No tools found in the RO-Crate"

    tool_ids = set()
    for tool in tools:
        assert tool["@type"] == "SoftwareApplication"
        assert "name" in tool
        assert "version" in tool
        assert "description" in tool or tool["description"] is None
        assert tool.id not in tool_ids, "Duplicate tool found"
        tool_ids.add(tool.id)


def validate_has_readme(ro_crate: ROCrate):
    found_readme = False
    for e in ro_crate.get_entities():
        if e.id == "README.md":
            assert e.type == "File"
            assert e["encodingFormat"] == "text/markdown"
            # assert e["about"] == "./"
            found_readme = True
    assert found_readme


def open_ro_crate(crate_directory):
    metadata_json_path = crate_directory / "ro-crate-metadata.json"
    with metadata_json_path.open() as f:
        metadata_json = json.load(f)
    validate_crate_metadata(metadata_json)
    crate = ROCrate(crate_directory)
    return crate


def validate_history_crate_directory(crate_directory):
    # first validate against the base RO-Crate spec
    validate_with_roc_validator(crate_directory=crate_directory, profile="ro-crate-1.1")

    # then do Galaxy-specific validation
    crate = open_ro_crate(crate_directory)
    validate_has_readme(crate)


def validate_main_entity(ro_crate: ROCrate):
    workflow = ro_crate.mainEntity
    assert workflow
    assert workflow.id.endswith(".gxwf.yml")
    assert workflow["name"]
    assert workflow["name"] == "Test Workflow"
    assert "SoftwareSourceCode" in workflow.type
    assert "ComputationalWorkflow" in workflow.type
    assert len(workflow["input"]) == 1
    assert len(workflow["output"]) == 1


def validate_create_action(ro_crate: ROCrate):
    workflow = ro_crate.mainEntity
    actions = [_ for _ in ro_crate.contextual_entities if "CreateAction" in _.type]
    assert len(actions) == 1
    wf_action = actions[0]
    assert wf_action["instrument"]
    assert wf_action["instrument"] is workflow
    wf_objects = wf_action["object"]
    wf_results = wf_action["result"]
    assert len(wf_objects) == 1
    assert len(wf_results) == 1
    for entity in wf_results:
        if entity.id.endswith(".txt"):
            assert "File" in entity.type
            wf_output_file = entity
            assert wf_output_file["encodingFormat"] == "text/plain"
            assert wf_output_file["exampleOfWork"] is workflow["output"][0]


def validate_other_entities(ro_crate: ROCrate):
    workflow = ro_crate.mainEntity
    inputs = workflow["input"]
    outputs = workflow["output"]
    assert inputs[0]["additionalType"] == "File"
    assert outputs[0]["additionalType"] == "File"

    for entity in inputs + outputs:
        assert "FormalParameter" in entity.type

    sel = [_ for _ in ro_crate.contextual_entities if "OrganizeAction" in _.type]
    assert len(sel) == 1
    engine_action = sel[0]
    assert "SoftwareApplication" in engine_action["instrument"].type


def validate_invocation_crate_directory(crate_directory):
    # first validate against the Workflow Run Crate profile
    validate_with_roc_validator(crate_directory=crate_directory, profile="workflow-run-crate-0.5")

    # then do Galaxy-specific validation
    crate = open_ro_crate(crate_directory)
    for e in crate.contextual_entities:
        print(e.type)

    validate_main_entity(crate)
    validate_create_action(crate)
    validate_other_entities(crate)
    validate_has_pl_galaxy(crate)
    validate_organize_action(crate)
    validate_has_mit_license(crate)
    validate_creators(crate)
    validate_steps(crate)
    validate_tools(crate)
    # validate_has_readme(crate)


def validate_invocation_collection_crate_directory(crate_directory):
    # first validate against the Workflow Run Crate profile
    validate_with_roc_validator(crate_directory=crate_directory, profile="workflow-run-crate-0.5")

    # then do Galaxy-specific validation
    ro_crate = open_ro_crate(crate_directory)
    workflow = ro_crate.mainEntity
    root = ro_crate.root_dataset
    actions = [_ for _ in ro_crate.contextual_entities if "CreateAction" in _.type]
    assert len(actions) == 1
    wf_action = actions[0]
    assert wf_action in root["mentions"]
    assert len(workflow["input"]) == 2
    assert len(workflow["output"]) == 1
    assert len(root["mentions"]) == 4
    collections = [_ for _ in ro_crate.contextual_entities if "Collection" in _.type]
    assert len(collections) == 3
    collection = collections[0]
    assert collection.type == "Collection"
    assert (
        collection["additionalType"]
        == "https://training.galaxyproject.org/training-material/faqs/galaxy/collections_build_list.html"
    )
    assert len(collection["hasPart"]) == 2
    for dataset in collection["hasPart"]:
        assert dataset in root["hasPart"]


def validate_with_roc_validator(crate_directory, profile):
    settings = services.ValidationSettings(
        rocrate_uri=crate_directory,
        profile_identifier=profile,
        requirement_severity=models.Severity.REQUIRED,
        abort_on_first=False,  # do not stop on first issue
    )

    result = services.validate(settings)

    issues = result.get_issues()
    assert len(issues) == 0, f"RO-Crate is invalid: {[issue.message for issue in issues]}"


def test_export_history_with_missing_hid(tmp_path):
    # The dataset's hid was used to compose the file name during the export but it
    # can be missing sometimes. We now use the dataset's encoded id instead.
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    # Remove hid from d1
    d1.hid = None
    app.commit()

    with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy") as export_store:
        export_store.export_history(history)


def _export_history_statement_count(tmp_path, n, copy_levels=0):
    app = _mock_app()
    u = model.User(email="export@example.com", password="password")
    history = model.History(name="Test History", user=u)
    datasets = _create_datasets(app.model.context, history, n)
    job = model.Job()
    job.user = u
    job.tool_id = "cat1"
    for i, dataset in enumerate(datasets):
        dataset.state = model.Dataset.states.OK
        dataset.tags.append(
            model.HistoryDatasetAssociationTagAssociation(
                user=u, tag=model.Tag(name=f"t{i}"), user_tname=f"t{i}", value="v"
            )
        )
        dataset.annotations.append(model.HistoryDatasetAssociationAnnotationAssociation(user=u, annotation="a"))
        dataset.dataset.hashes.append(model.DatasetHash(hash_function="MD5", hash_value="abc"))
        source = model.DatasetSource(source_uri="http://example.org/x")
        source.hashes.append(model.DatasetSourceHash(hash_function="MD5", hash_value="abc"))
        dataset.dataset.sources.append(source)
        job.add_output_dataset(f"out{i}", dataset)
    app.add_and_commit(history, job, *datasets)
    for dataset in datasets:
        app.write_primary_file(dataset, "hello world")

    # Each level copies the previous history's datasets into a new history.
    for level in range(copy_levels):
        history = model.History(name=f"Copy {level + 1}", user=u)
        copies = []
        for dataset in datasets:
            copy = dataset.copy(flush=False)
            copy.history = history
            copies.append(copy)
        app.add_and_commit(history, *copies)
        datasets = copies
    app.model.session.expire_all()

    statements = []

    def count_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(app.model.engine, "before_cursor_execute", count_statement)
    try:
        with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy") as export_store:
            export_store.export_history(history)
    finally:
        event.remove(app.model.engine, "before_cursor_execute", count_statement)
    return len(statements)


@pytest.mark.parametrize("copy_levels", [0, 1, 2])
def test_export_history_statement_count_does_not_grow_with_datasets(tmp_path, copy_levels):
    # Relationships read for every exported dataset are loaded with the datasets,
    # not lazily one dataset at a time: https://github.com/galaxyproject/galaxy/issues/23038
    assert _export_history_statement_count(tmp_path / "3", 3, copy_levels) == _export_history_statement_count(
        tmp_path / "30", 30, copy_levels
    )


def test_export_history_missing_file_fails(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)
    os.remove(d1.get_file_name())

    with pytest.raises(Exception, match="Cannot export history dataset"):
        with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy") as export_store:
            export_store.export_history(history)


def test_export_history_ignore_errors_discards_missing_files(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)
    os.remove(d1.get_file_name())

    with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy", ignore_errors=True) as export_store:
        export_store.export_history(history)

    datasets_attrs = json.loads((tmp_path / store.ATTRS_FILENAME_DATASETS).read_text())
    attrs_by_hid = {attrs["hid"]: attrs for attrs in datasets_attrs}
    assert attrs_by_hid[d1.hid]["state"] == model.Dataset.states.DISCARDED
    assert "file_name" not in attrs_by_hid[d1.hid]
    assert attrs_by_hid[d2.hid]["state"] == model.Dataset.states.OK
    assert "file_name" in attrs_by_hid[d2.hid]

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)
    _perform_import_from_directory(tmp_path, app, u, import_history)
    imported_by_hid = {hda.hid: hda for hda in import_history.datasets}
    assert imported_by_hid[d1.hid].state == model.Dataset.states.DISCARDED
    assert imported_by_hid[d1.hid].deleted
    assert imported_by_hid[d2.hid].state == model.Dataset.states.OK


def test_export_history_to_ro_crate(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    with store.ROCrateModelExportStore(tmp_path, app=app) as export_store:
        export_store.export_history(history)
    validate_history_crate_directory(tmp_path)


def test_export_invocation_to_ro_crate(tmp_path):
    app = _mock_app()
    workflow_invocation = _setup_invocation(app)
    with store.ROCrateModelExportStore(tmp_path, app=app) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)
    validate_invocation_crate_directory(tmp_path)
    validate_based_on(open_ro_crate(tmp_path))


@pytest.mark.parametrize("reverse", [False, True])
def test_ro_crate_main_entity_is_the_exported_workflow(tmp_path, monkeypatch, reverse):
    # The order of a directory listing is arbitrary, the main workflow must not depend on it.
    app = _mock_app()
    workflow_invocation = _setup_invocation(app)
    subworkflow = _workflow_from_steps(workflow_invocation.user, [])
    subworkflow.name = "Test Subworkflow"
    subworkflow_step = model.WorkflowStep()
    subworkflow_step.order_index = 2
    subworkflow_step.type = "subworkflow"
    subworkflow_step.subworkflow = subworkflow
    workflow_invocation.workflow.steps.append(subworkflow_step)
    subworkflow_invocation = workflow_invocation.create_subworkflow_invocation_for_step(subworkflow_step)
    app.add_and_commit(subworkflow, subworkflow_step, subworkflow_invocation)

    listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda path: sorted(listdir(path), reverse=reverse))
    with store.ROCrateModelExportStore(tmp_path, app=app) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)

    assert len(list((tmp_path / "workflows").glob("*.gxwf.yml"))) == 2
    workflow_key = app.security.encode_id(workflow_invocation.workflow.id, kind="model_export")
    main_entity = open_ro_crate(tmp_path).mainEntity
    assert main_entity.id == f"workflows/{workflow_key}.gxwf.yml"
    assert main_entity["subjectOf"].id == f"workflows/{workflow_key}.abstract.cwl"


def test_export_simple_invocation_to_ro_crate(tmp_path):
    app = _mock_app()
    workflow_invocation = _setup_simple_invocation(app)
    with store.ROCrateModelExportStore(tmp_path, app=app) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)
    validate_invocation_crate_directory(tmp_path)


@pytest.mark.xfail(
    sys.version_info >= (3, 10),
    reason="Awaiting resolution of validator issue https://github.com/crs4/rocrate-validator/issues/62",
)
def test_export_collection_invocation_to_ro_crate(tmp_path):
    app = _mock_app()
    workflow_invocation = _setup_collection_invocation(app)
    with store.ROCrateModelExportStore(tmp_path, app=app) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)
    validate_invocation_collection_crate_directory(tmp_path)


def test_export_invocation_to_ro_crate_archive(tmp_path):
    app = _mock_app()
    workflow_invocation = _setup_invocation(app)

    crate_zip = tmp_path / "crate.zip"
    crate_directory = tmp_path / "crate"
    with store.ROCrateArchiveModelExportStore(crate_zip, app=app, export_files="symlink") as export_store:
        export_store.export_workflow_invocation(workflow_invocation)
    with CompressedFile(crate_zip) as compressed_file:
        assert compressed_file.file_type == "zip"
        compressed_file.extract(crate_directory)
    validate_invocation_crate_directory(crate_directory)


def _read_datasets_mapping(directory):
    """Read the mapping strictly as IANA TSV: one record per line, no quoting."""
    mapping_path = os.path.join(directory, DATASETS_MAPPING_FILENAME)
    with open(mapping_path, encoding="utf-8", newline="") as mapping_file:
        header, *lines = mapping_file.read().splitlines()
    fieldnames = header.split("\t")
    rows = [dict(zip(fieldnames, line.split("\t"), strict=True)) for line in lines]
    return fieldnames, rows


def test_history_export_writes_datasets_mapping(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)
    d1.name = 'my "cool" dataset, with comma'
    app.commit()

    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.export_history(history)

    fieldnames, rows = _read_datasets_mapping(tmp_path)
    assert fieldnames == [
        "hid",
        "name",
        "exported_file",
        "extension",
        "state",
        "collection_name",
        "element_identifier",
        "tags",
        "annotation",
        "file_size",
        "create_time",
        "update_time",
    ]
    assert len(rows) == 2
    rows_by_hid = {row["hid"]: row for row in rows}
    assert rows_by_hid[str(d1.hid)]["name"] == 'my "cool" dataset, with comma'
    assert rows_by_hid[str(d2.hid)]["name"] == d2.name
    for row in rows:
        assert row["exported_file"]
        assert os.path.exists(os.path.join(tmp_path, row["exported_file"]))


def test_history_export_tar_includes_datasets_mapping(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    tar_path = str(tmp_path / "history.tgz")
    with store.TarModelExportStore(
        tar_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.export_history(history)

    with tarfile.open(tar_path) as tar:
        assert DATASETS_MAPPING_FILENAME in tar.getnames()


def test_history_ro_crate_registers_datasets_mapping(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    with store.ROCrateModelExportStore(tmp_path, app=app, include_datasets_mapping=True) as export_store:
        export_store.export_history(history)

    assert os.path.exists(os.path.join(tmp_path, DATASETS_MAPPING_FILENAME))
    crate = ROCrate(str(tmp_path))
    assert DATASETS_MAPPING_FILENAME in [entity.id for entity in crate.get_entities()]


def test_invocation_ro_crate_registers_datasets_mapping(tmp_path):
    app = _mock_app()
    workflow_invocation = _setup_invocation(app)

    with store.ROCrateModelExportStore(tmp_path, app=app, include_datasets_mapping=True) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)

    assert os.path.exists(os.path.join(tmp_path, DATASETS_MAPPING_FILENAME))
    crate = ROCrate(str(tmp_path))
    assert DATASETS_MAPPING_FILENAME in [entity.id for entity in crate.get_entities()]


def test_invocation_ro_crate_archive_includes_datasets_mapping(tmp_path):
    app = _mock_app()
    workflow_invocation = _setup_invocation(app)

    crate_zip = tmp_path / "crate.zip"
    crate_directory = tmp_path / "crate"
    with store.ROCrateArchiveModelExportStore(
        crate_zip, app=app, export_files="symlink", include_datasets_mapping=True
    ) as export_store:
        export_store.export_workflow_invocation(workflow_invocation)
    with CompressedFile(crate_zip) as compressed_file:
        assert compressed_file.file_type == "zip"
        compressed_file.extract(crate_directory)
    assert os.path.exists(crate_directory / DATASETS_MAPPING_FILENAME)
    crate = ROCrate(str(crate_directory))
    assert DATASETS_MAPPING_FILENAME in [entity.id for entity in crate.get_entities()]


def test_datasets_mapping_includes_provenance_only_datasets(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.add_dataset(d1, include_files=False)

    _, rows = _read_datasets_mapping(tmp_path)
    assert len(rows) == 1
    assert rows[0]["hid"] == str(d1.hid)
    assert rows[0]["name"] == d1.name
    assert rows[0]["exported_file"] == ""


def test_history_export_survives_mapping_failure(tmp_path, monkeypatch):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    def fail(*args, **kwargs):
        raise RuntimeError("mapping boom")

    monkeypatch.setattr(store, "write_datasets_mapping", fail)
    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.export_history(history)

    assert os.path.exists(os.path.join(tmp_path, store.ATTRS_FILENAME_HISTORY))
    assert not os.path.exists(os.path.join(tmp_path, DATASETS_MAPPING_FILENAME))


def test_datasets_mapping_is_opt_in(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy") as export_store:
        export_store.export_history(history)

    assert os.path.exists(os.path.join(tmp_path, store.ATTRS_FILENAME_HISTORY))
    assert not os.path.exists(os.path.join(tmp_path, DATASETS_MAPPING_FILENAME))


def test_export_store_factory_writes_datasets_mapping(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)

    tar_path = str(tmp_path / "history.tgz")
    with store.get_export_store_factory(app, "tgz", export_files="copy")(tar_path) as export_store:
        export_store.export_history(history)

    with tarfile.open(tar_path) as tar:
        assert DATASETS_MAPPING_FILENAME in tar.getnames()


def test_datasets_mapping_is_plain_tsv(tmp_path):
    app = _mock_app()
    u, history, d1, d2, j = _setup_simple_cat_job(app)
    d1.name = '5" UTR\tregion'
    d1.annotation = "first line\nsecond line"
    app.commit()

    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.add_dataset(d1)

    _, rows = _read_datasets_mapping(tmp_path)
    assert len(rows) == 1
    assert rows[0]["name"] == '5" UTR region'
    assert rows[0]["annotation"] == "first line second line"


def test_history_export_maps_collection_elements(tmp_path):
    app = _mock_app()
    u, history, c1, c2, c3, hc1, hc2, hc3, j = _setup_simple_collection_job(app)
    d1, d2 = (element.hda for element in c1.elements)
    d3 = c2.elements[1].hda

    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.export_history(history)

    _, rows = _read_datasets_mapping(tmp_path)
    rows_by_hid = {row["hid"]: row for row in rows}
    assert rows_by_hid[str(d1.hid)]["collection_name"] == "HistoryCollectionTest1; HistoryCollectionTest2"
    assert rows_by_hid[str(d1.hid)]["element_identifier"] == "forward; forward"
    assert rows_by_hid[str(d2.hid)]["collection_name"] == "HistoryCollectionTest1"
    assert rows_by_hid[str(d2.hid)]["element_identifier"] == "reverse"
    assert rows_by_hid[str(d3.hid)]["collection_name"] == "HistoryCollectionTest2"
    assert rows_by_hid[str(d3.hid)]["element_identifier"] == "reverse"


def test_datasets_mapping_uses_nested_element_identifier_paths(tmp_path):
    app = _mock_app()
    sa_session = app.model.context
    u = model.User(email="nested@example.com", password="password")
    h = model.History(name="Nested", user=u)
    forward, reverse = _create_datasets(sa_session, h, 2)
    pair = model.DatasetCollection(collection_type="paired")
    model.DatasetCollectionElement(collection=pair, element=forward, element_identifier="forward", element_index=0)
    model.DatasetCollectionElement(collection=pair, element=reverse, element_identifier="reverse", element_index=1)
    samples = model.DatasetCollection(collection_type="list:paired")
    model.DatasetCollectionElement(collection=samples, element=pair, element_identifier="sample1", element_index=0)
    hdca = model.HistoryDatasetCollectionAssociation(history=h, hid=3, collection=samples, name="Samples")
    app.add_and_commit(hdca)

    with store.DirectoryModelExportStore(
        tmp_path, app=app, export_files="copy", include_datasets_mapping=True
    ) as export_store:
        export_store.export_history(h)

    _, rows = _read_datasets_mapping(tmp_path)
    identifiers = {row["hid"]: row["element_identifier"] for row in rows}
    assert identifiers == {str(forward.hid): "sample1/forward", str(reverse.hid): "sample1/reverse"}


def _serialized_hda_dict():
    return {
        "hid": 4,
        "name": "my dataset",
        "file_name": "datasets/my_dataset_abc123.txt",
        "extension": "txt",
        "state": "ok",
        "tags": ["tag1", "tag2:value"],
        "annotation": "some annotation",
        "create_time": "2026-09-29 11:42:47.123456",
        "update_time": "2026-09-29 12:00:00.000000",
        "encoded_id": "abc123",
    }


def test_mapping_row_projects_serialized_dict():
    row = mapping_row(
        MappingEntry(
            serialized=_serialized_hda_dict(),
            file_size="42",
            collections=[CollectionMembership("my collection", "sample1/forward")],
        )
    )
    assert row == {
        "hid": "4",
        "name": "my dataset",
        "exported_file": "datasets/my_dataset_abc123.txt",
        "extension": "txt",
        "state": "ok",
        "collection_name": "my collection",
        "element_identifier": "sample1/forward",
        "tags": "tag1,tag2:value",
        "annotation": "some annotation",
        "file_size": "42",
        "create_time": "2026-09-29 11:42:47.123456",
        "update_time": "2026-09-29 12:00:00.000000",
    }


def test_mapping_row_tolerates_missing_keys():
    row = mapping_row(
        MappingEntry(serialized={"name": "library file", "extension": "txt"}, file_size="", collections=[])
    )
    assert row["name"] == "library file"
    assert row["hid"] == ""
    assert row["exported_file"] == ""
    assert row["state"] == ""
    assert row["tags"] == ""
    assert row["annotation"] == ""
    assert row["collection_name"] == ""
    assert row["element_identifier"] == ""


def test_mapping_row_replaces_tabs_and_line_breaks():
    serialized = {**_serialized_hda_dict(), "name": 'a\tb "c"', "annotation": "line one\r\nline two"}
    row = mapping_row(MappingEntry(serialized=serialized, file_size="", collections=[]))
    assert row["name"] == 'a b "c"'
    assert row["annotation"] == "line one line two"


def test_finalize_job_state():
    """Verify jobs are given finalized states on import."""
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": False})
    u = h.user

    with open(os.path.join(temp_directory, store.ATTRS_FILENAME_JOBS)) as f:
        job_attrs = json.load(f)

    for job in job_attrs:
        job["state"] = "queued"

    with open(os.path.join(temp_directory, store.ATTRS_FILENAME_JOBS), "w") as f:
        json.dump(job_attrs, f)

    _perform_import_from_directory(temp_directory, app, u, import_history)

    datasets = import_history.datasets
    assert len(datasets) == 2
    imported_job = datasets[1].creating_job
    assert imported_job
    assert imported_job.state == model.Job.states.ERROR


def test_import_traceback_handling():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": False})
    u = h.user
    traceback_message = "Oh no, a traceback here!!!"

    with open(os.path.join(temp_directory, store.TRACEBACK), "w") as f:
        f.write(traceback_message)

    with pytest.raises(store.FileTracebackException) as exc:
        _perform_import_from_directory(temp_directory, app, u, import_history)
    assert exc.value.traceback == traceback_message


def test_export_history_with_orphan_icjja(tmp_path):
    """Orphan ImplicitCollectionJobsJobAssociation rows (job_id NULL) are
    persisted by the import path when an ICJ references a job key not in
    object_import_tracker.jobs_by_key. The next export crashes in
    get_identifier(j_a.job=None); ignore_errors skips the orphan."""
    app = _mock_app()
    u, h, _d1, _d2, j = _setup_simple_cat_job(app)

    icj = model.ImplicitCollectionJobs()
    linked = model.ImplicitCollectionJobsJobAssociation()
    linked.order_index = 0
    linked.implicit_collection_jobs = icj
    linked.job = j
    to_orphan = model.ImplicitCollectionJobsJobAssociation()
    to_orphan.order_index = 1
    to_orphan.implicit_collection_jobs = icj
    to_orphan.job = j
    app.add_and_commit(icj, linked, to_orphan)

    # Mimic the post-import state: drop the FK so the row becomes an orphan.
    to_orphan.job = None  # type: ignore[assignment]
    app.commit()

    with pytest.raises(AttributeError):
        with store.TarModelExportStore(str(tmp_path / "strict.tgz"), app=app, export_files="copy") as export_store:
            export_store.export_history(h)

    tolerant_archive = str(tmp_path / "tolerant.tgz")
    with store.TarModelExportStore(tolerant_archive, app=app, export_files="copy", ignore_errors=True) as export_store:
        export_store.export_history(h)

    imported_history = import_archive(tolerant_archive, app, u)
    imported_job = imported_history.datasets[1].creating_job
    imported_icj = imported_job.implicit_collection_jobs_association.implicit_collection_jobs
    assert len(imported_icj.jobs) == 1


def test_import_export_history_with_implicit_collection_jobs():
    app = _mock_app()
    sa_session = app.model.context
    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)
    d1, d2 = _create_datasets(sa_session, h, 2)
    collection = model.DatasetCollection(collection_type="list")
    hdca = model.HistoryDatasetCollectionAssociation(
        history=h, hid=3, collection=collection, name="mapped output", implicit_output_name="out_file1"
    )
    icj = model.ImplicitCollectionJobs()
    hdca.implicit_collection_jobs = icj
    to_add: list[model.RepresentById] = [h, hdca, icj]
    for index, dataset in enumerate([d1, d2]):
        model.DatasetCollectionElement(
            collection=collection, element=dataset, element_identifier=f"e{index}", element_index=index
        )
        job = model.Job()
        job.user = u
        job.tool_id = "cat1"
        job.add_output_dataset("out_file1", dataset)
        job.add_output_dataset_collection("out_file1", hdca)
        icja = model.ImplicitCollectionJobsJobAssociation()
        icja.order_index = index
        icja.implicit_collection_jobs = icj
        icja.job = job
        to_add.extend([job, icja])
    app.add_and_commit(*to_add)

    imported_history = _import_export_history(app, h)

    [imported_hdca] = imported_history.active_dataset_collections
    imported_icj = imported_hdca.implicit_collection_jobs
    assert imported_icj is not None
    assert imported_icj is not icj
    element_jobs = [element.element_object.creating_job for element in imported_hdca.collection.elements]
    assert [icja.job for icja in imported_icj.jobs] == element_jobs


def test_export_history_with_null_param_id(tmp_path):
    """Job params shaped {"src": "hda"|"hdca"|"dce", "id": null} are persisted
    by the import path at model/store/__init__.py:1860-1888 when a referenced
    HDA/HDCA/DCE can't be resolved. Strict export raises in
    get_identifier_for_id; ignore_errors passes the null through.

    Reproducing the on-disk state directly: the only producer is the import
    path itself, so deleting the referenced HDA wouldn't null the persisted
    param JSON."""
    app = _mock_app()
    u, h, _d1, _d2, j = _setup_simple_cat_job(app)
    j.parameters = [model.JobParameter(name="input1", value=json.dumps({"src": "hda", "id": None}))]
    app.commit()

    with pytest.raises(NotImplementedError):
        with store.TarModelExportStore(str(tmp_path / "strict.tgz"), app=app, export_files="copy") as export_store:
            export_store.export_history(h)

    tolerant_archive = str(tmp_path / "tolerant.tgz")
    with store.TarModelExportStore(tolerant_archive, app=app, export_files="copy", ignore_errors=True) as export_store:
        export_store.export_history(h)

    imported_history = import_archive(tolerant_archive, app, u)
    imported_job = imported_history.datasets[1].creating_job
    assert json.loads(imported_job.raw_param_dict()["input1"]) == {"src": "hda", "id": None}


def test_import_export_edit_datasets():
    """Test modifying existing HDA and dataset metadata with import."""
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    u = h.user

    # Fabric editing metadata...
    datasets_metadata_path = os.path.join(temp_directory, store.ATTRS_FILENAME_DATASETS)
    with open(datasets_metadata_path) as f:
        datasets_metadata = json.load(f)

    datasets_metadata[0]["name"] = "my new name 0"
    datasets_metadata[1]["name"] = "my new name 1"

    assert "dataset" in datasets_metadata[0]
    datasets_metadata[0]["dataset"]["object_store_id"] = "foo1"

    with open(datasets_metadata_path, "w") as f:
        json.dump(datasets_metadata, f)

    _perform_import_from_directory(temp_directory, app, u, import_history, store.ImportOptions(allow_edit=True))

    datasets = import_history.datasets
    assert len(datasets) == 0

    d1 = h.datasets[0]
    d2 = h.datasets[1]

    assert d1.name == "my new name 0", d1.name
    assert d2.name == "my new name 1", d2.name
    assert d1.dataset.object_store_id == "foo1", d1.dataset.object_store_id


def test_import_export_edit_collection(tmp_path):
    """Test modifying existing collections with imports."""
    app = _mock_app()
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)

    c1 = model.DatasetCollection(collection_type="list", populated=False)
    hc1 = model.HistoryDatasetCollectionAssociation(history=h, hid=1, collection=c1, name="HistoryCollectionTest1")

    sa_session.add(hc1)
    sa_session.add(h)
    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)

    with store.DirectoryModelExportStore(tmp_path, app=app, for_edit=True) as export_store:
        export_store.add_dataset_collection(hc1)

    # Fabric editing metadata for collection...
    collections_metadata_path = os.path.join(tmp_path, store.ATTRS_FILENAME_COLLECTIONS)
    datasets_metadata_path = os.path.join(tmp_path, store.ATTRS_FILENAME_DATASETS)
    with open(collections_metadata_path) as f:
        hdcas_metadata = json.load(f)

    assert len(hdcas_metadata) == 1
    hdca_metadata = hdcas_metadata[0]
    assert hdca_metadata
    assert "id" in hdca_metadata
    assert "collection" in hdca_metadata
    collection_metadata = hdca_metadata["collection"]
    assert "populated_state" in collection_metadata
    assert collection_metadata["populated_state"] == model.DatasetCollection.populated_states.NEW

    collection_metadata["populated_state"] = model.DatasetCollection.populated_states.OK

    d1 = model.HistoryDatasetAssociation(extension="txt", create_dataset=True, flush=False)
    d1.hid = 1
    d2 = model.HistoryDatasetAssociation(extension="txt", create_dataset=True, flush=False)
    d2.hid = 2
    serialization_options = model.SerializationOptions(for_edit=True)
    dataset_list = [
        d1.serialize(app.security, serialization_options),
        d2.serialize(app.security, serialization_options),
    ]

    dc = model.DatasetCollection(
        id=collection_metadata["id"],
        collection_type="list",
        element_count=2,
    )
    dc.populated_state = model.DatasetCollection.populated_states.OK
    dce1 = model.DatasetCollectionElement(
        element=d1,
        element_index=0,
        element_identifier="first",
    )
    dce2 = model.DatasetCollectionElement(
        element=d2,
        element_index=1,
        element_identifier="second",
    )
    dc.elements = [dce1, dce2]
    with open(datasets_metadata_path, "w") as datasets_f:
        json.dump(dataset_list, datasets_f)

    hdca_metadata["collection"] = dc.serialize(app.security, serialization_options)
    with open(collections_metadata_path, "w") as collections_f:
        json.dump(hdcas_metadata, collections_f)

    _perform_import_from_directory(tmp_path, app, u, import_history, store.ImportOptions(allow_edit=True))

    sa_session.refresh(c1)
    assert c1.populated_state == model.DatasetCollection.populated_states.OK, c1.populated_state
    assert len(c1.elements) == 2


def test_import_export_composite_datasets(tmp_path):
    app = _mock_app()
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)

    d1 = _create_datasets(sa_session, h, 1, extension="html")[0]
    d1.dataset.create_extra_files_path()
    app.add_and_commit(h, d1)

    app.write_primary_file(d1, "cool primary file")
    app.write_composite_file(d1, "cool composite file", "child_file")

    with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy") as export_store:
        export_store.add_dataset(d1)

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)
    _perform_import_from_directory(tmp_path, app, u, import_history)
    assert len(import_history.datasets) == 1
    import_dataset = import_history.datasets[0]
    _assert_extra_files_has_parent_directory_with_single_file_containing(
        import_dataset, "child_file", "cool composite file"
    )


def test_export_history_with_extra_files_but_no_primary_file(tmp_path):
    # Regression test for https://github.com/galaxyproject/galaxy/issues/20678
    app = _mock_app()
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)

    d1 = _create_datasets(sa_session, h, 1, extension="html")[0]
    d1.state = model.Dataset.states.PAUSED
    app.add_and_commit(h, d1)

    app.write_composite_file(d1, "partial output", "child_file")
    assert not os.path.exists(d1.get_file_name())
    assert d1.extra_files_path_exists()

    with store.DirectoryModelExportStore(tmp_path, app=app, export_files="copy") as export_store:
        export_store.export_history(h)

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)
    _perform_import_from_directory(tmp_path, app, u, import_history)
    assert len(import_history.datasets) == 1


def _outside_absolute(outside_dir, export_dir):
    return str(outside_dir)


def _outside_relative(outside_dir, export_dir):
    return os.path.relpath(outside_dir, export_dir)


def _outside_symlink(outside_dir, export_dir):
    os.symlink(outside_dir, export_dir / "linked_files")
    return "linked_files"


@pytest.mark.parametrize("extra_files_path", [_outside_absolute, _outside_relative, _outside_symlink])
def test_import_refuses_extra_files_outside_archive(tmp_path, extra_files_path):
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "not_in_archive").write_text("not in archive")
    export_dir = tmp_path / "export"
    app = _mock_app()
    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)
    d1 = _create_datasets(app.model.context, h, 1)[0]
    app.add_and_commit(h, d1)
    app.write_primary_file(d1, "cool primary file")
    with store.DirectoryModelExportStore(export_dir, app=app, export_files="copy") as export_store:
        export_store.add_dataset(d1)
    attrs_path = export_dir / store.ATTRS_FILENAME_DATASETS
    datasets_attrs = json.loads(attrs_path.read_text())
    datasets_attrs[0]["extra_files_path"] = extra_files_path(outside_dir, export_dir)
    attrs_path.write_text(json.dumps(datasets_attrs))

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)
    with pytest.raises(MalformedContents, match="Invalid dataset path"):
        _perform_import_from_directory(export_dir, app, u, import_history)


def _assert_extra_files_has_parent_directory_with_single_file_containing(
    dataset, expected_file_name, expected_contents
):
    root_extra_files_path = dataset.extra_files_path
    assert len(os.listdir(root_extra_files_path)) == 1
    assert os.listdir(root_extra_files_path)[0] == "parent_dir"
    composite_sub_dir = os.path.join(root_extra_files_path, "parent_dir")
    child_files = os.listdir(composite_sub_dir)
    assert len(child_files) == 1
    assert child_files[0] == expected_file_name
    with open(os.path.join(composite_sub_dir, child_files[0])) as f:
        contents = f.read()
        assert contents == expected_contents


def test_edit_metadata_files(tmp_path):
    app = _mock_app(store_by="uuid")
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)

    d1 = _create_datasets(sa_session, h, 1, extension="bam")[0]
    app.add_and_commit(h, d1)
    index = NamedTemporaryFile("w")
    index.write("cool bam index")
    metadata_dict = {"bam_index": MetadataTempFile.from_JSON({"kwds": {}, "filename": index.name})}
    d1.metadata.from_JSON_dict(json_dict=metadata_dict)
    assert d1.metadata.bam_index
    assert isinstance(d1.metadata.bam_index, model.MetadataFile)
    app.commit()
    bam_index = d1.metadata.bam_index

    with store.DirectoryModelExportStore(tmp_path, app=app, for_edit=True, strip_metadata_files=False) as export_store:
        export_store.add_dataset(d1)

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)
    _perform_import_from_directory(tmp_path, app, u, import_history, store.ImportOptions(allow_edit=True))
    app.commit()

    metadata_file_ids = sa_session.scalars(select(model.MetadataFile.id).filter_by(uuid=bam_index.uuid)).all()
    assert metadata_file_ids == [bam_index.id]
    assert d1.metadata.bam_index == bam_index


def test_import_new_dataset_with_metadata_file_uuid_of_other_dataset(tmp_path):
    app = _mock_app(store_by="uuid")
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)
    d1 = _create_datasets(sa_session, h, 1, extension="bam")[0]
    app.add_and_commit(h, d1)
    index = NamedTemporaryFile("w")
    index.write("cool bam index")
    metadata_dict = {"bam_index": MetadataTempFile.from_JSON({"kwds": {}, "filename": index.name})}
    d1.metadata.from_JSON_dict(json_dict=metadata_dict)
    app.commit()

    with store.DirectoryModelExportStore(tmp_path, app=app, for_edit=True, strip_metadata_files=False) as export_store:
        export_store.add_dataset(d1)
    _rewrite_export_as_new_datasets(tmp_path)

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)
    _perform_import_from_directory(tmp_path, app, u, import_history, store.ImportOptions(allow_edit=True))
    app.commit()

    assert import_history.datasets[0].metadata.bam_index is not None


def test_metadata_file_wrap_with_duplicate_uuid_rows():
    app = _mock_app(store_by="uuid")
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)
    d1 = _create_datasets(sa_session, h, 1, extension="bam")[0]
    bam_index = model.MetadataFile(dataset=d1, name="bam_index")
    app.add_and_commit(h, d1, bam_index)
    duplicate = model.MetadataFile(dataset=d1, name="bam_index", uuid=bam_index.uuid)
    app.add_and_commit(duplicate)
    d1._metadata = {"bam_index": str(bam_index.uuid)}

    assert d1.metadata.bam_index == bam_index


def test_sessionless_import_edit_datasets():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    # Create a model store without a session and import it.
    import_model_store = store.get_import_model_store_for_directory(
        temp_directory, import_options=store.ImportOptions(allow_dataset_object_edit=True, allow_edit=True)
    )
    import_model_store.perform_import()
    # Not using app.sa_session but a session mock that has a query/find pattern emulating usage
    # of real sa_session.
    assert isinstance(import_model_store.sa_session, SessionlessContext)
    d1 = import_model_store.sa_session.query(model.HistoryDatasetAssociation).find(h.datasets[0].id)
    d2 = import_model_store.sa_session.query(model.HistoryDatasetAssociation).find(h.datasets[1].id)
    assert d1 is not None
    assert d2 is not None


def test_import_job_with_output_copy():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    _edit_exported_dataset_attrs(temp_directory, lambda attrs: attrs[1]["metadata"].update(data_lines=42))
    hda = h.active_datasets[-1]
    # Simulate a copy being made of an output hda
    copy = hda.copy(new_name="output copy")
    # set extension to auto, should be changed to real extension when finalizing job
    copy.extension = "auto"
    app.add_and_commit(copy)
    _perform_edit_import(temp_directory, app)
    assert copy.extension == "txt"
    # data_lines is not part of the "auto" datatype's metadata spec, it must still be copied
    assert copy.metadata.data_lines == 42


def test_import_job_output_keeps_visibility_set_while_job_ran():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    hda = h.active_datasets[-1]
    # e.g. hidden by building a collection from it while the job was running
    hda.visible = False
    app.commit()
    _perform_edit_import(temp_directory, app)
    assert hda.visible is False


def test_import_errored_job_output_is_unhidden():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    _edit_exported_dataset_attrs(temp_directory, lambda attrs: attrs[1]["dataset"].update(state="error"))
    hda = h.active_datasets[-1]
    hda.visible = False
    app.commit()
    _perform_edit_import(temp_directory, app)
    assert hda.state == "error"
    assert hda.visible is True


@pytest.mark.parametrize(
    "info_from_job, expected_info",
    [
        pytest.param("", "my note", id="no_stdout"),
        # the job appends its stdout to the info it got at job setup
        pytest.param("\nhello from stdout", "my note\nhello from stdout", id="stdout_appended"),
    ],
)
def test_import_job_output_keeps_name_and_info_edited_while_job_ran(info_from_job, expected_info):
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    attrs_at_job_setup = store.load_datasets_attrs_by_id(temp_directory)
    _edit_exported_dataset_attrs(temp_directory, lambda attrs: attrs[1].update(info=info_from_job))
    hda = h.active_datasets[-1]
    hda.name = "renamed while running"
    hda.info = "my note"
    app.commit()
    _perform_edit_import(temp_directory, app, attrs_at_job_setup)
    assert hda.name == "renamed while running"
    assert hda.info == expected_info


def test_import_job_output_takes_name_and_info_set_by_job():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    attrs_at_job_setup = store.load_datasets_attrs_by_id(temp_directory)
    # e.g. provided by the tool in galaxy.json
    _edit_exported_dataset_attrs(
        temp_directory, lambda attrs: attrs[1].update(name="my dynamic name", info="my dynamic info")
    )
    hda = h.active_datasets[-1]
    hda.name = "renamed while running"
    hda.info = "my note"
    app.commit()
    _perform_edit_import(temp_directory, app, attrs_at_job_setup)
    assert hda.name == "my dynamic name"
    assert hda.info == "my dynamic info"


def test_import_existing_job_reports_state_without_applying_it():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    job = h.active_datasets[-1].creating_job
    assert job
    job.state = model.Job.states.RUNNING
    app.commit()
    import_model_store = store.get_import_model_store_for_directory(
        temp_directory, import_options=store.ImportOptions(allow_dataset_object_edit=True, allow_edit=True), app=app
    )
    object_import_tracker = import_model_store.perform_import()
    assert job.state == model.Job.states.RUNNING
    assert app.model.session.scalar(select(model.Job.state).where(model.Job.id == job.id)) == model.Job.states.RUNNING
    assert object_import_tracker.job_states_by_id == {job.id: model.Job.states.OK}


def test_import_datasets_with_ids_fails_if_not_editing_models():
    app, h, temp_directory, import_history = _setup_simple_export({"for_edit": True})
    u = h.user

    caught = None
    try:
        _perform_import_from_directory(temp_directory, app, u, import_history, store.ImportOptions(allow_edit=False))
    except AssertionError as e:
        # TODO: catch a better exception
        caught = e
    assert caught


class CatJob(NamedTuple):
    app: "TestApp"
    history: model.History
    input: model.HistoryDatasetAssociation
    output: model.HistoryDatasetAssociation
    job: model.Job


@pytest.fixture
def cat_job():
    app = _mock_app(store_by="uuid")
    u, h, d1, d2, j = _setup_simple_cat_job(app)
    return CatJob(app, h, d1, d2, j)


def _export_for_edit(directory, cat_job, *datasets):
    with store.DirectoryModelExportStore(
        directory, app=cat_job.app, for_edit=True, strip_metadata_files=False
    ) as export_store:
        for dataset in datasets:
            export_store.add_dataset(dataset)


def _edit_dataset_attrs(directory, **attributes):
    attrs_path = directory / store.ATTRS_FILENAME_DATASETS
    datasets_attrs = json.loads(attrs_path.read_text())
    datasets_attrs[0].update(attributes)
    attrs_path.write_text(json.dumps(datasets_attrs))
    return datasets_attrs[0]


def _import_job_outputs(directory, cat_job, allow_dataset_file_edit=True):
    import_options = store.ImportOptions(
        allow_dataset_object_edit=True,
        allow_edit=True,
        editable_objects=store.EditableObjects(cat_job.job, allow_dataset_file_edit=allow_dataset_file_edit),
    )
    _perform_import_from_directory(directory, cat_job.app, cat_job.history.user, cat_job.history, import_options)


def test_import_edits_job_outputs(tmp_path, cat_job):
    _export_for_edit(tmp_path, cat_job, cat_job.output)
    _edit_dataset_attrs(tmp_path, name="edited")
    _import_job_outputs(tmp_path, cat_job)
    assert cat_job.output.name == "edited"


def test_import_accepts_sessionless_string_ids(cat_job):
    store.EditableObjects(cat_job.job).assert_editable(model.Job, str(cat_job.job.id))


def test_import_edits_library_folders_the_user_can_add_to(cat_job):
    editable = store.EditableObjects(cat_job.job, can_add_to_library_folder=lambda folder_id: folder_id == 7)
    editable.assert_editable(model.LibraryFolder, 7)
    with pytest.raises(MalformedContents, match="may not edit"):
        editable.assert_editable(model.LibraryFolder, 8)


def _forge_input_edit(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.input)


def _forge_dataset_swap(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.output)
    dataset_attrs = json.loads((directory / store.ATTRS_FILENAME_DATASETS).read_text())[0]["dataset"]
    _edit_dataset_attrs(directory, dataset={**dataset_attrs, "id": cat_job.input.dataset.id})


def _forge_collection_edit(directory, cat_job):
    collection = model.DatasetCollection(collection_type="list")
    hdca = model.HistoryDatasetCollectionAssociation(history=cat_job.history, hid=3, collection=collection)
    cat_job.app.add_and_commit(hdca)
    _export_for_edit(directory, cat_job, cat_job.output)
    with store.DirectoryModelExportStore(directory, app=cat_job.app, for_edit=True) as export_store:
        export_store.add_dataset_collection(hdca)


def _forge_job_edit(directory, cat_job):
    other_job = model.Job()
    other_job.user = cat_job.history.user
    other_job.tool_id = "cat1"
    other_job.state = model.Job.states.OK
    cat_job.app.add_and_commit(other_job)
    _export_for_edit(directory, cat_job, cat_job.output)
    jobs_attrs_path = directory / store.ATTRS_FILENAME_JOBS
    jobs_attrs = json.loads(jobs_attrs_path.read_text())
    jobs_attrs[0]["id"] = other_job.id
    jobs_attrs_path.write_text(json.dumps(jobs_attrs))


@pytest.mark.parametrize("forge", [_forge_input_edit, _forge_dataset_swap, _forge_collection_edit, _forge_job_edit])
def test_import_refuses_objects_that_are_not_job_outputs(tmp_path, cat_job, forge):
    forge(tmp_path, cat_job)
    with pytest.raises(MalformedContents, match="may not edit"):
        _import_job_outputs(tmp_path, cat_job)


def test_import_refuses_metadata_file_of_another_dataset(tmp_path, cat_job):
    index = NamedTemporaryFile("w")
    index.write("cool bam index")
    index.flush()
    cat_job.input.extension = "bam"
    cat_job.input.metadata.from_JSON_dict(
        json_dict={"bam_index": MetadataTempFile.from_JSON({"kwds": {}, "filename": index.name})}
    )
    cat_job.app.commit()
    _export_for_edit(tmp_path, cat_job, cat_job.input)
    _rewrite_export_as_new_datasets(tmp_path)
    with pytest.raises(MalformedContents, match="may not reuse metadata file"):
        _import_job_outputs(tmp_path, cat_job)


def _forge_external_filename(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.output)
    dataset_attrs = json.loads((directory / store.ATTRS_FILENAME_DATASETS).read_text())[0]["dataset"]
    _edit_dataset_attrs(directory, dataset={**dataset_attrs, "external_filename": str(TEST_PATH_1)})


def _forge_object_store_move(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.output)
    dataset_attrs = json.loads((directory / store.ATTRS_FILENAME_DATASETS).read_text())[0]["dataset"]
    _edit_dataset_attrs(directory, dataset={**dataset_attrs, "object_store_id": "other"})


def _forge_uuid_change(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.output)
    dataset_attrs = json.loads((directory / store.ATTRS_FILENAME_DATASETS).read_text())[0]["dataset"]
    _edit_dataset_attrs(directory, dataset={**dataset_attrs, "uuid": str(uuid4())})


def _forge_new_dataset_in_user_object_store(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.output)
    _rewrite_export_as_new_datasets(directory)
    _edit_dataset_attrs(directory, dataset={"object_store_id": "user_objects://another-users-store"})


def _forge_new_dataset_in_other_object_store(directory, cat_job):
    _export_for_edit(directory, cat_job, cat_job.output)
    _rewrite_export_as_new_datasets(directory)
    _edit_dataset_attrs(directory, dataset={"object_store_id": "other"})


@pytest.mark.parametrize(
    "forge",
    [
        _forge_external_filename,
        _forge_object_store_move,
        _forge_uuid_change,
        _forge_new_dataset_in_user_object_store,
        _forge_new_dataset_in_other_object_store,
    ],
)
def test_user_defined_tool_import_refuses_dataset_file_edits(tmp_path, cat_job, forge):
    forge(tmp_path, cat_job)
    with pytest.raises(MalformedContents, match="may not (link|move|change)"):
        _import_job_outputs(tmp_path, cat_job, allow_dataset_file_edit=False)


def test_user_defined_tool_import_accepts_new_dataset_in_job_object_store(tmp_path, cat_job):
    object_store_id = "files1"
    cat_job.output.dataset.object_store_id = object_store_id
    cat_job.app.commit()
    _export_for_edit(tmp_path, cat_job, cat_job.output)
    _rewrite_export_as_new_datasets(tmp_path)
    _edit_dataset_attrs(tmp_path, dataset={"object_store_id": object_store_id})
    _import_job_outputs(tmp_path, cat_job, allow_dataset_file_edit=False)
    new_datasets = [hda for hda in cat_job.history.datasets if hda.id not in (cat_job.input.id, cat_job.output.id)]
    assert [hda.dataset.object_store_id for hda in new_datasets] == [object_store_id]


# The import gives a new dataset the uuid in any of these.
NEW_DATASET_UUID_FIELDS = ["dataset.uuid", "uuid", "dataset_uuid"]


def _export_new_dataset_with_uuid(directory, cat_job, field, uuid):
    """A new dataset under ``uuid``. Given in ``uuid`` or ``dataset_uuid``, the dataset brings a file, which the
    import writes to the object store as it reads the dataset."""
    _export_for_edit(directory, cat_job, cat_job.output)
    _rewrite_export_as_new_datasets(directory)
    if field == "dataset.uuid":
        _edit_dataset_attrs(directory, dataset={"uuid": uuid})
    else:
        (directory / "new_dataset.txt").write_text("written by the job\n")
        _edit_dataset_attrs(directory, file_name="new_dataset.txt", **{field: uuid})


@pytest.mark.parametrize("field", NEW_DATASET_UUID_FIELDS)
def test_import_gives_a_new_dataset_an_unused_uuid(tmp_path, cat_job, field):
    uuid = str(uuid4())
    _export_new_dataset_with_uuid(tmp_path, cat_job, field, uuid)
    _import_job_outputs(tmp_path, cat_job)
    new_datasets = [hda for hda in cat_job.history.datasets if hda.id not in (cat_job.input.id, cat_job.output.id)]
    assert [str(hda.dataset.uuid) for hda in new_datasets] == [uuid]


@pytest.mark.parametrize("field", NEW_DATASET_UUID_FIELDS)
def test_import_refuses_new_dataset_the_uuid_of_another_dataset(tmp_path, cat_job, field):
    # The database refuses a second dataset with a uuid only when the import flushes. By then the import has
    # written the new dataset's file, which with datasets stored by uuid is the other dataset's.
    other = cat_job.input.dataset
    object_store = cat_job.app.object_store
    object_store.update_from_file(other, file_name=TEST_PATH_1, create=True)
    other_content = object_store.get_data(other)
    _export_new_dataset_with_uuid(tmp_path, cat_job, field, str(other.uuid))
    with pytest.raises(MalformedContents, match="may not give a new dataset the uuid of another dataset"):
        _import_job_outputs(tmp_path, cat_job)
    assert object_store.get_data(other) == other_content


def test_import_looks_up_the_uuids_of_its_new_datasets_at_once(tmp_path, cat_job):
    # A job can discover many datasets, looking up each one's uuid on its own makes the import slow.
    _export_for_edit(tmp_path, cat_job, cat_job.output)
    _rewrite_export_as_new_datasets(tmp_path)
    attrs_path = tmp_path / store.ATTRS_FILENAME_DATASETS
    [dataset_attrs] = json.loads(attrs_path.read_text())
    new_datasets = [{**dataset_attrs, "encoded_id": f"new{i}", "dataset": {"uuid": str(uuid4())}} for i in range(5)]
    attrs_path.write_text(json.dumps(new_datasets))
    statements: list[str] = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    engine = cat_job.app.model.engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        _import_job_outputs(tmp_path, cat_job)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len([s for s in statements if "FROM dataset" in s and "WHERE dataset.uuid" in s]) == 1
    assert len(cat_job.history.datasets) == 2 + len(new_datasets)


def test_import_refuses_changing_an_outputs_uuid_for_any_tool(tmp_path, cat_job):
    # Galaxy issues an output's upload targets under its uuid, so this holds for tools that may edit dataset files.
    _forge_uuid_change(tmp_path, cat_job)
    with pytest.raises(MalformedContents, match="may not change the uuid of an existing dataset"):
        _import_job_outputs(tmp_path, cat_job)


def test_import_refuses_an_invalid_uuid(tmp_path, cat_job):
    _export_new_dataset_with_uuid(tmp_path, cat_job, "dataset.uuid", "not-a-uuid")
    with pytest.raises(MalformedContents, match="Invalid uuid"):
        _import_job_outputs(tmp_path, cat_job)


def _setup_simple_export(export_kwds):
    app = _mock_app()

    u, h, d1, d2, j = _setup_simple_cat_job(app)

    import_history = model.History(name="Test History for Import", user=u)
    app.add_and_commit(import_history)

    temp_directory = mkdtemp()
    with store.DirectoryModelExportStore(temp_directory, app=app, **export_kwds) as export_store:
        export_store.add_dataset(d1)
        export_store.add_dataset(d2)

    return app, h, temp_directory, import_history


def _edit_exported_dataset_attrs(temp_directory, edit):
    datasets_attrs_path = os.path.join(temp_directory, store.ATTRS_FILENAME_DATASETS)
    with open(datasets_attrs_path) as f:
        datasets_attrs = json.load(f)
    edit(datasets_attrs)
    with open(datasets_attrs_path, "w") as f:
        json.dump(datasets_attrs, f)


def _perform_edit_import(temp_directory, app, datasets_attrs_at_job_setup=None):
    import_options = store.ImportOptions(
        allow_dataset_object_edit=True,
        allow_edit=True,
        datasets_attrs_at_job_setup=datasets_attrs_at_job_setup,
    )
    import_model_store = store.get_import_model_store_for_directory(
        temp_directory, import_options=import_options, app=app
    )
    import_model_store.perform_import()


def _assert_simple_cat_job_imported(imported_history, state="ok"):
    assert imported_history.name == "imported from archive: Test History"

    datasets = imported_history.datasets
    assert len(datasets) == 2
    assert datasets[0].state == datasets[1].state == state
    imported_job = datasets[1].creating_job
    assert imported_job
    assert imported_job.state == state
    assert imported_job.output_datasets
    assert imported_job.output_datasets[0].dataset == datasets[1]

    assert imported_job.input_datasets
    assert imported_job.input_datasets[0].dataset == datasets[0]

    with open(datasets[0].get_file_name()) as f:
        assert f.read().startswith("chr1    4225    19670")
    with open(datasets[1].get_file_name()) as f:
        assert f.read().startswith("chr1\t147962192\t147962580\tNM_005997_cds_0_0_chr1_147962193_r\t0\t-")


def _setup_simple_cat_job(app, state="ok"):
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)

    d1, d2 = _create_datasets(sa_session, h, 2)
    d1.state = d2.state = state

    j = model.Job()
    j.user = u
    j.tool_id = "cat1"
    j.state = state

    j.add_input_dataset("input1", d1)
    j.add_output_dataset("out_file1", d2)

    app.add_and_commit(d1, d2, h, j)

    app.object_store.update_from_file(d1, file_name=TEST_PATH_1, create=True)
    app.object_store.update_from_file(d2, file_name=TEST_PATH_2, create=True)

    return u, h, d1, d2, j


def _setup_invocation(app):
    sa_session = app.model.context

    # Set up a user, history, datasets, and job
    u, h, d1, d2, j = _setup_simple_cat_job(app)
    j.parameters = [model.JobParameter(name="index_path", value='"/old/path/human"')]

    # Create a workflow
    workflow = model.Workflow()
    workflow.license = "MIT"
    workflow.name = "Test Workflow"
    workflow.creator_metadata = [
        {"class": "Person", "name": "Alice", "identifier": "0000-0001-2345-6789", "email": "alice@example.com"},
    ]
    workflow.is_based_on = [
        {
            "class": "SoftwareSourceCode",
            "name": "nf-core/demo",
            "url": "https://github.com/nf-core/demo",
            "version": "1.0.2",
            "identifier": "https://doi.org/10.5281/zenodo.12192442",
            "creator": [{"class": "Person", "name": "Carol", "identifier": "https://orcid.org/0000-0003-4567-8901"}],
        },
        {
            "class": "SoftwareSourceCode",
            "name": "nf-core/demo",
            "url": "https://github.com/nf-core/demo",
            "version": "1.0.1",
        },
        {
            "class": "SoftwareSourceCode",
            "name": "nf-core/demo",
            "url": "https://github.com/nf-core/demo",
            "version": "1.0.0",
        },
    ]

    # Create and associate a data_input step
    workflow_step_1 = model.WorkflowStep()
    workflow_step_1.order_index = 0
    workflow_step_1.type = "data_input"
    workflow_step_1.label = "Input Step"
    workflow.steps.append(workflow_step_1)
    sa_session.add(workflow_step_1)  # Persist step in the session

    # Create and associate a tool step
    workflow_step_2 = model.WorkflowStep()
    workflow_step_2.order_index = 0
    workflow_step_2.type = "tool"
    workflow_step_2.tool_id = "example_tool"
    workflow_step_2.tool_version = "1.0"
    workflow_step_2.label = "Example Tool Step"
    workflow.steps.append(workflow_step_2)
    sa_session.add(workflow_step_2)  # Persist step in the session

    sa_session.add(workflow)  # Persist the workflow itself

    # Create a workflow invocation
    workflow_invocation = _invocation_for_workflow(u, workflow)

    # Associate invocation step for data_input
    invocation_step_1 = model.WorkflowInvocationStep()
    invocation_step_1.workflow_step = workflow_step_1
    invocation_step_1.job = j
    sa_session.add(invocation_step_1)

    # Associate invocation step for tool
    invocation_step_2 = model.WorkflowInvocationStep()
    invocation_step_2.workflow_step = workflow_step_2
    sa_session.add(invocation_step_2)

    # Add steps to the invocation
    workflow_invocation.steps = [invocation_step_1, invocation_step_2]
    workflow_invocation.user = u
    workflow_invocation.add_input(d1, step=workflow_step_1)

    # Add workflow output associated with the tool step
    wf_output = model.WorkflowOutput(workflow_step_2, label="output_label")
    workflow_invocation.add_output(wf_output, workflow_step_2, d2)

    # Commit the workflow and invocation
    app.add_and_commit(workflow_invocation)

    return workflow_invocation


def _setup_simple_collection_job(app, state="ok"):
    sa_session = app.model.context

    u = model.User(email="collection@example.com", password="password")
    h = model.History(name="Test History", user=u)

    d1, d2, d3, d4 = _create_datasets(sa_session, h, 4)

    c1 = model.DatasetCollection(collection_type="list")
    hc1 = model.HistoryDatasetCollectionAssociation(history=h, hid=1, collection=c1, name="HistoryCollectionTest1")
    dce1 = model.DatasetCollectionElement(collection=c1, element=d1, element_identifier="forward", element_index=0)
    dce2 = model.DatasetCollectionElement(collection=c1, element=d2, element_identifier="reverse", element_index=1)

    c2 = model.DatasetCollection(collection_type="list")
    hc2 = model.HistoryDatasetCollectionAssociation(history=h, hid=2, collection=c2, name="HistoryCollectionTest2")
    dce3 = model.DatasetCollectionElement(collection=c2, element=d1, element_identifier="forward", element_index=0)
    dce4 = model.DatasetCollectionElement(collection=c2, element=d3, element_identifier="reverse", element_index=1)

    c3 = model.DatasetCollection(collection_type="list")
    hc3 = model.HistoryDatasetCollectionAssociation(history=h, hid=3, collection=c3, name="HistoryCollectionTest3")
    dce5 = model.DatasetCollectionElement(collection=c3, element=d4, element_identifier="out", element_index=0)

    j = model.Job()
    j.user = h.user
    j.tool_id = "cat1"
    j.add_input_dataset("input1", d1)
    j.add_input_dataset("input2", d2)
    j.add_input_dataset("input3", d3)
    j.add_output_dataset("out_file1", d4)
    j.add_input_dataset_collection("input1_collect", hc1)
    j.add_input_dataset_collection("input2_collect", hc2)
    j.add_output_dataset_collection("output", hc3)

    sa_session.add(dce1)
    sa_session.add(dce2)
    sa_session.add(dce3)
    sa_session.add(dce4)
    sa_session.add(dce5)
    sa_session.add(hc1)
    sa_session.add(hc2)
    sa_session.add(hc3)
    sa_session.add(j)
    app.commit()

    return u, h, c1, c2, c3, hc1, hc2, hc3, j


def _setup_collection_invocation(app):
    sa_session = app.model.context

    u, h, c1, c2, c3, hc1, hc2, hc3, j = _setup_simple_collection_job(app)

    workflow_step_1 = model.WorkflowStep()
    workflow_step_1.order_index = 0
    workflow_step_1.type = "data_collection_input"
    workflow_step_1.tool_inputs = {}
    sa_session.add(workflow_step_1)
    workflow_1 = _workflow_from_steps(u, [workflow_step_1])
    workflow_1.license = "MIT"
    workflow_1.name = "Test Workflow"
    sa_session.add(workflow_1)
    workflow_invocation = _invocation_for_workflow(u, workflow_1)
    workflow_invocation.user = u
    workflow_invocation.add_input(hc1, step=workflow_step_1)
    workflow_invocation.add_input(hc2, step=workflow_step_1)
    wf_output = model.WorkflowOutput(workflow_step_1, label="output_label")
    workflow_invocation.add_output(wf_output, workflow_step_1, hc3)

    app.add_and_commit(workflow_invocation)
    return workflow_invocation


def _setup_simple_invocation(app):
    sa_session = app.model.context

    # Set up a simple user, history, datasets, and job
    u, h, d1, d2, j = _setup_simple_cat_job(app)
    j.parameters = [model.JobParameter(name="index_path", value='"/old/path/human"')]

    # Create a workflow
    workflow_step_1 = model.WorkflowStep()
    workflow_step_1.order_index = 0
    workflow_step_1.type = "data_input"
    workflow_step_1.tool_inputs = {}
    sa_session.add(workflow_step_1)
    workflow = _workflow_from_steps(u, [workflow_step_1])
    workflow.license = "MIT"
    workflow.name = "Test Workflow"
    workflow.creator_metadata = [
        {"class": "Person", "name": "Bob", "identifier": "0000-0002-3456-7890", "email": "bob@example.com"},
    ]

    # Create and associate a tool step
    workflow_step_tool = model.WorkflowStep()
    workflow_step_tool.order_index = 1
    workflow_step_tool.type = "tool"
    workflow_step_tool.tool_id = "example_tool"
    workflow_step_tool.tool_version = "1.0"
    workflow_step_tool.label = "Example Tool Step"
    workflow.steps.append(workflow_step_tool)

    sa_session.add(workflow)

    # Create a workflow invocation
    invocation = _invocation_for_workflow(u, workflow)
    invocation.add_input(d1, step=workflow_step_1)  # Associate input dataset
    wf_output = model.WorkflowOutput(workflow_step_tool, label="output_label")
    invocation.add_output(wf_output, workflow_step_tool, d2)  # Associate output dataset

    # Commit the workflow and invocation to the database
    app.add_and_commit(invocation)

    return invocation


def _import_export_history(app, h, dest_export=None, export_files=None, import_options=None, include_hidden=False):
    if dest_export is None:
        dest_parent = mkdtemp()
        dest_export = os.path.join(dest_parent, "moo.tgz")

    with store.TarModelExportStore(dest_export, app=app, export_files=export_files) as export_store:
        export_store.export_history(h, include_hidden=include_hidden)

    imported_history = import_archive(dest_export, app, h.user, import_options=import_options)
    assert imported_history
    return imported_history


def _perform_import_from_directory(directory, app, user, import_history, import_options=None):
    import_model_store = store.get_import_model_store_for_directory(
        directory, app=app, user=user, import_options=import_options
    )
    with import_model_store.target_history(default_history=import_history):
        import_model_store.perform_import(import_history)


def _rewrite_export_as_new_datasets(directory):
    # Drop the database identifiers so the import creates new HDAs instead of editing the exported ones.
    attrs_path = directory / "datasets_attrs.txt"
    datasets_attrs = json.loads(attrs_path.read_text())
    for i, dataset_attrs in enumerate(datasets_attrs):
        for key in ("id", "dataset", "uuid", "dataset_uuid"):
            dataset_attrs.pop(key, None)
        dataset_attrs["encoded_id"] = f"new{i}"
        dataset_attrs["state"] = "ok"
    attrs_path.write_text(json.dumps(datasets_attrs))


def _create_datasets(sa_session, history, n, extension="txt"):
    return [
        model.HistoryDatasetAssociation(
            extension=extension, history=history, create_dataset=True, sa_session=sa_session, hid=i + 1
        )
        for i in range(n)
    ]


class MockWorkflowContentsManager:
    def store_workflow_artifacts(self, directory, workflow_key, workflow, **kwd):
        path = os.path.join(directory, f"{workflow_key}.gxwf.yml")
        with open(path, "w") as f:
            f.write("MY COOL WORKFLOW!!!")
        path = os.path.join(directory, f"{workflow_key}.abstract.cwl")
        with open(path, "w") as f:
            f.write("MY COOL WORKFLOW as CWL!!!")

    def read_workflow_from_path(self, app, user, path, allow_in_directory=None):
        stored_workflow = model.StoredWorkflow()
        stored_workflow.user = user
        workflow_step_1 = model.WorkflowStep()
        workflow_step_1.order_index = 0
        workflow_step_1.type = "data_input"
        workflow = model.Workflow()
        workflow.steps = [workflow_step_1]
        stored_workflow.latest_workflow = workflow
        app.add_and_commit(stored_workflow, workflow)
        return workflow


class TestApp(GalaxyDataTestApp):
    workflow_contents_manager = MockWorkflowContentsManager()

    def add_and_commit(self, *objs):
        session = self.model.session
        session.add_all(objs)
        self.commit()

    def commit(self):
        session = self.model.session
        session.commit()

    def write_primary_file(self, dataset_instance, contents):
        primary = NamedTemporaryFile("w")
        primary.write(contents)
        primary.flush()
        self.object_store.update_from_file(
            dataset_instance.dataset, file_name=primary.name, create=True, preserve_symlinks=True
        )

    def write_composite_file(self, dataset_instance, contents, file_name):
        composite1 = NamedTemporaryFile("w")
        composite1.write(contents)
        composite1.flush()

        dataset_instance.dataset.create_extra_files_path()
        self.object_store.update_from_file(
            dataset_instance.dataset,
            extra_dir=os.path.normpath(os.path.join(dataset_instance.extra_files_path, "parent_dir")),
            alt_name=file_name,
            file_name=composite1.name,
            create=True,
            preserve_symlinks=True,
        )


def _mock_app(store_by=DEFAULT_OBJECT_STORE_BY):
    app = TestApp()
    test_object_store_config = TestConfig(store_by=store_by)
    app.object_store = test_object_store_config.object_store
    model.Dataset.object_store = app.object_store

    return app


class StoreFixtureContextWithUser(NamedTuple):
    app: TestApp
    sa_session: scoped_session
    user: model.User


def setup_fixture_context_with_user(
    user_email="test@example.com", store_by=DEFAULT_OBJECT_STORE_BY
) -> StoreFixtureContextWithUser:
    app = _mock_app(store_by=store_by)
    sa_session = app.model.context
    user = model.User(email=user_email, password="password")
    return StoreFixtureContextWithUser(app=app, sa_session=sa_session, user=user)


class StoreFixtureContextWithHistory(NamedTuple):
    app: TestApp
    sa_session: scoped_session
    user: model.User
    history: model.History


def setup_fixture_context_with_history(
    history_name="Test History for Model Store", **kwd
) -> StoreFixtureContextWithHistory:
    app, sa_session, user = setup_fixture_context_with_user(**kwd)
    history = model.History(name=history_name, user=user)
    sa_session.add(history)
    app.commit()
    return StoreFixtureContextWithHistory(app, sa_session, user, history)


def perform_import_from_store_dict(
    fixture_context: StoreFixtureContextWithHistory,
    import_dict: dict[str, Any],
    import_options: store.ImportOptions | None = None,
) -> None:
    import_options = import_options or store.ImportOptions()
    import_model_store = store.get_import_model_store_for_dict(
        import_dict, app=fixture_context.app, user=fixture_context.user, import_options=import_options
    )
    with import_model_store.target_history(default_history=fixture_context.history):
        import_model_store.perform_import(fixture_context.history)


class Options:
    is_url = False
    is_file = True
    is_b64encoded = False


def import_archive(archive_path, app, user, import_options=None):
    dest_parent = mkdtemp()
    with CompressedFile(archive_path) as cf:
        dest_dir = cf.extract(dest_parent)

    import_options = import_options or store.ImportOptions()
    model_store = store.get_import_model_store_for_directory(
        dest_dir,
        app=app,
        user=user,
        import_options=import_options,
    )
    with model_store.target_history(default_history=None) as new_history:
        model_store.perform_import(new_history)

    shutil.rmtree(dest_parent)

    return new_history
