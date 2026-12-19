import re

import pytest
import responses

from galaxy.exceptions import MessageException
from galaxy.files.sources.dataverse import build_title_search_query
from ._util import (
    configured_file_sources,
    write_from,
)

MD5 = {"checksum": {"type": "MD5", "value": "887d4b7467d3c40c8b6176c57d568eac"}}
DATAVERSE_URL = "https://dataverse.example.org"
DATASET_PID = "doi:10.70122/FK2/ABCDEF"
ADD_FILE_URL = f"{DATAVERSE_URL}/api/v1/datasets/:persistentId/add?persistentId={DATASET_PID}"
FILE_SOURCES_CONF = [
    {
        "type": "dataverse",
        "id": "test_dataverse",
        "doc": "Test Dataverse",
        "url": DATAVERSE_URL,
        "token": "test-token",
        "writable": True,
    }
]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("", "*"),
        ("handwritten medieval", "title:(+handwritten* +medieval*)"),
        ("handwritten-text", "title:(+handwritten* +text*)"),
        ("title:foo OR (bar", "title:(+title* +foo* +OR* +bar*)"),
    ],
)
def test_build_title_search_query(query, expected):
    assert build_title_search_query(query) == expected


def test_converted_tabular_files_have_no_hash():
    file_sources = configured_file_sources([{"type": "dataverse", "id": "dv", "url": "https://dataverse.example.org"}])
    repository = file_sources.get_file_source_path("gxfiles://dv").file_source.repository
    files = repository._get_files_from_response(
        "doi:10.7910/DVN/25551",
        [
            {"dataFile": {"id": 1, "filename": "notes.pdf", "filesize": 3, **MD5}},
            {
                "dataFile": {
                    "id": 2,
                    "filename": "rev_lit.tab",
                    "filesize": 3,
                    "originalFileFormat": "application/x-spss-sav",
                    **MD5,
                }
            },
        ],
    )
    assert files[0].hashes[0].hash_value == MD5["checksum"]["value"]
    assert files[1].hashes is None


def _uploaded_filename(request) -> str:
    match = re.search(rb'filename="([^"]*)"', request.body)
    assert match, "the upload request has no file name"
    return match.group(1).decode()


@pytest.mark.parametrize(
    "filename, uploaded_as",
    [
        ("reads.fastq", "reads.fastq"),
        ("MFA Find OOVs on dataset 1 and 2: OOV Words.txt", "MFA Find OOVs on dataset 1 and 2_ OOV Words.txt"),
        ('a<b>c;d#e"f*g|h?i\\j.txt', "a_b_c_d_e_f_g_h_i_j.txt"),
    ],
)
@responses.activate
def test_upload_replaces_characters_dataverse_refuses_in_file_names(filename, uploaded_as):
    upload = responses.post(ADD_FILE_URL, json={"status": "OK"})
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/{filename}", "content")

    assert _uploaded_filename(upload.calls[0].request) == uploaded_as


@responses.activate
def test_upload_refused_by_dataverse_names_the_file():
    responses.post(ADD_FILE_URL, status=400, json={"status": "ERROR", "message": "Failed to add file to dataset."})
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(MessageException) as exc_info:
        write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/reads.fastq", "content")

    assert str(exc_info.value) == (
        f"Could not add file 'reads.fastq' to dataset {DATASET_PID}. "
        f"Request to {ADD_FILE_URL} failed with status code 400: Failed to add file to dataset."
    )
