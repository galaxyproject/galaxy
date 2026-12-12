"""Utilities for constructing Galaxy integration tests.

Tests that start an actual Galaxy server with a particular configuration in
order to test something that cannot be tested with the default functional/api
testing configuration.
"""

import json
import os
import re
import string
import subprocess
import sys
from collections.abc import Iterator
from typing import (
    Any,
    ClassVar,
    Literal,
    Optional,
    TYPE_CHECKING,
)
from unittest import (
    skip,
    SkipTest,
)
from urllib.parse import (
    urljoin,
    urlsplit,
)
from uuid import uuid4

import pytest
import requests

from galaxy.app import UniverseApplication
from galaxy.app_unittest_utils.fake_ai_provider import FakeAIProvider
from galaxy.model import (
    DynamicTool,
    UserDynamicToolAssociation,
)
from galaxy.tool_util.verify.test_data import TestDataResolver
from galaxy.util import safe_makedirs
from galaxy.util.unittest import TestCase
from galaxy.util.unittest_utils import (  # noqa: F401 - skip_unless_environ re-exported
    _identity,
    skip_unless_environ as skip_unless_environ,
    skip_unless_executable,
)
from galaxy_test.base.api import (
    UsesApiTestCaseMixin,
    UsesCeleryTasks,
)
from galaxy_test.base.populators import (
    DatasetPopulator,
    WorkflowPopulator,
)
from galaxy_test.base.sse import SSELineListener
from galaxy_test.base.testcase import host_port_and_url
from .driver_util import GalaxyTestDriver

if TYPE_CHECKING:
    from galaxy_test.base.populators import BaseDatasetPopulator

NO_APP_MESSAGE = "test_case._app called though no Galaxy has been configured."
# Following should be for Homebrew Rabbitmq and Docker on Mac "amqp://guest:guest@localhost:5672//"
AMQP_URL = os.environ.get("GALAXY_TEST_AMQP_URL", None)
POSTGRES_CONFIGURED = "postgres" in os.environ.get("GALAXY_TEST_DBURI", "")
SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
VAULT_CONF = os.path.join(SCRIPT_DIRECTORY, "vault_conf.yml")


class CachedToolBoxIntegrationMixin:
    """Run an existing integration-test configuration with lazy tools."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)  # type: ignore[misc]
        config["use_cached_toolbox"] = True


def store_user_tool_row(app: UniverseApplication, user_id: int, representation: dict[str, Any]) -> str:
    """Store a user defined tool row the way an older Galaxy may have, bypassing today's validation."""
    session = app.model.session
    dynamic_tool = DynamicTool(
        tool_format="GalaxyUserTool",
        tool_id=representation["id"],
        tool_version=representation["version"],
        uuid=uuid4(),
        value=representation,
        public=False,
        active=True,
    )
    session.add(dynamic_tool)
    session.flush()
    session.add(UserDynamicToolAssociation(user_id=user_id, dynamic_tool_id=dynamic_tool.id))
    session.commit()
    return str(dynamic_tool.uuid)


def docker_run(image, name, *args, detach=True, remove=True, ports=None, env_vars: dict[str, str] | None = None):
    cmd = ["docker", "run"]

    if ports:
        for host_port, container_port in ports:
            cmd.extend(["-p", f"{host_port}:{container_port}"])

    if detach:
        cmd.append("-d")

    cmd.extend(["--name", name])

    if remove:
        cmd.append("--rm")
    if env_vars:
        for key, value in env_vars.items():
            cmd.extend(["-e", f"{key}={value}"])

    cmd.append(image)
    cmd.extend(args)
    print("Running docker command:", " ".join(cmd))

    subprocess.check_call(cmd)


def docker_exec(container_name, *args, output=True):
    cmd = ["docker", "exec", container_name]
    cmd.extend(args)

    if output:
        return subprocess.check_output(cmd)
    else:
        subprocess.check_call(cmd)


def docker_ip_address(container_name):
    cmd = [
        "docker",
        "inspect",
        "-f",
        "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
        container_name,
    ]
    return subprocess.check_output(cmd).decode("utf-8").strip()


def docker_rm(container_name):
    subprocess.check_call(["docker", "rm", "-f", container_name])


def skip_if_jenkins(cls):
    if os.environ.get("BUILD_NUMBER", ""):
        return skip

    return cls


def skip_unless_amqp():
    if AMQP_URL is not None:
        return _identity
    return pytest.mark.skip("AMQP_URL is not set, required for this test.")


def skip_unless_postgres():
    if POSTGRES_CONFIGURED:
        return _identity
    return pytest.mark.skip("GALAXY_TEST_DBURI does not point to postgres database, required for this test.")


def skip_unless_docker():
    return skip_unless_executable("docker")


def skip_unless_kubernetes():
    return skip_unless_executable("kubectl")


def k8s_config_path():
    return os.environ.get("GALAXY_TEST_KUBE_CONFIG_PATH", "~/.kube/config")


def skip_unless_fixed_port():
    if os.environ.get("GALAXY_TEST_PORT_RANDOM") != "1":
        return _identity

    return pytest.mark.skip("GALAXY_TEST_PORT must be set for this test.")


def skip_for_older_python(min_python_version):
    if min_python_version is None:
        return _identity
    if sys.version_info < min_python_version:
        return pytest.mark.skip(f"Skipping tests for Python version less than {min_python_version}")

    return _identity


def skip_if_github_workflow():
    if os.environ.get("GITHUB_ACTIONS", None) is None:
        return _identity

    return pytest.mark.skip("This test is skipped for Github actions.")


class IntegrationInstance(UsesApiTestCaseMixin, UsesCeleryTasks):
    """Unit test case with utilities for spinning up Galaxy."""

    _test_driver: GalaxyTestDriver  # Optional in parent class, but required for integration tests.

    _app_available: ClassVar[bool]

    prefer_template_database = True

    # Don't pull in default configs for un-configured things from Galaxy's
    # config directory and such.
    isolate_galaxy_config = True

    dataset_populator: Optional["BaseDatasetPopulator"]

    @classmethod
    def setUpClass(cls):
        """Configure and start Galaxy for a test."""
        cls._app_available = False
        cls._test_driver = GalaxyTestDriver()
        cls._prepare_galaxy()
        cls._test_driver.setup(config_object=cls)
        cls._app_available = True
        cls._configure_app()

    @classmethod
    def tearDownClass(cls):
        """Shutdown Galaxy server and cleanup temp directory."""
        cls._test_driver.tear_down()
        cls._app_available = False

    def tearDown(self):
        if logs := self._test_driver.get_logs():
            print(logs)
        return super().tearDown()

    def setUp(self):
        self.test_data_resolver = TestDataResolver()
        self._configure_interactor()

    def _configure_interactor(self):
        # Setup attributes needed for API testing...
        self.host, self.port, self.url = host_port_and_url(self._test_driver)
        self._setup_interactor()

    def restart(self, handle_reconfig=None):
        self._test_driver.restart(config_object=self.__class__, handle_config=handle_reconfig)
        self._configure_app()
        self._configure_interactor()

    @property
    def _app(self) -> UniverseApplication:
        assert self._app_available, NO_APP_MESSAGE
        app = self._test_driver.app
        assert app, NO_APP_MESSAGE
        return app

    @property
    def _tempdir(self):
        return self._test_driver.galaxy_test_tmp_dir

    @classmethod
    def _prepare_galaxy(cls):
        """Extension point for subclasses called before Galaxy is launched."""

    @classmethod
    def _configure_app(cls):
        """Extension point for subclasses called after Galaxy is launched.

        ```self._app``` can be used to access Galaxy core app.
        """

    def _skip_unless_postgres(self):
        if not self._app.config.database_connection.startswith("post"):
            raise SkipTest("Test only valid for postgres")

    def _decode_id(self, encoded_id: str) -> int:
        """Decode an encoded API id to its raw int via the live app's security helper."""
        return self._app.security.decode_id(encoded_id)

    def _user_id_for_api_key(self, api_key: str) -> int:
        """Return the raw integer ``User.id`` for the user owning ``api_key``."""
        response = requests.get(urljoin(self.url, "api/users/current"), params={"key": api_key})
        response.raise_for_status()
        return self._decode_id(response.json()["id"])

    def _run_tool_test(self, *args, **kwargs):
        return self._test_driver.run_tool_test(*args, **kwargs)

    @classmethod
    def temp_config_dir(cls, name):
        # realpath here to get around problems with symlinks being blocked.
        return os.path.realpath(os.path.join(cls._test_driver.galaxy_test_tmp_dir, name))

    @pytest.fixture
    def history_id(self) -> Iterator[str]:
        assert self.dataset_populator
        with self.dataset_populator.test_history() as history_id:
            yield history_id


class IntegrationTestCase(IntegrationInstance, TestCase):
    """Unit TestCase with utilities for spinning up Galaxy."""


class SSEIntegrationTestCase(IntegrationTestCase):
    """IntegrationTestCase against a server with SSE updates enabled."""

    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["enable_sse_updates"] = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def _listener(self, api_key: str | None = None) -> SSELineListener:
        """A started listener on the event stream of ``api_key``'s user, by default the test user."""
        api_key = api_key or self.galaxy_interactor.api_key
        assert api_key is not None
        listener = SSELineListener(urljoin(self.url, "api/events/stream"), api_key)
        listener.start()
        return listener


def integration_module_instance(clazz: type[IntegrationInstance]):
    def _instance() -> Iterator[IntegrationInstance]:
        instance = clazz()
        instance.setUpClass()
        instance.setUp()
        try:
            yield instance
        finally:
            instance.tearDown()
            instance.tearDownClass()

    return pytest.fixture(scope="module")(_instance)


def integration_tool_runner(tool_ids):
    def test_tools(instance, tool_id):
        instance._run_tool_test(tool_id)

    return pytest.mark.parametrize("tool_id", tool_ids)(test_tools)


ObjectStoreConfigFormat = Literal["xml", "yml"]


class ConfiguresObjectStores:
    object_stores_parent: ClassVar[str]
    _test_driver: GalaxyTestDriver

    @classmethod
    def write_object_store_config_file(cls, filename: str, contents: str) -> str:
        temp_directory = cls.object_stores_parent
        config_path = os.path.join(temp_directory, filename)
        with open(config_path, "w") as f:
            f.write(contents)
        return config_path

    @classmethod
    def _configure_object_store(
        cls,
        template: string.Template,
        config: dict[str, Any],
        template_params: dict[str, Any] | None = None,
        format: ObjectStoreConfigFormat = "xml",
    ):
        temp_directory = cls._test_driver.mkdtemp()
        cls.object_stores_parent = temp_directory
        template_config = {"temp_directory": temp_directory}
        template_config.update(template_params or {})
        object_stores_config = template.safe_substitute(template_config)
        config_path = cls.write_object_store_config_file(f"object_store_conf.{format}", object_stores_config)
        config["object_store_config_file"] = config_path
        paths_regex = r'files_dir path="([^"]*)"'
        if format == "yml":
            paths_regex = r'(?:files_dir|path): "([^"]*)"'
        for path in re.findall(paths_regex, object_stores_config):
            assert path.startswith(temp_directory)
            dir_name = os.path.basename(path)
            os.path.join(temp_directory, dir_name)
            safe_makedirs(path)
            setattr(cls, f"{dir_name}_path", path)

    @classmethod
    def _configure_object_store_template_catalog(cls, catalog, config):
        template = catalog.replace("/data", cls.object_stores_parent)
        template_config_path = cls.write_object_store_config_file("templates.yml", template)
        config["object_store_templates_config_file"] = template_config_path


class ConfiguresFileSourceTemplates:
    _test_driver: GalaxyTestDriver

    @classmethod
    def _configure_file_source_template_catalog(cls, catalog: str, config):
        temp_directory = cls._test_driver.mkdtemp()
        template_config_path = os.path.join(temp_directory, "file_source_templates.yml")
        with open(template_config_path, "w") as f:
            f.write(catalog)

        config["file_source_templates_config_file"] = template_config_path


class ConfiguresObjectStoreTemplates:
    _test_driver: GalaxyTestDriver

    @classmethod
    def _configure_object_Store_template_catalog(cls, catalog: str, config):
        temp_directory = cls._test_driver.mkdtemp()
        template_config_path = os.path.join(temp_directory, "object_store_templates.yml")
        with open(template_config_path, "w") as f:
            f.write(catalog)

        config["object_store_templates_config_file"] = template_config_path


class ConfiguresDatabaseVault:
    @classmethod
    def _configure_database_vault(cls, config):
        config["vault_config_file"] = VAULT_CONF


class ConfiguresWorkflowScheduling:
    _test_driver: GalaxyTestDriver

    @classmethod
    def _configure_workflow_schedulers(cls, schedulers_conf: str, config):
        temp_directory = cls._test_driver.mkdtemp()
        template_config_path = os.path.join(temp_directory, "workflow_schedulers.xml")
        with open(template_config_path, "w") as f:
            f.write(schedulers_conf)

        config["workflow_schedulers_config_file"] = template_config_path

    @classmethod
    def _disable_workflow_scheduling(cls, config):
        noop_schedulers_conf = """<?xml version="1.0"?>
<workflow_schedulers default="core">
  <core id="core" />
  <handlers>
    <handler id="a_fake_handler_should_prevent_the_real_process_from_scheduling" />
  </handlers>
</workflow_schedulers>
"""
        cls._configure_workflow_schedulers(noop_schedulers_conf, config)


class ConfigureAllowedUrlHeaders:
    _test_driver: GalaxyTestDriver

    @classmethod
    def _configure_allowed_url_headers(cls, allowed_url_headers_conf: str, config):
        temp_directory = cls._test_driver.mkdtemp()
        url_headers_conf_path = os.path.join(temp_directory, "url_headers_conf.yml")
        with open(url_headers_conf_path, "w") as f:
            f.write(allowed_url_headers_conf)
        config["url_headers_config_file"] = url_headers_conf_path


class ConfiguresMockEmails:
    """Have Galaxy write each email it sends to ``email_path`` as JSON instead of mailing it."""

    email_path: ClassVar[str]
    _test_driver: GalaxyTestDriver
    url: str

    @classmethod
    def _configure_mock_emails(cls, config: dict[str, Any]):
        cls.email_path = os.path.join(cls._test_driver.mkdtemp(), "email.json")
        config["email_from"] = "galaxy-noreply@example.com"
        config["smtp_server"] = f"mock_emails_to_path://{cls.email_path}"

    def _read_mock_email(self) -> dict[str, Any]:
        with open(self.email_path) as f:
            return json.load(f)

    def _read_activation_link(self, email_address: str) -> str:
        email = self._read_mock_email()
        assert email["to"] == email_address
        assert email["subject"] == "Galaxy Account Activation"
        match = re.search(r"(?:https?://[^/\s]+)?(?:/[^/\s?]+)*/user/activate\?\S+", email["body"])
        assert match, f"No activation link found in email body:\n{email['body']}"
        link = match.group()
        # Without instance_access_url the email carries only the link's path.
        if link.startswith("/"):
            server = urlsplit(self.url)
            link = f"{server.scheme}://{server.netloc}{link}"
        return link


class UsesFakeAIProvider:
    """Serve a FakeAIProvider for the test class.

    It starts before Galaxy is configured, so ``handle_galaxy_config_kwds`` can point
    Galaxy's AI base URLs at it.
    """

    fake_ai_provider: ClassVar[FakeAIProvider]

    @classmethod
    def setUpClass(cls):
        cls.fake_ai_provider = FakeAIProvider()
        cls.fake_ai_provider.start()
        try:
            super().setUpClass()  # type: ignore[misc]
        except BaseException:
            cls.fake_ai_provider.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()  # type: ignore[misc]
        finally:
            cls.fake_ai_provider.stop()

    def setUp(self):
        super().setUp()  # type: ignore[misc]
        self.fake_ai_provider.clear()

    @classmethod
    def _configure_fake_ai_provider(cls, config, model: str = "fake_model"):
        config["ai_api_key"] = "fake_api_key"
        config["ai_api_base_url"] = cls.fake_ai_provider.base_url()
        config["ai_model"] = model
        # The test driver enables the static agent backend by default; real agents should call the provider.
        config["inference_services"] = {}
