import abc
import base64
import logging
import os
import re

import yaml
from cryptography.fernet import (
    Fernet,
    InvalidToken,
    MultiFernet,
)
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select

try:
    import hvac
except ImportError:
    hvac = None

from galaxy import model

log = logging.getLogger(__name__)

VAULT_KEY_INVALID_REGEX = re.compile(r"\s\/|\/\s|\/\/")


class InvalidVaultConfigException(Exception):
    pass


class InvalidVaultKeyException(Exception):
    pass


class InvalidVaultValueException(Exception):
    pass


class VaultReencryptionException(Exception):
    def __init__(self, keys: list[str]):
        self.keys = keys
        super().__init__(f"Could not decrypt the vault values at {len(keys)} keys: {', '.join(keys)}")


class Vault(abc.ABC):
    """
    A simple abstraction for reading/writing from external vaults.
    """

    # Whether this backend uses canonical (no-leading-slash) keys.
    # Hashicorp Vault 2.0 rejects leading/double slashes, so it must use
    # canonical keys. DatabaseVault keeps using the legacy /{prefix}/{key}
    # form used by Galaxy <= 26.0, so existing rows are found in place.
    use_canonical_keys = True

    @abc.abstractmethod
    def read_secret(self, key: str) -> str | None:
        """
        Reads a secret from the vault.

        :param key: The key to read. Typically a hierarchical path such as `/galaxy/user/1/preferences/editor`
        :return: The string value stored at the key, such as 'ace_editor'.
        """

    @abc.abstractmethod
    def write_secret(self, key: str, value: str) -> None:
        """
        Write a secret to the vault.

        :param key: The key to write to. Typically a hierarchical path such as `/galaxy/user/1/preferences/editor`
        :param value: The value to write, such as 'vscode'
        :return:
        """

    @abc.abstractmethod
    def list_secrets(self, key: str) -> list[str]:
        """
        Lists secrets at a given path.

        :param key: The key prefix to list. e.g. `/galaxy/user/1/preferences`. A trailing slash is optional.
        :return: The list of subkeys at path. e.g.
                 ['/galaxy/user/1/preferences/editor`, '/galaxy/user/1/preferences/storage`]
                 Note that only immediate subkeys are returned.
        """

    def delete_secret(self, key: str) -> None:
        """
        Eliminate a secret from the target vault.

        Ideally the entry in the target source is removed, but by default the secret is
        simply overwritten with the empty string as its value. Deleting a key that was
        never written is not an error.

        :param key: The key to delete. Typically a hierarchical path such as `/galaxy/user/1/preferences/editor`
        :return:
        """
        self.write_secret(key, "")


class NullVault(Vault):
    def read_secret(self, key: str) -> str | None:
        raise InvalidVaultConfigException(
            "No vault configured. Make sure the vault_config_file setting is defined in galaxy.yml"
        )

    def write_secret(self, key: str, value: str) -> None:
        raise InvalidVaultConfigException(
            "No vault configured. Make sure the vault_config_file setting is defined in galaxy.yml"
        )

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()


class HashicorpVault(Vault):
    def __init__(self, config, token_renewal_enabled=False):
        if not hvac:
            raise InvalidVaultConfigException(
                "Hashicorp vault library 'hvac' is not available. Make sure hvac is installed."
            )
        self.vault_address = config.get("vault_address")
        self.vault_token = config.get("vault_token")
        self.client = hvac.Client(url=self.vault_address, token=self.vault_token)
        if token_renewal_enabled:
            self._check_token_renewable()

    def _check_token_renewable(self):
        try:
            token_info = self.client.auth.token.lookup_self()
            data = token_info.get("data", {})
            renewable = data.get("renewable", False)
            ttl = data.get("ttl", 0)
            if not renewable:
                log.error(
                    "Hashicorp Vault token is not renewable, but vault_token_renewal_interval is set. "
                    "The token will expire and cannot be renewed. "
                    "Generate a renewable token with: vault token create -policy=<policy> -ttl=1h -explicit-max-ttl=720h -renewable"
                )
            elif ttl > 0:
                log.info("Hashicorp Vault token is renewable (TTL: %ds).", ttl)
            else:
                log.info("Hashicorp Vault token is renewable (no TTL).")
        except Exception:
            log.exception("Failed to look up Hashicorp Vault token info.")

    def renew_token(self):
        """Renew the Vault token. Intended to be called periodically by a Celery Beat task."""
        result = self.client.auth.token.renew_self()
        auth_data = result.get("auth", {})
        new_ttl = auth_data.get("lease_duration", 0)
        renewable = auth_data.get("renewable", False)
        if not renewable:
            log.error(
                "Hashicorp Vault token is no longer renewable (max TTL likely reached). A new token must be configured."
            )
        else:
            log.debug("Hashicorp Vault token renewed successfully (new TTL: %ds).", new_ttl)

    def read_secret(self, key: str) -> str | None:
        try:
            response = self.client.secrets.kv.read_secret_version(path=key)
            return response["data"]["data"].get("value")
        except hvac.exceptions.InvalidPath:
            return self._read_legacy_and_migrate(key)
        except hvac.exceptions.Forbidden:
            log.error(
                "Permission denied reading secret at key: %s. "
                "The Vault token may have expired. Check token renewal configuration.",
                key,
            )
            return None

    def _read_legacy_and_migrate(self, key: str) -> str | None:
        # Galaxy <= 26.0 emitted a leading slash in Vault paths, which hvac's
        # format_url turned into a double-slash KV v2 key. Vault 1.x accepted
        # it silently; Vault 2.0 rejects it. Fall back to reading the legacy
        # form and rewrite under the canonical key so the secret survives the
        # Galaxy upgrade. This fallback can be removed after a deprecation
        # window once operators have migrated.
        legacy = f"/{key}"
        try:
            response = self.client.secrets.kv.read_secret_version(path=legacy)
        except (hvac.exceptions.InvalidPath, hvac.exceptions.InvalidRequest):
            log.exception(f"Failed to read secret from Hashicorp Vault at key: {key}")
            return None
        value = response["data"]["data"].get("value")
        if value is not None:
            log.warning("Migrating legacy non-canonical Vault secret to canonical path: %s", key)
            self.client.secrets.kv.v2.create_or_update_secret(path=key, secret={"value": value})
        return value

    def write_secret(self, key: str, value: str) -> None:
        try:
            self.client.secrets.kv.v2.create_or_update_secret(path=key, secret={"value": value})
        except hvac.exceptions.Forbidden:
            log.error(
                "Permission denied writing secret at key: %s. "
                "The Vault token may have expired. Check token renewal configuration.",
                key,
            )
            raise

    def delete_secret(self, key: str) -> None:
        # Overwriting the value would keep the secret in the earlier versions of the key.
        try:
            self.client.secrets.kv.v2.delete_metadata_and_all_versions(path=key)
        except hvac.exceptions.Forbidden:
            log.warning(
                "Permission denied deleting secret at key: %s, overwriting it instead. Earlier versions of "
                "the secret are kept. Allow the Vault token to delete the key's metadata to remove them.",
                key,
            )
            super().delete_secret(key)

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()


class DatabaseVault(Vault):
    use_canonical_keys = False

    def __init__(self, sa_session, config):
        self.sa_session = sa_session
        self.encryption_keys = config.get("encryption_keys")
        self.fernet_keys = [Fernet(key.encode("utf-8")) for key in self.encryption_keys]
        # Set to false once ``scripts/reencrypt_vault.py`` has rewritten the values written by
        # earlier Galaxy releases, to refuse a value that isn't bound to its key.
        self.allow_unbound_values = config.get("allow_unbound_values", True)

    def _get_multi_fernet(self) -> MultiFernet:
        return MultiFernet(self.fernet_keys)

    def _get_bound_multi_fernet(self, key: str) -> MultiFernet:
        # Since Galaxy 26.2 a value is encrypted with a key derived from the encryption key
        # and the vault key, so it only decrypts at the vault key it was written to. Earlier
        # releases encrypted with the encryption key itself.
        return MultiFernet(
            [
                Fernet(
                    base64.urlsafe_b64encode(
                        HKDF(
                            algorithm=hashes.SHA256(),
                            length=32,
                            salt=None,
                            info=b"galaxy-vault-value:" + key.encode("utf-8"),
                        ).derive(base64.urlsafe_b64decode(encryption_key))
                    )
                )
                for encryption_key in self.encryption_keys
            ]
        )

    def _update_or_create(self, key: str, value: str | None) -> model.Vault:
        vault_entry = self._get_vault_value(key)
        if vault_entry:
            if value:
                vault_entry.value = value
                self.sa_session.merge(vault_entry)
                self.sa_session.commit()
        else:
            # recursively create parent keys
            parent_key, _, _ = key.rpartition("/")
            if parent_key:
                self._update_or_create(parent_key, None)
            vault_entry = model.Vault(key=key, value=value, parent_key=parent_key or None)
            self.sa_session.merge(vault_entry)
            self.sa_session.commit()
        return vault_entry

    def _encrypt(self, key: str, value: str) -> str:
        return self._get_bound_multi_fernet(key).encrypt(value.encode("utf-8")).decode("utf-8")

    def _decrypt(self, key: str, token: str, allow_unbound: bool) -> str:
        """Raises ``InvalidToken`` for a value written at another key or with an unknown encryption key."""
        token_bytes = token.encode("utf-8")
        try:
            return self._get_bound_multi_fernet(key).decrypt(token_bytes).decode("utf-8")
        except InvalidToken:
            pass
        value = self._get_multi_fernet().decrypt(token_bytes).decode("utf-8")
        if not allow_unbound:
            raise InvalidVaultValueException(
                f"Vault value at key {key} is not bound to its key. Run scripts/reencrypt_vault.py to rewrite it."
            )
        return value

    def read_secret(self, key: str) -> str | None:
        key_obj = self._get_vault_value(key)
        if key_obj and key_obj.value:
            return self._decrypt(key, key_obj.value, allow_unbound=self.allow_unbound_values)
        return None

    def write_secret(self, key: str, value: str) -> None:
        self._update_or_create(key=key, value=self._encrypt(key, value))

    def delete_secret(self, key: str) -> None:
        if vault_entry := self._get_vault_value(key):
            self.sa_session.delete(vault_entry)
            self.sa_session.commit()

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()

    def reencrypt_secrets(self) -> int:
        """
        Rewrite every value with the first encryption key, bound to its key.

        Values written by earlier Galaxy releases are accepted here even if ``allow_unbound_values``
        is false. The rows are locked until all are rewritten, so a value written meanwhile is kept.
        If any value can't be decrypted, nothing is rewritten and ``VaultReencryptionException``
        lists their keys. Once this has run, the other encryption keys can be removed.

        :return: the number of values rewritten
        """
        stmt = select(model.Vault).where(model.Vault.value.is_not(None)).order_by(model.Vault.key).with_for_update()
        count = 0
        failed_keys = []
        try:
            for vault_entry in self.sa_session.scalars(stmt).all():
                if not vault_entry.value:
                    continue
                try:
                    value = self._decrypt(vault_entry.key, vault_entry.value, allow_unbound=True)
                except InvalidToken:
                    failed_keys.append(vault_entry.key)
                    continue
                vault_entry.value = self._encrypt(vault_entry.key, value)
                count += 1
            if failed_keys:
                raise VaultReencryptionException(failed_keys)
        except Exception:
            self.sa_session.rollback()
            raise
        self.sa_session.commit()
        return count

    def _get_vault_value(self, key):
        stmt = select(model.Vault).filter_by(key=key).limit(1)
        return self.sa_session.scalars(stmt).first()


class UserVaultWrapper(Vault):
    def __init__(self, vault: Vault, user):
        self.vault = vault
        self.user = user

    def read_secret(self, key: str) -> str | None:
        if self.user:
            return self.vault.read_secret(f"user/{self.user.id}/{key}")
        else:
            return None

    def write_secret(self, key: str, value: str) -> None:
        return self.vault.write_secret(f"user/{self.user.id}/{key}", value)

    def delete_secret(self, key: str) -> None:
        return self.vault.delete_secret(f"user/{self.user.id}/{key}")

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()


class VaultKeyValidationWrapper(Vault):
    """
    A decorator to standardize and validate vault key paths
    """

    def __init__(self, vault: Vault):
        self.vault = vault

    @staticmethod
    def validate_key(key):
        if not key:
            return False
        return not VAULT_KEY_INVALID_REGEX.search(key)

    def normalize_key(self, key):
        # remove leading and trailing slashes
        key = key.strip("/")
        if not self.validate_key(key):
            raise InvalidVaultKeyException(
                f"Vault key: {key} is invalid. Make sure that it is not empty, contains double slashes or contains"
                "whitespace before or after the separator."
            )
        return key

    def read_secret(self, key: str) -> str | None:
        key = self.normalize_key(key)
        return self.vault.read_secret(key)

    def write_secret(self, key: str, value: str) -> None:
        key = self.normalize_key(key)
        return self.vault.write_secret(key, value)

    def delete_secret(self, key: str) -> None:
        key = self.normalize_key(key)
        return self.vault.delete_secret(key)

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()


class VaultKeyPrefixWrapper(Vault):
    """
    Adds a prefix to all vault keys, such as the galaxy instance id
    """

    def __init__(self, vault: Vault, prefix: str):
        self.vault = vault
        # Strip conventional outer slashes so admins can write `/galaxy`,
        # `galaxy`, or `/galaxy/` interchangeably in config. Reject empty
        # prefixes or prefixes that would be invalid in either canonical or
        # legacy form (double slashes or whitespace adjacent to a slash).
        stripped = prefix.strip("/")
        if not stripped or VAULT_KEY_INVALID_REGEX.search(stripped):
            raise InvalidVaultConfigException(
                f"Vault path_prefix {prefix!r} is invalid: must be non-empty and must not contain "
                "double slashes or whitespace adjacent to a slash."
            )
        self.prefix = stripped

    def _prefixed(self, key: str) -> str:
        if self.vault.use_canonical_keys:
            return f"{self.prefix}/{key}"
        return f"/{self.prefix}/{key}"

    def read_secret(self, key: str) -> str | None:
        return self.vault.read_secret(self._prefixed(key))

    def write_secret(self, key: str, value: str) -> None:
        return self.vault.write_secret(self._prefixed(key), value)

    def delete_secret(self, key: str) -> None:
        return self.vault.delete_secret(self._prefixed(key))

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()


class VaultFactory:
    @staticmethod
    def load_vault_config(vault_conf_yml: str) -> dict | None:
        if os.path.exists(vault_conf_yml):
            with open(vault_conf_yml) as f:
                return yaml.safe_load(f)
        return None

    @staticmethod
    def from_vault_type(app, vault_type: str | None, cfg: dict) -> Vault:
        vault: Vault
        if vault_type == "hashicorp":
            token_renewal_enabled = app.config.vault_token_renewal_interval > 0
            vault = HashicorpVault(cfg, token_renewal_enabled=token_renewal_enabled)
        elif vault_type == "database":
            vault = DatabaseVault(app.model.context, cfg)
        else:
            raise InvalidVaultConfigException(f"Unknown vault type: {vault_type}")
        vault_prefix = cfg.get("path_prefix") or "/galaxy"
        return VaultKeyValidationWrapper(VaultKeyPrefixWrapper(vault, prefix=vault_prefix))

    @staticmethod
    def from_app(app) -> Vault:
        vault_config = VaultFactory.load_vault_config(app.config.vault_config_file)
        if vault_config:
            return VaultFactory.from_vault_type(app, vault_config.get("type", None), vault_config)
        log.warning("No vault configured. We recommend defining the vault_config_file setting in galaxy.yml")
        return NullVault()


def is_vault_configured(vault: Vault) -> bool:
    return not isinstance(vault, NullVault)


def _unwrap_vault(vault: Vault) -> Vault:
    """Unwrap decorator layers to get the underlying vault implementation."""
    while hasattr(vault, "vault"):
        vault = vault.vault
    return vault


def renew_vault_token_if_needed(vault: Vault) -> None:
    """Renew the Hashicorp Vault token if the vault is a HashicorpVault.

    Intended to be called from a Celery Beat periodic task.
    """
    inner = _unwrap_vault(vault)
    if isinstance(inner, HashicorpVault):
        inner.renew_token()
