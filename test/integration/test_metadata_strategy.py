import logging

from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver.integration_util import IntegrationTestCase

EMBEDDED_PULSAR_JOB_CONFIG = {
    "runners": {
        "pulsar_embed": {
            "load": "galaxy.jobs.runners.pulsar:PulsarEmbeddedJobRunner",
            "pulsar_app_config": {
                "tool_dependency_dir": "none",
                "conda_auto_init": False,
                "conda_auto_install": False,
            },
        },
    },
    "execution": {
        "default": "pulsar_embed",
        "environments": {"pulsar_embed": {"runner": "pulsar_embed"}},
    },
}


class TestDiskUsageUpdateDefault(IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_run_work_dir_glob(self, history_id):
        # Run a tool with a work dir glob and ensure content and disk usage is updated.
        self.dataset_populator.new_dataset(history_id, content="fwd1Test", wait=True)
        initial_disk_usage = self.dataset_populator.total_disk_usage()
        response = self.dataset_populator.run_tool("from_work_dir_glob", {}, history_id, assert_ok=True)
        self.dataset_populator.wait_for_job(job_id=response["jobs"][0]["id"])
        final_disk_usage = self.dataset_populator.total_disk_usage()
        assert final_disk_usage == initial_disk_usage + 3

    def test_failed_job_keeps_exit_code_job_message(self, history_id):
        response = self.dataset_populator.run_tool("exit_code_from_env", {"input": 5}, history_id)
        job_id = response["jobs"][0]["id"]
        self.dataset_populator.wait_for_job(job_id)
        job = self.dataset_populator.get_job_details(job_id, full=True).json()
        assert job["state"] == "error"
        assert job["exit_code"] == 1
        assert [message["exit_code"] for message in job["job_messages"]] == [1]


class TestEmbeddedPulsarCeleryExtended(TestDiskUsageUpdateDefault):
    """Pulsar jobs whose metadata is set on the Galaxy host, by a Celery task."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config"] = EMBEDDED_PULSAR_JOB_CONFIG
        config["metadata_strategy"] = "celery_extended"


class TestDiskUsageCeleryExtended(TestDiskUsageUpdateDefault):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["metadata_strategy"] = "celery_extended"

    def test_external_metadata_dispatch_is_logged(self, history_id, caplog):
        with caplog.at_level(logging.DEBUG, logger="galaxy.jobs.runners"):
            response = self.dataset_populator.run_tool("from_work_dir_glob", {}, history_id, assert_ok=True)
            encoded_job_id = response["jobs"][0]["id"]
            self.dataset_populator.wait_for_job(job_id=encoded_job_id)

        job_id = self._decode_id(encoded_job_id)
        assert f"Dispatching external metadata execution to celery for job: {job_id}" in caplog.messages
