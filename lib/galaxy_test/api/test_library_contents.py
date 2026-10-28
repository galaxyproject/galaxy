from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    LibraryPopulator,
)
from ._framework import ApiTestCase


class TestLibraryContentsApi(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)
        self.library_populator = LibraryPopulator(self.galaxy_interactor)

        self.library = self.library_populator.new_private_library("TestLibrary")
        self.history = self.dataset_populator.new_history()

    def test_create_folder(self):
        folder_list = self._create_library_content(type="folder")
        assert isinstance(folder_list, list), "Expected response to be a list"
        for folder in folder_list:
            self._assert_has_keys(folder, "id", "name")

    def test_create_file_from_hda(self):
        file_item = self._create_library_content(type="from_hda")
        self._assert_has_keys(file_item, "id", "name")

    def test_create_file_from_hdca(self):
        files = self._create_library_content(type="from_hdca")
        assert isinstance(files, list), "Response should be a list of files"
        for file_item in files:
            self._assert_has_keys(file_item, "id", "name")

    def test_create_invalid(self):
        library_id = self.library["id"]
        folder_id = self.library["root_folder_id"]

        payload = {"folder_id": folder_id, "create_type": "invalid_type"}
        response = self._post(f"/api/libraries/{library_id}/contents", data=payload, json=True)
        self._assert_status_code_is(response, 400)

    def test_index(self):
        library_id = self.library["id"]
        response = self._get(f"/api/libraries/{library_id}/contents")
        self._assert_status_code_is(response, 200)

        contents = response.json()
        assert isinstance(contents, list), "Expected response to be a list"

        for item in contents:
            self._assert_has_keys(item, "id", "name", "type", "url")

    def test_get_library_contents_invalid_id(self):
        invalid_library_id = "invalid_id"
        response = self._get(f"/api/libraries/{invalid_library_id}/contents")
        self._assert_status_code_is(response, 400)

    def test_get_library_folder(self):
        library_id = self.library["id"]
        folder_id = self._create_library_content(type="folder")[0]["id"]
        response = self._get(f"/api/libraries/{library_id}/contents/{folder_id}")
        self._assert_status_code_is(response, 200)

        folder_info = response.json()
        self._assert_has_keys(
            folder_info,
            "model_class",
            "id",
            "parent_id",
            "name",
            "description",
            "item_count",
            "genome_build",
            "update_time",
            "deleted",
            "library_path",
            "parent_library_id",
        )

    def test_get_library_file_from_hda(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hda")["id"]
        response = self._get(f"/api/libraries/{library_id}/contents/{file_id}")
        self._assert_status_code_is(response, 200)

        file_info = response.json()
        self._assert_has_keys(
            file_info,
            "id",
            "ldda_id",
            "parent_library_id",
            "folder_id",
            "model_class",
            "state",
            "name",
            "file_name",
            "created_from_basename",
            "uploaded_by",
            "message",
            "date_uploaded",
            "update_time",
            "file_size",
            "file_ext",
            "data_type",
            "genome_build",
            "misc_info",
            "misc_blurb",
            "peek",
            "uuid",
            "metadata_dbkey",
            "metadata_data_lines",
            "tags",
        )

    def test_get_library_file_from_hdca(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hdca")[0]["id"]
        response = self._get(f"/api/libraries/{library_id}/contents/{file_id}")
        self._assert_status_code_is(response, 200)

        file_info = response.json()
        self._assert_has_keys(
            file_info,
            "id",
            "ldda_id",
            "parent_library_id",
            "folder_id",
            "model_class",
            "state",
            "name",
            "file_name",
            "created_from_basename",
            "uploaded_by",
            "message",
            "date_uploaded",
            "update_time",
            "file_size",
            "file_ext",
            "data_type",
            "genome_build",
            "misc_info",
            "misc_blurb",
            "peek",
            "uuid",
            "metadata_dbkey",
            "metadata_data_lines",
            "tags",
        )

    def test_get_invalid_library_item(self):
        library_id = self.library["id"]
        invalid_item_id = "invalid_id"
        response = self._get(f"/api/libraries/{library_id}/contents/{invalid_item_id}")
        self._assert_status_code_is(response, 400)

    def test_delete_library_item_from_hda(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hda")["id"]
        ldda_id = self.library_populator.show_ld(library_id, file_id)["ldda_id"]

        response = self._delete(f"/api/libraries/{library_id}/contents/{file_id}")
        self._assert_status_code_is(response, 200)
        # deleting is reversible, so the current version stays live
        assert self.library_populator.show_ldda(ldda_id)["deleted"] is False

    def test_delete_library_item_from_hdca(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hdca")[0]["id"]

        response = self._delete(f"/api/libraries/{library_id}/contents/{file_id}")
        self._assert_status_code_is(response, 200)

    def test_delete_library_item_from_hda_purged(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hda")["id"]
        ldda_id = self.library_populator.show_ld(library_id, file_id)["ldda_id"]
        payload = {"purge": True}
        response = self._delete(f"/api/libraries/{library_id}/contents/{file_id}", data=payload, json=True)
        self._assert_status_code_is(response, 200)
        assert self.library_populator.show_ldda(ldda_id)["deleted"] is True

    def test_delete_library_item_from_hdca_purged(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hdca")[0]["id"]
        ldda_id = self.library_populator.show_ld(library_id, file_id)["ldda_id"]
        payload = {"purge": True}
        response = self._delete(f"/api/libraries/{library_id}/contents/{file_id}", data=payload, json=True)
        self._assert_status_code_is(response, 200)
        assert self.library_populator.show_ldda(ldda_id)["deleted"] is True

    def test_undelete_library_item(self):
        file_id = self._create_library_content(type="from_hda")["id"]

        # Deleting a library dataset is reversible as long as it has not been purged
        response = self._delete(f"/api/libraries/datasets/{file_id}")
        self._assert_status_code_is(response, 200)
        # Only admins can access deleted library datasets.
        undelete_response = self._delete(f"/api/libraries/datasets/{file_id}?undelete=true", admin=True)
        self._assert_status_code_is(undelete_response, 200)
        assert undelete_response.json()["deleted"] is False

    def test_undelete_purged_library_item(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hda")["id"]

        # Purging is not reversible, so an undelete must not bring back a library dataset
        # whose data is gone.
        purge_response = self._delete(
            f"/api/libraries/{library_id}/contents/{file_id}", data={"purge": True}, json=True
        )
        self._assert_status_code_is(purge_response, 200)
        # Use an admin so the request reaches the purge guard instead of returning 404.
        undelete_response = self._delete(f"/api/libraries/datasets/{file_id}?undelete=true", admin=True)
        self._assert_status_code_is(undelete_response, 400)
        # Same message as for purged history items
        assert "permanently deleted" in undelete_response.json()["err_msg"]
        # The rejected undelete must not have changed the state of the library dataset
        show_response = self._get(f"/api/libraries/datasets/{file_id}", admin=True)
        self._assert_status_code_is(show_response, 200)
        assert show_response.json()["deleted"] is True

    def test_purge_library_item_purges_unshared_dataset(self):
        library_id = self.library["id"]
        payload, files = self.library_populator.create_dataset_request(self.library, contents="unshared")
        file_id = self.library_populator.raw_library_contents_create(library_id, payload, files=files).json()[0]["id"]
        ldda_id = self.library_populator.wait_on_library_dataset(library_id, file_id)["ldda_id"]
        display_url = f"datasets/{ldda_id}/display?hda_ldda=ldda&raw=true"
        self._assert_status_code_is(self._get(display_url), 200)
        response = self._delete(f"/api/libraries/{library_id}/contents/{file_id}", data={"purge": True}, json=True)
        self._assert_status_code_is(response, 200)
        response = self._get(display_url)
        self._assert_status_code_is(response, 400)
        assert "purged" in response.json()["err_msg"]

    def test_purge_library_item_keeps_shared_dataset(self):
        library_id = self.library["id"]
        file_id = self._create_library_content(type="from_hda")["id"]
        response = self._delete(f"/api/libraries/{library_id}/contents/{file_id}", data={"purge": True}, json=True)
        self._assert_status_code_is(response, 200)
        assert self.dataset_populator.get_history_dataset_content(self.history) == "TestData123\n"

    def test_delete_invalid_library_item(self):
        library_id = self.library["id"]
        invalid_item_id = "invalid_id"
        response_invalid = self._delete(f"/api/libraries/{library_id}/contents/{invalid_item_id}")
        self._assert_status_code_is(response_invalid, 400)

    def _create_library_content(self, type):
        folder_id = self.library["root_folder_id"]
        library_id = self.library["id"]

        if type == "folder":
            folder_name = "NewFolder"
            payload = {
                "folder_id": folder_id,
                "create_type": "folder",
                "name": folder_name,
                "description": "Test",
            }

        elif type == "from_hda":
            dataset_id = self.dataset_populator.new_dataset(self.history)["id"]
            payload = {
                "folder_id": folder_id,
                "create_type": "file",
                "from_hda_id": dataset_id,
                "ldda_message": "Test",
            }

        elif type == "from_hdca":
            hdca_id = self.dataset_collection_populator.create_list_in_history(
                self.history, contents=["dataset01", "dataset02"], direct_upload=True, wait=True
            ).json()["outputs"][0]["id"]
            payload = {
                "folder_id": folder_id,
                "create_type": "file",
                "from_hdca_id": hdca_id,
                "ldda_message": "Test",
            }

        response = self._post(f"/api/libraries/{library_id}/contents", data=payload, json=True)
        self._assert_status_code_is(response, 200)
        return response.json()
