from sqlalchemy import select

from galaxy.model import UserFileSource
from galaxy.model.db.user import get_user_by_email
from galaxy.security.vault import UserVaultWrapper
from galaxy_test.driver import integration_util

FILE_SOURCE_TEMPLATES = """
- id: secret_directory
  version: 0
  name: Secret Directory
  description: A directory named by a secret.
  configuration:
    type: posix
    root: "/tmp/{{ secrets.directory }}"
  secrets:
    directory:
      help: The name of the directory.
"""


class TestPurgeUserFileSourcesIntegration(
    integration_util.IntegrationTestCase,
    integration_util.ConfiguresFileSourceTemplates,
    integration_util.ConfiguresDatabaseVault,
):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls._configure_database_vault(config)
        cls._configure_file_source_template_catalog(FILE_SOURCE_TEMPLATES, config)
        config["allow_user_deletion"] = True

    def test_purge_user_purges_file_sources(self):
        test_user_email = "purge-file-sources@vault.test"
        payload = {
            "name": "My Directory",
            "template_id": "secret_directory",
            "template_version": 0,
            "variables": {},
            "secrets": {"directory": "secret-name"},
        }
        with self._different_user(test_user_email):
            response = self._post("file_source_instances", data=payload, json=True)
            self._assert_status_code_is_ok(response)
            vault_key = f"file_source_config/{response.json()['uuid']}/directory"
        user = get_user_by_email(self._app.model.session, test_user_email)
        assert user
        user_vault = UserVaultWrapper(self._app.vault, user)
        assert user_vault.read_secret(vault_key) == "secret-name"

        user_id = self._app.security.encode_id(user.id)
        self._assert_status_code_is(self._delete(f"users/{user_id}", data={"purge": True}, admin=True, json=True), 200)

        user_file_source = self._app.model.session.scalars(select(UserFileSource).filter_by(user_id=user.id)).one()
        assert user_file_source.purged
        assert not user_file_source.active
        assert user_vault.read_secret(vault_key) is None
