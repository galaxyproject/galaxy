"""The layout on a phone-sized screen, where the side panels cover the center panel."""

from galaxy.selenium.driver_factory import MOBILE_WINDOW_WIDTH
from galaxy_test.base.workflow_fixtures import WORKFLOW_RENAME_ON_INPUT
from .framework import (
    selenium_test,
    SeleniumTestCase,
)

EDITOR_WORKFLOW = """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input1
"""

# How much of the workflow canvas an element covers, as [width, height] ratios.
COVERS_CANVAS_JS = """
const canvas = document.querySelector("#workflow-canvas").getBoundingClientRect();
const element = document.querySelector(arguments[0]).getBoundingClientRect();
return [element.width / canvas.width, element.height / canvas.height];
"""

WIDTHS_JS = """
return {
    layout: document.documentElement.clientWidth,
    content: document.documentElement.scrollWidth,
    center: Math.round(document.querySelector("#center").getBoundingClientRect().width),
};
"""

# Whether the middle of an element shows the element, and not something that covers it.
SHOWS_JS = """
const element = document.querySelector(arguments[0]);
const box = element.getBoundingClientRect();
return element.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
"""

# The side panel a wide window opens with, as local storage has it for each user of this browser.
REMEMBERED_SIDE_PANEL_JS = """
return Object.keys(localStorage)
    .filter((key) => key.startsWith("activity-store-current-side-bar-default-"))
    .map((key) => localStorage.getItem(key));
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

        # The panels that opened and closed here are not what a wide window remembers.
        assert "closed" not in self.execute_script(REMEMBERED_SIDE_PANEL_JS)

    @selenium_test
    def test_history_item_opened_again(self):
        self.dataset_populator.new_dataset(self.current_history_id(), content="1\t2\n", name="phone again", wait=True)
        self.home()
        history_panel = self.components.history_panel

        # The second round asks for the page that is already showing, which uncovers it all the same.
        for _ in range(2):
            history_panel.compact_toggle.wait_for_and_click()
            self.history_panel_wait_for_hid_ok(1)
            self.history_panel_item_component(hid=1).edit_button.wait_for_and_click()
            history_panel._.wait_for_absent_or_hidden()
            self.components.edit_dataset_attributes._.wait_for_visible()

    @selenium_test
    def test_invocation_list(self):
        self.workflow_populator.run_workflow(
            WORKFLOW_RENAME_ON_INPUT, history_id=self.current_history_id(), assert_ok=True, wait=True
        )
        self.get("workflows/invocations")
        invocations = self.components.invocations
        invocations.invocations_table.wait_for_visible()
        self._assert_center_panel_fills_screen()

        # Each invocation is a card. Of the column headers, those that sort or filter are left.
        self.wait_for_selector_absent_or_hidden("#invocations-grid thead th.g-table-actions-column")
        self.wait_for_selector_visible("#invocations-grid thead th.g-table-sortable")
        invocations.column_filter_toggle(key="workflow_id").wait_for_visible()

        # The search takes no room until it is asked for.
        search = "#invocations-grid [data-description='filter text input']"
        self.wait_for_selector_absent_or_hidden(search)
        self.wait_for_and_click_selector("#invocations-grid [data-description='toggle search']")
        self.wait_for_selector_visible(search)

    @selenium_test
    def test_history_search_behind_toggle(self):
        history_id = self.current_history_id()
        self.dataset_populator.new_dataset(history_id, content="1\n", name="phone apple", wait=True)
        self.dataset_populator.new_dataset(history_id, content="2\n", name="phone pear", wait=True)
        self.home()
        history_panel = self.components.history_panel
        history_panel.compact_toggle.wait_for_and_click()
        self.history_panel_wait_for_hid_ok(2)

        # The search takes no room until it is asked for.
        history_panel.search.wait_for_absent_or_hidden()
        history_panel.search_toggle.wait_for_and_click()
        history_panel.search.wait_for_and_send_keys("apple")
        self.history_panel_wait_for_hid_hidden(2)

        # Closing it gives the room back and keeps the query, which the toggle then marks.
        history_panel.search_toggle.wait_for_and_click()
        history_panel.search.wait_for_absent_or_hidden()
        assert history_panel.search_toggle.wait_for_visible().get_attribute("data-active") == "true"
        self.history_panel_wait_for_hid_hidden(2)

        # The query is still in the field, where it is cleared.
        history_panel.search_toggle.wait_for_and_click()
        assert history_panel.search.wait_for_value() == "apple"
        history_panel.search_reset.wait_for_and_click()
        self.history_panel_wait_for_hid_ok(2)
        history_panel.search_toggle.wait_for_and_click()
        assert history_panel.search_toggle.wait_for_visible().get_attribute("data-active") == "false"

    @selenium_test
    def test_side_panel_covers_workflow_list(self):
        self.get("workflows/list")
        # The search toggle is with the other controls of the list, which are a layer of their own.
        list_search_toggle = "#workflows-list-header .list-header [data-description='toggle search']"
        self.wait_for_selector_visible(list_search_toggle)
        assert self.execute_script(SHOWS_JS, list_search_toggle)

        # No layer of the center panel shows through a side panel.
        self.open_toolbox()
        assert not self.execute_script(SHOWS_JS, list_search_toggle)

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

    @selenium_test
    def test_workflow_editor(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(EDITOR_WORKFLOW, name="phone editor")
        self.get(f"workflows/edit?id={workflow_id}")
        editor = self.components.workflow_editor
        editor.canvas_body.wait_for_visible()
        editor.node._(label="first_cat").wait_for_visible()

        # The canvas has the screen: the attributes panel, which a wide screen opens with, is closed.
        self.wait_for_selector_absent_or_hidden(".workflow-editor .flex-panel")
        self._assert_center_panel_fills_screen()

        # A side panel covers the canvas and gives way to the step it inserts.
        self.workflow_editor_add_input()
        editor.inputs.activity_panel.wait_for_absent_or_hidden()
        editor.node._(label="Input Dataset").wait_for_visible()
        editor.node_inspector.wait_for_absent_or_hidden()

        # A tap on a step selects it. Its form opens from the bar of the selected step, over the
        # lower part of the canvas, and expands to cover all of it.
        self.wait_for_and_click_selector("[node-label='first_cat'] .node-title")
        self.wait_for_selector_visible("[data-description='workflow step action bar']")
        editor.node_inspector.wait_for_absent_or_hidden()
        self.wait_for_and_click_selector("[data-description='edit selected step']")
        editor.node_inspector.wait_for_visible()
        self.wait_for_selector_absent_or_hidden("[data-description='workflow step action bar']")
        covered_width, covered_height = self.execute_script(COVERS_CANVAS_JS, ".tool-inspector")
        assert covered_width == 1 and 0.4 < covered_height < 0.7, (covered_width, covered_height)
        self.wait_for_and_click_selector("[data-description='expand step form']")
        assert self.execute_script(COVERS_CANVAS_JS, ".tool-inspector") == [1, 1]
        self.wait_for_selector_visible("#workflow-save-button")

        # Closing the form leaves the step selected.
        editor.node_inspector_close.wait_for_and_click()
        editor.node_inspector.wait_for_absent_or_hidden()
        self.wait_for_selector_visible("[data-description='workflow step action bar']")
        self.wait_for_and_click_selector("[data-description='deselect step']")
        self.wait_for_selector_absent_or_hidden("[data-description='workflow step action bar']")

    @selenium_test
    def test_page_editor(self):
        page = self.dataset_populator.new_page(
            slug="phone-page", title="Phone page", content_format="markdown", content="# Results\n"
        )
        self.get(f"pages/editor?id={page['id']}")
        editor = self.components.pages.editor
        editor.markdown_editor.wait_for_visible()
        self._assert_center_panel_fills_screen()

        # The toolbox covers the text, so it starts out closed and closes once it has been used.
        self.wait_for_selector_absent_or_hidden(".flex-panel")
        self.wait_for_and_click_selector("[data-description='markdown insert button']")
        self.wait_for_selector_visible(".flex-panel .toolMenuContainer")
        self.wait_for_and_click_selector(".flex-panel .activity-panel-heading")
        self.wait_for_selector_absent_or_hidden(".flex-panel")
        editor.markdown_editor.wait_for_visible()

    def _assert_center_panel_fills_screen(self):
        widths = self.execute_script(WIDTHS_JS)
        # Without a viewport meta tag a phone lays the page out about 980px wide and shrinks it.
        assert widths["layout"] == MOBILE_WINDOW_WIDTH, widths
        assert widths["content"] <= widths["layout"], widths
        assert widths["center"] == widths["layout"], widths
