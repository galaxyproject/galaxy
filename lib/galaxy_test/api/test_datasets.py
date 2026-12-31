import textwrap
import zipfile
from io import BytesIO
from typing import Any
from urllib.parse import quote

import pytest
import requests

from galaxy.model import DatasetHash
from galaxy.model.unittest_utils.store_fixtures import (
    deferred_hda_model_store_dict,
    one_hda_model_store_dict,
    TEST_SOURCE_URI,
)
from galaxy.tool_util.verify.test_data import TestDataResolver
from galaxy_test.base.api_asserts import (
    assert_error_message_contains,
    assert_has_keys,
)
from galaxy_test.base.decorators import (
    requires_admin,
    requires_new_history,
    requires_new_library,
)
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    LibraryPopulator,
    skip_without_datatype,
    skip_without_tool,
)
from ._framework import ApiTestCase

COMPOSITE_DATA_FETCH_REQUEST_1 = {
    "src": "composite",
    "ext": "velvet",
    "composite": {
        "items": [
            {"src": "pasted", "paste_content": "sequences content"},
            {"src": "pasted", "paste_content": "roadmaps content"},
            {"src": "pasted", "paste_content": "log content"},
        ]
    },
}


class TestDatasetsApi(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.library_populator = LibraryPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    def test_index(self):
        index_response = self._get("datasets")
        self._assert_status_code_is(index_response, 200)

    def test_index_using_keys(self, history_id):
        expected_keys = "id"
        self.dataset_populator.new_dataset(history_id)
        index_response = self._get(f"datasets?keys={expected_keys}")
        self._assert_status_code_is(index_response, 200)
        datasets = index_response.json()
        for dataset in datasets:
            assert len(dataset) == 1
            self._assert_has_keys(dataset, "id")

    @requires_new_history
    def test_index_order_by_size(self):
        num_datasets = 3
        history_id = self.dataset_populator.new_history()
        dataset_ids_ordered_by_size_asc = []
        for index in range(num_datasets):
            dataset_content = (index + 1) * "content"
            hda = self.dataset_populator.new_dataset(history_id, content=dataset_content)
            dataset_ids_ordered_by_size_asc.append(hda["id"])
        dataset_ids_ordered_by_size = dataset_ids_ordered_by_size_asc[::-1]
        self.dataset_populator.wait_for_history(history_id)

        self._assert_history_datasets_ordered(
            history_id, order_by="size", expected_ids_order=dataset_ids_ordered_by_size
        )
        self._assert_history_datasets_ordered(
            history_id, order_by="size-asc", expected_ids_order=dataset_ids_ordered_by_size_asc
        )

    def _assert_history_datasets_ordered(self, history_id, order_by: str, expected_ids_order: list[str]):
        datasets_response = self._get(f"histories/{history_id}/contents?v=dev&keys=size&order={order_by}")
        self._assert_status_code_is(datasets_response, 200)
        datasets = datasets_response.json()
        assert len(datasets) == len(expected_ids_order)
        for index, dataset in enumerate(datasets):
            assert dataset["id"] == expected_ids_order[index]

    @requires_new_history
    def test_search_datasets(self):
        with self.dataset_populator.test_history_for(self.test_search_datasets) as history_id:
            hda_id = self.dataset_populator.new_dataset(history_id)["id"]
            payload = {"limit": 1, "offset": 0, "history_id": history_id}
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 1
            assert index_response[0]["id"] == hda_id
            fetch_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["1\n2\n3"]
            ).json()
            hdca_id = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)["id"]
            index_payload_1 = {"limit": 3, "offset": 0, "order": "hid", "history_id": history_id}
            index_response = self._get("datasets", index_payload_1).json()
            assert len(index_response) == 3
            assert index_response[0]["hid"] == 3
            assert index_response[1]["hid"] == 2
            assert index_response[2]["hid"] == 1
            assert index_response[2]["history_content_type"] == "dataset"
            assert index_response[2]["id"] == hda_id
            assert index_response[1]["history_content_type"] == "dataset_collection"
            assert index_response[1]["id"] == hdca_id
            index_payload_2 = {"limit": 2, "offset": 0, "q": ["history_content_type"], "qv": ["dataset"]}
            index_response = self._get("datasets", index_payload_2).json()
            assert index_response[1]["id"] == hda_id

    @requires_new_history
    def test_search_by_tag(self):
        with self.dataset_populator.test_history_for(self.test_search_by_tag) as history_id:
            hda_id = self.dataset_populator.new_dataset(history_id)["id"]
            update_payload = {
                "tags": ["cool:new_tag", "cool:another_tag"],
            }
            updated_hda = self._put(f"histories/{history_id}/contents/{hda_id}", update_payload, json=True).json()
            assert "cool:new_tag" in updated_hda["tags"]
            assert "cool:another_tag" in updated_hda["tags"]
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["history_content_type", "tag"],
                "qv": ["dataset", "cool:new_tag"],
                "history_id": history_id,
            }
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 1
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["history_content_type", "tag-contains"],
                "qv": ["dataset", "new_tag"],
                "history_id": history_id,
            }
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 1
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["history_content_type", "tag-contains"],
                "qv": ["dataset", "notag"],
                "history_id": history_id,
            }
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 0

    @requires_new_history
    def test_search_by_tag_case_insensitive(self):
        with self.dataset_populator.test_history_for(self.test_search_by_tag_case_insensitive) as history_id:
            hda_id = self.dataset_populator.new_dataset(history_id)["id"]
            update_payload = {
                "tags": ["name:new_TAG", "cool:another_TAG"],
            }
            updated_hda = self._put(f"histories/{history_id}/contents/{hda_id}", update_payload, json=True).json()
            assert "name:new_TAG" in updated_hda["tags"]
            assert "cool:another_TAG" in updated_hda["tags"]
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["history_content_type", "tag"],
                "qv": ["dataset", "name:new_tag"],
                "history_id": history_id,
            }
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 1
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["history_content_type", "tag-contains"],
                "qv": ["dataset", "new_tag"],
                "history_id": history_id,
            }
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 1
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["history_content_type", "tag-contains"],
                "qv": ["dataset", "notag"],
                "history_id": history_id,
            }
            index_response = self._get("datasets", payload).json()
            assert len(index_response) == 0

    @requires_new_history
    def test_search_by_tool_id(self):
        with self.dataset_populator.test_history_for(self.test_search_by_tool_id) as history_id:
            self.dataset_populator.new_dataset(history_id)
            payload = {
                "limit": 1,
                "offset": 0,
                "q": ["history_content_type", "tool_id"],
                "qv": ["dataset", "__DATA_FETCH__"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 1
            payload = {
                "limit": 1,
                "offset": 0,
                "q": ["history_content_type", "tool_id"],
                "qv": ["dataset", "__DATA_FETCH__X"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 0
            payload = {
                "limit": 1,
                "offset": 0,
                "q": ["history_content_type", "tool_id-contains"],
                "qv": ["dataset", "ATA_FETCH"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 1
            self.dataset_collection_populator.create_list_in_history(
                history_id, name="search by tool id", contents=["1\n2\n3"], wait=True
            )
            payload = {
                "limit": 10,
                "offset": 0,
                "q": ["name", "tool_id"],
                "qv": ["search by tool id", "__DATA_FETCH__"],
                "history_id": history_id,
            }
            result = self._get("datasets", payload).json()
            assert result[0]["name"] == "search by tool id", result
            payload = {
                "limit": 1,
                "offset": 0,
                "q": ["history_content_type", "tool_id"],
                "qv": ["dataset_collection", "uploadX"],
                "history_id": history_id,
            }
            result = self._get("datasets", payload).json()
            assert len(result) == 0

    @requires_new_history
    def test_search_by_extension(self):
        with self.dataset_populator.test_history_for(self.test_search_by_extension) as history_id:
            self.dataset_populator.new_dataset(history_id, wait=True)
            payload = {
                "q": ["extension"],
                "qv": ["txt"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 1
            payload = {
                "q": ["extension"],
                "qv": ["bam"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 0
            payload = {
                "q": ["extension-in"],
                "qv": ["bam,txt"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 1
            payload = {
                "q": ["extension-like"],
                "qv": ["t%t"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 1
            payload = {
                "q": ["extension-like"],
                "qv": ["b%m"],
                "history_id": history_id,
            }
            assert len(self._get("datasets", payload).json()) == 0

    def test_invalid_search(self):
        payload = {
            "limit": 10,
            "offset": 0,
            "q": ["history_content_type", "tag-invalid_op"],
            "qv": ["dataset", "notag"],
        }
        index_response = self._get("datasets", payload)
        self._assert_status_code_is(index_response, 400)
        assert index_response.json()["err_msg"] == "bad op in filter"

    def test_search_returns_only_accessible(self, history_id):
        hda_id = self.dataset_populator.new_dataset(history_id)["id"]
        with self._different_user():
            payload = {"limit": 10, "offset": 0, "q": ["history_content_type"], "qv": ["dataset"]}
            index_response = self._get("datasets", payload).json()
            for item in index_response:
                assert hda_id != item["id"]

    def test_show(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        show_response = self._get(f"datasets/{hda1['id']}")
        self._assert_status_code_is(show_response, 200)
        self.__assert_matches_hda(hda1, show_response.json())

    def test_show_permission_denied(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id)
        self.dataset_populator.make_private(history_id=history_id, dataset_id=hda["id"])
        with self._different_user():
            show_response = self._get(f"datasets/{hda['id']}")
            self._assert_status_code_is(show_response, 403)

    @pytest.mark.parametrize("fetch_data", [True, False])
    def test_show_upload_permissions(self, history_id, fetch_data):
        role_id = self.dataset_populator.user_private_role_id()
        hda = self.dataset_populator.new_dataset(history_id, fetch_data=fetch_data, wait=True)
        show_response = self._get(f"datasets/{hda['id']}")
        self._assert_status_code_is(show_response, 200)
        # New users get private data by default, so the access role is the private role as well.
        assert show_response.json()["permissions"] == {"manage": [role_id], "access": [role_id]}

    @requires_admin
    def test_admin_can_update_permissions(self, history_id):
        # Create private dataset
        hda = self.dataset_populator.new_dataset(history_id)
        dataset_id = hda["id"]
        self.dataset_populator.make_private(history_id=history_id, dataset_id=dataset_id)

        # Admin removes restrictions
        payload = {"action": "remove_restrictions"}
        update_response = self._put(f"datasets/{dataset_id}/permissions", payload, admin=True, json=True)
        self._assert_status_code_is_ok(update_response)

        # Other users can access the dataset
        with self._different_user():
            show_response = self._get(f"datasets/{hda['id']}")
            self._assert_status_code_is_ok(show_response)

    @requires_admin
    def test_permissions_changed_while_queued_survive_job_finish(self, history_id, test_http_server):
        url = test_http_server.get_url(
            remote_url="https://httpstat.us/200?sleep=5000",
            body="OK",
            sleep_ms=5000,
        )
        payload = {
            "history_id": history_id,
            "targets": [{"destination": {"type": "hdas"}, "items": [{"src": "url", "url": url, "ext": "txt"}]}],
        }
        fetch_response = self.dataset_populator.fetch(payload, wait=False)
        self._assert_status_code_is(fetch_response, 200)
        response = fetch_response.json()
        dataset_id = response["outputs"][0]["id"]

        update_response = self._put(
            f"datasets/{dataset_id}/permissions", {"action": "remove_restrictions"}, admin=True, json=True
        )
        self._assert_status_code_is_ok(update_response)
        assert self.dataset_populator.get_job_details(response["jobs"][0]["id"]).json()["state"] != "ok"

        self.dataset_populator.wait_for_job(response["jobs"][0]["id"], assert_ok=True)
        with self._different_user():
            show_response = self._get(f"datasets/{dataset_id}")
            self._assert_status_code_is_ok(show_response)

    def test_make_private_is_idempotent(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        for _ in range(2):
            update_response = self._put(f"datasets/{hda['id']}/permissions", {"action": "make_private"}, json=True)
            self._assert_status_code_is_ok(update_response)
        permissions = self._get(f"datasets/{hda['id']}").json()["permissions"]
        assert len(permissions["access"]) == 1

    def __assert_matches_hda(self, input_hda, query_hda):
        self._assert_has_keys(query_hda, "id", "name")
        assert input_hda["name"] == query_hda["name"]
        assert input_hda["id"] == query_hda["id"]

    def test_display(self, history_id):
        contents = textwrap.dedent("""\
        1   2   3   4
        A   B   C   D
        10  20  30  40
        """)
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, wait=True)
        display_response = self._get(f"histories/{history_id}/contents/{hda1['id']}/display", {"raw": "True"})
        self._assert_status_code_is(display_response, 200)
        assert display_response.text == contents

    def test_download_always_redirects(self, history_id):
        content = "download-me\n"
        hda = self.dataset_populator.new_dataset(history_id, content=content, wait=True)
        # Authenticate via the x-api-key header (as bioblend does); it carries across the redirect.
        download_url = self._api_url(f"datasets/{hda['id']}/download", {"to_ext": "txt"})
        headers = {"x-api-key": self.galaxy_interactor.api_key}
        # The /download route always returns a 302 so every client follows redirects uniformly; for a
        # disk object store (no presigned URL) it points back at the streaming /display route.
        no_follow = requests.get(download_url, headers=headers, allow_redirects=False)
        assert no_follow.status_code == 302
        location = no_follow.headers["location"]
        assert "display" in location
        # The to_ext query param is carried through to the streaming route by the redirect.
        assert "to_ext=txt" in location
        # The client resends the x-api-key header on this same-origin redirect, so /display
        # authenticates and serves the data. A 200 here (with only the header, no cookie) is the
        # proof that auth survived the redirect -- /display would return 401 otherwise.
        followed = requests.get(download_url, headers=headers)
        assert followed.status_code == 200
        assert "download-me" in followed.text

    def test_binary_download_filename(self, history_id):
        content = self.test_data_resolver.get_filecontent("1.bam")
        hda = self.dataset_populator.new_dataset_from_test_data(
            history_id, self.test_data_resolver, "1.bam", "bam", name="Annotated alignment"
        )
        # The display URL below is requested without an API key.
        self.dataset_populator.make_dataset_public(history_id, hda["id"])
        expected_filename = (
            f'filename="Galaxy{hda["hid"]}-[Annotated_alignment].bam"; '
            f"filename*=UTF-8''Galaxy{hda['hid']}-%5BAnnotated%20alignment%5D.bam"
        )

        for download_url in (hda["download_url"], f"datasets/{hda['id']}/download"):
            for params in ({}, {"to_ext": "data"}, {"to_ext": "bam"}):
                response = self._get(download_url, params)
                self._assert_status_code_is(response, 200)
                assert response.headers["Content-Disposition"] == f"attachment; {expected_filename}"
                assert response.headers["content-type"] == "application/octet-stream"
                assert response.content == content

                head_response = self._head(download_url, params)
                self._assert_status_code_is(head_response, 200)
                assert head_response.headers["Content-Disposition"] == response.headers["Content-Disposition"]

        response = self.dataset_populator.get_history_dataset_content_raw(history_id, dataset=hda)
        self._assert_status_code_is(response, 200)
        assert response.headers["Content-Disposition"] == f"inline; {expected_filename}"
        assert response.content == content

        for display_url in (f"datasets/{hda['id']}/display", f"{self.url}datasets/{hda['id']}/display"):
            response = self._get(display_url)
            self._assert_status_code_is(response, 200)
            assert response.headers["Content-Disposition"] == f"inline; {expected_filename}"
            assert response.content == content

    def test_public_dataset_bytes_cors(self, history_id):
        # Genome browsers (igv.js, JBrowse) embedded on other sites read public BAMs and their indexes
        # with anonymous, cookie-less HEAD and single-range GET requests, and need Content-Range to size the file.
        content = self.test_data_resolver.get_filecontent("1.bam")
        hda = self.dataset_populator.new_dataset_from_test_data(history_id, self.test_data_resolver, "1.bam", "bam")
        self.dataset_populator.make_dataset_public(history_id, hda["id"])
        origin = "https://brc-analytics.org"

        def assert_cors(response):
            assert response.headers["Access-Control-Allow-Origin"] == "*"
            assert "Content-Range" in response.headers["Access-Control-Expose-Headers"]
            assert "Access-Control-Allow-Credentials" not in response.headers

        bam_index = {"metadata_file": "bam_index"}
        # The history-scoped metadata_file route has no HEAD variant.
        for path, params, has_head in (
            (f"datasets/{hda['id']}/display", {"to_ext": "bam"}, True),
            (f"histories/{history_id}/contents/{hda['id']}/display", {"to_ext": "bam"}, True),
            (f"datasets/{hda['id']}/metadata_file", bam_index, True),
            (f"histories/{history_id}/contents/{hda['id']}/metadata_file", bam_index, False),
        ):
            url = self._api_url(path)
            preflight = requests.options(
                url, params=params, headers={"Origin": origin, "Access-Control-Request-Method": "GET"}
            )
            self._assert_status_code_is(preflight, 200)
            assert_cors(preflight)

            if has_head:
                head = requests.head(url, params=params, headers={"Origin": origin})
                self._assert_status_code_is(head, 200)
                assert_cors(head)
                assert head.headers["Accept-Ranges"] == "bytes"

            partial = requests.get(url, params=params, headers={"Origin": origin, "Range": "bytes=0-0"})
            self._assert_status_code_is(partial, 206)
            assert_cors(partial)
            assert partial.headers["Content-Range"].startswith("bytes 0-0/")
            assert len(partial.content) == 1
            if "to_ext" in params:
                assert partial.content == content[:1]

    def test_private_dataset_bytes_cors_forbidden(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, content="private data", wait=True)
        self.dataset_populator.make_private(history_id=history_id, dataset_id=hda["id"])
        response = requests.get(
            self._api_url(f"datasets/{hda['id']}/display"),
            headers={"Origin": "https://brc-analytics.org", "Range": "bytes=0-0"},
        )
        self._assert_status_code_is(response, 403)
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        assert "private data" not in response.text

    def test_vtkxml_download_filename(self, history_id):
        hda = self.dataset_populator.new_dataset(
            history_id,
            content='<?xml version="1.0"?>\n<VTKFile type="PolyData" version="0.1">\n</VTKFile>\n',
            file_type="vtkxml",
            name="mesh",
            wait=True,
        )
        for params in ({}, {"to_ext": "data"}, {"to_ext": "vtkxml"}):
            response = self._get(f"datasets/{hda['id']}/download", params)
            self._assert_status_code_is(response, 200)
            assert response.headers["Content-Disposition"].startswith(
                f'attachment; filename="Galaxy{hda["hid"]}-[mesh].vtp"'
            )

    def test_display_images_inline(self, history_id):
        for extension, content_type in (("png", "image/png"), ("pdf", "application/pdf")):
            filename = f"454Score.{extension}"
            content = self.test_data_resolver.get_filecontent(filename)
            hda = self.dataset_populator.new_dataset_from_test_data(
                history_id, self.test_data_resolver, filename, extension
            )
            download_response = self._get(hda["download_url"])
            self._assert_status_code_is(download_response, 200)
            expected_filename = download_response.headers["Content-Disposition"].removeprefix("attachment; ")
            for preview in (False, True):
                response = self.dataset_populator.get_history_dataset_content_raw(
                    history_id, dataset=hda, preview=preview
                )
                self._assert_status_code_is(response, 200)
                assert response.headers["Content-Disposition"] == f"inline; {expected_filename}"
                assert response.headers["content-type"] == content_type
                assert response.content == content

    def test_display_preview_binary_as_text_uses_text_plain(self, history_id):
        # Regression test for https://github.com/galaxyproject/galaxy/issues/22395
        # When previewing an unknown / binary dataset as text the response must use
        # a text/plain content-type so the iframe preserves whitespace/newlines and
        # does not interpret stray characters as HTML.
        contents = "header line\nrow with < and > and &\nfinal line\n"
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, file_type="data", wait=True)
        display_response = self._get(f"histories/{history_id}/contents/{hda1['id']}/display", {"preview": "True"})
        self._assert_status_code_is(display_response, 200)
        content_type = display_response.headers.get("content-type", "")
        assert content_type.startswith("text/plain"), content_type
        assert display_response.headers["Content-Disposition"].startswith("inline; ")
        assert display_response.text == contents

    def test_display_preview_large_fasta_uses_text_plain(self, history_id):
        # Regression test for https://github.com/galaxyproject/galaxy/issues/22719
        # A fasta larger than the 100 KB preview limit must still be served as
        # text/plain so the browser preserves newlines; otherwise the header line
        # runs into the sequence and the content is rendered as HTML.
        header = ">seq0 large fasta regression test\n"
        contents = header + "".join(f"{'ACGT' * 20}\n" for _ in range(2000))
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, file_type="fasta", wait=True)
        display_response = self._get(f"histories/{history_id}/contents/{hda1['id']}/display", {"preview": "True"})
        self._assert_status_code_is(display_response, 200)
        content_type = display_response.headers.get("content-type", "")
        assert content_type.startswith("text/plain"), content_type
        assert display_response.headers.get("x-content-truncated") == "100000"
        assert display_response.text.startswith(header)
        assert len(display_response.text) <= 100000

    def _create_directory_dataset(self, history_id: str) -> tuple[dict[str, Any], str]:
        test_data_resolver = TestDataResolver()
        with open(test_data_resolver.get_filename("1.fasta")) as fh:
            fasta_contents = fh.read()
        hda1 = self.dataset_populator.new_dataset(history_id, content=fasta_contents, ftype="fasta", wait=True)
        response = self.dataset_populator.run_tool(
            "create_directory_index", inputs={"reference": {"src": "hda", "id": hda1["id"]}}, history_id=history_id
        )
        self.dataset_populator.wait_for_job(response["jobs"][0]["id"], assert_ok=True)
        return response["outputs"][0], fasta_contents

    def test_display_extra_paths(self, history_id: str):
        directory_dataset, fasta_contents = self._create_directory_dataset(history_id)
        # Check that we can access extra_files/1.fasta via the display endpoint.
        display_response = self._get(
            f"histories/{history_id}/contents/{directory_dataset['id']}/display?filename=/1.fasta"
        )
        display_response.raise_for_status()
        assert display_response.text == fasta_contents
        # Check that we can access extra_files/1.fasta via the extra_files/raw endpoint.
        extra_files_response = self._get(f"datasets/{directory_dataset['id']}/extra_files/raw/1.fasta")
        extra_files_response.raise_for_status()
        assert extra_files_response.text == fasta_contents
        head_response = self._head(f"datasets/{directory_dataset['id']}/extra_files/raw/1.fasta")
        self._assert_status_code_is(head_response, 200)
        assert head_response.headers["content-length"] == str(len(fasta_contents.encode()))
        assert head_response.content == b""

    @pytest.mark.parametrize("datatype", ["bwa_index", "ome_zarr"])
    def test_directory_subclass_download_is_zip(self, history_id: str, datatype: str):
        directory_dataset, fasta_contents = self._create_directory_dataset(history_id)
        update_response = self._put(
            f"histories/{history_id}/contents/{directory_dataset['id']}", data={"datatype": datatype}, json=True
        )
        self._assert_status_code_is(update_response, 200)
        assert update_response.json()["extension"] == datatype
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        response = self._get(f"datasets/{directory_dataset['id']}/display?to_ext={datatype}")
        self._assert_status_code_is(response, 200)
        archive = zipfile.ZipFile(BytesIO(response.content))
        assert archive.namelist() == ["1.fasta"]
        assert archive.read("1.fasta").decode() == fasta_contents

    def test_zarr_store_root_recorded_after_datatype_change(self, history_id: str):
        # A plain directory keeps its wrapper folder. Changing it to zarr sets metadata on an
        # existing dataset, whose files are left in place, so store_root names the wrapper.
        with open(TestDataResolver().get_filename("wrapped_store.zarr.zip"), "rb") as archive:
            payload = {
                "history_id": history_id,
                "targets": [
                    {
                        "destination": {"type": "hdas"},
                        "items": [
                            {
                                "src": "pasted",
                                "paste_content": "",
                                "ext": "directory",
                                "extra_files": {"items_from": "archive", "src": "files", "fuzzy_root": False},
                            }
                        ],
                    }
                ],
                "__files": {"files_0|file_data": archive},
            }
            fetch_response = self.dataset_populator.fetch(payload)
        self._assert_status_code_is(fetch_response, 200)
        dataset_id = fetch_response.json()["outputs"][0]["id"]
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)

        change_response = self._put(
            f"histories/{history_id}/contents/{dataset_id}", data={"datatype": "zarr"}, json=True
        )
        self._assert_status_code_is(change_response, 200)
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)

        details = self.dataset_populator.get_history_dataset_details(history_id, dataset_id=dataset_id)
        assert details["extension"] == "zarr"
        assert str(details["metadata_zarr_format"]) == "2"
        assert details["metadata_store_root"] == "wrapped.zarr"
        extra_files = self.dataset_populator.get_history_dataset_extra_files(history_id, dataset_id=dataset_id)
        assert "wrapped.zarr/.zgroup" in {extra_file["path"] for extra_file in extra_files}
        # Viewers such as Vizarr request files relative to the store root.
        display_response = self._get(
            f"histories/{history_id}/contents/{dataset_id}/display?filename=wrapped.zarr/.zgroup"
        )
        display_response.raise_for_status()
        assert "zarr_format" in display_response.text
        preview_response = self._get(f"histories/{history_id}/contents/{dataset_id}/display?preview=true")
        preview_response.raise_for_status()
        assert "zarr_format" in preview_response.text

    def test_display_error_handling(self, history_id):
        hda1 = self.dataset_populator.create_deferred_hda(
            history_id, "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed"
        )
        display_response = self._get(f"histories/{history_id}/contents/{hda1['id']}/display", {"raw": "True"})
        self._assert_status_code_is(display_response, 409)
        assert (
            display_response.json()["err_msg"]
            == "The dataset you are attempting to view has deferred data. You can only use this dataset as input for jobs."
        )

    def test_get_content_as_text(self, history_id):
        contents = textwrap.dedent("""\
        1   2   3   4
        A   B   C   D
        10  20  30  40
        """)
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, wait=True)
        get_content_as_text_response = self._get(f"datasets/{hda1['id']}/get_content_as_text")
        self._assert_status_code_is(get_content_as_text_response, 200)
        self._assert_has_key(get_content_as_text_response.json(), "item_data")
        assert get_content_as_text_response.json().get("item_data") == contents

    def test_get_content_as_text_with_compressed_text_data(self, history_id):
        test_data_resolver = TestDataResolver()
        with open(test_data_resolver.get_filename("1.fasta.gz"), mode="rb") as fh:
            hda1 = self.dataset_populator.new_dataset(history_id, content=fh, ftype="fasta.gz", wait=True)
        get_content_as_text_response = self._get(f"datasets/{hda1['id']}/get_content_as_text")
        self._assert_status_code_is(get_content_as_text_response, 200)
        self._assert_has_key(get_content_as_text_response.json(), "item_data")
        assert ">hg17" in get_content_as_text_response.json().get("item_data")

    def test_anon_get_content_as_text(self, history_id):
        contents = "accessible data"
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, wait=True)
        self.dataset_populator.make_dataset_public(history_id, hda1["id"])
        with self._different_user(anon=True):
            get_content_as_text_response = self._get(f"datasets/{hda1['id']}/get_content_as_text")
            self._assert_status_code_is(get_content_as_text_response, 200)

    def test_anon_private_get_content_as_text(self, history_id):
        contents = "private data"
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, wait=True)
        self.dataset_populator.make_private(history_id=history_id, dataset_id=hda1["id"])
        with self._different_user(anon=True):
            get_content_as_text_response = self._get(f"datasets/{hda1['id']}/get_content_as_text")
            self._assert_status_code_is(get_content_as_text_response, 403)

    def test_dataprovider_chunk(self, history_id):
        contents = textwrap.dedent("""\
        1   2   3   4
        A   B   C   D
        10  20  30  40
        """)
        # test first chunk
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, wait=True)
        kwds = {
            "data_type": "raw_data",
            "provider": "chunk",
            "chunk_index": "0",
            "chunk_size": "5",
        }

        display_response = self._get(f"datasets/{hda1['id']}", kwds)
        self._assert_status_code_is(display_response, 200)
        display = display_response.json()
        self._assert_has_key(display, "data")
        assert display["data"] == ["1   2"]

        # test index
        kwds = {
            "data_type": "raw_data",
            "provider": "chunk",
            "chunk_index": "1",
            "chunk_size": "5",
        }

        display_response = self._get(f"datasets/{hda1['id']}", kwds)
        self._assert_status_code_is(display_response, 200)
        display = display_response.json()
        self._assert_has_key(display, "data")
        assert display["data"] == ["   3 "]

        # test line breaks
        kwds = {
            "data_type": "raw_data",
            "provider": "chunk",
            "chunk_index": "0",
            "chunk_size": "20",
        }

        display_response = self._get(f"datasets/{hda1['id']}", kwds)
        self._assert_status_code_is(display_response, 200)
        display = display_response.json()
        self._assert_has_key(display, "data")
        assert "\nA" in display["data"][0]

    def test_raw_data_tabular_missing_columns_returns_400(self, history_id):
        # Regression for https://github.com/galaxyproject/galaxy/issues/22393 — a tabular
        # dataset queried via data_type=raw_data without a `columns` parameter used to raise
        # a bare TypeError that bubbled up as a 500; it should be a 400 MessageException.
        contents = "1\t2\t3\nA\tB\tC\n"
        hda = self.dataset_populator.new_dataset(history_id, content=contents, wait=True, file_type="tabular")
        response = self._get(f"datasets/{hda['id']}", {"data_type": "raw_data"})
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "columns")

    def test_raw_data_tabular_invalid_column_index_returns_400(self, history_id):
        contents = "1\t2\t3\nA\tB\tC\n"
        hda = self.dataset_populator.new_dataset(history_id, content=contents, wait=True, file_type="tabular")
        response = self._get(
            f"datasets/{hda['id']}",
            {"data_type": "raw_data", "columns": "[99]"},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "column index")

    def test_raw_data_tabular_invalid_columns_json_returns_400(self, history_id):
        contents = "1\t2\t3\nA\tB\tC\n"
        hda = self.dataset_populator.new_dataset(history_id, content=contents, wait=True, file_type="tabular")
        response = self._get(
            f"datasets/{hda['id']}",
            {"data_type": "raw_data", "columns": "not-json"},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "JSON")

    def test_raw_data_no_converter_returns_400(self, history_id):
        # Requesting a provider whose name requires a converter that is not available should
        # return a 400 MessageException, not a bare NoConverterException bubbling up as a 500.
        contents = "1\t2\t3\nA\tB\tC\n"
        hda = self.dataset_populator.new_dataset(history_id, content=contents, wait=True, file_type="tabular")
        response = self._get(
            f"datasets/{hda['id']}",
            {"data_type": "raw_data", "provider": "column_with_stats"},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Conversion")

    def test_raw_data_tabular_numeric_column_stats(self, history_id):
        # columns: even-count ints, uncastable NA among odd-count castables, all NA, non-finite floats
        contents = "2\t2\tNA\tnan\n4\tNA\tNA\t3\n6\t4\tNA\tinf\n12\t9\tNA\t6\n"
        hda = self.dataset_populator.new_dataset(history_id, content=contents, wait=True, file_type="tabular")
        response = self._get(f"datasets/{hda['id']}", {"data_type": "raw_data", "columns": "[0,1,2,3]"})
        self._assert_status_code_is(response, 200)
        even, uncastable, all_na, non_finite = response.json()["meta"]

        assert even["count"] == 4
        assert even["min"] == 2
        assert even["max"] == 12
        assert even["mean"] == 6
        assert even["median"] == 5

        assert uncastable["count"] == 4
        assert uncastable["mean"] == 5
        assert uncastable["median"] == 4

        assert all_na["count"] == 4
        assert all_na["min"] is None
        assert "mean" not in all_na
        assert "median" not in all_na

        assert non_finite["count"] == 4
        assert non_finite["min"] == 3
        assert non_finite["max"] == 6
        assert non_finite["mean"] == 4.5
        assert non_finite["median"] == 4.5

    def test_bam_chunking_through_display_endpoint(self, history_id):
        # This endpoint does not use data providers and instead overrides display_data
        # in the bam datatype. This is the endpoint is very close to the legacy non-API
        # controller endpoint used by the UI to produce these chunks.
        bam_dataset = self.dataset_populator.new_bam_dataset(history_id, self.test_data_resolver)
        bam_id = bam_dataset["id"]

        chunk_1 = self._display_chunk(bam_id, 0, 1)
        self._assert_has_keys(chunk_1, "offset", "ck_data")

        offset = chunk_1["offset"]

        chunk_2 = self._display_chunk(bam_id, offset, 1)
        assert chunk_2["offset"] > offset
        # chunk_1 just contains all the headers so this check wouldn't work.
        assert len(chunk_2["ck_data"].split("\n")) == 1

        double_chunk = self._display_chunk(bam_id, offset, 2)
        assert len(double_chunk["ck_data"].split("\n")) == 2

    def _display_chunk(self, dataset_id: str, offset: int, ck_size: int):
        return self.dataset_populator.display_chunk(dataset_id, offset, ck_size)

    def test_tabular_chunking_through_display_endpoint(self, history_id):
        contents = textwrap.dedent("""\
        1   2   3   4
        A   B   C   D
        10  20  30  40
        """)
        # test first chunk
        hda1 = self.dataset_populator.new_dataset(history_id, content=contents, wait=True, file_type="tabular")
        dataset_id = hda1["id"]
        chunk_1 = self._display_chunk(dataset_id, 0, 1)
        self._assert_has_keys(chunk_1, "offset", "ck_data")

        assert chunk_1["ck_data"] == "1   2   3   4"
        assert chunk_1["offset"] == 14

        chunk_2 = self._display_chunk(dataset_id, 14, 1)
        assert chunk_2["ck_data"] == "A   B   C   D"
        assert chunk_2["offset"] == 28

        chunk_3 = self._display_chunk(dataset_id, 28, 1)
        assert chunk_3["ck_data"] == "10  20  30  40"

    def test_connectivity_table_chunking_through_display_endpoint(self, history_id):
        ct_dataset = self.dataset_populator.new_dataset(
            history_id, content=open(self.test_data_resolver.get_filename("1.ct"), "rb"), file_type="ct", wait=True
        )
        dataset_id = ct_dataset["id"]
        chunk_1 = self._display_chunk(dataset_id, 0, 1)
        self._assert_has_keys(chunk_1, "offset", "ck_data")

        assert chunk_1["ck_data"] == "363	tmRNA"
        assert chunk_1["offset"] == 10, chunk_1

        chunk_2 = self._display_chunk(dataset_id, 10, 1)
        assert chunk_2["ck_data"] == "1	G	0	2	359	1"

    def test_head(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id, wait=True)
        display_response = self._head(f"histories/{history_id}/contents/{hda1['id']}/display", {"raw": "True"})
        self._assert_status_code_is(display_response, 200)
        assert display_response.text == ""
        display_response = self._head(
            f"histories/{history_id}/contents/{hda1['id']}{hda1['id']}/display", {"raw": "True"}
        )
        self._assert_status_code_is(display_response, 400)

    def test_byte_range_support(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id, wait=True)
        head_response = self._head(f"histories/{history_id}/contents/{hda1['id']}/display", {"raw": "True"})
        self._assert_status_code_is(head_response, 200)
        assert head_response.headers["content-length"] == "12"
        assert head_response.text == ""
        assert head_response.headers["accept-ranges"] == "bytes"
        valid_headers = {"range": "bytes=0-0"}
        display_response = self._get(
            f"histories/{history_id}/contents/{hda1['id']}/display", {"raw": "True"}, headers=valid_headers
        )
        self._assert_status_code_is(display_response, 206)
        assert len(display_response.text) == 1
        assert display_response.headers["content-length"] == "1"
        assert display_response.headers["content-range"] == "bytes 0-0/12"
        invalid_headers = {"range": "bytes=-1-1"}
        display_response = self._get(
            f"histories/{history_id}/contents/{hda1['id']}/display", {"raw": "True"}, headers=invalid_headers
        )
        self._assert_status_code_is(display_response, 416)

    def test_tag_change(self, history_id):
        hda_id = self.dataset_populator.new_dataset(history_id)["id"]
        payload = {
            "item_id": hda_id,
            "item_class": "HistoryDatasetAssociation",
            "item_tags": ["cool:tag_a", "cool:tag_b", "tag_c", "name:tag_d", "#tag_e"],
        }

        put_response = self._put("tags", data=payload, json=True)
        self._assert_status_code_is_ok(put_response)
        updated_hda = self._get(f"histories/{history_id}/contents/{hda_id}").json()
        assert "cool:tag_a" in updated_hda["tags"]
        assert "cool:tag_b" in updated_hda["tags"]
        assert "tag_c" in updated_hda["tags"]
        assert "name:tag_d" in updated_hda["tags"]
        assert "name:tag_e" in updated_hda["tags"]

    def test_anon_tag_permissions(self):
        with self._different_user(anon=True):
            history_id = self._get_current_history_id()
            hda_id = self.dataset_populator.new_dataset(history_id, content="abc", wait=True)["id"]
            payload = {
                "item_id": hda_id,
                "item_class": "HistoryDatasetAssociation",
                "item_tags": ["cool:tag_a", "cool:tag_b", "tag_c", "name:tag_d", "#tag_e"],
            }
            put_response = self._put("tags", data=payload, json=True)
            updated_hda = self._get(f"histories/{history_id}/contents/{hda_id}").json()
            assert len(updated_hda["tags"]) == 5
            # ensure we can remove these tags again
            payload = {
                "item_id": hda_id,
                "item_class": "HistoryDatasetAssociation",
                "item_tags": [],
            }
            put_response = self._put("tags", data=payload, json=True)
            put_response.raise_for_status()
            updated_hda = self._get(f"histories/{history_id}/contents/{hda_id}").json()
            assert len(updated_hda["tags"]) == 0
        with self._different_user(anon=True):
            # another anon user can't modify tags
            payload = {
                "item_id": hda_id,
                "item_class": "HistoryDatasetAssociation",
                "item_tags": ["cool:tag_a", "cool:tag_b", "tag_c", "name:tag_d", "#tag_e"],
            }
            put_response = self._put("tags", data=payload, json=True)
            updated_hda = self._get(f"histories/{history_id}/contents/{hda_id}").json()
            assert len(updated_hda["tags"]) == 0

    @skip_without_tool("cat_data_and_sleep")
    def test_update_datatype(self, history_id):
        hda_id = self.dataset_populator.new_dataset(history_id)["id"]
        original_hda = self._get(f"histories/{history_id}/contents/{hda_id}").json()
        assert original_hda["extension"] == "txt"
        assert original_hda["data_type"] == "galaxy.datatypes.data.Text"

        inputs = {
            "input1": {"src": "hda", "id": hda_id},
            "sleep_time": 10,
        }
        run_response = self.dataset_populator.run_tool_raw(
            "cat_data_and_sleep",
            inputs,
            history_id,
        )
        queued_id = run_response.json()["outputs"][0]["id"]
        copy_payload = {"content": queued_id, "source": "hda", "type": "dataset"}
        copied_id = self._post(f"histories/{history_id}/contents", data=copy_payload, json=True).json()["id"]

        update_while_incomplete_response = self._put(  # try updating datatype while used as output of a running job
            f"histories/{history_id}/contents/{queued_id}", data={"datatype": "tabular"}, json=True
        )
        self._assert_status_code_is(update_while_incomplete_response, 400)
        update_copy_while_incomplete_response = self._put(  # the copy shares the file the job is writing
            f"histories/{history_id}/contents/{copied_id}", data={"datatype": "tabular"}, json=True
        )
        self._assert_status_code_is(update_copy_while_incomplete_response, 400)

        self.dataset_populator.wait_for_history_jobs(history_id)  # now wait for upload to complete

        successful_updated_hda_response = self._put(
            f"histories/{history_id}/contents/{hda_id}", data={"datatype": "tabular"}, json=True
        ).json()
        assert successful_updated_hda_response["extension"] == "tabular"
        assert successful_updated_hda_response["data_type"] == "galaxy.datatypes.tabular.Tabular"

        invalidly_updated_hda_response = self._put(  # try updating with invalid datatype
            f"histories/{history_id}/contents/{hda_id}", data={"datatype": "invalid"}, json=True
        )
        self._assert_status_code_is(invalidly_updated_hda_response, 400)

    def test_update_metadata(self, history_id):
        hda_id = self.dataset_populator.new_dataset(history_id, wait=True)["id"]
        original_hda = self._get(f"histories/{history_id}/contents/{hda_id}").json()
        assert original_hda["metadata_dbkey"] == "?"

        updated_response = self._put(
            f"histories/{history_id}/contents/{hda_id}", data={"metadata": {"dbkey": "hg38"}}, json=True
        )
        self._assert_status_code_is(updated_response, 200)
        updated_hda = updated_response.json()
        assert updated_hda["metadata_dbkey"] == "hg38"

        # readonly metadata keys should be silently ignored
        readonly_response = self._put(
            f"histories/{history_id}/contents/{hda_id}", data={"metadata": {"data_lines": 999}}, json=True
        )
        self._assert_status_code_is(readonly_response, 200)
        assert readonly_response.json().get("metadata_data_lines") != 999

        # unknown metadata keys should be silently ignored
        unknown_response = self._put(
            f"histories/{history_id}/contents/{hda_id}", data={"metadata": {"nonexistent_key": "value"}}, json=True
        )
        self._assert_status_code_is(unknown_response, 200)
        assert "metadata_nonexistent_key" not in unknown_response.json()

    @skip_without_tool("cat_data_and_sleep")
    def test_delete_cancels_job(self, history_id):
        self._run_cancel_job(history_id, use_query_params=False)

    @skip_without_tool("cat_data_and_sleep")
    def test_delete_cancels_job_with_query_params(self, history_id):
        self._run_cancel_job(history_id, use_query_params=True)

    def _run_cancel_job(self, history_id: str, use_query_params: bool = False):
        hda_id = self.dataset_populator.new_dataset(history_id)["id"]
        inputs = {
            "input1": {"src": "hda", "id": hda_id},
            "sleep_time": 10,
        }
        run_response = self.dataset_populator.run_tool_raw(
            "cat_data_and_sleep",
            inputs,
            history_id,
        ).json()
        output_hda_id = run_response["outputs"][0]["id"]
        job_id = run_response["jobs"][0]["id"]

        job_details = self.dataset_populator.get_job_details(job_id).json()
        assert job_details["state"] in ("new", "queued", "running"), job_details

        # Use stop_job to cancel the creating job
        delete_response = self.dataset_populator.delete_dataset(
            history_id, output_hda_id, stop_job=True, use_query_params=use_query_params
        )
        self._assert_status_code_is_ok(delete_response)
        deleted_hda = self.dataset_populator.get_history_dataset_details(history_id, content_id=output_hda_id)
        assert deleted_hda["deleted"], deleted_hda

        # The job should be cancelled
        deleted_job_details = self.dataset_populator.get_job_details(job_id).json()
        assert deleted_job_details["state"] in ("deleting", "deleted"), deleted_job_details

    def test_purge_does_not_reset_file_size(self):
        with self.dataset_populator.test_history() as history_id:
            dataset = self.dataset_populator.new_dataset(history_id=history_id, content="ABC", wait=True)
            assert dataset["file_size"]
            self.dataset_populator.delete_dataset(
                history_id=history_id, content_id=dataset["id"], purge=True, wait_for_purge=True
            )
            purged_dataset = self.dataset_populator.get_history_dataset_details(
                history_id=history_id, content_id=dataset["id"]
            )
            assert purged_dataset["purged"]
            assert dataset["file_size"] == purged_dataset["file_size"]

    def test_delete_batch(self):
        num_datasets = 4
        dataset_map: dict[int, str] = {}
        history_id = self.dataset_populator.new_history()
        for index in range(num_datasets):
            hda = self.dataset_populator.new_dataset(history_id)
            dataset_map[index] = hda["id"]

        self.dataset_populator.wait_for_history(history_id)

        expected_deleted_source_ids = [
            {"id": dataset_map[1], "src": "hda"},
            {"id": dataset_map[2], "src": "hda"},
        ]
        delete_payload = {"datasets": expected_deleted_source_ids}
        deleted_result = self._delete_batch_with_payload(delete_payload)

        assert deleted_result["success_count"] == len(expected_deleted_source_ids)
        for deleted_source_id in expected_deleted_source_ids:
            dataset = self._get(f"histories/{history_id}/contents/{deleted_source_id['id']}").json()
            assert dataset["deleted"] is True

        expected_purged_source_ids = [
            {"id": dataset_map[0], "src": "hda"},
            {"id": dataset_map[2], "src": "hda"},
        ]
        purge_payload = {"purge": True, "datasets": expected_purged_source_ids}
        deleted_result = self._delete_batch_with_payload(purge_payload)

        assert deleted_result["success_count"] == len(expected_purged_source_ids)

        for purged_source_id in expected_purged_source_ids:
            self.dataset_populator.wait_for_purge(history_id, purged_source_id["id"])

    @requires_new_library
    def test_delete_batch_lddas(self):
        # Create a library dataset
        ld = self.library_populator.new_library_dataset("lda_test_library")
        ldda_id = ld["ldda_id"]

        # Delete the library dataset using the delete_batch endpoint
        delete_payload = {"datasets": [{"id": ldda_id, "src": "ldda"}]}
        deleted_result = self._delete_batch_with_payload(delete_payload)
        assert deleted_result["success_count"] == 1

        # Ensure the library dataset is deleted
        library_dataset = self.library_populator.show_ldda(ldda_id=ldda_id)
        assert library_dataset["deleted"] is True

    def test_delete_batch_error(self):
        num_datasets = 4
        dataset_map: dict[int, str] = {}

        with self._different_user_history() as history_id:
            for index in range(num_datasets):
                hda = self.dataset_populator.new_dataset(history_id)
                dataset_map[index] = hda["id"]

            # Trying to delete datasets of wrong type will error
            expected_errored_source_ids = [
                {"id": dataset_map[0], "src": "ldda"},
                {"id": dataset_map[3], "src": "ldda"},
            ]
            delete_payload = {"datasets": expected_errored_source_ids}
            deleted_result = self._delete_batch_with_payload(delete_payload)

            assert deleted_result["success_count"] == 0
            assert len(deleted_result["errors"]) == len(expected_errored_source_ids)

        # Trying to delete datasets that we don't own will error
        expected_errored_source_ids = [
            {"id": dataset_map[1], "src": "hda"},
            {"id": dataset_map[2], "src": "hda"},
        ]
        delete_payload = {"datasets": expected_errored_source_ids}
        deleted_result = self._delete_batch_with_payload(delete_payload)

        assert deleted_result["success_count"] == 0
        assert len(deleted_result["errors"]) == len(expected_errored_source_ids)
        for error in deleted_result["errors"]:
            self._assert_has_keys(error, "dataset", "error_message")
            self._assert_has_keys(error["dataset"], "id", "src")

    def _delete_batch_with_payload(self, payload):
        delete_response = self._delete("datasets", data=payload, json=True)
        self._assert_status_code_is_ok(delete_response)
        deleted_result = delete_response.json()
        return deleted_result

    @skip_without_datatype("velvet")
    def test_composite_datatype_download(self, history_id):
        output = self.dataset_populator.fetch_hda(history_id, COMPOSITE_DATA_FETCH_REQUEST_1, wait=True)
        response = self._get(f"histories/{history_id}/contents/{output['id']}/display?to_ext=zip")
        self._assert_status_code_is(response, 200)
        archive = zipfile.ZipFile(BytesIO(response.content))
        namelist = archive.namelist()
        assert len(namelist) == 4, f"Expected 3 elements in [{namelist}]"

    def test_compute_md5_on_primary_dataset(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.compute_hash(hda["id"])
        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=hda)
        self.assert_hash_value(hda_details, "940cbe15c94d7e339dc15550f6bdcf4d", "MD5")

    def test_compute_hash_defaults_to_configured_hash_function(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.compute_hash(hda["id"], hash_function=None)
        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=hda)
        self.assert_hash_value(
            hda_details, "a17dcdfd36f47303a4824f1309d43ac14d7491ab3b8abb28782ac8e8d3b680ea", "SHA-256"
        )

    def test_compute_hash_refuses_reserved_extra_files_path(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        response = self._put(f"datasets/{hda['id']}/hash", {"extra_files_path": DatasetHash.FINAL}, json=True)
        self._assert_status_code_is(response, 400)

    def test_compute_final_hash_on_primary_dataset(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        # Not the configured hash_function, which the upload job may still be computing concurrently.
        self.dataset_populator.compute_hash(hda["id"], hash_function="SHA-512", final=True)
        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=hda)
        self.assert_hash_value(
            hda_details,
            "04f0df590d7614f12a1e5a8943b71afb99ed499aa23f3a54650d9f3dfa73bacd35b901c8ef3159888ea6154cfcb20f88820285dd9a1e761622fdf29eb8dc1057",
            "SHA-512",
            extra_files_path=DatasetHash.FINAL,
        )

    def test_compute_final_hash_defaults_to_configured_hash_function(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.compute_hash(hda["id"], hash_function=None, final=True)
        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=hda)
        self.assert_hash_value(
            hda_details,
            "a17dcdfd36f47303a4824f1309d43ac14d7491ab3b8abb28782ac8e8d3b680ea",
            "SHA-256",
            extra_files_path=DatasetHash.FINAL,
        )

    def test_compute_final_hash_refuses_non_collision_resistant_hash_function(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        response = self._put(f"datasets/{hda['id']}/hash", {"final": True, "hash_function": "MD5"}, json=True)
        self._assert_status_code_is(response, 400)

    def test_compute_final_hash_refuses_composite_dataset(self, history_id):
        output = self.dataset_populator.fetch_hda(history_id, COMPOSITE_DATA_FETCH_REQUEST_1, wait=True)
        response = self._put(f"datasets/{output['id']}/hash", {"final": True}, json=True)
        self._assert_status_code_is(response, 400)

    def test_compute_hash_refuses_final_with_extra_files_path(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        response = self._put(f"datasets/{hda['id']}/hash", {"final": True, "extra_files_path": "Roadmaps"}, json=True)
        self._assert_status_code_is(response, 400)

    def test_compute_sha1_on_composite_dataset(self, history_id):
        output = self.dataset_populator.fetch_hda(history_id, COMPOSITE_DATA_FETCH_REQUEST_1, wait=True)
        self.dataset_populator.compute_hash(output["id"], hash_function="SHA-256", extra_files_path="Roadmaps")
        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=output)
        self.assert_hash_value(
            hda_details,
            "3cbd311889963528954fe03b28b68a09685ea7a75660bd2268d5b44cafbe0d22",
            "SHA-256",
            extra_files_path="Roadmaps",
        )

    def test_duplicated_hash_requests_on_primary(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.compute_hash(hda["id"])
        self.dataset_populator.compute_hash(hda["id"])
        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=hda)
        self.assert_hash_value(hda_details, "940cbe15c94d7e339dc15550f6bdcf4d", "MD5")

    def test_duplicated_hash_requests_on_extra_files(self, history_id):
        output = self.dataset_populator.fetch_hda(history_id, COMPOSITE_DATA_FETCH_REQUEST_1, wait=True)
        # 4 unique requests, but make them twice...
        for _ in range(2):
            self.dataset_populator.compute_hash(output["id"], hash_function="SHA-256", extra_files_path="Roadmaps")
            self.dataset_populator.compute_hash(output["id"], hash_function="SHA-1", extra_files_path="Roadmaps")
            self.dataset_populator.compute_hash(output["id"], hash_function="MD5", extra_files_path="Roadmaps")
            self.dataset_populator.compute_hash(output["id"], hash_function="SHA-256", extra_files_path="Sequences")

        hda_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=output)
        self.assert_hash_value(hda_details, "ce0c0ef1073317ff96c896c249b002dc", "MD5", extra_files_path="Roadmaps")
        self.assert_hash_value(
            hda_details, "fe2e06cdd03922a1ddf3fe6c7e0d299c8044fc8e", "SHA-1", extra_files_path="Roadmaps"
        )
        self.assert_hash_value(
            hda_details,
            "3cbd311889963528954fe03b28b68a09685ea7a75660bd2268d5b44cafbe0d22",
            "SHA-256",
            extra_files_path="Roadmaps",
        )
        self.assert_hash_value(
            hda_details,
            "4688dca47fe3214516c35acd284a79d97bd6df2bc1c55981b556d995495b91b6",
            "SHA-256",
            extra_files_path="Sequences",
        )

    def assert_hash_value(self, dataset_details, expected_hash_value, hash_function, extra_files_path=None):
        assert "hashes" in dataset_details, str(dataset_details.keys())
        hashes = dataset_details["hashes"]
        matching_hashes = [
            h for h in hashes if h["extra_files_path"] == extra_files_path and h["hash_function"] == hash_function
        ]
        assert len(matching_hashes) == 1
        hash_value = matching_hashes[0]["hash_value"]
        assert expected_hash_value == hash_value

    def test_storage_show(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        storage_info_dict = self.dataset_populator.dataset_storage_info(hda["id"])
        assert_has_keys(storage_info_dict, "object_store_id", "name", "description")

    def test_storage_show_on_discarded(self, history_id):
        as_list = self.dataset_populator.create_contents_from_store(
            history_id,
            store_dict=one_hda_model_store_dict(),
        )
        assert len(as_list) == 1
        hda_id = as_list[0]["id"]
        storage_info_dict = self.dataset_populator.dataset_storage_info(hda_id)
        assert_has_keys(storage_info_dict, "object_store_id", "name", "description", "sources", "hashes")

        assert storage_info_dict["object_store_id"] is None
        sources = storage_info_dict["sources"]
        assert len(sources) == 1
        assert sources[0]["source_uri"] == TEST_SOURCE_URI

    def test_storage_show_on_deferred(self, history_id):
        as_list = self.dataset_populator.create_contents_from_store(
            history_id,
            store_dict=deferred_hda_model_store_dict(),
        )
        assert len(as_list) == 1
        hda_id = as_list[0]["id"]
        storage_info_dict = self.dataset_populator.dataset_storage_info(hda_id)
        assert_has_keys(storage_info_dict, "object_store_id", "name", "description", "sources", "hashes")

        assert storage_info_dict["object_store_id"] is None
        sources = storage_info_dict["sources"]
        assert len(sources) == 1
        assert sources[0]["source_uri"] == TEST_SOURCE_URI

    def test_display_application_link(self, history_id, test_http_server):
        url = test_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bam",
            file_path="test-data/1.bam",
        )
        item = {
            "src": "url",
            "url": url,
            "ext": "bam",
        }
        output = self.dataset_populator.fetch_hda(history_id, item)
        dataset_details = self.dataset_populator.get_history_dataset_details(history_id, dataset=output, assert_ok=True)
        assert "display_application/" in dataset_details["display_apps"][0]["links"][0]["href"]

    def test_cannot_update_datatype_on_immutable_history(self, history_id):
        hda_id = self.dataset_populator.new_dataset(history_id)["id"]
        self.dataset_populator.wait_for_history_jobs(history_id)

        # once we purge the history, it becomes immutable
        self.dataset_populator.purge_history(history_id)

        # now we can't update the datatype
        response = self._put(f"histories/{history_id}/contents/{hda_id}", data={"datatype": "tabular"}, json=True)
        self._assert_status_code_is(response, 403)
        assert response.json()["err_msg"] == "History is immutable"

    def test_download_non_english_characters(self, history_id):
        name = "دیتاست"
        hda = self.dataset_populator.new_dataset(history_id=history_id, name=name, content="data", wait=True)
        response = self._get(f"histories/{history_id}/contents/{hda['id']}/display?to_ext=json")
        self._assert_status_code_is(response, 200)
        assert quote(name, safe="") in response.headers["Content-Disposition"]

    @skip_without_tool("markdown_report_from_script")
    def test_report_for_tool_markdown_dataset(self, history_id):
        run_response = self.dataset_populator.run_tool(
            "markdown_report_from_script", inputs={"title": "foobar"}, history_id=history_id
        )
        self.dataset_populator.wait_for_job(run_response["jobs"][0]["id"], assert_ok=True)
        report_dataset = next(o for o in run_response["outputs"] if o["output_name"] == "output_report")
        response = self._get(f"datasets/{report_dataset['id']}/report")
        self._assert_status_code_is(response, 200)
        report = response.json()
        assert report["generate_version"]
        assert report["generate_time"]
        content = report["content"]
        assert "# Dynamically Generated Report" in content
        # the endpoint returns the embed-expanded markdown, so inline directives are resolved
        assert "${galaxy generate_galaxy_version()}" not in content
        assert f"Generated by Galaxy {report['generate_version']}." in content

    def test_report_for_tool_markdown_dataset_with_unknown_output_label(self, history_id):
        content = "# Report\n\n```galaxy\nhistory_dataset_peek(output=no_such_output)\n```\n"
        hda = self.dataset_populator.new_dataset(history_id, content=content, file_type="tool_markdown", wait=True)
        response = self._get(f"datasets/{hda['id']}/report")
        self._assert_status_code_is(response, 400)
        assert "no_such_output" in response.json()["err_msg"]

    def test_report_for_tool_markdown_dataset_with_unknown_input_label(self, history_id):
        content = "# Report\n\n```galaxy\nhistory_dataset_peek(input=no_such_input)\n```\n"
        hda = self.dataset_populator.new_dataset(history_id, content=content, file_type="tool_markdown", wait=True)
        response = self._get(f"datasets/{hda['id']}/report")
        self._assert_status_code_is(response, 400)
        assert "no_such_input" in response.json()["err_msg"]

    def test_copy_dataset_from_history_with_copied_from_fields(self, history_id):
        original_hda = self.dataset_populator.new_dataset(history_id, content="original data", wait=True)
        self._assert_copied_from_fields(history_id, original_hda["id"], None, None, None)

        copy_payload = {"content": original_hda["id"], "source": "hda", "type": "dataset"}
        copied_hda_id = self._post(f"histories/{history_id}/contents", data=copy_payload, json=True).json()["id"]
        self._assert_copied_from_fields(history_id, copied_hda_id, original_hda["id"], None, None)

    @requires_new_library
    def test_copy_dataset_from_library_with_copied_from_fields(self, history_id):
        library_dataset = self.library_populator.new_library_dataset("test_library_dataset")
        copy_payload = {"content": library_dataset["id"], "source": "library", "type": "dataset"}
        copied_hda_id = self._post(f"histories/{history_id}/contents", data=copy_payload, json=True).json()["id"]
        self._assert_copied_from_fields(
            history_id, copied_hda_id, None, library_dataset["ldda_id"], library_dataset["ldda_id"]
        )

    def _assert_copied_from_fields(
        self, history_id, hda_id, expected_history_id, expected_ldda_id, expected_library_id
    ):
        keys = "copied_from_history_dataset_association_id,copied_from_ldda_id,copied_from_library_dataset_dataset_association_id"
        for url in [
            f"datasets/{hda_id}?keys={keys}",
            f"histories/{history_id}/contents/datasets/{hda_id}?keys={keys}",
        ]:
            data = self._get(url).json()
            assert data["copied_from_history_dataset_association_id"] == expected_history_id
            assert data["copied_from_ldda_id"] == expected_ldda_id
            assert data["copied_from_library_dataset_dataset_association_id"] == expected_library_id
