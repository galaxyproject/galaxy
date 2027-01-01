from .framework import (
    managed_history,
    selenium_test,
    SeleniumIntegrationTestCase,
)


class TestExportToAnotherGalaxySeleniumIntegration(SeleniumIntegrationTestCase):
    ensure_registered = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["short_term_storage_default_duration"] = 172800

    @selenium_test
    @managed_history
    def test_dialog_states_the_link_lifetime_of_this_server(self):
        collection = self.dataset_collection_populator.create_list_in_history(
            self.current_history_id(), contents=["1\n"], wait=True
        ).json()["output_collections"][0]
        self.home()
        self.history_panel_wait_for_hid_ok(collection["hid"])
        collection_view = self.history_panel_expand_collection(collection["hid"])
        collection_view.export_to_another_galaxy_button.wait_for_and_click()
        dialog = self.components.export_to_another_galaxy
        dialog.link.wait_for_visible()
        assert "usually after 2 days" in dialog.link_warning.wait_for_text()
