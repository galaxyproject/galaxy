import os

from .framework import (
    selenium_test,
    SeleniumIntegrationTestCase,
)

EXTRA_PREFS_CONF = os.path.join(os.path.dirname(__file__), "user_preferences_extra_conf.yml")
STORED_SECRET_HINT = "A value is stored. Leave this empty to keep it."
TOKEN = "selenium_section|token"


class TestUserExtraPreferencesSeleniumIntegration(SeleniumIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_preferences_extra_conf_path"] = EXTRA_PREFS_CONF

    @selenium_test
    def test_save_secret(self):
        self.register()
        self.navigate_to_user_preferences()
        self.components.preferences.extra_preferences.wait_for_and_click()
        extra_preferences = self.components.extra_preferences
        assert STORED_SECRET_HINT not in extra_preferences.element(key=TOKEN).wait_for_text()
        extra_preferences.input(key=TOKEN).wait_for_and_send_keys("a_selenium_secret")
        self.screenshot("user_extra_preferences_secret_typed")
        extra_preferences.save.wait_for_and_click()
        extra_preferences.saved.wait_for_visible()
        assert STORED_SECRET_HINT in extra_preferences.element(key=TOKEN).wait_for_text()
        # the stored secret is never sent back to the browser
        assert extra_preferences.input(key=TOKEN).wait_for_value() == ""
        self.screenshot("user_extra_preferences_secret_stored")
