import os
from pathlib import Path
from typing import Optional
from unittest import mock

from galaxy.app_unittest_utils.toolbox_support import (
    BaseToolBoxTestCase,
    SimplifiedToolBox,
)
from galaxy.tool_shed.galaxy_install.metadata.installed_repository_metadata_manager import (
    InstalledRepositoryMetadataManager,
)
from galaxy.tool_shed.galaxy_install.tools import tool_panel_manager
from galaxy.tool_shed.galaxy_install.tools.data_manager import DataManagerHandler
from galaxy.tool_util.patches import load_tool_patch_database
from galaxy.tool_util.unittest_utils.tool_patches import (
    security_patch,
    write_collection,
)
from galaxy.tools.data_manager.manager import DataManagers
from galaxy.util import parse_xml
from tool_shed.tools import tool_version_manager
from ._util import TestToolShedApp

DEFAULT_GUID = "123456"


class TestToolPanelManager(BaseToolBoxTestCase):
    def setUp(self):
        super().setUp()
        self.ts_app = TestToolShedApp()

    def get_new_toolbox(self):
        return SimplifiedToolBox(self)

    def test_handle_tool_panel_section(self):
        self._init_tool()
        self._add_config("""<toolbox><section id="tid" name="test"><tool file="tool.xml" /></section></toolbox>""")
        toolbox = self.toolbox
        tpm = self.tpm
        # Test fetch existing section by id.
        section_id, section = tpm.handle_tool_panel_section(toolbox, tool_panel_section_id="tid")
        assert section_id == "tid"
        assert len(section.elems) == 1  # tool.xml
        assert section.id == "tid"
        assert len(toolbox._tool_panel) == 2  # section + built-in converters section

        section_id, section = tpm.handle_tool_panel_section(toolbox, new_tool_panel_section_label="tid2")
        assert section_id == "tid2"
        assert len(section.elems) == 0  # new section
        assert section.id == "tid2"
        assert len(toolbox._tool_panel) == 3  # 2 sections + built-in converters section

        # Test re-fetch new section by same id.
        section_id, section = tpm.handle_tool_panel_section(toolbox, new_tool_panel_section_label="tid2")
        assert section_id == "tid2"
        assert len(section.elems) == 0  # new section
        assert section.id == "tid2"
        assert len(toolbox._tool_panel) == 3  # 2 sections + built-in converters section

    def test_add_tool_to_panel(self):
        self._init_ts_tool(guid=DEFAULT_GUID)
        self._init_dynamic_tool_conf()
        tool_path = self._tool_path()
        new_tools = [{"guid": DEFAULT_GUID, "tool_config": tool_path}]
        repository_tools_tups = [
            (
                tool_path,
                DEFAULT_GUID,
                self.tool,
            )
        ]
        _, section = self.toolbox.get_section("tid1", create_if_needed=True)
        tpm = self.tpm
        tool_panel_dict = tpm.generate_tool_panel_dict_for_new_install(
            tool_dicts=new_tools,
            tool_section=section,
        )
        tpm.add_to_tool_panel(
            repository_name="test_repo",
            repository_clone_url="http://github.com/galaxyproject/example.git",
            changeset_revision="0123456789abcde",
            repository_tools_tups=repository_tools_tups,
            owner="devteam",
            shed_tool_conf="tool_conf.xml",
            tool_panel_dict=tool_panel_dict,
        )
        self._verify_tool_confs()

    def test_tool_with_an_unreadable_patch_file_keeps_its_config_entry(self):
        """The toolbox refuses the tool, but once the patch file can be read a restart loads it."""
        guids = {v: f"github.com/repos/galaxyproject/example/test_tool/{v}" for v in ("0.1", "0.2")}
        for version in guids:
            self._init_tool(filename=f"tool_{version}.xml", version=version)
        self._init_dynamic_tool_conf()
        self._repo_install("1")
        broken = security_patch([{"future_op": {"path": "command"}}], "unusual_inputs", "A test patch.")
        collection = write_collection(
            Path(self.test_directory) / "patches", {"galaxyproject/example/test_tool/0.1.yml": broken}
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        toolbox = self.toolbox
        tool_conf = self._tool_conf_path()
        tool_dicts = [{"guid": guid, "tool_config": f"tool_{version}.xml"} for version, guid in guids.items()]
        tpm = self.tpm
        irmm = InstalledRepositoryMetadataManager(
            app=self.app, tpm=tpm, metadata_dict={"tools": tool_dicts, "shed_config_filename": tool_conf}
        )

        repository_tools_tups = irmm.get_repository_tools_tups()
        tpm.add_to_tool_panel(
            repository_name="example",
            repository_clone_url="github.com/repos/galaxyproject/example",
            changeset_revision="1",
            repository_tools_tups=repository_tools_tups,
            owner="galaxyproject",
            shed_tool_conf=tool_conf,
            tool_panel_dict=tpm.generate_tool_panel_dict_for_new_install(tool_dicts=tool_dicts),
        )

        entries = parse_xml(tool_conf).getroot().findall("tool")
        assert [(e.get("file"), e.get("guid"), e.findtext("version")) for e in entries] == [
            (f"tool_{version}.xml", guid, version) for version, guid in guids.items()
        ]
        assert toolbox.get_tool(guids["0.1"], exact=True) is None
        assert toolbox.get_tool(guids["0.2"], exact=True) is not None

    def test_data_manager_with_an_unreadable_patch_file_keeps_its_config_entry(self, caplog):
        guid = "github.com/repos/galaxyproject/example/test_tool/0.1"
        self._init_tool(version="0.1")
        self._init_dynamic_tool_conf()
        repository = self._repo_install("1")
        (Path(self.test_directory) / "data_manager_conf.xml").write_text(
            """<data_managers><data_manager tool_file="tool.xml" id="dm" /></data_managers>"""
        )
        broken = security_patch([{"future_op": {"path": "command"}}], "unusual_inputs", "A test patch.")
        collection = write_collection(
            Path(self.test_directory) / "patches", {"galaxyproject/example/test_tool/0.1.yml": broken}
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        toolbox = self.toolbox
        self.app.config.data_manager_config_file = None  # type: ignore[attr-defined]
        shed_conf = Path(self.test_directory) / "shed_data_manager_conf.xml"
        self.app.config.shed_data_manager_config_file = str(shed_conf)  # type: ignore[attr-defined]
        # stands in for the watcher that reloads data managers once their config is written
        self.app.data_managers = DataManagers(self.app, reload_count=1)
        metadata = {
            "tools": [{"guid": guid, "tool_config": "tool.xml"}],
            "shed_config_filename": self._tool_conf_path(),
            "data_manager": {
                "config_filename": "data_manager_conf.xml",
                "data_managers": {"dm": {"guid": "dm_guid", "tool_guid": guid}},
            },
        }
        irmm = InstalledRepositoryMetadataManager(app=self.app, tpm=self.tpm, metadata_dict=metadata)
        handler = DataManagerHandler(self.app)

        with mock.patch.object(DataManagers, "_reload_count", new_callable=mock.PropertyMock, side_effect=[1, 2]):
            loaded = handler.install_data_managers(
                str(shed_conf),
                metadata,
                {"tool_path": self.test_directory, "config_filename": self._tool_conf_path()},
                "",
                repository,
                irmm.get_repository_tools_tups(),
            )

        assert loaded == []
        (error,) = [r.getMessage() for r in caplog.records if r.name == DataManagers.__module__]
        assert "galaxyproject/example/test_tool/0.1 is not loaded" in error
        (entry,) = parse_xml(shed_conf).getroot().findall("data_manager")
        assert (entry.get("guid"), [tool.get("guid") for tool in entry.findall("tool")]) == ("dm_guid", [guid])
        assert toolbox.get_tool(guid, exact=True) is None

    def test_updating_a_repository_to_an_unreadable_patch_file_removes_the_loaded_tool(self):
        guid = "github.com/repos/galaxyproject/example/test_tool/0.1"
        self._init_tool(version="0.1")
        self._add_config(
            f"""<toolbox tool_path="{self.test_directory}">
            <tool file="tool.xml" guid="{guid}">
                <tool_shed>github.com</tool_shed>
                <repository_name>example</repository_name>
                <repository_owner>galaxyproject</repository_owner>
                <installed_changeset_revision>1</installed_changeset_revision>
                <id>{guid}</id>
                <version>0.1</version>
            </tool>
        </toolbox>"""
        )
        self._repo_install("1")
        toolbox = self.toolbox
        assert toolbox.get_tool(guid, exact=True) is not None

        broken = security_patch([{"future_op": {"path": "command"}}], "unusual_inputs", "A test patch.")
        collection = write_collection(
            Path(self.test_directory) / "patches", {"galaxyproject/example/test_tool/0.1.yml": broken}
        )
        self.app.tool_patches = load_tool_patch_database([str(collection)])
        irmm = InstalledRepositoryMetadataManager(
            app=self.app,
            tpm=self.tpm,
            metadata_dict={
                "tools": [{"guid": guid, "tool_config": "tool.xml"}],
                "shed_config_filename": self._tool_conf_path(),
            },
        )
        # an update reads the repository's tools this way, and doesn't load them into the toolbox again
        ((_, tup_guid, _),) = irmm.get_repository_tools_tups()

        assert tup_guid == guid
        assert toolbox.get_tool(guid, exact=True) is None
        assert toolbox.get_tool("test_tool") is None

    def test_add_twice(self):
        self._init_dynamic_tool_conf()
        previous_guid: Optional[str] = None
        for v in "1", "2", "3":
            self.__toolbox = self.get_new_toolbox()
            changeset = f"0123456789abcde{v}"
            guid = DEFAULT_GUID + (f"v/{v}")
            tool = self._init_ts_tool(guid=guid, filename=f"tool_v{v}.xml", version=v)
            tool_path = self._tool_path(name=f"tool_v{v}.xml")
            new_tools = [{"guid": guid, "tool_config": tool_path}]
            self._repo_install(changeset)
            repository_tools_tups = [
                (
                    tool_path,
                    guid,
                    tool,
                )
            ]
            _, section = self.toolbox.get_section("tid1", create_if_needed=True)
            tpm = self.tpm
            tool_panel_dict = tpm.generate_tool_panel_dict_for_new_install(
                tool_dicts=new_tools,
                tool_section=section,
            )
            tpm.add_to_tool_panel(
                repository_name="example",
                repository_clone_url="github.com",
                changeset_revision=changeset,
                repository_tools_tups=repository_tools_tups,
                owner="galaxyproject",
                shed_tool_conf="tool_conf.xml",
                tool_panel_dict=tool_panel_dict,
            )
            self._verify_tool_confs()
            section = self.toolbox._tool_panel["tid1"]
            # New GUID replaced old one in tool panel but both
            # appear in integrated tool panel.
            if previous_guid:
                assert (f"tool_{previous_guid}") not in section.panel_items()
            assert (f"tool_{guid}") in self.toolbox._integrated_tool_panel["tid1"].panel_items()
            previous_guid = guid

    def test_uninstall_in_section(self):
        self._setup_two_versions_remove_one(section=True, uninstall=True)
        self._verify_version_2_removed_from_panel()
        # Not in tool conf because it was uninstalled.
        assert (
            "github.com/galaxyproject/example/test_tool/0.2"
            not in open(os.path.join(self.test_directory, "tool_conf.xml")).read()
        )
        new_toolbox = self.get_new_toolbox()
        assert (
            "tool_github.com/galaxyproject/example/test_tool/0.2" not in new_toolbox._integrated_tool_panel["tid"].elems
        )
        self._verify_tool_confs()

    def test_uninstall_outside_section(self):
        self._setup_two_versions_remove_one(section=False, uninstall=True)
        self._verify_version_2_removed_from_panel(section=False)
        # Still in tool conf since not uninstalled only deactivated...
        assert (
            "github.com/galaxyproject/example/test_tool/0.2"
            not in open(os.path.join(self.test_directory, "tool_conf.xml")).read()
        )
        self._verify_tool_confs()

        self._remove_repository_contents("github.com/galaxyproject/example/test_tool/0.1", uninstall=True)

        # Now no versions of this tool are returned by new toolbox.
        new_toolbox = self.get_new_toolbox()
        all_versions = new_toolbox.get_tool("test_tool", get_all_versions=True)
        assert not all_versions

    def _setup_two_versions_remove_one(self, section, uninstall):
        self._init_tool()
        self._setup_two_versions_in_config(section=section)
        self._setup_two_versions()
        self._remove_repository_contents("github.com/galaxyproject/example/test_tool/0.2", uninstall=uninstall)

    def _verify_version_2_removed_from_panel(self, section=True):
        # Check that test_tool now only has one version...
        # We load a new toolbox
        new_toolbox = self.get_new_toolbox()
        all_versions = new_toolbox.get_tool("test_tool", get_all_versions=True)
        assert len(all_versions) == 1

        # Check that tool panel has reverted to old value...
        if section:
            section = new_toolbox._tool_panel["tid"]
            assert len(section.elems) == 1
            assert next(iter(section.elems.values())).id == "github.com/galaxyproject/example/test_tool/0.1"

            assert (
                "github.com/galaxyproject/example/test_tool/0.2" not in new_toolbox._integrated_tool_panel["tid"].elems
            )
        else:
            assert next(iter(new_toolbox._tool_panel.values())).id == "github.com/galaxyproject/example/test_tool/0.1"
            assert "github.com/galaxyproject/example/test_tool/0.2" not in new_toolbox._integrated_tool_panel

    def _remove_repository_contents(self, guid, uninstall, shed_tool_conf="tool_conf.xml"):
        tool = self.toolbox.get_tool(guid)
        repository = tool.tool_shed_repository
        self.tpm.remove_repository_contents(
            repository=repository,
            shed_tool_conf=shed_tool_conf,
            uninstall=uninstall,
        )

    def _verify_tool_confs(self):
        self._assert_valid_xml(self.integrated_tool_panel_path)
        self._assert_valid_xml(os.path.join(self.test_directory, "tool_conf.xml"))

    def _assert_valid_xml(self, filename):
        try:
            parse_xml(filename)
        except Exception:
            with open(filename) as fh:
                content = fh.read()
            message = f"file {filename} does not contain valid XML, content {content}"
            raise AssertionError(message)

    def _init_ts_tool(self, guid=DEFAULT_GUID, **kwds):
        tool = self._init_tool(**kwds)
        tool.guid = guid
        tool.version = kwds.get("version", "1.0")
        return tool

    @property
    def tpm(self):
        return tool_panel_manager.ToolPanelManager(self.app)

    @property
    def tvm(self):
        return tool_version_manager.ToolVersionManager(self.ts_app)
