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
