import os
import random
from unittest import SkipTest
from urllib.parse import (
    parse_qs,
    urlparse,
)

from galaxy.util import UNKNOWN
from galaxy_test.base.decorators import requires_admin
from galaxy_test.base.populators import DatasetPopulator
from ._framework import ApiTestCase


class TestDisplayApplicationsApi(ApiTestCase):
    def test_index(self):
        response = self._get("display_applications")
        self._assert_status_code_is(response, 200)
        as_list = response.json()
        assert isinstance(as_list, list)
        assert len(as_list) > 0
        for display_app in as_list:
            self._assert_has_keys(display_app, "id", "name", "version", "filename_", "links")

    @requires_admin
    def test_reload_as_admin(self):
        response = self._post("display_applications/reload", admin=True)
        self._assert_status_code_is(response, 200)

    @requires_admin
    def test_reload_with_some_ids(self):
        response = self._get("display_applications")
        self._assert_status_code_is(response, 200)
        display_apps = response.json()
        all_ids = [display_app["id"] for display_app in display_apps]
        input_ids = self._get_half_random_items(all_ids)
        payload = {"ids": input_ids}
        response = self._post("display_applications/reload", payload, admin=True, json=True)
        self._assert_status_code_is(response, 200)
        reloaded = response.json()["reloaded"]
        assert len(reloaded) == len(input_ids)
        assert all(elem in reloaded for elem in input_ids)

    @requires_admin
    def test_reload_unknown_returns_as_failed(self):
        unknown_id = UNKNOWN
        payload = {"ids": [unknown_id]}
        response = self._post("display_applications/reload", payload, admin=True, json=True)
        self._assert_status_code_is(response, 200)
        reloaded = response.json()["reloaded"]
        failed = response.json()["failed"]
        assert len(reloaded) == 0
        assert len(failed) == 1
        assert unknown_id in failed

    def test_reload_as_non_admin_returns_403(self):
        response = self._post("display_applications/reload")
        self._assert_status_code_is(response, 403)

    def _get_half_random_items(self, collection: list[str]) -> list[str]:
        half_num_items = int(len(collection) / 2)
        rval = random.sample(collection, half_num_items)
        return rval


class TestDisplayApplicationDatasetAccess(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def _display_application_url(self, dataset_id: str, app_link: str) -> str:
        instance_url = self.galaxy_interactor.api_url.split("/api")[0]
        return f"{instance_url}/display_application/{dataset_id}/{app_link}"

    def test_app_not_attached_to_datatype_is_not_found(self, history_id):
        dataset = self.dataset_populator.new_dataset(history_id, content="abc", file_type="txt", wait=True)
        url = self._display_application_url(dataset["id"], "ucsc_trackhub/main")
        response = self._get(url, allow_redirects=False)
        self._assert_status_code_is(response, 404)

    @requires_admin
    def test_files_outside_extra_files_directory_are_not_served(self, history_id):
        if os.environ.get("GALAXY_TEST_EXTERNAL"):
            raise SkipTest("Needs to write the dataset's extra files on the server's filesystem")
        trackhub = {"src": "composite", "ext": "trackhub", "composite": {"items": []}}
        hub = self.dataset_populator.fetch_hda(history_id, trackhub, wait=True)
        hub_file = self._get(f"datasets/{hub['id']}", admin=True).json()["file_name"]
        hub_dir = os.path.join(f"{os.path.splitext(hub_file)[0]}_files", "myHub")
        os.makedirs(hub_dir)
        with open(os.path.join(hub_dir, "hub.txt"), "w") as f:
            f.write("hub inside extra files")
        with open(hub_file) as f:
            primary_content = f.read()
        hub_param_url = self._hub_param_url(hub["id"])

        response = self._get(f"{hub_param_url}/myHub/hub.txt", allow_redirects=False)
        self._assert_status_code_is(response, 200)
        assert response.text == "hub inside extra files"

        # Encoded so the client doesn't collapse the segment before it reaches Galaxy.
        outside = f"{hub_param_url}/%2E%2E/{os.path.basename(hub_file)}"
        response = self._get(outside, allow_redirects=False)
        self._assert_status_code_is(response, 404)
        assert primary_content not in response.text

    def _hub_param_url(self, dataset_id: str) -> str:
        # The app's main link redirects to UCSC with the URL Galaxy serves the hub from.
        response = self._get(self._display_application_url(dataset_id, "ucsc_trackhub/main"), allow_redirects=False)
        self._assert_status_code_is(response, 302)
        hub_url = parse_qs(urlparse(response.headers["location"]).query)["hubUrl"][0]
        assert hub_url.endswith("/myHub/hub.txt")
        return hub_url[: -len("/myHub/hub.txt")]


class TestDisplayAs(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def _display_as(self, **params):
        instance_url = self.galaxy_interactor.api_url.split("/api")[0]
        return self._get(f"{instance_url}/display_as", data=params, anon=True)

    def _new_dataset_id(self, history_id: str, content: str, file_type: str) -> int:
        dataset = self.dataset_populator.new_dataset(history_id, content=content, file_type=file_type, wait=True)
        # display_as takes the unencoded dataset id
        return self._get(f"configuration/decode/{dataset['id']}", admin=True).json()["decoded_id"]

    @requires_admin
    def test_supported_display_type_serves_dataset(self, history_id):
        bed = "chr1\t1\t100\n"
        dataset_id = self._new_dataset_id(history_id, bed, "bed")
        response = self._display_as(id=dataset_id, display_app="ucsc", authz_method="display_at")
        self._assert_status_code_is(response, 200)
        assert response.text == bed

    @requires_admin
    def test_unsupported_display_type_is_plain_text_error(self, history_id):
        dataset_id = self._new_dataset_id(history_id, "<html><body>report</body></html>", "html")
        response = self._display_as(id=dataset_id, display_app="<b>unsupported</b>")
        self._assert_status_code_is(response, 400)
        assert response.headers["content-type"].startswith("text/plain")
        assert "is not implemented for this datatype (html)" in response.text

    @requires_admin
    def test_access_denied_is_plain_text_error(self, history_id):
        dataset_id = self._new_dataset_id(history_id, "chr1\t1\t100\n", "bed")
        response = self._display_as(id=dataset_id, display_app="ucsc", authz_method="unknown")
        self._assert_status_code_is(response, 403)
        assert response.headers["content-type"].startswith("text/plain")

    def test_unknown_dataset_is_plain_text_error(self):
        response = self._display_as(id=2147483647, display_app="ucsc")
        self._assert_status_code_is(response, 400)
        assert response.headers["content-type"].startswith("text/plain")
        assert "No data with id" in response.text
