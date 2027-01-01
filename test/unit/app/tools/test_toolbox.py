import hashlib
import json
import logging
import os
import string
import time
from pathlib import Path
from typing import (
    Any,
    cast,
    TYPE_CHECKING,
)
from unittest import mock
from uuid import (
    UUID,
    uuid4,
)

import pytest
import routes

from galaxy import (
    exceptions,
    model,
    queue_worker,
)
from galaxy.app import UniverseApplication
from galaxy.app_unittest_utils.galaxy_mock import MockTrans
from galaxy.app_unittest_utils.toolbox_support import (
    BaseToolBoxTestCase,
    CONFIG_TEST_TOOL_VERSION_1,
    CONFIG_TEST_TOOL_VERSION_2,
    reload_callback,
    SimplifiedToolBox,
)
from galaxy.app_unittest_utils.tools_support import (
    SIMPLE_CAT_TOOL_CONTENTS,
    SIMPLE_TOOL_CONTENTS,
)
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.managers.tools import DynamicToolManager
from galaxy.tool_util.ontologies import ontology_data
from galaxy.tool_util.patches import (
    load_tool_patch_database,
    patches_as_dicts,
    UnreadableToolPatchError,
)
from galaxy.tool_util.unittest_utils import mock_trans
from galaxy.tool_util.unittest_utils.sample_data import (
    SIMPLE_MACRO,
    SIMPLE_TOOL_WITH_MACRO,
)
from galaxy.tool_util.unittest_utils.tool_patches import (
    replace_text_op,
    security_patch,
    write_collection,
)
from galaxy.tool_util_models.dynamic_tool_models import DynamicToolCreatePayload
from galaxy.tools import ToolBox
from galaxy.tools.cache import ToolCache
from galaxy.tools.evaluation import global_tool_errors
from galaxy.tools.source_store import StoredToolSource
from galaxy.tools.source_store.sqlalchemy import SqlAlchemyToolSourceStore
from galaxy.webapps.galaxy.services.tools import ToolsService
from galaxy.workflow import modules

if TYPE_CHECKING:
    from galaxy.tools import Tool

log = logging.getLogger(__name__)

SHED_GUID_V1 = "toolshed.example.org/repos/galaxyproject/example/test_tool/0.1"
SHED_GUID_V2 = "toolshed.example.org/repos/galaxyproject/example/test_tool/0.2"
SHED_TOOL_TEMPLATE = """    <tool file="{path}" guid="{guid}">
        <tool_shed>toolshed.example.org</tool_shed>
        <repository_name>example</repository_name>
        <repository_owner>galaxyproject</repository_owner>
        <installed_changeset_revision>{changeset}</installed_changeset_revision>
        <id>{guid}</id>
        <version>{version}</version>
    </tool>"""
PATCH_DOC = "Jobs whose text started with a dash now pass it as an operand."
GUARDED_TOOL = """<tool id="guarded_tool" name="guarded_tool" version="1.0">
    <command>python '$__tool_directory__/script.py' $param1 > '$out1'</command>
    <inputs><param name="param1" type="text" value=""/></inputs>
    <outputs><data name="out1" format="txt"/></outputs>
</tool>"""
PATCHED_TOOL_TEMPLATE = """<tool id="{id}" name="{id}" version="1.0">
    <command>echo $param1 > '$out1'</command>
    <inputs><param name="param1" type="text" value=""/></inputs>
    <outputs><data name="out1" format="txt"/></outputs>
</tool>"""
QUOTED_PARAM = replace_text_op("command", "$param1 >", "'$param1' >")
# The fix above passes it; the tool without the fix fails it.
UNQUOTED_CHECK = {
    "absent": {"path": "command", "pattern": r"\$param1 >", "reason": "The text reaches the shell unquoted."}
}
# No validator in the tool, patched or not.
VALIDATOR_CHECK = {"present": {"path": "inputs/param/validator", "reason": "The text has no validator."}}

# No version attribute: the tool gets version 1.0.0, while patch keys use only the XML's version.
UNVERSIONED_TOOL = """<tool id="unversioned_tool" name="unversioned_tool">
    <command>echo $param1 > '$out1'</command>
    <inputs><param name="param1" type="text" value=""/></inputs>
    <outputs><data name="out1" format="txt"/></outputs>
</tool>"""


class TestToolBox(BaseToolBoxTestCase):
    def test_load_file(self):
        self._init_tool()
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")

        toolbox = self.toolbox
        assert toolbox.get_tool("test_tool") is not None
        assert toolbox.get_tool("not_a_test_tool") is None

    def test_record_macros(self):
        self._init_tool()
        self._init_tool(
            filename="tool_with_macro.xml",
            tool_contents=SIMPLE_TOOL_WITH_MACRO,
            extra_file_contents=SIMPLE_MACRO.substitute(tool_version="2.0"),
            extra_file_path="external.xml",
        )
        self._add_config("""<toolbox><tool file="tool_with_macro.xml"/><tool file="tool.xml" /></toolbox>""")
        toolbox = self.toolbox
        tool = toolbox.get_tool("test_tool")
        assert tool is not None
        assert len(tool._macro_paths) == 0
        tool = toolbox.get_tool("tool_with_macro")
        assert tool is not None
        assert len(tool._macro_paths) == 1

    def test_wait_for_toolbox_reload_times_out_without_reload(self, caplog, monkeypatch):
        self._init_tool()
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")
        toolbox = self.toolbox

        monkeypatch.setattr("galaxy.app.INSTALLATION_RELOAD_TIMEOUT", 0.01)
        with caplog.at_level(logging.WARNING, logger="galaxy.app"):
            UniverseApplication.wait_for_toolbox_reload(self.app, toolbox)

        assert "Waiting for toolbox reload timed out" in caplog.text

    @pytest.mark.xfail(raises=AssertionError)
    def test_tool_reload_when_macro_is_altered(self):
        self._init_tool(
            filename="tool_with_macro.xml",
            tool_contents=SIMPLE_TOOL_WITH_MACRO,
            extra_file_contents=SIMPLE_MACRO.substitute(tool_version="2.0"),
            extra_file_path="external.xml",
        )
        self._add_config("""<toolbox><tool file="tool_with_macro.xml"/></toolbox>""")
        toolbox = self.toolbox
        tool = toolbox.get_tool("tool_with_macro")
        assert tool is not None
        assert len(tool._macro_paths) == 1
        macro_path = tool._macro_paths[0]
        with open(macro_path, "w") as macro_out:
            macro_out.write(SIMPLE_MACRO.substitute(tool_version="3.0"))

        def check_tool_macro():
            tool = self.toolbox.get_tool("tool_with_macro")
            assert tool.version == "3.0"

        self._try_until_no_errors(check_tool_macro)

    @pytest.mark.xfail(raises=AssertionError)
    def test_tool_reload_for_broken_tool(self):
        self._init_tool(filename="simple_tool.xml", version="1.0")
        self._add_config("""<toolbox><tool file="simple_tool.xml"/></toolbox>""")
        toolbox = self.toolbox
        tool = toolbox.get_tool("test_tool")
        assert tool is not None
        assert tool.version == "1.0"
        assert tool.tool_errors is None
        # Tool is loaded, now let's break it
        tool_path = tool.config_file
        with open(tool.config_file, "w") as out:
            out.write("certainly not a valid tool")

        def check_tool_errors():
            tool = self.toolbox.get_tool("test_tool")
            assert tool is not None
            assert tool.version == "1.0"
            assert tool.tool_errors == "Current on-disk tool is not valid"

        self._try_until_no_errors(check_tool_errors)

        # Tool is still loaded, lets restore it with a new version
        self._init_tool(filename="simple_tool.xml", version="2.0")

        def check_no_tool_errors():
            tool = self.toolbox.get_tool("test_tool")
            assert tool is not None
            assert tool.version == "2.0"
            assert tool.tool_errors is None
            assert tool_path == tool.config_file, "config file"

        self._try_until_no_errors(check_no_tool_errors)

    def _try_until_no_errors(self, f):
        e = None
        for _ in range(40):
            try:
                f()
                return
            except AssertionError as error:
                e = error
                time.sleep(0.25)

        if e:
            raise e

    def test_enforce_tool_profile(self):
        self._init_tool(filename="old_tool.xml", version="1.0", profile="17.01", tool_id="test_old_tool_profile")
        with self.assertRaisesRegex(Exception, r"The tool \[test_new_tool_profile\] targets version 37\.01 of Galaxy"):
            # This will write the file but fail to load the tool
            self._init_tool(filename="new_tool.xml", version="2.0", profile="37.01", tool_id="test_new_tool_profile")
        self._add_config("""<toolbox><tool file="old_tool.xml"/><tool file="new_tool.xml"/></toolbox>""")
        toolbox = self.toolbox
        assert toolbox.get_tool("test_old_tool_profile") is not None
        assert toolbox.get_tool("test_new_tool_profile") is None

    def test_to_dict_in_panel(self):
        for json_conf in [True, False]:
            self._init_tool_in_section(json=json_conf)
            mapper = routes.Mapper()
            mapper.connect("tool_runner", "/test/tool_runner")
            as_dict = self.toolbox.to_dict(mock_trans())
            test_section = self._find_section(as_dict, "t")
            assert len(test_section["elems"]) == 1
            assert test_section["elems"][0]["id"] == "test_tool"

    def test_panel_entry_matches_to_dict(self):
        self._init_tool_in_section()
        mapper = routes.Mapper()
        mapper.connect("tool_runner", "/test/tool_runner")
        tool = self.toolbox.get_tool("test_tool")
        for is_admin in (False, True):
            trans = mock_trans(is_admin=is_admin)
            assert tool.to_panel_entry(trans) == tool.to_dict(trans)
            assert ("config_file" in tool.to_panel_entry(trans)) is is_admin

    def test_panel_entry_leaves_out_data_inputs(self):
        self._init_tool(tool_contents=SIMPLE_CAT_TOOL_CONTENTS)
        self._add_config("""<toolbox><section id="t" name="test"><tool file="tool.xml" /></section></toolbox>""")
        tool = self.toolbox.get_tool("test_tool")
        assert tool.data_inputs
        assert "data_inputs" not in tool.to_panel_entry(mock_trans())

    def test_data_inputs_by_tool_id(self):
        self._init_tool(tool_contents=SIMPLE_CAT_TOOL_CONTENTS)
        self._add_config("""<toolbox><section id="t" name="test"><tool file="tool.xml" /></section></toolbox>""")
        data_inputs = self.toolbox.data_inputs_by_tool_id(mock_trans())
        assert {tool_id: [i.model_dump() for i in inputs] for tool_id, inputs in data_inputs.items()} == {
            "test_tool": [
                {
                    "name": "param1",
                    "extensions": ["tabular"],
                    "multiple": False,
                    "type": "data",
                    "collection_type": None,
                },
                {
                    "name": "repeat1_0|param2",
                    "extensions": ["tabular"],
                    "multiple": False,
                    "type": "data",
                    "collection_type": None,
                },
            ]
        }

    def test_data_inputs_by_tool_id_restricted_to_tool_type(self):
        self._init_tool(tool_contents=SIMPLE_CAT_TOOL_CONTENTS)
        self._add_config("""<toolbox><section id="t" name="test"><tool file="tool.xml" /></section></toolbox>""")
        assert list(self.toolbox.data_inputs_by_tool_id(mock_trans(), tool_type="default")) == ["test_tool"]
        assert self.toolbox.data_inputs_by_tool_id(mock_trans(), tool_type="interactive") == {}

    def test_data_inputs_by_tool_id_skips_tools_without_data_inputs(self):
        self._init_tool_in_section()
        assert self.toolbox.data_inputs_by_tool_id(mock_trans()) == {}

    def test_data_inputs_by_tool_id_applies_panel_filters(self):
        self._init_tool(tool_contents=SIMPLE_CAT_TOOL_CONTENTS)
        self._add_config("""<toolbox><section id="t" name="test"><tool file="tool.xml" /></section></toolbox>""")
        self.toolbox.get_tool("test_tool").allow_user_access = lambda user, attempting_access: False
        assert self.toolbox.data_inputs_by_tool_id(mock_trans()) == {}

    def test_panel_entry_link_uses_url_prefix(self):
        self._init_tool_in_section()
        self.app.config.galaxy_url_prefix = "/galaxy/"
        tool = self.toolbox.get_tool("test_tool")
        assert tool.to_panel_entry(mock_trans())["link"] == "/galaxy/tool_runner?tool_id=test_tool"

    def test_to_dict_out_of_panel(self):
        for json_conf in [True, False]:
            self._init_tool_in_section(json=json_conf)
            mapper = routes.Mapper()
            mapper.connect("tool_runner", "/test/tool_runner")
            as_dict = self.toolbox.to_dict(mock_trans(), in_panel=False)
            assert as_dict[0]["id"] == "test_tool"

    def test_to_dict_omits_tool_tags(self):
        self._init_tool_in_section()
        mapper = routes.Mapper()
        mapper.connect("tool_runner", "/test/tool_runner")

        tool = self.toolbox.get_tool("test_tool")
        tool.tool_tags = ["curated_tag"]

        # The bulk /api/tools payload never carries `tool_tags`; clients pull
        # them from /api/tags/tool_tags (served by ToolsService).
        as_dict = self.toolbox.to_dict(mock_trans(), in_panel=False)
        assert as_dict[0]["id"] == "test_tool"
        assert "tool_tags" not in as_dict[0]

    def test_curated_id_caches_invalidate_on_tool_change(self):
        self._init_tool_in_section()
        mapper = routes.Mapper()
        mapper.connect("tool_runner", "/test/tool_runner")

        tool = self.toolbox.get_tool("test_tool")
        # First access populates the cached id sets.
        assert "curated_tag" not in self.toolbox.curated_tool_tags

        tool.tool_tags = ["curated_tag"]
        tool.edam_operations = ["operation_0224"]
        tool.edam_topics = ["topic_3173"]
        # Re-registering the tool must drop the stale id-set caches; otherwise the
        # favorite-validation API rejects newly-introduced curated tags / EDAM ids.
        self.toolbox.register_tool(tool)

        assert "curated_tag" in self.toolbox.curated_tool_tags
        assert "operation_0224" in self.toolbox.tool_edam_operations
        assert "topic_3173" in self.toolbox.tool_edam_topics

    def test_to_dict_omits_removed_tool(self):
        self._init_tool_in_section()
        mapper = routes.Mapper()
        mapper.connect("tool_runner", "/test/tool_runner")

        # Populate the to_dict payload (and its cache).
        before = self.toolbox.to_dict(mock_trans(), in_panel=False)
        assert any(entry["id"] == "test_tool" for entry in before)

        # Removing the tool must reflect in the next payload — proving the
        # cache is invalidated through observable behavior, not by poking
        # `_tool_to_dict_cache` directly.
        self.toolbox.remove_tool_by_id("test_tool")
        after = self.toolbox.to_dict(mock_trans(), in_panel=False)
        assert not any(entry["id"] == "test_tool" for entry in after)

    def test_to_dict_latest_only(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool"

        all_versions = [entry["id"] for entry in self.toolbox.to_dict(mock_trans(), in_panel=False)]
        assert all_versions == [f"{guid}/0.1", f"{guid}/0.2"]
        latest = [entry["id"] for entry in self.toolbox.to_dict(mock_trans(), in_panel=False, latest_only=True)]
        assert latest == [f"{guid}/0.2"]

    def test_panel_shows_newest_version_placed_in_another_section(self):
        # An update installed into another section leaves the older version in
        # its section; the panel shows the newest version in both, so the
        # latest_only listing covers every tool the panel lists.
        self._init_tool()
        self._add_config(f"""<toolbox tool_path="{self.test_directory}">
    <section id="old" name="Old" version="">
        {CONFIG_TEST_TOOL_VERSION_1}
    </section>
    <section id="new" name="New" version="">
        {CONFIG_TEST_TOOL_VERSION_2}
    </section>
</toolbox>""")
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool"
        trans = mock_trans()

        panel = self.toolbox.to_panel_view(trans, view="default")
        assert panel["old"]["tools"] == [f"{guid}/0.2"]
        assert panel["new"]["tools"] == [f"{guid}/0.2"]
        latest = [entry["id"] for entry in self.toolbox.to_dict(trans, in_panel=False, latest_only=True)]
        assert latest == [f"{guid}/0.2"]

    def test_newest_version_the_user_can_see_replaces_older_versions(self):
        self._init_tool()
        self._add_config(f"""<toolbox tool_path="{self.test_directory}">
    <section id="old" name="Old" version="">
        {CONFIG_TEST_TOOL_VERSION_1}
    </section>
    <section id="new" name="New" version="">
        {CONFIG_TEST_TOOL_VERSION_2}
    </section>
</toolbox>""")
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool"
        self.toolbox.get_tool(f"{guid}/0.2").allow_user_access = lambda user, attempting_access=True: False
        trans = mock_trans()

        panel = self.toolbox.to_panel_view(trans, view="default")
        assert {section_id: section["tools"] for section_id, section in panel.items()} == {"old": [f"{guid}/0.1"]}
        latest = [entry["id"] for entry in self.toolbox.to_dict(trans, in_panel=False, latest_only=True)]
        assert latest == [f"{guid}/0.1"]

    def test_list_tools_by_id(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool"
        trans = mock_trans()

        entries = self.toolbox.list_tools_by_id(trans, [f"{guid}/0.1", "not_installed", f"{guid}/0.1"])
        assert entries == [self.toolbox.get_tool_to_dict(trans, self.toolbox.get_tool(f"{guid}/0.1"))]

    def test_tool_list_response(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool"
        trans = mock_trans()

        response = self.toolbox.tool_list_response(trans)
        assert json.loads(response.body()) == self.toolbox.to_dict(trans, in_panel=False)
        assert self.toolbox.tool_list_response(trans).etag == response.etag

        latest = self.toolbox.tool_list_response(trans, latest_only=True)
        assert json.loads(latest.body()) == self.toolbox.to_dict(trans, in_panel=False, latest_only=True)
        assert latest.etag != response.etag

        self.toolbox.remove_tool_by_id(f"{guid}/0.1")
        after_removal = self.toolbox.tool_list_response(trans)
        assert [entry["id"] for entry in json.loads(after_removal.body())] == [f"{guid}/0.2"]
        assert after_removal.etag != response.etag
        # The ETag is derived from content only: the same listing gets the same tag.
        assert after_removal.etag == latest.etag

    def test_my_tools_panel_view_is_registered(self):
        self._init_tool_in_section()
        mapper = routes.Mapper()
        mapper.connect("tool_runner", "/test/tool_runner")

        panel_views = self.toolbox.panel_view_dicts()
        assert "my_panel" in panel_views
        assert panel_views["my_panel"]["name"] == "My Tools"
        assert panel_views["my_panel"]["view_type"] == "favorites"

        my_tools_panel = self.toolbox.to_panel_view(mock_trans(), view="my_panel")
        assert list(my_tools_panel.keys()) == ["favorites"]
        favorites_section = my_tools_panel["favorites"]
        assert favorites_section["model_class"] == "ToolSection"
        assert favorites_section["name"] == "Favorites"
        assert favorites_section["tools"] == []

    def test_panel_view_referencing_tool_by_old_id_loads_while_toolbox_is_built(self):
        # Panel views are rendered from within ToolBox.__init__, before any
        # toolbox is registered on the app.
        self._init_tool()
        self._setup_two_versions_in_config()
        self._setup_two_versions()
        self.app.config.panel_views = [
            {
                "id": "old_id_view",
                "name": "Old Id View",
                "type": "generic",
                "items": [{"type": "tool", "id": "test_tool"}],
            }
        ]

        assert "old_id_view" in self.toolbox.panel_view_dicts()

    def test_lineage_for_tool_registered_outside_of_panel_load(self):
        # `register_tool` is how built-in converters and hidden tools enter the
        # toolbox, and it registers no lineage. Resolving one must not depend on
        # the toolbox already being the one registered on the app.
        self._init_tool()
        self._add_config("""<toolbox></toolbox>""")
        toolbox = self.toolbox
        hidden_tool = toolbox.load_hidden_tool(self._tool_path())
        self.app._toolbox = None

        lineage = toolbox._lineage_map.get("test_tool")
        assert lineage is not None
        assert hidden_tool.version in lineage.tool_versions

    def test_out_of_panel_filtering(self):
        self._init_tool_in_section()

        mapper = routes.Mapper()
        mapper.connect("tool_runner", "/test/tool_runner")
        as_dict = self.toolbox.to_dict(mock_trans(), in_panel=False)
        assert len(as_dict) == 1

        def allow_user_access(user, attempting_access):
            assert not attempting_access
            return False

        # Disable access to the tool, make sure it is filtered out.
        self.toolbox.get_tool("test_tool").allow_user_access = allow_user_access
        as_dict = self.toolbox.to_dict(mock_trans(), in_panel=False)
        assert len(as_dict) == 0, as_dict

    def test_curated_tool_tags_by_id_skips_tools_the_user_cannot_access(self):
        tool = self._init_curated_tag_tool()
        assert self.toolbox.curated_tool_tags_by_id(mock_trans()) == {"test_tool": ["curated_tag"]}

        def deny_access(user, attempting_access: bool = True) -> bool:
            return False

        tool.allow_user_access = deny_access  # type: ignore[method-assign]
        assert self.toolbox.curated_tool_tags_by_id(mock_trans()) == {}

    def test_curated_tool_tags_by_id_skips_hidden_tools(self):
        tool = self._init_curated_tag_tool()
        tool.hidden = True
        assert self.toolbox.curated_tool_tags_by_id(mock_trans()) == {}

    def _init_curated_tag_tool(self) -> "Tool":
        self._init_tool_in_section()
        tool = self.toolbox.get_tool("test_tool")
        tool.tool_tags = ["curated_tag"]
        return tool

    def _setup_dynamic_tool_test(self) -> "Tool":
        self._init_tool()
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")
        tool = self.toolbox.get_tool("test_tool")
        tool.app.dynamic_tool_manager = DynamicToolManager(self.app)
        return tool

    def _persist_user(self, with_user_tool_execute_role: bool = False) -> model.User:
        session = self.app.model.context
        user = model.User(email=f"u_{uuid4().hex}@example.com", password="pw")
        session.add(user)
        if with_user_tool_execute_role:
            role = model.Role(
                name=f"udt_exec_{uuid4().hex[:8]}",
                description="user tool execute",
                type=model.Role.types.USER_TOOL_EXECUTE,
                deleted=False,
            )
            session.add(role)
            session.add(model.UserRoleAssociation(user, role))
        session.commit()
        return user

    def _persist_dynamic_tool(
        self, public: bool, active: bool = True, owner: model.User | None = None
    ) -> model.DynamicTool:
        session = self.app.model.context
        dyn = model.DynamicTool(
            tool_format="GalaxyUserTool",
            tool_id=f"udt_{uuid4().hex[:8]}",
            tool_version="0.1",
            uuid=uuid4(),
            value={"name": "test", "class": "GalaxyUserTool", "version": "0.1"},
            public=public,
            active=active,
        )
        session.add(dyn)
        session.flush()
        if owner is not None:
            session.add(model.UserDynamicToolAssociation(user_id=owner.id, dynamic_tool_id=dyn.id))
        session.commit()
        return dyn

    def _snapshot(self, tool: "Tool", dyn: model.DynamicTool) -> None:
        tool.dynamic_tool_id = dyn.id
        tool.dynamic_tool_uuid = dyn.uuid if isinstance(dyn.uuid, UUID) else None
        tool.is_unprivileged_tool = not bool(dyn.public)
        tool.dynamic_tool_active = bool(dyn.active)

    def test_allow_user_access_non_dynamic_tool(self):
        tool = self._setup_dynamic_tool_test()
        some_user = self._persist_user()
        assert tool.allow_user_access(None) is True
        assert tool.allow_user_access(some_user) is True

    def test_allow_user_access_for_non_unprivileged_tool(self):
        tool = self._setup_dynamic_tool_test()
        dyn = self._persist_dynamic_tool(public=True)
        self._snapshot(tool, dyn)
        some_user = self._persist_user()

        assert tool.is_unprivileged_tool is False
        assert tool.allow_user_access(None) is True
        assert tool.allow_user_access(some_user) is True

    def test_allow_user_access_denies_anonymous_for_unprivileged_tool(self):
        tool = self._setup_dynamic_tool_test()
        dyn = self._persist_dynamic_tool(public=False)
        self._snapshot(tool, dyn)

        assert tool.is_unprivileged_tool is True
        assert tool.allow_user_access(None) is False

    def test_allow_user_access_unprivileged_tool_grants_only_to_owner_with_role(self):
        tool = self._setup_dynamic_tool_test()
        owner = self._persist_user(with_user_tool_execute_role=True)
        dyn = self._persist_dynamic_tool(public=False, owner=owner)
        self._snapshot(tool, dyn)

        assert tool.allow_user_access(owner) is True

        other_with_role = self._persist_user(with_user_tool_execute_role=True)
        assert tool.allow_user_access(other_with_role) is False

        other_no_role = self._persist_user(with_user_tool_execute_role=False)
        assert tool.allow_user_access(other_no_role) is False

        tool.dynamic_tool_active = False
        assert tool.allow_user_access(owner) is False

    def test_allow_user_access_with_detached_dynamic_tool_does_not_raise(self):
        """Regression: booby-trap the ORM row so any read raises; allow_user_access
        must rely on the snapshot only."""
        tool = self._setup_dynamic_tool_test()

        detached = mock.MagicMock()
        type(detached).public = property(lambda self: (_ for _ in ()).throw(Exception("not bound")))
        type(detached).active = property(lambda self: (_ for _ in ()).throw(Exception("not bound")))
        tool.dynamic_tool = detached

        dyn = self._persist_dynamic_tool(public=False)
        self._snapshot(tool, dyn)

        assert tool.allow_user_access(None) is False
        some_user = self._persist_user(with_user_tool_execute_role=True)
        assert tool.allow_user_access(some_user) is False

    def _create_detached_dynamic_tool(self) -> tuple[UUID, int]:
        assert self.toolbox
        self.app.config.enable_beta_tool_formats = True
        payload = DynamicToolCreatePayload(
            representation={"class": "GalaxyTool", "name": "Test Tool", "version": "0.1", "shell_command": "echo 42"}
        )
        dynamic_tool = DynamicToolManager(self.app).create_tool(payload)
        assert isinstance(dynamic_tool.uuid, UUID)
        tool_uuid, dynamic_tool_id = dynamic_tool.uuid, dynamic_tool.id
        # End of request: the commit expires the row, removing the scoped session detaches it.
        session = self.app.model.context
        session.commit()
        session.remove()
        return tool_uuid, dynamic_tool_id

    def test_to_dict_with_detached_dynamic_tool(self):
        tool_uuid, _ = self._create_detached_dynamic_tool()
        tool = self.toolbox.get_tool(tool_uuid=tool_uuid)
        assert tool.to_dict(mock_trans())["uuid"] == str(tool_uuid)
        as_dict = self.toolbox.to_dict(mock_trans(), in_panel=False)
        assert str(tool_uuid) in [t.get("uuid") for t in as_dict]

    def test_save_to_step_with_detached_dynamic_tool(self):
        tool_uuid, dynamic_tool_id = self._create_detached_dynamic_tool()
        trans = cast(ProvidesHistoryContext, MockTrans(app=self.app))
        module = modules.module_factory.from_dict(trans, {"type": "tool", "tool_uuid": str(tool_uuid)})
        step = model.WorkflowStep()
        module.save_to_step(step, detached=True)
        # save_to_step sets the relationship; the foreign key is only filled in on flush.
        assert step.dynamic_tool is not None
        assert step.dynamic_tool.id == dynamic_tool_id

    def _find_section(self, as_dict, section_id):
        for elem in as_dict:
            if elem.get("id") == section_id:
                assert elem["model_class"] == "ToolSection"
                return elem
        raise AssertionError(f"Failed to find section with id [{section_id}]")

    def test_tool_shed_properties(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()

        test_tool = self.toolbox.get_tool("test_tool")
        assert test_tool.tool_shed == "github.com"
        assert test_tool.repository_owner == "galaxyproject"
        assert test_tool.repository_name == "example"
        # TODO: Not deterministc, probably should be?
        assert test_tool.installed_changeset_revision in ["1", "2"]

    def test_reload_tool_by_id_keeps_shed_identity(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool/0.1"
        old_tool = self.toolbox.get_tool(guid, exact=True)

        message, status = self.toolbox.reload_tool_by_id(guid)

        assert status == "done", message
        new_tool = self.toolbox.get_tool(guid, exact=True)
        assert new_tool is not old_tool
        assert (new_tool.id, new_tool.guid, new_tool.old_id) == (guid, guid, "test_tool")
        assert (new_tool.tool_shed, new_tool.repository_owner, new_tool.repository_name) == (
            "github.com",
            "galaxyproject",
            "example",
        )
        assert new_tool.installed_changeset_revision == old_tool.installed_changeset_revision

    def _patch_shed_v1(self, op=None):
        op = op or replace_text_op("command", 'echo "$param1"', 'echo -- "$param1"')
        collection = write_collection(
            Path(self.test_directory) / "patches",
            {
                "galaxyproject/example/test_tool/0.1.yml": security_patch([op], "unusual_inputs", PATCH_DOC),
            },
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        self.app.tool_shed_repository_cache = None
        tools = []
        for changeset, guid in enumerate((SHED_GUID_V1, SHED_GUID_V2), 1):
            version = guid.rsplit("/", 1)[1]
            path = f"toolshed.example.org/repos/galaxyproject/example/{changeset}/example/tool.xml"
            tool_file = Path(self.test_directory) / path
            tool_file.parent.mkdir(parents=True)
            tool_file.write_text(
                string.Template(SIMPLE_TOOL_CONTENTS).safe_substitute(
                    version=version, profile="16.01", tool_id="test_tool"
                )
            )
            tools.append(SHED_TOOL_TEMPLATE.format(path=path, guid=guid, changeset=changeset, version=version))
        tools_xml = "\n".join(tools)
        self._add_config(f'<toolbox tool_path="{self.test_directory}">\n{tools_xml}\n</toolbox>')

    def test_tool_patch_applies_to_keyed_version_only(self):
        self._patch_shed_v1()
        patched = self.toolbox.get_tool(SHED_GUID_V1, exact=True)
        unpatched = self.toolbox.get_tool(SHED_GUID_V2, exact=True)

        assert patched.patch is not None
        assert [(s.state, s.key, s.reproducibility_doc) for s in patched.patch.states] == [
            ("applied", "galaxyproject/example/test_tool/0.1", PATCH_DOC)
        ]
        assert 'echo -- "$param1"' in patched.command
        assert 'echo -- "$param1"' in patched.tool_source.to_string()
        assert patched.to_panel_entry(mock_trans(is_admin=True))["patches"] == patches_as_dicts(patched.patch)
        assert unpatched.patch is None
        assert 'echo "$param1"' in unpatched.command
        assert "patches" not in unpatched.to_panel_entry(mock_trans(is_admin=True))

    def test_tool_patches_shown_to_admins_only(self):
        self._patch_shed_v1()
        patched = self.toolbox.get_tool(SHED_GUID_V1, exact=True)
        user, anonymous, admin = mock_trans(), mock_trans(has_user=False), mock_trans(is_admin=True)

        for trans in (user, anonymous):
            assert "patches" not in patched.to_panel_entry(trans)
            assert "patches" not in patched.to_dict(trans)
        assert patched.to_panel_entry(admin)["patches"] == patches_as_dicts(patched.patch)
        # The toolbox caches admin and non-admin payloads apart; neither leaks into the other.
        for trans in (user, admin, anonymous, admin, user):
            (entry,) = [e for e in self.toolbox.to_dict(trans, in_panel=False) if e["id"] == SHED_GUID_V1]
            assert ("patches" in entry) is trans.user_is_admin

    def test_tool_patches_parse_from_disk_instead_of_unpatched_store_rows(self):
        self._patch_shed_v1()
        config_file = self.toolbox.get_tool(SHED_GUID_V1, exact=True).config_file
        store = SqlAlchemyToolSourceStore(f"sqlite:///{Path(self.test_directory) / 'store.sqlite'}")
        store.store(
            StoredToolSource(
                hash="unpatched",
                tool_source_class="XmlToolSource",
                raw_source=Path(config_file).read_text().replace("Test Tool", "Stored Row"),
                tool_id=SHED_GUID_V1,
                source_path=os.path.abspath(config_file),
            )
        )
        self.app.config.use_cached_toolbox = True
        self.app.tool_source_store = store
        tool_patches, self.app.tool_patches = self.app.tool_patches, None
        # without patches configured the stored row is served
        assert self.toolbox.get_expanded_tool_source(config_file, tool_id=SHED_GUID_V1).parse_name() == "Stored Row"
        self.app.tool_patches = tool_patches

        tool_source = self.toolbox.get_expanded_tool_source(config_file, tool_id=SHED_GUID_V1)

        assert tool_source.parse_name() == "Test Tool"
        assert 'echo -- "$param1"' in tool_source.to_string()
        assert tool_source.patch_state is not None
        assert [s.state for s in tool_source.patch_state.states] == ["applied"]

    def test_reload_tool_by_id_keeps_tool_patch(self):
        self._patch_shed_v1()
        old_tool = self.toolbox.get_tool(SHED_GUID_V1, exact=True)

        message, status = self.toolbox.reload_tool_by_id(SHED_GUID_V1)

        assert status == "done", message
        reloaded = self.toolbox.get_tool(SHED_GUID_V1, tool_version="0.1", exact=True)
        assert reloaded is not old_tool
        assert reloaded.patch is not None and reloaded.patch.states[0].state == "applied"
        assert 'echo -- "$param1"' in reloaded.command

    def test_tool_whose_security_patch_cant_be_read_is_not_loaded(self, caplog):
        self._patch_shed_v1(op={"future_op": {"path": "command"}})
        with caplog.at_level(logging.ERROR):
            assert self.toolbox.get_tool(SHED_GUID_V1, exact=True) is None
        # the other version has no patch file, so it still loads
        assert self.toolbox.get_tool(SHED_GUID_V2, exact=True) is not None

        (error,) = [r for r in caplog.records if "is not loaded" in r.getMessage()]
        assert error.exc_info is None
        assert "galaxyproject/example/test_tool/0.1 is not loaded" in error.getMessage()
        assert "patches/galaxyproject/example/test_tool/0.1.yml" in error.getMessage()
        # shown to admins at /admin/error_stack
        assert global_tool_errors.error_stack[0]["error"] == error.getMessage()

    def test_toolbox_reload_does_not_recover_a_tool_whose_patch_became_unreadable(self):
        tool_dir = Path(self.test_directory)
        tool_file = tool_dir / "patched_tool.xml"
        tool_file.write_text(PATCHED_TOOL_TEMPLATE.format(id="patched_tool"))
        rel = "_local/patched_tool/1.0.yml"
        patch = security_patch([replace_text_op("command", "$param1 >", "'$param1' >")], "unusual_inputs", PATCH_DOC)
        self.app.tool_patches = load_tool_patch_database([str(write_collection(tool_dir / "patches", {rel: patch}))])
        self._add_config(f'<toolbox tool_path="{tool_dir}"><tool file="patched_tool.xml" /></toolbox>')
        assert self.toolbox.get_tool("patched_tool") is not None

        broken = write_collection(tool_dir / "broken", {rel: {**patch, "ops": [{"future_op": {"path": "command"}}]}})
        self.app.tool_patches = load_tool_patch_database([str(broken)])
        reload_callback(self)

        assert self.toolbox.get_tool("patched_tool") is None

    def _break_shed_v1_patch(self):
        broken = write_collection(
            Path(self.test_directory) / "broken",
            {
                "galaxyproject/example/test_tool/0.1.yml": security_patch(
                    [{"future_op": {"path": "command"}}], "unusual_inputs", PATCH_DOC
                )
            },
        )
        self.app.tool_patches = load_tool_patch_database([str(broken)])

    def test_reloading_a_tool_whose_patch_became_unreadable_removes_every_copy(self):
        self._patch_shed_v1()
        # each reload registers another copy under the tool's old id
        assert self.toolbox.reload_tool_by_id(SHED_GUID_V1)[1] == "done"
        assert self.toolbox.get_tool("test_tool", tool_version="0.1").version == "0.1"

        self._break_shed_v1_patch()
        message, status = self.toolbox.reload_tool_by_id(SHED_GUID_V1)

        assert status == "error"
        assert "galaxyproject/example/test_tool/0.1 is not loaded" in message
        assert self.toolbox.get_tool(SHED_GUID_V1, exact=True) is None
        assert self.toolbox.get_tool(SHED_GUID_V2, exact=True) is not None
        assert {t.version for t in self.toolbox.get_tool("test_tool", get_all_versions=True)} == {"0.2"}

    def test_removing_a_refused_version_keeps_the_other_versions_of_a_local_tool(self):
        tool_dir = Path(self.test_directory)
        for version in ("1.0", "2.0"):
            contents = PATCHED_TOOL_TEMPLATE.format(id="local_tool").replace('version="1.0"', f'version="{version}"')
            (tool_dir / f"tool_{version}.xml").write_text(contents)
        self._add_config(
            f'<toolbox tool_path="{tool_dir}"><tool file="tool_1.0.xml" /><tool file="tool_2.0.xml" /></toolbox>'
        )
        assert self.toolbox.get_tool("local_tool").version == "2.0"

        patch = security_patch([{"future_op": {"path": "command"}}], "unusual_inputs", PATCH_DOC)
        broken = write_collection(tool_dir / "broken", {"_local/local_tool/2.0.yml": patch})
        self.app.tool_patches = load_tool_patch_database([str(broken)])
        assert self.toolbox.reload_tool_by_id("local_tool")[1] == "error"

        assert self.toolbox.get_tool("local_tool").version == "1.0"
        assert self.toolbox.get_tool("local_tool", tool_version="2.0").version == "1.0"
        assert self.toolbox._tool_panel["tool_local_tool"].version == "1.0"
        assert self.app.tool_cache.get_tool(tool_dir / "tool_2.0.xml") is None
        assert self.app.tool_cache.get_tool(tool_dir / "tool_1.0.xml") is not None

    def test_toolbox_reload_drops_a_refused_data_manager_and_converter(self):
        tool_dir = Path(self.test_directory)
        for tool_id in ("refused", "kept"):
            (tool_dir / f"{tool_id}.xml").write_text(PATCHED_TOOL_TEMPLATE.format(id=tool_id))
        rel = "_local/refused/1.0.yml"
        patch = security_patch([QUOTED_PARAM], "unusual_inputs", PATCH_DOC)
        self.app.tool_patches = load_tool_patch_database([str(write_collection(tool_dir / "patches", {rel: patch}))])
        self._add_config(
            f'<toolbox tool_path="{tool_dir}"><tool file="refused.xml" /><tool file="kept.xml" /></toolbox>'
        )
        old_toolbox = self.toolbox
        tools = {tool_id: old_toolbox.get_tool(tool_id) for tool_id in ("refused", "kept")}
        old_toolbox.data_manager_tools = dict(tools)
        registry = self.app.datatypes_registry
        registry.converter_tools = set(tools.values())
        registry.datatype_converters = {"txt": {"a": tools["refused"], "b": tools["kept"]}}
        assert set(registry.get_converters_by_datatype("txt")) == {"a", "b"}

        broken = write_collection(tool_dir / "broken", {rel: {**patch, "ops": [{"future_op": {"path": "command"}}]}})
        self.app.tool_patches = load_tool_patch_database([str(broken)])
        self.app.tool_cache.cleanup(self.app.tool_patches)
        # the parts of a reload that need more than this test's app
        self.app.config.tool_path = self.test_directory
        stubbed_toolbox = mock.patch.multiple(
            queue_worker, ToolBox=lambda *args, **kwds: SimplifiedToolBox(self), load_lib_tools=mock.Mock()
        )
        stubbed_registry = mock.patch.multiple(
            registry, load_datatype_converters=mock.Mock(), load_external_metadata_tool=mock.Mock()
        )
        with stubbed_toolbox, stubbed_registry:
            queue_worker._get_new_toolbox(self.app)

        assert self.app.toolbox is not old_toolbox
        assert self.app.toolbox.data_manager_tools == {"kept": tools["kept"]}
        assert registry.datatype_converters == {"txt": {"b": tools["kept"]}}
        assert registry.converter_tools == {tools["kept"]}
        assert set(registry.get_converters_by_datatype("txt")) == {"b"}

        # reloading only that tool drops it from the toolbox in use
        assert "tool_refused" in old_toolbox._tool_panel
        assert old_toolbox.reload_tool_by_id("refused")[1] == "error"
        assert old_toolbox.data_manager_tools == {"kept": tools["kept"]}
        assert "tool_refused" not in old_toolbox._tool_panel

    def test_refusing_a_file_drops_a_copy_loaded_through_a_link_without_resolving_other_tools(self):
        tool_dir = Path(self.test_directory).resolve()
        (tool_dir / "release").mkdir()
        for tool_id in ("refused", "kept"):
            (tool_dir / "release" / f"{tool_id}.xml").write_text(PATCHED_TOOL_TEMPLATE.format(id=tool_id))
        linked = tool_dir / "current"
        linked.symlink_to(tool_dir / "release")
        self._add_config(f'<toolbox tool_path="{linked}"><tool file="refused.xml" /><tool file="kept.xml" /></toolbox>')
        assert self.toolbox.get_tool("refused") is not None
        assert self.app.tool_cache.get_tool(linked / "refused.xml") is not None

        patch = security_patch([{"future_op": {"path": "command"}}], "unusual_inputs", PATCH_DOC)
        broken = write_collection(tool_dir / "broken", {"_local/refused/1.0.yml": patch})
        self.app.tool_patches = load_tool_patch_database([str(broken)])
        with mock.patch("os.path.realpath", wraps=os.path.realpath) as realpath:
            with pytest.raises(UnreadableToolPatchError):
                self.toolbox.load_tool(tool_dir / "release" / "refused.xml")

        assert self.toolbox.get_tool("refused") is None
        assert self.app.tool_cache.get_tool(linked / "refused.xml") is None
        assert self.app.tool_cache.get_tool_by_id("refused") is None
        assert self.toolbox.get_tool("kept") is not None
        assert self.app.tool_cache.get_tool(linked / "kept.xml") is not None
        # a server has thousands of other tools, and each refusal would resolve them all
        assert not [call for call in realpath.call_args_list if str(call.args[0]).endswith("kept.xml")]

    def test_tool_loaded_for_its_config_entry_is_not_registered(self):
        self._patch_shed_v1(op={"future_op": {"path": "command"}})
        assert self.toolbox.get_tool(SHED_GUID_V1, exact=True) is None
        shed_dir = Path(self.test_directory) / "toolshed.example.org"
        config_file = shed_dir / "repos/galaxyproject/example/1/example/tool.xml"
        # nor is its code run
        config_file.write_text(config_file.read_text().replace("</tool>", '<code file="broken.py" /></tool>'))
        (config_file.parent / "broken.py").write_text("raise Exception('code of a refused tool ran')")

        tool = self.toolbox.load_tool_for_config(config_file, guid=SHED_GUID_V1)

        assert (tool.guid, tool.version) == (SHED_GUID_V1, "0.1")
        assert self.toolbox.get_tool(SHED_GUID_V1, exact=True) is None
        assert self.app.tool_cache.get_tool_by_id(SHED_GUID_V1) is None

    def test_toolbox_reload_rechecks_a_patch_whose_guarded_script_changed(self):
        tool_dir = Path(self.test_directory)
        (tool_dir / "guarded_tool.xml").write_text(GUARDED_TOOL)
        script = tool_dir / "script.py"
        script.write_text("print('v1')\n")
        collection = write_collection(
            tool_dir / "patches",
            {
                "_local/guarded_tool/1.0.yml": security_patch(
                    [replace_text_op("command", "$param1 >", "'$param1' >")],
                    "unusual_inputs",
                    PATCH_DOC,
                    script_sha256={"path": "script.py", "sha256": hashlib.sha256(script.read_bytes()).hexdigest()},
                )
            },
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        self._add_config(f'<toolbox tool_path="{tool_dir}"><tool file="guarded_tool.xml" /></toolbox>')
        assert [s.state for s in self.toolbox.get_tool("guarded_tool").patch.states] == ["applied"]

        script.write_text("print('v2')\n")
        reload_callback(self)

        reloaded = self.toolbox.get_tool("guarded_tool")
        assert [s.state for s in reloaded.patch.states] == ["mismatch"]
        assert "'$param1' >" not in reloaded.command

    def test_toolbox_reload_keys_an_unversioned_tool_like_its_load(self):
        tool_dir = Path(self.test_directory)
        tool_file = tool_dir / "unversioned_tool.xml"
        tool_file.write_text(UNVERSIONED_TOOL)
        collection = write_collection(
            tool_dir / "patches",
            {
                "_local/unversioned_tool/1.0.0.yml": security_patch(
                    [replace_text_op("command", "$param1 >", "'$param1' >")], "unusual_inputs", PATCH_DOC
                )
            },
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        self._add_config(f'<toolbox tool_path="{tool_dir}"><tool file="unversioned_tool.xml" /></toolbox>')
        tool = self.toolbox.get_tool("unversioned_tool")
        # Loading has no key for the tool, so the 1.0.0 file doesn't apply to it.
        assert tool.version == "1.0.0"
        assert tool.patch is None

        reload_callback(self)
        assert self.toolbox.get_tool("unversioned_tool") is tool

        self._edit_tool_file(tool_file, UNVERSIONED_TOOL.replace("echo", "echo -n"))
        reload_callback(self)
        reloaded = self.toolbox.get_tool("unversioned_tool")
        assert reloaded is not tool
        assert reloaded.patch is None
        assert "echo -n" in reloaded.command

    def test_toolbox_reload_treats_a_failing_patch_digest_as_stale(self, caplog, monkeypatch):
        tool_dir = Path(self.test_directory)
        names = ("failing_tool", "edited_tool", "kept_tool")
        files = {}
        for name in names:
            (tool_dir / f"{name}.xml").write_text(PATCHED_TOOL_TEMPLATE.format(id=name))
            files[f"_local/{name}/1.0.yml"] = security_patch(
                [replace_text_op("command", "$param1 >", "'$param1' >")], "unusual_inputs", PATCH_DOC
            )
        tool_patches = load_tool_patch_database([str(write_collection(tool_dir / "patches", files))])
        self.app.tool_patches = tool_patches
        tool_entries = "".join(f'<tool file="{name}.xml" />' for name in names)
        self._add_config(f'<toolbox tool_path="{tool_dir}">{tool_entries}</toolbox>')
        loaded = {name: self.toolbox.get_tool(name) for name in names}
        assert all(tool.patch.states[0].state == "applied" for tool in loaded.values())

        tool_digest = tool_patches.tool_digest

        def failing_digest(key, tool_path=None):
            if "failing_tool" in key:
                raise RuntimeError("digest failed")
            return tool_digest(key, tool_path)

        monkeypatch.setattr(tool_patches, "tool_digest", failing_digest)
        edited = tool_dir / "edited_tool.xml"
        self._edit_tool_file(edited, edited.read_text().replace("echo", "echo -n"))
        with caplog.at_level(logging.WARNING, logger="galaxy.tools.cache"):
            reload_callback(self)

        assert self.toolbox.get_tool("failing_tool") is not loaded["failing_tool"]
        assert "echo -n" in self.toolbox.get_tool("edited_tool").command
        assert self.toolbox.get_tool("kept_tool") is loaded["kept_tool"]
        (warning,) = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        failing_path = str(tool_dir / "failing_tool.xml")
        assert (
            warning == f"Reloading tool failing_tool from {failing_path}: can't check its patch digest: digest failed"
        )

    def _exposed_tool(self, checks) -> Path:
        tool_dir = Path(self.test_directory)
        tool_file = tool_dir / "exposed_tool.xml"
        tool_file.write_text(PATCHED_TOOL_TEMPLATE.format(id="exposed_tool"))
        collection = write_collection(
            tool_dir / "patches",
            {"_local/exposed_tool/1.0.yml": security_patch([QUOTED_PARAM], "unusual_inputs", PATCH_DOC, checks=checks)},
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        self._add_config(f'<toolbox tool_path="{tool_dir}"><tool file="exposed_tool.xml" /></toolbox>')
        return collection

    def test_exposed_tool_loads_shows_its_failing_checks_and_warns_once(self, caplog):
        self._exposed_tool([UNQUOTED_CHECK, VALIDATOR_CHECK])
        with caplog.at_level(logging.WARNING, logger="galaxy.tool_util.patches"):
            tool = self.toolbox.get_tool("exposed_tool")
            message, status = self.toolbox.reload_tool_by_id("exposed_tool")
            assert status == "done", message
            reloaded = self.toolbox.get_tool("exposed_tool", tool_version="1.0", exact=True)
            # a second toolbox, parsing the tool again
            self.app.tool_cache = ToolCache()
            reload_callback(self)
            fresh = self.toolbox.get_tool("exposed_tool")

        assert (tool is reloaded, reloaded is fresh, tool is fresh) == (False, False, False)
        for loaded in (tool, reloaded, fresh):
            assert "'$param1' >" in loaded.command
            assert [(s.state, s.checks, s.failed_checks) for s in loaded.patch.states] == [
                ("applied", "failed", ["The text has no validator."]),
                ("exposed", "failed", ["The text has no validator."]),
            ]
        patches = tool.to_dict(mock_trans(is_admin=True))["patches"]
        assert patches == patches_as_dicts(tool.patch)
        assert [(p["state"], p["checks"], p["failed_checks"]) for p in patches] == [
            ("applied", "failed", ["The text has no validator."]),
            ("exposed", "failed", ["The text has no validator."]),
        ]
        exposed = [r.getMessage() for r in caplog.records if " is exposed: " in r.getMessage()]
        assert exposed == [
            (
                "tool patches: _local/exposed_tool/1.0 is exposed: test-patches 2026.11.25"
                ' patches/_local/exposed_tool/1.0.yml fails "The text has no validator."'
            )
        ]

    def test_toolbox_reload_evaluates_a_tool_again_when_a_check_changes(self):
        collection = self._exposed_tool([UNQUOTED_CHECK, VALIDATOR_CHECK])
        shadowed = write_collection(
            Path(self.test_directory) / "shadowed",
            {"_local/exposed_tool/1.0.yml": security_patch([QUOTED_PARAM], "unusual_inputs", PATCH_DOC)},
            name="shadowed",
        )
        paths = [str(collection), str(shadowed)]
        self.app.tool_patches = load_tool_patch_database(paths)
        tool = self.toolbox.get_tool("exposed_tool")
        assert [s.state for s in tool.patch.states] == ["applied", "exposed"]

        # the same collections, loaded again: the tool stays cached
        self.app.tool_patches = load_tool_patch_database(paths)
        reload_callback(self)
        assert self.toolbox.get_tool("exposed_tool") is tool

        # the supplier's failing check removed: the tool loads again, no longer exposed
        write_collection(
            collection,
            {
                "_local/exposed_tool/1.0.yml": security_patch(
                    [QUOTED_PARAM], "unusual_inputs", PATCH_DOC, checks=[UNQUOTED_CHECK]
                )
            },
        )
        self.app.tool_patches = load_tool_patch_database(paths)
        reload_callback(self)
        reloaded = self.toolbox.get_tool("exposed_tool")
        assert reloaded is not tool
        assert [(s.state, s.checks) for s in reloaded.patch.states] == [("applied", "passed")]

        # a failing check added to the shadowed collection: loaded again, exposed by it
        write_collection(
            shadowed,
            {
                "_local/exposed_tool/1.0.yml": security_patch(
                    [QUOTED_PARAM], "unusual_inputs", PATCH_DOC, checks=[VALIDATOR_CHECK]
                )
            },
            name="shadowed",
        )
        self.app.tool_patches = load_tool_patch_database(paths)
        reload_callback(self)
        exposed = self.toolbox.get_tool("exposed_tool")
        assert exposed is not reloaded
        assert [(s.state, s.collection.name, s.checks) for s in exposed.patch.states] == [
            ("applied", "test-patches", "passed"),
            ("exposed", "shadowed", "failed"),
        ]

    def _edit_tool_file(self, path: Path, text: str) -> None:
        """Rewrite a cached tool's file so the next cleanup sees the change.

        The cache hashes tool files lazily (the toolbox watcher's thread starts hashing), and only compares hashes
        when the file's mtime moved, so hash the old content first and give the new one a later mtime.

        Stops the watchers first, or their thread could notice the edit and reload the toolbox as well as the test.
        The test's own reload starts them again.
        """
        self.app.watchers.shutdown()
        self.app.tool_cache.assert_hashes_initialized()
        mtime = path.stat().st_mtime
        path.write_text(text)
        os.utime(path, (mtime + 1, mtime + 1))

    def test_tool_shed_properties_only_on_installed_tools(self):
        self._init_tool()
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")
        toolbox = self.toolbox
        test_tool = toolbox.get_tool("test_tool")
        assert test_tool.tool_shed is None
        assert test_tool.repository_name is None
        assert test_tool.repository_owner is None
        assert test_tool.installed_changeset_revision is None

    def test_tool_shed_request_version(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()

        test_tool = self.toolbox.get_tool("test_tool", tool_version="0.1")
        assert test_tool.version == "0.1"

        test_tool = self.toolbox.get_tool("test_tool", tool_version="0.2")
        assert test_tool.version == "0.2"

        # there is no version 3, return newest version
        test_tool = self.toolbox.get_tool("test_tool", tool_version="3")
        assert test_tool.version == "0.2"

    def test_tools_service_exact_lookup(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        service = ToolsService(
            config=self.app.config,
            toolbox_search=cast(Any, None),
            security=self.app.security,
            history_manager=cast(Any, None),
        )
        trans = cast(Any, mock.MagicMock(app=mock.MagicMock(toolbox=self.toolbox)))
        guid = "github.com/galaxyproject/example/test_tool/"

        def exact_version(tool_id, tool_version=None):
            return service._get_tool(trans, tool_id, tool_version=tool_version, exact=True).version

        assert exact_version("test_tool", "0.1") == "0.1"
        assert exact_version("test_tool") == "0.2"
        assert exact_version(f"{guid}0.1") == "0.1"
        assert exact_version(f"{guid}0.1", "0.1") == "0.1"
        assert exact_version(guid.rstrip("/"), "0.1") == "0.1"
        assert exact_version(guid.rstrip("/")) == "0.2"
        for tool_id, tool_version in [
            ("test_tool", "0.3"),
            (f"{guid}0.3", None),
            (f"{guid}0.1", "0.2"),
            (guid.rstrip("/"), "0.3"),
        ]:
            with pytest.raises(exceptions.ObjectNotFound):
                exact_version(tool_id, tool_version)

    def test_exact_lookup_matches_tool_id_not_version(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        unversioned = "github.com/galaxyproject/example/test_tool"

        # Non-exact lookups resolve an unversioned guid through its lineage.
        assert self.toolbox.get_tool(unversioned, tool_version="0.1").id == f"{unversioned}/0.1"
        assert self.toolbox.has_tool(unversioned, tool_version="0.1")
        assert self.toolbox.get_tool(unversioned, tool_version="0.1", exact=True) is None
        assert not self.toolbox.has_tool(unversioned, tool_version="0.1", exact=True)
        assert self.toolbox.has_tool(f"{unversioned}/0.1", tool_version="0.1", exact=True)

    def test_get_tool_at_version(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        unversioned = "github.com/galaxyproject/example/test_tool"

        for tool_id in (unversioned, "test_tool"):
            assert self.toolbox.get_tool_at_version(tool_id, "0.1").id == f"{unversioned}/0.1"
            assert self.toolbox.get_tool_at_version(tool_id, "0.2").id == f"{unversioned}/0.2"
            # A non-exact lookup falls back to the newest version; this doesn't.
            assert self.toolbox.get_tool_at_version(tool_id, "3") is None
        assert self.toolbox.get_tool_at_version(f"{unversioned}/0.2", "0.2").id == f"{unversioned}/0.2"
        assert self.toolbox.get_tool_at_version(f"{unversioned}/0.2", "0.1") is None
        assert self.toolbox.get_tool_at_version(f"{unversioned}/0.2", "3") is None
        assert self.toolbox.get_tool_at_version("not_a_test_tool", "0.1") is None

    def test_load_file_in_section(self):
        self._init_tool_in_section()

        toolbox = self.toolbox
        assert toolbox.get_tool("test_tool") is not None
        assert toolbox.get_tool("not_a_test_tool") is None

    def test_writes_integrate_tool_panel(self):
        self._init_tool()
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")

        self.assert_integerated_tool_panel(exists=False)
        self.toolbox  # noqa: B018
        self.assert_integerated_tool_panel(exists=True)

    def test_groups_tools_in_section(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=True)
        self._setup_two_versions()
        self.toolbox  # noqa: B018
        self.__verify_two_test_tools()

        # Assert only newer version of the tool loaded into the panel.
        section = self.toolbox._tool_panel["tid"]
        assert len(section.elems) == 1
        assert next(iter(section.elems.values())).id == "github.com/galaxyproject/example/test_tool/0.2"

        test_tool = self.toolbox.get_tool("test_tool", tool_version="0.1")
        section_pair = self.toolbox.get_section_for_tool(test_tool)
        assert section_pair == ("tid", "TID")

    def test_group_tools_out_of_section(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        self.__verify_two_test_tools()

        # Assert tools merged in tool panel.
        assert len(self.toolbox._tool_panel) == 2  # 1 tool (w 2 versions) + built-in converters

    def test_curated_tool_tags_merge_all_ids_in_order(self, monkeypatch):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        monkeypatch.setattr(
            ontology_data,
            "_TOOL_TAG_MAPPING_OVERRIDE",
            {
                "github.com/galaxyproject/example/test_tool/0.2": ["version_specific", "shared"],
                "github.com/galaxyproject/example/test_tool": ["toolshed_family", "shared"],
                "test_tool": ["short_id", "shared"],
            },
        )

        tool = self.toolbox.get_tool("test_tool", tool_version="0.2")
        assert tool.all_ids == [
            "github.com/galaxyproject/example/test_tool/0.2",
            "github.com/galaxyproject/example/test_tool",
            "test_tool",
        ]
        assert tool.tool_tags == ["version_specific", "shared", "toolshed_family", "short_id"]

    def test_curated_tool_tags_support_tool_ids_with_spaces(self, monkeypatch):
        monkeypatch.setattr(
            ontology_data,
            "_TOOL_TAG_MAPPING_OVERRIDE",
            {
                "Remove beginning1": ["Text Manipulation"],
            },
        )

        assert ontology_data.curated_tool_tags(["Remove beginning1"]) == ["Text Manipulation"]

    def test_get_section_by_label(self):
        self._add_config(
            """<toolbox><section id="tid" name="Completely unrelated"><label id="lab1" text="Label 1" /><label id="lab2" text="Label 2" /></section></toolbox>"""
        )
        print(self.toolbox._tool_panel)
        assert len(self.toolbox._tool_panel) == 2  # section + built-in converters
        section = self.toolbox._tool_panel["tid"]
        tool_panel_section_key, section_by_label = self.toolbox.get_section(
            section_id="nope", new_label="Completely unrelated", create_if_needed=True
        )
        assert section_by_label is section
        assert tool_panel_section_key == "tid"

    def test_get_tool(self):
        self._init_tool()
        self._setup_two_versions_in_config()
        self._setup_two_versions()
        assert self.toolbox.get_tool("test_tool").id in [
            "github.com/galaxyproject/example/test_tool/0.1",
            "github.com/galaxyproject/example/test_tool/0.2",
        ]
        assert (
            self.toolbox.get_tool("github.com/galaxyproject/example/test_tool/0.1").id
            == "github.com/galaxyproject/example/test_tool/0.1"
        )
        assert (
            self.toolbox.get_tool("github.com/galaxyproject/example/test_tool/0.2").id
            == "github.com/galaxyproject/example/test_tool/0.2"
        )
        assert (
            self.toolbox.get_tool("github.com/galaxyproject/example/test_tool/0.3").id
            != "github.com/galaxyproject/example/test_tool/0.3"
        )

    def test_tool_dir(self):
        self._init_tool()
        self._add_config(f"""<toolbox><tool_dir dir="{self.test_directory}" /></toolbox>""")

        toolbox = self.toolbox
        assert toolbox.get_tool("test_tool") is not None

    def test_tool_dir_json(self):
        self._init_tool()
        self._add_config({"items": [{"type": "tool_dir", "dir": self.test_directory}]}, name="tool_conf.json")

        toolbox = self.toolbox
        assert toolbox.get_tool("test_tool") is not None

    def test_workflow_in_panel(self):
        stored_workflow = self.__test_workflow()
        encoded_id = self.app.security.encode_id(stored_workflow.id)
        self._add_config(f"""<toolbox><workflow id="{encoded_id}" /></toolbox>""")
        assert len(self.toolbox._tool_panel) == 2  # workflow + built-in converters section
        panel_workflow = next(iter(self.toolbox._tool_panel.values()))
        assert panel_workflow == stored_workflow.latest_workflow
        # TODO: test to_dict with workflows

    def test_workflow_in_section(self):
        stored_workflow = self.__test_workflow()
        encoded_id = self.app.security.encode_id(stored_workflow.id)
        self._add_config(
            f"""<toolbox><section id="tid" name="TID"><workflow id="{encoded_id}" /></section></toolbox>"""
        )
        assert len(self.toolbox._tool_panel) == 2  # workflow + built-in converters section
        section = self.toolbox._tool_panel["tid"]
        assert len(section.elems) == 1
        panel_workflow = next(iter(section.elems.values()))
        assert panel_workflow == stored_workflow.latest_workflow

    def test_label_in_panel(self):
        self._add_config("""<toolbox><label id="lab1" text="Label 1" /><label id="lab2" text="Label 2" /></toolbox>""")
        assert len(self.toolbox._tool_panel) == 3  # 2 labels + built-in converters section
        self.__check_test_labels(self.toolbox._tool_panel)

    def test_label_in_section(self):
        self._add_config(
            """<toolbox><section id="tid" name="TID"><label id="lab1" text="Label 1" /><label id="lab2" text="Label 2" /></section></toolbox>"""
        )
        assert len(self.toolbox._tool_panel) == 2  # section + built-in converters section
        section = self.toolbox._tool_panel["tid"]
        self.__check_test_labels(section.elems)

    def _init_tool_in_section(self, json=False):
        self._init_tool()
        if not json:
            self._add_config("""<toolbox><section id="t" name="test"><tool file="tool.xml" /></section></toolbox>""")
        else:
            section = {
                "type": "section",
                "id": "t",
                "name": "test",
                "items": [{"type": "tool", "file": "tool.xml"}],
            }
            self._add_config({"items": [section]}, name="tool_conf.json")

    def __check_test_labels(self, panel_dict):
        # if panel_dict is the complete panel it will contain builtin_converters
        # if its a section then not
        assert list(panel_dict.keys()) in (
            ["label_lab1", "label_lab2", "builtin_converters"],
            ["label_lab1", "label_lab2"],
        )
        label1 = next(iter(panel_dict.values()))
        assert label1.id == "lab1"
        assert label1.text == "Label 1"

        label2 = panel_dict["label_lab2"]
        assert label2.id == "lab2"
        assert label2.text == "Label 2"

    def __test_workflow(self):
        stored_workflow = model.StoredWorkflow()
        workflow = model.Workflow()
        workflow.stored_workflow = stored_workflow
        stored_workflow.latest_workflow = workflow
        user = model.User()
        user.email = "test@example.com"
        user.password = "passw0rD1"
        stored_workflow.user = user
        session = self.app.model.context
        session.add(workflow)
        session.add(stored_workflow)
        session.commit()
        return stored_workflow

    def __verify_two_test_tools(self):
        # Assert tool versions of the tool with simple id 'test_tool'
        all_versions = self.toolbox.get_tool("test_tool", get_all_versions=True)
        assert len(all_versions) == 2

        # Verify lineage_ids on both tools is correctly ordered.
        for version in ["0.1", "0.2"]:
            guid = "github.com/galaxyproject/example/test_tool/" + version
            lineage_ids = self.toolbox.get_tool(guid).lineage.get_version_ids()
            assert lineage_ids[0] == "github.com/galaxyproject/example/test_tool/0.1"
            assert lineage_ids[1] == "github.com/galaxyproject/example/test_tool/0.2"

        # Test tool_version attribute.
        assert (
            self.toolbox.get_tool("test_tool", tool_version="0.1").guid
            == "github.com/galaxyproject/example/test_tool/0.1"
        )
        assert (
            self.toolbox.get_tool("test_tool", tool_version="0.2").guid
            == "github.com/galaxyproject/example/test_tool/0.2"
        )

    def test_builtin_converters_in_integrated_panel(self):
        self._init_tool()
        self._add_config("""<toolbox><tool file="tool.xml" /></toolbox>""")
        toolbox = self.toolbox
        assert "builtin_converters" in toolbox._tool_panel
        assert "builtin_converters" in toolbox._integrated_tool_panel

    @pytest.mark.parametrize("edam_mode", ["merged", "topics", "operations"])
    @pytest.mark.parametrize("replacement_version", [None, "1.0", "0.9", "2.0"])
    def test_builtin_converters_in_edam_panel_after_reload(self, edam_mode, replacement_version):
        self._init_tool(tool_id="tabular_to_dbnsfp")
        self._add_config("""<toolbox></toolbox>""")
        self.app.config.edam_panel_views = edam_mode
        old_toolbox = self.toolbox
        self.app.watchers.shutdown()

        # Startup registers converters after constructing the first toolbox.
        registry = self.app.datatypes_registry
        datatypes_config = Path(self.test_directory) / "datatypes_conf.xml"
        datatypes_config.write_text("""<datatypes><registration converters_path=".">
                <datatype extension="tabular" type="galaxy.datatypes.tabular:Tabular">
                    <converter file="tool.xml" target_datatype="snpsiftdbnsfp"/>
                </datatype>
            </registration></datatypes>""")
        registry.load_datatypes(root_dir=self.test_directory, config=datatypes_config)
        registry.load_datatype_converters(old_toolbox)
        # The registry only holds materialized converters.
        original = cast("Tool", registry.datatype_converters["tabular"]["snpsiftdbnsfp"])
        if replacement_version is not None:
            assert original.config_file and original.id
            tool_path = Path(original.config_file)
            contents = tool_path.read_text().replace('name="Test Tool"', 'name="Updated converter"')
            contents = contents.replace('version="1.0"', f'version="{replacement_version}"')
            tool_path.write_text(contents)
            self.app.tool_cache.expire_tool(original.id)

        # Match the reload order, including the converter load after construction.
        new_toolbox = ToolBox(self.config_files, self.test_directory, self.app)
        registry.load_datatype_converters(new_toolbox, use_cached=True)
        converter = cast("Tool", registry.datatype_converters["tabular"]["snpsiftdbnsfp"])
        assert self.app.toolbox is old_toolbox
        assert converter.name == ("Updated converter" if replacement_version else "Test Tool")
        assert converter.version == (replacement_version or "1.0")
        assert new_toolbox.get_tool(converter.id) is converter
        assert new_toolbox.get_tool(converter.id, tool_version=converter.version) is converter
        assert new_toolbox.get_tool(converter.id, get_all_versions=True) == [converter]
        assert new_toolbox._tool_panel["builtin_converters"].elems.get_tool_with_id(converter.id) is converter
        panel = new_toolbox.to_panel_view(mock_trans(), view="default")
        assert converter.id in panel["builtin_converters"]["tools"]
        edam_panel = new_toolbox.to_panel_view(mock_trans(), view=f"ontology:edam_{edam_mode}")
        assert converter.id in edam_panel["uncategorized"]["tools"]

    def test_default_lineage(self):
        self.__init_versioned_tools()
        self._add_config("""<toolbox><tool file="tool_v01.xml" /><tool file="tool_v02.xml" /></toolbox>""")
        self.__verify_get_tool_for_default_lineage()

    def test_default_lineage_reversed(self):
        # Run same test as above but with entries in tool_conf reversed to
        # ensure versioning is at work and not order effects.
        self.__init_versioned_tools()
        self._add_config("""<toolbox><tool file="tool_v02.xml" /><tool file="tool_v01.xml" /></toolbox>""")
        self.__verify_get_tool_for_default_lineage()

    def test_grouping_with_default_lineage(self):
        self.__init_versioned_tools()
        self._add_config("""<toolbox><tool file="tool_v01.xml" /><tool file="tool_v02.xml" /></toolbox>""")
        self.__verify_tool_panel_for_default_lineage()

    def test_grouping_with_default_lineage_reversed(self):
        # Run same test as above but with entries in tool_conf reversed to
        # ensure versioning is at work and not order effects.
        self.__init_versioned_tools()
        self._add_config("""<toolbox><tool file="tool_v02.xml" /><tool file="tool_v02.xml" /></toolbox>""")
        self.__verify_tool_panel_for_default_lineage()

    def __init_versioned_tools(self):
        self._init_tool(filename="tool_v01.xml", version="0.1")
        self._init_tool(filename="tool_v02.xml", version="0.2")

    def __verify_tool_panel_for_default_lineage(self):
        assert len(self.toolbox._tool_panel) == 2  # tool + built-in-converters section
        tool = self.toolbox._tool_panel["tool_test_tool"]
        assert tool.version == "0.2", tool.version
        assert tool.id == "test_tool"

    def __verify_get_tool_for_default_lineage(self):
        tool_v01 = self.toolbox.get_tool("test_tool", tool_version="0.1")
        tool_v02 = self.toolbox.get_tool("test_tool", tool_version="0.2")
        assert tool_v02.id == "test_tool"
        assert tool_v02.version == "0.2", tool_v02.version
        assert tool_v01.id == "test_tool"
        assert tool_v01.version == "0.1"

        # Newer variant gets to be default for that id.
        default_tool = self.toolbox.get_tool("test_tool")
        assert default_tool.id == "test_tool"
        assert default_tool.version == "0.2"
