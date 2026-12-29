"""Tests for the populate_store.py script.

These tests cover the core functionality of the tool source population script,
including hash computation, file watching, and store updates.

Following test guidelines:
- Fakes over mocks where practical
- State verification over call count assertions
- Real objects with constraints (temp files, fake stores)
"""

import hashlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import (
    Any,
)

import pytest

# Add Galaxy lib to path for imports
galaxy_root = Path(__file__).parent.parent.parent.parent.parent
import sys

sys.path.insert(0, str(galaxy_root / "lib"))

from galaxy.app_unittest_utils.tool_source_support import populate_config
from galaxy.config import GalaxyAppConfiguration
from galaxy.tool_util.unittest_utils.tool_patches import (
    replace_text_op,
    security_patch,
    write_collection,
)
from galaxy.tools.evaluation import ToolErrorLog
from galaxy.tools.source_store import (
    discover,
    populator,
)
from galaxy.tools.source_store.discover import discover_tools as actual_discover_tools
from galaxy.tools.source_store.factory import _build_default_store
from galaxy.tools.source_store.freshness import tool_confs_token
from galaxy.tools.source_store.manifest import build_manifest
from galaxy.tools.source_store.populator import (
    compute_hash,
    DEFAULT_STORE_NAME,
    populate_store_inline,
    send_reload_notification,
    ToolFileWatcher,
)
from galaxy.tools.source_store.sqlalchemy import SqlAlchemyToolSourceStore

# --- Fakes for testing ---


class FakeToolSourceStore:
    """In-memory fake implementation of a tool source store."""

    def __init__(self):
        self.stored_sources: dict[str, Any] = {}
        self.store_calls: list[Any] = []

    def exists(self, hash_key: str) -> bool:
        return hash_key in self.stored_sources

    def store(self, source) -> None:
        self.stored_sources[source.hash] = source
        self.store_calls.append(source)

    def get(self, hash_key: str) -> Any | None:
        return self.stored_sources.get(hash_key)

    @property
    def count(self) -> int:
        return len(self.stored_sources)


@dataclass
class FakeTool:
    """Minimal tool representation for testing iter_tool_sources."""

    version: str
    tool_source: object = None
    tool_dir: str = "/fake/path"


class FakeToolbox:
    """Minimal toolbox representation for testing."""

    def __init__(self, tools: dict[str, FakeTool]):
        self._tools_by_id = tools


@dataclass
class FakeConfig:
    """Minimal config for testing."""

    amqp_internal_connection: str | None = None
    database_connection: str = "sqlite:///:memory:"


def _tool_xml(tool_id: str, *, name: str | None = None, version: str = "1.0", command: str = "echo") -> str:
    return (
        f'<tool id="{tool_id}" name="{name or tool_id}" version="{version}" profile="21.09">'
        f"<command>{command}</command></tool>"
    )


def _write_tool(path: Path, tool_id: str, **kwds: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_tool_xml(tool_id, **kwds))
    return path


def _write_tool_conf(path: Path, tools_dir: Path, items: str = "") -> Path:
    path.write_text(f'<toolbox tool_path="{tools_dir}">{items}</toolbox>')
    return path


# --- Tests ---


class TestComputeHash:
    """Tests for the compute_hash function."""

    def test_returns_sha256_hex_digest(self):
        """Verify hash is valid SHA256 format."""
        result = compute_hash("any content")
        assert len(result) == 64
        assert all(c in "0123456789abcdef" for c in result)

    def test_deterministic_for_same_input(self):
        """Same input always produces same output."""
        content = "test content"
        assert compute_hash(content) == compute_hash(content)

    def test_different_inputs_produce_different_hashes(self):
        """Different content should produce different hashes."""
        assert compute_hash("content one") != compute_hash("content two")


class TestSendReloadNotification:
    """Tests for the send_reload_notification function."""

    def test_returns_false_when_no_amqp_url_configured(self):
        """Without AMQP URL, notification should fail gracefully."""
        config = FakeConfig(amqp_internal_connection=None)
        result = send_reload_notification(config)
        assert result is False


def _recording_notify(sink: list):
    """Build a fake notify callable that records every invocation in ``sink``.

    A plain lambda doesn't work here because ``list.append`` returns ``None``,
    which mypy's ``func-returns-value`` check rejects.
    """

    def notify(config: Any) -> bool:
        sink.append(config)
        return True

    return notify


def _recording_populate(sink: list):
    """Fake populate callable that records each call's kwargs in ``sink``."""

    def populate(config: Any, **kwargs: Any) -> dict:
        sink.append(kwargs)
        return {}

    return populate


class TestToolFileWatcher:
    """Tests for the ToolFileWatcher class."""

    def test_initialization_stores_config(self):
        """Watcher should store configuration parameters."""
        config = FakeConfig()
        store = FakeToolSourceStore()
        tools_dirs = [Path("/tmp/tools")]

        watcher = ToolFileWatcher(
            config=config,
            store=store,
            tools_dirs=tools_dirs,
            verbose=True,
        )

        assert watcher.config is config
        assert watcher.store is store
        assert watcher.tools_dirs == tools_dirs
        assert watcher.verbose is True

    def test_process_tool_file_ignores_non_tool_xml(self, tmp_path):
        """XML files without <tool> tag should be ignored."""
        store = FakeToolSourceStore()
        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=store,
            tools_dirs=[],
        )

        path = tmp_path / "not_a_tool.xml"
        path.write_text("<data>not a tool</data>")

        result = watcher._process_tool_file(str(path))

        assert result is False
        assert store.count == 0

    def test_process_tool_file_populates_changed_tool(self, tmp_path):
        calls: list = []
        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=FakeToolSourceStore(),
            tools_dirs=[],
            populate_callable=_recording_populate(calls),
        )

        path = _write_tool(tmp_path / "test_tool.xml", "test_tool", name="Test", command="echo hello")

        result = watcher._process_tool_file(str(path))

        assert result is True
        assert len(calls) == 1
        assert calls[0]["paths"] == [str(path)]

    def test_process_tool_file_skips_unchanged_tool(self, tmp_path):
        """Tool already in store with same hash should be skipped."""
        store = FakeToolSourceStore()

        tool_content = _tool_xml("test_tool", name="Test", command="echo hello")
        content_hash = compute_hash(tool_content)

        # Pre-populate store with this hash
        store.stored_sources[content_hash] = "already stored"

        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=store,
            tools_dirs=[],
        )

        path = tmp_path / "test_tool.xml"
        path.write_text(tool_content)

        result = watcher._process_tool_file(str(path))

        assert result is False
        assert store.count == 1
        assert len(store.store_calls) == 0

    def test_process_tool_file_macro_repopulates_siblings(self, tmp_path):
        # A changed macros file re-expands the sibling tools that import it,
        # excluding the macro file itself.
        calls: list = []
        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=FakeToolSourceStore(),
            tools_dirs=[],
            populate_callable=_recording_populate(calls),
        )

        tool_path = _write_tool(tmp_path / "sometool.xml", "t", name="T")
        macro_path = tmp_path / "macros.xml"
        macro_path.write_text('<macros><token name="@X@">1</token></macros>')

        result = watcher._process_tool_file(str(macro_path))

        assert result is True
        assert len(calls) == 1
        assert str(tool_path) in calls[0]["paths"]
        assert str(macro_path) not in calls[0]["paths"]

    def test_shutdown_sets_event(self):
        """Shutdown should signal the shutdown event."""
        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=FakeToolSourceStore(),
            tools_dirs=[],
        )

        watcher.shutdown()

        assert watcher._shutdown_event.is_set()

    def test_on_change_notifies_on_update(self, tmp_path):
        """A changed tool file re-populates and fires one notification."""
        notification_sent: list = []
        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=FakeToolSourceStore(),
            tools_dirs=[],
            notify_callable=_recording_notify(notification_sent),
            populate_callable=_recording_populate([]),
        )

        path = _write_tool(tmp_path / "test.xml", "test")

        watcher._on_change(str(path))

        assert len(notification_sent) == 1

    def test_on_change_no_notification_when_unchanged(self, tmp_path):
        """No notification fires when the tool is already stored."""
        store = FakeToolSourceStore()

        tool_content = _tool_xml("test")
        store.stored_sources[compute_hash(tool_content)] = "exists"

        notification_sent: list = []
        watcher = ToolFileWatcher(
            config=FakeConfig(),
            store=store,
            tools_dirs=[],
            notify_callable=_recording_notify(notification_sent),
        )

        path = tmp_path / "test.xml"
        path.write_text(tool_content)

        watcher._on_change(str(path))

        assert len(store.store_calls) == 0
        assert len(notification_sent) == 0


def _populate_default(config: Any, **kwds: Any) -> dict[str, int]:
    return populate_store_inline(config, target=DEFAULT_STORE_NAME, **kwds)


def _load_default_index(config: Any):
    store = _build_default_store(config)
    index = store.load_index()
    assert index is not None
    return store, index


class TestIncrementalFastPath:
    """A second populate carries byte-identical tools forward without re-parsing."""

    def test_unchanged_tools_carried_forward(self, tmp_path):
        tools_dir = tmp_path / "tools"
        for i in (1, 2):
            _write_tool(tools_dir / f"itest_{i}.xml", f"itest_{i}", name=f"ITest {i}")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<tool file="itest_1.xml"/><tool file="itest_2.xml"/>',
        )
        cfg = populate_config(tmp_path, conf)

        r1 = _populate_default(cfg, pattern="itest_", incremental=True)
        assert (r1["stored"], r1["unchanged"]) == (2, 0)

        # Nothing changed on disk: the second run skips the parse and store
        # write, carrying both index entries forward.
        r2 = _populate_default(cfg, pattern="itest_", incremental=True)
        assert (r2["stored"], r2["unchanged"]) == (0, 2)

    def test_changed_tool_reparsed_while_unchanged_carried_forward(self, tmp_path):
        tools_dir = tmp_path / "tools"
        for i in (1, 2):
            _write_tool(tools_dir / f"itest_{i}.xml", f"itest_{i}")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<tool file="itest_1.xml"/><tool file="itest_2.xml"/>',
        )
        cfg = populate_config(tmp_path, conf)
        _populate_default(cfg, pattern="itest_", incremental=True)
        _, before = _load_default_index(cfg)

        _write_tool(tools_dir / "itest_1.xml", "itest_1", command="echo changed")
        result = _populate_default(cfg, pattern="itest_", incremental=True)

        assert (result["stored"], result["unchanged"]) == (1, 1)
        store, after = _load_default_index(cfg)
        assert after.entries["itest_1"].source_hash != before.entries["itest_1"].source_hash
        stored = store.get(after.entries["itest_1"].source_hash)
        assert stored is not None and "echo changed" in stored.raw_source
        assert after.entries["itest_2"] == before.entries["itest_2"]

    def test_adhoc_shed_tool_becomes_panel_tool_when_conf_catches_up(self, tmp_path):
        tools_dir = tmp_path / "shed_tools"
        tool_path = _write_tool(tools_dir / "fastp.xml", "fastp", version="0.20.1+galaxy0")
        conf = _write_tool_conf(tmp_path / "shed_tool_conf.xml", tools_dir)
        cfg = populate_config(tmp_path, conf)
        guid = "toolshed.g2.bx.psu.edu/repos/iuc/fastp/fastp/0.20.1+galaxy0"

        _populate_default(
            cfg,
            paths=[str(tool_path)],
            path_guids={str(tool_path): guid},
            incremental=True,
        )
        store, index = _load_default_index(cfg)
        entry = index.entries[guid]
        assert entry.in_panel is False

        _write_tool_conf(
            conf,
            tools_dir,
            '<section id="test_section_multi" name="Test Section with Multiple Versions">'
            f'<tool file="{tool_path.name}" guid="{guid}">'
            "<tool_shed>toolshed.g2.bx.psu.edu</tool_shed>"
            "<repository_name>fastp</repository_name>"
            "<repository_owner>iuc</repository_owner>"
            "<installed_changeset_revision>dbf9c561ef29</installed_changeset_revision>"
            "</tool></section>",
        )

        result = _populate_default(
            cfg,
            pattern="fastp.xml",
            incremental=True,
        )
        assert result["unchanged"] == 1
        store.invalidate_index_cache()
        index = store.load_index()
        assert index is not None
        entry = index.entries[guid]
        assert entry.in_panel is True
        assert entry.panel_section_id == "test_section_multi"
        assert [(item.tool_id, item.section_id) for item in index.panel_items] == [(guid, "test_section_multi")]

    def test_adhoc_shed_update_replaces_configured_entry_before_conf_catches_up(self, tmp_path):
        # A shed update indexes the new revision ad hoc while the conf still
        # names the old one, whose directory the update may already have moved.
        guid = "toolshed.g2.bx.psu.edu/repos/iuc/fastp/fastp/0.20.1+galaxy0"
        old_tool = _write_tool(tmp_path / "shed_tools" / "rev1" / "fastp.xml", "fastp", version="0.20.1+galaxy0")
        conf = _write_tool_conf(
            tmp_path / "shed_tool_conf.xml",
            old_tool.parent,
            f'<section id="s" name="S"><tool file="{old_tool.name}" guid="{guid}">'
            "<tool_shed>toolshed.g2.bx.psu.edu</tool_shed>"
            "<repository_name>fastp</repository_name>"
            "<repository_owner>iuc</repository_owner>"
            "<installed_changeset_revision>rev1</installed_changeset_revision>"
            "</tool></section>",
        )
        cfg = populate_config(tmp_path, conf)
        _populate_default(cfg)
        new_tool = _write_tool(tmp_path / "shed_tools" / "rev2" / "fastp.xml", "fastp", version="0.20.1+galaxy0")

        _populate_default(cfg, paths=[str(new_tool)], path_guids={str(new_tool): guid}, incremental=True)

        _, index = _load_default_index(cfg)
        assert index.get(guid, "0.20.1+galaxy0").source_path == str(new_tool)
        assert index.entries[guid].source_path == str(new_tool)
        assert [(item.tool_id, item.section_id) for item in index.panel_items] == [(guid, "s")]

    def test_partial_populate_discovers_only_requested_paths(self, tmp_path, monkeypatch):
        tools_dir = tmp_path / "shed_tools"
        items = []
        for i in range(30):
            _write_tool(tools_dir / f"shed_{i}.xml", f"shed_{i}")
            items.append(f'<tool file="shed_{i}.xml" guid="toolshed.example.org/repos/iuc/shed_{i}/shed_{i}/1.0"/>')
        conf = _write_tool_conf(
            tmp_path / "shed_tool_conf.xml",
            tools_dir,
            f'<section id="shed_section" name="Shed Section">{"".join(items)}</section>',
        )
        cfg = populate_config(tmp_path, conf)
        requested = str(tools_dir / "shed_7.xml")

        discovered_paths: list[str] = []

        def recording_discover_tools(*args, **kwargs):
            for discovered in actual_discover_tools(*args, **kwargs):
                discovered_paths.append(discovered.path)
                yield discovered

        monkeypatch.setattr(populator, "discover_tools", recording_discover_tools)

        _populate_default(cfg, paths=[requested])

        assert discovered_paths == [requested]
        _, index = _load_default_index(cfg)
        entry = index.entries["toolshed.example.org/repos/iuc/shed_7/shed_7/1.0"]
        assert entry.panel_section_id == "shed_section"

    def test_partial_populate_writes_index_only_when_an_entry_changed(self, tmp_path):
        tools_dir = tmp_path / "tools"
        tool = _write_tool(tools_dir / "rescan.xml", "rescan")
        conf = _write_tool_conf(tmp_path / "tool_conf.xml", tools_dir, '<tool file="rescan.xml"/>')
        cfg = populate_config(tmp_path, conf)
        _populate_default(cfg)

        assert _populate_default(cfg, paths=[str(tool)], incremental=False)["indexes_written"] == 0

        _write_tool(tool, "rescan", command="echo changed")
        assert _populate_default(cfg, paths=[str(tool)], incremental=False)["indexes_written"] == 1

    def test_partial_populate_picks_up_macro_only_change(self, tmp_path):
        tools_dir = tmp_path / "tools"
        tools_dir.mkdir()
        tool = tools_dir / "macro_tool.xml"
        tool.write_text(
            '<tool id="macro_tool" name="Macro" version="@TOOL_VERSION@" profile="21.09">'
            "<macros><import>macros.xml</import></macros><command>echo</command></tool>"
        )
        macros = tools_dir / "macros.xml"
        macros.write_text('<macros><token name="@TOOL_VERSION@">1.0</token></macros>')
        conf = _write_tool_conf(tmp_path / "tool_conf.xml", tools_dir, '<tool file="macro_tool.xml"/>')
        cfg = populate_config(tmp_path, conf)
        _populate_default(cfg)

        macros.write_text('<macros><token name="@TOOL_VERSION@">2.0</token></macros>')
        _populate_default(cfg, paths=[str(tool)], incremental=False)

        _, index = _load_default_index(cfg)
        assert index.entries["macro_tool"].version == "2.0"

    def test_partial_populate_drops_version_an_edited_file_no_longer_defines(self, tmp_path):
        tools_dir = tmp_path / "tools"
        tool = _write_tool(tools_dir / "probe.xml", "probe", version="1.1")
        _write_tool(tools_dir / "other.xml", "other")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<section id="s" name="S"><tool file="probe.xml"/><tool file="other.xml"/></section>',
        )
        cfg = populate_config(tmp_path, conf)
        _populate_default(cfg)

        _write_tool(tool, "probe", version="1.2")
        assert _populate_default(cfg, paths=[str(tool)], incremental=False)["indexes_written"] == 1

        _, index = _load_default_index(cfg)
        assert set(index.entries_by_version["probe"]) == {"1.2"}
        assert index.entries["probe"].version == "1.2"
        # The bump keeps the tool's place instead of moving it to the section head.
        assert [item.tool_id for item in index.panel_items] == ["probe", "other"]

    def test_in_process_population_is_atomic_with_tool_removal(self, tmp_path, monkeypatch):
        """A stale scan must commit before a concurrent uninstall can prune it."""
        tools_dir = tmp_path / "tools"
        _write_tool(tools_dir / "keep.xml", "keep")
        _write_tool(tools_dir / "doomed.xml", "doomed")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<tool file="keep.xml"/><tool file="doomed.xml"/>',
        )
        cfg = populate_config(tmp_path, conf)
        _populate_default(cfg)

        scan_complete = threading.Event()
        allow_commit = threading.Event()

        def pause_after_discovery(*args, **kwargs):
            discovered = list(actual_discover_tools(*args, **kwargs))
            scan_complete.set()
            if not allow_commit.wait(timeout=5):
                raise TimeoutError("test did not release the paused population")
            return iter(discovered)

        monkeypatch.setattr(populator, "discover_tools", pause_after_discovery)
        app = SimpleNamespace(_toolbox_lock=threading.RLock())
        errors: list[Exception] = []

        def populate_from_stale_scan():
            try:
                _populate_default(cfg, app=app, incremental=False)
            except Exception as exc:
                errors.append(exc)

        population = threading.Thread(target=populate_from_stale_scan)
        population.start()
        assert scan_complete.wait(timeout=5)

        # With no population lock this succeeds: uninstall prunes the index,
        # then the paused stale scan writes ``doomed`` straight back.
        acquired_during_population = app._toolbox_lock.acquire(blocking=False)
        if acquired_during_population:
            _write_tool_conf(conf, tools_dir, '<tool file="keep.xml"/>')
            _build_default_store(cfg).remove_index_entry("doomed")
            app._toolbox_lock.release()

        allow_commit.set()
        population.join(timeout=10)
        assert not population.is_alive()
        assert not errors

        if not acquired_during_population:
            with app._toolbox_lock:
                _write_tool_conf(conf, tools_dir, '<tool file="keep.xml"/>')
                _build_default_store(cfg).remove_index_entry("doomed")

        assert not acquired_during_population
        _, index = _load_default_index(cfg)
        assert "doomed" not in index.entries

    def test_manifest_is_opt_in_for_cli_callers(self, tmp_path):
        tools_dir = tmp_path / "tools"
        _write_tool(tools_dir / "manifest_tool.xml", "manifest_tool", name="Manifest")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<tool file="manifest_tool.xml"/>',
        )
        cfg = populate_config(tmp_path, conf)
        sidecar = tmp_path / "ts.sqlite.manifest.json"

        _populate_default(cfg, pattern="manifest_tool")
        assert not sidecar.exists()

        _populate_default(
            cfg,
            pattern="manifest_tool",
            write_manifests=True,
        )
        payload = json.loads(sidecar.read_text())
        assert payload["store"] == DEFAULT_STORE_NAME
        assert payload["tool_snapshot"]["default_tool_count"] == 1


class TestDefaultTargetConverters:
    """A populate that writes the default store indexes the datatype converters."""

    @staticmethod
    def _setup(tmp_path, monkeypatch):
        converters_dir = tmp_path / "converters"
        _write_tool(converters_dir / "probe_converter.xml", "CONVERTER_probe")
        registry = SimpleNamespace(
            converters_path=str(converters_dir), converters=[("probe_converter.xml", "txt", "tabular")]
        )
        monkeypatch.setattr(populator, "_get_datatypes_registry", lambda: registry)
        monkeypatch.setattr(discover, "_get_datatypes_registry", lambda: registry)
        tool = _write_tool(tmp_path / "tools" / "probe.xml", "probe")
        conf = _write_tool_conf(tmp_path / "tool_conf.xml", tool.parent, '<tool file="probe.xml"/>')
        return populate_config(tmp_path, conf), tool

    def test_default_target_rebuild_keeps_converters(self, tmp_path, monkeypatch):
        cfg, _ = self._setup(tmp_path, monkeypatch)
        _populate_default(cfg)
        assert "CONVERTER_probe" in _load_default_index(cfg)[1].entries

        _populate_default(cfg, prune=True)
        assert "CONVERTER_probe" in _load_default_index(cfg)[1].entries

    def test_registry_failure_fails_full_rebuild(self, tmp_path, monkeypatch):
        cfg, _ = self._setup(tmp_path, monkeypatch)
        monkeypatch.setattr(populator, "_ensure_datatypes_registry", _raise_registry_error)
        with pytest.raises(RuntimeError, match="no registry"):
            _populate_default(cfg)

    def test_registry_failure_only_warns_on_partial_populate(self, tmp_path, monkeypatch, caplog):
        cfg, tool = self._setup(tmp_path, monkeypatch)
        _populate_default(cfg)
        monkeypatch.setattr(populator, "_ensure_datatypes_registry", _raise_registry_error)
        _write_tool(tool, "probe", version="1.1")

        _populate_default(cfg, paths=[str(tool)], incremental=False)

        assert "Could not build a datatypes registry" in caplog.text
        assert _load_default_index(cfg)[1].entries["probe"].version == "1.1"


def _raise_listing_error(store):
    raise RuntimeError("no listing")


def _raise_registry_error(config):
    raise RuntimeError("no registry")


class TestTwinDeterminism:
    """Same-id twins resolve by conf document order, stably across re-runs.

    Regression: the winner among same-id/same-version twins is decided by
    index add-order. Consuming pool results as_completed — or adding
    carried-forward entries before re-parsed ones — flipped the winner (and
    its panel section in the search corpus) between runs even though no input
    changed.
    """

    def test_twin_winner_stable_across_runs(self, tmp_path):
        tools_dir = tmp_path / "tools"
        for suffix in ("a", "b"):
            _write_tool(tools_dir / f"twin_{suffix}.xml", "twin", name="Twin", command=f"echo {suffix}")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<section id="sec_a" name="A"><tool file="twin_a.xml"/></section>'
            '<section id="sec_b" name="B"><tool file="twin_b.xml"/></section>',
        )
        cfg = populate_config(tmp_path, conf)

        # Run 2 is the interesting one: the run-1 winner (sec_b) comes back
        # via the unchanged fast path while its twin re-parses — the winner
        # must still be decided by document order, not by which path parsed.
        for run in (1, 2, 3):
            _populate_default(cfg, pattern="twin_", incremental=True, parallel=4)
            _, index = _load_default_index(cfg)
            assert index.entries["twin"].panel_section_id == "sec_b", f"wrong twin won on run {run}"


class TestFreshnessStamping:
    """Populate stamps the default store's tool_confs token; boot trusts it."""

    def test_populate_stamps_token_and_conf_edit_invalidates(self, tmp_path):
        tools_dir = tmp_path / "tools"
        _write_tool(tools_dir / "ftest_1.xml", "ftest_1", name="FTest")
        conf = _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<tool file="ftest_1.xml"/>',
        )
        cfg = populate_config(tmp_path, conf)

        _populate_default(cfg, pattern="ftest_", incremental=True)

        store, index = _load_default_index(cfg)
        assert index.freshness_token == tool_confs_token(cfg)
        assert store.index_is_fresh() is True

        _write_tool(tools_dir / "ftest_2.xml", "ftest_2", name="FTest 2")
        _write_tool_conf(
            conf,
            tools_dir,
            '<tool file="ftest_1.xml"/><tool file="ftest_2.xml"/>',
        )
        assert store.index_is_fresh() is False

        _populate_default(cfg, pattern="ftest_", incremental=True)
        store.invalidate_index_cache()
        assert store.index_is_fresh() is True


class TestToolsMissingFromReadOnlyStore:
    """A conf routed to a read-only store can list tools installed after it was published."""

    def _config(self, tmp_path, shed_conf, read_only):
        return GalaxyAppConfiguration(
            root=str(galaxy_root),
            data_dir=str(tmp_path / "data"),
            override_tempdir=False,
            tool_config_file=str(shed_conf),
            tool_source_database_connection=f"sqlite:///{tmp_path}/default.sqlite",
            tool_source_stores={"published": {"url": f"sqlite:///{tmp_path}/published.sqlite", "read_only": read_only}},
        )

    def _published_conf(self, tmp_path):
        tools_dir = tmp_path / "shed_tools"
        _write_tool(tools_dir / "published.xml", "published")
        installed = _write_tool(tools_dir / "installed.xml", "installed")
        shed_conf = tmp_path / "shed_tool_conf.xml"
        shed_conf.write_text(
            f'<toolbox tool_path="{tools_dir}" store="published">'
            '<section id="shed" name="Shed"><tool file="published.xml"/></section></toolbox>'
        )
        populate_store_inline(self._config(tmp_path, shed_conf, read_only=False), target="published")
        # The install appends the new tool to the conf after the store was published.
        shed_conf.write_text(
            f'<toolbox tool_path="{tools_dir}" store="published"><section id="shed" name="Shed">'
            '<tool file="published.xml"/><tool file="installed.xml"/></section></toolbox>'
        )
        return shed_conf, installed

    def test_partial_populate_indexes_installed_tool_with_its_panel_placement(self, tmp_path):
        shed_conf, installed = self._published_conf(tmp_path)
        config = self._config(tmp_path, shed_conf, read_only=True)

        populate_store_inline(config, paths=[str(installed)])

        _, index = _load_default_index(config)
        entry = index.entries["installed"]
        assert (entry.in_panel, entry.panel_section_id) == (True, "shed")
        assert ("installed", "shed") in [(item.tool_id, item.section_id) for item in index.panel_items]
        assert "published" not in index.entries

    def test_full_populate_keeps_installed_tool(self, tmp_path):
        shed_conf, installed = self._published_conf(tmp_path)
        config = self._config(tmp_path, shed_conf, read_only=True)
        populate_store_inline(config, paths=[str(installed)])

        populate_store_inline(config, prune=True)

        _, index = _load_default_index(config)
        assert index.entries["installed"].in_panel is True
        assert "published" not in index.entries

    def test_listing_failure_only_warns_on_full_populate(self, tmp_path, monkeypatch, caplog):
        shed_conf, _ = self._published_conf(tmp_path)
        config = self._config(tmp_path, shed_conf, read_only=True)
        monkeypatch.setattr(SqlAlchemyToolSourceStore, "list_source_paths", _raise_listing_error)

        populate_store_inline(config, prune=True)

        assert f"Skipping tools of {shed_conf} missing from read-only store published: no listing" in caplog.text

    def test_listing_failure_only_warns_on_partial_populate(self, tmp_path, monkeypatch, caplog):
        shed_conf, installed = self._published_conf(tmp_path)
        config = self._config(tmp_path, shed_conf, read_only=True)
        monkeypatch.setattr(SqlAlchemyToolSourceStore, "list_source_paths", _raise_listing_error)

        populate_store_inline(config, paths=[str(installed)])

        assert f"Skipping tools of {shed_conf} missing from read-only store published: no listing" in caplog.text

    def test_confs_sharing_a_read_only_store_list_it_once(self, tmp_path, monkeypatch):
        confs = {name: tmp_path / f"{name}_tool_conf.xml" for name in ("first", "second")}

        def write_confs(*tool_kinds: str) -> None:
            for name, conf in confs.items():
                tools_dir = tmp_path / f"{name}_tools"
                items = "".join(f'<tool file="{name}_{kind}.xml"/>' for kind in tool_kinds)
                conf.write_text(
                    f'<toolbox tool_path="{tools_dir}" store="published">'
                    f'<section id="{name}" name="{name}">{items}</section></toolbox>'
                )

        for name in confs:
            for kind in ("published", "installed"):
                _write_tool(tmp_path / f"{name}_tools" / f"{name}_{kind}.xml", f"{name}_{kind}")
        tool_config_file = ",".join(str(conf) for conf in confs.values())
        write_confs("published")
        populate_store_inline(self._config(tmp_path, tool_config_file, read_only=False), target="published")
        write_confs("published", "installed")
        listings: list[str] = []
        list_source_paths = SqlAlchemyToolSourceStore.list_source_paths

        def counting_list_source_paths(store: SqlAlchemyToolSourceStore) -> set[str]:
            if store.read_only:
                listings.append(store.url)
            return list_source_paths(store)

        monkeypatch.setattr(SqlAlchemyToolSourceStore, "list_source_paths", counting_list_source_paths)

        populate_store_inline(self._config(tmp_path, tool_config_file, read_only=True), prune=True)

        assert listings == [f"sqlite:///{tmp_path}/published.sqlite"]

        _, index = _load_default_index(self._config(tmp_path, tool_config_file, read_only=True))
        assert sorted(tool_id for tool_id in index.entries if tool_id.startswith(("first_", "second_"))) == [
            "first_installed",
            "second_installed",
        ]


PATCH_DOC = "Jobs now run with the patched command. Other jobs are unchanged."
REQUIREMENT_TOOL = (
    '<tool id="ptest_req" name="ptest_req" version="1.0" profile="21.09">'
    '<requirements><requirement type="package" version="1.0">probe</requirement></requirements>'
    "<command>echo req</command></tool>"
)
REQUIREMENT_PATCH = security_patch(
    [
        {
            "replace_element": {
                "path": "requirements/requirement",
                "old": '<requirement type="package" version="1.0">probe</requirement>',
                "new": '<requirement type="package" version="1.1">probe</requirement>',
                "occurrences": 1,
            }
        }
    ],
    "ordinary_inputs",
    PATCH_DOC,
    changes_dependencies=True,
)


def _command_patch(new: str) -> dict:
    return security_patch([replace_text_op("command", "echo ptest_1", new)], "unusual_inputs", PATCH_DOC)


class TestToolPatches:
    """The populator stores patched sources and re-patches when a collection changes."""

    def _setup(self, tmp_path):
        tools_dir = tmp_path / "tools"
        _write_tool(tools_dir / "ptest_1.xml", "ptest_1", command="echo ptest_1")
        _write_tool(tools_dir / "ptest_2.xml", "ptest_2", command="echo ptest_2")
        (tools_dir / "ptest_req.xml").write_text(REQUIREMENT_TOOL)
        _write_tool_conf(
            tmp_path / "tool_conf.xml",
            tools_dir,
            '<tool file="ptest_1.xml"/><tool file="ptest_2.xml"/><tool file="ptest_req.xml"/>',
        )
        collection = write_collection(
            tmp_path / "patches",
            {
                "_local/ptest_1/1.0.yml": _command_patch("echo -- ptest_1"),
                "_local/ptest_req/1.0.yml": REQUIREMENT_PATCH,
            },
        )
        return self._config(tmp_path), collection

    def _config(self, tmp_path):
        """A fresh config, as a restarted process would load it."""
        cfg = populate_config(tmp_path, tmp_path / "tool_conf.xml")
        cfg.tool_patch_paths = [str(tmp_path / "patches")]
        cfg.tool_patch_dependency_changes = True
        return cfg

    def test_stores_patched_source_and_index_entry(self, tmp_path):
        cfg, _ = self._setup(tmp_path)

        _populate_default(cfg, pattern="ptest_")

        store, index = _load_default_index(cfg)
        entry = index.entries["ptest_1"]
        assert entry.patch is not None
        assert [(s.state, s.reproducibility_doc) for s in entry.patch.states] == [("applied", PATCH_DOC)]
        stored = store.get(entry.source_hash)
        assert stored is not None and "echo -- ptest_1" in stored.raw_source
        assert index.entries["ptest_2"].patch is None
        assert [r["version"] for r in index.entries["ptest_req"].requirements] == ["1.1"]
        assert index.tool_patch_collections is not None
        assert [c.name for c in index.tool_patch_collections.collections] == ["test-patches"]
        assert build_manifest(DEFAULT_STORE_NAME, index).tool_patches == index.tool_patch_collections

    def test_stores_the_checks_outcome_and_exposed_states(self, tmp_path):
        cfg, collection = self._setup(tmp_path)
        present = "The command has no -- before the tool id."
        absent = "The command ends with a dot."
        # the first collection's patch applies but its check fails, and so does the shadowed collection's check
        write_collection(
            collection,
            {
                "_local/ptest_1/1.0.yml": {
                    **_command_patch("echo ptest_1 ."),
                    "checks": [{"present": {"path": "command", "pattern": "echo -- ptest_1", "reason": present}}],
                }
            },
        )
        other = write_collection(
            tmp_path / "other_patches",
            {
                "_local/ptest_1/1.0.yml": {
                    **_command_patch("echo -- ptest_1"),
                    "checks": [{"absent": {"path": "command", "pattern": r"\.$", "reason": absent}}],
                }
            },
            name="other-patches",
        )
        cfg = self._config(tmp_path)
        cfg.tool_patch_paths = [str(collection), str(other)]

        _populate_default(cfg, pattern="ptest_")

        _, index = _load_default_index(cfg)
        entry = index.entries["ptest_1"]
        assert entry.patch is not None
        assert [(s.state, s.collection.name, s.checks, s.failed_checks) for s in entry.patch.states] == [
            ("applied", "test-patches", "failed", [present]),
            ("exposed", "test-patches", "failed", [present]),
            ("exposed", "other-patches", "failed", [absent]),
        ]

    def test_changed_patch_file_repatches_unchanged_tool(self, tmp_path):
        cfg, collection = self._setup(tmp_path)
        _populate_default(cfg, pattern="ptest_", incremental=True)
        _, before = _load_default_index(cfg)

        write_collection(collection, {"_local/ptest_1/1.0.yml": _command_patch("echo -- 'ptest_1'")})
        # The running process keeps the collections it loaded; a restart picks up the change.
        assert _populate_default(cfg, pattern="ptest_", incremental=True)["unchanged"] == 3
        cfg = self._config(tmp_path)
        result = _populate_default(cfg, pattern="ptest_", incremental=True)

        assert (result["stored"], result["unchanged"]) == (1, 2)
        store, after = _load_default_index(cfg)
        stored = store.get(after.entries["ptest_1"].source_hash)
        assert stored is not None and "echo -- 'ptest_1'" in stored.raw_source
        assert after.entries["ptest_2"] == before.entries["ptest_2"]

    @pytest.mark.parametrize("partial", [False, True], ids=["full", "partial"])
    def test_tool_whose_patch_file_became_unreadable_leaves_the_index(self, tmp_path, monkeypatch, partial):
        cfg, collection = self._setup(tmp_path)
        _populate_default(cfg, pattern="ptest_", incremental=True)
        _, before = _load_default_index(cfg)
        assert "ptest_1" in before.entries

        broken = {**_command_patch("echo -- ptest_1"), "ops": [{"future_op": {"path": "command"}}]}
        write_collection(collection, {"_local/ptest_1/1.0.yml": broken})
        cfg = self._config(tmp_path)
        tool_errors = ToolErrorLog()
        monkeypatch.setattr(populator, "global_tool_errors", tool_errors)
        path = before.entries["ptest_1"].source_path
        scan = {"paths": [path]} if partial else {"pattern": "ptest_"}
        result = _populate_default(cfg, incremental=True, **scan)

        assert result["errors"] == 1
        _, after = _load_default_index(cfg)
        assert "ptest_1" not in after.entries and "ptest_1" not in after.entries_by_version
        assert after.entries["ptest_2"] == before.entries["ptest_2"]
        (error,) = tool_errors.error_stack
        assert error["file"] == path
        assert "_local/ptest_1/1.0 is not loaded: Galaxy can't read" in error["error"]

    def test_freshness_token_follows_collections_and_policy(self, tmp_path):
        cfg, collection = self._setup(tmp_path)
        tokens = [tool_confs_token(cfg)]
        write_collection(collection, {"_local/ptest_1/1.0.yml": _command_patch("echo -- 'ptest_1'")})
        assert tool_confs_token(cfg) == tokens[0]
        cfg = self._config(tmp_path)
        tokens.append(tool_confs_token(cfg))
        cfg.tool_patch_reproducibility = "rejects_inputs"
        tokens.append(tool_confs_token(cfg))
        cfg.tool_patch_paths = []
        tokens.append(tool_confs_token(cfg))
        assert len(set(tokens)) == 4

    def test_changed_guarded_script_repatches_unchanged_tool(self, tmp_path):
        cfg, collection = self._setup(tmp_path)
        script = tmp_path / "tools" / "ptest_1.py"
        script.write_text("print('installed')\n")
        guard = {"path": "ptest_1.py", "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}
        write_collection(
            collection, {"_local/ptest_1/1.0.yml": {**_command_patch("echo -- ptest_1"), "script_sha256": guard}}
        )
        cfg = self._config(tmp_path)
        _populate_default(cfg, pattern="ptest_", incremental=True)
        _, before = _load_default_index(cfg)
        assert [s.state for s in before.entries["ptest_1"].patch.states] == ["applied"]

        # Neither the tool file nor the collection changed, but the script the patch is written for did.
        script.write_text("print('updated in place')\n")
        result = _populate_default(cfg, pattern="ptest_", incremental=True)

        assert (result["stored"], result["unchanged"]) == (1, 2)
        store, after = _load_default_index(cfg)
        (state,) = after.entries["ptest_1"].patch.states
        assert state.state == "mismatch" and "differs from the one in script_sha256" in state.detail
        stored = store.get(after.entries["ptest_1"].source_hash)
        assert stored is not None and "echo ptest_1" in stored.raw_source and "echo --" not in stored.raw_source
        assert after.entries["ptest_2"] == before.entries["ptest_2"]

    def test_a_check_added_to_a_shadowed_collection_repatches_the_tool(self, tmp_path):
        cfg, collection = self._setup(tmp_path)
        other_file = {"_local/ptest_1/1.0.yml": _command_patch("echo -- 'ptest_1'")}
        other = write_collection(tmp_path / "other_patches", other_file, name="other-patches")
        cfg.tool_patch_paths = [str(collection), str(other)]
        _populate_default(cfg, pattern="ptest_", incremental=True)
        _, before = _load_default_index(cfg)
        assert [s.state for s in before.entries["ptest_1"].patch.states] == ["applied"]

        # the shadowed collection's file gains a check the loaded tool fails; its ops still don't run
        reason = "The tool id isn't quoted."
        check = {"present": {"path": "command", "pattern": "'ptest_1'", "reason": reason}}
        write_collection(
            other,
            {"_local/ptest_1/1.0.yml": {**other_file["_local/ptest_1/1.0.yml"], "checks": [check]}},
            name="other-patches",
        )
        cfg = self._config(tmp_path)
        cfg.tool_patch_paths = [str(collection), str(other)]
        result = _populate_default(cfg, pattern="ptest_", incremental=True)

        # parsed and patched again; the patched source is the one already stored, the index entry is new
        assert (result["skipped"], result["unchanged"]) == (1, 2)
        store, after = _load_default_index(cfg)
        entry = after.entries["ptest_1"]
        assert [(s.state, s.collection.name, s.failed_checks) for s in entry.patch.states] == [
            ("applied", "test-patches", []),
            ("exposed", "other-patches", [reason]),
        ]
        assert entry.patch.digest != before.entries["ptest_1"].patch.digest
        stored = store.get(entry.source_hash)
        assert stored is not None and "echo -- ptest_1" in stored.raw_source
        assert after.entries["ptest_2"] == before.entries["ptest_2"]

    def test_reordered_collections_repatch_only_the_tools_both_hold(self, tmp_path):
        cfg, collection = self._setup(tmp_path)
        other = write_collection(
            tmp_path / "other_patches",
            {
                "_local/ptest_1/1.0.yml": _command_patch("echo -- 'ptest_1'"),
                "_local/ptest_2/1.0.yml": security_patch(
                    [replace_text_op("command", "echo ptest_2", "echo -- ptest_2")], "unusual_inputs", PATCH_DOC
                ),
            },
            name="other-patches",
        )
        cfg.tool_patch_paths = [str(collection), str(other)]
        _populate_default(cfg, pattern="ptest_", incremental=True)
        _, before = _load_default_index(cfg)
        (state,) = before.entries["ptest_1"].patch.states
        assert (state.collection.name, [ref.name for ref in state.shadowed]) == ("test-patches", ["other-patches"])

        cfg = self._config(tmp_path)
        cfg.tool_patch_paths = [str(other), str(collection)]
        result = _populate_default(cfg, pattern="ptest_", incremental=True)

        assert (result["stored"], result["unchanged"]) == (1, 2)
        store, after = _load_default_index(cfg)
        (state,) = after.entries["ptest_1"].patch.states
        assert (state.collection.name, [ref.name for ref in state.shadowed]) == ("other-patches", ["test-patches"])
        stored = store.get(after.entries["ptest_1"].source_hash)
        assert stored is not None and "echo -- 'ptest_1'" in stored.raw_source
        assert after.entries["ptest_2"] == before.entries["ptest_2"]
        assert after.entries["ptest_req"] == before.entries["ptest_req"]
