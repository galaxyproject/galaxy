import urllib.parse
from typing import (
    Any,
)

import requests

from galaxy.model.unittest_utils.store_fixtures import one_hda_model_store_dict
from galaxy.schema.schema import MAX_ANNOTATION_SIZE
from galaxy.util.wait import wait_on
from galaxy_test.api._framework import ApiTestCase
from galaxy_test.base.decorators import (
    requires_admin,
    requires_celery,
    requires_new_library,
    requires_new_user,
)
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    LibraryPopulator,
    skip_without_tool,
)

TEST_SOURCE_URI = "http://google.com/dataset.txt"
TEST_HASH_FUNCTION = "MD5"
TEST_HASH_VALUE = "moocowpretendthisisahas"
VTK_POLY_DATA = '<?xml version="1.0"?>\n<VTKFile type="PolyData" version="0.1">\n</VTKFile>\n'


# TODO: Test anonymous access.
class TestHistoryContentsApi(ApiTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)
        self.library_populator = LibraryPopulator(self.galaxy_interactor)

    def test_archive_uses_download_extension(self, history_id):
        self.dataset_populator.new_dataset(
            history_id, content=VTK_POLY_DATA, file_type="vtkxml", name="mesh", wait=True
        )
        response = self._get(f"histories/{history_id}/contents/archive/contents.zip", {"dry_run": True})
        self._assert_status_code_is(response, 200)
        archive_paths = [archive_path for _, archive_path in response.json()]
        assert len(archive_paths) == 1
        assert archive_paths[0].endswith("mesh.vtp")

    def test_contents_from_store_unregistered_extension_imported_as_data(self, history_id):
        store_dict = one_hda_model_store_dict()
        store_dict["datasets"][0]["extension"] = "not_a_registered_datatype"
        as_list = self.dataset_populator.create_contents_from_store(history_id, store_dict=store_dict)
        assert len(as_list) == 1
        assert as_list[0]["extension"] == "data"
        response = self._get(f"histories/{history_id}/contents/archive/contents.zip", {"dry_run": True})
        self._assert_status_code_is(response, 200)
        archive_paths = [archive_path for _, archive_path in response.json()]
        assert archive_paths == ["contents/1.my_cool_name.data"]

    def test_index_hda_summary(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        contents_response = self._get(f"histories/{history_id}/contents")
        hda_summary = self.__check_for_hda(contents_response, hda1)
        assert "display_types" not in hda_summary  # Quick summary, not full details

    @requires_admin
    def test_make_private_and_public(self, history_id):
        hda1 = self._wait_for_new_hda(history_id)
        update_url = f"histories/{history_id}/contents/{hda1['id']}/permissions"

        role_id = self.dataset_populator.user_private_role_id()
        # Give manage permission to the user.
        payload = {
            "access": [],
            "manage": [role_id],
        }
        update_response = self._update_permissions(update_url, payload, admin=True)
        self._assert_status_code_is(update_response, 200)
        self._assert_other_user_can_access(history_id, hda1["id"])
        # Then we restrict access.
        payload = {
            "action": "make_private",
        }
        update_response = self._update_permissions(update_url, payload)
        self._assert_status_code_is(update_response, 200)
        self._assert_other_user_cannot_access(history_id, hda1["id"])

        # Then we restrict access.
        payload = {
            "action": "remove_restrictions",
        }
        update_response = self._update_permissions(update_url, payload)
        self._assert_status_code_is(update_response, 200)
        self._assert_other_user_can_access(history_id, hda1["id"])

    @requires_new_user
    def test_set_permissions_add_admin_history_contents(self, history_id):
        self._verify_dataset_permissions(history_id, "history_contents")

    @requires_new_user
    def test_set_permissions_add_admin_datasets(self, history_id):
        self._verify_dataset_permissions(history_id, "dataset")

    def _verify_dataset_permissions(self, history_id: str, api_endpoint):
        hda1 = self._wait_for_new_hda(history_id)
        hda_id = hda1["id"]
        self.dataset_populator.make_dataset_public(history_id, hda_id)
        if api_endpoint == "history_contents":
            update_url = f"histories/{history_id}/contents/{hda_id}/permissions"
        else:
            update_url = f"datasets/{hda_id}/permissions"

        role_id = self.dataset_populator.user_private_role_id()

        payload = {
            "access": [role_id],
            "manage": [role_id],
        }

        # Other users cannot modify permissions.
        with self._different_user():
            update_response = self._update_permissions(update_url, payload)
            self._assert_status_code_is(update_response, 403)

        # First the details render for another user.
        self._assert_other_user_can_access(history_id, hda_id)

        # Then we restrict access.
        update_response = self._update_permissions(update_url, payload, admin=True)
        self._assert_status_code_is(update_response, 200)

        # Finally the details don't render.
        self._assert_other_user_cannot_access(history_id, hda_id)

        # But they do for the original user.
        contents_response = self._get(f"histories/{history_id}/contents/{hda_id}").json()
        assert "name" in contents_response

        update_response = self._update_permissions(update_url, payload)
        self._assert_status_code_is(update_response, 200)

        payload = {
            "access": [role_id],
            "manage": [role_id],
        }
        update_response = self._update_permissions(update_url, payload)
        self._assert_status_code_is(update_response, 200)
        self._assert_other_user_cannot_access(history_id, hda_id)

        user_id = self.dataset_populator.user_id()
        with self._different_user():
            different_user_id = self.dataset_populator.user_id()
        combined_user_role = self.dataset_populator.create_role(
            [user_id, different_user_id], description="role for testing permissions"
        )

        payload = {
            "access": [combined_user_role["id"]],
            "manage": [role_id],
        }
        update_response = self._update_permissions(update_url, payload)
        self._assert_status_code_is(update_response, 200)
        # Now other user can see dataset again with access permission.
        self._assert_other_user_can_access(history_id, hda_id)
        # access doesn't imply management though...
        with self._different_user():
            update_response = self._update_permissions(update_url, payload)
            self._assert_status_code_is(update_response, 403)

    def _assert_other_user_cannot_access(self, history_id: str, history_content_id: str):
        with self._different_user():
            contents_response = self.dataset_populator.get_history_dataset_details_raw(
                history_id=history_id, dataset_id=history_content_id
            )
            assert contents_response.status_code == 403

    def _assert_other_user_can_access(self, history_id: str, history_content_id: str):
        with self._different_user():
            contents_response = self.dataset_populator.get_history_dataset_details_raw(
                history_id=history_id, dataset_id=history_content_id
            )
            contents_response.raise_for_status()
            assert "name" in contents_response.json()

    def test_index_hda_all_details(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        contents_response = self._get(f"histories/{history_id}/contents?details=all")
        hda_details = self.__check_for_hda(contents_response, hda1)
        self.__assert_hda_has_full_details(hda_details)

    def test_index_hda_detail_by_id(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        contents_response = self._get(f"histories/{history_id}/contents?details={hda1['id']}")
        hda_details = self.__check_for_hda(contents_response, hda1)
        self.__assert_hda_has_full_details(hda_details)

    def test_index_hda_by_ids(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        self.dataset_populator.new_dataset(history_id)
        contents_response = self._get(f"histories/{history_id}/contents?ids={hda1['id']}")
        self._assert_status_code_is(contents_response, 200)
        contents = contents_response.json()
        assert [item["id"] for item in contents] == [hda1["id"]]
        self.__assert_hda_has_full_details(contents[0])

    def test_index_detail_parameter_error(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        # Invalid details should return 400
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&details= ")
        self._assert_status_code_is(contents_response, 400)
        # Empty IDs should return 400
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&details=,,{hda1['id']}")
        self._assert_status_code_is(contents_response, 400)

        # Invalid IDs should return 400
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&details={hda1['id']}, ,{hda1['id']}")
        self._assert_status_code_is(contents_response, 400)

    def test_view_and_keys_parameters_for_datasets(self, history_id):
        created_hda = self.dataset_populator.new_dataset(history_id)
        hda_id = created_hda["id"]
        item_type = "dataset"

        summary_view_keys = [
            "id",
            "name",
            "history_id",
            "hid",
            "history_content_type",
            "deleted",
            "visible",
            "type_id",
            "type",
            "create_time",
            "update_time",
            "url",
            "tags",
            "dataset_id",
            "state",
            "extension",
            "purged",
            "genome_build",
        ]

        detailed_view_only_keys = [
            "created_from_basename",
            "api_type",
            "accessible",
            "misc_info",
            "resubmitted",
            "misc_blurb",
            "hda_ldda",
            "file_size",
            "hashes",
            "drs_id",
            "validated_state_message",
            "creating_job",
            "file_ext",
            "copied_from_ldda_id",
            "peek",
            "validated_state",
            "permissions",
            "uuid",
            "model_class",
            "sources",
            "annotation",
            "display_apps",
            "display_types",
            "file_name",
            "download_url",
            "rerunnable",
            "data_type",
            "meta_files",
        ]

        detailed_view_keys = summary_view_keys + detailed_view_only_keys

        # Expect summary view to be returned.
        view = "summary"
        keys = None
        item = self._get_history_item_with_custom_serialization(history_id, hda_id, item_type, view, keys)
        self._assert_has_keys(item, *summary_view_keys)
        for key in detailed_view_only_keys:
            assert key not in item
        # Expect "dynamic" metadata fields to NOT be returned.
        metadata_keys = [key for key in item.keys() if key.startswith("metadata_")]
        assert len(metadata_keys) == 0

        # Expect detailed view to be returned.
        view = "detailed"
        keys = None
        item = self._get_history_item_with_custom_serialization(history_id, hda_id, item_type, view, keys)
        self._assert_has_keys(item, *detailed_view_keys)
        # Expect also "dynamic" metadata fields to be returned.
        metadata_keys = [key for key in item.keys() if key.startswith("metadata_")]
        assert len(metadata_keys) > 0

        # Expect only specific keys to be returned.
        view = None
        keys = detailed_view_only_keys + ["id"]
        item = self._get_history_item_with_custom_serialization(history_id, hda_id, item_type, view, keys)
        self._assert_has_keys(item, *keys)
        assert len(item) == len(keys)
        # Make sure the id is encoded in the response.
        assert isinstance(item["id"], str)
        assert item["id"] == hda_id

        # Expect combined view and keys to be returned.
        view = "summary"
        keys = ["file_size"]
        item = self._get_history_item_with_custom_serialization(history_id, hda_id, item_type, view, keys)
        self._assert_has_keys(item, *summary_view_keys, *keys)
        assert "peek" not in item

    def test_view_and_keys_parameters_for_collections(self, history_id):
        fetch_response = self.dataset_collection_populator.create_list_in_history(history_id, direct_upload=True).json()
        created_dataset_collection = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
        hdca_id = created_dataset_collection["id"]
        item_type = "dataset_collection"

        # Collections seems to have 3 different views, "collection", "element" and "element-reference".
        # We cannot use the keys parameter with collections, so we will only test the view parameter.
        collection_view_keys = [
            "hid",
            "history_id",
            "history_content_type",
            "visible",
            "deleted",
            "job_source_id",
            "job_source_type",
            "job_state_summary",
            "create_time",
            "update_time",
            "id",
            "name",
            "collection_id",
            "collection_type",
            "populated",
            "populated_state",
            "populated_state_message",
            "element_count",
            "elements_datatypes",
            "type",
            "model_class",
            "tags",
            "url",
            "contents_url",
        ]

        element_view_only_keys = ["elements", "implicit_collection_jobs_id"]
        element_view_keys = collection_view_keys + element_view_only_keys

        # Expect summary view to be returned.
        view = "collection"
        item = self._get_history_item_with_custom_serialization(history_id, hdca_id, item_type, view)
        self._assert_has_keys(item, *collection_view_keys)
        for key in element_view_only_keys:
            assert key not in item

        # Expect detailed view to be returned.
        view = "element"
        item = self._get_history_item_with_custom_serialization(history_id, hdca_id, item_type, view)
        self._assert_has_keys(item, *element_view_keys)
        # The `elements` field should be populated for the "element" view.
        assert len(item["elements"]) > 0

    def _get_history_item_with_custom_serialization(
        self,
        history_id: str,
        content_id: str,
        item_type: str,
        expected_view: str | None = None,
        expected_keys: list[str] | None = None,
    ):
        view = f"&view={expected_view}" if expected_view else ""
        keys = f"&keys={','.join(expected_keys)}" if expected_keys else ""
        response = self._get(f"histories/{history_id}/contents/{item_type}s/{content_id}?v=dev{view}{keys}")
        self._assert_status_code_is_ok(response)
        return response.json()

    def test_show_hda(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        show_response = self.__show(history_id, hda1)
        self._assert_status_code_is(show_response, 200)
        self.__assert_matches_hda(hda1, show_response.json())

    def _create_copy(self, history_id: str):
        hda1 = self.dataset_populator.new_dataset(history_id)
        create_data = dict(
            source="hda",
            content=hda1["id"],
        )
        second_history_id = self.dataset_populator.new_history()
        assert self.__count_contents(second_history_id) == 0
        create_response = self._post(f"histories/{second_history_id}/contents", create_data, json=True)
        self._assert_status_code_is(create_response, 200)
        return create_response.json()

    def test_hda_copy(self, history_id):
        response = self._create_copy(history_id)
        assert self.__count_contents(response["history_id"]) == 1

    def test_inheritance_chain(self, history_id):
        response = self._create_copy(history_id)
        inheritance_chain_response = self._get(f"datasets/{response['id']}/inheritance_chain")
        self._assert_status_code_is_ok(inheritance_chain_response)
        inheritance_chain = inheritance_chain_response.json()
        assert len(inheritance_chain) == 1

    @requires_new_library
    def test_inheritance_chain_library_to_histories(self, history_id):
        user_id = self.dataset_populator.user_id()
        with self._different_user():
            different_user_id = self.dataset_populator.user_id()
        combined_user_role_id = self.dataset_populator.create_role([user_id, different_user_id])["id"]

        ld = self.library_populator.new_library_dataset("test_inheritance_dataset")
        self.library_populator.remove_library_dataset_restrictions(ld["id"])
        self.library_populator.set_access_permission(ld["parent_library_id"], combined_user_role_id)

        with self._different_user():
            create_data_from_library = dict(
                source="library",
                content=ld["id"],
            )
            first_history_name = "different_user_history"
            first_history_id = self.dataset_populator.new_history(name=first_history_name)
            create_response_from_library = self._post(
                f"histories/{first_history_id}/contents", create_data_from_library, json=True
            )
            self._assert_status_code_is_ok(create_response_from_library)
            first_hda = create_response_from_library.json()

            update_access_response = self._put(f"histories/{first_history_id}/enable_link_access")
            self._assert_status_code_is_ok(update_access_response)

        create_data_from_hda = dict(
            source="hda",
            content=first_hda["id"],
        )
        create_response_from_hda = self._post(f"histories/{history_id}/contents", create_data_from_hda, json=True)
        self._assert_status_code_is_ok(create_response_from_hda)
        second_hda_id = create_response_from_hda.json()["id"]

        inheritance_chain_response = self._get(f"datasets/{second_hda_id}/inheritance_chain")
        self._assert_status_code_is_ok(inheritance_chain_response)
        inheritance_chain = inheritance_chain_response.json()
        assert len(inheritance_chain) == 2

        assert inheritance_chain[0]["id"] == first_hda["id"]
        assert inheritance_chain[0]["name"] == first_hda["name"]
        assert inheritance_chain[0]["dep"] == first_history_name
        assert inheritance_chain[0]["user_id"] == different_user_id

        assert inheritance_chain[1]["id"] == ld["id"]
        assert inheritance_chain[1]["name"] == ld["name"]
        assert inheritance_chain[1]["dep"] == "(Data Library)"
        assert inheritance_chain[1]["user_id"] == user_id

    @requires_new_library
    def test_library_copy(self, history_id):
        ld = self.library_populator.new_library_dataset("lda_test_library")
        create_data = dict(
            source="library",
            content=ld["id"],
        )
        assert self.__count_contents(history_id) == 0
        create_response = self._post(f"histories/{history_id}/contents", create_data, json=True)
        self._assert_status_code_is(create_response, 200)
        assert self.__count_contents(history_id) == 1

    def test_update(self, history_id):
        hda1 = self._wait_for_new_hda(history_id)
        assert str(hda1["deleted"]).lower() == "false"
        update_response = self._update(history_id, hda1["id"], dict(deleted=True))
        self._assert_status_code_is(update_response, 200)
        show_response = self.__show(history_id, hda1)
        assert str(show_response.json()["deleted"]).lower() == "true"

        update_response = self._update(history_id, hda1["id"], dict(name="Updated Name"))
        assert self.__show(history_id, hda1).json()["name"] == "Updated Name"

        update_response = self._update(history_id, hda1["id"], dict(name="Updated Name"))
        assert self.__show(history_id, hda1).json()["name"] == "Updated Name"

        unicode_name = "ржевский сапоги"
        update_response = self._update(history_id, hda1["id"], dict(name=unicode_name))
        updated_hda = self.__show(history_id, hda1).json()
        assert updated_hda["name"] == unicode_name, updated_hda

        quoted_name = '"Mooo"'
        update_response = self._update(history_id, hda1["id"], dict(name=quoted_name))
        updated_hda = self.__show(history_id, hda1).json()
        assert updated_hda["name"] == quoted_name, quoted_name

        data = {
            "dataset_id": hda1["id"],
            "name": "moocow",
            "dbkey": "?",
            "annotation": None,
            "info": "my info is",
            "operation": "attributes",
        }
        update_response = self._set_edit_update(data)
        # No key or anything supplied, expect a permission problem.
        # A bit questionable but I think this is a 400 instead of a 403 so that
        # we don't distinguish between this is a valid ID you don't have access to
        # and this is an invalid ID.
        assert update_response.status_code == 400, update_response.content

    @requires_new_user
    def test_set_edit_stores_comment_lines_as_int(self):
        email = "comment-lines-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            hda = self.dataset_populator.new_dataset(
                history_id, content="#a\n#b\nx\t1\ny\t5\n", file_type="tabular", wait=True
            )
        with self._browser_session(email) as session:
            edit_response = session.put(
                urllib.parse.urljoin(self.url, "dataset/set_edit"),
                json={
                    "dataset_id": hda["id"],
                    "operation": "attributes",
                    "name": "commented",
                    "info": "",
                    "dbkey": "?",
                    "comment_lines": "3",
                },
            )
            self._assert_status_code_is(edit_response, 200)
        with self._different_user(email):
            details = self.dataset_populator.get_history_dataset_details(history_id, content_id=hda["id"])
            columns_response = self._get(f"datasets/{hda['id']}", data={"data_type": "raw_data", "columns": "[0]"})
        assert details["metadata_comment_lines"] == 3
        self._assert_status_code_is(columns_response, 200)
        assert columns_response.json()["data"] == [["y"]]

    @requires_new_user
    def test_edit_form_only_editable_from_anonymous_owner_session(self):
        with self._different_user(anon=True):
            history_id = self._get(urllib.parse.urljoin(self.url, "history/current_history_json")).json()["id"]
            hda = self.dataset_populator.new_dataset(history_id, content="abc", wait=True)
            owner_cookies = self.galaxy_interactor.cookies
        set_edit_url = urllib.parse.urljoin(self.url, "dataset/set_edit")
        rename = {"dataset_id": hda["id"], "operation": "attributes", "name": "renamed", "info": "", "dbkey": "?"}
        with self._different_user(anon=True):
            other_history_id = self._get(urllib.parse.urljoin(self.url, "history/current_history_json")).json()["id"]
            assert other_history_id != history_id
            self._assert_status_code_is(self._get_edit(hda["id"]), 400)
            self._assert_status_code_is(self._set_edit_update(rename), 400)
        with self._browser_session("anon-dataset-edit@test.galaxyproject.org") as other_user:
            self._assert_status_code_is(other_user.put(set_edit_url, json=rename), 400)
        with requests.Session() as owner:
            owner.cookies = owner_cookies
            dataset_url = urllib.parse.urljoin(self.url, f"api/datasets/{hda['id']}")
            assert owner.get(dataset_url).json()["name"] == hda["name"]
            self._assert_status_code_is(owner.put(set_edit_url, json=rename), 200)
            assert owner.get(dataset_url).json()["name"] == "renamed"

    @requires_new_user
    def test_edit_form_refuses_purged_dataset(self):
        email = "purged-dataset-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            hda = self.dataset_populator.new_dataset(history_id, wait=True)
            self.dataset_populator.delete_dataset(history_id, hda["id"], purge=True, wait_for_purge=True)
        set_edit_url = urllib.parse.urljoin(self.url, "dataset/set_edit")
        rename = {"dataset_id": hda["id"], "operation": "attributes", "name": "renamed", "info": "", "dbkey": "?"}
        with self._browser_session(email) as session:
            get_edit_response = session.get(
                urllib.parse.urljoin(self.url, "dataset/get_edit"), params={"dataset_id": hda["id"]}
            )
            rename_response = session.put(set_edit_url, json=rename)
        purged_error = (400, "The dataset you are attempting to edit has been purged.")
        assert (get_edit_response.status_code, get_edit_response.json().get("err_msg")) == purged_error
        assert (rename_response.status_code, rename_response.json().get("err_msg")) == purged_error
        with self._different_user(email):
            details = self.dataset_populator.get_history_dataset_details(history_id, content_id=hda["id"])
        assert details["name"] == hda["name"]

    def test_update_refuses_datatype_change_of_purged_dataset(self, history_id):
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.delete_dataset(history_id, hda["id"], purge=True, wait_for_purge=True)
        update_response = self._update(history_id, hda["id"], {"datatype": "tabular"})
        self._assert_status_code_is(update_response, 400)
        assert update_response.json()["err_msg"] == "Cannot change the datatype of a purged dataset."
        details = self.dataset_populator.get_history_dataset_details(history_id, content_id=hda["id"])
        assert details["extension"] == "txt"

    @requires_new_user
    def test_set_edit_clears_annotation(self):
        email = "annotation-clear-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            hda = self.dataset_populator.new_dataset(history_id, wait=True)
        edit = {"dataset_id": hda["id"], "operation": "attributes", "name": "annotated", "info": ""}
        with self._browser_session(email) as session:
            set_edit_url = urllib.parse.urljoin(self.url, "dataset/set_edit")
            annotate_response = session.put(set_edit_url, json={**edit, "annotation": "my annotation"})
            clear_response = session.put(set_edit_url, json={**edit, "annotation": ""})
        with self._different_user(email):
            details = self.dataset_populator.get_history_dataset_details(history_id, content_id=hda["id"])

        self._assert_status_code_is(annotate_response, 200)
        self._assert_status_code_is(clear_response, 200)
        assert details["annotation"] is None

    @requires_new_user
    def test_set_edit_keeps_metadata_not_in_the_form(self):
        email = "metadata-not-in-form-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            hda = self.dataset_populator.new_dataset(
                history_id, content="chr1\t100\t200\n", file_type="interval", dbkey="hg19", wait=True
            )
        with self._browser_session(email) as session:
            # The form sent while a job used the dataset has no metadata fields.
            edit_response = session.put(
                urllib.parse.urljoin(self.url, "dataset/set_edit"),
                json={"dataset_id": hda["id"], "operation": "attributes", "name": "renamed", "info": ""},
            )
            self._assert_status_code_is(edit_response, 200)
        with self._different_user(email):
            details = self.dataset_populator.get_history_dataset_details(history_id, content_id=hda["id"])
        kept = {key: details.get(key) for key in ("name", "metadata_dbkey", "metadata_chromCol", "metadata_startCol")}
        assert kept == {"name": "renamed", "metadata_dbkey": "hg19", "metadata_chromCol": 1, "metadata_startCol": 2}

    @requires_new_user
    @skip_without_tool("cat_data_and_sleep")
    def test_set_edit_keeps_name_info_and_annotation_edited_before_job_finishes(self):
        email = "running-output-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            # The job waits for the sleeping job, so the edit lands before it is queued and it then goes through
            # every state change.
            run = self.dataset_populator.run_tool(
                "cat_data_and_sleep",
                {"sleep_time": 0, "input1": {"src": "hda", "id": self._start_sleeping_job(history_id)}},
                history_id,
            )
            output_id = run["outputs"][0]["id"]
        with self._browser_session(email) as session:
            form = session.get(urllib.parse.urljoin(self.url, f"dataset/get_edit?dataset_id={output_id}")).json()
            edit_response = session.put(
                urllib.parse.urljoin(self.url, "dataset/set_edit"),
                json={
                    "dataset_id": output_id,
                    "operation": "attributes",
                    "name": "renamed before job finished",
                    "info": "my info",
                    "annotation": "my annotation",
                },
            )
        with self._different_user(email):
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            output = self.dataset_populator.get_history_dataset_details(history_id, content_id=output_id)

        assert (output["name"], output["misc_info"], output["annotation"]) == (
            "renamed before job finished",
            "my info",
            "my annotation",
        )
        assert edit_response.json() == {"status": "success", "message": "Attributes updated."}
        # Only name, info and annotation are offered before the job finishes; metadata waits for it.
        assert form["in_use"] is True
        assert [field["name"] for field in form["attribute_inputs"]] == ["name", "info", "annotation"]

    @requires_new_user
    @skip_without_tool("cat_data_and_sleep")
    def test_input_of_running_job_names_the_job_output_to_wait_for(self):
        email = "running-job-input-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            hda = self.dataset_populator.new_dataset(history_id, content="1\t2\n", wait=True)
            run = self.dataset_populator.run_tool(
                "cat_data_and_sleep", {"sleep_time": 10, "input1": {"src": "hda", "id": hda["id"]}}, history_id
            )
        get_edit_url = urllib.parse.urljoin(self.url, f"dataset/get_edit?dataset_id={hda['id']}")
        with self._browser_session(email) as session:
            form_while_running = session.get(get_edit_url).json()
        with self._different_user(email):
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        with self._browser_session(email) as session:
            form_when_finished = session.get(get_edit_url).json()

        # The client reloads the form once the output it waits for is finished in the history.
        assert (form_while_running["in_use"], form_while_running["job_output_ids"]) == (True, [run["outputs"][0]["id"]])
        assert (form_when_finished["in_use"], form_when_finished["job_output_ids"]) == (False, [])

    @requires_new_user
    @skip_without_tool("cat_data_and_sleep")
    def test_copy_of_running_output_is_in_use(self):
        email = "running-output-copy-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            copy = self.dataset_populator.copy_hda(history_id, self._start_sleeping_job(history_id))
        with self._browser_session(email) as session:
            form = session.get(urllib.parse.urljoin(self.url, f"dataset/get_edit?dataset_id={copy['id']}")).json()
            autodetect_response = session.put(
                urllib.parse.urljoin(self.url, "dataset/set_edit"),
                json={"dataset_id": copy["id"], "operation": "autodetect"},
            )

        assert form["in_use"] is True
        assert [field["name"] for field in form["attribute_inputs"]] == ["name", "info", "annotation"]
        # Metadata of the copy can't be regenerated while the job that writes its file runs.
        self._assert_status_code_is(autodetect_response, 403)
        assert "currently being used as input or output" in autodetect_response.json()["err_msg"]

    @requires_new_user
    @skip_without_tool("cat_data_and_sleep")
    def test_copy_of_paused_output_is_in_use(self):
        email = "paused-output-copy-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            deleted_input = self.dataset_populator.new_dataset(history_id, content="1\t2\n", wait=True)
            run = self.dataset_populator.run_tool(
                "cat1",
                {
                    "input1": {"src": "hda", "id": self._start_sleeping_job(history_id)},
                    "queries_0|input2": {"src": "hda", "id": deleted_input["id"]},
                },
                history_id,
            )
            # The job pauses once the sleeping job finishes, as one of its inputs is deleted.
            self.dataset_populator.delete_dataset(history_id, deleted_input["id"])
            self.dataset_populator.wait_for_history_jobs(history_id)
            paused_output_id = run["outputs"][0]["id"]
            paused_output = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=paused_output_id, wait=False
            )
            copy = self.dataset_populator.copy_hda(history_id, paused_output_id)
        with self._browser_session(email) as session:
            form = session.get(urllib.parse.urljoin(self.url, f"dataset/get_edit?dataset_id={copy['id']}")).json()

        assert (paused_output["state"], form["in_use"]) == ("paused", True)

    @requires_new_user
    @skip_without_tool("cat_data_and_sleep")
    def test_pause_message_follows_info_edited_before_the_job_paused(self):
        email = "paused-output-info-edit@test.galaxyproject.org"
        with self._different_user(email):
            history_id = self.dataset_populator.new_history()
            deleted_input = self.dataset_populator.new_dataset(history_id, content="1\t2\n", wait=True)
            run = self.dataset_populator.run_tool(
                "cat1",
                {
                    "input1": {"src": "hda", "id": self._start_sleeping_job(history_id)},
                    "queries_0|input2": {"src": "hda", "id": deleted_input["id"]},
                },
                history_id,
            )
            output_id = run["outputs"][0]["id"]
        with self._browser_session(email) as session:
            edit_response = session.put(
                urllib.parse.urljoin(self.url, "dataset/set_edit"),
                json={"dataset_id": output_id, "operation": "attributes", "name": "cat1 output", "info": "my info"},
            )
        with self._different_user(email):
            # The job pauses once the sleeping job finishes, as one of its inputs is deleted.
            self.dataset_populator.delete_dataset(history_id, deleted_input["id"])
            self.dataset_populator.wait_for_history_jobs(history_id)
            paused = self.dataset_populator.get_history_dataset_details(history_id, content_id=output_id, wait=False)
            undelete_response = self._put(
                f"histories/{history_id}/contents/{deleted_input['id']}", data={"deleted": False}, json=True
            )
            resume_response = self._put(f"jobs/{run['jobs'][0]['id']}/resume")
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            resumed = self.dataset_populator.get_history_dataset_details(history_id, content_id=output_id)

        assert edit_response.json() == {"status": "success", "message": "Attributes updated."}
        self._assert_status_code_is(undelete_response, 200)
        self._assert_status_code_is(resume_response, 200)
        pause_message = (
            f"Input dataset '{deleted_input['name']}' was deleted before the job started. "
            "To resume this job fix the input dataset(s)."
        )
        assert (paused["state"], paused["misc_info"]) == ("paused", f"my info\n{pause_message}")
        assert resumed["misc_info"] == "my info"

    def _start_sleeping_job(self, history_id: str) -> str:
        """Run a job that keeps running for a few seconds and return the id of its output."""
        hda = self.dataset_populator.new_dataset(history_id, content="1\t2\n", wait=True)
        run = self.dataset_populator.run_tool(
            "cat_data_and_sleep", {"sleep_time": 10, "input1": {"src": "hda", "id": hda["id"]}}, history_id
        )
        return run["outputs"][0]["id"]

    def test_rename_dataset(self, history_id):
        dataset = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.rename_dataset(dataset["id"])
        hda = self.dataset_populator.get_history_dataset_details(history_id=history_id, content_id=dataset["id"])
        assert hda["name"] != dataset["name"]
        with self._different_user():
            exception: Exception | None = None
            try:
                self.dataset_populator.rename_dataset(dataset["id"])
            except AssertionError as e:
                exception = e
        assert "HistoryDatasetAssociation is not owned by user" in str(exception)

    def test_rename_dataset_collection(self, history_id):
        dataset_collection = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=["a\nb\nc\nd", "e\nf\ng\nh"], wait=True
        ).json()["output_collections"][0]
        dataset_collection_id = dataset_collection["id"]
        self.dataset_populator.rename_collection(dataset_collection_id)
        hdca = self.dataset_populator.get_history_collection_details(
            history_id=history_id, content_id=dataset_collection_id
        )
        assert hdca["name"] != dataset_collection["name"]
        with self._different_user():
            exception: Exception | None = None
            try:
                self.dataset_populator.rename_collection(dataset_collection_id)
            except AssertionError as e:
                exception = e
        assert "HistoryDatasetCollectionAssociation is not owned by user" in str(exception)

    def test_update_batch(self, history_id):
        hda1 = self._wait_for_new_hda(history_id)
        assert str(hda1["deleted"]).lower() == "false"
        assert str(hda1["visible"]).lower() == "true"

        # update deleted flag => true
        payload = dict(items=[{"history_content_type": "dataset", "id": hda1["id"]}], deleted=True)
        update_response = self._update_batch(history_id, payload)
        objects = update_response.json()
        assert objects[0]["deleted"] is True
        assert objects[0]["visible"] is True

        # update visibility flag => false
        payload = dict(items=[{"history_content_type": "dataset", "id": hda1["id"]}], visible=False)
        update_response = self._update_batch(history_id, payload)
        objects = update_response.json()
        assert objects[0]["deleted"] is True
        assert objects[0]["visible"] is False

        # update both flags
        payload = dict(items=[{"history_content_type": "dataset", "id": hda1["id"]}], deleted=False, visible=True)
        update_response = self._update_batch(history_id, payload)
        objects = update_response.json()
        assert objects[0]["deleted"] is False
        assert objects[0]["visible"] is True

    def test_update_batch_collections(self, history_id):
        hdca = self._create_pair_collection(history_id)
        assert hdca["deleted"] is False
        assert hdca["visible"] is True

        # update deleted flag => true
        payload = dict(items=[{"history_content_type": "dataset_collection", "id": hdca["id"]}], deleted=True)
        update_response = self._update_batch(history_id, payload)
        objects = update_response.json()
        assert objects[0]["deleted"] is True
        assert objects[0]["visible"] is True

        # update visibility flag => false
        payload = dict(items=[{"history_content_type": "dataset_collection", "id": hdca["id"]}], visible=False)
        update_response = self._update_batch(history_id, payload)
        objects = update_response.json()
        assert objects[0]["deleted"] is True
        assert objects[0]["visible"] is False

        # update both flags
        payload = dict(
            items=[{"history_content_type": "dataset_collection", "id": hdca["id"]}], deleted=False, visible=True
        )
        update_response = self._update_batch(history_id, payload)
        objects = update_response.json()
        assert objects[0]["deleted"] is False
        assert objects[0]["visible"] is True

    def test_update_type_failures(self, history_id):
        hda1 = self._wait_for_new_hda(history_id)
        update_response = self._update(history_id, hda1["id"], dict(deleted="not valid"))
        self._assert_status_code_is(update_response, 400)
        update_response = self._update(history_id, hda1["id"], dict(annotation="a\x00b"))
        self._assert_status_code_is(update_response, 400)

    def _wait_for_new_hda(self, history_id: str):
        hda1 = self.dataset_populator.new_dataset(history_id)
        self.dataset_populator.wait_for_history(history_id)
        return hda1

    def _get_edit(self, dataset_id):
        return self._get(urllib.parse.urljoin(self.url, "dataset/get_edit"), data={"dataset_id": dataset_id})

    def _set_edit_update(self, data):
        update_response = self._put(urllib.parse.urljoin(self.url, "dataset/set_edit"), data=data, json=True)
        return update_response

    def _update(self, history_id: str, item_id, data, admin=False):
        update_response = self._put(f"histories/{history_id}/contents/{item_id}", data=data, json=True, admin=admin)
        return update_response

    def _update_permissions(self, url, data, admin=False):
        update_response = self._put(url, data=data, json=True, admin=admin)
        return update_response

    def _update_batch(self, history_id: str, data):
        update_response = self._put(f"histories/{history_id}/contents", data=data, json=True)
        return update_response

    def test_delete(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        self.dataset_populator.wait_for_history(history_id)
        assert str(self.__show(history_id, hda1).json()["deleted"]).lower() == "false"
        delete_response = self._delete(f"histories/{history_id}/contents/{hda1['id']}")
        assert delete_response.status_code < 300  # Something in the 200s :).
        assert str(self.__show(history_id, hda1).json()["deleted"]).lower() == "true"

    def test_delete_anon(self):
        with self._different_user(anon=True):
            history_id = self._get_current_history_id()
            hda1 = self.dataset_populator.new_dataset(history_id)
            self.dataset_populator.wait_for_history(history_id)
            assert str(self.__show(history_id, hda1).json()["deleted"]).lower() == "false"
            delete_response = self._delete(f"histories/{history_id}/contents/{hda1['id']}")
            assert delete_response.status_code < 300  # Something in the 200s :).
            assert str(self.__show(history_id, hda1).json()["deleted"]).lower() == "true"

    def test_delete_permission_denied(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        with self._different_user(anon=True):
            delete_response = self._delete(f"histories/{history_id}/contents/{hda1['id']}")
            assert delete_response.status_code == 403
            assert delete_response.json()["err_msg"] == "HistoryDatasetAssociation is not owned by user"

    def test_purge(self, history_id):
        hda1 = self.dataset_populator.new_dataset(history_id)
        self.dataset_populator.wait_for_history(history_id)
        assert str(self.__show(history_id, hda1).json()["deleted"]).lower() == "false"
        assert str(self.__show(history_id, hda1).json()["purged"]).lower() == "false"
        data = {"purge": True}
        delete_response = self._delete(f"histories/{history_id}/contents/{hda1['id']}", data=data, json=True)
        assert delete_response.status_code < 300  # Something in the 200s :).
        # Purging and deleting the dataset may or may not happen asynchronously.
        # On 202 the request was accepted and purging will happen later.
        if delete_response.status_code == 202:
            self.dataset_populator.wait_for_purge(history_id, hda1["id"])
        else:
            assert self.__show(history_id, hda1).json()["deleted"]
            assert self.__show(history_id, hda1).json()["purged"]

    def test_dataset_collection_creation_on_contents(self, history_id):
        payload = self.dataset_collection_populator.create_pair_payload(
            history_id, type="dataset_collection", wait=True
        )
        endpoint = "tools/fetch"
        self._check_pair_creation(history_id, endpoint, payload)

    def test_dataset_collection_creation_on_typed_contents(self, history_id):
        payload = self.dataset_collection_populator.create_pair_payload(history_id, wait=True)
        endpoint = "tools/fetch"
        self._check_pair_creation(history_id, endpoint, payload)

    def test_dataset_collection_create_from_exisiting_datasets_with_new_tags(self):
        with self.dataset_populator.test_history() as history_id:
            hda_id = self.dataset_populator.new_dataset(history_id, content="1 2 3")["id"]
            hda2_id = self.dataset_populator.new_dataset(history_id, content="1 2 3")["id"]
            update_response = self._update(history_id, hda2_id, dict(tags=["existing:tag"])).json()
            assert update_response["tags"] == ["existing:tag"]
            creation_payload = {
                "collection_type": "list",
                "history_id": history_id,
                "element_identifiers": [
                    {"id": hda_id, "src": "hda", "name": "element_id1", "tags": ["my_new_tag"]},
                    {"id": hda2_id, "src": "hda", "name": "element_id2", "tags": ["another_new_tag"]},
                ],
                "type": "dataset_collection",
                "copy_elements": True,
            }
            r = self._post(f"histories/{history_id}/contents", creation_payload, json=True).json()
            assert r["elements"][0]["object"]["id"] != hda_id, "HDA has not been copied"
            assert len(r["elements"][0]["object"]["tags"]) == 1
            assert r["elements"][0]["object"]["tags"][0] == "my_new_tag"
            assert len(r["elements"][1]["object"]["tags"]) == 2, r["elements"][1]["object"]["tags"]
            original_hda = self.dataset_populator.get_history_dataset_details(history_id=history_id, dataset_id=hda_id)
            assert len(original_hda["tags"]) == 0, original_hda["tags"]

    def _check_pair_creation(self, history_id: str, endpoint, payload):
        pre_collection_count = self.__count_contents(history_id, type="dataset_collection")
        pre_dataset_count = self.__count_contents(history_id, type="dataset", visible=True)
        pre_combined_count = self.__count_contents(history_id, type="dataset,dataset_collection", visible=True)
        pre_hidden_dataset_count = self.__count_contents(history_id, type="dataset", visible=False)

        dataset_collection_response = self._post(endpoint, payload, json=True)

        dataset_collection = self.__check_create_collection_response(dataset_collection_response)
        # The fetch job creates the (hidden) element datasets asynchronously; wait for it so the
        # counts below don't depend on whether the job has run yet.
        self.dataset_collection_populator.wait_for_fetched_collection(dataset_collection_response)

        post_collection_count = self.__count_contents(history_id, type="dataset_collection")
        post_dataset_count = self.__count_contents(history_id, type="dataset", visible=True)
        post_combined_count = self.__count_contents(history_id, type="dataset,dataset_collection", visible=True)
        post_hidden_dataset_count = self.__count_contents(history_id, type="dataset", visible=False)

        # Test filtering types with index.
        assert pre_collection_count == 0
        assert post_collection_count == 1
        assert post_combined_count == pre_dataset_count + 1
        assert post_combined_count == pre_combined_count + 1
        assert pre_dataset_count == post_dataset_count
        # The pair's forward and reverse datasets are hidden.
        assert post_hidden_dataset_count == pre_hidden_dataset_count + 2

        # Test show dataset collection.
        collection_url = f"histories/{history_id}/contents/dataset_collections/{dataset_collection['id']}"
        show_response = self._get(collection_url)
        self._assert_status_code_is(show_response, 200)
        dataset_collection = show_response.json()
        self._assert_has_keys(dataset_collection, "url", "name", "deleted")

        assert not dataset_collection["deleted"]

        delete_response = self._delete(collection_url)
        self._assert_status_code_is_ok(delete_response)

        show_response = self._get(collection_url)
        dataset_collection = show_response.json()
        assert dataset_collection["deleted"]

    @skip_without_tool("collection_creates_list")
    def test_jobs_summary_simple_hdca(self, history_id):
        fetch_response = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=["a\nb\nc\nd", "e\nf\ng\nh"]
        ).json()
        hdca_id = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)["id"]
        run = self.dataset_populator.run_collection_creates_list(history_id, hdca_id)
        collections = run["output_collections"]
        collection = collections[0]
        jobs_summary_url = f"histories/{history_id}/contents/dataset_collections/{collection['id']}/jobs_summary"
        jobs_summary_response = self._get(jobs_summary_url)
        self._assert_status_code_is(jobs_summary_response, 200)
        jobs_summary = jobs_summary_response.json()
        self._assert_has_keys(jobs_summary, "populated_state", "states")

    @skip_without_tool("cat1")
    def test_jobs_summary_implicit_hdca(self, history_id):
        create_response = self.dataset_collection_populator.create_pair_in_history(
            history_id, contents=["123", "456"], wait=True
        )
        hdca_id = create_response.json()["outputs"][0]["id"]
        inputs = {
            "input1": {"batch": True, "values": [{"src": "hdca", "id": hdca_id}]},
        }
        run = self.dataset_populator.run_tool("cat1", inputs=inputs, history_id=history_id)
        self.dataset_populator.wait_for_history_jobs(history_id)
        collections = run["implicit_collections"]
        collection = collections[0]
        jobs_summary_url = f"histories/{history_id}/contents/dataset_collections/{collection['id']}/jobs_summary"
        jobs_summary_response = self._get(jobs_summary_url)
        self._assert_status_code_is(jobs_summary_response, 200)
        jobs_summary = jobs_summary_response.json()
        self._assert_has_keys(jobs_summary, "populated_state", "states")
        states = jobs_summary["states"]
        assert states.get("ok") == 2, states

    @skip_without_tool("cat1")
    def test_implicit_hdca_updated_when_jobs_finish(self, history_id):
        hdca_id = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=["123", "456", "789"], wait=True
        ).json()["outputs"][0]["id"]
        inputs = {
            "input1": {"batch": True, "values": [{"src": "hdca", "id": hdca_id}]},
        }
        run = self.dataset_populator.run_tool("cat1", inputs=inputs, history_id=history_id)
        implicit_hdca_id = run["implicit_collections"][0]["id"]
        self.dataset_populator.wait_for_history_jobs(history_id, assert_ok=True)
        last_output_update_time = max(
            self.dataset_populator.get_history_dataset_details(history_id, content_id=output["id"])["update_time"]
            for output in run["outputs"]
        )
        # Incremental history updates only deliver the final state of the implicit collection if its update
        # time is at least that of its last element change.
        contents = self._get(
            f"histories/{history_id}/contents?v=dev&q=update_time-ge&qv={last_output_update_time}"
        ).json()
        assert implicit_hdca_id in [item["id"] for item in contents], contents

    def test_dataset_collection_hide_originals(self, history_id):
        payload = self.dataset_collection_populator.create_pair_payload(
            history_id, type="dataset_collection", direct_upload=False, copy_elements=False
        )

        payload["hide_source_items"] = True
        dataset_collection_response = self._post(f"histories/{history_id}/contents", payload, json=True)
        self.__check_create_collection_response(dataset_collection_response)

        contents_response = self._get(f"histories/{history_id}/contents")
        datasets = [d for d in contents_response.json() if d["history_content_type"] == "dataset"]
        # Assert two datasets in source were hidden.
        assert len(datasets) == 2
        assert not datasets[0]["visible"]
        assert not datasets[1]["visible"]

    def test_update_dataset_collection(self, history_id):
        hdca = self._create_pair_collection(history_id)
        body = dict(name="newnameforpair")
        update_response = self._put(
            f"histories/{history_id}/contents/dataset_collections/{hdca['id']}", data=body, json=True
        )
        self._assert_status_code_is(update_response, 200)
        show_response = self.__show(history_id, hdca)
        assert str(show_response.json()["name"]) == "newnameforpair"

    def test_update_dataset_collection_annotation(self, history_id):
        hdca = self._create_pair_collection(history_id)
        assert self._collection_annotations(history_id, hdca) == {None}
        update_response = self._update_collection_annotation(history_id, hdca, "  Paired reads for sample A\n")
        assert update_response.json()["annotation"] == "Paired reads for sample A"
        assert self._collection_annotations(history_id, hdca) == {"Paired reads for sample A"}
        # An annotation is only shown to the user who wrote it.
        with self._different_user():
            assert self._get(f"dataset_collections/{hdca['id']}").status_code == 403
        self._put(f"histories/{history_id}", data=dict(published=True), json=True).raise_for_status()
        with self._different_user():
            assert self._get(f"dataset_collections/{hdca['id']}").json()["annotation"] is None

    def test_clear_dataset_collection_annotation(self, history_id):
        hdca = self._create_pair_collection(history_id)
        # null clears the annotation as it does for a dataset, and so do the client's empty string and blank text.
        for cleared in (None, "", "  \n"):
            self._update_collection_annotation(history_id, hdca, "Paired reads for sample A")
            assert self._collection_annotations(history_id, hdca) == {"Paired reads for sample A"}
            update_response = self._update_collection_annotation(history_id, hdca, cleared)
            assert update_response.json()["annotation"] is None
            assert self._collection_annotations(history_id, hdca) == {None}

    def _update_collection_annotation(self, history_id: str, hdca, annotation: str | None):
        update_response = self._put(
            f"histories/{history_id}/contents/dataset_collections/{hdca['id']}",
            data=dict(annotation=annotation),
            json=True,
        )
        self._assert_status_code_is(update_response, 200)
        return update_response

    def _collection_annotations(self, history_id: str, hdca) -> set[str | None]:
        """The collection's annotation as every endpoint that returns it reports it; they should agree."""
        detailed = self._get(
            f"histories/{history_id}/contents?v=dev&view=detailed&q=history_content_type-eq&qv=dataset_collection"
        ).json()
        return {
            self.__show(history_id, hdca).json()["annotation"],
            self._get(f"dataset_collections/{hdca['id']}").json()["annotation"],
            # The view the client reads the annotation from.
            self._get(f"dataset_collections/{hdca['id']}?view=collection").json()["annotation"],
            *(item["annotation"] for item in detailed if item["id"] == hdca["id"]),
        }

    def test_update_batch_dataset_collection(self, history_id):
        hdca = self._create_pair_collection(history_id)
        body = {
            "items": [{"history_content_type": "dataset_collection", "id": hdca["id"]}],
            "name": "newnameforpair",
            "annotation": "Paired reads for sample A",
        }
        update_response = self._put(f"histories/{history_id}/contents", data=body, json=True)
        self._assert_status_code_is(update_response, 200)
        show_response = self.__show(history_id, hdca)
        assert str(show_response.json()["name"]) == "newnameforpair"
        assert show_response.json()["annotation"] == "Paired reads for sample A"
        # The batch payload takes any field, so the size limit is the model's here.
        too_long = {**body, "annotation": "a" * (MAX_ANNOTATION_SIZE + 1)}
        self._assert_status_code_is(self._put(f"histories/{history_id}/contents", data=too_long, json=True), 400)
        assert self.__show(history_id, hdca).json()["annotation"] == "Paired reads for sample A"

    def _create_pair_collection(self, history_id: str):
        payload = self.dataset_collection_populator.create_pair_payload(history_id, type="dataset_collection")
        dataset_collection_response = self._post("tools/fetch", payload, json=True)
        self._assert_status_code_is(dataset_collection_response, 200)
        hdca = dataset_collection_response.json()["output_collections"][0]
        return hdca

    def test_hdca_copy(self, history_id):
        hdca = self.dataset_collection_populator.create_pair_in_history(history_id, wait=True).json()
        hdca_id = hdca["outputs"][0]["id"]
        second_history_id = self.dataset_populator.new_history()
        create_data = dict(
            source="hdca",
            content=hdca_id,
        )
        assert len(self._get(f"histories/{second_history_id}/contents/dataset_collections").json()) == 0
        create_response = self._post(
            f"histories/{second_history_id}/contents/dataset_collections", create_data, json=True
        )
        self.__check_create_collection_response(create_response)
        contents = self._get(f"histories/{second_history_id}/contents/dataset_collections").json()
        assert len(contents) == 1
        new_forward, _ = self.__get_paired_response_elements(history_id, contents[0])
        self._assert_has_keys(new_forward, "history_id")
        assert new_forward["history_id"] == second_history_id

    def test_hdca_copy_with_new_dbkey(self, history_id):
        fetch_response = self.dataset_collection_populator.create_pair_in_history(history_id, wait=True).json()
        hdca = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
        hdca_id = hdca["id"]
        assert hdca["elements"][0]["object"]["metadata_dbkey"] == "?"
        assert hdca["elements"][0]["object"]["genome_build"] == "?"
        create_data = {"source": "hdca", "content": hdca_id, "dbkey": "hg19"}
        create_response = self._post(f"histories/{history_id}/contents/dataset_collections", create_data, json=True)
        collection = self.__check_create_collection_response(create_response)
        new_forward = collection["elements"][0]["object"]
        assert new_forward["metadata_dbkey"] == "hg19"
        assert new_forward["genome_build"] == "hg19"

    def test_hdca_copy_and_elements(self, history_id):
        hdca = self.dataset_collection_populator.create_pair_in_history(history_id, wait=True).json()["outputs"][0]
        hdca_id = hdca["id"]
        second_history_id = self.dataset_populator.new_history()
        create_data = dict(
            source="hdca",
            content=hdca_id,
            copy_elements=True,
        )
        assert len(self._get(f"histories/{second_history_id}/contents/dataset_collections").json()) == 0
        create_response = self._post(
            f"histories/{second_history_id}/contents/dataset_collections", create_data, json=True
        )
        self.__check_create_collection_response(create_response)

        contents = self._get(f"histories/{second_history_id}/contents/dataset_collections").json()
        assert len(contents) == 1
        new_forward, _ = self.__get_paired_response_elements(history_id, contents[0])
        self._assert_has_keys(new_forward, "history_id")
        assert new_forward["history_id"] == second_history_id

    def test_hdca_copy_preserves_nested_element_tags(self, history_id):
        fetch_response = self.dataset_collection_populator.create_list_of_pairs_in_history(history_id)
        hdca = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
        forward_id = hdca["elements"][0]["object"]["elements"][0]["object"]["id"]
        self.dataset_populator.tag_dataset(history_id, forward_id, tags=["name:sample1", "group:condition:a"])

        second_history_id = self.dataset_populator.new_history()
        copied_hdca = self.dataset_collection_populator.copy_collection(second_history_id, hdca["id"]).json()

        copied_forward_id = copied_hdca["elements"][0]["object"]["elements"][0]["object"]["id"]
        assert copied_forward_id != forward_id
        copied_forward = self.dataset_populator.get_history_dataset_details(
            history_id=second_history_id, dataset_id=copied_forward_id
        )
        assert copied_forward["history_id"] == second_history_id
        assert sorted(copied_forward["tags"]) == ["group:condition:a", "name:sample1"]

    def __get_paired_response_elements(self, history_id: str, contents):
        hdca = self.__show(history_id, contents).json()
        self._assert_has_keys(hdca, "name", "deleted", "visible", "elements")
        elements = hdca["elements"]
        assert len(elements) == 2
        element0 = elements[0]
        element1 = elements[1]
        self._assert_has_keys(element0, "object")
        self._assert_has_keys(element1, "object")

        return element0["object"], element1["object"]

    @requires_new_library
    def test_hdca_from_library_datasets(self, history_id):
        ld = self.library_populator.new_library_dataset("el1")
        ldda_id = ld["ldda_id"]
        element_identifiers = [{"name": "el1", "src": "ldda", "id": ldda_id}]
        create_data = dict(
            history_id=history_id,
            type="dataset_collection",
            name="Test From Library",
            element_identifiers=element_identifiers,
            collection_type="list",
        )
        create_response = self._post(f"histories/{history_id}/contents/dataset_collections", create_data, json=True)
        hdca = self.__check_create_collection_response(create_response)
        elements = hdca["elements"]
        assert len(elements) == 1
        hda = elements[0]["object"]
        assert hda["hda_ldda"] == "hda"
        assert hda["history_content_type"] == "dataset"
        assert hda["copied_from_ldda_id"] == ldda_id
        assert hda["history_id"] == history_id

    @requires_new_library
    def test_hdca_from_inaccessible_library_datasets(self, history_id):
        library, library_dataset = self.library_populator.new_library_dataset_in_private_library(
            "HDCACreateInaccesibleLibrary"
        )
        ldda_id = library_dataset["id"]
        element_identifiers = [{"name": "el1", "src": "ldda", "id": ldda_id}]
        create_data = dict(
            history_id=history_id,
            type="dataset_collection",
            name="Test From Library",
            element_identifiers=element_identifiers,
            collection_type="list",
        )
        with self._different_user_history() as second_history_id:
            create_response = self._post(
                f"histories/{second_history_id}/contents/dataset_collections", create_data, json=True
            )
            self._assert_status_code_is(create_response, 403)

    def __check_create_collection_response(self, response):
        self._assert_status_code_is(response, 200)
        dataset_collection = response.json()
        if "output_collections" in dataset_collection:
            dataset_collection = dataset_collection["output_collections"][0]
        self._assert_has_keys(dataset_collection, "url", "name", "deleted", "visible", "elements")
        return dataset_collection

    def __show(self, history_id, contents):
        show_response = self._get(
            f"histories/{history_id}/contents/{contents['history_content_type']}s/{contents['id']}"
        )
        return show_response

    def __count_contents(self, history_id: str, **kwds):
        contents_response = self._get(f"histories/{history_id}/contents", kwds)
        return len(contents_response.json())

    def __assert_hda_has_full_details(self, hda_details):
        self._assert_has_keys(hda_details, "display_types", "display_apps")

    def __check_for_hda(self, contents_response, hda):
        self._assert_status_code_is(contents_response, 200)
        contents = contents_response.json()
        assert len(contents) == 1
        hda_summary = contents[0]
        self.__assert_matches_hda(hda, hda_summary)
        return hda_summary

    def __assert_matches_hda(self, input_hda, query_hda):
        self._assert_has_keys(query_hda, "id", "name")
        assert input_hda["name"] == query_hda["name"]
        assert input_hda["id"] == query_hda["id"]

    def test_job_state_summary_field(self, history_id):
        create_response = self.dataset_collection_populator.create_pair_in_history(
            history_id,
            contents=["123", "456"],
        )
        self._assert_status_code_is(create_response, 200)
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&keys=job_state_summary&view=summary")
        self._assert_status_code_is(contents_response, 200)
        contents = contents_response.json()
        for c in contents:
            if c["history_content_type"] == "dataset_collection":
                assert isinstance(c, dict)
                assert "job_state_summary" in c
                assert isinstance(c["job_state_summary"], dict)

    def test_index_filter_by_type(self, history_id):
        self.dataset_populator.new_dataset(history_id)
        self.dataset_collection_populator.create_list_in_history(history_id=history_id, wait=True)

        contents_response = self._get(f"histories/{history_id}/contents").json()
        num_items = len(contents_response)
        expected_num_collections = 1
        expected_num_datasets = num_items - expected_num_collections

        contents_response = self._get(f"histories/{history_id}/contents?types=dataset").json()
        assert len(contents_response) == expected_num_datasets
        contents_response = self._get(f"histories/{history_id}/contents?types=dataset_collection").json()
        assert len(contents_response) == expected_num_collections
        contents_response = self._get(f"histories/{history_id}/contents?types=dataset,dataset_collection").json()
        assert len(contents_response) == expected_num_datasets + expected_num_collections
        contents_response = self._get(f"histories/{history_id}/contents?types=dataset&types=dataset_collection").json()
        assert len(contents_response) == expected_num_datasets + expected_num_collections

    def test_index_filter_by_name_ignores_case(self, history_id):
        self.dataset_populator.new_dataset(history_id, name="AC")
        self.dataset_populator.new_dataset(history_id, name="ac")
        self.dataset_populator.new_dataset(history_id, name="Bc")

        contains_text = "a"
        contents_response = self._get(
            f"histories/{history_id}/contents?v=dev&q=name-contains&qv={contains_text}"
        ).json()
        assert len(contents_response) == 2
        contains_text = "b"
        contents_response = self._get(
            f"histories/{history_id}/contents?v=dev&q=name-contains&qv={contains_text}"
        ).json()
        assert len(contents_response) == 1
        contains_text = "c"
        contents_response = self._get(
            f"histories/{history_id}/contents?v=dev&q=name-contains&qv={contains_text}"
        ).json()
        assert len(contents_response) == 3
        contains_text = "%"
        contents_response = self._get(
            f"histories/{history_id}/contents?v=dev&q=name-contains&qv={contains_text}"
        ).json()
        assert len(contents_response) == 0

    @skip_without_tool("cat_data_and_sleep")
    def test_index_filter_by_related_items(self, history_id):
        # initialise history with 2 datasets
        input_hda_id = self.dataset_populator.new_dataset(history_id)["id"]
        unrelated_hid = self.dataset_populator.new_dataset(history_id)["hid"]

        # Run tool on first dataset to get 3rd, related dataset
        inputs = {
            "input1": {"src": "hda", "id": input_hda_id},
            "sleep_time": 0,
        }
        run_response = self.dataset_populator.run_tool_raw(
            "cat_data_and_sleep",
            inputs,
            history_id,
        )
        related_hid = run_response.json()["outputs"][0]["hid"]

        # Test q = related-eq, for related items
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&q=related-eq&qv={related_hid}").json()
        assert len(contents_response) == 2

        # Test q = related, for unrelated item
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&q=related&qv={unrelated_hid}").json()
        assert len(contents_response) == 1

        # Test error case: qv is string
        related_qv = "one"
        contents_response = self._get(f"histories/{history_id}/contents?v=dev&q=related-eq&qv={related_qv}")
        assert contents_response.status_code == 400
        assert contents_response.json()["err_msg"] == "unparsable value for related filter"

    @skip_without_tool("cat_data_and_sleep")
    def test_index_filter_by_related_items_copied_history(self, history_id):
        input_hda = self.dataset_populator.new_dataset(history_id)
        self.dataset_populator.new_dataset(history_id)
        output_hid = self._run_cat(history_id, input_hda)["hid"]
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]

        for hid in (input_hda["hid"], output_hid):
            assert self._related_hids(copied_history_id, hid) == [input_hda["hid"], output_hid]

    @skip_without_tool("__FILTER_FAILED_DATASETS__")
    def test_index_filter_by_related_collections_copied_history(self, history_id):
        input_hdca = self._new_list(history_id)
        unrelated_hdca = self._new_list(history_id)
        output_hid = self._run_filter_failed(history_id, input_hdca)["hid"]
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]

        for hid in (input_hdca["hid"], output_hid):
            assert self._related_hids(copied_history_id, hid) == [input_hdca["hid"], output_hid]
        assert self._related_hids(copied_history_id, unrelated_hdca["hid"]) == [unrelated_hdca["hid"]]

    @skip_without_tool("cat_data_and_sleep")
    @skip_without_tool("__FILTER_FAILED_DATASETS__")
    def test_index_filter_by_related_items_copied_with_new_hids(self, history_id):
        input_hda = self.dataset_populator.new_dataset(history_id)
        unrelated_hda = self.dataset_populator.new_dataset(history_id)
        output_hda = self._run_cat(history_id, input_hda)
        input_hdca = self._new_list(history_id)
        output_hdca = self._run_filter_failed(history_id, input_hdca)
        target_history_id = self.dataset_populator.new_history()
        # outputs are copied before their inputs, so the copies' hids can't match the originals'
        copied_hid = {}
        for hda in (unrelated_hda, output_hda, input_hda):
            copy_response = self._post(
                f"histories/{target_history_id}/contents", {"source": "hda", "content": hda["id"]}, json=True
            )
            self._assert_status_code_is(copy_response, 200)
            copied_hid[hda["hid"]] = copy_response.json()["hid"]
        for hdca in (output_hdca, input_hdca):
            copy_response = self.dataset_collection_populator.copy_collection(target_history_id, hdca["id"])
            copied_hid[hdca["hid"]] = copy_response.json()["hid"]

        related_pairs = [(input_hda["hid"], output_hda["hid"]), (input_hdca["hid"], output_hdca["hid"])]
        for input_hid, output_hid in related_pairs:
            assert input_hid < output_hid and copied_hid[input_hid] > copied_hid[output_hid]
            expected = sorted([copied_hid[input_hid], copied_hid[output_hid]])
            for hid in (input_hid, output_hid):
                assert self._related_hids(target_history_id, copied_hid[hid]) == expected
        unrelated_copy_hid = copied_hid[unrelated_hda["hid"]]
        assert self._related_hids(target_history_id, unrelated_copy_hid) == [unrelated_copy_hid]

    @skip_without_tool("cat_data_and_sleep")
    def test_index_filter_by_related_items_jobs_on_copies(self, history_id):
        input_hda = self.dataset_populator.new_dataset(history_id)
        output_hid = self._run_cat(history_id, input_hda)["hid"]
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]
        copied_input_hda = self.dataset_populator.get_history_dataset_details(copied_history_id, hid=input_hda["hid"])
        new_output_hid = self._run_cat(copied_history_id, copied_input_hda)["hid"]
        copy_of_copy_history_id = self.dataset_populator.copy_history(copied_history_id).json()["id"]

        expected = {
            input_hda["hid"]: sorted([input_hda["hid"], output_hid, new_output_hid]),
            output_hid: sorted([input_hda["hid"], output_hid]),
            new_output_hid: sorted([input_hda["hid"], new_output_hid]),
        }
        for related_history_id in (copied_history_id, copy_of_copy_history_id):
            for hid, related in expected.items():
                assert self._related_hids(related_history_id, hid) == related
        # jobs run on a copy don't show up in the original history
        assert self._related_hids(history_id, input_hda["hid"]) == sorted([input_hda["hid"], output_hid])

    @skip_without_tool("cat_data_and_sleep")
    @skip_without_tool("pick_value")
    def test_index_filter_by_related_items_passthrough(self, history_id):
        grandparent = self.dataset_populator.new_dataset(history_id)
        parent = self._run_cat(history_id, grandparent)
        self._run_cat(history_id, parent)
        inputs = {
            "style_cond|pick_style": "first",
            "style_cond|type_cond|param_type": "data",
            "style_cond|type_cond|pick_from_0|value": {"src": "hda", "id": parent["id"]},
        }
        run = self.dataset_populator.run_tool("pick_value", inputs, history_id)
        self.dataset_populator.wait_for_history(history_id)
        output = run["outputs"][0]
        expected = sorted([parent["hid"], output["hid"]])
        assert self._related_hids(history_id, output["hid"], visible_only=False) == expected
        assert self._related_hids(history_id, grandparent["hid"], visible_only=False) == sorted(
            [grandparent["hid"], parent["hid"]]
        )
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]
        assert self._related_hids(copied_history_id, output["hid"], visible_only=False) == expected

    @skip_without_tool("cat1")
    def test_index_filter_by_related_items_cached_job(self, history_id):
        input_hda = self.dataset_populator.new_dataset(history_id)
        inputs = {"input1": {"src": "hda", "id": input_hda["id"]}}
        original_run = self.dataset_populator.run_tool("cat1", inputs, history_id)
        self.dataset_populator.wait_for_history(history_id)
        original_output = original_run["outputs"][0]
        downstream_run = self.dataset_populator.run_tool(
            "cat1", {"input1": {"src": "hda", "id": original_output["id"]}}, history_id
        )
        self.dataset_populator.wait_for_history(history_id)
        cached_run = self.dataset_populator.run_tool("cat1", inputs, history_id, use_cached_job=True)
        self.dataset_populator.wait_for_history(history_id)
        cached_job = self.dataset_populator.get_job_details(cached_run["jobs"][0]["id"], full=True).json()
        assert cached_job["copied_from_job_id"] == original_run["jobs"][0]["id"]
        cached_output = cached_run["outputs"][0]
        expected = sorted([input_hda["hid"], cached_output["hid"]])
        assert self._related_hids(history_id, cached_output["hid"], visible_only=False) == expected
        downstream = downstream_run["outputs"][0]
        assert self._related_hids(history_id, downstream["hid"], visible_only=False) == sorted(
            [original_output["hid"], downstream["hid"]]
        )
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]
        assert self._related_hids(copied_history_id, cached_output["hid"], visible_only=False) == expected

    @skip_without_tool("__FILTER_FAILED_DATASETS__")
    @skip_without_tool("cat_data_and_sleep")
    def test_index_filter_by_related_collections_including_hidden_items(self, history_id):
        input_hdca = self._new_list(history_id)
        unrelated_hdca = self._new_list(history_id)
        run = self.dataset_populator.run_tool(
            "__FILTER_FAILED_DATASETS__", {"input": {"src": "hdca", "id": input_hdca["id"]}}, history_id
        )
        self.dataset_populator.wait_for_history(history_id)
        output_hdca = run["output_collections"][0]
        output_hids = [output["hid"] for output in run["outputs"]]
        expected = sorted([input_hdca["hid"], output_hdca["hid"], *output_hids])
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]
        for related_history_id in (history_id, copied_history_id):
            assert self._related_hids(related_history_id, input_hdca["hid"], visible_only=False) == expected
            assert self._related_hids(related_history_id, unrelated_hdca["hid"], visible_only=False) == [
                unrelated_hdca["hid"]
            ]
            assert self._related_hids(related_history_id, output_hdca["hid"]) == sorted(
                [input_hdca["hid"], output_hdca["hid"]]
            )
        collection = self.dataset_populator.get_history_collection_details(history_id, content_id=input_hdca["id"])
        element = collection["elements"][0]["object"]
        output = self._run_cat(history_id, element)
        expected_element_hids = sorted([element["hid"], output["hid"]])
        # The filter tool's hidden outputs share the input elements' data, but belong to another job.
        assert self._related_hids(history_id, output["hid"], visible_only=False) == expected_element_hids
        copied_history_id = self.dataset_populator.copy_history(history_id).json()["id"]
        assert self._related_hids(copied_history_id, output["hid"], visible_only=False) == expected_element_hids

    def _related_hids(self, history_id: str, hid: int, visible_only: bool = True) -> list[int]:
        url = f"histories/{history_id}/contents?v=dev&q=related&qv={hid}"
        if visible_only:
            url += "&q=visible&qv=true"
        response = self._get(url)
        self._assert_status_code_is(response, 200)
        return sorted(c["hid"] for c in response.json())

    def _run_cat(self, history_id: str, hda: dict) -> dict:
        run_response = self.dataset_populator.run_tool(
            "cat_data_and_sleep", {"input1": {"src": "hda", "id": hda["id"]}, "sleep_time": 0}, history_id
        )
        self.dataset_populator.wait_for_history(history_id)
        return run_response["outputs"][0]

    def _new_list(self, history_id: str) -> dict:
        return self.dataset_collection_populator.create_list_in_history(history_id, wait=True).json()["outputs"][0]

    def _run_filter_failed(self, history_id: str, hdca: dict) -> dict:
        run_response = self.dataset_populator.run_tool(
            "__FILTER_FAILED_DATASETS__", {"input": {"src": "hdca", "id": hdca["id"]}}, history_id
        )
        self.dataset_populator.wait_for_history(history_id)
        return run_response["output_collections"][0]

    def test_elements_datatypes_field(self, history_id):
        collection_name = "homogeneous"
        expected_datatypes = ["txt"]
        elements = [  # List with all elements of txt datatype (homogeneous)
            {"name": "test1", "src": "pasted", "paste_content": "abc", "ext": "txt"},
            {"name": "test2", "src": "pasted", "paste_content": "abc", "ext": "txt"},
        ]
        self._upload_collection_list_with_elements(history_id, collection_name, elements)
        self._assert_collection_has_expected_elements_datatypes(history_id, collection_name, expected_datatypes)

        collection_name = "heterogeneous"
        expected_datatypes = ["txt", "tabular"]
        elements = [  # List with txt and tabular datatype (heterogeneous)
            {"name": "test2", "src": "pasted", "paste_content": "abc", "ext": "txt"},
            {"name": "test3", "src": "pasted", "paste_content": "a,b,c\n", "ext": "tabular"},
        ]
        self._upload_collection_list_with_elements(history_id, collection_name, elements)
        self._assert_collection_has_expected_elements_datatypes(history_id, collection_name, expected_datatypes)

    def _upload_collection_list_with_elements(self, history_id: str, collection_name: str, elements: list[Any]):
        create_homogeneous_response = self.dataset_collection_populator.upload_collection(
            history_id, "list", elements=elements, name=collection_name, wait=True
        )
        self._assert_status_code_is_ok(create_homogeneous_response)

    def _assert_collection_has_expected_elements_datatypes(self, history_id, collection_name, expected_datatypes):
        contents_response = self._get(
            f"histories/{history_id}/contents?v=dev&view=detailed&q=name-eq&qv={collection_name}"
        )
        self._assert_status_code_is(contents_response, 200)
        collection = contents_response.json()[0]
        assert sorted(collection["elements_datatypes"]) == sorted(expected_datatypes)

    def test_index_filter_by_extension(self, history_id):
        self.dataset_populator.new_dataset(history_id, file_type="bed", wait=True)
        self.dataset_populator.new_dataset(history_id, file_type="bed", wait=True)
        self.dataset_populator.new_dataset(history_id, file_type="tabular", wait=True)
        self.dataset_populator.new_dataset(history_id, file_type="txt", wait=True)

        # extension-eq (single value): only matching HDAs
        response = self._get(f"histories/{history_id}/contents?v=dev&q=extension-eq&qv=bed").json()
        bed_ids = {item["id"] for item in response}
        assert len(bed_ids) == 2

        # extension-in (multiple values, comma-separated)
        response = self._get(f"histories/{history_id}/contents?v=dev&q=extension-in&qv=bed,tabular").json()
        ids = {item["id"] for item in response}
        assert len(ids) == 3

    def test_index_filter_collections_by_extension(self, history_id):
        all_bed = [
            {"name": "a", "src": "pasted", "paste_content": "chr1\t1\t10", "ext": "bed"},
            {"name": "b", "src": "pasted", "paste_content": "chr1\t1\t10", "ext": "bed"},
        ]
        self._upload_collection_list_with_elements(history_id, "all_bed", all_bed)
        mixed = [
            {"name": "a", "src": "pasted", "paste_content": "chr1\t1\t10", "ext": "bed"},
            {"name": "b", "src": "pasted", "paste_content": "abc", "ext": "txt"},
        ]
        self._upload_collection_list_with_elements(history_id, "mixed", mixed)
        all_txt = [
            {"name": "a", "src": "pasted", "paste_content": "abc", "ext": "txt"},
            {"name": "b", "src": "pasted", "paste_content": "abc", "ext": "txt"},
        ]
        self._upload_collection_list_with_elements(history_id, "all_txt", all_txt)

        # extension-eq matches only the all-bed collection (mixed has a non-bed leaf)
        response = self._get(
            f"histories/{history_id}/contents?v=dev"
            "&q=history_content_type-eq&qv=dataset_collection"
            "&q=extension-eq&qv=bed"
        ).json()
        names = {c["name"] for c in response}
        assert names == {"all_bed"}, names

        # extension-in with bed + txt accepts both the bed and txt collections AND the mixed
        # collection (all of its leaves are within the acceptable set).
        response = self._get(
            f"histories/{history_id}/contents?v=dev"
            "&q=history_content_type-eq&qv=dataset_collection"
            "&q=extension-in&qv=bed,txt"
        ).json()
        names = {c["name"] for c in response}
        assert names == {"all_bed", "mixed", "all_txt"}, names

    def test_index_filter_by_name_unique_sentinel(self, history_id):
        """Real-DB integration coverage for ``History.paginated_active_visible_datasets``
        name-search path — a unique sentinel name must return exactly one HDA
        (no substring leakage).
        """
        for i in range(20):
            self.dataset_populator.new_dataset(history_id, name=f"Sample {i}", wait=True)
        sentinel = "unique-zebra-xyz"
        self.dataset_populator.new_dataset(history_id, name=sentinel, wait=True)

        response = self._get(f"histories/{history_id}/contents?v=dev&q=name-contains&qv=zebra").json()
        assert len(response) == 1, response
        assert response[0]["name"] == sentinel

    def test_index_filter_by_hid_exact(self, history_id):
        """``q=hid-eq`` returns the HDA with the requested hid — covers the
        numeric branch of ``paginated_active_visible_datasets.search``.
        """
        for i in range(5):
            self.dataset_populator.new_dataset(history_id, name=f"D{i}", wait=True)

        response = self._get(f"histories/{history_id}/contents?v=dev&q=hid-eq&qv=3").json()
        assert len(response) == 1, response
        assert response[0]["hid"] == 3

    def test_index_filter_collections_by_extension_nested(self, history_id):
        """Depth-arbitrary regression test for the ``extension`` HDCA filter
        (recursive CTE in ``History._hdca_leaf_hda_descendants_cte``). A
        ``list:paired`` collection nests one level deeper than a flat list —
        verify the recursive walk still catches non-matching leaves.
        """
        all_bed_response = self.dataset_collection_populator.upload_collection(
            history_id,
            "list:paired",
            elements=[
                {
                    "name": "p0",
                    "elements": [
                        {"src": "pasted", "paste_content": "chr1\t1\t10", "name": "forward", "ext": "bed"},
                        {"src": "pasted", "paste_content": "chr1\t1\t10", "name": "reverse", "ext": "bed"},
                    ],
                },
            ],
            name="lp_all_bed",
            wait=True,
        )
        self._assert_status_code_is_ok(all_bed_response)
        mixed_response = self.dataset_collection_populator.upload_collection(
            history_id,
            "list:paired",
            elements=[
                {
                    "name": "p0",
                    "elements": [
                        {"src": "pasted", "paste_content": "chr1\t1\t10", "name": "forward", "ext": "bed"},
                        {"src": "pasted", "paste_content": "abc", "name": "reverse", "ext": "txt"},
                    ],
                },
            ],
            name="lp_mixed",
            wait=True,
        )
        self._assert_status_code_is_ok(mixed_response)

        response = self._get(
            f"histories/{history_id}/contents?v=dev"
            "&q=history_content_type-eq&qv=dataset_collection"
            "&q=extension-eq&qv=bed"
        ).json()
        names = {c["name"] for c in response}
        assert names == {"lp_all_bed"}, names

    @skip_without_tool("cat1")
    def test_cannot_run_tools_on_immutable_histories(self, history_id):
        create_response = self.dataset_collection_populator.create_pair_in_history(
            history_id, contents=["123", "456"], wait=True
        )
        hdca_id = create_response.json()["outputs"][0]["id"]
        inputs = {
            "input1": {"batch": True, "values": [{"src": "hdca", "id": hdca_id}]},
        }

        # once we purge the history, it becomes immutable
        self.dataset_populator.purge_history(history_id)

        with self.assertRaisesRegex(AssertionError, "History is immutable"):
            self.dataset_populator.run_tool("cat1", inputs=inputs, history_id=history_id)

    def test_cannot_update_dataset_collection_on_immutable_history(self, history_id):
        hdca = self._create_pair_collection(history_id)

        # once we purge the history, it becomes immutable
        self.dataset_populator.purge_history(history_id)

        body = dict(name="newnameforpair")
        update_response = self._put(
            f"histories/{history_id}/contents/dataset_collections/{hdca['id']}", data=body, json=True
        )
        self._assert_status_code_is(update_response, 403)
        assert update_response.json()["err_msg"] == "History is immutable"

    def test_cannot_update_dataset_on_immutable_history(self, history_id):
        hda1 = self._wait_for_new_hda(history_id)

        # once we purge the history, it becomes immutable
        self.dataset_populator.purge_history(history_id)

        update_response = self._update(history_id, hda1["id"], dict(name="Updated Name"))
        self._assert_status_code_is(update_response, 403)
        assert update_response.json()["err_msg"] == "History is immutable"

    def test_contents_from_store_async_accepts_only_web_links(self, history_id):
        for payload in (
            {"store_content_uri": "/tmp/store.tgz"},
            {"store_content_uri": "file:///tmp/store.tgz"},
            {"store_content_uri": "gxfiles://test/store.tgz"},
            {"store_dict": {}},
        ):
            response = self._post(f"histories/{history_id}/contents_from_store_async", payload, json=True)
            self._assert_status_code_is(response, 403)
        response = self._post(f"histories/{history_id}/contents_from_store_async", {}, json=True)
        self._assert_status_code_is(response, 400)

    def test_contents_from_store_async_refuses_a_private_address(self, history_id):
        response = self._post(
            f"histories/{history_id}/contents_from_store_async",
            {"store_content_uri": "http://10.0.0.1/store.tgz"},
            json=True,
        )
        self._assert_status_code_is(response, 403)

    def test_contents_from_store_async_needs_a_history_you_can_change(self):
        with self._different_user():
            other_history_id = self.dataset_populator.new_history()
        response = self._post(
            f"histories/{other_history_id}/contents_from_store_async",
            {"store_content_uri": "https://example.org/store.tgz"},
            json=True,
        )
        self._assert_status_code_is(response, 403)


class TestHistoryContentsApiBulkOperation(ApiTestCase):
    """
    Test the `/api/histories/{history_id}/contents/bulk` endpoint and the new
    `count` special view for `/api/histories/{history_id}/contents?v=dev`
    """

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    def test_explicit_items_selection(self):
        with self.dataset_populator.test_history() as history_id:
            datasets_ids, collection_ids, history_contents = self._create_test_history_contents(history_id)

            # Hide 2 collections and 3 datasets, 5 in total
            payload = {
                "operation": "hide",
                "items": [
                    {
                        "id": datasets_ids[0],
                        "history_content_type": "dataset",
                    },
                    {
                        "id": collection_ids[0],
                        "history_content_type": "dataset_collection",
                    },
                    {
                        "id": datasets_ids[1],
                        "history_content_type": "dataset",
                    },
                    {
                        "id": collection_ids[1],
                        "history_content_type": "dataset_collection",
                    },
                    {
                        "id": datasets_ids[2],
                        "history_content_type": "dataset",
                    },
                ],
            }
            expected_hidden_item_ids = [item["id"] for item in payload["items"]]
            expected_hidden_item_count = len(expected_hidden_item_ids)
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            history_contents = self._get_history_contents(history_id)
            hidden_items = self._get_hidden_items_from_history_contents(history_contents)

            self._assert_bulk_success(bulk_operation_result, expected_hidden_item_count)
            assert len(hidden_items) == expected_hidden_item_count
            for item in hidden_items:
                assert item["id"] in expected_hidden_item_ids

    def test_dynamic_query_selection(self):
        with self.dataset_populator.test_history() as history_id:
            _, collection_ids, history_contents = self._create_test_history_contents(history_id)

            # Hide all collections using query
            payload = {"operation": "hide"}
            query = "q=history_content_type-eq&qv=dataset_collection"
            bulk_operation_result = self._apply_bulk_operation(history_id, payload, query)
            history_contents = self._get_history_contents(history_id)
            hidden_items = self._get_hidden_items_from_history_contents(history_contents)

            self._assert_bulk_success(bulk_operation_result, len(collection_ids))
            assert len(hidden_items) == len(collection_ids)
            for item in hidden_items:
                assert item["id"] in collection_ids

    def test_bulk_operations(self):
        with self.dataset_populator.test_history() as history_id:
            datasets_ids, collection_ids, history_contents = self._create_test_history_contents(history_id)

            # Hide all datasets using query
            payload = {"operation": "hide"}
            query = "q=history_content_type-eq&qv=dataset"
            bulk_operation_result = self._apply_bulk_operation(history_id, payload, query)
            history_contents = self._get_history_contents(history_id)
            hidden_items = self._get_hidden_items_from_history_contents(history_contents)
            self._assert_bulk_success(bulk_operation_result, len(datasets_ids))
            assert len(hidden_items) == len(datasets_ids)

            # Unhide datasets_ids[0] and datasets_ids[3]
            payload = {
                "operation": "unhide",
                "items": [
                    {
                        "id": datasets_ids[0],
                        "history_content_type": "dataset",
                    },
                    {
                        "id": datasets_ids[3],
                        "history_content_type": "dataset",
                    },
                ],
            }
            expected_unhidden_count = len(payload["items"])
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            history_contents = self._get_history_contents(history_id)
            self._assert_bulk_success(bulk_operation_result, expected_unhidden_count)
            for item in history_contents:
                if item["id"] in [datasets_ids[0], datasets_ids[3]]:
                    assert item["visible"] is True

            # Delete all hidden datasets (total dataset - 2 previously unhidden)
            expected_hidden_item_count = len(datasets_ids) - expected_unhidden_count
            payload = {"operation": "delete"}
            query = "q=history_content_type-eq&qv=dataset&q=visible&qv=False"
            bulk_operation_result = self._apply_bulk_operation(history_id, payload, query)
            history_contents = self._get_history_contents(history_id)
            hidden_items = self._get_hidden_items_from_history_contents(history_contents)
            self._assert_bulk_success(bulk_operation_result, expected_hidden_item_count)
            for item in hidden_items:
                assert item["deleted"] is True

            # Undelete all items in history
            payload = {
                "operation": "undelete",
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            history_contents = self._get_history_contents(history_id)
            self._assert_bulk_success(bulk_operation_result, len(history_contents))
            for item in history_contents:
                assert item["deleted"] is False

            # Purge datasets_ids[0] and collection_ids[0]
            payload = {
                "operation": "purge",
                "items": [
                    {
                        "id": datasets_ids[0],
                        "history_content_type": "dataset",
                    },
                    {
                        "id": collection_ids[0],
                        "history_content_type": "dataset_collection",
                    },
                ],
            }
            expected_purged_count = len(payload["items"])
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            history_contents = self._get_history_contents(history_id)
            self._assert_bulk_success(bulk_operation_result, expected_purged_count)
            purged_dataset = self._get_dataset_with_id_from_history_contents(history_contents, datasets_ids[0])
            self.dataset_populator.wait_for_purge(history_id=history_id, content_id=purged_dataset["id"])
            assert purged_dataset["deleted"] is True
            purged_collection = self._get_collection_with_id_from_history_contents(history_contents, collection_ids[0])
            # collections don't have a `purged` attribute but they should be marked deleted on purge
            assert purged_collection["deleted"] is True

            # Un-deleting a purged dataset should not have any effect and raise an error
            payload = {
                "operation": "undelete",
                "items": [
                    {
                        "id": datasets_ids[0],
                        "history_content_type": "dataset",
                    },
                ],
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            history_contents = self._get_history_contents(history_id)
            assert bulk_operation_result["success_count"] == 0
            assert len(bulk_operation_result["errors"]) == 1
            error = bulk_operation_result["errors"][0]
            assert error["item"]["id"] == datasets_ids[0]
            purged_dataset = self._get_dataset_with_id_from_history_contents(history_contents, datasets_ids[0])
            assert purged_dataset["deleted"] is True
            assert purged_dataset["purged"] is True

    def test_purging_collection_should_purge_contents(self):
        with self.dataset_populator.test_history() as history_id:
            datasets_ids, collection_ids, history_contents = self._create_test_history_contents(history_id)

            # Purge all collections
            payload = {"operation": "purge"}
            query = "q=history_content_type-eq&qv=dataset_collection"
            bulk_operation_result = self._apply_bulk_operation(history_id, payload, query)
            history_contents = self._get_history_contents(history_id)
            self._assert_bulk_success(bulk_operation_result, len(collection_ids))
            for item in history_contents:
                assert item["deleted"] is True
                if item["history_content_type"] == "dataset":
                    self.dataset_populator.wait_for_purge(history_id=history_id, content_id=item["id"])

            history_contents = self._get_history_contents(
                history_id, "?v=dev&keys=id,history_content_type,element_count,elements_purged"
            )
            for collection_id in collection_ids:
                listed = self._get_collection_with_id_from_history_contents(history_contents, collection_id)
                assert listed["elements_purged"] == listed["element_count"]
                hdca = self.dataset_populator.get_history_collection_details(history_id, content_id=collection_id)
                assert hdca["elements_deleted"] == hdca["element_count"]
                assert hdca["elements_purged"] == hdca["element_count"]
                # purged datasets keep their state, so the client can compare against the state counts
                assert sum(hdca["elements_states"].values()) == hdca["element_count"]

    def test_deleting_collection_should_delete_contents(self):
        with self.dataset_populator.test_history() as history_id:
            num_expected_datasets = 2
            # Create collection and datasets
            collection_ids = self._create_collection_in_history(history_id, num_collections=1)
            original_collection_id = collection_ids[0]
            # Check datasets are hidden and not deleted
            history_contents = self._get_history_contents(history_id)
            datasets = list(filter(lambda item: item["history_content_type"] == "dataset", history_contents))
            assert len(datasets) == num_expected_datasets
            for dataset in datasets:
                assert dataset["deleted"] is False
                assert dataset["visible"] is False

            # Delete the collection
            payload = {
                "operation": "delete",
                "items": [
                    {
                        "id": original_collection_id,
                        "history_content_type": "dataset_collection",
                    },
                ],
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, 1)

            # We expect the original collection and the datasets to be deleted
            num_expected_history_contents = num_expected_datasets + 1

            history_contents = self._get_history_contents(history_id)
            assert len(history_contents) == num_expected_history_contents
            for item in history_contents:
                assert item["deleted"] is True

            hdca = self.dataset_populator.get_history_collection_details(history_id, content_id=original_collection_id)
            assert hdca["elements_deleted"] == num_expected_datasets
            assert hdca["elements_purged"] == 0

    def test_partially_purged_nested_collection_counts(self):
        with self.dataset_populator.test_history() as history_id:
            pair = [
                {"src": "pasted", "paste_content": "TestData123", "name": "forward"},
                {"src": "pasted", "paste_content": "TestData123", "name": "reverse"},
            ]
            fetch_response = self.dataset_collection_populator.upload_collection(
                history_id,
                "list:paired",
                elements=[{"name": "test0", "elements": pair}, {"name": "test1", "elements": pair}],
                wait=True,
            )
            hdca = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
            purged_id = hdca["elements"][0]["object"]["elements"][0]["object"]["id"]
            deleted_id = hdca["elements"][1]["object"]["elements"][0]["object"]["id"]
            self.dataset_populator.delete_dataset(history_id, purged_id, purge=True, wait_for_purge=True)
            self.dataset_populator.delete_dataset(history_id, deleted_id)

            hdca = self.dataset_populator.get_history_collection_details(history_id, content_id=hdca["id"])
            assert hdca["elements_deleted"] == 2
            assert hdca["elements_purged"] == 1
            subcollections = [element["object"] for element in hdca["elements"]]
            assert [(c["elements_deleted"], c["elements_purged"]) for c in subcollections] == [(1, 1), (1, 0)]

            history_contents = self._get_history_contents(
                history_id, "?v=dev&keys=id,history_content_type,elements_deleted,elements_purged"
            )
            listed = self._get_collection_with_id_from_history_contents(history_contents, hdca["id"])
            assert (listed["elements_deleted"], listed["elements_purged"]) == (2, 1)

    @requires_new_user
    def test_only_owner_can_apply_bulk_operations(self):
        with self.dataset_populator.test_history() as history_id:
            self._create_test_history_contents(history_id)

            with self._different_user():
                payload = {"operation": "hide"}
                bulk_operation_result = self._apply_bulk_operation(history_id, payload, expected_status_code=403)
                assert bulk_operation_result["err_msg"]

    def test_bulk_tag_changes(self):
        with self.dataset_populator.test_history() as history_id:
            _, collection_ids, history_contents = self._create_test_history_contents(history_id)

            expected_tags = ["cool_tag", "tag01"]
            # Add same tag to all items
            payload = {
                "operation": "add_tags",
                "params": {
                    "type": "add_tags",
                    "tags": expected_tags,
                },
            }
            expected_success_count = len(history_contents)
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, expected_success_count)
            history_contents = self._get_history_contents(history_id)
            for item in history_contents:
                for expected_tag in expected_tags:
                    assert expected_tag in item["tags"]

            # Remove tag from all collections
            payload = {
                "operation": "remove_tags",
                "params": {
                    "type": "remove_tags",
                    "tags": expected_tags,
                },
            }
            query = "q=history_content_type-eq&qv=dataset_collection"
            expected_success_count = len(collection_ids)
            bulk_operation_result = self._apply_bulk_operation(history_id, payload, query)
            self._assert_bulk_success(bulk_operation_result, expected_success_count)
            history_contents = self._get_history_contents(history_id)
            for item in history_contents:
                if item["history_content_type"] == "dataset_collection":
                    assert not item["tags"]
                else:
                    for expected_tag in expected_tags:
                        assert expected_tag in item["tags"]

    @requires_celery
    def test_bulk_dbkey_change(self):
        with self.dataset_populator.test_history() as history_id:
            _, _, history_contents = self._create_test_history_contents(history_id)

            expected_dbkey = "apiMel3"
            # Change dbkey of all items
            payload = {
                "operation": "change_dbkey",
                "params": {
                    "type": "change_dbkey",
                    "dbkey": expected_dbkey,
                },
            }
            # All items should succeed
            expected_success_count = len(history_contents)
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, expected_success_count)
            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=dbkey")
            for item in history_contents:
                if item["history_content_type"] == "dataset":
                    assert item["dbkey"] == expected_dbkey

    @requires_celery
    def test_bulk_dbkey_change_dataset_collection(self):
        with self.dataset_populator.test_history() as history_id:
            _, collection_ids, history_contents = self._create_test_history_contents(history_id)

            expected_dbkey = "apiMel3"
            # Change dbkey of all items
            payload = {
                "operation": "change_dbkey",
                "params": {
                    "type": "change_dbkey",
                    "dbkey": expected_dbkey,
                },
            }
            # All items should succeed
            expected_success_count = len(collection_ids)
            query = "q=history_content_type-eq&qv=dataset_collection"
            bulk_operation_result = self._apply_bulk_operation(history_id, payload, query)
            self._assert_bulk_success(bulk_operation_result, expected_success_count)
            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=dbkey")
            # now verify that datasets within collections have the expected dbkey
            for item in history_contents:
                if item["history_content_type"] == "dataset":
                    assert item["dbkey"] == expected_dbkey

    def test_bulk_datatype_change(self):
        with self.dataset_populator.test_history() as history_id:
            num_datasets = 3
            dataset_ids = []
            for _ in range(num_datasets):
                hda_id = self.dataset_populator.new_dataset(history_id)["id"]
                dataset_ids.append(hda_id)

            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=extension,data_type,metadata")
            for item in history_contents:
                assert item["extension"] == "txt"
                assert item["data_type"] == "galaxy.datatypes.data.Text"
                assert "metadata_column_names" not in item

            self.dataset_populator.wait_for_history_jobs(history_id)

            expected_datatype = "tabular"
            # Change datatype of all datasets
            payload = {
                "operation": "change_datatype",
                "params": {
                    "type": "change_datatype",
                    "datatype": expected_datatype,
                },
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, expected_success_count=num_datasets)

            # Wait for celery tasks to finish
            self.dataset_populator.wait_for_history(history_id)

            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=extension,data_type,metadata")
            for item in history_contents:
                assert item["extension"] == "tabular"
                assert item["data_type"] == "galaxy.datatypes.tabular.Tabular"
                assert "metadata_column_names" in item

    def test_bulk_datatype_change_collection(self):
        with self.dataset_populator.test_history() as history_id:
            _, collection_ids, history_contents = self._create_test_history_contents(history_id)

            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=extension,data_type,metadata")
            original_collection_update_times = []
            for item in history_contents:
                if item["history_content_type"] == "dataset":
                    assert item["extension"] == "txt"
                    assert item["data_type"] == "galaxy.datatypes.data.Text"
                    assert "metadata_column_names" not in item
                if item["history_content_type"] == "dataset_collection":
                    original_collection_update_times.append(item["update_time"])

            expected_datatype = "tabular"
            # Change datatype of all datasets
            payload = {
                "operation": "change_datatype",
                "params": {
                    "type": "change_datatype",
                    "datatype": expected_datatype,
                },
            }
            bulk_operation_result = self._apply_bulk_operation(
                history_id, payload, query="q=history_content_type-eq&qv=dataset_collection"
            )
            self._assert_bulk_success(bulk_operation_result, expected_success_count=len(collection_ids))

            # Wait for celery tasks to finish
            self.dataset_populator.wait_for_history(history_id)

            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=extension,data_type,metadata")
            for item in history_contents:
                if item["history_content_type"] == "dataset":
                    assert item["extension"] == "tabular"
                    assert item["data_type"] == "galaxy.datatypes.tabular.Tabular"
                    assert "metadata_column_names" in item

            # The collection's update_time is touched by the last task in the chain, after the datasets change.
            def collection_update_times_changed():
                history_contents = self._get_history_contents(history_id, query="?v=dev&keys=update_time")
                update_times = [
                    item["update_time"]
                    for item in history_contents
                    if item["history_content_type"] == "dataset_collection"
                ]
                return update_times != original_collection_update_times or None

            wait_on(collection_update_times_changed, "collection update times to change", timeout=30)

    def test_bulk_datatype_change_should_skip_set_metadata_on_deferred_data(self):
        with self.dataset_populator.test_history() as history_id:
            details = self.dataset_populator.create_deferred_hda(
                history_id, "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed", ext="bed"
            )
            assert details["state"] == "deferred"
            assert details["extension"] == "bed"
            assert details["data_type"] == "galaxy.datatypes.interval.Bed"
            assert "metadata_columns" in details
            assert "metadata_delimiter" in details
            assert "metadata_comment_lines" in details

            new_datatype = "txt"
            payload = {
                "operation": "change_datatype",
                "params": {
                    "type": "change_datatype",
                    "datatype": new_datatype,
                },
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, expected_success_count=1)

            history_contents = self._get_history_contents(history_id, query="?v=dev&view=detailed")
            for item in history_contents:
                assert item["state"] == "deferred"
                assert item["extension"] == "txt"
                assert item["data_type"] == "galaxy.datatypes.data.Text"
                # It should discard old metadata
                assert "metadata_columns" not in item
                assert "metadata_delimiter" not in item
                assert "metadata_comment_lines" not in item

    @skip_without_tool("cat_data_and_sleep")
    def test_bulk_datatype_change_errors(self):
        with self.dataset_populator.test_history() as history_id:
            num_datasets = 3
            dataset_ids = []
            for _ in range(num_datasets):
                hda_id = self.dataset_populator.new_dataset(history_id)["id"]
                dataset_ids.append(hda_id)
            self.dataset_populator.wait_for_history_jobs(history_id)

            # Run tool on last dataset
            input_hda_id = hda_id
            inputs = {
                "input1": {"src": "hda", "id": input_hda_id},
                "sleep_time": 10,
            }
            run_response = self.dataset_populator.run_tool_raw(
                "cat_data_and_sleep",
                inputs,
                history_id,
            )
            output_hda_id = run_response.json()["outputs"][0]["id"]
            num_datasets += 1  # the new output dataset

            dataset_ids_in_use = [input_hda_id, output_hda_id]

            expected_datatype = "tabular"
            # Change datatype of all datasets (4 in total)
            payload = {
                "operation": "change_datatype",
                "params": {
                    "type": "change_datatype",
                    "datatype": expected_datatype,
                },
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            # First 2 datasets are ok
            assert bulk_operation_result["success_count"] == 2
            # Last 2 are in use (input and output) and must fail
            assert len(bulk_operation_result["errors"]) == 2
            for error in bulk_operation_result["errors"]:
                assert error["item"]["id"] in dataset_ids_in_use

    def test_bulk_datatype_change_refused_for_purged_dataset(self):
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, wait=True)
            self.dataset_populator.delete_dataset(history_id, hda["id"], purge=True, wait_for_purge=True)
            payload = {
                "operation": "change_datatype",
                "items": [{"id": hda["id"], "history_content_type": "dataset"}],
                "params": {"type": "change_datatype", "datatype": "tabular"},
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            assert bulk_operation_result["success_count"] == 0
            assert bulk_operation_result["errors"] == [
                {
                    "item": {"id": hda["id"], "history_content_type": "dataset"},
                    "error": "Cannot change the datatype of a purged dataset.",
                }
            ]
            details = self.dataset_populator.get_history_dataset_details(history_id, content_id=hda["id"])
            assert details["extension"] == "txt"

    def test_bulk_datatype_change_collection_skips_purged_element(self):
        with self.dataset_populator.test_history() as history_id:
            collection_id = self._create_collection_in_history(history_id)[0]
            collection = self.dataset_populator.get_history_collection_details(history_id, content_id=collection_id)
            forward_id, reverse_id = (element["object"]["id"] for element in collection["elements"])
            self.dataset_populator.delete_dataset(history_id, reverse_id, purge=True, wait_for_purge=True)
            payload = {
                "operation": "change_datatype",
                "items": [{"id": collection_id, "history_content_type": "dataset_collection"}],
                "params": {"type": "change_datatype", "datatype": "tabular"},
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, expected_success_count=1)
            self.dataset_populator.wait_for_history(history_id)
            forward = self.dataset_populator.get_history_dataset_details(history_id, content_id=forward_id)
            reverse = self.dataset_populator.get_history_dataset_details(history_id, content_id=reverse_id, wait=False)
            assert (forward["state"], forward["extension"]) == ("ok", "tabular")
            assert (reverse["state"], reverse["extension"]) == ("ok", "txt")

    def test_bulk_datatype_change_collection_with_element_in_use_changes_no_element(self):
        with self.dataset_populator.test_history() as history_id:
            collection_id = self._create_collection_in_history(history_id)[0]
            collection = self.dataset_populator.get_history_collection_details(history_id, content_id=collection_id)
            forward_id, reverse_id = (element["object"]["id"] for element in collection["elements"])
            self.dataset_populator.run_tool_raw(
                "cat_data_and_sleep", {"input1": {"src": "hda", "id": reverse_id}, "sleep_time": 10}, history_id
            )
            payload = {
                "operation": "change_datatype",
                "items": [{"id": collection_id, "history_content_type": "dataset_collection"}],
                "params": {"type": "change_datatype", "datatype": "tabular"},
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            assert bulk_operation_result["success_count"] == 0
            assert [error["item"]["id"] for error in bulk_operation_result["errors"]] == [collection_id]
            forward = self.dataset_populator.get_history_dataset_details(history_id, content_id=forward_id, wait=False)
            assert (forward["state"], forward["extension"]) == ("ok", "txt")

    def test_bulk_datatype_change_auto(self):
        with self.dataset_populator.test_history() as history_id:
            tabular_contents = "1\t2\t3\na\tb\tc\n"
            dataset_ids = [
                self.dataset_populator.new_dataset(history_id, content=tabular_contents)["id"],
                self.dataset_populator.new_dataset(history_id, content=tabular_contents)["id"],
            ]
            self.dataset_populator.wait_for_history_jobs(history_id)

            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=extension,data_type,metadata")
            for item in history_contents:
                assert item["extension"] == "txt"
                assert item["data_type"] == "galaxy.datatypes.data.Text"
                assert "metadata_delimiter" not in item

            # Change datatype of all datasets to auto
            payload = {
                "operation": "change_datatype",
                "params": {
                    "type": "change_datatype",
                    "datatype": "auto",
                },
            }
            bulk_operation_result = self._apply_bulk_operation(history_id, payload)
            self._assert_bulk_success(bulk_operation_result, expected_success_count=len(dataset_ids))

            # Wait for celery tasks to finish
            self.dataset_populator.wait_for_history(history_id)

            history_contents = self._get_history_contents(history_id, query="?v=dev&keys=extension,data_type,metadata")
            # Should be detected as `tabular` and set the metadata correctly
            for item in history_contents:
                assert item["extension"] == "tabular"
                assert item["data_type"] == "galaxy.datatypes.tabular.Tabular"
                assert "metadata_delimiter" in item
                assert item["metadata_delimiter"] == "\t"

    def test_index_returns_expected_total_matches(self):
        with self.dataset_populator.test_history() as history_id:
            datasets_ids, collection_ids, history_contents = self._create_test_history_contents(history_id)

            self._test_index_total_matches(history_id, expected_total_matches=len(history_contents))

            self._test_index_total_matches(
                history_id,
                search_query="&q=history_content_type-eq&qv=dataset_collection",
                expected_total_matches=len(collection_ids),
            )

            self._test_index_total_matches(
                history_id,
                search_query="&q=history_content_type-eq&qv=dataset",
                expected_total_matches=len(datasets_ids),
            )

    def test_index_with_stats_fails_with_non_orm_filters(self):
        with self.dataset_populator.test_history() as history_id:
            self._create_test_history_contents(history_id)

            invalid_filter_keys_with_stats = ["data_type", "annotation"]

            for filter_key in invalid_filter_keys_with_stats:
                response = self._get_contents_with_stats(
                    history_id,
                    search_query=f"&q={filter_key}-contains&qv=anything",
                )
                self._assert_status_code_is(response, 400)

    def test_index_with_stats_has_extra_serialization(self):
        expected_extra_keys_in_collections = ["elements_datatypes"]
        with self.dataset_populator.test_history() as history_id:
            self._create_collection_in_history(history_id)
            response = self._get_contents_with_stats(
                history_id,
                search_query="&q=history_content_type-eq&qv=dataset_collection",
            )
            self._assert_status_code_is(response, 200)
            contents_with_stats = response.json()
            assert contents_with_stats["contents"]
            collection = contents_with_stats["contents"][0]
            self._assert_has_keys(collection, *expected_extra_keys_in_collections)

    def _get_contents_with_stats(self, history_id: str, search_query: str = ""):
        headers = {"accept": "application/vnd.galaxy.history.contents.stats+json"}
        search_response = self._get(f"histories/{history_id}/contents?v=dev{search_query}", headers=headers)
        return search_response

    def _test_index_total_matches(self, history_id: str, expected_total_matches: int, search_query: str = ""):
        search_response = self._get_contents_with_stats(history_id, search_query)
        self._assert_status_code_is(search_response, 200)
        self._assert_total_matches_is(search_response.json(), expected_total_matches)

    def _assert_total_matches_is(self, response, expected_total_matches: int):
        assert response["stats"]
        assert response["stats"]["total_matches"]
        assert response["stats"]["total_matches"] == expected_total_matches

    def _create_test_history_contents(self, history_id) -> tuple[list[str], list[str], list[Any]]:
        """Creates 3 collections (pairs) and their corresponding datasets (6 in total)

        Returns a tuple with the list of ids for the datasets and the collections and the
        complete history contents
        """
        num_expected_collections = 3
        num_expected_datasets = num_expected_collections * 2
        collection_ids = self._create_collection_in_history(history_id, num_expected_collections)
        history_contents = self._get_history_contents(history_id)
        datasets = filter(lambda item: item["history_content_type"] == "dataset", history_contents)
        datasets_ids = [dataset["id"] for dataset in datasets]
        assert len(history_contents) == num_expected_datasets + num_expected_collections
        assert len(datasets_ids) == num_expected_datasets
        for dataset_id in datasets_ids:
            self._put(f"histories/{history_id}/contents/{dataset_id}", {"visible": True}, json=True).json()
        # All items are visible
        history_contents = self._get_history_contents(history_id)
        for item in history_contents:
            assert item["visible"]
        return datasets_ids, collection_ids, history_contents

    def _create_collection_in_history(self, history_id, num_collections=1) -> list[str]:
        collection_ids = []
        for _ in range(num_collections):
            collection_id = self.dataset_collection_populator.create_pair_in_history(
                history_id=history_id, wait=True
            ).json()["outputs"][0]["id"]
            collection_ids.append(collection_id)
        return collection_ids

    def _get_history_contents(self, history_id: str, query: str = ""):
        return self._get(f"histories/{history_id}/contents{query}").json()

    def _get_hidden_items_from_history_contents(self, history_contents) -> list[Any]:
        return [content for content in history_contents if not content["visible"]]

    def _get_collection_with_id_from_history_contents(self, history_contents, collection_id: str) -> Any | None:
        return self._get_item_with_id_from_history_contents(history_contents, "dataset_collection", collection_id)

    def _get_dataset_with_id_from_history_contents(self, history_contents, dataset_id: str) -> Any | None:
        return self._get_item_with_id_from_history_contents(history_contents, "dataset", dataset_id)

    def _get_item_with_id_from_history_contents(
        self, history_contents, history_content_type: str, dataset_id: str
    ) -> Any | None:
        for item in history_contents:
            if item["history_content_type"] == history_content_type and item["id"] == dataset_id:
                return item
        return None

    def _apply_bulk_operation(self, history_id: str, payload, query: str = "", expected_status_code: int = 200):
        original_history_update_time = self._get_history_update_time(history_id)
        if query:
            query = f"?{query}"
        response = self._put(
            f"histories/{history_id}/contents/bulk{query}",
            data=payload,
            json=True,
        )
        self._assert_status_code_is(response, expected_status_code)
        result = response.json()

        if "err_msg" in result or result.get("success_count", 0) == 0:
            # We don't need to check the history update time if there was an error or no items were updated
            return result

        # After a successful operation, history update time should be updated so the changes can be detected by the frontend
        after_bulk_operation_history_update_time = self._get_history_update_time(history_id)
        assert after_bulk_operation_history_update_time > original_history_update_time

        return result

    def _assert_bulk_success(self, bulk_operation_result, expected_success_count: int):
        assert bulk_operation_result["success_count"] == expected_success_count, bulk_operation_result
        assert not bulk_operation_result["errors"]

    def _get_history_update_time(self, history_id: str):
        history = self._get(f"histories/{history_id}").json()
        return history.get("update_time")
