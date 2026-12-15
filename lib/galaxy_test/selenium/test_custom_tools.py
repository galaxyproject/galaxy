"""Selenium tests for custom tool creation and management."""

import platform

from galaxy.selenium.keys import Key
from .framework import (
    retry_assertion_during_transitions,
    selenium_test,
    SeleniumTestCase,
)
from .upload_activity_helpers import UsesUploadActivity


class TestCustomTools(SeleniumTestCase, UsesUploadActivity):
    ensure_registered = True

    def assert_baseline_accessibility(self):
        """Skip accessibility checks for custom tools tests due to Monaco editor issues."""
        pass

    @selenium_test
    def test_create_custom_tool(self):
        """Test creating a new custom tool through the UI."""
        with self.dataset_populator.user_tool_execute_permissions():
            tool_uuid = self.create_new_custom_tool()
            assert tool_uuid, "Tool UUID should be returned after saving."
            self.components.custom_tools.tool_link(tool_uuid=tool_uuid).wait_for_clickable()

    @selenium_test
    def test_run_custom_tool(self):
        test_path = self.get_filename("1.fasta")
        self.upload_context("local-file").stage_local_file(test_path).start()
        self.history_panel_wait_for_hid_ok(1)
        with self.dataset_populator.user_tool_execute_permissions():
            tool_uuid = self.create_new_custom_tool()
            assert tool_uuid, "Tool UUID should be returned after saving."
            self.components.custom_tools.tool_link(tool_uuid=tool_uuid).wait_for_and_click()
            self.sleep_for(self.wait_types.UX_RENDER)
            self.components.tool_form.execute.wait_for_and_click()
            self.history_panel_wait_for_hid_ok(2)
            self.hda_click_primary_action_button(2, "rerun")
            self.components.tool_form.execute.wait_for_and_click()
            self.history_panel_wait_for_hid_ok(3)

    @selenium_test
    def test_authoring_documentation_interactions(self):
        if self.backend_type == "playwright":
            self.page.set_viewport_size({"width": 1600, "height": 1000})
        else:
            self.driver.set_window_size(1600, 1000)
        with self.dataset_populator.user_tool_execute_permissions():
            self.home()
            self.open_tool_editor()
            custom_tools = self.components.custom_tools

            editor_source = custom_tools.editor_content.wait_for_text().replace("\N{NO-BREAK SPACE}", " ")
            assert "class: GalaxyUserTool" in editor_source
            assert "name: Remove Comment Lines" in editor_source
            assert "from_work_dir: output.txt" in editor_source

            with self.accept_alert():
                custom_tools.clear_button.wait_for_and_click()
            self.sleep_for(self.wait_types.UX_RENDER)
            cleared_source = custom_tools.editor_content.wait_for_text().replace("\N{NO-BREAK SPACE}", " ")
            assert "class: GalaxyUserTool" in cleared_source
            assert 'version: "0.1.0"' in cleared_source
            assert "inputs: []" in cleared_source
            assert "outputs: []" in cleared_source
            assert "Remove Comment Lines" not in cleared_source

            documentation_button = custom_tools.documentation_button.wait_for_visible()
            assert documentation_button.get_attribute("aria-expanded") == "false"
            custom_tools.documentation_button.wait_for_and_click()

            custom_tools.documentation_panel.wait_for_visible()
            custom_tools.documentation_content.wait_for_visible()
            custom_tools.editor_pane.wait_for_visible()
            assert documentation_button.get_attribute("aria-expanded") == "true"
            self.screenshot("custom_tool_documentation_split")

            custom_tools.documentation_expand_button.wait_for_and_click()
            custom_tools.editor_pane.wait_for_absent_or_hidden()
            custom_tools.documentation_content.wait_for_visible()

            custom_tools.help_section_toggle(section_id="quick-start").wait_for_and_click()
            custom_tools.example(section_id="quick-start").wait_for_visible()
            assert custom_tools.example_label(section_id="quick-start").wait_for_text() == "Example"

            with self.capture_clipboard() as clipboard:
                custom_tools.example_copy_button(section_id="quick-start").wait_for_and_click()
                assert clipboard.wait_for_text().startswith("class: GalaxyUserTool")
            self.screenshot("custom_tool_documentation_example")

            custom_tools.help_section_toggle(section_id="tool-format").wait_for_and_click()
            custom_tools.help_section_link(section_id="tool-format", target_id="outputs").wait_for_and_click()
            custom_tools.help_section(section_id="outputs").wait_for_visible()
            assert (
                custom_tools.help_section_toggle(section_id="outputs").wait_for_visible().get_attribute("aria-expanded")
                == "true"
            )

            custom_tools.documentation_expand_button.wait_for_and_click()
            custom_tools.editor_pane.wait_for_visible()
            custom_tools.documentation_button.wait_for_and_click()
            custom_tools.documentation_panel.wait_for_absent_or_hidden()
            custom_tools.editor_pane.wait_for_visible()

    @selenium_test
    def test_editor_marks_problem_only_the_server_finds(self):
        """An unterminated expression is marked once typing pauses, and the mark goes when it is closed."""
        with self.dataset_populator.user_tool_execute_permissions():
            self.home()
            self.open_tool_editor()
            custom_tools = self.components.custom_tools

            # The tool the editor opens with is edited where it stands. Typing a whole tool into the
            # editor loses characters now and then.
            editor_source = custom_tools.editor_content.wait_for_text().replace("\N{NO-BREAK SPACE}", " ")
            assert "$(inputs.input_file.path)" in editor_source
            self.select_in_editor(".path)")
            self.press(Key.ARROW_RIGHT)
            self.press(Key.BACKSPACE)
            self.assert_marker_hover_contains("Unterminated expression")
            self.screenshot("custom_tool_editor_marker")

            self.send_keys_to_page(")")
            custom_tools.editor_error_marker.wait_for_absent()

    def select_in_editor(self, text: str):
        """Select the first place the text occurs, using the editor's own find."""
        self.sleep_for(self.wait_types.UX_RENDER)  # Allow editor to initialize
        self.components.custom_tools.editor.wait_for_and_click()
        find = Key.META if platform.system() == "Darwin" else Key.CONTROL
        self.press("f", modifiers=[find])
        self.send_keys_to_page(text)
        self.press(Key.ESCAPE)

    @retry_assertion_during_transitions
    def assert_marker_hover_contains(self, expected: str):
        # The hover is drawn again once the editor's own hover text arrives, so the first one found can go stale.
        custom_tools = self.components.custom_tools
        self.hover(custom_tools.editor_error_marker.wait_for_visible())
        message = custom_tools.editor_marker_message.wait_for_text()
        assert expected in message, message

    def create_new_custom_tool(self) -> str:
        self.home()
        self.open_tool_editor()
        self.paste_tool()
        return self.save_tool()

    def open_tool_editor(self):
        # Navigate via Custom Tools activity panel
        self.components.custom_tools.activity.wait_for_and_click()
        # Use the component selector for the create button
        self.components.custom_tools.create_button.wait_for_and_click()
        # Wait for the Tool Editor heading to appear
        self.wait_for_selector_visible("h1")
        self.wait_for_selector_visible(".monaco-editor")

    def save_tool(self) -> str:
        self.components.custom_tools.save_button.wait_for_and_click()

        # The editor rewrites its route to carry the new tool's UUID once the save
        # round-trip lands, and that URL is the test's only handle on the id.
        def saved_tool_uuid(driver=None):
            _, _, uuid = self.current_url.partition("/tools/editor/")
            return uuid or None

        return self._wait_on_custom(
            saved_tool_uuid,
            "custom tool editor URL to carry the saved tool UUID",
            wait_type=self.wait_types.DATABASE_OPERATION,
        )

    def paste_tool(self):
        # Define a simple custom tool YAML
        tool_yaml_one = """class: GalaxyUserTool
id: test_cat_tool
name: Test Cat Tool
version: "0.1"
description: Concatenate test files
container: busybox
shell_command: |
  cat $(inputs.datasets.map((input) => input.path).join(' ')) > output.txt

"""

        tool_yaml_two = """
inputs:
- name: datasets
  multiple: true
type: data

"""
        tool_yaml_three = """
outputs:
- name: output1
  type: data
format_source: datasets
from_work_dir: output.txt
"""
        # Try finding Monaco editor and replace skeleton content
        self.sleep_for(self.wait_types.UX_RENDER)  # Allow editor to initialize
        # Use the stable .monaco-editor container, not .view-line which gets re-rendered
        editor_container = self.wait_for_selector_visible(".monaco-editor")

        # Focus the editor by clicking on the stable container
        editor_container.click()
        self.sleep_for(self.wait_types.UX_RENDER)  # Allow editor to focus

        select_all = Key.META if platform.system() == "Darwin" else Key.CONTROL

        self.press("a", modifiers=[select_all])
        self.press(Key.DELETE)

        # yaml is split in funky was to accomodate guided yaml text input in monaco
        self.send_keys_to_page(tool_yaml_one)
        self.press(Key.BACKSPACE)
        self.send_keys_to_page(tool_yaml_two)
        self.press(Key.BACKSPACE)
        self.send_keys_to_page(tool_yaml_three)
