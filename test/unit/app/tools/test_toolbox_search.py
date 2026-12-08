import os
import threading

from galaxy.app_unittest_utils.toolbox_support import BaseToolBoxTestCase
from galaxy.app_unittest_utils.tools_support import SIMPLE_TOOL_CONTENTS
from galaxy.config import (
    GALAXY_APP_NAME,
    GALAXY_CONFIG_SCHEMA_PATH,
)
from galaxy.config.schema import AppSchema
from galaxy.tool_util.ontologies import ontology_data
from galaxy.tools.cache import ToolCache
from galaxy.tools.search import (
    panel_view_index_dir,
    ToolBoxSearch,
)

SEARCH_OPTIONS = (
    "tool_description_boost",
    "tool_enable_ngram_search",
    "tool_help_bm25f_k1",
    "tool_help_boost",
    "tool_id_boost",
    "tool_label_boost",
    "tool_name_boost",
    "tool_name_exact_multiplier",
    "tool_ngram_factor",
    "tool_ngram_maxsize",
    "tool_ngram_minsize",
    "tool_section_boost",
    "tool_stub_boost",
)


TOOL_ID = "toolbox_search_versioned_tool"
TAGGED_TOOL_ID = "toolbox_search_tagged_tool"
MULTI_REVISION_TOOL_ID = "toolbox_search_tagged_versioned_tool"


def test_panel_view_index_dir_encodes_unsafe_characters():
    assert panel_view_index_dir("/index", "default") == os.path.join("/index", "default")
    assert panel_view_index_dir("/index", "ontology:edam_operations") == os.path.join(
        "/index", "ontology%3Aedam_operations"
    )
    assert panel_view_index_dir("/index", "../my view") == os.path.join("/index", "%2E%2E%2Fmy%20view")
    assert panel_view_index_dir("/index", "vue-ü") == os.path.join("/index", "vue-%C3%BC")


def test_panel_view_index_dir_keeps_distinct_ids_distinct():
    ids = ["ontology:edam_operations", "ontology_edam_operations", "ontology%3Aedam_operations"]
    assert len({panel_view_index_dir("/index", panel_view_id) for panel_view_id in ids}) == len(ids)


class TestToolBoxSearch(BaseToolBoxTestCase):
    def test_versioned_tool_survives_reindex(self):
        # tool_conf.xml.sample lists the newest revision of a multi-version tool
        # first (filters/grep.xml before filters/grep_1.0.1.xml), so the tool
        # cache ends up pointing the shared id at the *older* revision.
        self._init_tool(filename="tool_v02.xml", version="0.2", tool_id=TOOL_ID)
        self._init_tool(filename="tool_v01.xml", version="0.1", tool_id=TOOL_ID)
        self._add_config("""<toolbox><tool file="tool_v02.xml" /><tool file="tool_v01.xml" /></toolbox>""")

        # ``ToolLineage.lineages_by_id`` is a class attribute that outlives each
        # test, so an id shared with another test would carry that test's
        # versions in here and change which revision counts as the latest.
        tool = self.toolbox.get_tool(TOOL_ID)
        assert tool.tool_versions == ["0.1", "0.2"]
        assert tool.is_latest_version

        search = self._build_search()
        search.build_index(self.app.tool_cache, self.toolbox)
        assert TOOL_ID in search.search("Test Tool", "default", self.app.config)

        # Installs and uninstalls reindex an index that already holds the tool.
        self.app.tool_cache.reset_status()
        search.build_index(self.app.tool_cache, self.toolbox)
        assert TOOL_ID in search.search("Test Tool", "default", self.app.config)

    def test_build_index_commits_before_returning(self):
        self._init_tool(filename="tool_v01.xml", version="0.1", tool_id="toolbox_search_locked_tool")
        self._add_config("""<toolbox><tool file="tool_v01.xml" /></toolbox>""")
        search = self._build_search()
        held_writer = search.panel_searches["default"].index.writer()

        build = threading.Thread(target=search.build_index, args=(self.app.tool_cache, self.toolbox))
        build.start()
        build.join(timeout=1)
        assert build.is_alive()

        held_writer.cancel()
        build.join(timeout=30)
        assert not build.is_alive()
        assert "toolbox_search_locked_tool" in search.search("Test Tool", "default", self.app.config)

    def test_build_index_if_stale_builds_once_per_reload(self):
        self._init_tool(filename="tool_v01.xml", version="0.1", tool_id="toolbox_search_once_tool")
        self._add_config("""<toolbox><tool file="tool_v01.xml" /></toolbox>""")
        search = self._build_search()

        assert search.build_index_if_stale(self.app.tool_cache, self.toolbox)
        assert not search.build_index_if_stale(self.app.tool_cache, self.toolbox)

        self.toolbox._reload_count += 1
        assert search.build_index_if_stale(self.app.tool_cache, self.toolbox)
        assert "toolbox_search_once_tool" in search.search("Test Tool", "default", self.app.config)

    def test_rebuild_without_reload_does_not_cover_next_reload(self):
        self._init_tool(filename="tool_v01.xml", version="0.1", tool_id="toolbox_search_rebuild_tool")
        self._add_config("""<toolbox><tool file="tool_v01.xml" /></toolbox>""")
        search = self._build_search()
        search.build_index_if_stale(self.app.tool_cache, self.toolbox)
        search.build_index(self.app.tool_cache, self.toolbox)

        self.toolbox._reload_count += 1
        assert search.build_index_if_stale(self.app.tool_cache, self.toolbox)

    def test_wait_until_current_returns_once_index_is_built(self):
        self._init_tool(filename="tool_v01.xml", version="0.1", tool_id="toolbox_search_wait_tool")
        self._add_config("""<toolbox><tool file="tool_v01.xml" /></toolbox>""")
        search = self._build_search()
        assert not search.wait_until_current(self.toolbox, timeout=0.1)

        build = threading.Thread(target=search.build_index_if_stale, args=(self.app.tool_cache, self.toolbox))
        build.start()
        assert search.wait_until_current(self.toolbox, timeout=30)
        build.join()
        assert "toolbox_search_wait_tool" in search.search("Test Tool", "default", self.app.config)

    def test_panel_view_index_dirs_use_encoded_ids(self):
        self._init_tool(filename="tool_v01.xml", version="0.1", tool_id="toolbox_search_edam_tool")
        self._add_config("""<toolbox><tool file="tool_v01.xml" /></toolbox>""")
        self.app.config.edam_panel_views = "operations"
        search = self._build_search()
        search.build_index(self.app.tool_cache, self.toolbox)
        index_dir = self.app.config.tool_search_index_dir
        assert "ontology%3Aedam_operations" in os.listdir(index_dir)
        assert not any(":" in name for name in os.listdir(index_dir))
        assert "toolbox_search_edam_tool" in search.search("Test Tool", "ontology:edam_operations", self.app.config)

    def test_tag_mapping_change_reaches_index_after_restart(self, monkeypatch):
        self._init_tool(tool_id=TAGGED_TOOL_ID)
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")
        self._start_with_tag_mapping(monkeypatch, {TAGGED_TOOL_ID: ["Humanities"]})

        search = self._start_with_tag_mapping(monkeypatch, {TAGGED_TOOL_ID: ["Kraken ATR"]})

        assert search.search('tool_tags:("kraken atr")', "default", self.app.config) == [TAGGED_TOOL_ID]
        assert search.search('tool_tags:("humanities")', "default", self.app.config) == []

    def test_tag_mapping_change_keeps_latest_revision_indexed(self, monkeypatch):
        # Both revisions declare the same bare id and the tool cache points it
        # at the older one, as in ``test_versioned_tool_survives_reindex``.
        self._init_multi_revision_tool()
        self._start_with_tag_mapping(monkeypatch, {MULTI_REVISION_TOOL_ID: ["Humanities"]})

        search = self._start_with_tag_mapping(monkeypatch, {MULTI_REVISION_TOOL_ID: ["Kraken ATR"]})

        assert search.search('tool_tags:("kraken atr")', "default", self.app.config) == [MULTI_REVISION_TOOL_ID]
        assert search.search("name:newest", "default", self.app.config) == [MULTI_REVISION_TOOL_ID]
        assert search.search("name:oldest", "default", self.app.config) == []

    def _start_with_tag_mapping(self, monkeypatch, tag_mapping: dict[str, list[str]]) -> ToolBoxSearch:
        """Simulate a Galaxy start: parse the tools with ``tag_mapping`` and build
        the search index, reusing the on-disk index left by an earlier start."""
        monkeypatch.setattr(ontology_data, "_TOOL_TAG_MAPPING_OVERRIDE", tag_mapping)
        self.app.tool_cache = ToolCache()
        self._toolbox = None
        search = self._build_search()
        search.build_index(self.app.tool_cache, self.toolbox)
        return search

    def _init_multi_revision_tool(self):
        for filename, version, name in (("tool_v02.xml", "0.2", "Newest"), ("tool_v01.xml", "0.1", "Oldest")):
            self._init_tool(
                tool_contents=SIMPLE_TOOL_CONTENTS.replace('name="Test Tool"', f'name="{name} Tool"'),
                filename=filename,
                version=version,
                tool_id=MULTI_REVISION_TOOL_ID,
            )
        self._add_config("""<toolbox><tool file="tool_v02.xml" /><tool file="tool_v01.xml" /></toolbox>""")

    def _build_search(self) -> ToolBoxSearch:
        schema = AppSchema(GALAXY_CONFIG_SCHEMA_PATH, GALAXY_APP_NAME)
        for option in SEARCH_OPTIONS:
            setattr(self.app.config, option, schema.defaults[option])
        # ToolSearchTuning.from_config also reads index_tool_help, which is not a
        # schema option (GalaxyAppConfiguration sets it from raw kwargs), so the
        # schema-defaults loop above cannot provide it.
        self.app.config.index_tool_help = True
        index_dir = os.path.join(self.test_directory, "tool_search_index")
        self.app.config.tool_search_index_dir = index_dir
        return ToolBoxSearch(self.toolbox, index_dir=index_dir)
