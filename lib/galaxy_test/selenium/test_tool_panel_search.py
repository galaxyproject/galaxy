import json

from galaxy_test.base.populators import skip_without_tool
from .framework import (
    playwright_only,
    selenium_test,
    SeleniumTestCase,
)


class TestToolPanelSearchPlaywright(SeleniumTestCase):
    def _favorite_top_level_order(self):
        items = self.page.locator('[data-description="favorites-top-level-list"] > .favorite-top-level-item')
        order = []
        for index in range(items.count()):
            item = items.nth(index)
            order.append((item.get_attribute("data-favorite-type"), item.get_attribute("data-favorite-id")))
        return order

    def _favorite_order_from_api(self, interactor, user_id):
        user_response = interactor.get(f"users/{user_id}")
        assert user_response.status_code == 200, user_response.text
        favorites = user_response.json()["preferences"]["favorites"]
        if isinstance(favorites, str):
            favorites = json.loads(favorites)
        return favorites["order"]

    def _drag_favorite_item_above(self, source_type, target_type):
        source_handle = self.page.locator(
            f'[data-favorite-type="{source_type}"] [data-description="favorite-top-level-drag-target"]'
        )
        target_item = self.page.locator(f'[data-favorite-type="{target_type}"]')
        self.playwright_drag_item_above(source_handle, target_item)

    @playwright_only("Validates tool panel search behavior with Playwright backend.")
    @selenium_test
    def test_tool_panel_search_my_panel(self):
        self.home()
        self.open_toolbox()
        self.swap_to_tool_panel("my_panel")

        tool_panel = self.components.tool_panel
        tool_panel.toolbox.wait_for_visible()

        search = self.components.tools.search
        search.wait_for_visible()
        search.wait_for_and_send_keys("filter failed")

        tool_panel.tool_link(tool_id="__FILTER_FAILED_DATASETS__").wait_for_visible()

    @selenium_test
    def test_show_full_section_from_search_results(self):
        self.home()
        self.open_toolbox()
        search = self.components.tools.search
        tool_panel = self.components.tool_panel
        section_tool = tool_panel.tool_link(tool_id="Filter1")
        # In another section or in none, depending on the tool configuration.
        other_tool = tool_panel.tool_link(tool_id="__FILTER_FAILED_DATASETS__")
        search.wait_for_and_send_keys("id:filter")
        tool_panel.toggle_sections_button.wait_for_and_click()
        section_tool.wait_for_visible()
        other_tool.wait_for_visible()

        section_name = tool_panel.section_name(section_id="filter").wait_for_text()
        tool_panel.show_full_section(section_id="filter").wait_for_and_click()
        self._wait_on(lambda: search.wait_for_value() == f"section:{section_name}", "the search to be for the section")
        other_tool.wait_for_absent_or_hidden()
        section_tool.wait_for_visible()
        self.screenshot("tool_panel_search_full_section")

    @selenium_test
    def test_recent_tools_label_toggles_and_clears(self):
        self.login()
        self.home()
        self.run_environment_test_tool()
        self.history_panel_wait_for_hid_visible(1)
        self.home()
        self.open_toolbox()
        self.swap_to_tool_panel("my_panel")

        tool_panel = self.components.tool_panel
        label = tool_panel.recent_tools_label
        tool_link = tool_panel.tool_link(tool_id="environment_variables")
        tool_link.wait_for_visible()
        self.screenshot("tool_panel_recent_tools")
        # The whole label toggles, not only its text.
        label.wait_for_and_click()
        tool_link.wait_for_absent_or_hidden()
        label.wait_for_and_click()
        tool_link.wait_for_visible()

        tool_panel.clear_recent_tools.wait_for_and_click()
        label.wait_for_absent_or_hidden()

    @playwright_only("Validates mixed-type top-level favorite reordering with Playwright backend.")
    @selenium_test
    @skip_without_tool("cat1")
    def test_tool_panel_favorites_reorder_my_panel(self):
        self.login()
        interactor = self.api_interactor_for_logged_in_user()
        user_response = interactor.get("users/current")
        assert user_response.status_code == 200, user_response.text
        user_id = user_response.json()["id"]

        tool_favorite_response = interactor.put(
            f"users/{user_id}/favorites/tools",
            data={"object_id": "cat1"},
            json=True,
        )
        assert tool_favorite_response.status_code == 200, tool_favorite_response.text

        tag_favorite_response = interactor.put(
            f"users/{user_id}/favorites/tags",
            data={"object_id": "Text Manipulation"},
            json=True,
        )
        assert tag_favorite_response.status_code == 200, tag_favorite_response.text

        self.home()
        self.open_toolbox()
        self.swap_to_tool_panel("my_panel")

        tool_panel = self.components.tool_panel
        tool_panel.toolbox.wait_for_visible()
        self.wait_for_selector('[data-description="favorites-top-level-list"]')
        self.wait_for_selector('[data-favorite-type="tools"][data-favorite-id="cat1"]')
        self.wait_for_selector('[data-favorite-type="tags"][data-favorite-id="Text Manipulation"]')

        assert self._favorite_top_level_order()[:2] == [
            ("tools", "cat1"),
            ("tags", "Text Manipulation"),
        ]

        self._drag_favorite_item_above("tags", "tools")

        expected_order = [
            {"object_type": "tags", "object_id": "Text Manipulation"},
            {"object_type": "tools", "object_id": "cat1"},
        ]
        self._wait_on(
            lambda: self._favorite_order_from_api(interactor, user_id)[:2] == expected_order,
            "favorite order to persist after drag-and-drop",
        )
        self._wait_on(
            lambda: (
                self._favorite_top_level_order()[:2]
                == [
                    ("tags", "Text Manipulation"),
                    ("tools", "cat1"),
                ]
            ),
            "favorite tool panel order to update after drag-and-drop",
        )
