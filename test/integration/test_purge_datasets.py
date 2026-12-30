import os
from collections.abc import Callable

from sqlalchemy import select

from galaxy import model
from galaxy.managers.cleanup_events import create_cleanup_event
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    wait_on,
)
from galaxy_test.driver import integration_util


class TestPurgeDatasetsIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    dataset_collection_populator: DatasetCollectionPopulator
    test_history_id: str
    # Each purge request dispatches one purge_hda task.
    expected_purge_task_count = 1

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)
        self.test_history_id = self.dataset_populator.new_history()

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["allow_user_dataset_purge"] = True

    def test_purge_dataset_batch_removes_underlying_dataset_from_disk(self):
        self._expect_dataset_purged_on(self._purge_hda_using_batch)

    def test_purge_history_content_bulk_removes_underlying_dataset_from_disk(self):
        self._expect_dataset_purged_on(self._purge_hda_using_bulk)

    def _expect_dataset_purged_on(self, purge_operation: Callable):
        hda = self.dataset_populator.new_dataset(self.test_history_id, wait=True)
        hda_id = hda["id"]

        # Ensure dataset file exists on disk
        dataset_file = self._get_underlying_dataset_on_disk(hda_id)
        assert self._file_exists_on_disk(dataset_file)

        # Purge dataset
        purge_operation(hda_id)

        # Ensure dataset is purged
        self.dataset_populator.wait_for_purge(self.test_history_id, hda_id)

        # Ensure dataset file is removed from disk after purge
        assert not self._file_exists_on_disk(dataset_file)

    def _purge_hda_using_batch(self, hda_id):
        payload = {
            "purge": True,
            "datasets": [
                {"id": hda_id, "src": "hda"},
            ],
        }
        purge_response = self._delete("datasets", data=payload, json=True)
        self._assert_status_code_is_ok(purge_response)
        purge_result = purge_response.json()
        assert purge_result["success_count"] == 1
        self._wait_on_purge_tasks(purge_result)

    def _purge_hda_using_bulk(self, hda_id):
        payload = {
            "operation": "purge",
            "items": [
                {
                    "id": hda_id,
                    "history_content_type": "dataset",
                },
            ],
        }
        purge_response = self._put(
            f"histories/{self.test_history_id}/contents/bulk",
            data=payload,
            json=True,
        )
        self._assert_status_code_is_ok(purge_response)
        purge_result = purge_response.json()
        assert purge_result["success_count"] == 1
        self._wait_on_purge_tasks(purge_result)

    def _wait_on_purge_tasks(self, purge_result: dict):
        # The HDA is marked purged before the purge task removes its file.
        assert len(purge_result["purge_tasks"]) == self.expected_purge_task_count
        self.dataset_populator.wait_on_purge_tasks(purge_result)

    def test_purge_history_removes_underlying_datasets_from_disk(self):
        """Test that purging a history purges all its datasets and removes files from disk."""
        hda1 = self.dataset_populator.new_dataset(self.test_history_id, wait=True)
        hda2 = self.dataset_populator.new_dataset(self.test_history_id, wait=True)
        hda1_id = hda1["id"]
        hda2_id = hda2["id"]

        # Ensure dataset files exist on disk
        dataset_file1 = self._get_underlying_dataset_on_disk(hda1_id)
        dataset_file2 = self._get_underlying_dataset_on_disk(hda2_id)
        assert self._file_exists_on_disk(dataset_file1)
        assert self._file_exists_on_disk(dataset_file2)

        purge_result = self.dataset_populator.purge_history(self.test_history_id)
        assert purge_result["purged"]
        assert purge_result["deleted"]
        assert not self._file_exists_on_disk(dataset_file1)
        assert not self._file_exists_on_disk(dataset_file2)

    def test_purge_anonymous_history(self):
        """Regression test for GALAXY-MAIN-4KSCZZZ00152B."""
        with self._different_user(anon=True):
            history_id = self._get_current_history_id()
            hda = self.dataset_populator.new_dataset(history_id, wait=True)
            hda_id = hda["id"]

            dataset_file = self._get_underlying_dataset_on_disk(hda_id)
            assert self._file_exists_on_disk(dataset_file)

            purge_result = self.dataset_populator.purge_history(history_id)
            assert purge_result["purged"]

        assert not self._file_exists_on_disk(dataset_file)

    def test_purge_history_marks_collections_as_deleted(self):
        """Test that purging a history also marks its dataset collections as deleted.

        Regression test for https://github.com/galaxyproject/galaxy/issues/22312
        """
        hdca = self.dataset_collection_populator.create_list_in_history(
            self.test_history_id, direct_upload=False, wait=True
        ).json()
        hdca_id = hdca["id"]

        details = self.dataset_populator.get_history_collection_details(
            self.test_history_id, content_id=hdca_id, wait=False
        )
        assert not details["deleted"]

        purge_result = self.dataset_populator.purge_history(self.test_history_id)
        assert purge_result["purged"]

        details = self.dataset_populator.get_history_collection_details(
            self.test_history_id, content_id=hdca_id, wait=False
        )
        assert details["deleted"]

    def test_purge_hda_removes_metadata_files(self):
        self._expect_metadata_files_purged_on(
            lambda hda_id: self.dataset_populator.delete_dataset(self.test_history_id, hda_id, purge=True)
        )

    def test_purge_history_removes_metadata_files(self):
        self._expect_metadata_files_purged_on(lambda hda_id: self.dataset_populator.purge_history(self.test_history_id))

    def test_storage_cleanup_removes_metadata_files(self):
        def cleanup(hda_id):
            self.dataset_populator.delete_dataset(self.test_history_id, hda_id)
            cleanup_response = self._delete("storage/datasets", data={"item_ids": [hda_id]}, json=True)
            self._assert_status_code_is_ok(cleanup_response)
            assert cleanup_response.json()["success_item_count"] == 1

        self._expect_metadata_files_purged_on(cleanup)

    def _expect_metadata_files_purged_on(self, purge_operation: Callable):
        bam = self.dataset_populator.new_bam_dataset(self.test_history_id, self.test_data_resolver)
        session = self._app.model.session
        hda = session.get(model.HistoryDatasetAssociation, self._app.security.decode_id(bam["id"]))
        assert hda
        metadata_file_id = hda.metadata.bam_index.id
        index_path = hda.metadata.bam_index.get_file_name()
        assert os.path.isfile(index_path)

        purge_operation(bam["id"])

        def metadata_file_purged():
            session.expire_all()
            metadata_file = session.get(model.MetadataFile, metadata_file_id)
            assert metadata_file
            return metadata_file.purged or None

        wait_on(metadata_file_purged, "metadata file to become purged", timeout=10)
        assert not os.path.exists(index_path)

    def _get_underlying_dataset_on_disk(self, hda_id: str) -> str | None:
        detailed_response = self._get(f"datasets/{hda_id}", admin=True).json()
        return detailed_response.get("file_name")

    def _file_exists_on_disk(self, filename: str | None) -> bool:
        return os.path.isfile(filename) if filename else False


class TestPurgeDatasetsWithoutCeleryIntegration(TestPurgeDatasetsIntegration):
    """Test history purge cascades to collections without celery tasks."""

    # Datasets are purged during the request.
    expected_purge_task_count = 0

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["enable_celery_tasks"] = False
        config["metadata_strategy"] = "directory"


class TestSystemPurgeIntegration(integration_util.IntegrationTestCase):
    """Purge a history on Galaxy's own behalf, on a server where users can't purge."""

    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["allow_user_dataset_purge"] = False

    def test_system_purge_of_history_removes_and_records_files(self):
        history_id = self.dataset_populator.new_history()
        hda = self._get_hda(self.dataset_populator.new_dataset(history_id, wait=True))
        self._expect_system_purge_removes(hda)

    def test_system_purge_of_history_removes_metadata_files(self):
        history_id = self.dataset_populator.new_history()
        hda = self._get_hda(self.dataset_populator.new_bam_dataset(history_id, self.test_data_resolver))
        self._expect_system_purge_removes(hda, hda.metadata.bam_index.get_file_name())

    def _get_hda(self, dataset: dict) -> model.HistoryDatasetAssociation:
        hda_id = self._app.security.decode_id(dataset["id"])
        hda = self._app.model.session.get(model.HistoryDatasetAssociation, hda_id)
        assert hda
        return hda

    def _expect_system_purge_removes(self, hda: model.HistoryDatasetAssociation, *metadata_paths: str):
        assert hda.dataset
        paths = [hda.dataset.get_file_name(), *metadata_paths]
        assert all(os.path.isfile(path) for path in paths)
        session = self._app.model.session
        dataset_id = hda.dataset.id
        event_id = create_cleanup_event(session, "integration test").id

        self._app.history_manager.purge(hda.history, cleanup_event_id=event_id)

        def recorded_dataset_ids():
            session.expire_all()
            Association = model.CleanupEventDatasetAssociation
            stmt = select(Association.dataset_id).where(Association.cleanup_event_id == event_id)
            return session.scalars(stmt).all() or None

        assert wait_on(recorded_dataset_ids, "purged dataset to be recorded", timeout=30) == [dataset_id]
        dataset = session.get(model.Dataset, dataset_id)
        assert dataset
        assert dataset.purged
        assert not any(os.path.exists(path) for path in paths)


class TestSystemPurgeWithoutCeleryIntegration(TestSystemPurgeIntegration):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["enable_celery_tasks"] = False
        config["metadata_strategy"] = "directory"


class TestPurgeOutputWhileJobRunningIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["allow_user_dataset_purge"] = True
        # Extended metadata sets metadata in the job, which doesn't know the output was purged.
        config["metadata_strategy"] = "extended"

    def test_purge_output_while_job_running_removes_metadata_files(self):
        history_id = self.dataset_populator.new_history()
        bam = self.dataset_populator.new_bam_dataset(history_id, self.test_data_resolver)
        response = self.dataset_populator.run_tool(
            "cat_data_and_sleep_two_outputs",
            {"input1": {"src": "hda", "id": bam["id"]}, "sleep_time": 5},
            history_id,
        )
        job_id = response["jobs"][0]["id"]
        purged_output = next(output for output in response["outputs"] if output["output_name"] == "out_file1")
        self.dataset_populator.wait_for_job(job_id, ok_states=["running"])
        self.dataset_populator.delete_dataset(history_id, purged_output["id"], purge=True, wait_for_purge=True)
        self.dataset_populator.wait_for_job(job_id, assert_ok=True)

        session = self._app.model.session
        hda_id = self._app.security.decode_id(purged_output["id"])

        # The job handler purges the metadata files after it commits the finished job state.
        def metadata_files_purged():
            session.expire_all()
            metadata_files = session.scalars(
                select(model.MetadataFile).where(model.MetadataFile.hda_id == hda_id)
            ).all()
            assert metadata_files
            return metadata_files if all(metadata_file.purged for metadata_file in metadata_files) else None

        metadata_files = wait_on(
            metadata_files_purged, "metadata files of the purged output to become purged", timeout=10
        )
        for metadata_file in metadata_files:
            object_store, alt_name = metadata_file._object_store_and_alt_name()
            assert not object_store.exists(
                metadata_file, extra_dir="_metadata_files", extra_dir_at_root=True, alt_name=alt_name
            )
