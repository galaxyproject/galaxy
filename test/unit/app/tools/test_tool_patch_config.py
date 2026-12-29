import logging
import os
from pathlib import Path
from typing import (
    cast,
    Optional,
)

import pytest

from galaxy.config import GalaxyAppConfiguration
from galaxy.tool_util.patches import CollectionError
from galaxy.tool_util.patches.database import BUILTIN_COLLECTION_DIR
from galaxy.tool_util.unittest_utils.tool_patches import write_collection
from galaxy.tools.patches import tool_patch_database_from_config


class _Config:
    """The options tool_patch_database_from_config reads; a class so its cache can key it weakly."""

    def __init__(self, config_dir: Path, paths: list[str]) -> None:
        self.config_dir = str(config_dir)
        self.tool_patch_paths = paths
        self.tool_patch_reproducibility = "ordinary_inputs"
        self.tool_patch_dependency_changes = True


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


def test_a_listed_collection_galaxy_cant_read_is_an_error(tmp_path: Path) -> None:
    # Galaxy's app doesn't catch it, so Galaxy doesn't start
    config = config_for(tmp_path, ["builtin", "tool-patches"])
    for _ in range(2):
        with pytest.raises(CollectionError, match="can't read collection .*/tool-patches: "):
            tool_patch_database_from_config(config)


@pytest.mark.parametrize("enabled", [None, True, False])
def test_the_dependency_changes_option_sets_the_policy(tmp_path: Path, enabled: Optional[bool]) -> None:
    root = write_collection(tmp_path / "tool-patches", {}, name="site")
    options = {} if enabled is None else {"tool_patch_dependency_changes": enabled}
    config = GalaxyAppConfiguration(override_tempdir=False, tool_patch_paths=[str(root)], **options)

    db = tool_patch_database_from_config(config)

    assert db is not None
    # the schema's default applies dependency changes
    assert db.policy.dependency_changes is (enabled is not False)


def test_the_old_requirement_changes_option_is_ignored(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    # Galaxy reads no option outside its schema: it sets no attribute for it and logs nothing about it
    root = write_collection(tmp_path / "tool-patches", {}, name="site")
    with caplog.at_level(logging.DEBUG):
        config = GalaxyAppConfiguration(
            override_tempdir=False, tool_patch_paths=[str(root)], tool_patch_requirement_changes=False
        )

    assert not any("tool_patch_requirement_changes" in r.getMessage() for r in caplog.records)
    assert "tool_patch_requirement_changes" not in config.schema.app_schema
    assert not hasattr(config, "tool_patch_requirement_changes")
    db = tool_patch_database_from_config(config)
    assert db is not None and db.policy.dependency_changes is True
