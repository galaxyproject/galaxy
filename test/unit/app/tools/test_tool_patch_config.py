import os
from pathlib import Path
from typing import (
    cast,
    Optional,
)

import pytest

from galaxy.config import GalaxyAppConfiguration
from galaxy.tool_util.patches.database import BUILTIN_COLLECTION_DIR
from galaxy.tool_util.unittest_utils.tool_patches import write_collection
from galaxy.tools.patches import tool_patch_database_from_config


class _Config:
    """The options tool_patch_database_from_config reads; a class so its cache can key it weakly."""

    def __init__(self, config_dir: Path, paths: list[str]) -> None:
        self.config_dir = str(config_dir)
        self.tool_patch_paths = paths
        self.tool_patch_reproducibility = "ordinary_inputs"
        self.tool_patch_requirement_changes = True


def config_for(config_dir: Path, paths: list[str]) -> GalaxyAppConfiguration:
    return cast(GalaxyAppConfiguration, _Config(config_dir, paths))


def test_relative_tool_patch_paths_resolve_against_config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_dir = tmp_path / "config"
    write_collection(config_dir / "tool-patches", {}, name="site")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    db = tool_patch_database_from_config(config_for(config_dir, ["tool-patches", "builtin"]))

    assert db is not None
    assert [c.root for c in db.collections] == [
        str((config_dir / "tool-patches").resolve()),
        os.path.realpath(BUILTIN_COLLECTION_DIR),
    ]


def test_the_database_cache_keys_by_resolved_paths(tmp_path: Path) -> None:
    for name in ("first", "second"):
        write_collection(tmp_path / name / "tool-patches", {}, name=name)
    raw = _Config(tmp_path / "first", ["tool-patches"])
    config = cast(GalaxyAppConfiguration, raw)

    db = tool_patch_database_from_config(config)
    assert db is not None and [c.name for c in db.collections] == ["first"]
    assert tool_patch_database_from_config(config) is db

    raw.config_dir = str(tmp_path / "second")
    moved = tool_patch_database_from_config(config)
    assert moved is not None and [c.name for c in moved.collections] == ["second"]


@pytest.mark.parametrize("enabled", [None, True, False])
def test_the_requirement_changes_option_sets_the_policy(tmp_path: Path, enabled: Optional[bool]) -> None:
    root = write_collection(tmp_path / "tool-patches", {}, name="site")
    options = {} if enabled is None else {"tool_patch_requirement_changes": enabled}
    config = GalaxyAppConfiguration(override_tempdir=False, tool_patch_paths=[str(root)], **options)

    db = tool_patch_database_from_config(config)

    assert db is not None
    # the schema's default applies requirement changes
    assert db.policy.requirement_changes is (enabled is not False)
