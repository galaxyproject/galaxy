"""Patch keys; each key segment is a path segment of the collection, stored verbatim."""

from typing import (
    Optional,
    Tuple,
)

from galaxy.tool_util.parser.interface import ToolSource

LOCAL = "_local"
# Holding area in a collection for tools with no Tool Shed release; Galaxy never reads it.
LOST_AND_FOUND = "_lost_and_found"
PatchKey = Tuple[str, ...]


def is_valid_segment(name: str) -> bool:
    """A directory or file name that can be a key segment: non-empty and not hidden (so never ``.`` or ``..``)."""
    return bool(name) and not name.startswith(".")


def is_shed_key(key: PatchKey) -> bool:
    return key[0] != LOCAL


def key_string(key: PatchKey) -> str:
    return "/".join(key)


def key_from_ids(guid: Optional[str], tool_id: Optional[str], version: Optional[str]) -> Optional[PatchKey]:
    """``(owner, repo, tool_id, version)`` from a shed guid, else ``(_local, tool_id, version)``."""
    if guid and "/repos/" in guid:
        parts = guid.split("/repos/", 1)[1].split("/")
        if len(parts) != 4 or not all(parts):
            return None
        return tuple(parts)
    if not tool_id or not version:
        return None
    return (LOCAL, tool_id, version)


def patch_key(tool_source: ToolSource, guid: Optional[str] = None) -> Optional[PatchKey]:
    """Key for a tool source; the XML id and version are read only for non-shed tools."""
    if guid and "/repos/" in guid:
        return key_from_ids(guid, None, None)
    return key_from_ids(None, tool_source.parse_id(), tool_source.parse_version())
