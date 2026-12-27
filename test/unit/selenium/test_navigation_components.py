"""Check the public structure ``galaxy.navigation`` components expose for browsing the tree."""

import pytest

from galaxy.navigation.components import (
    Component,
    ComponentBy,
    LocatorT,
)

TREE = Component.from_dict(
    "root",
    {
        "history_panel": {
            "selectors": {"_": "#history", "search": "#history input.search"},
            "item": {
                "selectors": {
                    "_": '#history [data-hid="${hid}"]',
                    "title": "${_} .title",
                },
            },
        },
    },
)


@pytest.mark.parametrize(
    "path,selector",
    [
        ("history_panel", "#history"),
        ("history_panel.search", "#history input.search"),
        ("history_panel.item(hid=3)", '#history [data-hid="3"]'),
        ("history_panel.item(hid=3).title", '#history [data-hid="3"] .title'),
    ],
)
def test_resolve_component_locator_follows_tour_paths(path, selector):
    assert TREE.resolve_component_locator(path) == LocatorT(ComponentBy.CSS_SELECTOR, selector)


def test_resolve_component_locator_without_path_is_the_base_selector():
    assert TREE.history_panel.resolve_component_locator().locator == "#history"
    assert TREE.history_panel.item(hid=3).resolve_component_locator().locator == '#history [data-hid="3"]'
