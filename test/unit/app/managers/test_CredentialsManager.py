from sqlalchemy import select

from galaxy.managers.credentials import (
    build_vault_credential_reference,
    CredentialsManager,
    CredentialsModelsSet,
)
from galaxy.model import (
    Credential,
    CredentialsGroup,
    User,
    UserCredentials,
)
from galaxy.schema.credentials import SOURCE_TYPE
from galaxy.security.vault import (
    NullVault,
    UserVaultWrapper,
    Vault,
)
from .base import BaseTestCase


class TestCredentialsManager(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.credentials_manager = CredentialsManager(self.trans.sa_session, NullVault())

    def test_user_credentials(self):
        user = self._create_test_user()
        user_id = user.id
        name = "ServiceA"
        version = "1.0"
        source_type: SOURCE_TYPE = "tool"
        source_id = "tool_id"
        source_version = "tool_version"
        user_credentials = self.credentials_manager.get_user_credentials(
            user_id, source_type, source_id, source_version
        )

        user_credentials_id = self.credentials_manager.add_user_credentials(
            user_id, source_type, source_id, source_version, name, version
        )

        group_name = "group1"

        user_credential_group_id = self.credentials_manager.add_group(user_credentials_id, group_name)

        variable_name = "var1"
        variable_value = "value1"
        self.credentials_manager.add_credential(user_credential_group_id, variable_name, variable_value)

        secret_name = "secret1"
        secret_value = "value1"
        self.credentials_manager.add_credential(user_credential_group_id, secret_name, secret_value, is_secret=True)

        user_credentials_result = self.credentials_manager.get_user_credentials(
            user_id, source_type, source_id, source_version, user_credentials_id
        )
        user_credentials_obj = user_credentials_result[0][0] if user_credentials_result else None
        assert user_credentials_obj is not None, "UserCredentials object should not be None"

        self.credentials_manager.update_current_group(user_credentials_obj, user_credential_group_id)
        self.trans.sa_session.commit()

        user_credentials = self.credentials_manager.get_user_credentials(
            user_id, source_type, source_id, source_version, user_credentials_id, user_credential_group_id
        )
        for result_user_credentials, result_credentials_group, _ in user_credentials:
            assert result_user_credentials.id == user_credentials_id
            assert result_user_credentials.user_id == user_id
            assert result_user_credentials.name == name
            assert result_user_credentials.version == version
            assert result_user_credentials.source_type == source_type
            assert result_user_credentials.source_id == source_id
            assert result_user_credentials.source_version == source_version
            assert result_user_credentials.current_group_id == user_credential_group_id
            assert result_credentials_group.id == user_credential_group_id
            assert result_credentials_group.name == group_name
            assert result_credentials_group.user_credentials_id == user_credentials_id

        assert user_credentials[0][2].group_id == user_credential_group_id
        assert user_credentials[0][2].name == variable_name
        assert user_credentials[0][2].value == variable_value
        assert not user_credentials[0][2].is_secret
        assert user_credentials[0][2].is_set

        assert user_credentials[1][2].group_id == user_credential_group_id
        assert user_credentials[1][2].name == secret_name
        assert user_credentials[1][2].value is None
        assert user_credentials[1][2].is_secret
        assert user_credentials[1][2].is_set

        user_cred_map, group_map, cred_map = self.credentials_manager.index_credentials(user_credentials)

        assert (name, version) in user_cred_map
        assert (user_credentials_id, group_name) in group_map
        assert (user_credential_group_id, variable_name, False) in cred_map
        assert (user_credential_group_id, secret_name, True) in cred_map
        group_obj = user_credentials[0][1]
        new_group_name = "updated_group_name"
        self.credentials_manager.update_group(group_obj, new_group_name)
        self.trans.sa_session.commit()

        updated_credentials = self.credentials_manager.get_user_credentials(user_id)
        updated_group = updated_credentials[0][1]
        assert updated_group.name == new_group_name

        cred_obj = updated_credentials[0][2]
        if cred_obj and not cred_obj.is_secret:
            new_value = "updated_value"
            self.credentials_manager.update_credential(cred_obj, new_value, False)
            self.trans.sa_session.commit()

            final_credentials = self.credentials_manager.get_user_credentials(user_id)
            updated_cred = None
            for _, _, cred in final_credentials:
                if cred and cred.id == cred_obj.id:
                    updated_cred = cred
                    break

            assert updated_cred is not None
            assert updated_cred.value == new_value
            assert not updated_cred.is_secret
            assert updated_cred.is_set

        rows_to_delete: CredentialsModelsSet = {
            result_user_credentials,
            result_credentials_group,
            user_credentials[0][2],
            user_credentials[1][2],
        }
        self.credentials_manager.delete_rows(rows_to_delete)
        self.trans.sa_session.commit()

    def _create_test_user(self, username="user1") -> User:
        user_data = dict(email=f"{username}@user.email", username=username, password="password")
        user = self.user_manager.create(**user_data)
        return user

    def test_purge_removes_credentials(self):
        user = self._create_test_user()
        other_user = self._create_test_user("other")
        for owner in (user, other_user):
            user_credentials_id = self.credentials_manager.add_user_credentials(
                owner.id, "tool", "tool_id", "tool_version", "ServiceA", "1.0"
            )
            group_id = self.credentials_manager.add_group(user_credentials_id, "group1")
            self.credentials_manager.add_credential(group_id, "var1", "value1")
            # A secret that was never set, which needs no vault.
            self.credentials_manager.add_credential(group_id, "secret1", None, is_secret=True)
            # A group without credentials, as the API allows when they are all optional.
            self.credentials_manager.add_group(user_credentials_id, "empty")
        self.trans.sa_session.commit()

        self.credentials_manager.purge(user)

        for model_class, filter_ in (
            (UserCredentials, UserCredentials.user_id == user.id),
            (CredentialsGroup, CredentialsGroup.user_credentials_id.in_(self._user_credentials_ids(user))),
        ):
            assert not self.trans.sa_session.scalars(select(model_class).where(filter_)).all()
        assert self._credential_names() == ["secret1", "var1"]
        assert len(self.credentials_manager.get_user_credentials(other_user.id)) == 3

    def test_purge_removes_cleared_secrets_from_vault(self):
        user = self._create_test_user()
        other_user = self._create_test_user("other")
        vault = RecordingVault()
        refs = {}
        for owner in (user, other_user):
            user_credentials_id = self.credentials_manager.add_user_credentials(
                owner.id, "tool", "tool_id", "tool_version", "ServiceA", "1.0"
            )
            group_id = self.credentials_manager.add_group(user_credentials_id, "group1")
            user_vault = UserVaultWrapper(vault, owner)
            refs[owner.id] = [
                build_vault_credential_reference("tool", "tool_id", "ServiceA", "1.0", group_id, name)
                for name in ("username", "password")
            ]
            self.credentials_manager.add_credential(group_id, "username", "user", is_secret=True)
            user_vault.write_secret(refs[owner.id][0], "user")
            # Clearing an optional secret writes an empty value and leaves it not set.
            self.credentials_manager.add_credential(group_id, "password", "", is_secret=True)
            user_vault.write_secret(refs[owner.id][1], "")
        self.trans.sa_session.commit()
        vault.touched.clear()

        CredentialsManager(self.trans.sa_session, vault).purge(user)

        assert vault.touched == {f"user/{user.id}/{ref}" for ref in refs[user.id]}
        assert not any(vault.read_secret(key) for key in vault.touched)
        assert vault.read_secret(f"user/{other_user.id}/{refs[other_user.id][0]}") == "user"

    def _user_credentials_ids(self, user):
        return select(UserCredentials.id).where(UserCredentials.user_id == user.id)

    def _credential_names(self):
        return sorted(self.trans.sa_session.scalars(select(Credential.name)).all())


class RecordingVault(Vault):
    """An in-memory vault that records the keys written or deleted."""

    def __init__(self):
        self.secrets: dict[str, str] = {}
        self.touched: set[str] = set()

    def read_secret(self, key: str) -> str | None:
        return self.secrets.get(key)

    def write_secret(self, key: str, value: str) -> None:
        self.secrets[key] = value
        self.touched.add(key)

    def delete_secret(self, key: str) -> None:
        self.secrets.pop(key, None)
        self.touched.add(key)

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()
