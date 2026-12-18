"""A user's SSH file source, created from the shipped template, against a local SFTP server."""

import os
import shutil
import tempfile
from typing import Any

from galaxy.files.templates.examples import get_example
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util
from galaxy_test.driver.sftp_server import SFTPServerMixin

CONTENT = "chr1\t100\t200\n"


class TestSshFileSourceIntegration(
    integration_util.IntegrationTestCase,
    integration_util.ConfiguresFileSourceTemplates,
    integration_util.ConfiguresDatabaseVault,
    SFTPServerMixin,
):
    dataset_populator: DatasetPopulator
    sftp_root: str

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls._configure_database_vault(config)
        cls._configure_file_source_template_catalog(get_example("production_ssh.yml"), config)
        cls.sftp_root = tempfile.mkdtemp()
        with open(os.path.join(cls.sftp_root, "regions.bed"), "w") as f:
            f.write(CONTENT)
        cls.start_sftp_server(cls.sftp_root)

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()
        finally:
            cls.stop_sftp_server()
            shutil.rmtree(cls.sftp_root, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def _create(self, name: str, host: str, host_key: str) -> str:
        instance = self.dataset_populator.create_file_source_instance(
            {
                "name": name,
                "template_id": "ssh",
                "template_version": 1,
                "variables": {
                    "host": host,
                    "port": self._sftp_server.port,
                    "user": self._sftp_server.username,
                    "path": "/",
                    "host_key": host_key,
                },
                "secrets": {"password": self._sftp_server.password, "pkey": ""},
            }
        )
        return instance["uri_root"]

    def _listing_error(self, uri_root: str) -> str:
        response = self._get("remote_files", data={"target": uri_root})
        assert response.status_code >= 400, response.text
        return response.json()["err_msg"]

    def test_browse_and_import_checking_the_host_key(self):
        fingerprint = self._sftp_server.host_key.fingerprint
        # pasted as ssh-keygen -l prints it
        root = self._create("SSH", "127.0.0.1", f"2048 {fingerprint} localhost (RSA)")
        listing = self.dataset_populator.get_remote_files(root)
        assert [entry["name"] for entry in listing] == ["regions.bed"]

        other_key = self._create("SSH other key", "127.0.0.1", "SHA256:" + "A" * 43)
        assert fingerprint in self._listing_error(other_key)

        internal = self._create("SSH internal", "169.254.169.254", fingerprint)
        assert "own network" in self._listing_error(internal)

        with self.dataset_populator.test_history() as history_id:
            payload: dict[str, Any] = {
                "history_id": history_id,
                "targets": [{"destination": {"type": "hdas"}, "elements": [{"src": "url", "url": listing[0]["uri"]}]}],
            }
            dataset = self.dataset_populator.fetch(payload, assert_ok=True).json()["outputs"][0]
            assert self.dataset_populator.get_history_dataset_content(history_id, dataset=dataset) == CONTENT

            # the upload job checks the host too
            payload["targets"][0]["elements"][0]["url"] = f"{internal}/regions.bed"
            refused = self.dataset_populator.fetch(payload, assert_ok=False, wait=True).json()["outputs"][0]
            details = self.dataset_populator.get_history_dataset_details(history_id, dataset=refused, assert_ok=False)
            assert details["state"] == "error"
            assert "own network" in details["misc_info"]
