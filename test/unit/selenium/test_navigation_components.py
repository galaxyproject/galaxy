"""Check the public structure ``galaxy.navigation`` components expose for browsing the tree."""

import pytest

from galaxy.navigation.components import (
    Component,
    ComponentBy,
    LocatorT,
    Target,
)
from galaxy.navigation.data import load_root_component


def test_sub_components_holds_child_components_only():
    root = load_root_component()
    assert "workflow_extract" in root.sub_components
    assert root.sub_components.tool_panel is root.tool_panel
    assert "tool_link" in root.tool_panel.selectors
    assert "tool_link" not in root.tool_panel.sub_components


TREE = Component.from_dict(
    "root",
    {
        "history_panel": {
            "selectors": {"_": "#history", "search": "#history input.search"},
            "labels": {"new": "Create new history"},
            "text": {"empty": "This history is empty"},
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
        ("history_panel.item(hid=3).title", '#history [data-hid="3"] .title'),
    ],
)
def test_resolve_component_returns_the_target_for_a_path(path, selector):
    target = TREE.resolve_component(path)
    assert isinstance(target, Target)
    assert target.component_locator == LocatorT(ComponentBy.CSS_SELECTOR, selector)


def test_resolve_component_reaches_labels_and_text():
    assert TREE.resolve_component("history_panel.new").component_locator == LocatorT(
        ComponentBy.LABEL, "Create new history"
    )
    assert TREE.resolve_component_locator("history_panel.empty") == LocatorT(ComponentBy.TEXT, "This history is empty")
    with pytest.raises(KeyError):
        TREE.resolve_component("history_panel.new.title")


def test_resolve_component_without_path_is_the_base_selector():
    assert TREE.history_panel.resolve_component() is TREE.history_panel._
    item = TREE.history_panel.item(hid=3)
    assert item.resolve_component() is item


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
