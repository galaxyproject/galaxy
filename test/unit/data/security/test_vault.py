import os
import string
import tempfile
from unittest.mock import MagicMock

import hvac
import pytest
from cryptography.fernet import InvalidToken

from galaxy.model.unittest_utils.data_app import (
    GalaxyDataTestApp,
    GalaxyDataTestConfig,
)
from galaxy.security.vault import (
    _unwrap_vault,
    DatabaseVault,
    HashicorpVault,
    InvalidVaultConfigException,
    InvalidVaultKeyException,
    renew_vault_token_if_needed,
    UserVaultWrapper,
    Vault,
    VaultFactory,
    VaultKeyPrefixWrapper,
    VaultKeyValidationWrapper,
)
from galaxy.util.unittest import TestCase


class AbstractTestCases:
    """Test classes that should not be collected.

    Classes derived from unittest.TestCase are collected only if they are at the
    module level: https://stackoverflow.com/a/25695512/4503125

    This workaround is needed because unittest/pytest try to collect test
    classes even if they are abstract, and therefore their tests fails.
    """

    class VaultTestBase(TestCase):
        vault: Vault

        def test_read_write_secret(self):
            self.vault.write_secret("my/test/secret", "hello world")
            assert self.vault.read_secret("my/test/secret") == "hello world"

        def test_overwrite_secret(self):
            self.vault.write_secret("my/new/secret", "hello world")
            self.vault.write_secret("my/new/secret", "hello overwritten")
            assert self.vault.read_secret("my/new/secret") == "hello overwritten"

        def test_delete_secret(self):
            self.vault.write_secret("my/deleted/secret", "hello world")
            self.vault.delete_secret("my/deleted/secret")
            assert self.vault.read_secret("my/deleted/secret") is None

        def test_delete_missing_secret(self):
            self.vault.delete_secret("my/never/written")
            assert self.vault.read_secret("my/never/written") is None

        def test_delete_user_secret(self):
            user = MagicMock(id=1)
            user_vault = UserVaultWrapper(self.vault, user)
            user_vault.write_secret("preferences/token", "hello world")
            self.vault.write_secret("user/2/preferences/token", "other user")
            user_vault.delete_secret("preferences/token")
            assert user_vault.read_secret("preferences/token") is None
            assert self.vault.read_secret("user/2/preferences/token") == "other user"

        def test_valid_paths(self):
            with self.assertRaises(InvalidVaultKeyException):
                self.vault.write_secret("", "hello world")
            with self.assertRaises(InvalidVaultKeyException):
                self.vault.write_secret("my//new/secret", "hello world")
            with self.assertRaises(InvalidVaultKeyException):
                self.vault.write_secret("my/ /new/secret", "hello world")
            # leading and trailing slashes should be ignored
            self.vault.write_secret("/my/new/secret with space/", "hello overwritten")
            assert self.vault.read_secret("my/new/secret with space") == "hello overwritten"


VAULT_CONF_HASHICORP = os.path.join(os.path.dirname(__file__), "fixtures/vault_conf_hashicorp.yml")


@pytest.mark.skipif(
    not os.environ.get("VAULT_ADDRESS") or not os.environ.get("VAULT_TOKEN"),
    reason="VAULT_ADDRESS and VAULT_TOKEN env vars not set",
)
class TestHashicorpVault(AbstractTestCases.VaultTestBase):
    def setUp(self) -> None:
        with (
            tempfile.NamedTemporaryFile(mode="w", prefix="vault_hashicorp", delete=False) as tempconf,
            open(VAULT_CONF_HASHICORP) as f,
        ):
            content = string.Template(f.read()).safe_substitute(
                vault_address=os.environ.get("VAULT_ADDRESS"), vault_token=os.environ.get("VAULT_TOKEN")
            )
            tempconf.write(content)
            self.vault_temp_conf = tempconf.name
        config = GalaxyDataTestConfig(vault_config_file=self.vault_temp_conf, vault_token_renewal_interval=0)
        app = GalaxyDataTestApp(config=config)
        self.vault = VaultFactory.from_app(app)

    def test_renew_token(self):
        """Test that vault token renewal works against a real Hashicorp Vault."""
        inner = _unwrap_vault(self.vault)
        assert isinstance(inner, HashicorpVault), f"Expected HashicorpVault, got {type(inner)}"
        inner.renew_token()

    def test_renew_vault_token_if_needed(self):
        """Test the full renewal path through renew_vault_token_if_needed with a real Vault."""
        renew_vault_token_if_needed(self.vault)

    def test_delete_secret_removes_earlier_versions(self):
        self.vault.write_secret("my/versioned/secret", "first")
        self.vault.write_secret("my/versioned/secret", "second")
        self.vault.delete_secret("my/versioned/secret")
        inner = _unwrap_vault(self.vault)
        assert isinstance(inner, HashicorpVault)
        with pytest.raises(hvac.exceptions.InvalidPath):
            inner.client.secrets.kv.v2.read_secret_metadata(path="my_galaxy_instance/my/versioned/secret")

    def tearDown(self) -> None:
        os.remove(self.vault_temp_conf)


VAULT_CONF_DATABASE = os.path.join(os.path.dirname(__file__), "fixtures/vault_conf_database.yml")
VAULT_CONF_DATABASE_ROTATED = os.path.join(os.path.dirname(__file__), "fixtures/vault_conf_database_rotated.yml")
VAULT_CONF_DATABASE_INVALID = os.path.join(os.path.dirname(__file__), "fixtures/vault_conf_database_invalid_keys.yml")


class TestDatabaseVault(AbstractTestCases.VaultTestBase):
    def setUp(self) -> None:
        config = GalaxyDataTestConfig(vault_config_file=VAULT_CONF_DATABASE)
        app = GalaxyDataTestApp(config=config)
        self.vault = VaultFactory.from_app(app)

    def test_rotate_keys(self):
        config = GalaxyDataTestConfig(vault_config_file=VAULT_CONF_DATABASE)
        app = GalaxyDataTestApp(config=config)
        vault = VaultFactory.from_app(app)
        vault.write_secret("my/rotated/secret", "hello rotated")

        # should succeed after rotation
        app.config.vault_config_file = VAULT_CONF_DATABASE_ROTATED  # type: ignore[attr-defined]
        vault = VaultFactory.from_app(app)
        assert vault.read_secret("my/rotated/secret") == "hello rotated"

    def test_wrong_keys(self):
        config = GalaxyDataTestConfig(vault_config_file=VAULT_CONF_DATABASE)
        app = GalaxyDataTestApp(config=config)
        vault = VaultFactory.from_app(app)
        vault.write_secret("my/incorrect/secret", "hello incorrect")

        # should fail because decryption keys are the wrong
        app.config.vault_config_file = VAULT_CONF_DATABASE_INVALID  # type: ignore[attr-defined]
        vault = VaultFactory.from_app(app)
        with self.assertRaises(InvalidToken):
            vault.read_secret("my/incorrect/secret")

    def test_database_vault_keeps_legacy_leading_slash_location(self):
        # DatabaseVault never had the hvac double-slash problem, so it keeps the
        # pre-26.1 leading-slash key location to avoid orphaning existing secrets.
        config = GalaxyDataTestConfig(vault_config_file=VAULT_CONF_DATABASE)
        app = GalaxyDataTestApp(config=config)
        vault = VaultFactory.from_app(app)

        vault.write_secret("my/legacy/secret", "legacy value")

        inner = _unwrap_vault(vault)
        assert isinstance(inner, DatabaseVault)
        # The prefix is 'my_galaxy_instance' (from vault_conf_database.yml). The
        # secret must be stored under the legacy leading-slash key, matching what
        # pre-26.1 Galaxy wrote so upgraded instances can still read it.
        assert inner._get_vault_value("/my_galaxy_instance/my/legacy/secret") is not None
        assert inner._get_vault_value("my_galaxy_instance/my/legacy/secret") is None
        assert vault.read_secret("my/legacy/secret") == "legacy value"


def _make_mocked_hashicorp_vault() -> HashicorpVault:
    inner = HashicorpVault.__new__(HashicorpVault)
    inner.client = MagicMock()
    return inner


@pytest.mark.parametrize("prefix", ["/galaxy", "galaxy", "/galaxy/"])
def test_vault_key_prefix_wrapper_emits_canonical_path(prefix):
    # Admins may write path_prefix with or without surrounding slashes; all
    # canonical spellings must produce the same canonical Vault path. Vault 2.0
    # rejects leading or double slashes in URLs.
    inner = _make_mocked_hashicorp_vault()
    inner.client.secrets.kv.read_secret_version.return_value = {"data": {"data": {"value": "v"}}}
    vault = VaultKeyValidationWrapper(VaultKeyPrefixWrapper(inner, prefix=prefix))

    assert vault.read_secret("user/1/preferences/editor") == "v"
    inner.client.secrets.kv.read_secret_version.assert_called_once_with(path="galaxy/user/1/preferences/editor")

    vault.write_secret("user/1/preferences/editor", "vscode")
    inner.client.secrets.kv.v2.create_or_update_secret.assert_called_once_with(
        path="galaxy/user/1/preferences/editor", secret={"value": "vscode"}
    )


@pytest.mark.parametrize("prefix", ["/galaxy", "galaxy", "/galaxy/"])
def test_vault_key_prefix_wrapper_emits_legacy_leading_slash_path_for_database_vault(prefix):
    # DatabaseVault keeps the legacy leading-slash location because use_canonical_keys=False.
    # The wrapper must prepend a single leading slash regardless of how the prefix is spelled.
    inner = _make_mocked_hashicorp_vault()
    inner.client.secrets.kv.read_secret_version.return_value = {"data": {"data": {"value": "v"}}}
    inner.use_canonical_keys = False
    vault = VaultKeyValidationWrapper(VaultKeyPrefixWrapper(inner, prefix=prefix))

    assert vault.read_secret("user/1/preferences/editor") == "v"
    inner.client.secrets.kv.read_secret_version.assert_called_once_with(path="/galaxy/user/1/preferences/editor")

    vault.write_secret("user/1/preferences/editor", "vscode")
    inner.client.secrets.kv.v2.create_or_update_secret.assert_called_once_with(
        path="/galaxy/user/1/preferences/editor", secret={"value": "vscode"}
    )


@pytest.mark.parametrize("prefix", ["", "/", "gal//axy", "gal /axy", "gal/ axy"])
def test_vault_key_prefix_wrapper_rejects_invalid_prefix(prefix):
    # Anything that would still produce a non-canonical Vault path after
    # stripping outer slashes must raise at construction time rather than
    # silently getting normalized into something hvac sends on the wire.
    with pytest.raises(InvalidVaultConfigException):
        VaultKeyPrefixWrapper(_make_mocked_hashicorp_vault(), prefix=prefix)


def test_hashicorp_vault_read_migrates_legacy_double_slash_secret():
    inner = _make_mocked_hashicorp_vault()
    # First canonical read raises InvalidPath; legacy read returns a value.
    inner.client.secrets.kv.read_secret_version.side_effect = [
        hvac.exceptions.InvalidPath(),
        {"data": {"data": {"value": "legacy-value"}}},
    ]

    value = inner.read_secret("galaxy/user/1/x")

    assert value == "legacy-value"
    assert inner.client.secrets.kv.read_secret_version.call_args_list[0].kwargs == {"path": "galaxy/user/1/x"}
    assert inner.client.secrets.kv.read_secret_version.call_args_list[1].kwargs == {"path": "/galaxy/user/1/x"}
    inner.client.secrets.kv.v2.create_or_update_secret.assert_called_once_with(
        path="galaxy/user/1/x", secret={"value": "legacy-value"}
    )


def test_hashicorp_vault_read_missing_returns_none_without_rewrite():
    inner = _make_mocked_hashicorp_vault()
    inner.client.secrets.kv.read_secret_version.side_effect = hvac.exceptions.InvalidPath()

    assert inner.read_secret("galaxy/user/1/missing") is None
    inner.client.secrets.kv.v2.create_or_update_secret.assert_not_called()


def test_hashicorp_vault_delete_removes_canonical_and_legacy_keys():
    inner = _make_mocked_hashicorp_vault()
    inner.client.secrets.kv.v2.delete_metadata_and_all_versions.side_effect = [None, hvac.exceptions.InvalidRequest()]
    vault = VaultKeyValidationWrapper(VaultKeyPrefixWrapper(inner, prefix="/galaxy"))

    UserVaultWrapper(vault, MagicMock(id=1)).delete_secret("preferences/token")

    paths = [c.kwargs["path"] for c in inner.client.secrets.kv.v2.delete_metadata_and_all_versions.call_args_list]
    assert paths == ["galaxy/user/1/preferences/token", "/galaxy/user/1/preferences/token"]
    inner.client.secrets.kv.v2.create_or_update_secret.assert_not_called()


def test_hashicorp_vault_delete_without_permission_overwrites_secret():
    inner = _make_mocked_hashicorp_vault()
    inner.client.secrets.kv.v2.delete_metadata_and_all_versions.side_effect = hvac.exceptions.Forbidden()

    inner.delete_secret("galaxy/user/1/x")

    inner.client.secrets.kv.v2.delete_metadata_and_all_versions.assert_called_once_with(path="galaxy/user/1/x")
    inner.client.secrets.kv.v2.create_or_update_secret.assert_called_once_with(
        path="galaxy/user/1/x", secret={"value": ""}
    )
