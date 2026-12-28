"""
Tool source store populator.

Walks Galaxy's tool configuration files, parses each tool source, and writes
the canonical ``StoredToolSource`` + ``ToolIndex`` rows into every writable
tool source store. The rendered toolbox owns its per-view search indexes;
the populator only persists source and metadata rows.

Two execution modes:

- Standalone: ``scripts/tool_source/populate_store.py`` invokes :func:`main`.
- In-process: callers (cold-start auto-populate, shed-install reroute,
  ``reset_shed_tools``) import :func:`populate_store_inline` /
  :func:`populate_for_paths` / :func:`reconcile_index` directly.

The watch mode (:func:`watch_mode`, :class:`ToolFileWatcher`) is a development
loop that updates the store as tool files change on disk and broadcasts a
``reload_tool_source_cache`` control task to every Galaxy process.
"""

import argparse
import hashlib
import logging
import signal
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import (
    Callable,
)
from concurrent.futures import ThreadPoolExecutor
from datetime import (
    datetime,
    UTC,
)
from pathlib import Path
from types import FrameType
from typing import (
    Any,
    NoReturn,
    Protocol,
)

from kombu.entity import Queue
from kombu.pools import producers
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from galaxy.config import GalaxyAppConfiguration
from galaxy.datatypes.registry import Registry
from galaxy.model import (
    _get_datatypes_registry,
    set_datatypes_registry,
)
from galaxy.queues import (
    connection_from_url,
    control_queues_for_session,
    galaxy_exchange,
)
from galaxy.tool_util.ontologies.ontology_data import expand_ontology_data
from galaxy.tool_util.parameters import (
    input_models_for_pages,
    UnmodelableToolInputs,
)
from galaxy.tool_util.parameters.data_inputs import (
    data_inputs_for_parameters,
    ToolDataInput,
)
from galaxy.tool_util.parser import get_tool_source
from galaxy.tool_util.parser.interface import (
    PagesSource,
    ToolSource,
)
from galaxy.tool_util.parser.util import (
    parse_profile_version,
    parse_tool_version_with_defaults,
)
from galaxy.tool_util.patches import (
    BUILTIN,
    UnreadableToolPatchError,
)
from galaxy.tool_util.toolbox.parser import get_toolbox_parser
from galaxy.tools import tool_produces_real_jobs
from galaxy.tools.biotools import get_galaxy_biotools_metadata_source
from galaxy.tools.evaluation import global_tool_errors
from galaxy.tools.patches import (
    apply_tool_patches,
    indexed_patch_is_current,
    tool_patch_database_from_config,
)
from galaxy.tools.source_store.discover import (
    ADHOC_TOOL_CONF,
    CONVERTER_TOOL_CONF,
    discover_tools,
    discover_tools_from_config,
    DiscoveredTool,
)
from galaxy.tools.source_store.factory import (
    _build_default_store,
    build_named_store,
    build_tool_source_store,
)
from galaxy.tools.source_store.index import (
    ToolIndex,
    ToolIndexEntry,
    ToolPanelItem,
)
from galaxy.tools.source_store.interface import (
    ReadOnlyStoreError,
    StoredToolSource,
    ToolSourceStore,
)
from galaxy.tools.source_store.manifest import (
    build_manifest,
    write_manifest,
)
from galaxy.tools.source_store.search import MAX_TOOL_SEARCH_HELP_CHARS
from galaxy.tools.source_store.unavailable import UnavailableToolSourceStore
from galaxy.util import listify
from galaxy.util.hash_util import md5_hash_file
from galaxy.util.properties import load_app_properties
from galaxy.util.tool_version import (
    is_shed_guid,
    remove_version_from_guid,
    short_tool_id,
)
from galaxy.util.watcher import (
    EventHandler,
    get_observer_class,
    Watcher,
)

log = logging.getLogger(__name__)


class _ReloadNotificationConfig(Protocol):
    amqp_internal_connection: str | None
    database_connection: str


class _ToolFileWatcherStore(Protocol):
    def exists(self, __hash: str) -> bool: ...


def compute_hash(content: str) -> str:
    """Compute SHA256 hash of content."""
    return hashlib.sha256(content.encode()).hexdigest()


def _cli_control_queues(database_connection: str) -> list[Queue]:
    """Active per-process control queues, read straight from the main Galaxy DB.

    The standalone populator CLI has no ``ApplicationStack``; on the kombu
    sqlalchemy transport a producer must declare every live consumer's queue
    or the message is silently dropped. Build the same routing table
    :func:`galaxy.queues.all_control_queues_for_declare` builds, from a bare
    session on ``database_connection``.
    """
    try:
        engine = create_engine(database_connection)
        try:
            with Session(engine) as session:
                return control_queues_for_session(session)
        finally:
            engine.dispose()
    except Exception as e:
        log.error("Could not build control-queue declare list: %s", e)
        return []


def _ensure_datatypes_registry(config: GalaxyAppConfiguration) -> None:
    """Initialise the global datatypes registry if it isn't already set.

    ``discover_tools`` enumerates datatype converters off the registry that
    ``set_datatypes_registry`` installs at app boot. In-process callers
    already have it; the standalone CLI does not, so build one from
    ``config.datatypes_config`` — otherwise the converters are dropped from
    the store. Only invoked when the default store is written (see
    ``populate_store_inline``).
    """
    try:
        _get_datatypes_registry()
        return
    except Exception:
        pass
    registry = Registry(config)
    for datatypes_config in listify(config.datatypes_config):
        registry.load_datatypes(config.root, datatypes_config, override=True, use_converters=True)
    set_datatypes_registry(registry)


def send_reload_notification(config: _ReloadNotificationConfig) -> bool:
    """
    Send a reload_tool_source_cache control task via Kombu.

    Args:
        config: Galaxy configuration object.

    Returns:
        True if message was sent successfully, False otherwise.
    """
    try:
        amqp_url = config.amqp_internal_connection
        if not amqp_url:
            log.warning("No amqp_internal_connection configured, cannot send reload notification")
            return False

        connection = connection_from_url(amqp_url)
        payload = {
            "task": "reload_tool_source_cache",
            "kwargs": {},
        }

        with producers[connection].acquire(block=True, timeout=10) as producer:
            producer.publish(
                payload,
                exchange=galaxy_exchange,
                routing_key="control.*",
                declare=_cli_control_queues(config.database_connection),
                retry=True,
                headers={"epoch": time.time()},
            )

        log.info("Sent reload_tool_source_cache notification to all Galaxy processes")
        return True

    except Exception as e:
        log.error(f"Failed to send reload notification: {e}")
        return False


def _broadcast_reload(config: _ReloadNotificationConfig, app=None) -> None:
    """Tell peer Galaxy processes to drop their cached source-store index."""
    if app is not None:
        # Local import: populator -> queue_worker -> cached_toolbox -> populator
        # is a real import cycle if this is imported at module load time.
        from galaxy.queue_worker import send_control_task

        send_control_task(app, "reload_tool_source_cache")
    else:
        send_reload_notification(config)


class ToolFileWatcher:
    """Watches tool directories and updates the store as files change.

    Filesystem observation and change detection are delegated to
    :class:`galaxy.util.watcher.Watcher` (the plumbing the eager toolbox
    watchers use); this class only supplies the per-file callback that
    re-populates the store and notifies peer Galaxy processes. ``Watcher``
    already suppresses no-op events via an md5 re-check, so there is no
    per-batch timer — each changed ``.xml`` triggers one populate + notify.
    """

    def __init__(
        self,
        config: _ReloadNotificationConfig,
        store: _ToolFileWatcherStore,
        tools_dirs: list[Path],
        use_polling: bool = False,
        verbose: bool = False,
        notify_callable: Callable[[_ReloadNotificationConfig], bool] | None = None,
        populate_callable: Callable[..., Any] | None = None,
        write_manifests: bool = False,
    ) -> None:
        self.config = config
        self.store = store
        self.tools_dirs = tools_dirs
        self.verbose = verbose
        # Injected so tests can substitute fakes; defaults are the real
        # populator + the AMQP notifier.
        self._notify = notify_callable or send_reload_notification
        self._populate: Callable[..., Any] = populate_callable or populate_store_inline
        self._write_manifests = write_manifests
        observer_class = get_observer_class(
            "watch_tool_sources",
            "polling" if use_polling else "auto",
            default="auto",
            monitor_what_str="tool sources",
        )
        self._watcher = Watcher(observer_class, EventHandler) if observer_class is not None else None
        self._shutdown_event = threading.Event()

    def start(self) -> bool:
        """Start watching for file changes."""
        if self._watcher is None:
            raise Exception("watchdog is not installed; --watch mode requires it")
        for tools_dir in self.tools_dirs:
            if tools_dir and tools_dir.exists():
                log.info("Watching directory: %s", tools_dir)
                self._watcher.watch_directory(
                    str(tools_dir),
                    callback=self._on_change,
                    recursive=True,
                    require_extensions=[".xml"],
                )
        self._watcher.start()
        log.info("File watcher started")
        return True

    def _on_change(self, path: str) -> None:
        """``Watcher`` callback: re-populate a changed ``.xml``, notify on success.

        Tool files re-populate themselves; a changed macros file re-expands
        its sibling tools (both in :meth:`_process_tool_file`). Non-tool confs
        parse-and-skip there.
        """
        try:
            if self._process_tool_file(path):
                self._notify(self.config)
        except Exception as e:
            log.error("Error processing %s: %s", path, e)

    def _process_tool_file(self, path: str) -> bool:
        """Process a single tool file and update the store + index.

        First does a lightweight raw-content hash check so the watcher
        can bail on unchanged files without paying for macro expansion.
        If the content is new, delegates to :func:`populate_for_paths`,
        which runs the full parse-and-persist path: ``StoredToolSource``
        write, ``ToolIndexEntry`` build (with section + labels from the
        conf walk), metadata rebuild, and the ``reload_tool_source_cache``
        broadcast — same machinery a shed install hits.
        """
        try:
            with open(path) as f:
                raw_content = f.read()
        except OSError as e:
            log.error(f"Could not read {path}: {e}")
            return False

        try:
            root = ET.fromstring(raw_content)
        except ET.ParseError as e:
            log.error(f"Could not parse {path}: {e}")
            return False

        if root.tag == "macros":
            # A macros file changed: the tools that ``<import>`` it are
            # unchanged on disk but their expanded content is now stale.
            return self._reprocess_macro_dependents(path)
        if root.tag != "tool":
            return False

        content_hash = compute_hash(raw_content)
        if self.store.exists(content_hash):
            if self.verbose:
                log.debug(f"Tool unchanged: {path}")
            return False

        # ``_on_change`` sends the reload notification when this returns True.
        self._populate(
            self.config,
            paths=[path],
            write_manifests=self._write_manifests,
        )
        log.info("Updated tool: %s", path)
        return True

    def _reprocess_macro_dependents(self, macro_path: str) -> bool:
        """Re-expand the tool files that import a changed macros file.

        The watcher can't know which tools ``<import>`` this macro without
        parsing them, so it conservatively re-populates every ``.xml``
        sibling in the macro's directory — the standard layout keeps a tool
        and its ``macros.xml`` together. Non-tool siblings parse-and-skip in
        the populator. Cross-directory macro imports aren't covered (a
        dev-loop limitation).
        """
        macro_dir = Path(macro_path).parent
        siblings = [str(p) for p in macro_dir.glob("*.xml") if str(p) != macro_path]
        if not siblings:
            return False
        self._populate(
            self.config,
            paths=siblings,
            write_manifests=self._write_manifests,
        )
        log.info("Macro change in %s — re-expanded %d sibling file(s)", macro_path, len(siblings))
        return True

    def wait(self) -> None:
        """Wait for shutdown signal."""
        self._shutdown_event.wait()

    def shutdown(self) -> None:
        """Stop the watcher."""
        log.info("Shutting down file watcher...")
        self._shutdown_event.set()
        if self._watcher is not None:
            self._watcher.shutdown()

        log.info("File watcher stopped")


DEFAULT_STORE_NAME = "__default__"


def _merge_panel_order(previous: list[ToolPanelItem], rebuilt: list[ToolPanelItem]) -> list[ToolPanelItem]:
    """Reorder a full rebuild's placements to the previous index's order.

    Placements surviving the rebuild keep their previous position (with the
    rebuilt item's fresh section name / hidden flag); placements the rebuild
    dropped disappear; genuinely new placements slot in after the last
    surviving placement of their section — the position the eager
    ``update_or_append`` gives a tool it has no recorded index for.
    """
    rebuilt_by_key = {(item.tool_id, item.section_id): item for item in rebuilt}
    merged: list[ToolPanelItem] = []
    seen: set[tuple[str, str | None]] = set()
    for item in previous:
        key = (item.tool_id, item.section_id)
        if key in rebuilt_by_key and key not in seen:
            seen.add(key)
            merged.append(rebuilt_by_key[key])
    for item in rebuilt:
        key = (item.tool_id, item.section_id)
        if key in seen:
            continue
        seen.add(key)
        insert_at = len(merged)
        for position in range(len(merged) - 1, -1, -1):
            if merged[position].section_id == item.section_id:
                insert_at = position + 1
                break
        merged.insert(insert_at, item)
    return merged


def _index_data_inputs(tool_id: str, pages: PagesSource, profile: float) -> list[ToolDataInput]:
    """Data inputs from the parameter models, empty where ``Tool.parse_inputs`` leaves ``parameters`` unset."""
    try:
        return data_inputs_for_parameters(input_models_for_pages(pages, profile))
    except UnmodelableToolInputs:
        return []
    except Exception:
        log.warning("Failed to generate parameter models for tool '%s'", tool_id, exc_info=True)
        return []


def build_index_entry_from_source(
    discovered: DiscoveredTool,
    stored: StoredToolSource,
    tool_source: ToolSource,
    biotools_metadata_source=None,
) -> ToolIndexEntry | None:
    """Assemble a :class:`ToolIndexEntry` from a populator triple.

    ``discovered`` carries conf-level metadata that isn't visible to the tool
    source parser (section membership, ``labels="a,b"`` on the ``<tool>``
    element, conf-level ``hidden="true"``). ``stored`` carries the
    content-addressed hash and source class. ``tool_source`` is the parsed
    body — we read identity (id, version, name, description), EDAM
    operations / topics, ``require_login``, and ``tool_type`` off it.

    Returns ``None`` if the tool source does not yield a usable id; callers
    log + skip in that case.
    """
    try:
        # Shed conf entries carry the tool's guid; the index (like the eager
        # toolbox's ``_tools_by_id``) keys installed shed tools by guid, not
        # by the short id in the XML body.
        tool_id = discovered.guid or tool_source.parse_id() or stored.tool_id
        if not tool_id:
            return None

        uuid_val = None
        if hasattr(tool_source, "parse_uuid"):
            parsed_uuid = tool_source.parse_uuid()
            uuid_val = str(parsed_uuid) if parsed_uuid else None

        # XML-body ``<tool hidden="true">`` from the parsed source OR
        # conf-level ``hidden="true"`` from the ``<tool>`` element — either
        # forces the entry hidden. Mirrors the eager pipeline's
        # ``_load_tool_tag_set`` ordering.
        hidden = bool(tool_source.parse_hidden() or discovered.hidden)

        require_login = bool(tool_source.parse_require_login(False))

        tool_type = tool_source.parse_tool_type() or "default"

        lowered = tool_id.lower()
        all_ids = [lowered]
        if is_shed_guid(lowered):
            all_ids = [lowered, remove_version_from_guid(lowered) or lowered, short_tool_id(lowered)]
        # Same ontology expansion as ``Tool.__init__``: curated EDAM mapping
        # overrides and legacy bio.tools xrefs included.
        ontology_data = expand_ontology_data(tool_source, all_ids, biotools_metadata_source)
        edam_operations = list(ontology_data.edam_operations or ())
        edam_topics = list(ontology_data.edam_topics or ())
        xrefs: list[dict[str, Any]] = [dict(x) for x in ontology_data.xrefs or ()]

        icon = tool_source.parse_icon()

        is_workflow_compatible = not tool_type.startswith("data_source")
        pages = tool_source.parse_input_pages()
        if pages is not None and len(pages.page_sources) > 1:
            is_workflow_compatible = False
        root = getattr(tool_source, "root", None)
        if root is not None and str(root.get("workflow_compatible", "True")).lower() in ("false", "0", "no"):
            is_workflow_compatible = False

        # Honour the same version-default rules as ``Tool.__init__``: empty
        # ``version`` on a pre-16.04-profile tool becomes "1.0.0"; on newer
        # profiles it raises (the outer except drops the entry).
        version = parse_tool_version_with_defaults(tool_id, tool_source)
        profile = parse_profile_version(tool_source)
        data_inputs = _index_data_inputs(tool_id, pages, profile)
        action_module = tool_source.parse_action_module()
        requirements, containers, _, _, _ = tool_source.parse_requirements()
        # The eager Tool tolerates bad tests too: lose the count, not the tool.
        try:
            test_count = len(tool_source.parse_tests_to_dict().get("tests", []))
        except Exception as e:
            log.warning("Could not parse tests of %s, indexing it without tests: %s", tool_id, e)
            test_count = 0

        # Capture bounded help text for the toolbox-owned search corpus. Parse failures drop help
        # for this entry rather than failing the populate — a malformed help
        # block must not lose the whole tool.
        help_text = ""
        try:
            parsed_help = tool_source.parse_help()
            if parsed_help and parsed_help.content:
                help_text = parsed_help.content[:MAX_TOOL_SEARCH_HELP_CHARS]
        except Exception:
            help_text = ""

        return ToolIndexEntry(
            id=tool_id,
            uuid=uuid_val,
            version=version,
            name=tool_source.parse_name() or "",
            description=tool_source.parse_description() or "",
            help_text=help_text,
            is_datatype_converter=discovered.tool_conf == CONVERTER_TOOL_CONF,
            icon=icon,
            xrefs=xrefs,
            is_workflow_compatible=is_workflow_compatible,
            panel_section_id=discovered.section_id,
            panel_section_name=discovered.section_name,
            in_panel=discovered.in_panel,
            labels=list(discovered.labels or ()),
            edam_operations=edam_operations,
            edam_topics=edam_topics,
            source_hash=stored.hash,
            source_class=stored.tool_source_class,
            source_path=stored.source_path,
            file_hash=(stored.metadata or {}).get("file_hash"),
            patch=tool_source.patch_state,
            hidden=hidden,
            require_login=require_login,
            tool_type=tool_type,
            profile=profile,
            test_count=test_count,
            requirements=requirements.to_dict(),
            container_requirements=[container.to_dict() for container in containers],
            produces_real_jobs=tool_produces_real_jobs(tool_type, action_module),
            tags=[],
            data_manager_id=discovered.data_manager_id,
            data_inputs=data_inputs,
            tool_shed=discovered.tool_shed,
            repository_name=discovered.repository_name,
            repository_owner=discovered.repository_owner,
            changeset_revision=discovered.installed_changeset_revision,
            is_local=discovered.guid is None,
            # The file's state at hash time: an edit after this instant leaves
            # it newer than ``indexed_at``, so a reload's re-index check sees it.
            indexed_at=stored.stored_at or datetime.now(UTC),
        )
    except Exception as e:
        log.error(
            "Error building index entry (id=%s, hash=%s): %s",
            stored.tool_id,
            stored.hash,
            e,
        )
        return None


def _build_stores(config: GalaxyAppConfiguration, conf_to_store: dict[str, str]) -> dict[str, ToolSourceStore]:
    """Build {store_name: store_instance} for the default + every named store
    referenced from any tool_conf (``conf_to_store``, see :func:`conf_to_store_map`)."""
    stores: dict[str, ToolSourceStore] = {
        DEFAULT_STORE_NAME: _build_default_store(config),
    }

    catalog = config.tool_source_stores or {}
    referenced = set(conf_to_store.values()) - {DEFAULT_STORE_NAME}
    for name in referenced:
        if name not in catalog:
            raise RuntimeError(f"tool_conf references store {name!r} but no such entry in tool_source_stores")
        stores[name] = build_named_store(name, catalog[name], config)

    return stores


def conf_to_store_map(config: GalaxyAppConfiguration) -> dict[str, str]:
    """Map each tool_conf path to its declared store name (default if absent)."""
    out: dict[str, str] = {}
    for path in config.all_tool_config_files():
        try:
            parser = get_toolbox_parser(path)
        except Exception as e:
            log.error(f"Failed to parse tool conf {path} during store discovery, routing it to the default store: {e}")
            out[path] = DEFAULT_STORE_NAME
            continue
        out[path] = parser.parse_store_name() or DEFAULT_STORE_NAME
    return out


def populate_store(
    config_file: str,
    dry_run: bool = False,
    incremental: bool = True,
    pattern: str | None = None,
    parallel: int = 4,
    verbose: bool = False,
    rebuild_index: bool = False,
    target: str | None = None,
    tool_patch_paths: list[str] | None = None,
) -> dict[str, int]:
    """CLI entry: load Galaxy config from disk, then delegate to
    :func:`populate_store_inline` for the actual work.

    ``rebuild_index`` is accepted for backwards compat but has no effect:
    the index is rebuilt on every non-dry-run. ``tool_patch_paths``
    replaces the config's ``tool_patch_paths``; relative directories in it
    resolve against the working directory, not ``config_dir``.
    """
    log.info("Loading Galaxy configuration...")
    properties = load_app_properties(config_file=config_file, config_section="galaxy")
    if tool_patch_paths is not None:
        properties["tool_patch_paths"] = [p if p == BUILTIN else str(Path(p).absolute()) for p in tool_patch_paths]
    config = GalaxyAppConfiguration(**properties)
    return populate_store_inline(
        config,
        pattern=pattern,
        parallel=parallel,
        dry_run=dry_run,
        incremental=incremental,
        verbose=verbose,
        target=target,
        write_manifests=True,
    )


def _populate_store_inline_unlocked(
    config: GalaxyAppConfiguration,
    *,
    paths: list[str] | None = None,
    pattern: str | None = None,
    parallel: int = 1,
    dry_run: bool = False,
    incremental: bool = True,
    verbose: bool = False,
    broadcast: bool = False,
    target: str | None = None,
    prune: bool = False,
    path_guids: dict[str, str | None] | None = None,
    app=None,
    write_manifests: bool = False,
) -> dict[str, int]:
    """In-process populator entry.

    Caller supplies an already-built ``GalaxyAppConfiguration``, so
    in-process callers don't pay the config-load cost a second time.

    ``parallel`` sizes both worker pools — the discovery existence checks and
    the parse/store workers. It defaults to ``1`` for the in-process callers
    (a boot or install populates a handful of files); the CLI overrides via
    ``populate_store(config_file, parallel=...)`` for full-tree scans.

    ``paths`` semantics:

    - ``paths=None`` (default): full scan. Every discovered tool gets
      indexed; the index is **replaced** per writable store.
    - ``paths=[...]``: partial scan restricted to the listed paths. The
      existing index for each store is loaded, the entries for the matched
      paths are added/replaces, and the merged result is written back.
      Other entries are untouched.

    ``prune=True`` forces full-scan replacement even when ``paths`` is set,
    matching :func:`reconcile_index`.

    ``broadcast=True`` sends a ``reload_tool_source_cache`` control task
    after every store write succeeds, so peer Galaxy processes refresh
    their cached index. Shed-install and ``reset_shed_tools`` set this.
    Pass ``app`` to route in-process broadcasts through ``send_control_task``,
    which declares dynamic per-process queues for the SQLAlchemy transport.
    """
    log.info("Building tool source stores...")
    conf_to_store = conf_to_store_map(config)
    stores = _build_stores(config, conf_to_store)

    if target is not None:
        if target not in stores:
            raise RuntimeError(f"--target {target!r} not found; available: {sorted(stores.keys())}")
        if stores[target].read_only:
            raise ReadOnlyStoreError(f"--target store {target!r} is read-only")

    writable_names = {n for n, s in stores.items() if not s.read_only}
    if target is not None:
        writable_names &= {target}
    skipped_read_only = [n for n, s in stores.items() if s.read_only]
    if skipped_read_only:
        log.info(f"Skipping read-only stores: {skipped_read_only}")
    log.info(f"Writable target stores: {sorted(writable_names)}")

    # Capture freshness tokens before the tree walk: a tree that changes
    # while we scan it must read as stale on the next boot, never as fresh.
    freshness_tokens = {name: stores[name].compute_freshness_token() for name in sorted(writable_names)}

    log.info("Discovering tools from configuration...")

    stats = {"processed": 0, "stored": 0, "skipped": 0, "unchanged": 0, "errors": 0}

    # Converters route to the default store, so enumerate them whenever this
    # run writes it — a full ``--target __default__`` rebuild that skipped
    # them would drop them from the index. Other targeted populates never
    # write them and would otherwise pay to load the datatypes registry.
    include_converters = DEFAULT_STORE_NAME in writable_names
    if include_converters:
        try:
            _ensure_datatypes_registry(config)
        except Exception as e:
            # A full rebuild without converters would drop them from the
            # index; a partial populate only needs them for converter paths.
            if paths is None or prune:
                raise
            log.warning("Could not build a datatypes registry to enumerate converters: %s", e)
    # Walk only confs routed to a store this run writes: the per-tool
    # existence checks are the expensive part of discovery on network
    # filesystems, and tools routed elsewhere (read-only stores, stores
    # outside --target) would be dropped right after anyway. Bundled tools
    # route to the default store, so their walk follows the same gate.
    writable_confs = {conf for conf, name in conf_to_store.items() if name in writable_names}
    default_writable = DEFAULT_STORE_NAME in writable_names
    paths_set = {str(p) for p in paths} if paths is not None else None
    # ``parallel`` governs both pools: the discovery existence checks here and
    # the parse/store workers below.
    discovered_tools = list(
        discover_tools(
            config,
            include_bundled=default_writable,
            include_converters=include_converters,
            parallel=parallel,
            only_confs=writable_confs,
            only_paths=paths_set,
        )
    )

    # Bundled tools use the bundled sentinel; those go to the default store.
    tool_specs: list[tuple[DiscoveredTool, str]] = []
    for d in discovered_tools:
        store_name = conf_to_store.get(d.tool_conf, DEFAULT_STORE_NAME)
        if store_name not in writable_names:
            # hidden-lib / data-manager tools when the default store is
            # outside --target — small local families discovery still walks.
            continue
        tool_specs.append((d, store_name))

    # A conf routed to a read-only store can list tools that store does not
    # hold: shed installs since it was published. The default store takes
    # them, with their conf context, because the cached toolbox builds its
    # panel from index placements: an ad-hoc entry keeps a tool out of the
    # panel, and a full populate that skipped them would drop them from the
    # index. Confs whose store is unavailable are skipped: the cached toolbox
    # refuses to load without that store's index.
    if default_writable:
        # Several confs can route to one read-only store; list its paths once.
        # None marks a store whose listing failed.
        published_paths_by_store: dict[str, set[str] | None] = {}
        for conf, store_name in conf_to_store.items():
            store = stores.get(store_name)
            if store is None or not store.read_only or isinstance(store, UnavailableToolSourceStore):
                continue
            if store_name not in published_paths_by_store:
                try:
                    published_paths_by_store[store_name] = store.list_source_paths()
                except Exception as e:
                    # Boot runs a full populate, and the eager toolbox loads
                    # these confs without the store, so this never fails it.
                    log.warning(
                        "Skipping tools of %s missing from read-only store %s: %s",
                        ", ".join(c for c, name in conf_to_store.items() if name == store_name),
                        store_name,
                        e,
                    )
                    published_paths_by_store[store_name] = None
            published_paths = published_paths_by_store[store_name]
            if published_paths is None:
                continue
            for d in discover_tools_from_config(
                conf,
                config.tool_path,
                config.enable_beta_tool_formats,
                parallel=parallel,
                only_paths=paths_set,
                exclude_paths=published_paths,
            ):
                discovered_tools.append(d)
                tool_specs.append((d, DEFAULT_STORE_NAME))

    log.info(f"Found {len(discovered_tools)} tool files; routing {len(tool_specs)} to writable stores")

    if paths_set is not None:
        tool_specs = [(d, n) for d, n in tool_specs if d.path in paths_set]
        # Requested paths the conf walk can't reach — a freshly cloned shed
        # repository whose conf entry isn't persisted yet (metadata
        # generation loads its tools first), or any other ad-hoc load.
        # Synthesize their DiscoveredTool so partial populates index them
        # before the conf catches up; the next conf-driven populate
        # overwrites these entries with full conf context.
        covered = {d.path for d, _ in tool_specs}
        if DEFAULT_STORE_NAME in writable_names:
            for p in sorted(paths_set - covered):
                if not Path(p).exists():
                    continue
                guid = (path_guids or {}).get(p)
                tool_specs.append(
                    (
                        DiscoveredTool(
                            path=p,
                            tool_conf=ADHOC_TOOL_CONF,
                            tool_path=None,
                            in_panel=False,
                            guid=guid,
                            is_shed_tool=guid is not None,
                        ),
                        DEFAULT_STORE_NAME,
                    )
                )
        log.info(f"Restricted to {len(tool_specs)} tools matching {len(paths_set)} requested path(s)")

    if pattern:
        tool_specs = [(d, n) for d, n in tool_specs if pattern in d.path]
        log.info(f"Filtered to {len(tool_specs)} tools matching '{pattern}'")

    # Read-only stores are trusted as published; only stores this run writes are patched.
    tool_patches = tool_patch_database_from_config(config)
    patch_counts_at_start = tool_patches.state_counts() if tool_patches else None

    # Incremental fast path: ``process_tool`` (below, in parallel) compares each
    # tool file's raw md5 — the hash the eager ToolCache uses for reload
    # detection — against the hash recorded on its prior index entry. A
    # byte-identical file can't have changed, so its entry is carried forward
    # and the expensive macro-expanding parse is skipped. Requiring an existing
    # entry means an empty or missing index can never blank the store; ``prune``
    # forces a from-scratch re-parse. The hash lives on the index entry (rebuilt
    # every run), so it persists whether a tool was stored or content-deduped.
    old_entry_by_path: dict[str, dict[str, ToolIndexEntry]] = {name: {} for name in writable_names}
    stored_hashes: dict[str, set[str]] = {name: set() for name in writable_names}
    if incremental and not prune:
        for name in writable_names:
            old_index = stores[name].load_index()
            if old_index is not None:
                for versions in old_index.entries_by_version.values():
                    for entry in versions.values():
                        if entry.source_path:
                            old_entry_by_path[name][entry.source_path] = entry
            # The carry-forward below must not trust the index alone: a wiped
            # or externally pruned store can keep a complete index whose rows
            # are gone, and carrying those entries would make every populate a
            # no-op forever. One SELECT per store keeps the fast path honest.
            stored_hashes[name] = set(stores[name].list_all())

    def process_tool(
        d: DiscoveredTool, store_name: str
    ) -> tuple[str, DiscoveredTool, str, StoredToolSource | None, Any | None, str | None]:
        """Process a single tool file with proper macro expansion.

        Returns ``(status, discovered, store_name, stored, tool_source, err)``.
        ``stored`` and ``tool_source`` are populated on ``stored`` and
        ``skipped`` so the post-walk index build can read them; ``error``
        and ``refused`` (a tool patch file Galaxy can't read) carry the
        message in the last slot.
        """
        path = d.path
        try:
            # Fast path: a byte-identical file carries its prior index entry
            # forward, skipping the macro-expanding parse below.
            hashed_at = datetime.now(UTC)
            file_hash = md5_hash_file(path)
            if incremental and not prune:
                old_entry = old_entry_by_path[store_name].get(path)
                if (
                    old_entry is not None
                    and file_hash
                    and old_entry.file_hash == file_hash
                    and old_entry.source_hash in stored_hashes[store_name]
                    and indexed_patch_is_current(tool_patches, old_entry, path)
                ):
                    return ("unchanged", d, store_name, None, None, None)

            # Galaxy's tool source parser handles macro expansion (XML) and
            # YAML user-tool / CWL parsing transparently; ``to_string`` then
            # serialises whatever the source class needs to round-trip.
            tool_source = apply_tool_patches(tool_patches, get_tool_source(config_file=path), d.guid, path)
            expanded_content = tool_source.to_string()
            content_hash = compute_hash(expanded_content)
            target_store = stores[store_name]

            stored = StoredToolSource(
                hash=content_hash,
                tool_source_class=type(tool_source).__name__,
                raw_source=expanded_content,
                # Shed tools are keyed by guid everywhere downstream: the
                # index entry, ``get_by_tool_id``, and the materialise path
                # (``_create_tool_from_stored_source`` passes a guid-shaped
                # ``tool_id`` to the Tool constructor).
                tool_id=d.guid or tool_source.parse_id(),
                tool_version=tool_source.parse_version(),
                tool_dir=str(Path(path).parent),
                source_path=str(path),
                stored_at=hashed_at,
                # Raw file md5 for the fast path; carried onto the index entry.
                metadata={"file_hash": file_hash},
            )

            if incremental:
                # Skip only when this *path* is already stored with this
                # content. A bare content-hash check is wrong: distinct files
                # can expand to identical content, and skipping the second
                # one would leave its path unresolvable (the row keeps the
                # first writer's ``source_path``).
                prior = target_store.get_by_source_path(str(path))
                if prior is not None and prior.hash == content_hash:
                    return ("skipped", d, store_name, stored, tool_source, None)

            if not dry_run:
                target_store.store(stored)
            return ("stored", d, store_name, stored, tool_source, None)
        except UnreadableToolPatchError as e:
            log.error("%s", e)
            # The cached toolbox doesn't load a tool without an index entry, so nothing else tells admins.
            global_tool_errors.add_error(path, "Tool XML parsing", e)
            return ("refused", d, store_name, None, None, str(e))
        except Exception as e:
            log.error(f"Error processing {path}: {e}")
            return ("error", d, store_name, None, None, str(e))

    log.info(f"Processing {len(tool_specs)} tools with {parallel} workers...")

    # Per-store index inputs in discovery (conf document) order — a
    # carried-forward entry for unchanged tools, a parsed triple otherwise.
    # One ordered stream matters: same-id twins are resolved by index
    # add-order, so consuming as_completed (thread timing) or adding carried
    # entries before parsed ones flips which twin wins ``entries[id]`` run to
    # run — changing its panel section in the search corpus even though no
    # input changed.
    index_inputs: dict[str, list[ToolIndexEntry | tuple[DiscoveredTool, StoredToolSource, Any]]] = {
        name: [] for name in writable_names
    }
    refused_paths: dict[str, set[str]] = {name: set() for name in writable_names}

    with ThreadPoolExecutor(max_workers=parallel) as executor:
        futures = [executor.submit(process_tool, d, n) for d, n in tool_specs]
        for future in futures:
            status, discovered, store_name, stored, tool_source, err = future.result()

            if status == "error":
                stats["errors"] += 1
            elif status == "refused":
                stats["errors"] += 1
                refused_paths[store_name].add(discovered.path)
            elif status == "unchanged":
                stats["unchanged"] += 1
                old_entry = old_entry_by_path[store_name].get(discovered.path)
                if old_entry is not None:
                    # The carried entry keeps the conf context of whichever
                    # reference wrote it — possibly an ad-hoc synthesis with
                    # no conf at all (an install's metadata generation loads
                    # cloned tools before the conf is written). The file's
                    # content hash can't reflect conf-level changes, so
                    # reconcile them from the current discovery: the section
                    # (a path referenced from several conf items, or moved
                    # between sections) and, for shed conf references, the
                    # repository coordinates.
                    updates: dict[str, Any] = {}
                    if (old_entry.panel_section_id, old_entry.panel_section_name) != (
                        discovered.section_id,
                        discovered.section_name,
                    ):
                        updates["panel_section_id"] = discovered.section_id
                        updates["panel_section_name"] = discovered.section_name
                    if old_entry.in_panel != discovered.in_panel:
                        updates["in_panel"] = discovered.in_panel
                    if discovered.guid is not None and (
                        old_entry.tool_shed,
                        old_entry.repository_name,
                        old_entry.repository_owner,
                        old_entry.changeset_revision,
                    ) != (
                        discovered.tool_shed,
                        discovered.repository_name,
                        discovered.repository_owner,
                        discovered.installed_changeset_revision,
                    ):
                        updates.update(
                            tool_shed=discovered.tool_shed,
                            repository_name=discovered.repository_name,
                            repository_owner=discovered.repository_owner,
                            changeset_revision=discovered.installed_changeset_revision,
                            is_local=False,
                        )
                    if updates:
                        old_entry = old_entry.model_copy(update=updates)
                    index_inputs[store_name].append(old_entry)
            elif status == "skipped":
                stats["skipped"] += 1
                if stored is not None and tool_source is not None:
                    index_inputs[store_name].append((discovered, stored, tool_source))
            else:
                stats["stored"] += 1
                if stored is not None and tool_source is not None:
                    index_inputs[store_name].append((discovered, stored, tool_source))

            stats["processed"] += 1

            if verbose or status in ("error", "refused"):
                log.info(f"{status}: {discovered.path}{' — ' + err if err else ''}")

    log.info(f"Population complete: {stats}")
    if tool_patches is not None:
        log.info("%s (this populate)", tool_patches.summary(since=patch_counts_at_start))

    if not dry_run:
        # Build / update the ToolIndex per writable store from this run's
        # parsed sources. Section metadata and conf-level labels/hidden are
        # already on each entry (build_index_entry_from_source threads them
        # off DiscoveredTool).
        full_scan = paths is None or prune
        biotools_metadata_source = get_galaxy_biotools_metadata_source(config)
        stats["indexes_written"] = 0
        for store_name in sorted(writable_names):
            previous_index = stores[store_name].load_index()
            new_entries: list[ToolIndexEntry] = []
            for index_input in index_inputs[store_name]:
                if isinstance(index_input, ToolIndexEntry):
                    # Unchanged tool: prior entry carried forward, no re-parse.
                    new_entries.append(index_input)
                    continue
                d, stored, tool_source = index_input
                new_entry = build_index_entry_from_source(d, stored, tool_source, biotools_metadata_source)
                if new_entry is None:
                    # The tool is left out of the index, so a consumer of this store
                    # won't load it: report it like a parse failure.
                    stats["errors"] += 1
                    continue
                new_entries.append(new_entry)
            if full_scan:
                # Replace the index entirely from this run's discoveries.
                index = ToolIndex()
            else:
                # Partial update: load the existing index, then add/replace
                # entries for the paths we just rescanned. Anything else
                # stays as-is (use reconcile_index for full prune).
                index = previous_index or ToolIndex()
                # A rescanned file defines exactly the entries just built for
                # it; versions it used to define (an in-place version bump)
                # would otherwise stay indexed and materialise the old source.
                # A refused file defines none, so the entry from before it was refused isn't served.
                rescanned_paths = {entry.source_path for entry in new_entries if entry.source_path}
                rescanned_paths |= refused_paths[store_name]
                rebuilt_keys = {(entry.id, entry.version or "") for entry in new_entries}
                superseded = [
                    (tool_id, version)
                    for tool_id, versions in index.entries_by_version.items()
                    for version, entry in versions.items()
                    if entry.source_path in rescanned_paths and (tool_id, version) not in rebuilt_keys
                ]
                if previous_index is not None and not superseded and all(index.holds(entry) for entry in new_entries):
                    # Every process reloads the index after a write, so a
                    # rescan that changed nothing (a metadata reset) skips it.
                    continue
                rebuilt_ids = {tool_id for tool_id, _ in rebuilt_keys}
                for tool_id, version in superseded:
                    index.remove_version(tool_id, version, keep_placements=tool_id in rebuilt_ids)
            for entry in new_entries:
                # A rescan is the newer truth for its files and for shed
                # revisions; a local twin at another path still defers to
                # the configured entry (see ``ToolIndex.add_entry``).
                index.add_entry(entry, new_placements_first=not full_scan, supersede=not full_scan)
            if full_scan and previous_index is not None and previous_index.panel_items:
                # The placements list is the panel's ordering memory — the
                # role integrated_tool_panel.xml plays for the eager toolbox.
                # A shed install inserts its tool at the head of its section
                # (mirroring the eager runtime insert); a later full rebuild
                # must not reset that to conf order.
                index.panel_items = _merge_panel_order(previous_index.panel_items, index.panel_items)
                index.rebuild_panel_projections()
            index.freshness_token = freshness_tokens.get(store_name)
            index.tool_patch_collections = tool_patches.collections_summary() if tool_patches else None
            try:
                stores[store_name].store_index(index)
                log.info(
                    "Persisted ToolIndex for store %s (%d entries, mode=%s)",
                    store_name,
                    len(index.entries),
                    "full" if full_scan else "partial",
                )
            except Exception as e:
                log.error("store_index for %s raised: %s", store_name, e)
                if write_manifests:
                    raise
                continue
            stats["indexes_written"] += 1
            if write_manifests:
                store_url = stores[store_name].manifest_url
                if store_url is None:
                    log.info("Skipping manifest for non-file store %s", store_name)
                else:
                    manifest_path = write_manifest(store_url, build_manifest(store_name, index))
                    if manifest_path is None:
                        log.info("Skipping manifest for non-file SQLite store %s", store_name)
                    else:
                        log.info("Wrote tool source store manifest for %s to %s", store_name, manifest_path)
        if broadcast and stats["indexes_written"]:
            # Tell peer Galaxy processes to drop their cached index so the
            # next request reloads what we just wrote.
            _broadcast_reload(config, app)

    return stats


def populate_store_inline(
    config: GalaxyAppConfiguration,
    *,
    paths: list[str] | None = None,
    pattern: str | None = None,
    parallel: int = 1,
    dry_run: bool = False,
    incremental: bool = True,
    verbose: bool = False,
    broadcast: bool = False,
    target: str | None = None,
    prune: bool = False,
    path_guids: dict[str, str | None] | None = None,
    app=None,
    write_manifests: bool = False,
) -> dict[str, int]:
    """Populate a store, serialized with toolbox mutations in this process.

    Discovery and the eventual index write are one transaction with respect to
    in-process installs, uninstalls, and toolbox replacement. Without this lock
    a populator can discover a shed tool before its conf entry is removed, then
    commit that stale snapshot after ``remove_index_entry`` and resurrect the
    uninstalled tool.
    """

    def populate() -> dict[str, int]:
        return _populate_store_inline_unlocked(
            config,
            paths=paths,
            pattern=pattern,
            parallel=parallel,
            dry_run=dry_run,
            incremental=incremental,
            verbose=verbose,
            broadcast=broadcast,
            target=target,
            prune=prune,
            path_guids=path_guids,
            app=app,
            write_manifests=write_manifests,
        )

    if app is None:
        return populate()
    with app._toolbox_lock:
        return populate()


def populate_for_paths(
    config: GalaxyAppConfiguration,
    paths: list[str],
    *,
    path_guids: dict[str, str | None] | None = None,
    incremental: bool = True,
    app=None,
) -> dict[str, int]:
    """Partial-update populator entry for shed installs.

    Restricts the scan to ``paths`` (typically the freshly-written tool
    files of a newly-installed repository), adds/replaces their index
    entries, and broadcasts ``reload_tool_source_cache`` so peer Galaxy
    processes pick up the new tools. ``path_guids`` supplies the guid for
    paths that no persisted conf covers yet (install-time metadata
    generation), so the ad-hoc entries are keyed like their eventual
    conf-driven replacements. ``incremental=False`` parses every path even
    when the file is byte-identical to its indexed version, which catches
    changes made only in the macro files it imports. Pass ``app`` so reload
    broadcasts reach peers on the SQLAlchemy transport.
    """
    return populate_store_inline(
        config,
        paths=paths,
        incremental=incremental,
        broadcast=True,
        path_guids=path_guids,
        app=app,
    )


def reconcile_index(
    config: GalaxyAppConfiguration,
    *,
    app=None,
) -> dict[str, int]:
    """Full prune-enabled scan; used by ``reset_shed_tools``.

    Walks every config-discovered tool and replaces the index per writable
    store with the result. Anything previously indexed that no longer has a
    matching ``<tool>`` entry in any conf is dropped. Broadcasts
    ``reload_tool_source_cache`` so peer processes drop their stale view.
    Pass ``app`` so reload broadcasts reach peers on the SQLAlchemy transport.
    """
    return populate_store_inline(
        config,
        paths=None,
        prune=True,
        broadcast=True,
        app=app,
    )


def watch_mode(
    config_file: str,
    use_polling: bool = False,
    verbose: bool = False,
) -> int:
    """
    Run in watch mode, monitoring tool directories for changes.

    Args:
        config_file: Path to Galaxy configuration file.
        use_polling: Use polling observer (for network filesystems).
        verbose: Enable verbose logging.
    """
    log.info("Loading Galaxy configuration...")
    properties = load_app_properties(config_file=config_file, config_section="galaxy")
    config = GalaxyAppConfiguration(**properties)

    log.info("Building tool source store...")

    store = build_tool_source_store(config)

    # Determine directories to watch from tool configurations
    tools_dirs_set: set[Path] = set()
    for discovered in discover_tools(config, include_bundled=True):
        tool_dir = Path(discovered.tool_path) if discovered.tool_path else None
        if tool_dir and tool_dir.exists():
            tools_dirs_set.add(tool_dir)

    tools_dirs = list(tools_dirs_set)

    if not tools_dirs:
        log.error("No tool directories found to watch")
        return 1

    log.info(f"Will watch {len(tools_dirs)} tool directories")

    watcher = ToolFileWatcher(
        config=config,
        store=store,
        tools_dirs=tools_dirs,
        use_polling=use_polling,
        verbose=verbose,
        write_manifests=True,
    )

    # Handle shutdown signals
    def signal_handler(signum: int, frame: FrameType | None) -> None:
        log.info(f"Received signal {signum}, shutting down...")
        watcher.shutdown()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    if not watcher.start():
        return 1

    log.info("Watching for tool file changes. Press Ctrl+C to stop.")
    watcher.wait()

    return 0


def main() -> NoReturn:
    """CLI entry point. Invoked by ``scripts/tool_source/populate_store.py``."""
    parser = argparse.ArgumentParser(description="Populate tool source store from Galaxy toolbox")
    parser.add_argument("--config", "-c", required=True, help="Galaxy configuration file")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be stored")
    store_mode = parser.add_mutually_exclusive_group()
    store_mode.add_argument(
        "--incremental",
        action="store_true",
        default=True,
        help=(
            "Default. Skip re-storing tool sources whose content is unchanged. "
            "Discovery, parsing, and the index/search rebuild still run every "
            "time, so a re-run is not a no-op."
        ),
    )
    store_mode.add_argument("--full", action="store_true", help="Re-store every tool source, even unchanged ones")
    parser.add_argument("--tool-id", help="Tool ID pattern filter")
    parser.add_argument(
        "--parallel",
        "-j",
        type=int,
        default=4,
        help=(
            "Worker count for both discovery existence checks and tool "
            "parsing/storing. Raise (e.g. 16) on network filesystems like CVMFS."
        ),
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose output")
    parser.add_argument("--rebuild-index", action="store_true", help="Rebuild index after population")
    parser.add_argument(
        "--target",
        help=(
            "Restrict population to a single named store from tool_source_stores "
            "(or '__default__' for the default). Without this, every writable "
            "store is populated."
        ),
    )
    parser.add_argument(
        "--tool-patch-path",
        action="append",
        dest="tool_patch_paths",
        help=(
            "Tool patch collection to apply (repeatable, in order); replaces the "
            "config's tool_patch_paths. Pass 'builtin' for the bundled collection."
        ),
    )
    parser.add_argument(
        "--watch", "-w", action="store_true", help="Watch for file changes and send reload notifications"
    )
    parser.add_argument(
        "--watch-polling", action="store_true", help="Use polling observer for watch mode (for network filesystems)"
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    if args.watch:
        sys.exit(
            watch_mode(
                config_file=args.config,
                use_polling=args.watch_polling,
                verbose=args.verbose,
            )
        )
    else:
        stats = populate_store(
            config_file=args.config,
            dry_run=args.dry_run,
            incremental=not args.full,
            pattern=args.tool_id,
            parallel=args.parallel,
            verbose=args.verbose,
            rebuild_index=args.rebuild_index,
            target=args.target,
            tool_patch_paths=args.tool_patch_paths,
        )

        sys.exit(1 if stats["errors"] > 0 else 0)
