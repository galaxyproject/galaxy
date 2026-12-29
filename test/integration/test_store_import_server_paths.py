"""Importing a model store from a path on the Galaxy server is only for admins."""

import json
import os
from typing import Any

from galaxy.model.unittest_utils.store_fixtures import (
    history_model_store_dict,
    one_hda_model_store_dict,
    one_ld_library_model_store_dict,
)
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

USER = "store-path-user@galaxy.test"
ADMIN = "store-path-admin@galaxy.test"


class TestStoreImportServerPathsIntegration(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["admin_users"] = ADMIN

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def _store_file(self, store_dict: dict[str, Any]) -> str:
        path = os.path.join(self._test_driver.mkdtemp(), "store.json")
        with open(path, "w") as f:
            json.dump(store_dict, f)
        return path

    def test_users_cannot_import_a_store_from_a_server_path(self):
        contents_store = self._store_file(one_hda_model_store_dict())
        history_store = self._store_file(history_model_store_dict())
        library_store = self._store_file(one_ld_library_model_store_dict())
        with self._different_user(USER):
            history_id = self.dataset_populator.new_history()
            requests = [
                (f"histories/{history_id}/contents_from_store", contents_store, {}),
                ("histories/from_store", history_store, {}),
                ("histories/from_store_async", history_store, {}),
                ("invocations/from_store", history_store, {"history_id": history_id}),
                ("libraries/from_store", library_store, {}),
            ]
            allowed = []
            for route, path, extra in requests:
                for uri in (path, f"file://{path}"):
                    response = self._post(route, {"store_content_uri": uri, **extra}, json=True)
                    if response.status_code != 403:
                        allowed.append(f"{route} with {uri}: {response.status_code}")
        assert not allowed, allowed

    def test_users_cannot_import_a_history_archive_from_a_server_path(self):
        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, wait=True)
        archive = self.dataset_populator.download_history_to_store(history_id, serve_file=True)
        with self._different_user(USER):
            as_file = self._post("histories", data={"archive_source": archive, "archive_type": "file"})
            without_type = self._post("histories", data={"archive_source": archive, "archive_type": None}, json=True)
        self._assert_status_code_is(as_file, 403)
        self._assert_status_code_is(without_type, 403)

    def test_users_can_still_import_a_store_sent_with_the_request(self):
        with self._different_user(USER):
            history_id = self.dataset_populator.new_history()
            contents = self._post(
                f"histories/{history_id}/contents_from_store", {"store_dict": one_hda_model_store_dict()}, json=True
            )
            self._assert_status_code_is(contents, 200)
            assert contents.json()[0]["name"] == "my cool name"
            # The async route writes the store to a temporary file before queueing the import.
            queued = self._post("histories/from_store_async", {"store_dict": history_model_store_dict()}, json=True)
            self._assert_status_code_is(queued, 200)
            assert self.dataset_populator.wait_on_task(queued)

    def test_admins_can_import_a_store_from_a_server_path(self):
        with self._different_user(ADMIN):
            history_id = self.dataset_populator.new_history()
            response = self._post(
                f"histories/{history_id}/contents_from_store",
                {"store_content_uri": self._store_file(one_hda_model_store_dict())},
                json=True,
            )
        self._assert_status_code_is(response, 200)
        assert response.json()[0]["name"] == "my cool name"
