import os
import tempfile
from typing import Any

from galaxy.selenium.stories.tours import StoryTourCallback
from galaxy.selenium.web_element_protocol import WebElementProtocol
from galaxy.util import galaxy_root_path
from .framework import (
    selenium_test,
    SeleniumTestCase,
    TIMEOUT_MULTIPLIER,
)

STOCK_TOURS_DIRECTORY = os.path.join(galaxy_root_path, "config", "plugins", "tours")
DEFERRED_TOUR_URL = "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.fasta"


class TestStockToursTestCase(SeleniumTestCase):
    @selenium_test
    def test_core_galaxy_ui(self):
        sleep_on_steps = {
            "Tools": 20 * TIMEOUT_MULTIPLIER,
            "Select a tool": 2 * TIMEOUT_MULTIPLIER,
            "History": 20 * TIMEOUT_MULTIPLIER,
        }
        self.run_tour(
            os.path.join(STOCK_TOURS_DIRECTORY, "core.galaxy_ui.yaml"),
            sleep_on_steps=sleep_on_steps,
            tour_callback=TourCallback(self),
        )

    @selenium_test
    def test_core_windows(self):
        self.run_tour(
            os.path.join(STOCK_TOURS_DIRECTORY, "core.windows.yaml"),
            tour_callback=TourCallback(self),
        )

    @selenium_test
    def test_core_history(self):
        self.run_tour(
            os.path.join(STOCK_TOURS_DIRECTORY, "core.history.yaml"),
            tour_callback=TourCallback(self),
        )

    @selenium_test
    def test_core_deferred(self):
        # The tour shows users a real URL, run a copy that downloads the file from the test server instead.
        with open(os.path.join(STOCK_TOURS_DIRECTORY, "core.deferred.yaml")) as f:
            tour = f.read()
        assert DEFERRED_TOUR_URL in tour
        url = self.test_http_server.get_url(remote_url=DEFERRED_TOUR_URL, file_path="test-data/1.fasta")
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as local_tour:
            local_tour.write(tour.replace(DEFERRED_TOUR_URL, url))
            local_tour.flush()
            self.run_tour(local_tour.name, tour_callback=TourCallback(self))


class TourCallback(StoryTourCallback):
    def __init__(self, test_case: TestStockToursTestCase):
        super().__init__(test_case)
        self.test_case = test_case

    def handle_step(self, step: dict[str, Any], step_index: int, element: WebElementProtocol | None = None) -> None:
        self.test_case.assert_baseline_accessibility()
        super().handle_step(step, step_index, element)
