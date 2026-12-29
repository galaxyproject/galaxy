"""Job keys depend on nothing but id_secret, so Galaxy refuses them while id_secret has its public default."""

import os
import tempfile

import requests

from galaxy import model
from galaxy_test.base import api_asserts
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

FILE_CONTENT = "content only the job should read"
PULSAR_REMOTE_TRANSFER_JOB_CONF = """
runners:
  pulsar_embed:
    load: galaxy.jobs.runners.pulsar:PulsarEmbeddedJobRunner
    pulsar_app_config:
      tool_dependency_dir: none
      conda_auto_init: false
      conda_auto_install: false
execution:
  default: pulsar_embed
  environments:
    pulsar_embed:
      runner: pulsar_embed
      default_file_action: remote_transfer
"""


class TestJobKeysDefaultIdSecretIntegration(integration_util.IntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # The test driver sets an id_secret, go back to Galaxy's default.
        del config["id_secret"]

    def setUp(self):
        super().setUp()
        assert self._app.config.id_secret_is_default
        sa_session = self._app.model.session
        job = model.Job()
        job.state = model.Job.states.RUNNING
        sa_session.add(job)
        sa_session.commit()
        self.job_id = self._app.security.encode_id(job.id)
        self.job_key = self._app.security.encode_id(job.id, kind="jobs_files")
        self.token_key = self._app.security.encode_id(job.id, kind="jobs_token")

    def test_read_job_file_refused(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write(FILE_CONTENT)
            f.flush()
            response = requests.get(self._job_url("files"), params={"path": f.name, "job_key": self.job_key})
        self._assert_job_keys_refused(response)
        assert FILE_CONTENT not in response.text

    def test_write_job_file_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            data = {"path": f"{directory}/output", "job_key": self.job_key}
            response = requests.post(self._job_url("files"), data=data, files={"file": ("output", "content")})
        self._assert_job_keys_refused(response)

    def test_register_ports_refused(self):
        response = requests.post(self._job_url("ports"), json={"job_key": self.job_key, "container_runtime": {}})
        self._assert_job_keys_refused(response)

    def test_oidc_token_refused(self):
        params = {"job_key": self.token_key, "provider": "keycloak"}
        response = requests.get(self._job_url("oidc-tokens"), params=params)
        self._assert_job_keys_refused(response)

    def _job_url(self, action: str) -> str:
        return self._api_url(f"jobs/{self.job_id}/{action}")

    def _assert_job_keys_refused(self, response: requests.Response):
        api_asserts.assert_status_code_is(response, 403)
        api_asserts.assert_error_code_is(response, 403004)
        api_asserts.assert_error_message_contains(response, "id_secret")


class TestPulsarRemoteTransferDefaultIdSecretIntegration(integration_util.IntegrationTestCase):
    framework_tool_and_types = True
    dataset_populator: DatasetPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        del config["id_secret"]
        job_conf_path = os.path.join(cls._test_driver.mkdtemp(), "job_conf.yml")
        with open(job_conf_path, "w") as f:
            f.write(PULSAR_REMOTE_TRANSFER_JOB_CONF)
        config["job_config_file"] = job_conf_path

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_job_fails_at_submission(self):
        with self.dataset_populator.test_history() as history_id:
            self.dataset_populator.run_tool("create_2", inputs={}, history_id=history_id)
            dataset = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=False)
            assert dataset["state"] == "error"
            assert "id_secret" in dataset["misc_info"]
