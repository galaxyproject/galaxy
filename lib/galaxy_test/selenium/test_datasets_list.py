from .framework import (
    retry_assertion_during_transitions,
    selenium_test,
    SeleniumTestCase,
)


class TestDatasetsList(SeleniumTestCase):
    def setup_with_driver(self):
        super().setup_with_driver()
        # A fresh user per test, so the list holds only that test's datasets.
        self.register()

    @retry_assertion_during_transitions
    def _assert_rows(self, expected: list[dict[str, str]]):
        """Assert the Datasets list shows ``expected``, retrying while the table reloads."""
        assert self.datasets_list_rows() == expected

    @retry_assertion_during_transitions
    def _assert_row_names(self, expected: list[str]):
        """Like ``_assert_rows``, by name alone."""
        assert [row["name"] for row in self.datasets_list_rows()] == expected

    @selenium_test
    def test_datasets_list_spans_histories(self):
        for name in ("first", "second"):
            history_id = self.dataset_populator.new_history(name=f"{name} history")
            self.dataset_populator.new_dataset(history_id, content=f"{name}\n", name=f"{name}.txt", wait=True)

        self.navigate_to_datasets_list()

        second = {"name": "second.txt", "history": "second history", "extension": "txt"}
        first = {"name": "first.txt", "history": "first history", "extension": "txt"}
        # newest first
        self._assert_rows([second, first])
        self.screenshot("datasets_list")

        # "first.txt" is only in the dataset's name; "first" is in its history's name too
        self.datasets_list_search("first.txt")
        # The search is debounced and rebuilds the table, so let the second row go before reading.
        self.components.datasets.cell(field="name", index=1).wait_for_absent()
        self._assert_rows([first])

        self.datasets_list_search("matches nothing")
        self.components.datasets.no_match.wait_for_visible()
        self.components.datasets.table.wait_for_absent_or_hidden()

    @selenium_test
    def test_datasets_list_delete_selected(self):
        history_id = self.dataset_populator.new_history(name="delete history")
        kept, doomed = (
            self.dataset_populator.new_dataset(history_id, content=f"{name}\n", name=f"{name}.txt", wait=True)
            for name in ("kept", "doomed")
        )

        self.navigate_to_datasets_list()
        datasets = self.components.datasets
        # newest first
        self._assert_row_names(["doomed.txt", "kept.txt"])

        self.datasets_list_select_row(0)
        self.screenshot("datasets_list_row_selected")
        self.datasets_list_delete_selected()

        datasets.cell(field="name", index=1).wait_for_absent()
        self._assert_row_names(["kept.txt"])
        # Nothing is left selected, so the bulk actions go away.
        datasets.bulk_delete_button.wait_for_absent_or_hidden()
        datasets.loading_overlay.wait_for_absent()
        self.screenshot("datasets_list_row_deleted")

        def is_deleted(dataset):
            return self.dataset_populator.get_history_dataset_details(history_id, dataset_id=dataset["id"])["deleted"]

        assert is_deleted(doomed)
        assert not is_deleted(kept)

    @selenium_test
    def test_datasets_list_copy_selected(self):
        target_history_id = self.dataset_populator.new_history(name="target history")
        source_history_id = self.dataset_populator.new_history(name="source history")
        for name in ("copied", "left"):
            self.dataset_populator.new_dataset(source_history_id, content=f"{name}\n", name=f"{name}.txt", wait=True)

        self.navigate_to_datasets_list()
        original = {"name": "copied.txt", "history": "source history", "extension": "txt"}
        left = {**original, "name": "left.txt"}
        # newest first
        self._assert_rows([left, original])

        self.datasets_list_select_row(1)
        self.datasets_list_copy_selected_to(target_history_id)

        # The list reloads with the copy, newest first.
        self.components.datasets.cell(field="name", index=2).wait_for_visible()
        self._assert_rows([{**original, "history": "target history"}, left, original])
        # nothing is selected any more
        self.components.datasets.bulk_copy_button.wait_for_absent_or_hidden()
        self.components.datasets.loading_overlay.wait_for_absent()
        self.screenshot("datasets_list_copied")

        copies = self.dataset_populator.get_history_contents(target_history_id)
        assert [(copy["name"], copy["deleted"]) for copy in copies] == [("copied.txt", False)]
        assert self.dataset_populator.get_history_dataset_content(target_history_id, hid=1) == "copied\n"
        source = self.dataset_populator.get_history_contents(source_history_id)
        assert sorted((dataset["name"], dataset["deleted"]) for dataset in source) == [
            ("copied.txt", False),
            ("left.txt", False),
        ]

    @selenium_test
    def test_datasets_list_history_link(self):
        history_id = self.dataset_populator.new_history(name="linked history")
        for name in ("linked", "sibling"):
            self.dataset_populator.new_dataset(history_id, content=f"{name}\n", name=f"{name}.txt", wait=True)
        # Creating a history over the API leaves the user's first one current.
        assert self.current_history_id() != history_id

        self.navigate_to_datasets_list()
        # newest first
        self._assert_row_names(["sibling.txt", "linked.txt"])

        self.datasets_list_click_history(1)

        self.wait_for_current_history_id(history_id)
        # The panel shows the row's dataset alone, by a filter on its hid.
        self.history_panel_wait_for_hid_ok(1)
        self.history_panel_wait_for_hid_hidden(2)
        # The filter is in the search box, where the user can clear it.
        assert self.components.history_panel.search.wait_for_value() == "hid:1"
        assert self.history_panel_name() == "linked history"
        self.screenshot("datasets_list_history_link")
