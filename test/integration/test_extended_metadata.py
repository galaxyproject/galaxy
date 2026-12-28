"""Integration tests for the Pulsar embedded runner."""

from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    LibraryPopulator,
)
from galaxy_test.driver import integration_util
from .objectstore._purged_handling import purge_while_job_running

TEST_TOOL_IDS = [
    "from_work_dir_glob",
    "job_properties",
    "multi_output",
    "multi_output_configured",
    "multi_output_assign_primary",
    "multi_output_assign_primary_ext_dbkey",
    "multi_output_recurse",
    "tool_provided_metadata_1",
    "tool_provided_metadata_2",
    "tool_provided_metadata_3",
    "tool_provided_metadata_4",
    "tool_provided_metadata_5",
    "tool_provided_metadata_6",
    "tool_provided_metadata_7",
    "tool_provided_metadata_8",
    "tool_provided_metadata_9",
    "tool_provided_metadata_10",
    "tool_provided_metadata_11",
    "tool_provided_metadata_12",
    "composite_output",
    "composite_output_tests",
    "metadata",
    "metadata_defaults",
    "metadata_bam",
    "discover_metadata_files",
    "output_format",
    "output_auto_format",
    "collection_paired_test",
    "collection_paired_structured_like",
    "collection_nested_test",
    "collection_creates_list",
    "collection_creates_dynamic_nested",
    "collection_creates_dynamic_nested_from_json",
    "collection_creates_dynamic_nested_from_json_elements",
    "implicit_conversion",
    "environment_variables",
    "all_output_types",
    "discover_sort_by",
    "create_directory_index",
]


class TestExtendedMetadataIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)
        self.library_populator = LibraryPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        config["metadata_strategy"] = "extended"
        config["tool_evaluation_strategy"] = "remote"
        config["object_store_store_by"] = "uuid"
        config["retry_metadata_internally"] = False
        config["new_user_dataset_access_role_default_private"] = True

    def test_fetch_data_hda(self):
        history_id = self.dataset_populator.new_history()
        element = dict(src="files")
        target = {
            "destination": {"type": "hdas"},
            "elements": [element],
        }
        targets = [target]
        upload_content = "abcdef"
        payload = {"history_id": history_id, "targets": targets, "__files": {"files_0|file_data": upload_content}}
        new_dataset = self.dataset_populator.fetch(payload, assert_ok=True).json()["outputs"][0]
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        content = self.dataset_populator.get_history_dataset_content(
            history_id=history_id,
            dataset_id=new_dataset["id"],
        )
        assert content == upload_content

    def test_fetched_list_elements_get_default_permissions(self, history_id):
        self.dataset_collection_populator.create_list_in_history(
            history_id, contents=["a\n", "b\n"], direct_upload=True, wait=True
        )
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        self.dataset_populator.assert_history_datasets_permissions(history_id, expected_count=2, access_private=True)

    def test_discovered_datasets_get_default_permissions(self, history_id):
        response = self.dataset_populator.run_tool("multi_output", {"input": 7}, history_id)
        self.dataset_populator.wait_for_job(response["jobs"][0]["id"], assert_ok=True)
        self.dataset_populator.assert_history_datasets_permissions(history_id, expected_count=2, access_private=True)

    def test_all_output_types_get_default_permissions(self, history_id):
        response = self.dataset_populator.run_tool("all_output_types", {}, history_id)
        self.dataset_populator.wait_for_job(response["jobs"][0]["id"], assert_ok=True)
        # 4 static outputs, discovered_output plus its discovered dataset, discovered_output_replaced,
        # the static pair's 2 elements, and discovered_list's element.
        self.dataset_populator.assert_history_datasets_permissions(history_id, expected_count=10, access_private=True)

    def test_dynamic_collection_elements_get_default_permissions(self, history_id):
        response = self.dataset_populator.run_tool(
            "collection_creates_dynamic_list_of_pairs", {"foo": "bar"}, history_id
        )
        self.dataset_populator.wait_for_job(response["jobs"][0]["id"], assert_ok=True)
        self.dataset_populator.assert_history_datasets_permissions(history_id, expected_count=6, access_private=True)

    def test_fetch_data_library(self):
        history_id, library, destination = self.library_populator.setup_fetch_to_folder("extended_metadata")
        items = [{"src": "files", "dbkey": "hg19", "info": "my cool bed", "created_from_basename": "4.bed"}]
        targets = [{"destination": destination, "items": items}]
        payload = {
            "history_id": history_id,  # TODO: Shouldn't be needed :(
            "targets": targets,
            "__files": {"files_0|file_data": open(self.test_data_resolver.get_filename("4.bed"))},
        }
        self.dataset_populator.fetch(payload, wait=True)
        dataset = self.library_populator.get_library_contents_with_path(library["id"], "/4.bed")
        assert dataset["file_size"] == 61, dataset
        assert dataset["genome_build"] == "hg19", dataset
        assert dataset["misc_info"] == "my cool bed", dataset
        assert dataset["file_ext"] == "bed", dataset
        assert dataset["created_from_basename"] == "4.bed"

    def test_fetch_to_library_folder_gets_folder_and_default_permissions(self):
        library, folder_id = self.library_populator.new_folder_with_item_permissions("ExtendedMetadataPermissions")
        item = {"src": "pasted", "paste_content": "1 2 3", "ext": "txt", "name": "a.txt"}
        nested = {"name": "Nested", "description": "Nested folder", "elements": [dict(item, name="b.txt")]}
        self.library_populator.fetch_to_folder(folder_id, [item, nested])
        role_id = self.library_populator.user_private_role_id()
        for path in ("/New Folder/a.txt", "/New Folder/Nested/b.txt"):
            library_dataset = self.library_populator.get_library_contents_with_path(library["id"], path)
            role_ids = self.library_populator.get_library_dataset_role_ids(library_dataset["id"])
            assert role_ids == {
                "access_dataset_roles": [role_id],
                "manage_dataset_roles": [role_id],
                "modify_item_roles": [role_id],
            }
        nested_folder = self.library_populator.get_library_contents_with_path(library["id"], "/New Folder/Nested")
        permissions_response = self._get(f"folders/{nested_folder['id']}/permissions?scope=current", admin=True)
        self._assert_status_code_is(permissions_response, 200)
        for roles in permissions_response.json().values():
            assert [role[1] for role in roles] == [role_id]

        delete_response = self._delete(f"libraries/datasets/{library_dataset['id']}")
        self._assert_status_code_is(delete_response, 200)

    def test_purge_while_job_running(self):
        # pass extra_sleep, since templating the command line will fail if the output
        # is deleted before remote_tool_eval runs.
        purge_while_job_running(self.dataset_populator, extra_sleep=10)


class TestExtendedMetadataDeferredIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        config["metadata_strategy"] = "extended"
        config["object_store_store_by"] = "uuid"
        config["retry_metadata_internally"] = False

    def test_deferred_upload_with_metadata_files(self, mock_http_server):
        history_id = self.dataset_populator.new_history()
        uri = mock_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bam",
            file_path="test-data/1.bam",
        )
        deferred_dataset = self.dataset_populator.create_deferred_hda(
            history_id=history_id,
            uri=uri,
            ext="bam",
        )
        inputs = {"input1": {"src": "hda", "id": deferred_dataset["id"]}}
        run_response = self.dataset_populator.run_tool("cat1", inputs=inputs, history_id=history_id)
        self.dataset_populator.wait_for_job(run_response["jobs"][0]["id"], assert_ok=True)
        bam_dataset = self.dataset_populator.get_history_dataset_details(
            history_id=history_id, content_id=run_response["outputs"][0]["id"]
        )
        assert bam_dataset["state"] == "ok"
        assert bam_dataset["extension"] == "bam"
        metadata_response = self._get(f"datasets/{bam_dataset['id']}/metadata_file?metadata_file=bam_index")
        metadata_response.raise_for_status()
        assert metadata_response.content.startswith(b"BAI")


class ExtendedMetadataIntegrationInstance(integration_util.IntegrationInstance):
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        config["metadata_strategy"] = "extended"
        config["tool_evaluation_strategy"] = "remote"
        config["object_store_store_by"] = "uuid"
        config["retry_metadata_internally"] = False


instance = integration_util.integration_module_instance(ExtendedMetadataIntegrationInstance)

test_tools = integration_util.integration_tool_runner(TEST_TOOL_IDS)
