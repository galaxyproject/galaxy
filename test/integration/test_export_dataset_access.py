"""Exports by a user who can see a history but not every dataset in it."""

import io
import tarfile
import zipfile

from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

READABLE = "READABLE-CONTENT"
UNREADABLE = "UNREADABLE-CONTENT"
UNREADABLE_ELEMENT = "UNREADABLE-ELEMENT"
OTHER_USER = "export-access-other@galaxy.test"


def _tar_text(content: bytes) -> str:
    texts = []
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile() and (data := tar.extractfile(member)):
                texts.append(data.read().decode(errors="replace"))
    return "\n".join(texts)


def _zip_text(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return "\n".join(archive.read(name).decode(errors="replace") for name in archive.namelist())


class TestExportDatasetAccessIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_history_export_leaves_out_datasets_the_user_cannot_read(self):
        history_id, _ = self._history_shared_without_dataset_access()
        with self._different_user(OTHER_USER):
            archive = self._download_store(f"histories/{history_id}/prepare_store_download")
        assert READABLE in archive
        assert UNREADABLE not in archive
        assert UNREADABLE_ELEMENT not in archive

    def test_collection_export_leaves_out_elements_the_user_cannot_read(self):
        history_id, hdca_id = self._history_shared_without_dataset_access()
        with self._different_user(OTHER_USER):
            archive = self._download_store(
                f"histories/{history_id}/contents/dataset_collections/{hdca_id}/prepare_store_download"
            )
        assert READABLE in archive
        assert UNREADABLE_ELEMENT not in archive

    def test_collection_zip_leaves_out_elements_the_user_cannot_read(self):
        _, hdca_id = self._history_shared_without_dataset_access()
        with self._different_user(OTHER_USER):
            streamed = self._get(f"dataset_collections/{hdca_id}/download")
            streamed.raise_for_status()
            prepared = self._post(f"dataset_collections/{hdca_id}/prepare_download")
            prepared.raise_for_status()
            prepared_zip = self._download_storage(prepared.json()["storage_request_id"])
        for archive in (_zip_text(streamed.content), _zip_text(prepared_zip)):
            assert READABLE in archive
            assert UNREADABLE_ELEMENT not in archive

    def test_job_based_history_export_leaves_out_datasets_the_user_cannot_read(self):
        history_id, _ = self._history_shared_without_dataset_access()
        with self._different_user(OTHER_USER):
            download_url = self.dataset_populator.export_url(history_id, {}, check_download=False)
            archive = _tar_text(self.dataset_populator.get_export_url(download_url).content)
        assert READABLE in archive
        assert UNREADABLE not in archive
        assert UNREADABLE_ELEMENT not in archive

    def test_owner_export_keeps_every_dataset(self):
        history_id, _ = self._history_shared_without_dataset_access()
        archive = self._download_store(f"histories/{history_id}/prepare_store_download")
        assert UNREADABLE in archive
        assert UNREADABLE_ELEMENT in archive

    def _history_shared_without_dataset_access(self) -> tuple[str, str]:
        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, content=f"{READABLE}\n", wait=True)
        unreadable = self.dataset_populator.new_dataset(history_id, content=f"{UNREADABLE}\n", wait=True)
        target = {
            "destination": {"type": "hdca"},
            "collection_type": "list",
            "name": "samples",
            "elements": [
                {"src": "pasted", "paste_content": f"{READABLE}\n", "name": "readable", "ext": "txt"},
                {"src": "pasted", "paste_content": f"{UNREADABLE_ELEMENT}\n", "name": "unreadable", "ext": "txt"},
            ],
        }
        self.dataset_populator.fetch({"history_id": history_id, "targets": [target]}, wait=True)
        hdca = self.dataset_populator.get_history_collection_details(history_id)
        elements = {element["element_identifier"]: element["object"]["id"] for element in hdca["elements"]}
        self.dataset_populator.make_private(history_id, unreadable["id"])
        self.dataset_populator.make_private(history_id, elements["unreadable"])

        with self._different_user(OTHER_USER):
            other_user_id = self.dataset_populator.user_id()
        self._put(
            f"histories/{history_id}/share_with_users",
            {"user_ids": [other_user_id], "share_option": "no_changes"},
            json=True,
        ).raise_for_status()
        return history_id, hdca["id"]

    def _download_store(self, route: str) -> str:
        response = self._post(route, {"model_store_format": "tar.gz", "include_files": True}, json=True)
        response.raise_for_status()
        return _tar_text(self._download_storage(response.json()["storage_request_id"]))

    def _download_storage(self, storage_request_id: str) -> bytes:
        self.dataset_populator.wait_for_download_ready(storage_request_id)
        response = self._get(f"short_term_storage/{storage_request_id}")
        response.raise_for_status()
        return response.content
