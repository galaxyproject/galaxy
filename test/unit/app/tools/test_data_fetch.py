import errno
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from base64 import b64encode
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from typing import (
    Any,
)
from uuid import uuid4

import pytest
import responses

from galaxy.files.sources import BaseFilesSource
from galaxy.tools import data_fetch
from galaxy.tools.data_fetch import main
from galaxy.util import galaxy_directory
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    PUBLIC_ADDRESS,
)
from galaxy.util.unittest_utils.test_http_server import (
    QuietDirectoryRequestHandler,
    serve_directory,
)

# Package tests relocate this module.
GALAXY_ROOT = galaxy_directory()
STOCK_DATATYPES_CONF = os.path.join(
    GALAXY_ROOT, "packages", "config", "src", "galaxy", "config", "sample", "datatypes_conf.xml.sample"
)

B64_FOR_1_2_3 = b64encode(b"1 2 3").decode("utf-8")
URI_FOR_1_2_3 = f"base64://{B64_FOR_1_2_3}"

DRS_OBJECT_ID = "000009a0-5b22-5be5-9217-a26b5c0b03c2"
DRS_URI = f"drs://drs.example.org/{DRS_OBJECT_ID}"
DRS_OBJECT_URL = f"https://drs.example.org/ga4gh/drs/v1/objects/{DRS_OBJECT_ID}"

# Register lped to exercise composite filenames that substitute base_name.
LPED_DATATYPES_CONF = """<?xml version="1.0"?>
<datatypes>
  <registration>
    <datatype extension="lped" type="galaxy.datatypes.genetics:Lped"/>
  </registration>
</datatypes>
"""


@pytest.mark.parametrize(
    "hash_value, error_message",
    [
        ("471ddd37fc297fba09b893b88739ece9", None),
        (
            "thisisbad",
            "Failed to validate upload with [MD5] - expected [thisisbad] got [471ddd37fc297fba09b893b88739ece9]",
        ),
    ],
)
def test_simple_path_get(hash_value: str, error_message: str | None):
    with _execute_context() as execute_context:
        job_directory = execute_context.job_directory
        example_path = os.path.join(job_directory, "example_file")
        with open(example_path, "w") as f:
            f.write("sample data\nhello world")
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "path",
                            "path": example_path,
                            "hashes": [
                                {
                                    "hash_function": "MD5",
                                    "hash_value": hash_value,
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        assert output
        hda_result = output["elements"][0]
        if error_message is not None:
            assert hda_result["error_message"] == error_message
        else:
            assert "error_message" not in hda_result


def test_simple_uri_get(test_http_server):
    url = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed",
        file_path="test-data/1.bed",
    )
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": url,
                        }
                    ],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert hda_result["state"] == "ok"
        assert hda_result["ext"] == "bed"
        assert hda_result["name"] == "1.bed"


@pytest.mark.parametrize(
    "body,expected_transform",
    [
        (b"a\tb\r\nc\td\r\n", [{"action": "to_posix_lines"}]),
        (b"a\tb\nc\td\n", []),
        (b"\x89HDF\r\n\x1a\n\x00\x00\r\x00", []),
    ],
)
def test_uri_get_records_applied_transform(test_http_server, body, expected_transform):
    url = test_http_server.get_url(remote_url="https://example.org/transform-test", body=body)
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": url,
                            "ext": "data",
                            "to_posix_lines": True,
                        }
                    ],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert hda_result["state"] == "ok"
        assert hda_result["sources"][0]["transform"] == expected_transform


@pytest.mark.usefixtures("drs_server_address")
@responses.activate
def test_drs_uri_named_from_drs_metadata(test_http_server):
    _mock_drs_object(_bed_content_url(test_http_server), name="sample.bed")
    hda_result = _fetch_drs_element()
    assert hda_result["state"] == "ok"
    assert hda_result["name"] == "sample.bed"


@pytest.mark.usefixtures("drs_server_address")
@responses.activate
def test_drs_uri_named_from_drs_metadata_via_access_id(test_http_server):
    _mock_drs_object(_bed_content_url(test_http_server), name="sample.bed", access_id="https")
    hda_result = _fetch_drs_element()
    assert hda_result["state"] == "ok"
    assert hda_result["name"] == "sample.bed"


@pytest.mark.usefixtures("drs_server_address")
@responses.activate
def test_drs_uri_explicit_name_wins(test_http_server):
    _mock_drs_object(_bed_content_url(test_http_server), name="sample.bed")
    hda_result = _fetch_drs_element(name="user supplied name")
    assert hda_result["state"] == "ok"
    assert hda_result["name"] == "user supplied name"


@pytest.mark.usefixtures("drs_server_address")
@responses.activate
def test_drs_uri_without_name_falls_back_to_uri_basename(test_http_server):
    _mock_drs_object(_bed_content_url(test_http_server))
    hda_result = _fetch_drs_element()
    assert hda_result["state"] == "ok"
    assert hda_result["name"] == DRS_OBJECT_ID


@pytest.mark.parametrize(
    "drs_name, expected_name",
    [
        ("../../../etc/passwd", "passwd"),
        ("/etc/passwd", "passwd"),
        ("..\\..\\windows\\system32", "system32"),
        ("sample\r\n.bed", "sample.bed"),
        ("..", DRS_OBJECT_ID),
        (".", DRS_OBJECT_ID),
        ("", DRS_OBJECT_ID),
        ("   ", DRS_OBJECT_ID),
        ("etc/", DRS_OBJECT_ID),
        (12345, DRS_OBJECT_ID),
        ({"value": "sample.bed"}, DRS_OBJECT_ID),
    ],
)
@pytest.mark.usefixtures("drs_server_address")
@responses.activate
def test_drs_uri_name_is_sanitized(test_http_server, drs_name, expected_name):
    _mock_drs_object(_bed_content_url(test_http_server), name=drs_name)
    hda_result = _fetch_drs_element()
    assert hda_result["state"] == "ok"
    assert hda_result["name"] == expected_name


@pytest.mark.usefixtures("drs_server_address")
@responses.activate
def test_drs_uri_overlong_name_is_truncated(test_http_server):
    _mock_drs_object(_bed_content_url(test_http_server), name="a" * 300)
    hda_result = _fetch_drs_element()
    assert hda_result["state"] == "ok"
    assert hda_result["name"] == "a" * 255


@pytest.fixture
def drs_server_address(fake_dns: FakeDns) -> None:
    """Resolve the host of the DRS server: its address is checked before the mocked request is sent."""
    fake_dns.set("drs.example.org", [PUBLIC_ADDRESS])


def _bed_content_url(test_http_server) -> str:
    return test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed",
        file_path="test-data/1.bed",
    )


def _mock_drs_object(content_url: str, name: Any = None, access_id: str | None = None) -> None:
    """Register mock responses for a DRS object resolving to ``content_url``."""
    # The DRS API endpoints are mocked below, but the payload itself is served by the
    # real local test_http_server; the download also goes through requests now, so it
    # has to be exempted from the responses mock.
    responses.add_passthru(content_url)
    access_method: dict[str, Any] = {"type": "https"}
    if access_id is not None:
        access_method["access_id"] = access_id
        responses.add(responses.GET, f"{DRS_OBJECT_URL}/access/{access_id}", json={"url": content_url})
    else:
        access_method["access_url"] = {"url": content_url}
    drs_object: dict[str, Any] = {"id": DRS_OBJECT_ID, "access_methods": [access_method]}
    if name is not None:
        drs_object["name"] = name
    responses.add(responses.GET, DRS_OBJECT_URL, json=drs_object)


def _fetch_drs_element(name: str | None = None) -> dict[str, Any]:
    element: dict[str, Any] = {"src": "url", "url": DRS_URI}
    if name is not None:
        element["name"] = name
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {"type": "hdas"},
                    "elements": [element],
                }
            ]
        }
        execute_context.execute_request(request)
        return _unnamed_output(execute_context)["elements"][0]


def test_correct_md5():
    with _execute_context() as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": URI_FOR_1_2_3,
                            "hashes": [
                                {
                                    "hash_function": "MD5",
                                    "hash_value": "5ba48b6e5a7c4d4930fda256f411e55b",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert hda_result["state"] == "ok"
        assert hda_result["ext"] == "txt"


def test_incorrect_md5():
    with _execute_context() as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": URI_FOR_1_2_3,
                            "hashes": [
                                {
                                    "hash_function": "MD5",
                                    "hash_value": "thisisbad",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert (
            hda_result["error_message"]
            == "Failed to validate upload with [MD5] - expected [thisisbad] got [5ba48b6e5a7c4d4930fda256f411e55b]"
        )


def test_correct_sha1():
    with _execute_context() as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": URI_FOR_1_2_3,
                            "hashes": [
                                {
                                    "hash_function": "SHA-1",
                                    "hash_value": "65e9d53484d28eef5447bc06fe2d754d1090975a",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert hda_result["state"] == "ok"
        assert hda_result["ext"] == "txt"


def test_incorrect_sha1():
    with _execute_context() as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": URI_FOR_1_2_3,
                            "hashes": [
                                {
                                    "hash_function": "SHA-1",
                                    "hash_value": "thisisbad",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert (
            hda_result["error_message"]
            == "Failed to validate upload with [SHA-1] - expected [thisisbad] got [65e9d53484d28eef5447bc06fe2d754d1090975a]"
        )


def test_deferred_uri_get(test_http_server):
    url = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
        status=404,
        body="Not Found",
    )
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": url,
                            "deferred": True,
                        }
                    ],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        hda_result = output["elements"][0]
        assert hda_result["state"] == "deferred"
        assert hda_result["ext"] == "bed"


def test_simple_list_path_get():
    with _execute_context() as execute_context:
        job_directory = execute_context.job_directory
        example_path = os.path.join(job_directory, "example_file")
        with open(example_path, "w") as f:
            f.write("sample data\nhello world")
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdca",
                        "object_id": 76,
                    },
                    "elements": [{"src": "path", "path": example_path}],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        destination = output["destination"]
        assert "object_id" in destination
        assert destination["object_id"] == 76


def test_hdas_single_url_error(test_http_server):
    url_12_bed = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
        status=404,
        body="Not Found",
    )
    with _execute_context(allow_localhost=True) as execute_context:
        job_directory = execute_context.job_directory
        example_path = os.path.join(job_directory, "example_file")
        with open(example_path, "w") as f:
            f.write("sample data\nhello world")
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {"src": "path", "path": example_path},
                        {
                            "src": "url",
                            "url": url_12_bed,
                        },
                    ],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        assert "elements" in output
        elements = output["elements"]
        assert len(elements) == 2
        assert "error_message" not in elements[0]
        assert "error_message" in elements[1]
        error = elements[1]["error_message"]
        assert error.startswith("Failed to fetch url: 404 Client Error")
        assert url_12_bed in error


def test_urls_of_a_host_that_refused_all_attempts_are_tried_once(test_http_server, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    first_url, second_url = (
        test_http_server.get_url(
            remote_url=f"https://zenodo.org/records/{record}/files/data.bed",
            status=429,
            response_headers={"Retry-After": "0"},
        )
        for record in (1, 2)
    )
    with _execute_context(allow_localhost=True, retry_http_downloads=True) as execute_context:
        elements = [{"src": "url", "url": url} for url in (first_url, second_url)]
        execute_context.execute_request({"targets": [{"destination": {"type": "hdas"}, "elements": elements}]})
        output = _unnamed_output(execute_context)

    assert [element["error_message"] for element in output["elements"]] == [
        f"Failed to fetch url: 429 Too Many Requests: the server still refused after 3 attempts ({first_url})",
        f"Failed to fetch url: 429 Client Error: Too Many Requests for url: {second_url} ({second_url})",
    ]
    # Only the first URL waited before retrying.
    assert sleeps == [1, 2]


@responses.activate
def test_drs_uri_on_a_host_that_refused_all_attempts_still_downloads(test_http_server, monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    # The refused URL and the DRS server share a host the test allowlist accepts.
    refused_url = "https://127.0.0.1/refused.bed"
    responses.add(responses.GET, refused_url, status=429, headers={"Retry-After": "0"})
    content_url = _bed_content_url(test_http_server)
    responses.add_passthru(content_url)
    responses.add(
        responses.GET,
        f"https://127.0.0.1/ga4gh/drs/v1/objects/{DRS_OBJECT_ID}",
        json={"id": DRS_OBJECT_ID, "access_methods": [{"type": "https", "access_url": {"url": content_url}}]},
    )
    with _execute_context(allow_localhost=True, retry_http_downloads=True) as execute_context:
        elements = [{"src": "url", "url": url} for url in (refused_url, f"drs://127.0.0.1/{DRS_OBJECT_ID}")]
        execute_context.execute_request({"targets": [{"destination": {"type": "hdas"}, "elements": elements}]})
        output = _unnamed_output(execute_context)

    refused, drs = output["elements"]
    assert refused["error_message"] == (
        f"Failed to fetch url: 429 Too Many Requests: the server still refused after 3 attempts ({refused_url})"
    )
    assert drs["state"] == "ok"


def test_hdas_url_error_shows_url_without_userinfo(test_http_server):
    url_12_bed = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
        status=404,
        body="Not Found",
    )
    scheme, rest = url_12_bed.split("://", 1)
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {"type": "hdas"},
                    "elements": [{"src": "url", "url": f"{scheme}://user:secret@{rest}"}],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        error = output["elements"][0]["error_message"]
        assert error.startswith("Failed to fetch url: 404 Client Error")
        # requests quotes the URL it requested in the HTTPError text.
        assert f"for url: {url_12_bed}" in error
        assert error.endswith(f"({url_12_bed})")
        assert "secret" not in error


def test_hdas_url_error_reason_shows_url_without_userinfo(test_http_server):
    url_12_bed = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
        status=404,
        body="Not Found",
    )
    scheme, rest = url_12_bed.split("://", 1)
    # The unencoded space makes the http file source quote the whole URL in its error.
    shown_url = f"{url_12_bed} x"
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {"type": "hdas"},
                    "elements": [{"src": "url", "url": f"{scheme}://user:secret@{rest} x"}],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        error = output["elements"][0]["error_message"]
        assert error.startswith(f"Failed to fetch url: URL contains unencoded characters (e.g. spaces): {shown_url}. ")
        assert error.endswith(f"({shown_url})")
        assert "secret" not in error


@pytest.mark.parametrize(
    "password", ["headtail", "head%40tail", "head@tail", "head:tail", "head'(,tail", "head%20tail", "head%2Ftail"]
)
def test_hdas_url_error_reason_masks_userinfo_fragments(password):
    # No part of the password may show up in the error, whichever way the client splits the userinfo.
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {"type": "hdas"},
                    "elements": [{"src": "url", "url": f"http://user:{password}@127.0.0.1/12.bed"}],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        error = output["elements"][0]["error_message"]
        assert error.startswith("Failed to fetch url: ")
        assert error.endswith("(http://127.0.0.1/12.bed)")
        assert "head" not in error
        assert "tail" not in error


def test_hdca_collection_element_failed(test_http_server):
    url_12_bed = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
        status=404,
        body="Not Found",
    )
    with _execute_context(allow_localhost=True) as execute_context:
        job_directory = execute_context.job_directory
        example_path = os.path.join(job_directory, "example_file")
        with open(example_path, "w") as f:
            f.write("sample data\nhello world")
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdca",
                    },
                    "elements": [
                        {"src": "path", "path": example_path},
                        {
                            "src": "url",
                            "url": url_12_bed,
                        },
                    ],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        assert "error_message" in output
        error = output["error_message"]
        assert "- Failed to fetch url: 404 Client Error" in error
        assert url_12_bed in error


def test_hdca_allow_failed_collections(test_http_server):
    url_12_bed = test_http_server.get_url(
        remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
        status=404,
        body="Not Found",
    )
    with _execute_context(allow_localhost=True) as execute_context:
        job_directory = execute_context.job_directory
        example_path = os.path.join(job_directory, "example_file")
        with open(example_path, "w") as f:
            f.write("sample data\nhello world")
        request = {
            "allow_failed_collections": True,
            "targets": [
                {
                    "destination": {
                        "type": "hdca",
                    },
                    "elements": [
                        {"src": "path", "path": example_path},
                        {
                            "src": "url",
                            "url": url_12_bed,
                        },
                    ],
                }
            ],
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        assert "error_message" not in output
        assert "elements" in output
        elements = output["elements"]
        assert len(elements) == 2
        assert "error_message" not in elements[0]
        assert "error_message" in elements[1]
        error = elements[1]["error_message"]
        assert error.startswith("Failed to fetch url: 404 Client Error")
        assert url_12_bed in error


def test_hdas_long_url_error_reason_survives_truncation(test_http_server):
    long_url = (
        test_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/12.bed",
            status=404,
            body="Not Found",
        )
        + "?"
        + "&".join(f"param{i}=value{i}" for i in range(30))
    )
    assert len(long_url) > 255
    with _execute_context(allow_localhost=True) as execute_context:
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdas",
                    },
                    "elements": [
                        {
                            "src": "url",
                            "url": long_url,
                        },
                    ],
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        error = output["elements"][0]["error_message"]
        assert long_url in error
        # HDA info is a TrimmedString(255), so the failure reason must come before the URL.
        assert "404 Client Error" in error[:255]


def test_hdca_failed_expansion():
    with _execute_context() as execute_context:
        job_directory = execute_context.job_directory
        example_path = os.path.join(job_directory, "example_file")
        with open(example_path, "w") as f:
            f.write("sample data\nhello world")
        request = {
            "targets": [
                {
                    "destination": {
                        "type": "hdca",
                        "object_id": 76,
                    },
                    "elements_from": "bagit",
                    "src": "path",
                    "path": example_path,
                }
            ]
        }
        execute_context.execute_request(request)
        output = _unnamed_output(execute_context)
        assert "elements" in output
        elements = output["elements"]
        assert len(elements) == 0
        assert "error_message" in output
        assert "Expected bagit.txt does not exist" in output["error_message"]


def test_extra_files_nested_layout_stays_in_extra_files_directory():
    with _execute_context() as execute_context:
        extra_files = {
            "elements": [
                {"src": "pasted", "paste_content": "top\n", "name": "top.txt"},
                {
                    "name": "subdir",
                    "elements": [
                        {"src": "pasted", "paste_content": "nested\n", "name": "nested.txt"},
                        {"src": "pasted", "paste_content": "deep\n", "name": "deeper/deep.txt"},
                    ],
                },
            ]
        }
        execute_context.execute_request(_composite_request(extra_files))
        output = _unnamed_output(execute_context)
        element = output["elements"][0]
        assert "error_message" not in element
        extra_files_path = element["extra_files"]
        job_directory = os.path.realpath(execute_context.job_directory)
        assert os.path.realpath(extra_files_path).startswith(job_directory + os.sep)
        assert os.path.exists(os.path.join(extra_files_path, "top.txt"))
        assert os.path.exists(os.path.join(extra_files_path, "subdir", "nested.txt"))
        assert os.path.exists(os.path.join(extra_files_path, "subdir", "deeper", "deep.txt"))


def test_extra_files_leaf_name_cannot_escape_extra_files_directory():
    with _execute_context() as execute_context:
        escaped_path = execute_context.path_outside_job_directory()
        bad_name = os.path.join("..", "..", os.path.basename(escaped_path))
        extra_files = {"elements": [{"src": "pasted", "paste_content": "escaped\n", "name": bad_name}]}
        _assert_extra_files_rejected(execute_context, extra_files, bad_name, escaped_path)


def test_extra_files_directory_name_cannot_escape_extra_files_directory():
    with _execute_context() as execute_context:
        escaped_path = execute_context.path_outside_job_directory()
        bad_name = os.path.join("..", "..")
        extra_files = {
            "elements": [
                {
                    "name": bad_name,
                    "elements": [
                        {"src": "pasted", "paste_content": "escaped\n", "name": os.path.basename(escaped_path)}
                    ],
                }
            ]
        }
        _assert_extra_files_rejected(execute_context, extra_files, bad_name, escaped_path)


def test_extra_files_absolute_name_cannot_escape_extra_files_directory():
    with _execute_context() as execute_context:
        escaped_path = execute_context.path_outside_job_directory()
        extra_files = {"elements": [{"src": "pasted", "paste_content": "escaped\n", "name": escaped_path}]}
        _assert_extra_files_rejected(execute_context, extra_files, escaped_path, escaped_path)


def _composite_request(extra_files):
    return {
        "targets": [
            {
                "destination": {
                    "type": "hdas",
                },
                "elements": [
                    {
                        "src": "pasted",
                        "paste_content": "primary\n",
                        "ext": "txt",
                        "extra_files": extra_files,
                    }
                ],
            }
        ]
    }


def _assert_extra_files_rejected(execute_context, extra_files, bad_name, escaped_path):
    execute_context.execute_request(_composite_request(extra_files))
    assert not os.path.exists(escaped_path), f"extra file escaped the job directory to {escaped_path}"
    output = _unnamed_output(execute_context)
    element = output["elements"][0]
    assert "error_message" in element
    assert bad_name in element["error_message"]
    assert "extra file name" in element["error_message"]


def test_composite_base_name_cannot_escape_extra_files_directory():
    # For a composite datatype whose file template substitutes ``base_name`` (e.g.
    # lped's ``%s.ped``), the user-supplied element name becomes part of the
    # on-disk composite key. A traversing name must not write outside the dataset.
    with _execute_context() as execute_context:
        conf_path = os.path.join(execute_context.job_directory, "test_datatypes_conf.xml")
        with open(conf_path, "w") as f:
            f.write(LPED_DATATYPES_CONF)
        escape_dir = os.path.join(os.path.dirname(execute_context.job_directory), f"escape-{uuid4().hex}")
        os.makedirs(escape_dir)
        try:
            base_name = ("../" * 40) + os.path.join(escape_dir.lstrip("/"), "pwned")
            request = {
                "targets": [
                    {
                        "destination": {"type": "hdas"},
                        "elements": [
                            {
                                "ext": "lped",
                                "name": base_name,
                                "composite": {"elements": [{"src": "pasted", "paste_content": "ped content\n"}]},
                            }
                        ],
                    }
                ]
            }
            execute_context.execute_request(request, datatypes_registry=conf_path)
            # base_name is sanitized before it becomes the composite key on this
            # branch, so the traversing name is contained rather than rejected; the
            # sink guard is covered directly by test_sniff. The invariant is no escape.
            assert os.listdir(escape_dir) == [], f"composite file escaped into {escape_dir}"
            _unnamed_output(execute_context)
        finally:
            rmtree(escape_dir, ignore_errors=True)


@contextmanager
def _execute_context(allow_localhost=False, retry_http_downloads=False):
    job_directory = mkdtemp()
    execute_context = ExecuteContext(job_directory)
    try:
        if allow_localhost:
            file_sources_path = os.path.join(job_directory, "file_sources.json")
            with open(file_sources_path, "w") as f:
                json.dump(
                    {
                        "file_sources": [
                            {"type": "http", "id": "stock_http"},
                            {"type": "base64", "id": "stock_base64"},
                            {"type": "drs", "id": "stock_drs"},
                        ],
                        "config": {
                            "symlink_allowlist": [],
                            "fetch_url_allowlist": ["127.0.0.0/24"],
                            "library_import_dir": None,
                            "user_library_import_dir": None,
                            "ftp_upload_dir": None,
                            "ftp_upload_purge": True,
                            "tmp_dir": None,
                            "listings_expiry_time": None,
                            "retry_http_downloads": retry_http_downloads,
                        },
                    },
                    f,
                )
        # temporarily set tempdir to non-existing location
        # to make sure all intermediate files are created in the working
        # directory
        tempfile.tempdir = "/abcdefgh123456"
        yield execute_context
    finally:
        tempfile.tempdir = None
        rmtree(job_directory)
        for path in execute_context.paths_outside_job_directory:
            if os.path.exists(path):
                os.remove(path)


def _unnamed_output(execute_context: "ExecuteContext"):
    galaxy_json = execute_context.galaxy_json
    assert "__unnamed_outputs" in galaxy_json
    unnamed_outputs = galaxy_json.get("__unnamed_outputs")
    assert isinstance(unnamed_outputs, list)
    assert len(unnamed_outputs) > 0
    output = unnamed_outputs[0]
    return output


class ExecuteContext:
    def __init__(self, directory):
        self.job_directory = directory
        self.galaxy_json_path = os.path.join(directory, "galaxy.json")
        self.paths_outside_job_directory: list[str] = []

    def path_outside_job_directory(self):
        # A sibling of the job directory: where ``<primary>_extra/../../<name>`` would land.
        path = os.path.join(os.path.dirname(self.job_directory), f"escaped-{uuid4().hex}.txt")
        self.paths_outside_job_directory.append(path)
        return path

    def execute_request(self, request, datatypes_registry: str | None = None):
        request_path = os.path.join(self.job_directory, "request.json")
        with open(request_path, "w") as f:
            json.dump(request, f)
        args = ["--request", request_path]
        if datatypes_registry:
            args.extend(["--galaxy-root", GALAXY_ROOT, "--datatypes-registry", datatypes_registry])
        self._execute(args)

    def _execute(self, args):
        args.extend(["--working-directory", self.job_directory])
        assert not os.path.exists(self.galaxy_json_path)
        main(args)

    @property
    def galaxy_json(self):
        assert os.path.exists(self.galaxy_json_path)
        with open(self.galaxy_json_path) as f:
            return json.load(f)


def _write_zarr_store(root: str) -> None:
    """Minimal v2 zarr layout: a .zgroup at the store root plus one array."""
    os.makedirs(os.path.join(root, "0"))
    with open(os.path.join(root, ".zgroup"), "w") as f:
        json.dump({"zarr_format": 2}, f)
    with open(os.path.join(root, "0", ".zarray"), "w") as f:
        json.dump({"zarr_format": 2, "shape": [1], "chunks": [1], "dtype": "<i4"}, f)
    with open(os.path.join(root, "0", "0"), "wb") as f:
        f.write(b"\x00\x00\x00\x00")


def _write_json(path: str, content: Any) -> None:
    with open(path, "w") as f:
        json.dump(content, f)


def _write_ome_sidecar(root: str) -> None:
    os.mkdir(os.path.join(root, "OME"))
    with open(os.path.join(root, "OME", "METADATA.ome.xml"), "w") as f:
        f.write("<OME/>")


def _fetch_single_path(
    path: str,
    ext: str | None = None,
    link_data_only: Any = None,
    purge_source: Any = None,
) -> tuple[dict[str, Any], list[str]]:
    """Fetch one path and return its metadata and relative extra-file paths."""
    with _execute_context() as execute_context:
        element: dict[str, Any] = {"src": "path", "path": path}
        if ext is not None:
            element["ext"] = ext
        if link_data_only is not None:
            element["link_data_only"] = link_data_only
        if purge_source is not None:
            element["purge_source"] = purge_source
        execute_context.execute_request(
            {"targets": [{"destination": {"type": "hdas"}, "elements": [element]}]},
            datatypes_registry=STOCK_DATATYPES_CONF,
        )
        output = _unnamed_output(execute_context)
        assert output
        result = output["elements"][0]
        staged = []
        extra_files = result.get("extra_files")
        if extra_files and os.path.isdir(extra_files):
            for dirpath, _, filenames in os.walk(extra_files):
                for filename in filenames:
                    staged.append(os.path.relpath(os.path.join(dirpath, filename), extra_files))
        if result.get("filename"):
            result["_primary_file_size"] = os.path.getsize(result["filename"])
        if len(staged) == 1 and extra_files:
            only = os.path.join(extra_files, staged[0])
            result["_staged_content"] = None
            if os.path.isfile(only) and os.path.getsize(only) < 4096:
                with open(only) as f:
                    result["_staged_content"] = f.read()
        return result, sorted(staged)


def test_directory_path_is_staged_as_directory_dataset(tmp_path):
    source = tmp_path / "some_dir"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "a.txt").write_text("hello")

    result, staged = _fetch_single_path(str(source))

    assert "error_message" not in result, result.get("error_message")
    assert result["ext"] == "directory"
    assert result["name"] == "some_dir"
    assert staged == [os.path.join("nested", "a.txt")]
    assert result["_primary_file_size"] == 0


def test_zarr_directory_path_is_detected(tmp_path):
    source = tmp_path / "input9.zarr"
    source.mkdir()
    _write_zarr_store(str(source))

    result, staged = _fetch_single_path(str(source))

    assert "error_message" not in result, result.get("error_message")
    assert result["ext"] == "zarr"
    assert ".zgroup" in staged


def test_zarr_directory_detected_without_a_zarr_suffix(tmp_path):
    source = tmp_path / "plainly_named"
    source.mkdir()
    _write_zarr_store(str(source))

    assert _fetch_single_path(str(source))[0]["ext"] == "zarr"


def test_zarr_store_wrapped_in_a_folder_is_moved_to_the_root(tmp_path):
    source = tmp_path / "upload"
    store = source / "image.zarr"
    store.mkdir(parents=True)
    _write_zarr_store(str(store))

    result, staged = _fetch_single_path(str(source))

    assert "error_message" not in result, result.get("error_message")
    assert result["ext"] == "zarr"
    assert staged == [".zgroup", os.path.join("0", ".zarray"), os.path.join("0", "0")]


def test_wrapped_store_with_a_child_named_like_the_wrapper(tmp_path):
    source = tmp_path / "upload"
    store = source / "0"
    store.mkdir(parents=True)
    _write_zarr_store(str(store))

    result, staged = _fetch_single_path(str(source), ext="ome_zarr")

    assert "error_message" not in result, result.get("error_message")
    assert staged == [".zgroup", os.path.join("0", ".zarray"), os.path.join("0", "0")]


def test_a_directory_with_a_single_folder_keeps_its_layout(tmp_path):
    source = tmp_path / "some_dir"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "a.txt").write_text("hello")

    result, staged = _fetch_single_path(str(source), ext="directory")

    assert "error_message" not in result, result.get("error_message")
    assert staged == [os.path.join("nested", "a.txt")]


@pytest.mark.parametrize(
    "describe_store",
    [
        pytest.param(lambda root: None, id="plain"),
        pytest.param(
            lambda root: _write_json(os.path.join(root, ".zattrs"), {"multiscales": [{"version": "0.4"}]}),
            id="ngff-multiscales",
        ),
        pytest.param(lambda root: _write_ome_sidecar(root), id="bioformats2raw-sidecar"),
    ],
)
def test_ome_zarr_directory_is_detected_as_zarr(tmp_path, describe_store):
    source = tmp_path / "image.zarr"
    source.mkdir()
    _write_zarr_store(str(source))
    describe_store(str(source))

    assert _fetch_single_path(str(source))[0]["ext"] == "zarr"


def test_explicit_ome_zarr_extension(tmp_path):
    source = tmp_path / "image.zarr"
    source.mkdir()
    _write_zarr_store(str(source))
    _write_ome_sidecar(str(source))

    assert _fetch_single_path(str(source), ext="ome_zarr")[0]["ext"] == "ome_zarr"


def test_explicit_ext_overrides_directory_sniffing(tmp_path):
    source = tmp_path / "input9.zarr"
    source.mkdir()
    _write_zarr_store(str(source))

    assert _fetch_single_path(str(source), ext="directory")[0]["ext"] == "directory"


def test_directory_upload_rejects_a_non_directory_datatype(tmp_path):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    result, staged = _fetch_single_path(str(source), ext="txt")

    assert "not a directory datatype" in result["error_message"]
    assert staged == []
    assert source.is_dir(), "the source must be left alone when the request is rejected"


def test_directory_upload_rejects_linking(tmp_path):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    result, _ = _fetch_single_path(str(source), link_data_only=True)

    assert "linking directory datasets is not implemented" in result["error_message"]
    assert source.is_dir()


def test_directory_upload_purges_the_source_when_asked(tmp_path):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    result, staged = _fetch_single_path(str(source), purge_source=True)

    assert "error_message" not in result, result.get("error_message")
    assert staged == ["a.txt"]
    assert not source.exists(), "purge_source: true must not leave the source tree behind"


def test_directory_upload_keeps_the_source_when_not_purging(tmp_path):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    result, staged = _fetch_single_path(str(source), purge_source=False)

    assert "error_message" not in result, result.get("error_message")
    assert staged == ["a.txt"]
    assert (source / "a.txt").read_text() == "hello"


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores directory permissions")
def test_directory_purge_keeps_the_staged_copy_when_the_source_cannot_be_removed(tmp_path):
    parent = tmp_path / "locked"
    source = parent / "some_dir"
    source.mkdir(parents=True)
    (source / "a.txt").write_text("hello")
    # Removing source requires write permission on parent.
    parent.chmod(0o500)
    try:
        result, staged = _fetch_single_path(str(source), purge_source=True)
    finally:
        parent.chmod(0o700)

    assert "error_message" not in result, result.get("error_message")
    assert staged == ["a.txt"], "the staged tree must survive intact"


def test_directory_purge_renames_within_a_filesystem(tmp_path, monkeypatch):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    copied = []
    real_copytree = shutil.copytree

    def spy_copytree(src, dst, *args, **kwargs):
        copied.append(src)
        return real_copytree(src, dst, *args, **kwargs)

    monkeypatch.setattr(shutil, "copytree", spy_copytree)

    result, staged = _fetch_single_path(str(source), purge_source=True)

    assert "error_message" not in result, result.get("error_message")
    assert staged == ["a.txt"]
    assert not source.exists()
    assert copied == [], f"expected a rename, but the tree was copied: {copied}"


def test_directory_purge_falls_back_to_copying_when_the_source_is_read_only(tmp_path, monkeypatch):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    def is_our_source(candidate) -> bool:
        return os.path.abspath(str(candidate)) == os.path.abspath(str(source))

    real_rename = os.rename
    real_rmtree = shutil.rmtree

    def refuse_rename(src, dst, *args, **kwargs):
        if is_our_source(src):
            raise OSError(errno.EROFS, "Read-only file system")
        return real_rename(src, dst, *args, **kwargs)

    def refuse_rmtree(path, ignore_errors=False, **kwargs):
        if is_our_source(path):
            if ignore_errors:
                return
            raise OSError(errno.EROFS, "Read-only file system")
        return real_rmtree(path, ignore_errors=ignore_errors, **kwargs)

    monkeypatch.setattr(os, "rename", refuse_rename)
    monkeypatch.setattr(shutil, "rmtree", refuse_rmtree)

    result, staged = _fetch_single_path(str(source), purge_source=True)

    assert "error_message" not in result, result.get("error_message")
    assert staged == ["a.txt"]
    assert (source / "a.txt").read_text() == "hello", "a read-only source is left in place"


def test_directory_path_with_a_trailing_slash(tmp_path):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    result, staged = _fetch_single_path(f"{source}{os.sep}")

    assert "error_message" not in result, result.get("error_message")
    assert result["name"] == "some_dir"
    assert staged == ["a.txt"]


def test_a_directory_holding_a_text_file_named_meta_is_not_zarr(tmp_path):
    source = tmp_path / "notes"
    source.mkdir()
    (source / "meta").write_text("just some notes, not JSON\n")

    result, _ = _fetch_single_path(str(source))

    assert "error_message" not in result, result.get("error_message")
    assert result["ext"] == "directory"


def test_a_directory_holding_a_json_meta_file_is_not_zarr(tmp_path):
    source = tmp_path / "notes"
    source.mkdir()
    (source / "meta").write_text('{"description": "notes"}')

    result, _ = _fetch_single_path(str(source))

    assert "error_message" not in result, result.get("error_message")
    assert result["ext"] == "directory"


@pytest.mark.parametrize("meta_content", ["[1]", '"notes"', "null", "12"])
def test_non_object_json_meta_uses_directory_datatype(tmp_path, meta_content):
    source = tmp_path / "notes"
    source.mkdir()
    (source / "meta").write_text(meta_content)

    result, staged = _fetch_single_path(str(source))

    assert "error_message" not in result, result.get("error_message")
    assert result["ext"] == "directory"
    assert staged == ["meta"]


@pytest.mark.parametrize(
    "make_link",
    [
        pytest.param(lambda root: os.symlink("chunk", os.path.join(root, "a")), id="internal"),
        pytest.param(lambda root: os.symlink(os.path.join("..", "secret"), os.path.join(root, "a")), id="escaping"),
        pytest.param(lambda root: os.symlink(os.pardir, os.path.join(root, "a")), id="ancestor"),
    ],
)
def test_directory_uploads_refuse_symlinks(tmp_path, make_link):
    (tmp_path / "secret").write_text("not yours")
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "chunk").write_text("payload")
    make_link(str(source))

    result, staged = _fetch_single_path(str(source), purge_source=True)

    assert "symbolic links are not supported" in result["error_message"]
    assert staged == [], "nothing may be staged from a refused directory"
    assert source.is_dir(), "the source must be left alone"


def test_a_symlinked_directory_root_is_refused(tmp_path):
    real = tmp_path / "real_store"
    real.mkdir()
    (real / "a.txt").write_text("payload")
    source = tmp_path / "some_dir"
    source.symlink_to(os.path.join(".", "real_store"))

    result, _ = _fetch_single_path(str(source), purge_source=True)

    assert "symbolic links are not supported" in result["error_message"]
    assert real.is_dir()


def test_a_directory_containing_the_staging_location_is_refused(tmp_path):
    with _execute_context() as execute_context:
        job_directory = execute_context.job_directory
        execute_context.execute_request(
            {
                "targets": [
                    {
                        "destination": {"type": "hdas"},
                        "elements": [{"src": "path", "path": job_directory}],
                    }
                ]
            },
            datatypes_registry=STOCK_DATATYPES_CONF,
        )
        result = _unnamed_output(execute_context)["elements"][0]

    assert "contains the location it would be staged to" in result["error_message"]


def test_the_filesystem_root_is_refused(tmp_path):
    result, staged = _fetch_single_path(os.sep, purge_source=False)

    assert "error_message" in result, "uploading / must not be attempted"
    assert staged == []


@pytest.mark.parametrize(
    "checksum",
    [
        pytest.param({"hashes": [{"hash_function": "MD5", "hash_value": "0" * 32}]}, id="hashes-list"),
        pytest.param({"MD5": "0" * 32}, id="md5-key"),
        pytest.param({"SHA-256": "0" * 64}, id="sha256-key"),
    ],
)
def test_directory_uploads_refuse_checksums(tmp_path, checksum):
    source = tmp_path / "some_dir"
    source.mkdir()
    (source / "a.txt").write_text("hello")

    with _execute_context() as execute_context:
        element = {"src": "path", "path": str(source)}
        element.update(checksum)
        execute_context.execute_request(
            {"targets": [{"destination": {"type": "hdas"}, "elements": [element]}]},
            datatypes_registry=STOCK_DATATYPES_CONF,
        )
        result = _unnamed_output(execute_context)["elements"][0]

    assert "checksums are not supported" in result["error_message"]


@pytest.mark.parametrize(
    "max_parallel_downloads, url_count, expected_peak",
    [
        pytest.param(None, 3, 1, id="not-set-downloads-one-at-a-time"),
        pytest.param(1, 3, 1, id="one-downloads-one-at-a-time"),
        pytest.param(2, 4, 2, id="limit-below-url-count"),
        pytest.param(4, 3, 3, id="limit-above-url-count"),
        pytest.param(20, 16, 8, id="limit-clamped-to-eight"),
    ],
)
def test_url_downloads_run_concurrently_up_to_the_limit(tmp_path, max_parallel_downloads, url_count, expected_peak):
    files = {f"/{i}.txt": f"file {i}\n".encode() for i in range(url_count)}
    with _serve_concurrently(
        tmp_path, files, hold_until_in_flight=expected_peak, count_requests_over_the_limit=True
    ) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            request: dict[str, Any] = {
                "targets": [{"destination": {"type": "hdas"}, "elements": server.url_elements()}]
            }
            if max_parallel_downloads is not None:
                request["max_parallel_downloads"] = max_parallel_downloads
            execute_context.execute_request(request)
            states = [element.get("state") for element in _unnamed_output(execute_context)["elements"]]

    assert server.peak_in_flight == expected_peak
    assert states == ["ok"] * url_count


def test_parallel_downloads_send_each_url_its_own_headers(tmp_path, monkeypatch):
    evaluate_template_config = BaseFilesSource._evaluate_template_config

    def slow_evaluate_template_config(self, *args, **kwargs):
        # Widens the window in which concurrent downloads could pick up each other's headers.
        time.sleep(0.01)
        return evaluate_template_config(self, *args, **kwargs)

    monkeypatch.setattr(BaseFilesSource, "_evaluate_template_config", slow_evaluate_template_config)
    files = {f"/{i}.txt": f"file {i}\n".encode() for i in range(16)}
    with _serve_concurrently(tmp_path, files, hold_until_in_flight=8) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            elements = [
                {"src": "url", "url": server.url(path), "headers": {"Authorization": f"Bearer token-{path}"}}
                for path in files
            ]
            execute_context.execute_request(
                {"max_parallel_downloads": 8, "targets": [{"destination": {"type": "hdas"}, "elements": elements}]}
            )

    assert server.authorization_by_path == {path: f"Bearer token-{path}" for path in files}


def test_parallel_downloads_keep_request_order_and_content(tmp_path):
    files = {"/a.txt": b"content a\n", "/b.txt": b"content b\n", "/c.txt": b"content c\n"}
    # The first download finishes last, so completion order differs from request order.
    with _serve_concurrently(tmp_path, files, hold_until_in_flight=3, delays={"/a.txt": 0.1}) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            local_path = os.path.join(execute_context.job_directory, "local.txt")
            with open(local_path, "w") as f:
                f.write("local content\n")
            execute_context.execute_request(
                {
                    "max_parallel_downloads": 4,
                    "targets": [
                        {
                            "destination": {"type": "hdas"},
                            "elements": [
                                {"src": "url", "url": server.url("/a.txt")},
                                {"src": "path", "path": local_path},
                                {"src": "url", "url": server.url("/b.txt")},
                                {"src": "url", "url": server.url("/c.txt")},
                            ],
                        }
                    ],
                }
            )
            elements = _unnamed_output(execute_context)["elements"]
            names_and_contents = [(element["name"], _read(element["filename"])) for element in elements]

    assert names_and_contents == [
        ("a.txt", "content a\n"),
        ("local.txt", "local content\n"),
        ("b.txt", "content b\n"),
        ("c.txt", "content c\n"),
    ]


def test_parallel_downloads_fill_nested_collection_in_request_order(tmp_path):
    files = {
        f"/{sample}_{direction}.txt": f"{sample} {direction}\n".encode()
        for sample in ("s1", "s2")
        for direction in ("forward", "reverse")
    }
    with _serve_concurrently(tmp_path, files, hold_until_in_flight=4, delays={"/s1_forward.txt": 0.1}) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            execute_context.execute_request(
                {
                    "max_parallel_downloads": 4,
                    "targets": [
                        {
                            "destination": {"type": "hdca"},
                            "collection_type": "list:paired",
                            "elements": [
                                {
                                    "name": sample,
                                    "elements": [
                                        {"name": "forward", "src": "url", "url": server.url(f"/{sample}_forward.txt")},
                                        {"name": "reverse", "src": "url", "url": server.url(f"/{sample}_reverse.txt")},
                                    ],
                                }
                                for sample in ("s1", "s2")
                            ],
                        }
                    ],
                }
            )
            samples = _unnamed_output(execute_context)["elements"]
            tree = [
                (sample["name"], [(pair["name"], _read(pair["filename"])) for pair in sample["elements"]])
                for sample in samples
            ]

    assert tree == [
        ("s1", [("forward", "s1 forward\n"), ("reverse", "s1 reverse\n")]),
        ("s2", [("forward", "s2 forward\n"), ("reverse", "s2 reverse\n")]),
    ]


def test_failed_url_among_parallel_downloads_fails_only_its_dataset(tmp_path):
    output, expected_error = _fetch_with_a_missing_url(tmp_path, {"destination": {"type": "hdas"}})

    assert [element.get("state") for element in output["elements"]] == ["ok", None, "ok"]
    assert output["elements"][1]["error_message"] == expected_error


def test_failed_url_among_parallel_downloads_fails_the_collection(tmp_path):
    output, expected_error = _fetch_with_a_missing_url(
        tmp_path, {"destination": {"type": "hdca"}, "collection_type": "list"}
    )

    assert output["elements"] is None
    assert output["error_message"] == f"Failed to fetch collection element(s):\n\n- {expected_error}"


def test_failed_url_among_parallel_downloads_with_allow_failed_collections(tmp_path):
    output, expected_error = _fetch_with_a_missing_url(
        tmp_path, {"destination": {"type": "hdca"}, "collection_type": "list"}, allow_failed_collections=True
    )

    assert "error_message" not in output
    assert [element.get("error_message") for element in output["elements"]] == [None, expected_error, None]


def test_parallel_downloads_skip_deferred_urls(tmp_path):
    files = {"/deferred.txt": b"deferred\n", "/fetched.txt": b"fetched\n"}
    with _serve_concurrently(tmp_path, files) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            execute_context.execute_request(
                {
                    "max_parallel_downloads": 4,
                    "targets": [
                        {
                            "destination": {"type": "hdas"},
                            "elements": [
                                {"src": "url", "url": server.url("/deferred.txt"), "deferred": True},
                                {"src": "url", "url": server.url("/fetched.txt")},
                            ],
                        }
                    ],
                }
            )
            states = [element["state"] for element in _unnamed_output(execute_context)["elements"]]

    assert states == ["deferred", "ok"]
    assert server.requested_paths == ["/fetched.txt"]


def test_parallel_downloads_leave_other_file_sources_sequential(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="galaxy.tools.data_fetch")
    base64_url = f"base64://{b64encode(b'inline content').decode()}"
    with _serve_concurrently(tmp_path, {"/a.txt": b"content a\n", "/b.txt": b"content b\n"}) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            execute_context.execute_request(
                {
                    "max_parallel_downloads": 4,
                    "targets": [
                        {
                            "destination": {"type": "hdas"},
                            "elements": [
                                {"src": "url", "url": server.url("/a.txt")},
                                {"src": "url", "url": base64_url},
                                {"src": "url", "url": server.url("/b.txt")},
                                {"src": "url", "url": base64_url},
                            ],
                        }
                    ],
                }
            )
            states = [element.get("state") for element in _unnamed_output(execute_context)["elements"]]

    assert states == ["ok"] * 4
    assert _progress_messages(caplog)[0] == "Downloading 2 URLs, up to 2 at a time"


def test_job_reports_progress_without_query_strings(tmp_path, caplog):
    files = {"/a.txt": b"content a\n", "/b.txt": b"content b\n"}
    caplog.set_level(logging.INFO, logger="galaxy.tools.data_fetch")
    with _serve_concurrently(tmp_path, files, hold_until_in_flight=2) as server:
        with _execute_context(allow_localhost=True) as execute_context:
            execute_context.execute_request(
                {
                    "max_parallel_downloads": 2,
                    "targets": [
                        {
                            "destination": {"type": "hdas"},
                            "elements": [
                                {"src": "url", "url": server.url("/a.txt")},
                                {"src": "url", "url": server.url("/b.txt?token=secret")},
                            ],
                        }
                    ],
                }
            )

    messages = _progress_messages(caplog)
    assert messages[0] == "Downloading 2 URLs, up to 2 at a time"
    # Downloads finish in any order, and processing a.txt may overlap the download of b.txt.
    assert sorted(message for message in messages if message.startswith("Downloaded")) == [
        "Downloaded a.txt: 10 bytes in <time>",
        "Downloaded b.txt: 10 bytes in <time>",
    ]
    # Processing these small files is fast, so it is not reported.
    assert [message for message in messages if message.startswith("Processed")] == []


def test_job_progress_omits_userinfo_of_a_url_without_path(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(data_fetch, "LOG_PROCESSING_OVER_SECONDS", -1.0)
    caplog.set_level(logging.INFO, logger="galaxy.tools.data_fetch")
    # The directory server answers a request for "/" with index.html.
    with _serve_concurrently(tmp_path, {"/index.html": b"root\n"}) as server:
        host = server.url("").removeprefix("http://")
        with _execute_context(allow_localhost=True) as execute_context:
            execute_context.execute_request(
                {
                    "targets": [
                        {
                            "destination": {"type": "hdas"},
                            "elements": [{"src": "url", "url": f"http://user:secret@{host}"}],
                        }
                    ]
                }
            )

    assert _progress_messages(caplog) == [
        f"Downloaded {host}: 5 bytes in <time>",
        f"Processed {host} (txt) in <time>",
    ]


def test_job_progress_omits_content_of_a_base64_url(caplog, monkeypatch):
    monkeypatch.setattr(data_fetch, "LOG_PROCESSING_OVER_SECONDS", -1.0)
    caplog.set_level(logging.INFO, logger="galaxy.tools.data_fetch")
    base64_url = f"base64://{b64encode(b'inline content').decode()}"
    with _execute_context() as execute_context:
        execute_context.execute_request(
            {"targets": [{"destination": {"type": "hdas"}, "elements": [{"src": "url", "url": base64_url}]}]}
        )

    assert _progress_messages(caplog) == [
        "Downloaded base64 content: 14 bytes in <time>",
        "Processed base64 content (txt) in <time>",
    ]


def _progress_messages(caplog) -> list[str]:
    return [
        # Durations and rates vary from run to run.
        re.sub(r" in \d+\.\d s( \(.+\))?$", " in <time>", record.getMessage())
        for record in caplog.records
        if record.name == "galaxy.tools.data_fetch"
    ]


def _fetch_with_a_missing_url(tmp_path, target: dict[str, Any], **request_options) -> tuple[dict[str, Any], str]:
    """Fetch three URLs in parallel, the second of which is not served; return the output and its expected error."""
    with _serve_concurrently(tmp_path, {"/first.txt": b"first\n", "/third.txt": b"third\n"}) as server:
        urls = [server.url(path) for path in ("/first.txt", "/missing.txt", "/third.txt")]
        with _execute_context(allow_localhost=True) as execute_context:
            execute_context.execute_request(
                {
                    "max_parallel_downloads": 3,
                    **request_options,
                    "targets": [{**target, "elements": [{"src": "url", "url": url} for url in urls]}],
                }
            )
            output = _unnamed_output(execute_context)
    return output, f"Failed to fetch url: 404 Client Error: File not found for url: {urls[1]} ({urls[1]})"


def _read(path: str) -> str:
    with open(path) as f:
        return f.read()


# How long a request waits for the expected number of concurrent requests before it is served anyway.
CONCURRENCY_WAIT_SECONDS = 3.0
# After the expected number is reached, requests stay open this long, so a request over the limit is counted too.
CONCURRENCY_GRACE_SECONDS = 0.1


class _ConcurrencyRecorder:
    """Records the requests a test server receives and the peak number open at once.

    Each request waits until ``hold_until_in_flight`` requests are open (or a timeout passes),
    so downloads that really run in parallel reach that peak however slowly their threads start.
    """

    def __init__(
        self,
        served_paths: list[str],
        hold_until_in_flight: int,
        count_requests_over_the_limit: bool,
        delays: dict[str, float],
    ):
        self.served_paths = served_paths
        self.hold_until_in_flight = hold_until_in_flight
        self.count_requests_over_the_limit = count_requests_over_the_limit
        self.delays = delays
        self.base_url = ""
        self.peak_in_flight = 0
        self.requested_paths: list[str] = []
        self.authorization_by_path: dict[str, str | None] = {}
        self._in_flight = 0
        self._condition = threading.Condition()

    def url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def url_elements(self) -> list[dict[str, Any]]:
        return [{"src": "url", "url": self.url(path)} for path in self.served_paths]

    @contextmanager
    def request(self, path: str) -> Iterator[None]:
        with self._condition:
            self.requested_paths.append(path)
            self._in_flight += 1
            self.peak_in_flight = max(self.peak_in_flight, self._in_flight)
            self._condition.notify_all()
            reached = self._condition.wait_for(
                lambda: self._in_flight >= self.hold_until_in_flight, timeout=CONCURRENCY_WAIT_SECONDS
            )
        try:
            if reached and self.count_requests_over_the_limit:
                time.sleep(CONCURRENCY_GRACE_SECONDS)
            time.sleep(self.delays.get(path, 0))
            yield
        finally:
            with self._condition:
                self._in_flight -= 1


@contextmanager
def _serve_concurrently(
    root: Path,
    files: dict[str, bytes],
    *,
    hold_until_in_flight: int = 1,
    count_requests_over_the_limit: bool = False,
    delays: dict[str, float] | None = None,
) -> Iterator[_ConcurrencyRecorder]:
    """Serve ``files`` (keyed by URL path) from ``root``, recording requests with a :class:`_ConcurrencyRecorder`."""
    for path, body in files.items():
        (root / path.lstrip("/")).write_bytes(body)
    recorder = _ConcurrencyRecorder(list(files), hold_until_in_flight, count_requests_over_the_limit, delays or {})

    class Handler(QuietDirectoryRequestHandler):
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            recorder.authorization_by_path[path] = self.headers.get("Authorization")
            with recorder.request(path):
                super().do_GET()

    with serve_directory(root, handler_class=Handler) as base_url:
        recorder.base_url = base_url
        yield recorder
