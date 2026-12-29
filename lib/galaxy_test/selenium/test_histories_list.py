from selenium.webdriver.common.by import By

from galaxy.selenium.keys import Key
from .framework import (
    retry_assertion_during_transitions,
    selenium_test,
    SeleniumTestCase,
    SharedStateSeleniumTestCase,
)

HISTORY_CARDS_AXE_IMPACT_LEVEL = "moderate"

# the closed "switch to history" dialog of the history panel renders cards with the same ids
HISTORY_CARDS_VIOLATION_EXCEPTIONS = ["duplicate-id-active"]


class TestSavedHistories(SharedStateSeleniumTestCase):
    @selenium_test
    def test_histories_list(self):
        self._login()
        self.navigate_to_histories_page()
        self.assert_histories_in_list([self.history2_name, self.history3_name])

    @selenium_test
    def test_history_switch(self):
        self._login()
        self.navigate_to_histories_page()
        self.screenshot("histories_saved_grid")
        self.select_history_card_operation(self.history2_name, '[id^="g-card-action-switch-history-"]')
        self.sleep_for(self.wait_types.UX_RENDER)

        @retry_assertion_during_transitions
        def assert_history_name_switched():
            assert self.history_panel_name() == self.history2_name

        assert_history_name_switched()

    @selenium_test
    def test_history_view(self):
        self._login()
        self.navigate_to_histories_page()
        self.select_history_card_operation(self.history2_name, '[id^="g-card-action-view-history-"]')
        history_name = self.wait_for_selector("[data-description='name display']")
        assert history_name.text == self.history2_name

    @selenium_test
    def test_history_publish(self):
        self._login()
        self.navigate_to_histories_page()

        # Publish the history
        self.select_history_card_operation(self.history2_name, '[id^="g-card-action-share-access-management-history-"]')
        self.make_accessible_and_publishable()

        self.navigate_to_histories_page()
        self.components.histories.advanced_search_toggle.wait_for_and_click()
        self.check_advanced_search_filter("published")
        self.sleep_for(self.wait_types.UX_RENDER)

        self.assert_histories_in_list([self.history2_name])

    @selenium_test
    def test_rename_history(self):
        self._login()
        self.navigate_to_histories_page()

        self.select_history_card_operation("Unnamed history", '[id^="g-card-rename-history-"]')

        self.rename_modal_rename("history", self.history1_name)

        self.navigate_to_histories_page()

        self.assert_histories_in_list([self.history1_name, self.history2_name, self.history3_name])

    @selenium_test
    def test_delete_and_undelete_history(self):
        self._login()
        self.navigate_to_histories_page()

        # Delete the history
        self.select_history_card_operation(self.history2_name, '[id^="g-card-action-delete-history-"]', True)
        self.components.confirm_dialog.ok_button.wait_for_and_click()

        self.sleep_for(self.wait_types.UX_RENDER)
        self.assert_histories_in_list([self.history2_name], False)

        self.components.histories.advanced_search_toggle.wait_for_and_click()
        self.check_advanced_search_filter("deleted")
        self.sleep_for(self.wait_types.UX_RENDER)

        # Restore the history
        self.select_history_card_operation(self.history2_name, '[id^="g-card-action-restore-history-"]')

        self.assert_histories_sorted_in_list([])
        self.components.histories.reset_input.wait_for_and_click()

        self.assert_histories_in_list([self.history2_name])

    @selenium_test
    def test_permanently_delete_history(self):
        self._login()
        self.create_history(self.history4_name)

        self.navigate_to_histories_page()
        self.assert_histories_in_list([self.history4_name])

        self.select_history_card_operation(self.history4_name, '[id^="g-card-action-purge-history-"]', True)
        self.components.confirm_dialog.ok_button.wait_for_and_click()

        self.sleep_for(self.wait_types.UX_RENDER)
        self.assert_histories_in_list([self.history4_name], False)

        self.components.histories.advanced_search_toggle.wait_for_and_click()
        self.check_advanced_search_filter("purged")
        self.sleep_for(self.wait_types.UX_RENDER)

        self.assert_histories_in_list([self.history4_name])

    @selenium_test
    def test_delete_and_undelete_multiple_histories(self):
        self._login()
        self.navigate_to_histories_page()

        # Select multiple histories
        self.toggle_card_selection_in_list("#history-list", [self.history2_name, self.history3_name])

        # Delete multiple histories
        self.components.histories.bulk_delete_button.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_and_click()
        # Histories are deleted one at a time; the selection (and with it the button) is reset after the last one.
        self.components.histories.bulk_delete_button.wait_for_absent_or_hidden()
        self.components.histories.list_loading.wait_for_absent()
        self.assert_histories_in_list([self.history2_name, self.history3_name], False)

        # Display deleted histories
        self.components.histories.advanced_search_toggle.wait_for_and_click()
        self.check_advanced_search_filter("deleted")

        # Select multiple histories
        self.assert_histories_in_list([self.history2_name, self.history3_name])
        self.toggle_card_selection_in_list("#history-list", [self.history2_name, self.history3_name])
        assert "Restore (2)" in self.components.histories.bulk_restore_button.wait_for_text()

        # Restore multiple histories
        self.components.histories.bulk_restore_button.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_and_click()
        self.components.histories.bulk_restore_button.wait_for_absent_or_hidden()
        self.components.histories.list_loading.wait_for_absent()

        # Verify deleted histories have been restored
        self.components.histories.reset_input.wait_for_and_click()
        self.assert_histories_in_list([self.history2_name, self.history3_name])

    @selenium_test
    def test_bulk_open_in_multiview(self):
        self._login()
        self.navigate_to_histories_page()

        # Select multiple histories
        self.toggle_card_selection_in_list("#history-list", [self.history2_name, self.history3_name])

        # Open selected histories in multiview
        self.components.histories.bulk_open_multiview_button.wait_for_and_click()

        # Wait for navigation to multiview page
        self.sleep_for(self.wait_types.UX_RENDER)

        # Verify we are on the multiview page
        assert "/histories/view_multiple" in self.current_url

        # Verify the selected histories are present in the multiview panel
        present_histories = self.components.multi_history_panel.histories.all()
        present_history_names = [self.get_history_name(history) for history in present_histories]
        assert set(present_history_names) == {self.history2_name, self.history3_name}

    @selenium_test
    def test_bulk_open_in_multiview_limit_confirmation(self):
        self._login()

        # Create additional histories to exceed the limit (10 is the max)
        additional_histories = []
        for _i in range(10 + 1):
            history_name = self._get_random_name()
            self.create_history(history_name)
            additional_histories.append(history_name)

        self.navigate_to_histories_page()

        # Select more than 10 histories (we'll select 11)
        all_histories_to_select = additional_histories
        self.toggle_card_selection_in_list("#history-list", all_histories_to_select)

        # Click the bulk open multiview button
        self.components.histories.bulk_open_multiview_button.wait_for_and_click()

        # Wait for the confirmation dialog to appear
        self.sleep_for(self.wait_types.UX_RENDER)

        # Verify the confirmation dialog is displayed
        confirm_dialog = self.components.confirm_dialog
        confirm_dialog.message.wait_for_visible()

        # Verify the dialog contains information about the limit
        dialog_text = confirm_dialog.message.wait_for_text()
        assert "10" in dialog_text  # The maximum number of histories
        assert "11" in dialog_text  # The number of histories selected

        # Click confirm to proceed despite the limit
        self.components.confirm_dialog.ok_button.wait_for_and_click()

        # Wait for dialog to close
        self.sleep_for(self.wait_types.UX_RENDER)

        # Verify we are on the multiview page
        assert "/histories/view_multiple" in self.current_url

        # Verify the maximum allowed histories are opened in multiview
        present_histories = self.components.multi_history_panel.histories.all()
        assert len(present_histories) == 10

    def get_history_name(self, history):
        history_name_element = history.find_element(By.CSS_SELECTOR, "[data-description='name display']")
        return history_name_element.text

    @selenium_test
    def test_sort_by_name(self):
        self._login()
        self.navigate_to_histories_page()

        histories = self.components.histories
        # The first click selects name (still descending), the second switches to ascending.
        histories.sort_button(field="Name", direction="ascending").wait_for_and_click()
        histories.sort_button(field="Name", direction="ascending").wait_for_and_click()
        histories.sort_button(field="Name", direction="descending").wait_for_visible()
        histories.list_loading.wait_for_absent()

        expected_histories = [self.history2_name, self.history3_name]

        actual_histories = self.get_history_titles(len(expected_histories))

        if self.history1_name in actual_histories:
            expected_histories.append(self.history1_name)
        expected_histories = sorted(expected_histories)

        # Filter out histories created by other tests
        actual_histories = [x for x in actual_histories if x in self.all_histories]

        assert actual_histories == expected_histories

    @selenium_test
    def test_standard_search(self):
        self._login()
        self.navigate_to_histories_page()
        self.components.histories.search_input.wait_for_and_send_keys(self.history2_name)
        self.assert_histories_sorted_in_list([self.history2_name])
        self.components.histories.reset_input.wait_for_and_click()
        self.components.histories.search_input.wait_for_and_send_keys(self.history4_name)
        self.assert_histories_sorted_in_list([])

    @selenium_test
    def test_advanced_search(self):
        self._login()
        self.navigate_to_histories_page()
        # search by name
        self.components.histories.advanced_search_toggle.wait_for_and_click()
        self.components.histories.advanced_search_name_input.wait_for_and_send_keys(self.history3_name)
        self.assert_histories_present([self.history3_name])

        self.components.histories.reset_input.wait_for_and_click()

        self.components.histories.advanced_search_name_input.wait_for_and_send_keys(self.history2_name)
        self.assert_histories_present([self.history2_name])

        self.components.histories.reset_input.wait_for_and_click()

        self.components.histories.advanced_search_name_input.wait_for_and_send_keys(self.history4_name)
        self.assert_histories_present([])

        self.components.histories.reset_input.wait_for_and_click()

        # search by tags
        self.components.histories.advanced_search_tag_area.wait_for_and_click()
        input_element = self.components.histories.advanced_search_tag_input.wait_for_visible()
        input_element.send_keys(self.history3_tags[0])
        self.send_enter(input_element)
        self.assert_histories_present([self.history3_name])

    @retry_assertion_during_transitions
    def assert_histories_present(self, expected_histories, sort_by_matters=False):
        self.sleep_for(self.wait_types.UX_RENDER)
        actual_histories = self.get_history_titles(len(expected_histories))
        assert len(actual_histories) == len(expected_histories)

        assert actual_histories == expected_histories

    def get_present_histories(self):
        self.sleep_for(self.wait_types.UX_RENDER)
        return self.components.histories.history_cards.all()

    @selenium_test
    def test_tags(self):
        self._login()
        self.navigate_to_histories_page()

        self.sleep_for(self.wait_types.UX_RENDER)

        # Insert a tag
        tags_cell = self.get_history_card(self.history2_name).find_element(By.CSS_SELECTOR, ".stateless-tags")
        self.add_tag(tags_cell, self.history2_tags[0])

        # Search by tag
        tag = tags_cell.find_element(By.CSS_SELECTOR, ".tag")
        tag.click()

        self.sleep_for(self.wait_types.UX_RENDER)

        self.assert_histories_sorted_in_list([self.history2_name], False)

    @selenium_test
    def test_tag_editor_stays_open_on_non_first_card(self):
        self._login()
        self.navigate_to_histories_page()
        self.components.histories.history_cards.wait_for_element_count_of_at_least(2)

        history_ids = self.get_history_card_history_ids()
        history_id = history_ids[-1]
        card = self.components.histories.history_card.selector(history_id=history_id)
        tags = [self._get_random_name(len=5), self._get_random_name(len=5)]

        card.tags_toggle.wait_for_and_click()
        self.tagging_add(tags, auto_closes=False, parent_selector=f"{card.selector} ")
        for tag in tags:
            card.tag(tag=tag).wait_for_visible()

        def tags_saved():
            return set(tags) <= set(self.api_get(f"histories/{history_id}")["tags"])

        self._wait_on(tags_saved, "history tags to be saved", wait_type=self.wait_types.DATABASE_OPERATION)
        assert self.get_history_card_history_ids() == history_ids

        self.navigate_to_histories_page()
        for tag in tags:
            card.tag(tag=tag).wait_for_visible()

    def get_history_card_history_ids(self):
        return [
            card.get_attribute("id").removeprefix("g-card-history-")
            for card in self.components.histories.history_cards.all()
        ]

    def _login(self):
        self.home()
        self.submit_login(self.user_email, retries=3)

    @retry_assertion_during_transitions
    def assert_histories_sorted_in_list(self, expected_histories, sort_matters=True):
        actual_histories = self.get_history_titles(len(expected_histories))
        if not sort_matters:
            actual_histories = set(actual_histories)
            expected_histories = set(expected_histories)
        assert actual_histories == expected_histories

    @retry_assertion_during_transitions
    def assert_histories_in_list(self, expected_histories, present=True):
        actual_histories = self.get_history_titles(len(expected_histories))
        intersection = set(actual_histories).intersection(expected_histories)
        if present:
            assert intersection == set(expected_histories)
        else:
            assert intersection == set()

    def add_tag(self, tags_cell, tag):
        tag_button = tags_cell.find_element(By.CSS_SELECTOR, ".toggle-button")
        tag_button.click()
        tag_input = tags_cell.find_element(By.CSS_SELECTOR, ".headless-multiselect input")
        tag_input.send_keys(tag)
        self.send_enter(tag_input)
        self.send_escape(tag_input)
        self.sleep_for(self.wait_types.UX_RENDER)

    def setup_shared_state(self):
        TestSavedHistories.user_email = self._get_random_email()
        TestSavedHistories.history1_name = self._get_random_name()
        TestSavedHistories.history2_name = self._get_random_name()
        TestSavedHistories.history3_name = self._get_random_name()
        TestSavedHistories.history4_name = self._get_random_name()
        TestSavedHistories.history2_tags = [self._get_random_name(len=5)]
        TestSavedHistories.history3_tags = [self._get_random_name(len=5)]
        TestSavedHistories.history4_tags = [self._get_random_name(len=5)]
        TestSavedHistories.all_histories = [self.history1_name, self.history2_name, self.history3_name]

        self.register(self.user_email)
        self.create_history(self.history2_name)
        self.create_history(self.history3_name)
        self.history_panel_add_tags(self.history3_tags)

    def create_history(self, name):
        self.home()
        self.history_panel_create_new_with_name(name)
        # Wait for the panel label to reflect the new name, confirming the
        # rename XHR has completed before any subsequent home() navigation
        # that would otherwise cancel the still-in-flight request.
        self.wait_for_selector(f'[data-description="name display"][title="{name}"]')


class TestHistoriesRangeSelection(SeleniumTestCase):
    ensure_registered = True

    @selenium_test
    def test_shift_click_selects_a_range(self):
        first, second, third, fourth = self._show_histories(4)

        self._card_title(first).wait_for_and_click()
        self.shift_click(self._card_title(third).wait_for_visible())
        # The range starts after the card clicked first.
        self._assert_selected([second, third])
        self.screenshot("histories_shift_click_range")
        self.components.histories.history_cards.assert_no_axe_violations_with_impact_of_at_least(
            HISTORY_CARDS_AXE_IMPACT_LEVEL, HISTORY_CARDS_VIOLATION_EXCEPTIONS
        )

        self.shift_click(self._card_title(fourth).wait_for_visible())
        self._assert_selected([second, third, fourth])

    @selenium_test
    def test_shift_arrow_extends_the_selection(self):
        first, second, third = self._show_histories(3)

        self._card_title(first).wait_for_and_click()
        self.press(Key.ARROW_DOWN)
        self.press(Key.ARROW_DOWN, modifiers=[Key.SHIFT])
        self._assert_selected([second, third])

        # An arrow key on a card's checkbox does not move to another card, so Space still reaches the checkbox.
        select = self.components.histories.history_card.selector(history_id=third).select.wait_for_present()
        self.press(Key.ARROW_UP, element=select)
        self.press(Key.SPACE)
        self._assert_selected([second])

    def _show_histories(self, count):
        """Create ``count`` histories and return their ids in the order My Histories lists them."""
        history_ids = [self.dataset_populator.new_history(self._get_random_name()) for _ in range(count)]
        self.navigate_to_histories_page()
        for history_id in history_ids:
            self._card_title(history_id).wait_for_visible()
        return [id for id in self._card_ids(self.components.histories.history_cards) if id in history_ids]

    def _card_title(self, history_id):
        return self.components.histories.history_card.selector(history_id=history_id).title

    def _card_ids(self, cards):
        return [card.get_attribute("id").removeprefix("g-card-history-") for card in cards.all()]

    @retry_assertion_during_transitions
    def _assert_selected(self, history_ids):
        assert self._card_ids(self.components.histories.selected_history_cards) == history_ids


class TestHistoriesPurge(SeleniumTestCase):
    ensure_registered = True

    @selenium_test
    def test_purge_all_histories(self):
        self.home()
        history_ids = [self.current_history_id()]
        history_ids += [self.dataset_populator.new_history(f"purge me {i}") for i in range(2)]
        self.navigate_to_histories_page()
        titles = self.get_history_titles(True)
        assert len(titles) == len(history_ids)
        assert {"purge me 0", "purge me 1"} <= set(titles)
        self.screenshot("histories_before_bulk_purge")
        self.histories_purge_all()

        def all_purged():
            return all(self.api_get(f"histories/{history_id}")["purged"] for history_id in history_ids)

        self._wait_on(all_purged, "histories to be purged", wait_type=self.wait_types.DATABASE_OPERATION)
