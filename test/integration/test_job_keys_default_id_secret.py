"""Job keys depend on nothing but id_secret, so Galaxy refuses them while id_secret has its public default."""

import tempfile

import requests

from galaxy import model
from galaxy_test.base import api_asserts
from galaxy_test.driver import integration_util

FILE_CONTENT = "content only the job should read"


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
