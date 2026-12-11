Tool Source Storage Architecture
================================

This document describes the architecture of the tool source storage subsystem:
the store backends, the populator, and the index they build. For operator-facing
setup and configuration, see :doc:`/admin/tool_source_storage`.

The ``CachedToolBox`` consumes this store to load tools on demand; it is
documented below alongside the storage layer it builds on.

Goals
-----

The traditional ``ToolBox`` parses every tool XML at startup, builds full
``Tool`` objects, and keeps them all in memory. With thousands of tools that
scales poorly: slow boot, large per-process RSS, and expensive worker reloads.

The tool source storage subsystem moves that parsing work out of the request
path:

- A separate process (``populate_store.py``) parses tools once and persists
  the canonical, macro-expanded source plus a lightweight metadata index.
- The store and index are laid out so a consumer can load only the index at
  startup and materialize ``Tool`` objects on demand, instead of parsing the
  full tree in-process. That consumer is the ``CachedToolBox``.
- Batch endpoints (``/api/tools``, ``/api/tools/tests_summary``,
  ``/api/tool_panels`` …) answer from the index instead of iterating the
  full toolbox.

Data Model
----------

Two persistence concepts:

**StoredToolSource** — the canonical macro-expanded XML/YAML for a tool,
keyed by SHA-256 of the expanded content. Multiple versions of the same
``tool_id`` coexist as separate hashes. The store keeps its own schema in a
standalone database (a SQLite file by default, any SQLAlchemy URL for shared
deployments) — deliberately outside Galaxy's database: the store is a
rebuildable cache and does not participate in Galaxy's migrations or session
lifecycle.

**ToolIndex** — a Pydantic model containing one default ``ToolIndexEntry`` per tool
plus its versioned and panel-placement projections,
holding everything a store consumer needs (id, name, description, panel section,
labels, EDAM, requirements, container info, test counts, hidden/disabled,
shed metadata). The index is serialized and gzip-compressed as a blob.

The schema is auto-created on first open; ``tool_index`` holds a single
row per index version.

Bundle Compatibility Contract
-----------------------------

The SQLite layout, stored source serialization, and index payload evolve
independently. A published bundle therefore carries a JSON sidecar with a
version for each format, an overall compatibility cohort, the exact index
schema hash, producer identity, capabilities, and a content-derived tool
snapshot digest. It is both a publisher/CI contract and the consumer-side
selection contract for named stores configured with
``external_store_directory``. Normal URL stores never read a manifest.

Compatibility changes follow these rules:

- Adding optional/defaultable index data is a minor change. Older readers
  ignore unknown fields. When readers rely on the new data, or the populator
  now fills an existing field differently, add a capability to
  ``INDEX_CAPABILITIES`` in ``tools/source_store/index.py``: a reader
  requires every capability it knows, so it rejects an index built without
  the data (and the populator re-parses every tool, which an incremental
  build otherwise skips for unchanged files) rather than serving stale data.
  ``test_index_schema.py`` pins the schema hash so that every model change
  prompts this decision.
- Required index fields, removals or renames, type changes and changed
  projection semantics are major index changes: bump
  ``INDEX_SCHEMA_REVISION``, the major part of the ``tool_index`` format.
  SQLite table changes and incompatible stored-source changes increment the
  cohort. Either way, publish a parallel bundle, and never make a major change
  on a release branch. ``test_index_schema.py`` compares the model with a
  snapshot of its revision's schema and fails on a change that needs a bump.
- The exact index schema hash is a diagnostic fingerprint and is not
  compared: it changes with any model edit, field descriptions included.
  Indexes stamped only with a hash, by Galaxy releases that matched bundles
  on it, are read when the hash is one of a released revision 1 model.

For every supported cohort, CI should exercise both an older producer with a
newer consumer and a newer producer with an older consumer. Cover index-backed
batch APIs, exact-version lookup, XML/YAML materialization, and the clean eager
fallback for an incompatible read-only index. Before changing any format,
classify the change, update its version/capability, rebuild with ``--full``,
and retain the previous immutable cohort until its consumers leave support.

The standalone populator writes ``<database>.manifest.json`` after a
successful SQLite index commit. The snapshot digest covers stable tool/source
identity and deliberately excludes build timestamps, so an unchanged
incremental run has the same snapshot identity. The write uses a temporary
file and atomic rename; an incomplete sidecar is a population failure.

At application startup, the named-store factory scans sidecars one directory
below a configured ``external_store_directory``. A candidate is eligible only when its
manifest version, cohort, stable store alias and database/source/index formats
match the running Galaxy, and it advertises every capability the running Galaxy
requires. A bundle built by another Galaxy of the same index revision, older
or newer, is eligible. Bundles built with the running Galaxy's index schema
hash win; among those, or among the others when none has that hash, the newest
eligible ``built_at`` wins, with path ordering as a deterministic tie-breaker.
No-match and malformed-manifest cases produce an unavailable read-only member,
and the cached toolbox refuses to load (Galaxy does not start). Do not relax
this gate without also teaching the relevant readers to handle the newly
accepted format.

Backend Abstraction
-------------------

``ToolSourceStore`` (in ``tools/source_store/interface.py``) is an ABC defining:

- ``store/get/exists/delete/list_all/get_by_tool_id/count`` — per-tool source
  operations, all keyed by content hash.
- ``store_index/load_index/update_index_entry`` — index operations.
- ``get_stats()`` — backend-specific stats (count, size, backend name).

``build_tool_source_store(config)`` is the only entry point used
by Galaxy. It builds the default store from
``config.tool_source_database_connection`` and uses the same SQLAlchemy-backed
store implementation for all configured URIs. The store is only built when
``use_cached_toolbox`` is enabled — default deployments never initialize it.
``ConfigurationError`` is raised for missing required settings and is allowed
to propagate up so misconfiguration fails fast at startup.

The ABC defines a ``read_only: bool`` class attribute (default ``False``).
``ReadOnlyStoreError`` is raised by mutating methods of stores that opted
in. The populator, watch reload, and composite all consult this flag to
route around read-only members rather than crashing.

Per-conf composition
^^^^^^^^^^^^^^^^^^^^

If any tool_conf carries a top-level ``store="..."`` attribute (XML root)
or ``store: ...`` key (YAML), ``build_tool_source_store`` instantiates
the referenced named stores from ``config.tool_source_stores`` and wraps
them with the writable default in a :class:`CompositeToolSourceStore`.

The composite implements the same ``ToolSourceStore`` interface, so store
consumers stay completely unaware of the multi-store layout:

- **Reads** iterate ``[per-conf members..., default]`` in order; first
  hit wins. ``count`` and ``list_all`` dedupe across members.
- **Writes** always land on the designated default. The default may not
  itself be ``read_only``; that's enforced at construction.
- ``load_index()`` calls each member's ``load_index()`` and folds the
  entries into a single :class:`ToolIndex`. Earlier members shadow later
  ones on tool-id collisions; ``by_section`` is unioned; ``built_at``
  takes the most recent value.
- ``invalidate_index_cache()`` fans out so a single Kombu reload hits
  every member.
- ``store_to(name, ...)`` lets the populator address a specific member by
  name without going through composite write routing.

When no tool_conf opts in, ``build_tool_source_store`` returns the
default store directly — the composite path is zero-cost for the common
case.

The ``sqlalchemy`` backend (``sqlalchemy.py``) was added to make this
useful for CVMFS: a single self-contained ``.sqlite`` file, opened with
its own SQLAlchemy ``MetaData`` (independent of ``galaxy.model``) so the
file is portable, and openable with a SQLite URI such as
``sqlite:///file:/cvmfs/example.org/tools/sources.sqlite?mode=ro&uri=true``
for read-only mounts. Despite the name, the backend is not sqlite-specific -
pass any SQLAlchemy URL (Postgres, MySQL, ...). Auto schema creation runs on
first open; on remote backends operators may prefer to manage migrations
explicitly.

Per-conf populator routing
^^^^^^^^^^^^^^^^^^^^^^^^^^

``scripts/tool_source/populate_store.py`` is per-conf aware. It reads
``parse_store_name()`` for each tool_conf, builds every named store plus
the default, and routes each ``DiscoveredTool.path`` to the store its
conf points at. By default it populates *every* writable store in one
run; ``--target NAME`` restricts to a single store and raises
``ReadOnlyStoreError`` if that store is read-only. Tools whose target is
read-only in default mode are silently skipped (the bundle is treated as
authoritative for those entries).

CachedToolBox
-----------

``CachedToolBox`` extends ``ToolBox`` rather than reimplementing it, so the rest
of Galaxy can keep using the same ``trans.app.toolbox`` interface. The key
override is ``_init_tools_from_configs``:

1. It loads the persistent ``ToolIndex`` from the store. If the index does
   not cover every tool the configs reference (fresh checkout, new conf
   entry, wiped store), the populator runs in-process to fill the gap —
   it is content-addressed and idempotent, so re-runs on a warm store only
   touch new rows.
2. It then delegates to the eager conf walk. Every ``<tool>`` the walk
   loads lands in ``create_tool``, where indexed sources short-circuit to a
   ``CachedTool`` stub instead of parsing; the panel, ``_tools_by_id``, and
   lineage bookkeeping are all built by the unmodified upstream pipeline
   operating on stubs.

Full ``Tool`` objects are built on demand and kept in an ``LRUCache`` of
``cached_toolbox_cache_size`` entries (default 500). Cache hits and misses are
guarded by an ``RLock`` for thread safety.

Opting in is explicit: only ``use_cached_toolbox: true`` activates the cached
toolbox. A populated store on its own (e.g. brought in by a per-conf
``store="..."`` attribute) does not flip a default deployment to cached-toolbox mode.

Discovery
---------

``galaxy.tools.source_store.discover.discover_tools`` walks tool config files
and yields ``DiscoveredTool`` records without booting a full ``ToolBox``. It is
used by:

- the populator to find tools to parse and store.
- watch mode to know which directories to monitor.
- callers that compare on-disk confs against the indexed tool set.

It also walks ``data_manager_conf``/``shed_data_manager_conf`` and the
datatype converters so data-manager and converter tools — loaded post-boot
outside any tool_conf — still land in the index.

Pulling discovery out of ``ToolBox`` was deliberate: the populator must run
*without* a full app (or even a running Galaxy), and the watch mode must run in
a long-lived loop with no Galaxy process at all.

Population Script
-----------------

``scripts/tool_source/populate_store.py`` is a thin CLI wrapper over
``galaxy.tools.source_store.populator.main``. It loads only the Galaxy
config and calls ``build_tool_source_store(config)``. Converter discovery builds
the datatypes registry, but the standalone process does not initialize the Galaxy
model. Tools are parsed in a
``ThreadPoolExecutor`` (``--parallel``, default 4 workers); each tool is
matched to its source path and carried forward when its raw file hash is unchanged
(``--incremental``, the default). Once the JSON index is committed the
rendered cached toolbox builds one Whoosh corpus per panel view from the
merged ``ToolIndex`` and that view's in-memory membership.

Watch mode (``--watch``) uses ``watchdog`` to monitor every directory yielded
by ``discover_tools``. File events are debounced (default 2 s), the changed
files are re-parsed, the store is updated, and a single
``reload_tool_source_cache`` Kombu control task is published on the Galaxy
exchange. ``--watch-polling`` switches to ``PollingObserver`` for
NFS/CVMFS/network filesystems where inotify is unreliable.

The populator broadcasts ``reload_tool_source_cache`` so peers invalidate
their toolbox and store indexes. Reload evicts materialised tools whose source
hash changed; unchanged tools stay cached.

Batch Endpoint Integration
--------------------------

``ToolsService`` (``services/tools.py``) serves the batch endpoints without
materialising tools:

- ``list_tools`` (flat and panel) goes through ``AbstractToolBox.to_dict``
  in both modes — the per-user ``FilterFactory`` pass runs as in eager mode,
  and ``get_tool_to_dict`` serves ``CachedTool`` stubs from their index
  entries.
- ``search_tools`` queries the ``app.toolbox_search`` singleton
  (``CachedToolboxSearch`` in cached-toolbox mode); hits are resolved against registered
  stubs via ``CachedToolBox.resolve_search_hit`` with a per-hit access check.
- ``get_tests_summary`` and ``get_all_requirements`` answer from
  ``ToolIndex`` entries when the cached toolbox is active, and iterate the toolbox
  otherwise.

``CachedToolboxSearch`` (``tools/search/__init__.py``) builds and queries one
Whoosh index for each rendered panel view. Membership is read directly from
the toolbox and is not persisted in ``ToolIndex``. Eager and cached search use
the same document normalization, fields, boosts, scoring, and 20,000-character
help-text bound, so the same panel corpus produces the same ordered results.
Named-store tools participate through the merged runtime index.

App Wiring
----------

``galaxy.app.UniverseApplication.__init__`` calls
``_init_tool_source_store`` early and registers the result as a singleton
under ``ToolSourceStore``. The toolbox is then chosen based on
``use_cached_toolbox``. The store is exposed as ``app.tool_source_store`` and is
``Optional`` only to satisfy type checkers — in practice the build either
succeeds or raises ``ConfigurationError``.

Design Notes
------------

**Why a separate index instead of always querying the store?** A consumer
needs O(N) access to N entries; doing that against the backing store on every
request is a latency hit. Keeping the index in-process and only paying for
invalidation on reload is the better tradeoff.

**Why an out-of-process populator?** Parsing tools and computing macro
expansions is expensive and shouldn't block worker startup. Keeping the
populator separate also lets it run on a single host while many web workers
share the resulting store.

**Why hash-keyed storage?** Content-addressed storage gives us cheap
deduplication across versions and shed installations, and idempotent
incremental updates: re-running the populator over an unchanged tree is
effectively a no-op.

Testing
-------

Tests cover backend contracts, discovery and population, per-view search
parity, lazy API behavior, store recovery, and selected integration workflows
under both eager and cached toolboxes.
