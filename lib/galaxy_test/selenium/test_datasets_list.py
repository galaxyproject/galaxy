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
