from .framework import (
    selenium_test,
    SeleniumTestCase,
)


class TestHistoryArchive(SeleniumTestCase):
    ensure_registered = True

    @selenium_test
    def test_archive_current_history(self):
        name = self._get_random_name(prefix="archive")
        self.history_panel_create_new_with_name(name)
        history_id = self.current_history_id()
        # the server has the new name a moment before the panel and the wizard's heading show it
        self._wait_on(
            lambda: self.history_panel_name() == name,
            "history panel to show the new history name",
            wait_type=self.wait_types.UX_TRANSITION,
        )
        self.history_panel_archive(screenshot_name="history_archive_wizard")
        self.screenshot("history_archive_archived")
        history = self.dataset_populator.get_history(history_id)
        assert history["archived"], history
        # an archived history cannot stay current: the user is moved to another one
        self._wait_on(
            lambda: self.current_history_id() != history_id,
            "current history to switch away from the archived history",
            wait_type=self.wait_types.DATABASE_OPERATION,
        )
        self._wait_on(
            lambda: self.history_panel_name() != name,
            "history panel to show another history than the archived one",
            wait_type=self.wait_types.UX_TRANSITION,
        )
        self.navigate_to_histories_page()
        archived_card = self.components.histories.history_card.selector(history_id=history_id)
        archived_card.assert_absent_or_hidden()
        self.navigate_to_archived_histories()
        assert archived_card.title.wait_for_text() == name
        self.screenshot("histories_archived_list")

    @selenium_test
    def test_unarchive_history(self):
        name, history_id = self._archive_non_current_history()
        archived_card = self.components.histories.history_card.selector(history_id=history_id)
        self.navigate_to_archived_histories()
        assert archived_card.title.wait_for_text() == name
        self.histories_unarchive(history_id)
        # let the confirmation toast finish sliding in so the screenshot doesn't catch it half off the page
        self.components.toast.message.wait_for_visible()
        self.sleep_for(self.wait_types.UX_RENDER)
        self.screenshot("histories_archived_list_after_unarchive")
        history = self.dataset_populator.get_history(history_id)
        assert not history["archived"], history
        self.navigate_to_histories_page()
        assert archived_card.title.wait_for_text() == name

    @selenium_test
    def test_archived_history_set_as_current_shows_notice(self):
        _, history_id = self._archive_non_current_history()
        archived_card = self.components.histories.history_card.selector(history_id=history_id)
        archived_message = self.components.history_panel.archived_message
        self.navigate_to_archived_histories()
        archived_message.assert_absent_or_hidden()
        archived_card.set_as_current.wait_for_and_click()
        archived_message.wait_for_visible()
        archived_card.current.wait_for_visible()
        self.screenshot("history_panel_archived_notice")
        self.wait_for_current_history_id(history_id)
        history = self.dataset_populator.get_history(history_id)
        assert history["archived"], history

    def _archive_non_current_history(self) -> tuple[str, str]:
        """Create and archive a named history through the API, which leaves the current history as it is."""
        name = self._get_random_name(prefix="archive")
        history_id = self.dataset_populator.new_history(name)
        self.dataset_populator.archive_history(history_id).raise_for_status()
        return name, history_id
