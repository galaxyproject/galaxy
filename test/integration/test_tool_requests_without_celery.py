from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util


class TestToolRequestsWithoutCelery(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["enable_celery_tasks"] = False
        config["metadata_strategy"] = "directory"

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_tool_request_refused(self):
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_populator.tool_request_raw("gx_int", {"parameter": 5}, history_id)
            assert response.status_code == 403, response.text
            assert "asynchronous tasks" in response.json()["err_msg"]
            assert self.dataset_populator.get_history_tool_requests(history_id) == []
