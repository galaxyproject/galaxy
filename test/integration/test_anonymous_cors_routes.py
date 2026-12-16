import requests

from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

ORIGIN = {"Origin": "https://example.org"}


class TestAnonymousCorsRoutes(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["anonymous_cors_routes"] = "landings"

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_group_left_out_sends_no_cors_headers(self):
        history_id = self.dataset_populator.new_history()
        hda = self.dataset_populator.new_dataset(history_id, content="public data", wait=True)
        self.dataset_populator.make_dataset_public(history_id, hda["id"])
        url = self._api_url(f"datasets/{hda['id']}/display")
        response = requests.get(url, headers=ORIGIN)
        self._assert_status_code_is(response, 200)
        assert response.text == "public data\n"
        preflight = requests.options(url, headers={**ORIGIN, "Access-Control-Request-Method": "GET"})
        for headers in (response.headers, preflight.headers):
            assert not [name for name in headers if name.lower().startswith("access-control-")]

    def test_listed_group_sends_cors_headers(self):
        preflight = requests.options(
            self._api_url("workflow_landings"), headers={**ORIGIN, "Access-Control-Request-Method": "POST"}
        )
        self._assert_status_code_is(preflight, 200)
        assert preflight.headers["Access-Control-Allow-Origin"] == "*"
