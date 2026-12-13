import os
from typing import (
    cast,
)
from uuid import (
    UUID,
    uuid4,
)

import pytest
import responses
from pydantic import (
    UUID4,
    ValidationError,
)
from requests.exceptions import HTTPError
from sqlalchemy import select
from yaml import safe_load

from galaxy.exceptions import (
    InternalServerError,
    MessageException,
    RequestParameterInvalidException,
    RequestParameterMissingException,
)
from galaxy.files import (
    ConfiguredFileSources,
    FileSourcesUserContext,
    USER_FILE_SOURCES_SCHEME,
)
from galaxy.files.plugins import FileSourcePluginsConfig
from galaxy.files.sources import dropbox
from galaxy.files.templates import ConfiguredFileSourceTemplates
from galaxy.files.templates.examples import get_example
from galaxy.managers._config_templates import prepare_environment_from_root
from galaxy.managers.file_source_instances import (
    CreateInstancePayload,
    FileSourceInstancesManager,
    ModifyInstancePayload,
    referenced_user_file_source_ids,
    TemplateFormDataRequest,
    TestUpdateInstancePayload,
    TestUpgradeInstancePayload,
    UpdateInstancePayload,
    UpdateInstanceSecretPayload,
    UpgradeInstancePayload,
    UserDefinedFileSourcesConfig,
    UserDefinedFileSourcesImpl,
    UserFileSourceModel,
)
from galaxy.model import (
    get_uuid,
    UserFileSource,
)
from galaxy.schema.schema import OAuth2State
from galaxy.security.vault import (
    NullVault,
    Vault,
)
from galaxy.util import config_templates
from galaxy.util.config_templates import (
    RawTemplateConfig,
    TemplateEnvironmentEntry,
    TemplateEnvironmentSecret,
    TemplateEnvironmentVariable,
)
from .base import BaseTestCase

SIMPLE_FILE_SOURCE_NAME = "myfilesource"
SIMPLE_FILE_SOURCE_DESCRIPTION = "a description of my file source"


class Config:
    file_source_templates: list[RawTemplateConfig] | None = None
    file_source_templates_config_file: str | None = None

    def __init__(self, templates: list[RawTemplateConfig]):
        self.file_source_templates = templates


def home_directory_template(tmp_path):
    return {
        "id": "home_directory",
        "name": "Home Directory",
        "description": "Your Home Directory on this System",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ user.username }}"),
            "writable": True,
        },
    }


def invalid_home_directory_template(tmp_path):
    # create a jinja runtime problem - so the template loads but the expansion fails.
    return {
        "id": "invalid_home_directory",
        "name": "Home Directory",
        "description": "Your Home Directory on this System",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ username }}"),  # should be user.username
            "writable": True,
        },
    }


def invalid_home_directory_template_type_error(tmp_path):
    # create a runtime problem - so the template loads but the expansion fails
    # because pydantic error related to typing
    return {
        "id": "invalid_home_directory",
        "name": "Home Directory",
        "description": "Your Home Directory on this System",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ user.username }}"),
            "writable": "{{ username }}",
        },
    }


def secret_directory_template(tmp_path):
    return {
        "id": "admin_secret_directory",
        "name": "Secret Directory",
        "description": "An directory constructed from admin secrets.",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ environment.var }}/{{ environment.sec }}"),
            "writable": True,
        },
        "environment": {
            "var": {
                "type": "variable",
                "variable": "GX_UNIT_TEST_SECRET_HOME_VAR",
            },
            "sec": {
                "type": "secret",
                "vault_key": "secret_directory_file_source/my_secret",
            },
        },
    }


def secret_directory_template_with_defaults(tmp_path):
    return {
        "id": "admin_secret_directory",
        "name": "Secret Directory",
        "description": "An directory constructed from admin secrets.",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ environment.var }}/{{ environment.sec }}"),
            "writable": True,
        },
        "environment": {
            "var": {
                "type": "variable",
                "variable": "GX_UNIT_TEST_SECRET_HOME_VAR_2",
                "default": "fine_default_var",
            },
            "sec": {
                "type": "secret",
                "vault_key": "secret_directory_file_source/my_secret_2",
                "default": "fine_default_sec",
            },
        },
    }


def simple_variable_template(tmp_path):
    return {
        "id": "simple_variable",
        "name": "Simple Variable Driven Example",
        "description": "This is a simple description",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ user.username }}/{{ variables.var1 }}"),
        },
        "variables": {
            "var1": {
                "type": "string",
                "help": "This is some simple help.",
            },
        },
    }


def simple_vault_template(tmp_path):
    return {
        "id": "simple_vault",
        "name": "Simple Vault",
        "description": "This is a simple description",
        "configuration": {
            "type": "posix",
            "root": str(tmp_path / "{{ user.username }}/{{ secrets.sec1 }}"),
        },
        "secrets": {
            "sec1": {
                "help": "This is some simple help.",
            },
        },
    }


SIMPLE_VAULT_CREATE_PAYLOAD = CreateInstancePayload(
    name=SIMPLE_FILE_SOURCE_NAME,
    description=SIMPLE_FILE_SOURCE_DESCRIPTION,
    template_id="simple_vault",
    template_version=0,
    variables={},
    secrets={"sec1": "foosec"},
)
UPGRADE_EXAMPLE = get_example("testing_multi_version_with_secrets.yml")
UPGRADE_INITIAL_PAYLOAD = CreateInstancePayload(
    name="My Upgradable Disk",
    template_id="secure_disk",
    template_version=0,
    secrets={
        "sec1": "moocow",
    },
    variables={},
)


class TestFileSourcesTestCase(BaseTestCase):
    manager: FileSourceInstancesManager
    file_sources: UserDefinedFileSourcesImpl

    def test_create_posix(self, tmp_path):
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        uri_root = user_file_source.uri_root
        match = self.file_sources.find_best_match(uri_root)
        assert match
        assert match.score == len(uri_root)
        file_source = match.file_source
        assert file_source
        assert file_source.label == SIMPLE_FILE_SOURCE_NAME
        assert file_source.doc == SIMPLE_FILE_SOURCE_DESCRIPTION
        assert file_source.get_scheme() == USER_FILE_SOURCES_SCHEME
        assert file_source.get_uri_root() == uri_root

    def test_oauth2_flow(self, tmp_path, monkeypatch):

        json = {
            "refresh_token": "my_test_refresh_token",
        }

        def mock_get_token_from_code_raw(
            code,
            client_pair,
            config,
            redirect_uri,
        ):
            return MockResponse(json)

        monkeypatch.setattr(config_templates, "get_token_from_code_raw", mock_get_token_from_code_raw)

        self._init_dropbox_env(tmp_path, monkeypatch)

        authorize_url = self.manager.template_oauth2(self.trans, "dropbox", 0).authorize_url
        from urllib.parse import (
            parse_qs,
            urlparse,
        )

        parse_result = urlparse(authorize_url)
        assert parse_result.hostname == "www.dropbox.com"
        assert parse_result.path == "/oauth2/authorize"
        query_params = parse_qs(parse_result.query)
        assert "state" in query_params
        state_param = query_params["state"]
        state = OAuth2State.decode(state_param[0])
        assert state.route == "file_source_instances/dropbox/0"
        redirect_url = self.manager.handle_authorization_code(
            self.trans,
            "moocow",
            state,
        )
        parse_result = urlparse(redirect_url)
        query_params = parse_qs(parse_result.query)
        assert "uuid" in query_params
        uuid_param = query_params["uuid"]
        uuid = uuid_param[0]

        user_vault = self.trans.user_vault
        config_secret_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        assert user_vault.read_secret(config_secret_key)

        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="dropbox",
            template_version=0,
            variables={},
            secrets={},
            uuid=uuid,
        )
        user_object = self._create_instance(create_payload)
        assert get_uuid(user_object.uuid) == get_uuid(uuid)

    def test_oauth2_access_token_injection_during_verify(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)

        uuid = uuid4().hex
        user_vault = self.trans.user_vault
        config_secret_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        user_vault.write_secret(config_secret_key, "test_refresh_token")
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="dropbox",
            template_version=0,
            variables={},
            secrets={},
            uuid=uuid,
        )
        self._create_instance(create_payload)
        json = {
            "access_token": "my_test_access_token",
        }

        def mock_get_token_from_refresh_raw(refresh_token, client_pair, config):
            return MockResponse(json)

        fsspec_fs_init_kwd = {}

        class MockDropboxDriveFileSystem:
            def __init__(self, **kwd):
                fsspec_fs_init_kwd.update(kwd)

            def ls(self, path, detail=True):
                return []

        monkeypatch.setattr(config_templates, "get_token_from_refresh_raw", mock_get_token_from_refresh_raw)
        monkeypatch.setattr(dropbox, "DropboxDriveFileSystem", MockDropboxDriveFileSystem)
        monkeypatch.setattr(dropbox.DropboxFilesSource, "required_module", MockDropboxDriveFileSystem)
        status = self.manager.plugin_status(self.trans, create_payload)
        assert status.oauth2_access_token_generation
        assert not status.oauth2_access_token_generation.is_not_ok
        assert status.connection
        assert not status.connection.is_not_ok
        assert fsspec_fs_init_kwd["token"] == "my_test_access_token"

    def test_serialization_mints_no_tokens_when_no_sources_referenced(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)
        self._create_dropbox_oauth_source(uuid4().hex)
        self._create_dropbox_oauth_source(uuid4().hex)
        calls = self._count_refresh_token_mints(monkeypatch)
        as_dicts = self.file_sources.user_file_sources_to_dicts(
            True,
            cast(FileSourcesUserContext, self.trans),
            referenced_uris=set(),
        )
        assert calls == []
        assert as_dicts == []

    def test_serialization_mints_only_referenced_source(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)
        referenced_uuid = uuid4().hex
        self._create_dropbox_oauth_source(referenced_uuid)
        self._create_dropbox_oauth_source(uuid4().hex)
        calls = self._count_refresh_token_mints(monkeypatch)
        as_dicts = self.file_sources.user_file_sources_to_dicts(
            True,
            cast(FileSourcesUserContext, self.trans),
            referenced_uris={f"gxuserfiles://{referenced_uuid}/some/path"},
        )
        assert calls == [f"refresh_token_{referenced_uuid}"]
        assert len(as_dicts) == 1
        assert UUID(as_dicts[0]["id"]).hex == referenced_uuid
        assert as_dicts[0]["access_token"] == "my_test_access_token"

    def test_serialization_without_reference_filter_includes_all_sources(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)
        self._create_dropbox_oauth_source(uuid4().hex)
        self._create_dropbox_oauth_source(uuid4().hex)
        calls = self._count_refresh_token_mints(monkeypatch)
        as_dicts = self.file_sources.user_file_sources_to_dicts(
            True,
            cast(FileSourcesUserContext, self.trans),
        )
        assert len(calls) == 2
        assert len(as_dicts) == 2

    def test_configured_file_sources_to_dict_threads_referenced_uris(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)
        referenced_uuid = uuid4().hex
        self._create_dropbox_oauth_source(referenced_uuid)
        self._create_dropbox_oauth_source(uuid4().hex)
        calls = self._count_refresh_token_mints(monkeypatch)
        configured = ConfiguredFileSources(
            FileSourcePluginsConfig(),
            user_defined_file_sources=self.file_sources,
        )
        as_dict = configured.to_dict(
            for_serialization=True,
            user_context=cast(FileSourcesUserContext, self.trans),
            referenced_uris={f"gxuserfiles://{referenced_uuid}/x"},
        )
        ids = [s["id"] for s in as_dict["file_sources"]]
        assert calls == [f"refresh_token_{referenced_uuid}"]
        assert len(ids) == 1
        assert UUID(ids[0]).hex == referenced_uuid

    def _create_dropbox_oauth_source(self, uuid: str) -> None:
        config_secret_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        # Seed a per-source refresh token so a captured mint identifies which source minted.
        self.trans.user_vault.write_secret(config_secret_key, f"refresh_token_{uuid}")
        self._create_instance(
            CreateInstancePayload(
                name=SIMPLE_FILE_SOURCE_NAME,
                description=SIMPLE_FILE_SOURCE_DESCRIPTION,
                template_id="dropbox",
                template_version=0,
                variables={},
                secrets={},
                uuid=uuid,
            )
        )

    def _count_refresh_token_mints(self, monkeypatch) -> list:
        calls: list = []

        class MockDropboxDriveFileSystem:
            pass

        def mock_get_token_from_refresh_raw(refresh_token, client_pair, config):
            calls.append(refresh_token)
            return MockResponse({"access_token": "my_test_access_token"})

        monkeypatch.setattr(config_templates, "get_token_from_refresh_raw", mock_get_token_from_refresh_raw)
        monkeypatch.setattr(dropbox.DropboxFilesSource, "required_module", MockDropboxDriveFileSystem)
        return calls

    def test_onedrive_oauth2_flow(self, tmp_path, monkeypatch):
        json = {
            "refresh_token": "my_test_refresh_token",
        }

        def mock_get_token_from_code_raw(
            code,
            client_pair,
            config,
            redirect_uri,
        ):
            return MockResponse(json)

        monkeypatch.setattr(config_templates, "get_token_from_code_raw", mock_get_token_from_code_raw)

        self._init_onedrive_env(tmp_path, monkeypatch)

        authorize_url = self.manager.template_oauth2(self.trans, "onedrive", 0).authorize_url
        from urllib.parse import (
            parse_qs,
            urlparse,
        )

        parse_result = urlparse(authorize_url)
        assert parse_result.hostname == "login.microsoftonline.com"
        assert parse_result.path == "/common/oauth2/v2.0/authorize"
        query_params = parse_qs(parse_result.query)
        assert query_params["scope"][0] == "offline_access Files.ReadWrite.AppFolder"
        assert "state" in query_params
        state_param = query_params["state"]
        state = OAuth2State.decode(state_param[0])
        assert state.route == "file_source_instances/onedrive/0"
        redirect_url = self.manager.handle_authorization_code(
            self.trans,
            "moocow",
            state,
        )
        parse_result = urlparse(redirect_url)
        query_params = parse_qs(parse_result.query)
        assert "uuid" in query_params
        uuid = query_params["uuid"][0]

        user_vault = self.trans.user_vault
        config_secret_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        assert user_vault.read_secret(config_secret_key)

    def test_onedrive_oauth2_access_token_injection_during_verify(self, tmp_path, monkeypatch):
        self._init_onedrive_env(tmp_path, monkeypatch)

        uuid = uuid4().hex
        user_vault = self.trans.user_vault
        config_secret_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        user_vault.write_secret(config_secret_key, "test_refresh_token")
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="onedrive",
            template_version=0,
            variables={},
            secrets={},
            uuid=uuid,
        )
        self._create_instance(create_payload)
        json = {
            "access_token": "my_test_access_token",
        }
        observed_headers: dict[str, str] = {}

        def mock_get_token_from_refresh_raw(refresh_token, client_pair, config):
            return MockResponse(json)

        def mock_request(method, url, headers=None, timeout=None, **kwargs):
            observed_headers.update(headers or {})
            return OneDriveMockResponse(json_data={"value": []})

        monkeypatch.setattr(config_templates, "get_token_from_refresh_raw", mock_get_token_from_refresh_raw)
        monkeypatch.setattr("galaxy.files.sources.onedrive.requests.request", mock_request)
        status = self.manager.plugin_status(self.trans, create_payload)
        assert status.oauth2_access_token_generation
        assert not status.oauth2_access_token_generation.is_not_ok
        assert status.connection
        assert not status.connection.is_not_ok
        assert observed_headers["Authorization"] == "Bearer my_test_access_token"

    def test_report_oauth2_access_token_generation_failure(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)

        uuid = uuid4().hex
        user_vault = self.trans.user_vault
        config_secret_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        user_vault.write_secret(config_secret_key, "test_refresh_token")
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="dropbox",
            template_version=0,
            variables={},
            secrets={},
            uuid=uuid,
        )
        self._create_instance(create_payload)
        excepton_message = "There is an issue with the refresh_token"

        def mock_get_token_from_refresh_raw(refresh_token, client_pair, config):
            return MockExceptionResponse(excepton_message)

        monkeypatch.setattr(config_templates, "get_token_from_refresh_raw", mock_get_token_from_refresh_raw)
        status = self.manager.plugin_status(self.trans, create_payload)
        assert status.oauth2_access_token_generation
        assert status.oauth2_access_token_generation.is_not_ok
        assert excepton_message in status.oauth2_access_token_generation.message

    def test_io(self, tmp_path):
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        uri_root = user_file_source.uri_root
        match = self.file_sources.find_best_match(uri_root)
        assert match
        file_source = match.file_source

        temp_file = tmp_path / "tmp_file"
        temp_file.write_text("Moo Cow", "utf-8")
        actual_path = file_source.write_from("/moo", str(temp_file))
        target = tmp_path / "round_trip"
        file_source.realize_to("/moo", target)
        assert "/moo" == actual_path
        assert target.read_text("utf-8") == "Moo Cow"

    def test_to_dict_filters_hidden(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        assert user_file_source.uri_root in self._uri_roots()
        hide = UpdateInstancePayload(hidden=True)
        self._modify(user_file_source, hide)
        assert user_file_source.uri_root not in self._uri_roots()

    def test_purged_not_listed(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        assert user_file_source.uuid in self._index_uuids()
        assert user_file_source.uri_root in self._uri_roots()
        self.manager.purge_instance(self.trans, user_file_source.uuid)
        assert user_file_source.uuid not in self._index_uuids()
        assert user_file_source.uri_root not in self._uri_roots()

    def test_find_best_match_not_filters_hidden(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        hide = UpdateInstancePayload(hidden=True)
        self._modify(user_file_source, hide)
        match = self.file_sources.find_best_match(user_file_source.uri_root)
        assert match

    def test_find_best_match_filters_deactivated(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        deactivate = UpdateInstancePayload(active=False)
        self._modify(user_file_source, deactivate)
        match = self.file_sources.find_best_match(user_file_source.uri_root)
        assert not match

    def _index_uuids(self) -> list[UUID4]:
        return [s.uuid for s in self.manager.index(self.trans)]

    def _uri_roots(self) -> list[str]:
        sources_as_dicts = self.file_sources.user_file_sources_to_dicts(
            False,
            cast(FileSourcesUserContext, self.trans),
        )
        return [s["uri_root"] for s in sources_as_dicts]

    def test_environment_injection(self, tmp_path):
        self._init_managers(tmp_path, config_dict=secret_directory_template(tmp_path))

        expected_target = tmp_path / "cool_var" / "cool_sec"
        assert not expected_target.exists()

        os.environ["GX_UNIT_TEST_SECRET_HOME_VAR"] = "cool_var"
        self.app.vault.write_secret("secret_directory_file_source/my_secret", "cool_sec")

        user_file_source = self._create_user_file_source("admin_secret_directory")
        uri_root = user_file_source.uri_root
        match = self.file_sources.find_best_match(uri_root)
        assert match
        file_source = match.file_source

        temp_file = tmp_path / "tmp_file"
        temp_file.write_text("Moo Cow", "utf-8")
        actual_path = file_source.write_from("/moo", str(temp_file))
        assert "/moo" == actual_path
        assert expected_target.exists()
        assert (expected_target / "moo").exists()

    def test_environment_defaults(self, tmp_path):
        self._init_managers(tmp_path, config_dict=secret_directory_template_with_defaults(tmp_path))

        expected_target = tmp_path / "fine_default_var" / "fine_default_sec"
        assert not expected_target.exists()

        user_file_source = self._create_user_file_source("admin_secret_directory")
        uri_root = user_file_source.uri_root
        match = self.file_sources.find_best_match(uri_root)
        assert match
        file_source = match.file_source

        temp_file = tmp_path / "tmp_file"
        temp_file.write_text("Moo Cow", "utf-8")
        actual_path = file_source.write_from("/moo", str(temp_file))
        assert "/moo" == actual_path
        assert expected_target.exists()
        assert (expected_target / "moo").exists()

    def test_show(self, tmp_path):
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert user_file_source_showed
        assert user_file_source_showed.uuid == user_file_source.uuid

    def test_simple_update(self, tmp_path):
        self._init_managers(tmp_path, config_dict=simple_variable_template(tmp_path))
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="simple_variable",
            template_version=0,
            variables={"var1": "originalvarval"},
            secrets={},
        )
        user_file_source = self._create_instance(create_payload)
        assert user_file_source.variables
        assert user_file_source.variables["var1"] == "originalvarval"

        update = UpdateInstancePayload(
            variables={
                "var1": "newval",
            }
        )

        # assert response includes updated variable as well as a fresh show()
        response = self._modify(user_file_source, update)
        assert response.variables
        assert response.variables["var1"] == "newval"

        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert user_file_source_showed.variables
        assert user_file_source_showed.variables["var1"] == "newval"

    def test_hide_without_variables_update_on_required_variable_template(self, tmp_path):
        self._init_managers(tmp_path, config_dict=simple_variable_template(tmp_path))
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="simple_variable",
            template_version=0,
            variables={"var1": "requiredval"},
            secrets={},
        )
        user_file_source = self._create_instance(create_payload)

        hide = UpdateInstancePayload(hidden=True)
        self._modify(user_file_source, hide)

        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert user_file_source_showed.hidden
        assert user_file_source_showed.variables
        assert user_file_source_showed.variables["var1"] == "requiredval"

    def test_hide(self, tmp_path):
        user_file_source = self._init_and_create_simple(tmp_path)

        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert not user_file_source_showed.hidden

        hide = UpdateInstancePayload(hidden=True)
        self._modify(user_file_source, hide)

        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert user_file_source_showed.hidden

    def test_deactivate(self, tmp_path):
        user_file_source = self._init_and_create_simple(tmp_path)

        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert not user_file_source_showed.hidden
        assert user_file_source_showed.active
        assert not user_file_source_showed.purged

        deactivate = UpdateInstancePayload(active=False)
        self._modify(user_file_source, deactivate)

        user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
        assert user_file_source_showed.hidden
        assert not user_file_source_showed.active
        assert not user_file_source_showed.purged

    def test_purge(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        assert "sec1" in user_file_source.secrets
        self._assert_secret_is(user_file_source, "sec1", "foosec")
        self.manager.purge_instance(self.trans, user_file_source.uuid)
        self._assert_secret_absent(user_file_source, "sec1")

    def test_purge_removes_oauth2_refresh_token(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)
        uuid = uuid4().hex
        self._create_dropbox_oauth_source(uuid)
        refresh_token_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        assert self.trans.user_vault.read_secret(refresh_token_key)
        self.manager.purge_instance(self.trans, UUID(uuid))
        assert self.trans.user_vault.read_secret(refresh_token_key) is None

    def test_purge_removes_oauth2_refresh_token_after_type_change(self, tmp_path):
        # An upgrade from an OAuth2 template to another type keeps the UUID, and so the refresh token.
        user_file_source = self._init_and_create_simple(tmp_path)
        refresh_token_key = UserFileSource.vault_key_from_uuid(user_file_source.uuid, "_oauth2_refresh_token", None)
        self.trans.user_vault.write_secret(refresh_token_key, "test_refresh_token")
        self.manager.purge_instance(self.trans, user_file_source.uuid)
        assert self.trans.user_vault.read_secret(refresh_token_key) is None

    def test_purge_user_instances_removes_oauth2_refresh_token_of_purged(self, tmp_path, monkeypatch):
        self._init_dropbox_env(tmp_path, monkeypatch)
        uuid = uuid4().hex
        self._create_dropbox_oauth_source(uuid)
        # Purged the way it used to be, which left the refresh token in the vault.
        session = self.app.model.session
        persisted_file_source = session.scalars(select(UserFileSource).filter_by(user_id=self.trans.user.id)).one()
        persisted_file_source.active = False
        persisted_file_source.purged = True
        session.commit()
        refresh_token_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        assert self.trans.user_vault.read_secret(refresh_token_key)

        self.manager.purge_user_instances(self.trans.user)

        assert self.trans.user_vault.read_secret(refresh_token_key) is None

    def test_purge_user_instances_without_vault(self, tmp_path):
        # A file source with a secret, and then the vault was disabled.
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        manager = FileSourceInstancesManager(
            self.app[ConfiguredFileSourceTemplates],
            self.app.model.session,
            NullVault(),
            self.app[UserDefinedFileSourcesConfig],
            self.file_sources,
        )
        manager.purge_user_instances(self.trans.user)
        assert self.manager.show(self.trans, user_file_source.uuid).purged

    def test_purge_user_instances_when_vault_refuses_refresh_token(self, tmp_path):
        # A vault policy may only cover the secrets Galaxy wrote, and a file source of a type without
        # OAuth2 has no refresh token unless an upgrade changed its type.
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        manager = FileSourceInstancesManager(
            self.app[ConfiguredFileSourceTemplates],
            self.app.model.session,
            RefusingRefreshTokenVault(self.app.vault),
            self.app[UserDefinedFileSourcesConfig],
            self.file_sources,
        )
        manager.purge_user_instances(self.trans.user)
        assert self.manager.show(self.trans, user_file_source.uuid).purged
        self._assert_secret_absent(user_file_source, "sec1")

    def test_purge_user_instances_with_outdated_template_definition(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        # Saved by an earlier Galaxy, with a field the template model no longer has.
        session = self.app.model.session
        persisted_file_source = session.scalars(select(UserFileSource).filter_by(user_id=self.trans.user.id)).one()
        persisted_file_source.template_definition = {**persisted_file_source.template_definition, "form_alerts": None}
        session.commit()
        with pytest.raises(ValidationError):
            _ = persisted_file_source.template

        self.manager.purge_user_instances(self.trans.user)

        session.refresh(persisted_file_source)
        assert persisted_file_source.purged
        self._assert_secret_absent(user_file_source, "sec1")

    def test_purge_user_instances(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user = self.trans.user
        user_file_sources = [self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD) for _ in range(2)]
        other_user = self.user_manager.create(email="other@user.email", username="other", password="password")
        self.trans.set_user(other_user)
        other_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)

        # As another user, like an admin purging the user.
        self.manager.purge_user_instances(user)

        self._assert_secret_is(other_file_source, "sec1", "foosec")
        assert not self.manager.show(self.trans, other_file_source.uuid).purged
        self.trans.set_user(user)
        for user_file_source in user_file_sources:
            self._assert_secret_absent(user_file_source, "sec1")
            user_file_source_showed = self.manager.show(self.trans, user_file_source.uuid)
            assert user_file_source_showed.purged
            assert not user_file_source_showed.active

    def test_create_multiline_secret(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        multiline_secret = "line1\nline2\nline3"
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="simple_vault",
            template_version=0,
            variables={},
            secrets={"sec1": multiline_secret},
        )
        user_file_source = self._create_instance(create_payload)
        self._assert_secret_is(user_file_source, "sec1", multiline_secret)

    def test_update_secret(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        self._assert_secret_is(user_file_source, "sec1", "foosec")
        update = UpdateInstanceSecretPayload(secret_name="sec1", secret_value="newvalue")
        self._modify(user_file_source, update)
        self._assert_secret_is(user_file_source, "sec1", "newvalue")

    def test_update_secret_preserves_multiline_value(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        multiline_secret = "line1\nline2\nline3"
        update = UpdateInstanceSecretPayload(secret_name="sec1", secret_value=multiline_secret)
        self._modify(user_file_source, update)
        self._assert_secret_is(user_file_source, "sec1", multiline_secret)

    def test_cannot_update_invalid_secret(self, tmp_path):
        self._init_managers(tmp_path, simple_vault_template(tmp_path))
        user_file_source = self._create_instance(SIMPLE_VAULT_CREATE_PAYLOAD)
        update = UpdateInstanceSecretPayload(secret_name="undefinedsec", secret_value="newvalue")
        self._assert_modify_throws_exception(user_file_source, update, RequestParameterInvalidException)

    def test_upgrade(self, tmp_path):
        user_file_source = self._init_upgrade_test_case(tmp_path)
        assert "sec1" in user_file_source.secrets
        assert "sec2" not in user_file_source.secrets
        self._assert_secret_is(user_file_source, "sec1", "moocow")
        self._assert_secret_absent(user_file_source, "foobarxyz")
        self._assert_secret_absent(user_file_source, "sec2")
        upgrade_to_1 = UpgradeInstancePayload(
            template_version=1,
            secrets={
                "sec1": "moocow",
                "sec2": "aftersec2",
            },
            variables={},
        )
        user_file_source = self._modify(user_file_source, upgrade_to_1)
        assert "sec1" in user_file_source.secrets
        assert "sec2" in user_file_source.secrets
        self._assert_secret_is(user_file_source, "sec1", "moocow")
        self._assert_secret_is(user_file_source, "sec2", "aftersec2")
        upgrade_to_2 = UpgradeInstancePayload(
            template_version=2,
            secrets={},
            variables={},
        )

        user_file_source = self._modify(user_file_source, upgrade_to_2)
        assert "sec1" not in user_file_source.secrets
        assert "sec2" in user_file_source.secrets
        self._assert_secret_absent(user_file_source, "sec1")
        self._assert_secret_is(user_file_source, "sec2", "aftersec2")

    def test_upgrade_does_not_allow_extra_variables(self, tmp_path):
        user_object_store = self._init_upgrade_test_case(tmp_path)
        upgrade_to_1 = UpgradeInstancePayload(
            template_version=1,
            variables={
                "extra_variable": "moocow",
            },
            secrets={
                "sec1": "moocow",
                "sec2": "aftersec2",
            },
        )

        self._assert_modify_throws_exception(user_object_store, upgrade_to_1, RequestParameterInvalidException)

    def test_upgrade_does_not_allow_extra_secrets(self, tmp_path):
        user_object_store = self._init_upgrade_test_case(tmp_path)
        upgrade_to_1 = UpgradeInstancePayload(
            template_version=1,
            variables={},
            secrets={
                "sec1": "moocow",
                "sec2": "aftersec2",
                "extrasec": "moo345",
            },
        )

        self._assert_modify_throws_exception(user_object_store, upgrade_to_1, RequestParameterInvalidException)

    def test_upgrade_fails_if_new_secrets_absent(self, tmp_path):
        user_object_store = self._init_upgrade_test_case(tmp_path)
        upgrade_to_1 = UpgradeInstancePayload(
            template_version=1,
            variables={},
            secrets={
                "sec1": "moocow",
            },
        )

        self._assert_modify_throws_exception(user_object_store, upgrade_to_1, RequestParameterMissingException)

    def test_status_valid(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        (tmp_path / self.trans.user.username).mkdir()
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="home_directory",
            template_version=0,
            variables={},
            secrets={},
        )
        status = self.manager.plugin_status(self.trans, create_payload)
        assert status.connection
        assert not status.connection.is_not_ok
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert not status.template_settings.is_not_ok

    def test_status_invalid_connection(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        # We don't make the directory like above so it doesn't exist
        # (tmp_path / self.trans.user.username).mkdir()
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="home_directory",
            template_version=0,
            variables={},
            secrets={},
        )
        status = self.manager.plugin_status(self.trans, create_payload)
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert not status.template_settings.is_not_ok
        # Language is weird with the local disk stuff but the "connection"
        # is invalid. Do we search for better language or loosen the framework
        # structure in someway and push these specific checks into the plugins?
        assert status.connection
        assert status.connection.is_not_ok

    def test_status_invalid_settings_undefined_variable(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path, config_dict=invalid_home_directory_template(tmp_path))
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="invalid_home_directory",
            template_version=0,
            variables={},
            secrets={},
        )
        status = self.manager.plugin_status(self.trans, create_payload)
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert status.template_settings.is_not_ok
        assert (
            "Problem with template definition causing invalid settings resolution" in status.template_settings.message
        )
        assert status.connection is None

    def test_status_invalid_settings_configuration_validation(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path, config_dict=invalid_home_directory_template_type_error(tmp_path))
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="invalid_home_directory",
            template_version=0,
            variables={},
            secrets={},
        )
        status = self.manager.plugin_status(self.trans, create_payload)
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert status.template_settings.is_not_ok
        assert "Input should be a valid boolean" in status.template_settings.message
        assert status.connection is None

    def test_status_existing_valid(self, tmp_path):
        self.init_user_in_database()
        self._init_managers(tmp_path)
        (tmp_path / self.trans.user.username).mkdir()
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="home_directory",
            template_version=0,
            variables={},
            secrets={},
        )
        user_file_source = self._create_instance(create_payload)
        status = self.manager.plugin_status_for_instance(self.trans, user_file_source.uuid)
        assert status.connection
        assert not status.connection.is_not_ok
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert not status.template_settings.is_not_ok

    def test_status_update_valid(self, tmp_path):
        self._init_managers(tmp_path, config_dict=simple_variable_template(tmp_path))
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="simple_variable",
            template_version=0,
            variables={"var1": "originalvarval"},
            secrets={},
        )
        user_file_source = self._create_instance(create_payload)

        update = TestUpdateInstancePayload(
            variables={
                "var1": "newval",
            }
        )

        status = self.manager.test_modify_instance(self.trans, user_file_source.uuid, update)
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert not status.template_settings.is_not_ok
        assert status.connection
        assert status.connection.is_not_ok

    def test_status_upgrade_valid(self, tmp_path):
        user_file_source = self._init_upgrade_test_case(tmp_path)
        assert "sec1" in user_file_source.secrets
        assert "sec2" not in user_file_source.secrets
        self._assert_secret_is(user_file_source, "sec1", "moocow")
        self._assert_secret_absent(user_file_source, "foobarxyz")
        self._assert_secret_absent(user_file_source, "sec2")
        upgrade_to_1 = TestUpgradeInstancePayload(
            template_version=1,
            secrets={
                "sec1": "moocow",
                "sec2": "aftersec2",
            },
            variables={},
        )
        status = self.manager.test_modify_instance(self.trans, user_file_source.uuid, upgrade_to_1)
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert not status.template_settings.is_not_ok
        assert status.connection
        assert status.connection.is_not_ok

    def test_status_upgrade_invalid(self, tmp_path):
        user_file_source = self._init_invalid_upgrade_test_case(tmp_path)
        upgrade_to_1 = TestUpgradeInstancePayload(
            template_version=1,
            secrets={},
            variables={},
        )
        status = self.manager.test_modify_instance(self.trans, user_file_source.uuid, upgrade_to_1)
        assert not status.template_definition.is_not_ok
        assert status.template_settings
        assert status.template_settings.is_not_ok
        assert "Input should be a valid boolean" in status.template_settings.message
        assert status.connection is None

    def test_environment_variable_missing_raises_configuration_error(self, tmp_path, monkeypatch):
        self._init_managers(tmp_path)
        missing_var = "GX_UNIT_TEST_SHOULD_NOT_BE_SET_XYZ123"
        monkeypatch.delenv(missing_var, raising=False)
        entries: list[TemplateEnvironmentEntry] = [
            TemplateEnvironmentVariable(type="variable", name="myvar", variable=missing_var)
        ]
        with pytest.raises(InternalServerError) as exc_info:
            prepare_environment_from_root(entries, self.app.vault, self.app)
        assert missing_var in str(exc_info.value)

    def test_vault_secret_missing_raises_configuration_error(self, tmp_path):
        self._init_managers(tmp_path)
        entries: list[TemplateEnvironmentEntry] = [
            TemplateEnvironmentSecret(type="secret", name="mysec", vault_key="nonexistent/missing_key")
        ]
        with pytest.raises(InternalServerError) as exc_info:
            prepare_environment_from_root(entries, self.app.vault, self.app)
        assert "nonexistent/missing_key" in str(exc_info.value)

    def test_oauth2_template_missing_env_raises_message_exception(self, tmp_path, monkeypatch):
        self.init_user_in_database()
        self._init_managers(tmp_path, safe_load(get_example("production_dropbox.yml")))
        monkeypatch.delenv("GALAXY_DROPBOX_APP_CLIENT_ID", raising=False)
        monkeypatch.delenv("GALAXY_DROPBOX_APP_CLIENT_SECRET", raising=False)
        with pytest.raises(MessageException) as exc_info:
            self.manager.template_oauth2(self.trans, "dropbox", 0)
        assert "Please contact your administrator" in str(exc_info.value)

    @responses.activate
    def test_github_list_repositories_rotates_refresh_token(self, tmp_path, monkeypatch):
        self._init_github_env(tmp_path, monkeypatch)
        uuid = uuid4().hex
        user_vault = self.trans.user_vault
        refresh_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        user_vault.write_secret(refresh_key, "original_refresh_token")

        refresh_requests = 0

        def mock_get_token_from_refresh_raw(refresh_token, client_pair, config):
            nonlocal refresh_requests
            refresh_requests += 1
            assert refresh_token == "original_refresh_token"
            return MockResponse(
                {"access_token": "my_access_token", "refresh_token": "rotated_refresh_token", "expires_in": 28_800}
            )

        monkeypatch.setattr(config_templates, "get_token_from_refresh_raw", mock_get_token_from_refresh_raw)
        self._stub_github_repositories([("galaxyproject", "galaxy"), ("me", "data")])

        form_data = self.manager.template_form_data(
            self.trans,
            "github",
            0,
            TemplateFormDataRequest(uuid=uuid, variables={"org": "galaxyproject"}),
        )
        # The refresh token was exchanged once (the access token is cached) and the minted
        # access token authenticated the request GitHub actually received.
        assert refresh_requests == 1
        assert responses.calls[0].request.headers["Authorization"] == "Bearer my_access_token"
        # The rotated refresh token is persisted back to the user vault.
        assert user_vault.read_secret(refresh_key) == "rotated_refresh_token"

        assert form_data.dynamic_options == {
            "org": [("galaxyproject", "galaxyproject"), ("me", "me")],
            "repo": [("galaxy", "galaxy")],
        }
        assert len(form_data.messages) == 1
        assert form_data.messages[0].variant == "info"

    def test_github_oauth_redirects_to_authorization(self, tmp_path, monkeypatch):
        self._init_github_env(tmp_path, monkeypatch)

        summary = next(summary for summary in self.manager.summaries.root if summary.id == "github")
        assert summary.requires_oauth2_authorization

        authorize_url = self.manager.template_oauth2(self.trans, "github", 0).authorize_url
        from urllib.parse import (
            parse_qs,
            urlparse,
        )

        parsed_url = urlparse(authorize_url)
        assert parsed_url.hostname == "github.com"
        assert parsed_url.path == "/login/oauth/authorize"
        state = OAuth2State.decode(parse_qs(parsed_url.query)["state"][0])
        assert state.route == "file_source_instances/github/0"

    @responses.activate
    def test_github_capability_rejects_unauthorized_repository(self, tmp_path, monkeypatch):
        self._init_github_env(tmp_path, monkeypatch)
        uuid = uuid4().hex
        user_vault = self.trans.user_vault
        refresh_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        user_vault.write_secret(refresh_key, "original_refresh_token")
        self._mock_github_repositories(monkeypatch, [("galaxyproject", "galaxy")])

        authorized_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="github",
            template_version=0,
            variables={"org": "galaxyproject", "repo": "galaxy"},
            secrets={},
            uuid=uuid,
        )
        self.manager._validate_provider_creation(self.trans, authorized_payload)

        # An un-granted repository raises a clear error naming the repository.
        with pytest.raises(RequestParameterInvalidException) as exc_info:
            self.manager._validate_provider_creation(
                self.trans,
                authorized_payload.model_copy(update={"variables": {"org": "someone", "repo": "private"}}),
            )
        assert "someone/private" in str(exc_info.value)

    @responses.activate
    def test_github_create_rejects_unauthorized_repo(self, tmp_path, monkeypatch):
        self._init_github_env(tmp_path, monkeypatch)
        uuid = uuid4().hex
        user_vault = self.trans.user_vault
        refresh_key = UserFileSource.vault_key_from_uuid(uuid, "_oauth2_refresh_token", None)
        user_vault.write_secret(refresh_key, "original_refresh_token")
        self._mock_github_repositories(monkeypatch, [("galaxyproject", "galaxy")])

        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id="github",
            template_version=0,
            variables={"org": "someone", "repo": "private"},
            secrets={},
            uuid=uuid,
        )
        with pytest.raises(RequestParameterInvalidException) as exc_info:
            self.manager.create_instance(self.trans, create_payload)
        assert "someone/private" in str(exc_info.value)

    def _mock_github_repositories(self, monkeypatch, repositories: list[tuple[str, str]]):
        def mock_get_token_from_refresh_raw(refresh_token, client_pair, config):
            return MockResponse({"access_token": "my_access_token"})

        monkeypatch.setattr(config_templates, "get_token_from_refresh_raw", mock_get_token_from_refresh_raw)
        self._stub_github_repositories(repositories)

    def _stub_github_repositories(self, repositories: list[tuple[str, str]]):
        # Stub the GitHub App installations/repositories endpoints that
        # ``list_authorized_repositories`` calls, so the real pagination and parsing run.
        responses.add(
            responses.GET,
            "https://api.github.com/user/installations",
            json={"installations": [{"id": 1}]},
        )
        responses.add(
            responses.GET,
            "https://api.github.com/user/installations/1/repositories",
            json={"repositories": [{"full_name": f"{owner}/{repo}"} for owner, repo in repositories]},
        )

    def _init_github_env(self, tmp_path, monkeypatch):
        self.init_user_in_database()
        self._init_managers(tmp_path, safe_load(get_example("production_github.yml")))
        monkeypatch.setenv("GALAXY_GITHUB_APP_CLIENT_ID", "mock_client_id")
        monkeypatch.setenv("GALAXY_GITHUB_APP_CLIENT_SECRET", "mock_client_secret")

    def _init_invalid_upgrade_test_case(self, tmp_path) -> UserFileSourceModel:
        version_0 = home_directory_template(tmp_path)
        version_0["version"] = 0
        version_1 = invalid_home_directory_template_type_error(tmp_path)
        version_1["version"] = 1
        version_1["id"] = version_0["id"]
        config_dict = [
            version_0,
            version_1,
        ]
        self._init_managers(tmp_path, config_dict=config_dict)
        return self._create_user_file_source()

    def _init_upgrade_test_case(self, tmp_path) -> UserFileSourceModel:
        example_yaml_str = UPGRADE_EXAMPLE
        example_yaml_str.replace("/data", str(tmp_path))
        config = safe_load(example_yaml_str)
        self._init_managers(tmp_path, config)
        user_file_source = self._create_instance(UPGRADE_INITIAL_PAYLOAD)
        return user_file_source

    def _init_and_create_simple(self, tmp_path) -> UserFileSourceModel:
        self._init_managers(tmp_path)
        user_file_source = self._create_user_file_source()
        return user_file_source

    def _init_dropbox_env(self, tmp_path, monkeypatch):
        self.init_user_in_database()
        self._init_managers(tmp_path, safe_load(get_example("production_dropbox.yml")))

        monkeypatch.setenv("GALAXY_DROPBOX_APP_CLIENT_ID", "mock_client_id")
        monkeypatch.setenv("GALAXY_DROPBOX_APP_CLIENT_SECRET", "mock_client_secret")

    def _init_onedrive_env(self, tmp_path, monkeypatch):
        self.init_user_in_database()
        self._init_managers(tmp_path, safe_load(get_example("production_onedrive.yml")))

        monkeypatch.setenv("GALAXY_ONEDRIVE_CLIENT_ID", "mock_client_id")
        monkeypatch.setenv("GALAXY_ONEDRIVE_CLIENT_SECRET", "mock_client_secret")

    def _create_user_file_source(self, template_id="home_directory") -> UserFileSourceModel:
        create_payload = CreateInstancePayload(
            name=SIMPLE_FILE_SOURCE_NAME,
            description=SIMPLE_FILE_SOURCE_DESCRIPTION,
            template_id=template_id,
            template_version=0,
            variables={},
            secrets={},
        )
        return self._create_instance(create_payload)

    def _read_secret(self, user_file_source: UserFileSourceModel, secret_name: str) -> str:
        user_vault = self.trans.user_vault
        config_secret_key = f"file_source_config/{user_file_source.uuid}/{secret_name}"
        return user_vault.read_secret(config_secret_key)

    def _assert_secret_is(self, user_file_source: UserFileSourceModel, secret_name: str, expected_value: str):
        assert self._read_secret(user_file_source, secret_name) == expected_value

    def _assert_secret_absent(self, user_file_source: UserFileSourceModel, secret_name: str):
        assert self._read_secret(user_file_source, secret_name) is None

    def _assert_modify_throws_exception(
        self, user_file_source: UserFileSourceModel, modify: ModifyInstancePayload, exception_type: type[Exception]
    ):
        exception_thrown = False
        try:
            self._modify(user_file_source, modify)
        except exception_type:
            exception_thrown = True
        assert exception_thrown

    def _modify(self, user_file_source: UserFileSourceModel, modify: ModifyInstancePayload) -> UserFileSourceModel:
        return self.manager.modify_instance(self.trans, user_file_source.uuid, modify)

    def _create_instance(self, create_payload: CreateInstancePayload) -> UserFileSourceModel:
        user_file_source = self.manager.create_instance(self.trans, create_payload)
        return user_file_source

    def _init_managers(self, tmp_path, config_dict=None):
        file_sources_config = UserDefinedFileSourcesConfig(
            user_config_templates_index_by="uuid",
            user_config_templates_use_saved_configuration="fallback",
        )
        self.app[UserDefinedFileSourcesConfig] = file_sources_config
        self.app.setup_test_vault()
        if config_dict is None:
            config_dict = home_directory_template(tmp_path)
        if isinstance(config_dict, dict):
            templates_config = Config([config_dict])
        else:
            templates_config = Config(config_dict)
        templates = ConfiguredFileSourceTemplates.from_app_config(
            templates_config,
            vault_configured=True,
        )
        self.app[ConfiguredFileSourceTemplates] = templates
        file_sources = self.app[UserDefinedFileSourcesImpl]
        manager = self.app[FileSourceInstancesManager]
        self.file_sources = file_sources
        self.manager = manager


class MockResponse:
    _error_checked = False

    def __init__(self, json):
        self._json = json

    def raise_for_status(self):
        self._error_checked = True

    def json(self):
        return self._json

    def assert_error_checked(self):
        assert self._error_checked


class MockExceptionResponse:
    def __init__(self, exception_msg: str):
        self._exception_msg = exception_msg

    def raise_for_status(self):
        raise HTTPError(self._exception_msg, self._exception_msg, response=None)


class OneDriveMockResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json_data = json_data or {}
        self.text = text

    @property
    def ok(self):
        return 200 <= self.status_code < 300

    def json(self):
        return self._json_data


def test_referenced_user_file_source_ids_selects_only_user_sources():
    user_uuid = uuid4().hex
    uris = {
        f"gxuserfiles://{user_uuid}/some/path",
        "gxfiles://dropbox/other",
        "https://example.com/file.txt",
        "drs://example.org/abc",
    }
    assert referenced_user_file_source_ids(uris) == {user_uuid}


def test_referenced_user_file_source_ids_normalizes_dashed_uuid():
    dashed = str(uuid4())
    assert referenced_user_file_source_ids({f"gxuserfiles://{dashed}/x"}) == {dashed.replace("-", "")}


def test_referenced_user_file_source_ids_handles_no_match():
    uris = {"gxfiles://dropbox/x", "not-a-uri", ""}
    assert referenced_user_file_source_ids(uris) == set()


@pytest.mark.parametrize(
    "uri",
    ["gxuserfiles://[invalid-authority/x", "gxuserfiles://not-a-uuid/x", "gxuserfiles:///x"],
)
def test_referenced_user_file_source_ids_rejects_invalid_user_source_uri(uri):
    with pytest.raises(RequestParameterInvalidException, match="Invalid user file source URI"):
        referenced_user_file_source_ids({uri})


class RefusingRefreshTokenVault(Vault):
    """Refuses access to OAuth2 refresh tokens, like a HashiCorp Vault policy that doesn't cover them."""

    def __init__(self, vault: Vault):
        self.vault = vault

    def _check(self, key: str) -> None:
        if key.endswith("/_oauth2_refresh_token"):
            raise PermissionError(key)

    def read_secret(self, key: str) -> str | None:
        self._check(key)
        return self.vault.read_secret(key)

    def write_secret(self, key: str, value: str) -> None:
        self._check(key)
        self.vault.write_secret(key, value)

    def delete_secret(self, key: str) -> None:
        self._check(key)
        self.vault.delete_secret(key)

    def list_secrets(self, key: str) -> list[str]:
        raise NotImplementedError()
