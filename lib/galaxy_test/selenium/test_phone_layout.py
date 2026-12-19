"""The layout on a phone-sized screen, where the side panels cover the center panel."""

from galaxy.selenium.driver_factory import MOBILE_WINDOW_WIDTH
from .framework import (
    selenium_test,
    SeleniumTestCase,
)

WIDTHS_JS = """
return {
    layout: document.documentElement.clientWidth,
    content: document.documentElement.scrollWidth,
    center: Math.round(document.querySelector("#center").getBoundingClientRect().width),
};
"""


class TestPhoneLayout(SeleniumTestCase):
    mobile_viewport = True
    ensure_registered = True

    @selenium_test
    def test_run_tool_and_view_dataset(self):
        self.dataset_populator.new_dataset(self.current_history_id(), content="1\t2\n", name="phone input", wait=True)
        self.home()
        self._assert_center_panel_fills_screen()

        # The tool panel covers the center panel and gives way to the tool form.
        self.tool_open("cat1")
        self.components.tool_form.execute.wait_for_visible()
        self.components._.toolbox_panel.wait_for_absent_or_hidden()
        self._assert_center_panel_fills_screen()
        self.tool_form_execute()
        self.wait_for_selector_visible("#tool-run-outputs")

        # So does the history panel, which the bottom bar opens.
        history_panel = self.components.history_panel
        history_panel._.wait_for_absent_or_hidden()
        history_panel.compact_toggle.wait_for_and_click()
        self.history_panel_wait_for_hid_ok(2)
        self.display_dataset(2)
        history_panel._.wait_for_absent_or_hidden()
        self._assert_center_panel_fills_screen()

    @selenium_test
    def test_published_history(self):
        history_id = self.current_history_id()
        self.dataset_populator.new_dataset(history_id, content="1\t2\n", name="phone published", wait=True)
        self.dataset_populator.make_public(history_id)
        self.get(f"published/history?id={history_id}")

        # A published item has the same shell, with what the side panel says about it below the item.
        self.wait_for_selector_visible("#center .history-layout")
        self._assert_center_panel_fills_screen()
        about = self.wait_for_selector_visible("#center .published-item-about")
        assert "About this History" in about.text

    def _assert_center_panel_fills_screen(self):
        widths = self.execute_script(WIDTHS_JS)
        # Without a viewport meta tag a phone lays the page out about 980px wide and shrinks it.
        assert widths["layout"] == MOBILE_WINDOW_WIDTH, widths
        assert widths["content"] <= widths["layout"], widths
        assert widths["center"] == widths["layout"], widths
