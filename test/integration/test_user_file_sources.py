from galaxy_test.base import api_asserts
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

TEMPLATE_CATALOG = """
- id: user_directory
  name: User Directory
  description: A directory bound to you
  configuration:
    type: posix
    root: '{root}'
    writable: true
"""


class TestUserFileSourcesIntegration(
    integration_util.IntegrationTestCase,
    integration_util.ConfiguresFileSourceTemplates,
    integration_util.ConfiguresDatabaseVault,
):
    dataset_populator: DatasetPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls._configure_database_vault(config)
        root = cls._test_driver.mkdtemp()
        cls._configure_file_source_template_catalog(TEMPLATE_CATALOG.format(root=root), config)

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_purged_file_source_not_listed(self):
        payload = {
            "name": "My Directory",
            "template_id": "user_directory",
            "template_version": 0,
            "secrets": {},
            "variables": {},
        }
        create_response = self.dataset_populator._post("file_source_instances", payload, json=True)
        api_asserts.assert_status_code_is_ok(create_response)
        file_source = create_response.json()
        uuid = file_source["uuid"]
        uri_root = file_source["uri_root"]

        assert uuid in self._file_source_instance_uuids()
        assert uri_root in self._remote_files_plugin_uri_roots()

        delete_response = self.dataset_populator._delete(f"file_source_instances/{uuid}")
        assert delete_response.status_code == 204

        assert uuid not in self._file_source_instance_uuids()
        assert uri_root not in self._remote_files_plugin_uri_roots()

    def _file_source_instance_uuids(self) -> list[str]:
        response = self.dataset_populator._get("file_source_instances")
        api_asserts.assert_status_code_is_ok(response)
        return [instance["uuid"] for instance in response.json()]

    def _remote_files_plugin_uri_roots(self) -> list[str]:
        response = self.dataset_populator._get("remote_files/plugins")
        api_asserts.assert_status_code_is_ok(response)
        return [plugin["uri_root"] for plugin in response.json()]
