"""Pick the patch collection for each tool, apply its patch to tool sources under a site policy, and run the checks
of every collection with a file for the tool."""

import hashlib
import logging
import os
import re
import stat
import threading
from collections import Counter
from collections.abc import (
    Callable,
    Sequence,
)
from dataclasses import (
    dataclass,
    field,
    replace,
)
from typing import (
    Any,
    Final,
    get_args,
    NamedTuple,
)

from lxml import etree

from galaxy.tool_util.parser.factory import get_tool_source
from galaxy.tool_util.parser.interface import ToolSource
from galaxy.tool_util.parser.xml import XmlToolSource
from galaxy.util import ElementTree
from .checks import failed_checks
from .codes import (
    DEPENDENCY_CHANGES_DISABLED,
    GENERATED_CODES,
    render_message,
    REPRODUCIBILITY_ABOVE_CAP,
    REVISION_MISMATCH,
)
from .collection import (
    CollectionError,
    PatchCollection,
)
from .engine import (
    ALREADY_APPLIED,
    APPLIED,
    EarlierUnit,
    evaluate_unit,
    MISMATCH,
    PatchUnit,
    plan_units,
    SKIPPED,
    UnitResult,
)
from .hg import (
    find_repository_dir,
    read_working_parent,
)
from .keys import (
    is_shed_key,
    key_string,
    patch_key,
    PatchKey,
)
from .model import (
    AdvisoryInfo,
    CHANGE_KINDS,
    ChangeKind,
    CollectionRef,
    CollectionSummary,
    level_index,
    NEEDED_FROM_PATTERN,
    op_touches_dependencies,
    PatchCheck,
    PatchFile,
    PatchPolicy,
    PatchState,
    PatchStateName,
    PYTHON2TO3,
    ReproducibilityLevel,
    ScriptGuard,
    SECURITY,
    ToolPatchCollectionsSummary,
    ToolPatchInfo,
    UpstreamInfo,
    Vulnerable,
)

log = logging.getLogger(__name__)

# Bump when the engine's results change for unchanged patch files, so stored patched sources re-patch. This
# applies from the first release; changes before it (such as accepting files without an upstream entry) don't bump.
ENGINE_VERSION = 1

BUILTIN = "builtin"
BUILTIN_COLLECTION_DIR = os.path.join(os.path.dirname(__file__), "builtin")
ADVISORY: Final = "advisory"
EXPOSED: Final = "exposed"
SHADOWED: Final = "shadowed"


class UnreadableToolPatchError(Exception):
    """Galaxy can't read the file that supplies a tool's patch, and loading the tool without it may leave out a
    security change, so the tool must not load."""


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tool_dir(tool_path: str | None) -> str | None:
    """The directory of a tool's file: ``$__tool_directory__``, where script_sha256 paths are resolved."""
    return os.path.dirname(os.path.abspath(tool_path)) if tool_path else None


def _open_nonblocking(path: str, flags: int) -> int:
    # Should the file become a FIFO after the type check, opening it must not block the tool load.
    return os.open(path, flags | os.O_NONBLOCK)


@dataclass(frozen=True)
class ScriptGuardResult:
    """One script_sha256 check: why it failed (None when the script matches)."""

    failure: str | None


def check_script_guard(guard: ScriptGuard, tool_dir: str | None) -> ScriptGuardResult:
    """Check the installed script ``guard`` names under ``tool_dir``.

    The path is resolved with symlinks followed, and refused when it ends up outside the tool directory. Only a
    regular file is opened, and it is only read, never run.
    """
    script = f"the installed script {guard.path}"
    if tool_dir is None:
        return ScriptGuardResult(f"no tool directory is known, so {script} can't be checked against script_sha256")
    root = os.path.realpath(tool_dir)
    resolved = os.path.realpath(os.path.join(root, guard.path))
    if os.path.commonpath([root, resolved]) != root:
        return ScriptGuardResult(f"{script} resolves outside the tool directory")
    try:
        st = os.stat(resolved)
        if not stat.S_ISREG(st.st_mode):
            return ScriptGuardResult(f"{script} is not a regular file")
        with open(resolved, "rb", opener=_open_nonblocking) as f:
            opened = os.fstat(f.fileno())
            if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
                return ScriptGuardResult(f"{script} changed while it was checked")
            sha256 = hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError:
        return ScriptGuardResult(f"{script} is missing")
    except OSError as e:
        return ScriptGuardResult(f"can't read {script}: {e.strerror or e}")
    if sha256 != guard.sha256:
        return ScriptGuardResult(f"{script} differs from the one in script_sha256 (sha256 {sha256})")
    return ScriptGuardResult(None)


@dataclass
class _ScriptCheck:
    """script_sha256 checks under one tool directory, each guard checked once.

    One check serves a whole apply, so the states and the digest recorded with them see the same script.
    """

    tool_dir: str | None
    _results: dict[tuple[str, str], ScriptGuardResult] = field(default_factory=dict, init=False)

    def failure(self, guard: ScriptGuard) -> str | None:
        k = (guard.path, guard.sha256)
        if k not in self._results:
            self._results[k] = check_script_guard(guard, self.tool_dir)
        return self._results[k].failure


def _dirstate_signature(repo_dir: str) -> tuple[int, int, int] | None:
    """Changes when hg rewrites the dirstate (e.g. ``hg update`` after a shed update)."""
    try:
        st = os.stat(os.path.join(repo_dir, ".hg", "dirstate"))
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


@dataclass
class _Input:
    """The tree the supplying collection's file sees, with its expanded sha256 computed on demand."""

    tree: ElementTree
    text: Callable[[], str]
    _sha256: str | None = field(default=None, init=False)

    def sha256(self) -> str:
        if self._sha256 is None:
            self._sha256 = _sha256(self.text())
        return self._sha256


class _FileRef(NamedTuple):
    """A collection's file for a key: its path in the collection, and whether it is a per-changeset override."""

    rel: str
    override: bool


@dataclass
class _FileResult:
    states: list[PatchState]
    tree: ElementTree | None
    # the file these states come from
    source: _FileRef | None = None
    # the file that would have supplied the patch, when it doesn't load and holds no security change
    unreadable: str | None = None


@dataclass(frozen=True)
class _CheckSource:
    """A collection's file whose checks run on the tool as finally loaded."""

    collection: PatchCollection
    rel: str
    digest: str
    # None when the file fails to load and only its checks are read
    patch: PatchFile | None
    checks: list[PatchCheck]


class ToolPatchDatabase:
    """Ordered patch collections plus the site policy and the running Galaxy release series.

    For each key the first collection with a file for it (a version file or any per-changeset override) supplies
    the patch; later collections with a file for the key are shadowed, their ops ignored for that tool. The checks
    of every collection with a file for the key run on the tool as finally loaded, shadowed ones included, so a
    tool's digest covers the files of every such collection.
    """

    def __init__(
        self,
        collections: Sequence[PatchCollection],
        policy: PatchPolicy | None = None,
        galaxy_series: str | None = None,
    ) -> None:
        if galaxy_series is not None and not re.match(NEEDED_FROM_PATTERN, galaxy_series):
            raise ValueError(f"galaxy_series must be a release series like '26.1', not {galaxy_series!r}")
        self.collections = list(collections)
        self.policy = policy or PatchPolicy()
        self.galaxy_series = galaxy_series
        self._active = [c for c in self.collections if c.has_patches]
        self._changesets: dict[str, tuple[tuple[int, int, int] | None, str | None]] = {}
        self._changeset_lock = threading.Lock()
        self._state_counts: Counter[str] = Counter()
        self._counts_lock = threading.Lock()
        # (key, exposed files as (collection name, version, path, failing checks' reasons)) warned about
        self._warned_exposures: set[tuple[str, tuple[tuple[str, str, str, tuple[str, ...]], ...]]] = set()
        self._warned_lock = threading.Lock()
        self._warn_shared_names()
        self._log_shadowed_keys()

    def _holders(self, key: PatchKey) -> list[PatchCollection]:
        """The active collections with a file for key, in order: the first supplies its patch, the rest are shadowed."""
        return [c for c in self._active if c.has_key(key)]

    def _warn_shared_names(self) -> None:
        by_name: dict[str, list[PatchCollection]] = {}
        for c in self.collections:
            by_name.setdefault(c.name, []).append(c)
        for name, same in by_name.items():
            if len(same) > 1:
                log.warning(
                    "tool patches: collections %s share the name %s; patch states don't tell them apart",
                    ", ".join(c.root for c in same),
                    name,
                )

    def _log_shadowed_keys(self) -> None:
        if len(self._active) < 2:
            return
        keys: set[PatchKey] = set()
        for c in self._active:
            keys.update(c.keys())
        for key in sorted(keys):
            supplier, *shadowed = self._holders(key)
            if shadowed:
                log.debug(
                    "tool patches: %s from %s; shadows %s",
                    key_string(key),
                    _collection_label(supplier),
                    ", ".join(_collection_label(c) for c in shadowed),
                )

    # --- digests and summaries ---

    def _policy_bytes(self) -> bytes:
        parts = (ENGINE_VERSION, self.policy.reproducibility, self.policy.dependency_changes, self.galaxy_series or "")
        return "\0".join(map(str, parts)).encode()

    def digest_for(self, key: PatchKey, changeset: str | None = None, *, tool_dir: str | None = None) -> str | None:
        """sha256 over the files for key and changeset of every collection holding key, the supplying collection's
        codes, the policy and series; None when no collection has a file for them.

        Each collection's files are its override for the changeset and its version file, folded in by collection,
        path and content: the supplier's patch comes from one of them, and the checks of any of them may run on the
        tool. So adding or changing a check in any collection changes the digest, and digest-keyed caches load the
        tool again. The tool itself isn't parsed, so a shadowed collection's override counts whatever content it is
        for. The names and versions of the collections holding key are folded in, in order, so reordering them
        changes the digest.

        The supplier's script_sha256 guards are folded in as their outcome under ``tool_dir``, so a script that
        changes on disk under an unchanged tool file changes the digest, and digest-keyed caches check it again.
        """
        return self._digest(key, changeset, _ScriptCheck(tool_dir))

    def _digest(self, key: PatchKey, changeset: str | None, scripts: _ScriptCheck) -> str | None:
        holders = self._holders(key)
        files = [(i, holder, rel) for i, holder in enumerate(holders) for rel in _files_for(holder, key, changeset)]
        if not files:
            return None
        supplier = holders[0]
        h = hashlib.sha256()
        h.update(f"{len(holders)}\0".encode())
        for holder in holders:
            h.update(f"{holder.name}\0{holder.version}\0".encode())
        for i, holder, rel in files:
            h.update(f"{i}\0{holder.name}\0{rel}\0{holder.file_sha256(rel) or ''}\0".encode())
            if holder is supplier and (guard := holder.script_guard(rel)) is not None:
                h.update(f"script_sha256\0{scripts.failure(guard) or 'matches'}\0".encode())
        h.update(f"{supplier.codes_sha256}\0".encode())
        h.update(self._policy_bytes())
        if changeset and any(holder.override_for(key, changeset) is not None for holder in holders):
            h.update(b"\0" + changeset.encode("ascii"))
        return h.hexdigest()

    def collections_summary(self) -> ToolPatchCollectionsSummary:
        return ToolPatchCollectionsSummary(
            collections=[CollectionSummary(name=c.name, version=c.version, digest=c.digest) for c in self.collections],
            policy=self.policy,
            galaxy_series=self.galaxy_series,
        )

    def token(self) -> str:
        """Changes whenever any collection's content, the policy, the series or the engine version changes."""
        return _sha256(f"{ENGINE_VERSION}\0" + self.collections_summary().model_dump_json())

    # --- applying ---

    def changeset_for(self, key: PatchKey, tool_path: str | None) -> str | None:
        """Checked-out changeset of the repository holding tool_path (a file or directory) when an override could apply.

        Every collection's overrides for the key count: the supplier's for its ops, the others' for their checks.
        """
        if not is_shed_key(key):
            return None
        if not any(c.has_overrides(key) for c in self._holders(key)):
            return None
        return self._checked_out_changeset(tool_path)

    def tool_digest(self, key: PatchKey, tool_path: str | None = None) -> str | None:
        """The digest :meth:`apply_patches` records for key, computed without parsing the tool."""
        return self.digest_for(key, self.changeset_for(key, tool_path), tool_dir=_tool_dir(tool_path))

    def apply_patches(
        self, tool_source: ToolSource, guid: str | None = None, tool_path: str | None = None
    ) -> ToolSource:
        """Patched source (or ``tool_source`` itself when no op applied), with ``patch_state`` set on any match.

        Raises :class:`UnreadableToolPatchError` when the tool must not load for want of a patch file Galaxy can read.
        """
        if not self._active or not isinstance(tool_source, XmlToolSource):
            return tool_source
        key = patch_key(tool_source, guid)
        if key is None:
            return tool_source
        holders = self._holders(key)
        if not holders:
            return tool_source
        supplier, *others = holders
        tool_path = tool_path or tool_source.source_path
        changeset = self.changeset_for(key, tool_path)
        tool_dir = _tool_dir(tool_path)
        scripts = _ScriptCheck(tool_dir)
        current = _Input(tree=tool_source.xml_tree, text=tool_source.to_string)
        result = self._apply_collection(supplier, key, changeset, current, scripts)
        if result.unreadable is not None:
            self._refuse_withheld_security_patch(supplier, others, key, result.unreadable, changeset, current, scripts)
        if others and not result.states:
            log.warning(
                "tool patches: %s loads unpatched: %s has no usable file for it and shadows %s",
                key_string(key),
                _collection_label(supplier),
                ", ".join(_collection_label(c) for c in others),
            )
        loaded_root = (result.tree if result.tree is not None else current.tree).getroot()
        states = self._supplier_states(supplier, key, result, current, loaded_root, others)
        states += self._shadowed_states(
            others, supplier, key, changeset, current, loaded_root, supplier_reported=bool(result.states)
        )
        exposed = [state for state in states if state.state == EXPOSED]
        if exposed:
            self._warn_exposed(key, exposed)
        info = ToolPatchInfo(key=key, digest=self._digest(key, changeset, scripts), states=states)
        patched: ToolSource = tool_source
        if result.tree is not None:
            patched = get_tool_source(
                xml_tree=result.tree, config_file=tool_source.source_path, macro_paths=tool_source.macro_paths
            )
        patched.patch_state = info
        with self._counts_lock:
            self._state_counts.update(state.state for state in states)
        for state in states:
            _log_state(state)
        return patched

    def state_counts(self) -> Counter[str]:
        """Patch states this database has reported so far in this process."""
        with self._counts_lock:
            return Counter(self._state_counts)

    def summary(self, since: Counter[str] | None = None) -> str:
        """One line naming the collections and counting the patch states reported (after ``since``)."""
        collections = ", ".join(f"{c.name} {c.version} digest {c.digest[:12]}" for c in self.collections) or "none"
        counts = self.state_counts()
        counts.subtract(since or Counter())
        tally = ", ".join(f"{name} {counts[name]}" for name in get_args(PatchStateName))
        return f"tool patches: {collections}; {tally}"

    def _checked_out_changeset(self, start: str | None) -> str | None:
        if not start:
            return None
        repo_dir = find_repository_dir(start if os.path.isdir(start) else os.path.dirname(start))
        if repo_dir is None:
            log.debug("tool patches: no Mercurial repository above %s, using version files", start)
            return None
        signature = _dirstate_signature(repo_dir)
        with self._changeset_lock:
            cached = self._changesets.get(repo_dir)
            if cached is None or cached[0] != signature:
                cached = (signature, read_working_parent(repo_dir))
                self._changesets[repo_dir] = cached
            return cached[1]

    def _apply_collection(
        self,
        c: PatchCollection,
        key: PatchKey,
        changeset: str | None,
        current: _Input,
        scripts: _ScriptCheck,
    ) -> _FileResult:
        version_rel = c.version_file(key)
        override_rel = c.override_for(key, changeset)
        override = None
        if override_rel is not None:
            override = self._apply_file(c, key, override_rel, current, scripts, override=True)
            if override is not None and override.unreadable is None and _override_usable(override.states):
                return override
            if version_rel is None:
                return override or _FileResult([], None)
            log.info(
                "tool patches: %s override %s not used, falling back to %s", key_string(key), override_rel, version_rel
            )
        if version_rel is None:
            return _FileResult([], None)
        version = self._apply_file(c, key, version_rel, current, scripts) or _FileResult([], None)
        if override is not None and version.unreadable is not None:
            # A version file that gives nothing leaves the override's states and checks.
            return replace(override, unreadable=version.unreadable)
        return version

    def _unreadable_result(
        self, c: PatchCollection, key: PatchKey, rel: str, current: _Input, override: bool
    ) -> _FileResult | None:
        """What ``rel``, which would supply the tool's patch but doesn't load, gives: raises when it may hold a security
        change, None for an override for other content, which says nothing about this tool.

        Loading the tool without a security file would leave the tool usable and unprotected. A compat or python2to3
        file only keeps a tool working, so by itself it doesn't stop the tool.
        """
        unloaded = c.unloaded(rel)
        expected_sha256 = unloaded.expanded_sha256 if unloaded and override else None
        if expected_sha256 and expected_sha256 != current.sha256():
            return None
        if c.may_be_security(rel):
            raise UnreadableToolPatchError(_refusal(c, key, rel, "which may hold a security patch for it"))
        return _FileResult([], None, unreadable=rel)

    def _refuse_withheld_security_patch(
        self,
        supplier: PatchCollection,
        others: Sequence[PatchCollection],
        key: PatchKey,
        unreadable: str,
        changeset: str | None,
        current: _Input,
        scripts: _ScriptCheck,
    ) -> None:
        """Raise when the supplier's ``unreadable`` file keeps off the tool a security patch that a later collection
        would apply to it, or a file there that can't be read and may hold one.

        Checks every later collection, not only the first with a file for the tool. That one may hold only compat
        changes and, were ``unreadable`` gone, keep a security patch further down off the tool too. The tool is then
        refused all the same, which is the safe direction, and the error names only ``unreadable``.
        """
        for c in others:
            for state in self._apply_collection(c, key, changeset, current, scripts).states:
                if state.kind == SECURITY and state.state == APPLIED:
                    withheld = f"which keeps the security patch {state.path} in {_collection_label(c)} off it"
                    raise UnreadableToolPatchError(_refusal(supplier, key, unreadable, withheld))

    def _apply_file(
        self,
        c: PatchCollection,
        key: PatchKey,
        rel: str,
        current: _Input,
        scripts: _ScriptCheck,
        override: bool = False,
    ) -> _FileResult | None:
        loaded = c.load(rel)
        if loaded is None:
            return self._unreadable_result(c, key, rel, current, override)
        patch = loaded.patch
        expected_sha256 = patch.advisory.expanded_sha256 if patch.advisory else None
        if override and expected_sha256 and expected_sha256 != current.sha256():
            log.info("tool patches: %s override %s is for other content, ignored", key_string(key), rel)
            return None

        def state(kind: ChangeKind, name: PatchStateName, **fields: Any) -> PatchState:
            return self._state(c, key, rel, loaded.sha256, patch, kind, name, **fields)

        file_advisory = self._file_advisory(c, patch, key)
        # The ops are written for the installed script the guard names: any other script mismatches every unit.
        guard_failure = scripts.failure(patch.script_sha256) if patch.script_sha256 else None
        states: list[PatchState] = []
        tree = current.tree
        # The units whose change the tree holds: a later unit may not undo them.
        earlier: list[EarlierUnit] = []
        units = plan_units(patch, self.galaxy_series)
        for unit in units:
            if unit.skipped:
                states.append(state(unit.kind, SKIPPED))
                continue
            bodies = [op.body for op in unit.ops]
            if guard_failure is not None:
                result = UnitResult(MISMATCH, detail=guard_failure)
            else:
                result = evaluate_unit(tree, bodies, earlier)
            advisory = file_advisory if patch.advisory_kind == unit.kind else None
            demotion = self._demotion(patch, unit) if result.state == APPLIED else None
            if result.state == ALREADY_APPLIED:
                earlier.append(EarlierUnit(unit.kind, tuple(bodies)))
                states.append(state(unit.kind, ALREADY_APPLIED))
            elif result.state == APPLIED and demotion is None:
                assert result.tree is not None
                tree = result.tree
                earlier.append(EarlierUnit(unit.kind, tuple(bodies)))
                states.append(state(unit.kind, APPLIED, advisory=advisory))
            else:
                # Demoted or mismatched: the generated advisory, then the file's own.
                if demotion is not None:
                    states.append(state(unit.kind, ADVISORY, advisory=self._generated(demotion, unit.kind, patch, key)))
                else:
                    # A python2to3 mismatch leaves the tool on Galaxy's runtime path: nothing for an admin to do.
                    generated = (
                        None if unit.kind == PYTHON2TO3 else self._generated(REVISION_MISMATCH, unit.kind, patch, key)
                    )
                    states.append(state(unit.kind, MISMATCH, advisory=generated, detail=result.detail))
                if advisory is not None:
                    states.append(state(unit.kind, ADVISORY, advisory=advisory))
        advisory_kind = patch.advisory_kind
        if file_advisory is not None and advisory_kind is not None and advisory_kind not in {u.kind for u in units}:
            states.append(state(advisory_kind, ADVISORY, advisory=file_advisory))
        return _FileResult(states, tree if tree is not current.tree else None, _FileRef(rel, override))

    def _state(
        self,
        c: PatchCollection,
        key: PatchKey,
        rel: str,
        digest: str,
        patch: PatchFile | None,
        kind: ChangeKind,
        name: PatchStateName,
        **fields: Any,
    ) -> PatchState:
        unit_fields = self._unit_fields(patch, kind) if patch is not None else {}
        return PatchState(
            state=name,
            kind=kind,
            key=key_string(key),
            collection=CollectionRef(name=c.name, version=c.version),
            path=rel,
            digest=digest,
            **{**unit_fields, **fields},
        )

    # --- checks ---

    def _check_source(self, c: PatchCollection, ref: _FileRef, current: _Input) -> _CheckSource | None:
        """The file ``ref`` names as a source of checks: None when it can't be read, or is an override for other
        content.

        A file that fails to load still gives the checks it holds when they validate on their own.
        """
        rel = ref.rel
        loaded = c.load(rel)
        if loaded is not None:
            patch = loaded.patch
            expected_sha256 = patch.advisory.expanded_sha256 if patch.advisory else None
            source = _CheckSource(c, rel, loaded.sha256, patch, patch.checks or [])
        else:
            unloaded = c.unloaded(rel)
            if unloaded is None:
                return None
            expected_sha256 = unloaded.expanded_sha256
            source = _CheckSource(c, rel, unloaded.sha256, None, unloaded.checks or [])
        if ref.override and expected_sha256 and expected_sha256 != current.sha256():
            return None
        return source

    def _shadowed_source(
        self, c: PatchCollection, key: PatchKey, changeset: str | None, current: _Input
    ) -> _CheckSource | None:
        """A shadowed collection's file for the tool: its override for the changeset when that is for this content
        and loads, else its version file, else an override for this content that fails to load (its checks that
        validate on their own). Its ops don't run, so whether they would apply doesn't matter, and a file that fails
        to load doesn't keep the tool from loading."""
        override_rel = c.override_for(key, changeset)
        override = None
        if override_rel is not None:
            override = self._check_source(c, _FileRef(override_rel, override=True), current)
            if override is not None and override.patch is not None:
                return override
        version_rel = c.version_file(key)
        if version_rel is None:
            # an override that fails to load counts only when there is no version file
            return override
        return self._check_source(c, _FileRef(version_rel, override=False), current)

    def _supplier_states(
        self,
        c: PatchCollection,
        key: PatchKey,
        result: _FileResult,
        current: _Input,
        loaded_root: etree._Element,
        others: Sequence[PatchCollection],
    ) -> list[PatchState]:
        """The supplier's states, its security unit's with the outcome of its file's checks, then ``exposed`` when
        they fail. Each names the shadowed collections."""
        states = result.states
        source = self._check_source(c, result.source, current) if result.source else None
        if source is not None and source.checks:
            failed = failed_checks(loaded_root, source.checks)
            states = [s.model_copy(update=_checks_fields(failed)) if s.kind == SECURITY else s for s in states]
            if failed:
                states.append(self._exposed_state(key, source, failed))
        if others:
            shadowed = [CollectionRef(name=other.name, version=other.version) for other in others]
            states = [s.model_copy(update={"shadowed": list(shadowed)}) for s in states]
        return states

    def _shadowed_states(
        self,
        others: Sequence[PatchCollection],
        supplier: PatchCollection,
        key: PatchKey,
        changeset: str | None,
        current: _Input,
        loaded_root: etree._Element,
        *,
        supplier_reported: bool,
    ) -> list[PatchState]:
        """``exposed`` for each shadowed file whose checks fail; when the supplier reported nothing, also a
        ``shadowed`` state for each shadowed file that loads, so the tool shows its patch files."""
        states: list[PatchState] = []
        for c in others:
            source = self._shadowed_source(c, key, changeset, current)
            if source is None:
                continue
            failed = failed_checks(loaded_root, source.checks) if source.checks else None
            if not supplier_reported and source.patch is not None:
                states.append(self._shadowed_state(key, source, supplier, failed))
            if failed:
                states.append(self._exposed_state(key, source, failed, shadowed_by=supplier))
        return states

    def _exposed_state(
        self, key: PatchKey, source: _CheckSource, failed: list[str], shadowed_by: PatchCollection | None = None
    ) -> PatchState:
        details = []
        if shadowed_by is not None:
            details.append(f"shadowed by {_collection_label(shadowed_by)}")
        if source.patch is None:
            details.append("the file doesn't load, only its checks ran")
        return self._state(
            source.collection,
            key,
            source.rel,
            source.digest,
            source.patch,
            SECURITY,
            EXPOSED,
            detail="; ".join(details) or None,
            **_checks_fields(failed),
        )

    def _shadowed_state(
        self, key: PatchKey, source: _CheckSource, supplier: PatchCollection, failed: list[str] | None
    ) -> PatchState:
        patch = source.patch
        assert patch is not None
        kinds = [kind for kind in CHANGE_KINDS if patch.ops_of_kind(kind)]
        if patch.advisory_kind is not None:
            kinds.append(patch.advisory_kind)
        kind = SECURITY if SECURITY in kinds else kinds[0]
        return self._state(
            source.collection,
            key,
            source.rel,
            source.digest,
            patch,
            kind,
            SHADOWED,
            detail=f"{_collection_label(supplier)} supplies this tool's patches and has no usable file for it",
            **_checks_fields(failed),
        )

    def warn_exposed(self, info: ToolPatchInfo) -> None:
        """The warning :meth:`apply_patches` logs for an exposed tool, for a tool whose states were recorded
        elsewhere (a tool source store's index), sharing its once per tool and exposure in this process."""
        exposed = [state for state in info.states if state.state == EXPOSED]
        if exposed and info.key is not None:
            self._warn_exposed(info.key, exposed)

    def _warn_exposed(self, key: PatchKey, exposed: Sequence[PatchState]) -> None:
        """One warning per tool and exposure in this process, however often the tool loads."""
        files = tuple((s.collection.name, s.collection.version, s.path, tuple(s.failed_checks)) for s in exposed)
        with self._warned_lock:
            if (key_string(key), files) in self._warned_exposures:
                return
            self._warned_exposures.add((key_string(key), files))
        log.warning(
            "tool patches: %s is exposed: %s",
            key_string(key),
            "; ".join(
                f"{_collection_label(s.collection)} {s.path} fails "
                + ", ".join(f'"{reason}"' for reason in s.failed_checks)
                for s in exposed
            ),
        )

    def _unit_fields(self, patch: PatchFile, kind: ChangeKind) -> dict[str, Any]:
        upstream = [
            UpstreamInfo(**u.model_dump(exclude_unset=True)) for u in patch.upstream if patch.upstream_kind(u) == kind
        ]
        if not patch.ops_of_kind(kind):
            return {"upstream": upstream}
        if not patch.policy_governs(kind):
            return {"upstream": upstream, "reproducibility": "identical"}
        return {
            "upstream": upstream,
            "reproducibility": patch.reproducibility,
            "reproducibility_doc": patch.reproducibility_doc,
            "changes_dependencies": patch.changes_dependencies,
        }

    def _demotion(self, patch: PatchFile, unit: PatchUnit) -> str | None:
        """Generated code when site policy blocks an applicable unit."""
        if not patch.policy_governs(unit.kind):
            return None
        level = patch.reproducibility
        if level is not None and level_index(level) > level_index(self.policy.reproducibility):
            return REPRODUCIBILITY_ABOVE_CAP
        touches = any(op_touches_dependencies(op.body) for op in unit.ops)
        if patch.changes_dependencies and touches and not self.policy.dependency_changes:
            return DEPENDENCY_CHANGES_DISABLED
        return None

    def _generated(self, code: str, kind: ChangeKind, patch: PatchFile, key: PatchKey) -> AdvisoryInfo:
        entry = GENERATED_CODES[code]
        level = entry.level if kind == SECURITY or entry.level == "info" else "consider"
        fixed_in = patch.advisory.fixed_in if patch.advisory else None
        vulnerable: Vulnerable | None = None
        if kind == SECURITY:
            vulnerable = "unknown" if code == REVISION_MISMATCH else True
        message = render_message(
            entry.message, fixed_in=fixed_in, version=key[-1], reproducibility=patch.reproducibility
        )
        return AdvisoryInfo(
            code=code,
            level=level,
            action=entry.actions[0],
            fixed_in=fixed_in,
            vulnerable=vulnerable,
            message=message,
        )

    def _file_advisory(self, c: PatchCollection, patch: PatchFile, key: PatchKey) -> AdvisoryInfo | None:
        advisory = patch.advisory
        if advisory is None:
            return None
        entry = c.code(advisory.code)
        message = None
        if entry is not None:
            message = render_message(
                entry.message, fixed_in=advisory.fixed_in, version=key[-1], reproducibility=patch.reproducibility
            )
        return AdvisoryInfo(
            code=advisory.code,
            level=entry.level if entry else None,
            action=advisory.action,
            fixed_in=advisory.fixed_in,
            vulnerable=advisory.vulnerable,
            reason=advisory.reason,
            message=message,
        )


def _collection_label(c: PatchCollection | CollectionRef) -> str:
    return f"{c.name} {c.version}"


def _refusal(c: PatchCollection, key: PatchKey, rel: str, why: str) -> str:
    return (
        f"tool patches: {key_string(key)} is not loaded: Galaxy can't read {rel} in {_collection_label(c)}, {why}."
        " Update the collection, or upgrade Galaxy if the collection is for a later release, then restart Galaxy."
    )


def _files_for(c: PatchCollection, key: PatchKey, changeset: str | None) -> list[str]:
    """A collection's files that can serve key at changeset: its override for the changeset, then its version file."""
    return [rel for rel in (c.override_for(key, changeset), c.version_file(key)) if rel is not None]


def _checks_fields(failed: list[str] | None) -> dict[str, Any]:
    """The PatchState fields giving a file's checks outcome; none for a file without checks."""
    if failed is None:
        return {}
    return {"checks": "failed" if failed else "passed", "failed_checks": list(failed)}


def _override_usable(states: Sequence[PatchState]) -> bool:
    """An override stands unless its security unit (or, without one, its compat unit) mismatched.

    A python2to3 mismatch never decides: the tool renders as before through Galaxy's runtime path.
    """
    mismatched = {s.kind for s in states if s.state == MISMATCH and s.kind != PYTHON2TO3}
    if SECURITY in {s.kind for s in states}:
        return SECURITY not in mismatched
    return not mismatched


def _log_state(state: PatchState) -> None:
    where = f"{state.collection.name}:{state.path}"
    if state.state == APPLIED and state.advisory is not None:
        # The ops applied, but the file's advisory describes what they leave.
        log.warning(
            "tool patches: %s %s patch applied from %s, advisory %s still open",
            state.key,
            state.kind,
            where,
            state.advisory.code,
        )
    elif state.state == APPLIED:
        log.info("tool patches: %s %s patch applied from %s", state.key, state.kind, where)
    elif state.state == MISMATCH:
        log.warning("tool patches: %s %s patch mismatch from %s: %s", state.key, state.kind, where, state.detail)
    elif state.state == ADVISORY:
        code = state.advisory.code if state.advisory else None
        log.warning("tool patches: %s %s advisory %s from %s", state.key, state.kind, code, where)
    else:
        log.debug("tool patches: %s %s %s from %s", state.key, state.kind, state.state, where)


def load_tool_patch_database(
    paths: Sequence[str],
    reproducibility: ReproducibilityLevel = "ordinary_inputs",
    dependency_changes: bool = True,
    galaxy_series: str | None = None,
) -> ToolPatchDatabase:
    """Load collections in order; ``builtin`` names the collection shipped with this package.

    The order decides which collection supplies a tool's patch: the first with a file for the tool's key.

    Raises ``CollectionError`` when a collection can't be read. Going on without it would leave every tool it has a
    security patch for usable and unprotected, so Galaxy doesn't start.
    """
    policy = PatchPolicy.model_validate({"reproducibility": reproducibility, "dependency_changes": dependency_changes})
    collections = []
    for path in paths:
        directory = BUILTIN_COLLECTION_DIR if path == BUILTIN else path
        try:
            collection = PatchCollection(directory)
        except (CollectionError, OSError) as e:
            raise CollectionError(
                f"tool patches: can't read collection {path}: {e}. Fix it or remove it from tool_patch_paths."
            ) from e
        log.info("tool patches: loaded collection %s %s from %s", collection.name, collection.version, directory)
        collections.append(collection)
    return ToolPatchDatabase(collections, policy=policy, galaxy_series=galaxy_series)
