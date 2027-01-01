"""Exports by a user who can see a history but not every dataset in it."""

import io
import tarfile
import zipfile
from urllib.parse import urljoin
from uuid import UUID

import requests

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

    def test_job_based_export_is_kept_from_users_who_cannot_read_every_dataset(self):
        history_id, _ = self._published_history_with_unreadable_dataset()
        assert UNREADABLE in self._job_export(history_id)
        (owner_export_url,) = self._job_export_urls(history_id)
        for requester in ({"email": OTHER_USER}, {"anon": True}):
            with self._different_user(**requester):
                self._assert_status_code_is(self._get(owner_export_url), 404)
                self._assert_status_code_is(self._get(f"histories/{history_id}/exports/latest"), 404)
                assert self._job_export_urls(history_id) == []
                # Asking for an export starts one for the requester instead of handing out the owner's.
                archive = self._job_export(history_id)
                assert READABLE in archive
                assert UNREADABLE not in archive
                (own_export_url,) = self._job_export_urls(history_id)
                assert own_export_url != owner_export_url
                latest = self._get(f"histories/{history_id}/exports/latest")
                self._assert_status_code_is(latest, 200)
                assert UNREADABLE not in _tar_text(latest.content)
        assert self._job_export_urls(history_id) == [owner_export_url]
        latest = self._get(f"histories/{history_id}/exports/latest")
        self._assert_status_code_is(latest, 200)
        assert UNREADABLE in _tar_text(latest.content)
        # An admin gets the owner's export, not the ones that leave datasets out.
        admin_exports = self._get(f"histories/{history_id}/exports", admin=True)
        admin_exports.raise_for_status()
        assert [export["download_url"] for export in admin_exports.json()] == [owner_export_url]

    def test_task_based_export_is_kept_from_users_who_cannot_read_every_dataset(self):
        history_id, _ = self._published_history_with_unreadable_dataset()
        assert UNREADABLE in self._download_store(f"histories/{history_id}/prepare_store_download")
        (owner_export,) = self.dataset_populator.get_history_export_tasks(history_id)
        # The record is enough to download the archive.
        owner_storage_request_id = owner_export["export_metadata"]["request_data"]["payload"][
            "short_term_storage_request_id"
        ]
        assert UNREADABLE in _tar_text(self._download_storage(owner_storage_request_id))
        with self._different_user(OTHER_USER):
            assert self.dataset_populator.get_history_export_tasks(history_id) == []
            archive = self._download_store(f"histories/{history_id}/prepare_store_download")
            assert READABLE in archive
            assert UNREADABLE not in archive
            (own_export,) = self.dataset_populator.get_history_export_tasks(history_id)
            assert own_export["id"] != owner_export["id"]
        with self._different_user(anon=True):
            assert self.dataset_populator.get_history_export_tasks(history_id) == []
        assert [export["id"] for export in self.dataset_populator.get_history_export_tasks(history_id)] == [
            owner_export["id"]
        ]

    def test_export_made_before_an_unreadable_dataset_was_purged_is_kept_from_other_users(self):
        history_id, unreadable_id = self._published_history_with_unreadable_dataset()
        assert UNREADABLE in self._job_export(history_id)
        (owner_export_url,) = self._job_export_urls(history_id)
        self.dataset_populator.delete_dataset(history_id, unreadable_id, purge=True, wait_for_purge=True)
        with self._different_user(OTHER_USER):
            self._assert_status_code_is(self._get(owner_export_url), 404)
            assert self._job_export_urls(history_id) == []
        # An export made after the purge holds nothing other users may not read.
        assert UNREADABLE not in self._job_export(history_id)
        new_export_url, old_export_url = self._job_export_urls(history_id)
        assert old_export_url == owner_export_url
        with self._different_user(OTHER_USER):
            assert self._job_export_urls(history_id) == [new_export_url]

    def test_exports_are_shared_between_users_who_can_read_every_dataset(self):
        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, content=f"{READABLE}\n", wait=True)
        self.dataset_populator.make_public(history_id)
        self._download_store(f"histories/{history_id}/prepare_store_download")
        owner_task_export_ids = [export["id"] for export in self.dataset_populator.get_history_export_tasks(history_id)]
        assert len(owner_task_export_ids) == 1
        assert READABLE in self._job_export(history_id)
        (owner_export_url,) = self._job_export_urls(history_id)
        for requester in ({"email": OTHER_USER}, {"anon": True}):
            with self._different_user(**requester):
                assert self._job_export_urls(history_id) == [owner_export_url]
                latest = self._get(f"histories/{history_id}/exports/latest")
                self._assert_status_code_is(latest, 200)
                assert READABLE in _tar_text(latest.content)
                # The owner's export is up to date, so no new one is started.
                reused = self._put(f"histories/{history_id}/exports")
                self._assert_status_code_is(reused, 200)
                assert reused.json()["download_url"] == owner_export_url
                task_exports = self.dataset_populator.get_history_export_tasks(history_id)
                assert [export["id"] for export in task_exports] == owner_task_export_ids
        # How another Galaxy server imports the history by its export link: no user and no session.
        external = requests.get(urljoin(self.url, f"api/histories/{history_id}/exports/latest"))
        self._assert_status_code_is(external, 200)
        assert READABLE in _tar_text(external.content)

    def test_export_is_kept_from_users_who_cannot_read_a_collection_element_from_another_history(self):
        source_history_id = self.dataset_populator.new_history()
        element = self.dataset_populator.new_dataset(source_history_id, content=f"{UNREADABLE_ELEMENT}\n", wait=True)
        self.dataset_populator.make_private(source_history_id, element["id"])
        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, content=f"{READABLE}\n", wait=True)
        self.dataset_populator.make_public(history_id)
        payload = {
            "history_id": history_id,
            "instance_type": "history",
            "collection_type": "list:list",
            "name": "from another history",
            "element_identifiers": [
                {
                    "name": "inner",
                    "src": "new_collection",
                    "collection_type": "list",
                    "element_identifiers": [{"name": "unreadable", "src": "hda", "id": element["id"]}],
                }
            ],
            "copy_elements": False,
        }
        self._post("dataset_collections", payload, json=True).raise_for_status()
        assert UNREADABLE_ELEMENT in self._job_export(history_id)
        (owner_export_url,) = self._job_export_urls(history_id)
        with self._different_user(OTHER_USER):
            self._assert_status_code_is(self._get(owner_export_url), 404)
            assert self._job_export_urls(history_id) == []
            assert UNREADABLE_ELEMENT not in self._job_export(history_id)

    def test_task_based_export_is_listed_for_its_user_before_it_is_ready(self):
        history_id, _ = self._published_history_with_unreadable_dataset()
        with self._different_user(OTHER_USER):
            response = self._post(
                f"histories/{history_id}/prepare_store_download",
                {"model_store_format": "tar.gz", "include_files": True},
                json=True,
            )
            response.raise_for_status()
            (own_export,) = self.dataset_populator.get_history_export_tasks(history_id)
            assert own_export["task_uuid"] == response.json()["task"]["id"]
            self.dataset_populator.wait_for_download_ready(UUID(response.json()["storage_request_id"]))

    def _history_shared_without_dataset_access(self) -> tuple[str, str]:
        history_id = self.dataset_populator.new_history()
        readable = self.dataset_populator.new_dataset(history_id, content=f"{READABLE}\n", wait=True)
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
        # The data of new users is private by default, and sharing below leaves the permissions alone.
        self.dataset_populator.make_dataset_public(history_id, readable["id"])
        self.dataset_populator.make_dataset_public(history_id, elements["readable"])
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

    def _published_history_with_unreadable_dataset(self) -> tuple[str, str]:
        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, content=f"{READABLE}\n", wait=True)
        unreadable = self.dataset_populator.new_dataset(history_id, content=f"{UNREADABLE}\n", wait=True)
        # Publishing makes the datasets public, so restrict the dataset afterwards.
        self.dataset_populator.make_public(history_id)
        self.dataset_populator.make_private(history_id, unreadable["id"])
        return history_id, unreadable["id"]

    def _job_export(self, history_id: str) -> str:
        """Ask for a job based export as the current user and return the archive they are given."""
        download_url = self.dataset_populator.export_url(history_id, {}, check_download=False)
        return _tar_text(self.dataset_populator.get_export_url(download_url).content)

    def _job_export_urls(self, history_id: str) -> list[str]:
        response = self._get(f"histories/{history_id}/exports")
        response.raise_for_status()
        return [export["download_url"] for export in response.json()]

    def _download_store(self, route: str) -> str:
        response = self._post(route, {"model_store_format": "tar.gz", "include_files": True}, json=True)
        response.raise_for_status()
        return _tar_text(self._download_storage(response.json()["storage_request_id"]))

    def _download_storage(self, storage_request_id: str) -> bytes:
        self.dataset_populator.wait_for_download_ready(UUID(storage_request_id))
        response = self._get(f"short_term_storage/{storage_request_id}")
        response.raise_for_status()
        return response.content
