"""A patch collection directory: path-keyed index, lazy parsing, digests and codes."""

import hashlib
import logging
import os
import re
import stat
import threading
from collections.abc import Hashable
from dataclasses import (
    dataclass,
    replace,
)
from typing import (
    Any,
    Dict,
    List,
    Optional,
    Set,
)

import yaml
from pydantic import (
    ConfigDict,
    StrictInt,
    StrictStr,
    ValidationError,
)

from .keys import (
    is_shed_key,
    is_valid_segment,
    LOCAL,
    LOST_AND_FOUND,
    PatchKey,
)
from .model import (
    CodeEntry,
    CodesFile,
    COMPAT,
    FormatModel,
    is_sha256,
    PatchCheck,
    PatchFile,
    PYTHON2TO3,
    ScriptGuard,
    standalone_checks,
)

log = logging.getLogger(__name__)

FORMAT_VERSION = 1
PATCH_SUFFIX = ".yml"
# a reserved name next to version files: a collection keeps its per-version exclusions there, not a patch
EXCLUSIONS_SUFFIX = ".exclusions.yml"
SCRIPT_GUARD_FIELD = b"script_sha256"
REFUSED_LOCAL_PREFIXES = ("CONVERTER_", "__")
# the kind line of a file whose changes are all of that kind
_NON_SECURITY_KIND = re.compile(rb"^kind: *(compat|python2to3) *\r?$", re.MULTILINE)
_OVERRIDE_NAME = re.compile(r"^@([0-9a-f]{12}|[0-9a-f]{40})\.yml$")
# collection.yml keys Galaxy knows but doesn't read: the collection's own digest (Galaxy computes its own)
_UNREAD_COLLECTION_KEYS = frozenset({"digest"})


class CollectionError(Exception):
    """The collection can't be used at all."""


class CollectionMetadata(FormatModel):
    model_config = ConfigDict(extra="ignore")

    name: StrictStr
    version: str = ""
    format_version: StrictInt


@dataclass(frozen=True)
class LoadedPatch:
    patch: PatchFile
    path: str
    sha256: str


@dataclass(frozen=True)
class UnloadedPatch:
    """A patch file that was read but fails to load: what Galaxy still reads from it."""

    sha256: str
    # its checks, when they validate on their own and the file's kind and ops allow checks
    checks: Optional[List[PatchCheck]]
    # the content an override is for, from the file's advisory
    expanded_sha256: Optional[str]
    # whether the file may hold a security change: unless it says it is another kind, Galaxy can't rule it out
    may_be_security: bool

    @classmethod
    def read(cls, data: Any, sha256: str) -> "UnloadedPatch":
        """What ``data`` (a file's parsed YAML, None when it doesn't parse) still tells."""
        advisory = data.get("advisory") if isinstance(data, dict) else None
        expanded_sha256 = advisory.get("expanded_sha256") if isinstance(advisory, dict) else None
        return cls(
            sha256=sha256,
            checks=standalone_checks(data),
            # a malformed one doesn't say which content the override is for
            expanded_sha256=expanded_sha256 if is_sha256(expanded_sha256) else None,
            may_be_security=_may_be_security(data),
        )


def _may_be_security(data: Any) -> bool:
    """Whether a file that fails to load may hold a security change: it names one, or a part doesn't name its kind."""
    if not isinstance(data, dict):
        return True
    ops = data.get("ops")
    parts = list(ops) if isinstance(ops, list) else [] if ops is None else [ops]
    if data.get("advisory") is not None:
        parts.append(data["advisory"])
    kinds = [part.get("kind") if isinstance(part, dict) else None for part in parts]
    if data.get("kind") != "mixed":
        # the file's kind is the kind of every part that doesn't name its own
        kinds = [data.get("kind"), *(kind for kind in kinds if kind is not None)]
    return not kinds or any(kind not in (COMPAT, PYTHON2TO3) for kind in kinds)


class _UniqueKeyLoader(yaml.SafeLoader):
    """Safe loader that rejects duplicate mapping keys, which plain YAML silently collapses."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> Dict[Any, Any]:
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                # left to the base loader, which refuses it with its own "found unhashable key" error
                continue
            if key in seen:
                raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def parse_patch_yaml(data: bytes) -> Any:
    try:
        return yaml.load(data, Loader=_UniqueKeyLoader)
    except yaml.YAMLError:
        raise
    except Exception as e:
        # an explicit tag on a value it doesn't fit, such as !!bool maybe, raises a KeyError and the like
        raise yaml.YAMLError(f"{type(e).__name__}: {e}") from e


def _read_yaml(path: str) -> Any:
    with open(path, "rb") as f:
        return parse_patch_yaml(f.read())


def _file_sha256(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


class PatchCollection:
    """Patch files under ``<root>/patches``, indexed by key without parsing them."""

    def __init__(self, root: str) -> None:
        self.root = os.path.realpath(root)
        if not os.path.isdir(self.root):
            raise CollectionError(f"{root} is not a directory")
        try:
            raw = _read_yaml(os.path.join(self.root, "collection.yml"))
        except (OSError, yaml.YAMLError) as e:
            raise CollectionError(f"can't read collection.yml: {e}")
        found = raw.get("format_version") if isinstance(raw, dict) else None
        # a null goes on to the model, which reports it like any other null on a required key
        null = isinstance(raw, dict) and "format_version" in raw and found is None
        if found != FORMAT_VERSION and not null:
            raise CollectionError(f"unsupported format_version {found!r} (this Galaxy reads {FORMAT_VERSION})")
        # a version is shown as written, any YAML scalar as its text; null fails like any other null
        version = raw.get("version", "")
        try:
            metadata = CollectionMetadata.model_validate(
                {**raw, "version": version if version is None else str(version)}
            )
        except ValidationError as e:
            raise CollectionError(f"invalid collection.yml: {e}")
        self.name = metadata.name
        self.version = metadata.version
        self._warn_ignored(
            "collection.yml",
            [str(k) for k in raw if k not in CollectionMetadata.model_fields and k not in _UNREAD_COLLECTION_KEYS],
        )
        self._codes = self._load_codes()
        # Advisory levels and messages depend on codes.yml, so digests fold it in.
        self.codes_sha256 = _file_sha256(os.path.join(self.root, "codes.yml")) or ""
        self._files: Dict[PatchKey, str] = {}
        self._overrides: Dict[PatchKey, Dict[str, str]] = {}
        self._resolved: Dict[str, str] = {}
        # files indexed under their key but never read, since they don't resolve to a regular file in the collection
        self._refused: Set[str] = set()
        self._lock = threading.Lock()
        self._sha256: Dict[str, Optional[str]] = {}
        self._names_script_guard: Dict[str, bool] = {}
        # whether each file may have held a security change when it was hashed
        self._was_security: Dict[str, bool] = {}
        self._loaded: Dict[str, Optional[LoadedPatch]] = {}
        self._unloaded: Dict[str, UnloadedPatch] = {}
        self._digest: Optional[str] = None
        self._walk()

    def __repr__(self) -> str:
        return f"PatchCollection({self.name!r}, {self.version!r}, {self.root!r})"

    def _load_codes(self) -> Optional[Dict[str, CodeEntry]]:
        path = os.path.join(self.root, "codes.yml")
        if not os.path.exists(path):
            return None
        try:
            codes = CodesFile.model_validate(_read_yaml(path))
        except (OSError, yaml.YAMLError, ValidationError) as e:
            # codes.yml only gives advisories their level and message, so the patches still load without it
            log.error("tool patches: %s: codes.yml is unusable, read without it: %s", self.name, e)
            return None
        if codes.dropped:
            log.error(
                "tool patches: %s: codes.yml has invalid entries, left out: %s", self.name, ", ".join(codes.dropped)
            )
        self._warn_ignored("codes.yml", codes.ignored)
        return codes.codes

    def _warn_ignored(self, rel: str, ignored: List[str]) -> None:
        """One warning per file naming what it holds that this Galaxy doesn't know or can't read, so leaves out."""
        if ignored:
            log.warning(
                "tool patches: %s: %s has what this Galaxy doesn't know, ignored: %s",
                self.name,
                rel,
                ", ".join(ignored),
            )

    # --- walk ---

    def _refuse(self, path: str, reason: str) -> None:
        log.error("tool patches: %s: refusing %s: %s", self.name, os.path.relpath(path, self.root), reason)

    def _segment(self, entry: "os.DirEntry[str]", name: Optional[str] = None) -> Optional[str]:
        """The key segment a directory or file name stands for: the name itself, as stored."""
        segment = entry.name if name is None else name
        if not is_valid_segment(segment):
            self._refuse(entry.path, f"{segment!r} is not a key segment")
            return None
        return segment

    def _dirs(self, path: str) -> List["os.DirEntry[str]"]:
        out = []
        with os.scandir(path) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.is_dir(follow_symlinks=False):
                    out.append(entry)
                elif entry.is_symlink() and entry.is_dir():
                    self._refuse(entry.path, "directory symlinks are not followed")
                elif entry.name.endswith(PATCH_SUFFIX):
                    self._refuse(entry.path, "patch file at the wrong depth")
        return out

    def _files_in(self, path: str) -> List["os.DirEntry[str]"]:
        with os.scandir(path) as entries:
            return sorted(entries, key=lambda e: e.name)

    def _register(self, entry: "os.DirEntry[str]") -> str:
        """Relative path of a patch file. One whose resolved target isn't a regular file inside the root is never read,
        but stays indexed, so its tool isn't taken for one without a patch file."""
        rel = os.path.relpath(entry.path, self.root).replace(os.sep, "/")
        self._resolved[rel] = resolved = os.path.realpath(entry.path)
        problem = None
        if os.path.commonpath([resolved, self.root]) != self.root:
            problem = "it resolves outside the collection"
        else:
            try:
                if not stat.S_ISREG(os.stat(resolved).st_mode):
                    problem = "it is not a regular file"
            except OSError as e:
                problem = str(e)
        if problem is not None:
            self._refuse(entry.path, problem)
            self._refused.add(rel)
        return rel

    def _add_version_file(self, prefix: PatchKey, entry: "os.DirEntry[str]") -> None:
        if not entry.name.endswith(PATCH_SUFFIX) or entry.name.endswith(EXCLUSIONS_SUFFIX):
            log.debug("tool patches: ignoring %s", entry.path)
            return
        version = self._segment(entry, entry.name[: -len(PATCH_SUFFIX)])
        if version is not None:
            self._files[(*prefix, version)] = self._register(entry)

    def _add_overrides(self, key: PatchKey, directory: "os.DirEntry[str]") -> None:
        for entry in self._files_in(directory.path):
            match = _OVERRIDE_NAME.match(entry.name)
            if not match:
                if entry.name.endswith(PATCH_SUFFIX) or entry.is_dir(follow_symlinks=False):
                    self._refuse(entry.path, "override names are @<12 or 40 hex digits>.yml")
                continue
            self._overrides.setdefault(key, {})[match.group(1)] = self._register(entry)

    def _walk(self) -> None:
        patches = os.path.join(self.root, "patches")
        try:
            is_dir = stat.S_ISDIR(os.stat(patches).st_mode)
        except FileNotFoundError:
            if os.path.islink(patches):
                raise CollectionError("patches is a broken link")
            return
        if not is_dir:
            raise CollectionError("patches is not a directory")
        for owner in self._dirs(patches):
            if owner.name == LOCAL:
                self._walk_local(owner)
            elif owner.name == LOST_AND_FOUND:
                log.debug("tool patches: %s: skipping %s", self.name, os.path.relpath(owner.path, self.root))
            elif (owner_name := self._segment(owner)) is not None:
                self._walk_shed_owner(owner_name, owner)

    def _walk_local(self, owner: "os.DirEntry[str]") -> None:
        for tool in self._dirs(owner.path):
            tool_id = self._segment(tool)
            if tool_id is None:
                continue
            if tool_id.startswith(REFUSED_LOCAL_PREFIXES):
                self._refuse(
                    tool.path, "tool ids starting with CONVERTER_ or __ are reserved for Galaxy's internal tools"
                )
                continue
            self._walk_tool((LOCAL, tool_id), tool)

    def _walk_shed_owner(self, owner_name: str, owner: "os.DirEntry[str]") -> None:
        for repo in self._dirs(owner.path):
            repo_name = self._segment(repo)
            if repo_name is None:
                continue
            for tool in self._dirs(repo.path):
                tool_id = self._segment(tool)
                if tool_id is not None:
                    self._walk_tool((owner_name, repo_name, tool_id), tool)

    def _walk_tool(self, prefix: PatchKey, tool: "os.DirEntry[str]") -> None:
        """Version files of one tool, plus per-changeset override directories for shed keys."""
        for entry in self._files_in(tool.path):
            if not entry.is_dir(follow_symlinks=False):
                self._add_version_file(prefix, entry)
            elif not is_shed_key(prefix):
                self._refuse(entry.path, "per-changeset overrides need a Tool Shed key")
            elif (version := self._segment(entry)) is not None:
                self._add_overrides((*prefix, version), entry)

    # --- lookup ---

    @property
    def has_patches(self) -> bool:
        return bool(self._files or self._overrides)

    def has_key(self, key: PatchKey) -> bool:
        return key in self._files or key in self._overrides

    def keys(self) -> Set[PatchKey]:
        """Every key with a version file or a per-changeset override."""
        return set(self._files) | set(self._overrides)

    def version_file(self, key: PatchKey) -> Optional[str]:
        return self._files.get(key)

    def has_overrides(self, key: PatchKey) -> bool:
        return key in self._overrides

    def override_for(self, key: PatchKey, node: Optional[str]) -> Optional[str]:
        """Override whose changeset is the longest prefix of the full hex node."""
        overrides = self._overrides.get(key)
        if not overrides or not node:
            return None
        matches = [cs for cs in overrides if node.startswith(cs)]
        return overrides[max(matches, key=len)] if matches else None

    def paths(self) -> List[str]:
        return sorted(self._resolved)

    # --- content ---

    def _read(self, rel: str) -> Optional[bytes]:
        if rel in self._refused:
            return None
        try:
            with open(self._resolved[rel], "rb") as f:
                return f.read()
        except OSError as e:
            log.error("tool patches: %s: can't read %s: %s", self.name, rel, e)
            return None

    def file_sha256(self, rel: str) -> Optional[str]:
        with self._lock:
            if rel not in self._sha256:
                self._record(rel, self._read(rel))
            return self._sha256[rel]

    def _record(self, rel: str, data: Optional[bytes]) -> None:
        """Keep what the first read of a file tells without parsing it."""
        self._sha256[rel] = hashlib.sha256(data).hexdigest() if data is not None else None
        self._names_script_guard[rel] = data is not None and SCRIPT_GUARD_FIELD in data
        self._was_security[rel] = data is None or b"security" in data or not _NON_SECURITY_KIND.search(data)

    def script_guard(self, rel: str) -> Optional[ScriptGuard]:
        """The file's script_sha256 guard. Only files whose bytes name the field are parsed for it."""
        self.file_sha256(rel)
        with self._lock:
            names_guard = self._names_script_guard.get(rel, False)
        if not names_guard:
            return None
        loaded = self.load(rel)
        return loaded.patch.script_sha256 if loaded else None

    def load(self, rel: str) -> Optional[LoadedPatch]:
        """Parse a patch file once; None (logged) when it is invalid."""
        with self._lock:
            if rel not in self._loaded:
                self._loaded[rel] = self._parse(rel)
            return self._loaded[rel]

    def unloaded(self, rel: str) -> Optional[UnloadedPatch]:
        """What Galaxy still reads from a file that fails to load; None when it loads or can't be read."""
        self.load(rel)
        with self._lock:
            return self._unloaded.get(rel)

    def may_be_security(self, rel: str) -> bool:
        """Whether a file that fails to load may hold a security change, by its first read when it is gone since."""
        unloaded = self.unloaded(rel)
        with self._lock:
            return unloaded.may_be_security if unloaded else self._was_security[rel]

    def _parse(self, rel: str) -> Optional[LoadedPatch]:
        data = self._read(rel)
        if data is None:
            if rel not in self._sha256:
                self._record(rel, None)
            return None
        sha256 = hashlib.sha256(data).hexdigest()
        if rel not in self._sha256:
            self._record(rel, data)
        changed = self._sha256[rel] != sha256
        raw: Any = None
        try:
            raw = parse_patch_yaml(data)
            if changed:
                raise ValueError("it changed since this process read the collection; restart Galaxy to use it")
            patch = PatchFile.model_validate(raw)
            if patch.advisory and patch.advisory.expanded_sha256 and not os.path.basename(rel).startswith("@"):
                raise ValueError("expanded_sha256 is only for per-changeset overrides")
            if patch.script_sha256 is not None and SCRIPT_GUARD_FIELD not in data:
                # Digests find guards by these bytes without parsing (script_guard), so they must be there.
                raise ValueError("script_sha256 must be written as a plain key")
        except (yaml.YAMLError, ValidationError, ValueError) as e:
            log.error("tool patches: %s: %s is invalid, skipped: %s", self.name, rel, e)
            unloaded = UnloadedPatch.read(raw, sha256)
            if changed:
                # the new content doesn't say what the file held, or for which content
                unloaded = replace(
                    unloaded,
                    expanded_sha256=None,
                    may_be_security=unloaded.may_be_security or self._was_security[rel],
                )
            self._unloaded[rel] = unloaded
            return None
        self._warn_ignored(rel, patch.ignored + patch.dropped)
        return LoadedPatch(patch=patch, path=rel, sha256=sha256)

    def code(self, code: str) -> Optional[CodeEntry]:
        return self._codes.get(code) if self._codes else None

    @property
    def digest(self) -> str:
        """sha256 over every patch file (path, NUL, resolved content sha256) and ``codes.yml``."""
        if self._digest is None:
            h = hashlib.sha256()
            for rel in self.paths():
                sha256 = self.file_sha256(rel)
                h.update(rel.encode("utf-8") + b"\0" + (bytes.fromhex(sha256) if sha256 else b""))
            h.update(b"\0codes.yml\0" + self.codes_sha256.encode("ascii"))
            self._digest = h.hexdigest()
        return self._digest
