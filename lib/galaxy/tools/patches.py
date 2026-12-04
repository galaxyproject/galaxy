"""Galaxy-side wiring of :mod:`galaxy.tool_util.patches`: config to database, and tool patch helpers."""

import os
import threading
import weakref
from typing import (
    cast,
    Optional,
    TYPE_CHECKING,
)

from galaxy.tool_util.parser.interface import ToolSource
from galaxy.tool_util.patches import (
    BUILTIN,
    load_tool_patch_database,
    ToolPatchDatabase,
)
from galaxy.tool_util.patches.model import ReproducibilityLevel
from galaxy.util.path import StrPath
from galaxy.version import VERSION_MAJOR

if TYPE_CHECKING:
    from galaxy.config import GalaxyAppConfiguration

# (paths, reproducibility, requirement_changes)
_Settings = tuple[tuple[str, ...], ReproducibilityLevel, bool]

# Keyed by config object, then settings; weak so configs stay picklable and collectable.
_databases: "weakref.WeakKeyDictionary[GalaxyAppConfiguration, dict[_Settings, ToolPatchDatabase]]" = (
    weakref.WeakKeyDictionary()
)
_databases_lock = threading.Lock()


def tool_patch_database_from_config(config: "GalaxyAppConfiguration") -> Optional[ToolPatchDatabase]:
    """The configured patch database, or None when ``tool_patch_paths`` is empty.

    Loaded once per config object and settings, so collection changes need a restart. Relative collection
    directories resolve against ``config_dir``, like Galaxy's other config files.
    """
    paths = tuple(p if p == BUILTIN else os.path.join(config.config_dir, p) for p in config.tool_patch_paths or ())
    if not paths:
        return None
    reproducibility = cast(ReproducibilityLevel, config.tool_patch_reproducibility)
    requirement_changes = bool(config.tool_patch_requirement_changes)
    settings: _Settings = (paths, reproducibility, requirement_changes)
    with _databases_lock:
        databases = _databases.setdefault(config, {})
        if settings not in databases:
            databases[settings] = load_tool_patch_database(
                list(paths),
                reproducibility=reproducibility,
                requirement_changes=requirement_changes,
                galaxy_series=VERSION_MAJOR,
            )
        return databases[settings]


def apply_tool_patches(
    db: Optional[ToolPatchDatabase], tool_source: ToolSource, guid: Optional[str], config_file: Optional[StrPath]
) -> ToolSource:
    """Patch a freshly parsed tool source; returns ``tool_source`` itself without a database."""
    if db is None:
        return tool_source
    return db.apply_patches(tool_source, guid=guid, tool_path=os.fspath(config_file) if config_file else None)
