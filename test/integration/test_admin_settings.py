"""Integration tests for the Admin panel settings API."""

import os

from galaxy_test.driver import integration_util

EXTENSION_CONFIG = """
id: example
section: Example Section
items:
  - id: docs
    type: link
    title: Docs
    url: /welcome
  - id: batch
    type: settings
    title: GCP Batch
    provider: galaxy.jobs.runners.util.gcp_batch.admin_settings:ADMIN_SETTINGS
"""

SETTINGS_URL = "admin/extensions/example/items/batch/settings"


class TestAdminSettingsIntegration(integration_util.IntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        extensions_dir = cls._test_driver.mkdtemp()
        extension_dir = os.path.join(extensions_dir, "example")
        os.makedirs(extension_dir)
        with open(os.path.join(extension_dir, "config.yml"), "w") as fh:
            fh.write(EXTENSION_CONFIG)
        config["admin_extensions_dir"] = extensions_dir
        config["admin_settings_file"] = os.path.join(cls._test_driver.mkdtemp(), "admin_settings.yml")

    def _gpu_type(self, form):
        settings = {setting["key"]: setting for setting in form["settings"]}
        return settings["gpu_type"]

    def test_settings_item_is_listed_with_its_type(self):
        response = self._get("admin/extensions", admin=True)
        self._assert_status_code_is_ok(response)
        items = {item["id"]: item for item in response.json()[0]["items"]}
        assert items["batch"]["type"] == "settings"
        assert items["docs"]["type"] == "link"

    def test_override_is_saved_shown_and_removed(self):
        response = self._get(SETTINGS_URL, admin=True)
        self._assert_status_code_is_ok(response)
        form = response.json()
        assert form["id"] == "gcp_batch"
        setting = self._gpu_type(form)
        assert setting["override"] is None
        assert [option["value"] for option in setting["options"]] == ["t4", "l4", "a100"]

        response = self._put(SETTINGS_URL, data={"values": {"gpu_type": "t4"}}, admin=True, json=True)
        self._assert_status_code_is_ok(response)
        assert self._gpu_type(response.json())["override"] == "t4"
        assert self._gpu_type(self._get(SETTINGS_URL, admin=True).json())["override"] == "t4"

        response = self._put(SETTINGS_URL, data={"values": {"gpu_type": None}}, admin=True, json=True)
        self._assert_status_code_is_ok(response)
        assert self._gpu_type(self._get(SETTINGS_URL, admin=True).json())["override"] is None

    def test_invalid_value_is_rejected(self):
        response = self._put(SETTINGS_URL, data={"values": {"gpu_type": "v100"}}, admin=True, json=True)
        self._assert_status_code_is(response, 400)

    def test_link_item_has_no_settings(self):
        response = self._get("admin/extensions/example/items/docs/settings", admin=True)
        self._assert_status_code_is(response, 404)

    def test_non_admin_is_forbidden(self):
        self._assert_status_code_is(self._get(SETTINGS_URL), 403)
        response = self._put(SETTINGS_URL, data={"values": {"gpu_type": "t4"}}, json=True)
        self._assert_status_code_is(response, 403)
