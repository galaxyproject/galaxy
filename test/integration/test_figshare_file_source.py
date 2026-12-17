"""A user's figshare file source, created from the shipped template, against a local fake figshare API."""

import hashlib
from typing import Any

from galaxy.files.templates.examples import get_example
from galaxy.util.unittest_utils.test_http_server import RecordingHttpServer
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

CONTENT = b"chr1\t100\t200\n"
TOKEN = "test-token"


class TestFigshareFileSourceIntegration(
    integration_util.IntegrationTestCase,
    integration_util.ConfiguresFileSourceTemplates,
    integration_util.ConfiguresDatabaseVault,
):
    dataset_populator: DatasetPopulator
    figshare: RecordingHttpServer

    @classmethod
    def setUpClass(cls):
        cls.figshare = RecordingHttpServer()
        cls.figshare.start()
        try:
            super().setUpClass()
        except BaseException:
            cls.figshare.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()
        finally:
            cls.figshare.stop()

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls._configure_database_vault(config)
        cls._configure_file_source_template_catalog(get_example("production_figshare.yml"), config)

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_browse_search_and_import_own_item(self):
        file = {
            "id": 7,
            "name": "regions.bed",
            "size": len(CONTENT),
            "computed_md5": hashlib.md5(CONTENT).hexdigest(),
            "download_url": self.figshare.url_for("/files/7"),
        }
        redirected = {**file, "id": 8, "name": "elsewhere.bed", "download_url": self.figshare.url_for("/files/8")}
        item = {
            "id": 42,
            "title": "Regions",
            "download_disabled": False,
            "files": [file, redirected],
            "folder_structure": {},
        }
        self.figshare.add_json_route("/v3/account/items?page=1&page_size=10", [item])
        self.figshare.add_json_route("/v3/account/items/search", [item], request_method="POST")
        self.figshare.add_json_route("/v3/account/items/42", item)
        self.figshare.add_json_route("/v3/account/items/42/files/7", file)
        self.figshare.add_json_route("/v3/account/items/42/files/8", redirected)
        self.figshare.add_route("/files/7", body=CONTENT)
        self.figshare.add_route("/files/8", status=302, response_headers={"Location": "http://169.254.169.254/x"})

        instance = self.dataset_populator.create_file_source_instance(
            {
                "name": "My figshare",
                "template_id": "figshare",
                "template_version": 0,
                "variables": {"api_url": self.figshare.url_for("/v3")},
                "secrets": {"token": TOKEN},
            }
        )
        root = instance["uri_root"]
        listing = self.dataset_populator.get_remote_files(f"{root}/mine", limit=10, offset=0)
        assert [entry["name"] for entry in listing] == ["Regions"]
        found = self.dataset_populator.get_remote_files(f"{root}/mine", limit=10, offset=0, query="regions")
        assert [entry["uri"] for entry in found] == [f"{root}/42"]
        files = self.dataset_populator.get_remote_files(f"{root}/42")
        assert [entry["uri"] for entry in files] == [
            f"{root}/42/files/7/regions.bed",
            f"{root}/42/files/8/elsewhere.bed",
        ]

        with self.dataset_populator.test_history() as history_id:
            payload: dict[str, Any] = {
                "history_id": history_id,
                "targets": [{"destination": {"type": "hdas"}, "elements": [{"src": "url", "url": files[0]["uri"]}]}],
            }
            dataset = self.dataset_populator.fetch(payload, assert_ok=True).json()["outputs"][0]
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset=dataset)
            assert content == CONTENT.decode()

            # a download redirected to this server's own network is refused
            payload["targets"][0]["elements"][0]["url"] = files[1]["uri"]
            refused = self.dataset_populator.fetch(payload, assert_ok=False, wait=True).json()["outputs"][0]
            details = self.dataset_populator.get_history_dataset_details(history_id, dataset=refused, assert_ok=False)
            assert details["state"] == "error"
            assert "own network" in details["misc_info"]

        search = next(request for request in self.figshare.requests if request.method == "POST")
        assert search.json() == {"search_for": "regions", "page": 1, "page_size": 10}
        assert {request.headers["Authorization"] for request in self.figshare.requests} == {f"token {TOKEN}"}
