import json
import tarfile
import tempfile

import pytest

from galaxy.tool_util.cwl.util import (
    DirectoryUploadTarget,
    FileLiteralTarget,
    FileUploadTarget,
    galactic_job_json,
    GalaxyOutput,
    output_properties,
    output_to_cwl_json,
    SECONDARY_FILES_EXTRA_PREFIX,
    SECONDARY_FILES_INDEX_PATH,
    UploadTarget,
)


def test_output_properties_in_memory():
    props = output_properties(content=b"hello world", basename="hello.txt")
    assert props["basename"] == "hello.txt"
    assert props["nameroot"] == "hello"
    assert props["nameext"] == ".txt"
    assert props["size"] == 11
    assert props["checksum"] == "sha1$2aae6c35c94fcfb415dbe95f408b9ce91ee846ed"


def test_output_properties_path():
    f = tempfile.NamedTemporaryFile(mode="w")
    f.write("hello world")
    f.flush()

    props = output_properties(path=f.name, basename="hello.txt")
    assert props["basename"] == "hello.txt"
    assert props["nameroot"] == "hello"
    assert props["nameext"] == ".txt"
    assert props["size"] == 11
    assert props["checksum"] == "sha1$2aae6c35c94fcfb415dbe95f408b9ce91ee846ed"


def _mock_upload_func(upload_target: UploadTarget):
    """Mock upload that captures the target for inspection."""
    dataset_id = f"dataset_{id(upload_target)}"
    return {"outputs": [{"id": dataset_id}]}


def _mock_collection_create_func(element_identifiers, collection_type, rows=None, name=None, fields=None):
    return {"id": f"collection_{collection_type}"}


def test_galactic_job_json_file_literal_filetype():
    """FileLiteralTarget receives filetype when specified via class: File + contents."""
    captured_targets = []

    def upload_func(upload_target):
        captured_targets.append(upload_target)
        return _mock_upload_func(upload_target)

    job = {
        "input1": {
            "class": "File",
            "contents": "some text",
            "filetype": "txt",
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", upload_func, _mock_collection_create_func, tool_or_workflow="workflow"
    )
    assert len(captured_targets) == 1
    target = captured_targets[0]
    assert isinstance(target, FileLiteralTarget)
    assert target.contents == "some text"
    assert target.properties.get("filetype") == "txt"


def test_galactic_job_json_file_literal_no_filetype():
    """FileLiteralTarget receives filetype=None when not specified."""
    captured_targets = []

    def upload_func(upload_target):
        captured_targets.append(upload_target)
        return _mock_upload_func(upload_target)

    job = {
        "input1": {
            "class": "File",
            "contents": "some text",
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", upload_func, _mock_collection_create_func, tool_or_workflow="workflow"
    )
    assert len(captured_targets) == 1
    target = captured_targets[0]
    assert isinstance(target, FileLiteralTarget)
    assert target.properties.get("filetype") is None


def test_galactic_job_json_file_literal_tags_and_dbkey():
    """FileLiteralTarget receives tags and dbkey."""
    captured_targets = []

    def upload_func(upload_target):
        captured_targets.append(upload_target)
        return _mock_upload_func(upload_target)

    job = {
        "input1": {
            "class": "File",
            "contents": "some text",
            "filetype": "fastq",
            "tags": ["group:sample1"],
            "dbkey": "hg38",
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", upload_func, _mock_collection_create_func, tool_or_workflow="workflow"
    )
    assert len(captured_targets) == 1
    target = captured_targets[0]
    assert isinstance(target, FileLiteralTarget)
    assert target.properties["filetype"] == "fastq"
    assert target.properties["tags"] == ["group:sample1"]
    assert target.properties["dbkey"] == "hg38"


def test_galactic_job_json_collection_element_filetype():
    """Collection elements with class: File + contents get filetype forwarded."""
    captured_targets = []

    def upload_func(upload_target):
        captured_targets.append(upload_target)
        return _mock_upload_func(upload_target)

    job = {
        "reads": {
            "class": "Collection",
            "collection_type": "paired",
            "elements": [
                {
                    "identifier": "forward",
                    "class": "File",
                    "contents": "forward reads",
                    "filetype": "fastqsanger",
                },
                {
                    "identifier": "reverse",
                    "class": "File",
                    "contents": "reverse reads",
                    "filetype": "fastqsanger",
                },
            ],
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", upload_func, _mock_collection_create_func, tool_or_workflow="workflow"
    )
    assert len(captured_targets) == 2
    for target in captured_targets:
        assert isinstance(target, FileLiteralTarget)
        assert target.properties.get("filetype") == "fastqsanger"


def test_galactic_job_json_sample_sheet_collection_without_rows():
    """sample_sheet collection works without rows metadata."""
    created_collections = []

    def collection_create_func(element_identifiers, collection_type, rows=None, name=None, fields=None):
        created_collections.append(
            {"element_identifiers": element_identifiers, "collection_type": collection_type, "rows": rows, "name": name}
        )
        return {"id": f"collection_{collection_type}"}

    job = {
        "input1": {
            "class": "Collection",
            "collection_type": "sample_sheet",
            "elements": [
                {"identifier": "el1", "class": "File", "contents": "element 1"},
                {"identifier": "el2", "class": "File", "contents": "element 2"},
            ],
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", _mock_upload_func, collection_create_func, tool_or_workflow="workflow"
    )
    assert len(created_collections) == 1
    coll = created_collections[0]
    assert coll["collection_type"] == "sample_sheet"
    assert coll["rows"] is None
    assert len(coll["element_identifiers"]) == 2
    assert coll["element_identifiers"][0]["name"] == "el1"
    assert coll["element_identifiers"][1]["name"] == "el2"


def test_galactic_job_json_sample_sheet_collection_with_rows():
    """sample_sheet collection passes rows metadata through."""
    created_collections = []

    def collection_create_func(element_identifiers, collection_type, rows=None, name=None, fields=None):
        created_collections.append(
            {"element_identifiers": element_identifiers, "collection_type": collection_type, "rows": rows, "name": name}
        )
        return {"id": f"collection_{collection_type}"}

    job = {
        "input1": {
            "class": "Collection",
            "collection_type": "sample_sheet",
            "elements": [
                {"identifier": "el1", "class": "File", "contents": "element 1"},
                {"identifier": "el2", "class": "File", "contents": "element 2"},
            ],
            "rows": {"el1": {"condition": "treatment"}, "el2": {"condition": "control"}},
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", _mock_upload_func, collection_create_func, tool_or_workflow="workflow"
    )
    assert len(created_collections) == 1
    coll = created_collections[0]
    assert coll["collection_type"] == "sample_sheet"
    assert coll["rows"] == {"el1": {"condition": "treatment"}, "el2": {"condition": "control"}}


def test_galactic_job_json_sample_sheet_paired_collection():
    """sample_sheet:paired creates nested collection with paired sub-elements."""
    created_collections = []

    def collection_create_func(element_identifiers, collection_type, rows=None, name=None, fields=None):
        created_collections.append(
            {"element_identifiers": element_identifiers, "collection_type": collection_type, "rows": rows, "name": name}
        )
        return {"id": f"collection_{collection_type}"}

    job = {
        "input1": {
            "class": "Collection",
            "collection_type": "sample_sheet:paired",
            "elements": [
                {
                    "identifier": "sample1",
                    "class": "Collection",
                    "type": "paired",
                    "elements": [
                        {"identifier": "forward", "class": "File", "contents": "fwd reads"},
                        {"identifier": "reverse", "class": "File", "contents": "rev reads"},
                    ],
                }
            ],
        }
    }
    result_job, datasets = galactic_job_json(
        job, ".", _mock_upload_func, collection_create_func, tool_or_workflow="workflow"
    )
    assert len(created_collections) == 1
    coll = created_collections[0]
    assert coll["collection_type"] == "sample_sheet:paired"
    assert coll["rows"] is None
    assert len(coll["element_identifiers"]) == 1
    el = coll["element_identifiers"][0]
    assert el["name"] == "sample1"
    assert el["src"] == "new_collection"
    assert el["collection_type"] == "paired"
    assert len(el["element_identifiers"]) == 2


def _read_tar_member(tf: tarfile.TarFile, name: str) -> bytes:
    member = tf.extractfile(name)
    assert member is not None
    return member.read()


def test_galactic_job_json_uploads_complete_tars(tmp_path):
    (tmp_path / "input.bam").write_text("bam")
    (tmp_path / "input.bam.bai").write_text("bai")
    directory = tmp_path / "dir"
    directory.mkdir()
    (directory / "a.txt").write_text("a contents")

    job = {
        "with_secondary": {
            "class": "File",
            "path": "input.bam",
            "secondaryFiles": [{"class": "File", "path": "input.bam.bai"}],
        },
        "a_directory": {"class": "Directory", "path": "dir"},
    }
    targets = []

    def upload_func(target):
        targets.append(target)
        if isinstance(target, FileUploadTarget):
            assert target.secondary_files
            with tarfile.open(target.secondary_files) as tf:
                assert _read_tar_member(tf, f"{SECONDARY_FILES_EXTRA_PREFIX}/input.bam.bai") == b"bai"
                index = json.loads(_read_tar_member(tf, SECONDARY_FILES_INDEX_PATH))
                assert index == {"order": ["input.bam.bai"]}
        else:
            assert isinstance(target, DirectoryUploadTarget)
            with tarfile.open(target.tar_path) as tf:
                assert _read_tar_member(tf, "./a.txt") == b"a contents"
        return _mock_upload_func(target)

    galactic_job_json(job, str(tmp_path), upload_func, _mock_collection_create_func, tool_or_workflow="tool")
    assert {type(t) for t in targets} == {FileUploadTarget, DirectoryUploadTarget}


def _mock_dataset_metadata(element_id):
    return {
        "history_content_type": "dataset",
        "id": element_id,
        "file_ext": "txt",
        "name": element_id,
    }


def _collection_output(collection_type, element_identifiers):
    metadata = {
        "history_content_type": "dataset_collection",
        "collection_type": collection_type,
        "elements": [
            {"element_identifier": identifier, "object": _mock_dataset_metadata(identifier)}
            for identifier in element_identifiers
        ],
    }
    return GalaxyOutput("history_id", "dataset_collection", "collection_id", metadata)


def _output_to_cwl_json(galaxy_output):
    def get_metadata(history_content_type, history_content_id):
        return _mock_dataset_metadata(history_content_id)

    def get_dataset(dataset_details, filename=None):
        return {"content": b"hello world", "basename": dataset_details["name"]}

    def get_extra_files(dataset_details):
        return []

    return output_to_cwl_json(galaxy_output, get_metadata, get_dataset, get_extra_files)


def _nested_collection_output(collection_type, sub_collection_type, element_identifiers):
    metadata = {
        "history_content_type": "dataset_collection",
        "collection_type": collection_type,
        "elements": [
            {
                "element_identifier": identifier,
                "object": {
                    "id": identifier,
                    "collection_type": sub_collection_type,
                    "elements": [
                        {
                            "element_identifier": sub_identifier,
                            "object": _mock_dataset_metadata(f"{identifier}_{sub_identifier}"),
                        }
                        for sub_identifier in ["forward", "reverse"]
                    ],
                },
            }
            for identifier in element_identifiers
        ],
    }
    return GalaxyOutput("history_id", "dataset_collection", "collection_id", metadata)


def _assert_cwl_file(rval, basename):
    assert rval["class"] == "File"
    assert rval["basename"] == basename
    assert rval["checksum"] == "sha1$2aae6c35c94fcfb415dbe95f408b9ce91ee846ed"
    assert rval["size"] == 11


def test_output_to_cwl_json_sample_sheet():
    rval = _output_to_cwl_json(_collection_output("sample_sheet", ["sample1", "sample2"]))
    assert isinstance(rval, list)
    assert len(rval) == 2
    _assert_cwl_file(rval[0], "sample1")
    _assert_cwl_file(rval[1], "sample2")


def test_output_to_cwl_json_sample_sheet_paired():
    rval = _output_to_cwl_json(_nested_collection_output("sample_sheet", "paired", ["sample1", "sample2"]))
    assert isinstance(rval, list)
    assert len(rval) == 2
    for index, identifier in enumerate(["sample1", "sample2"]):
        assert isinstance(rval[index], list)
        assert len(rval[index]) == 2
        _assert_cwl_file(rval[index][0], f"{identifier}_forward")
        _assert_cwl_file(rval[index][1], f"{identifier}_reverse")


def test_output_to_cwl_json_paired_or_unpaired():
    rval = _output_to_cwl_json(_collection_output("paired_or_unpaired", ["unpaired"]))
    assert isinstance(rval, list)
    assert len(rval) == 1
    _assert_cwl_file(rval[0], "unpaired")


def test_output_to_cwl_json_paired_or_unpaired_paired():
    rval = _output_to_cwl_json(_collection_output("paired_or_unpaired", ["forward", "reverse"]))
    assert isinstance(rval, list)
    assert len(rval) == 2
    _assert_cwl_file(rval[0], "forward")
    _assert_cwl_file(rval[1], "reverse")


def test_output_to_cwl_json_unsupported_collection_type():
    with pytest.raises(NotImplementedError, match="not_a_real_type"):
        _output_to_cwl_json(_collection_output("not_a_real_type", ["e1"]))


# Sized so part of this file is still in the write buffer (4 KiB to 128 KiB)
# if the archive is handed to the upload before being flushed.
ARCHIVED_CONTENT = b"x" * 5376


def _archived_member(tar_path, member):
    with tarfile.open(tar_path) as archive:
        extracted = archive.extractfile(member)
        assert extracted is not None
        return extracted.read()


def test_galactic_job_json_directory_archive_is_complete_when_uploaded(tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "reference.ann").write_bytes(ARCHIVED_CONTENT)
    uploaded = []

    def upload_func(upload_target):
        assert isinstance(upload_target, DirectoryUploadTarget)
        uploaded.append(_archived_member(upload_target.tar_path, "./reference.ann"))
        return _mock_upload_func(upload_target)

    job = {"input1": {"class": "Directory", "path": "index"}}
    galactic_job_json(job, str(tmp_path), upload_func, _mock_collection_create_func, tool_or_workflow="tool")
    assert uploaded == [ARCHIVED_CONTENT]


def test_galactic_job_json_secondary_files_archive_is_complete_when_uploaded(tmp_path):
    (tmp_path / "ref.fa").write_text(">chr1\nACGT\n")
    (tmp_path / "ref.fa.fai").write_bytes(ARCHIVED_CONTENT)
    uploaded = []

    def upload_func(upload_target):
        assert isinstance(upload_target, FileUploadTarget)
        tar_path = upload_target.secondary_files
        index = json.loads(_archived_member(tar_path, SECONDARY_FILES_INDEX_PATH))
        uploaded.append((_archived_member(tar_path, f"{SECONDARY_FILES_EXTRA_PREFIX}/ref.fa.fai"), index))
        return _mock_upload_func(upload_target)

    job = {"input1": {"class": "File", "path": "ref.fa", "secondaryFiles": [{"class": "File", "path": "ref.fa.fai"}]}}
    galactic_job_json(job, str(tmp_path), upload_func, _mock_collection_create_func, tool_or_workflow="tool")
    assert uploaded == [(ARCHIVED_CONTENT, {"order": ["ref.fa.fai"]})]


def test_galactic_job_json_stages_directory_collection_elements_as_directories(tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "reference.ann").write_bytes(ARCHIVED_CONTENT)
    uploaded = []

    def upload_func(upload_target):
        assert isinstance(upload_target, DirectoryUploadTarget)
        uploaded.append(_archived_member(upload_target.tar_path, "./reference.ann"))
        return _mock_upload_func(upload_target)

    job = {
        "input1": {
            "class": "Collection",
            "collection_type": "list",
            "elements": [{"class": "Directory", "identifier": "el1", "path": "index"}],
        }
    }
    galactic_job_json(job, str(tmp_path), upload_func, _mock_collection_create_func, tool_or_workflow="tool")
    assert uploaded == [ARCHIVED_CONTENT]


def test_galactic_job_json_passes_collection_fields():
    created = []

    def collection_create_func(element_identifiers, collection_type, rows=None, name=None, fields=None):
        created.append(fields)
        return {"id": "collection_record"}

    fields = [{"name": "forward", "type": "File"}]
    job = {
        "input1": {
            "class": "Collection",
            "collection_type": "record",
            "fields": fields,
            "elements": [{"class": "File", "identifier": "forward", "contents": "a"}],
        },
        "input2": {
            "class": "Collection",
            "collection_type": "list",
            "elements": [{"class": "File", "identifier": "el1", "contents": "b"}],
        },
    }
    galactic_job_json(job, ".", _mock_upload_func, collection_create_func, tool_or_workflow="tool")
    assert created == [fields, None]


def test_galactic_job_json_uploads_equal_files_once():
    captured_targets = []

    def upload_func(upload_target):
        captured_targets.append(upload_target)
        return _mock_upload_func(upload_target)

    reads = {"class": "File", "contents": "ACGT", "filetype": "txt"}
    job = {
        "input1": reads,
        "input2": dict(reads),
        "collection": [dict(reads)],
        "other_type": {**reads, "filetype": "tabular"},
    }
    result_job, datasets = galactic_job_json(
        job, ".", upload_func, _mock_collection_create_func, tool_or_workflow="tool"
    )
    assert len(captured_targets) == 2
    assert len(datasets) == 2
    assert result_job["input1"] == result_job["input2"]
    assert result_job["other_type"] != result_job["input1"]
