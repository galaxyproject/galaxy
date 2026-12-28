import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest import mock
from xml.etree.ElementTree import (
    Element,
    SubElement,
)

from sqlalchemy.orm import Session

from galaxy.app_unittest_utils.toolbox_support import (
    BaseToolBoxTestCase,
    SimplifiedToolBox,
)
from galaxy.model.tool_shed_install import ToolShedRepository
from galaxy.tool_shed.galaxy_install.installed_repository_manager import InstalledRepositoryManager
from galaxy.tool_shed.galaxy_install.metadata.installed_repository_metadata_manager import (
    InstalledRepositoryMetadataManager,
)
from galaxy.tool_shed.galaxy_install.tools import tool_panel_manager
from galaxy.tool_shed.galaxy_install.tools.data_manager import DataManagerHandler
from galaxy.tool_util.patches import load_tool_patch_database
from galaxy.tool_util.toolbox.base import resolve_tool_path
from galaxy.tool_util.unittest_utils.tool_patches import (
    security_patch,
    write_collection,
)
from galaxy.tools.data_manager.manager import DataManagers
from galaxy.util import (
    Element as GalaxyElement,
    parse_xml,
)
from galaxy.util.tool_shed import common_util
from tool_shed.tools import tool_version_manager
from ._util import TestToolShedApp

DEFAULT_GUID = "123456"

UNINSTALLED_GUID = "github.com/galaxyproject/example/test_tool/0.2"

UNINSTALL_IN_OTHER_PROCESS = textwrap.dedent("""
    import sys
    from types import SimpleNamespace

    from sqlalchemy import create_engine

    from galaxy.tool_shed.galaxy_install.tools.tool_panel_manager import ToolPanelManager

    conf_path, tool_path, data_dir, guid = sys.argv[1:]
    app = SimpleNamespace(
        install_model=SimpleNamespace(engine=create_engine("sqlite://")), config=SimpleNamespace(data_dir=data_dir)
    )
    print("ready", flush=True)
    sys.stdin.readline()
    ToolPanelManager(app).remove_from_shed_tool_config(
        {"config_filename": conf_path, "tool_path": tool_path},
        {"tools": [{"guid": guid, "tool_config": "tool.xml"}]},
    )
    """)


class _RecordingLock:
    held = False

    def __enter__(self):
        self.held = True

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.held = False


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
        self.app.config.data_manager_config_file = None  # type: ignore[assignment]
        shed_conf = Path(self.test_directory) / "shed_data_manager_conf.xml"
        self.app.config.shed_data_manager_config_file = str(shed_conf)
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
        self._add_config(f"""<toolbox tool_path="{self.test_directory}">
            <tool file="tool.xml" guid="{guid}">
                <tool_shed>github.com</tool_shed>
                <repository_name>example</repository_name>
                <repository_owner>galaxyproject</repository_owner>
                <installed_changeset_revision>1</installed_changeset_revision>
                <id>{guid}</id>
                <version>0.1</version>
            </tool>
        </toolbox>""")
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
        previous_guid: str | None = None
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

    def test_uninstall_rewrites_conf_before_toolbox_removal(self):
        # A toolbox rebuild interleaving between the index prune and the conf
        # rewrite sees a conf-listed tool file with no index entry — the state
        # the cached toolbox's ad-hoc self-heal repairs by re-indexing the
        # tool, resurrecting it after uninstall.
        self._init_tool()
        self._setup_two_versions_in_config(section=True)
        self._setup_two_versions()
        guid = "github.com/galaxyproject/example/test_tool/0.2"
        conf_path = os.path.join(self.test_directory, "tool_conf.xml")
        recording_lock = _RecordingLock()
        conf_when_removed = {}
        lock_held_when_removed = {}
        original_remove = self.toolbox.remove_tool_by_id

        def recording_remove(tool_id, remove_from_panel=True):
            with open(conf_path) as fh:
                conf_when_removed[tool_id] = fh.read()
            lock_held_when_removed[tool_id] = recording_lock.held
            return original_remove(tool_id, remove_from_panel=remove_from_panel)

        with (
            mock.patch.object(self.app, "_toolbox_lock", recording_lock),
            mock.patch.object(self.toolbox, "remove_tool_by_id", side_effect=recording_remove),
        ):
            self._remove_repository_contents(guid, uninstall=True)

        assert guid not in conf_when_removed[guid]
        assert lock_held_when_removed[guid]

    def test_install_populates_index_before_reload_under_lock(self):
        # The conf watcher's rebuild populates the index from the rewritten
        # conf and records a never-seen placement at the tail of its section;
        # the install's partial populate records it at the head. Whichever
        # runs first wins, so the partial populate has to happen under the
        # toolbox lock, after the conf is on disk and before waiting for
        # the reload.
        self._init_ts_tool(guid=DEFAULT_GUID)
        self._init_dynamic_tool_conf()
        self.app.config.use_cached_toolbox = True
        tool_path = self._tool_path()
        conf_path = os.path.join(self.test_directory, "tool_conf.xml")
        recording_lock = _RecordingLock()
        events: list[tuple[str, bool, bool | None]] = []

        def fake_populate(config, paths, path_guids=None, app=None):
            with open(conf_path) as fh:
                conf = fh.read()
            events.append(("populate", recording_lock.held, DEFAULT_GUID in conf))

        def fake_wait(old_toolbox):
            events.append(("wait", recording_lock.held, None))

        _, section = self.toolbox.get_section("tid1", create_if_needed=True)
        tpm = self.tpm
        tool_panel_dict = tpm.generate_tool_panel_dict_for_new_install(
            tool_dicts=[{"guid": DEFAULT_GUID, "tool_config": tool_path}],
            tool_section=section,
        )
        with (
            mock.patch.object(self.app, "_toolbox_lock", recording_lock),
            mock.patch.object(self.app, "wait_for_toolbox_reload", side_effect=fake_wait),
            mock.patch.object(self.toolbox, "invalidate_index_cache", create=True),
            mock.patch.object(tool_panel_manager, "populate_for_paths", side_effect=fake_populate),
        ):
            tpm.add_to_tool_panel(
                repository_name="test_repo",
                repository_clone_url="http://github.com/galaxyproject/example.git",
                changeset_revision="0123456789abcde",
                repository_tools_tups=[(tool_path, DEFAULT_GUID, self.tool)],
                owner="devteam",
                shed_tool_conf="tool_conf.xml",
                tool_panel_dict=tool_panel_dict,
            )

        assert events == [("populate", True, True), ("wait", False, None)]
        self._verify_tool_confs()

    def test_uninstall_in_other_process_survives_concurrent_install(self):
        new_elem = GalaxyElement("tool", attrib={"file": "new_tool.xml", "guid": DEFAULT_GUID})
        id_elem = GalaxyElement("id")
        id_elem.text = DEFAULT_GUID
        new_elem.append(id_elem)
        conf = self._race_uninstall_in_other_process(
            lambda: self.tpm.add_to_shed_tool_config(self._shed_tool_conf_dict(), [new_elem])
        )
        assert UNINSTALLED_GUID not in conf
        assert DEFAULT_GUID in conf

    def test_uninstall_in_other_process_survives_concurrent_metadata_reset(self):
        clone_url = "https://github.com/repos/galaxyproject/example"
        with mock.patch.object(common_util, "generate_clone_url_for_installed_repository", return_value=clone_url):
            metadata_manager = InstalledRepositoryMetadataManager(
                self.app,
                tpm=self.tpm,
                repository=self._repo_install(changeset="1"),
                repository_clone_url=clone_url,
                shed_config_dict=self._shed_tool_conf_dict(),
                relative_install_dir=self.test_directory,
                repository_files_dir=self.test_directory,
            )
            with mock.patch.object(metadata_manager, "get_repository_tools_tups", return_value=[]):
                conf = self._race_uninstall_in_other_process(metadata_manager.update_in_shed_tool_config)
        assert UNINSTALLED_GUID not in conf
        assert "github.com/galaxyproject/example/test_tool/0.1" in conf

    def test_uninstall_after_another_process_uninstalled_keeps_panel_layout(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        repository = self.toolbox.get_tool(UNINSTALLED_GUID).tool_shed_repository
        repository.metadata_ = {
            **repository.metadata_,
            "tools": [{**repository.metadata_["tools"][0], "add_to_tool_panel": True}],
            "shed_config_filename": self._tool_conf_path(),
        }
        self.app.install_model.context.commit()
        layout = {UNINSTALLED_GUID: [{"tool_config": "tool.xml", "id": "", "name": "", "version": ""}]}
        # Another process uninstalls the repository after this one loaded it.
        self.tpm.remove_from_shed_tool_config(self._shed_tool_conf_dict(), repository.metadata_)
        with Session(self.app.install_model.engine) as other:
            other_repository = other.get_one(ToolShedRepository, repository.id)
            other_repository.metadata_ = {**other_repository.metadata_, "tool_panel_section": layout}  # type: ignore[assignment]
            other_repository.status = ToolShedRepository.installation_status.UNINSTALLED
            other_repository.uninstalled = True
            other.commit()

        assert InstalledRepositoryManager(self.app).uninstall_repository(repository) == ""

        with Session(self.app.install_model.engine) as other:
            assert other.get_one(ToolShedRepository, repository.id).metadata_["tool_panel_section"] == layout

    def _race_uninstall_in_other_process(self, write_shed_tool_conf):
        """Uninstall from a second process between this process's read and write of the shed tool conf.

        Returns the shed tool conf contents once both writers are done.
        """
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        assert self.toolbox
        conf_path = self._tool_conf_path()
        write_unpatched = tool_panel_manager.ToolPanelManager.config_elems_to_xml_file
        uninstaller = subprocess.Popen(
            [
                sys.executable,
                "-c",
                UNINSTALL_IN_OTHER_PROCESS,
                conf_path,
                self.test_directory,
                self.app.config.data_dir,
                UNINSTALLED_GUID,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        try:
            assert uninstaller.stdout
            assert uninstaller.stdout.readline().strip() == "ready"

            def uninstall_then_write(tpm, *args, **kwargs):
                assert uninstaller.stdin
                uninstaller.stdin.write("go\n")
                uninstaller.stdin.close()
                try:
                    uninstaller.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    # Blocked on the repository operation lock this process holds.
                    pass
                return write_unpatched(tpm, *args, **kwargs)

            with mock.patch.object(
                tool_panel_manager.ToolPanelManager, "config_elems_to_xml_file", uninstall_then_write
            ):
                write_shed_tool_conf()
            assert uninstaller.wait(timeout=60) == 0
        finally:
            if uninstaller.poll() is None:
                uninstaller.kill()
        with open(conf_path) as fh:
            return fh.read()

    def _shed_tool_conf_dict(self):
        return {"config_filename": self._tool_conf_path(), "tool_path": self.test_directory}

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

    def test_generate_tool_panel_elem_list_skips_unmatched_guid(self):
        tool = self._init_ts_tool(guid=DEFAULT_GUID)
        tool_path = self._tool_path()
        repository_tools_tups = [(tool_path, DEFAULT_GUID, tool)]
        tool_panel_dict = {
            DEFAULT_GUID: [{"id": "", "name": "", "version": "", "tool_config": tool_path}],
            "guid-without-tool": [{"id": "", "name": "", "version": "", "tool_config": "missing.xml"}],
        }
        elem_list = self.tpm.generate_tool_panel_elem_list(
            "example",
            "toolshed.g2.bx.psu.edu/repos/iuc/example",
            "0123456789abcdef",
            tool_panel_dict,
            repository_tools_tups,
        )
        assert len(elem_list) == 1
        assert elem_list[0].attrib["guid"] == DEFAULT_GUID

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


class TestInstalledRepositoryMetadataManager(BaseToolBoxTestCase):
    installed_revision = "0123456789ab"
    current_revision = "abcdef012345"

    def _reset_metadata(self, tool_entries):
        self._init_dynamic_tool_conf()
        # Initialize the toolbox before editing its registered configuration on disk.
        _ = self.toolbox
        config_path = self._tool_conf_path()
        repository = self._repo_install(self.installed_revision, config_filename=config_path)
        repository.changeset_revision = self.current_revision
        self.app.install_model.context.commit()
        self.app.tool_shed_registry.tool_sheds["example"] = "https://github.com"
        _, relative_install_dir = repository.get_tool_relative_path(self.app)
        tool_config = os.path.join(relative_install_dir, repository.name, "tool.xml")
        os.makedirs(os.path.dirname(self._tool_path(tool_config)))
        self._init_tool(filename=tool_config)
        guid = "github.com/repos/galaxyproject/example/test_tool/1.0"
        with open(config_path, "w") as config:
            config.write(
                f'<toolbox tool_path="{self.test_directory}" monitor="true">'
                + tool_entries.format(tool_config=tool_config, guid=guid)
                + "</toolbox>"
            )

        manager = InstalledRepositoryMetadataManager(self.app, repository=repository)
        manager.reset_all_metadata_on_installed_repository()

        assert not manager.invalid_file_tups
        self.app.install_model.context.expire(repository, ["metadata_"])
        assert repository.metadata_["tools"][0]["guid"] == guid
        assert repository.metadata_["tools"][0]["tool_config"] == tool_config
        assert repository.changeset_revision == self.current_revision
        return parse_xml(config_path).getroot(), tool_config

    def _assert_installed_revision(self, tool_entries):
        root, tool_config = self._reset_metadata(tool_entries)
        tool_elem = root.find(".//tool")
        assert tool_elem is not None
        assert tool_elem.findtext("installed_changeset_revision") == self.installed_revision
        assert tool_elem.get("file") == tool_config
        assert tool_elem.findtext("version") == "1.0"

    def test_reset_preserves_installed_revision_outside_section(self):
        self._assert_installed_revision('<tool file="{tool_config}" guid="{guid}"><version>old</version></tool>')

    def test_reset_preserves_installed_revision_in_section(self):
        self._assert_installed_revision(
            '<section id="example" name="Example">'
            '<tool file="{tool_config}" guid="{guid}"><version>old</version></tool>'
            "</section>"
        )

    def test_reset_preserves_each_tool_placement_attributes(self):
        root, _ = self._reset_metadata(
            '<tool file="{tool_config}" guid="{guid}" hidden="True" labels="custom"/>'
            '<section id="example" name="Example" version="1">'
            '<label id="label" text="Tools"/>'
            '<tool file="{tool_config}" guid="{guid}" hidden="False"/>'
            '<tool file="{tool_config}" guid="{guid}"/>'
            '<tool file="unrelated.xml" guid="unrelated" hidden="True"><version>2</version></tool>'
            '</section><label id="end" text="End"/>'
        )

        tools = root.findall(".//tool")
        assert [tool.get("hidden") for tool in tools] == ["True", "False", None, "True"]
        assert tools[0].get("labels") == "custom"
        assert [tool.findtext("version") for tool in tools] == ["1.0", "1.0", "1.0", "2"]
        assert dict(tools[-1].attrib.items()) == {"file": "unrelated.xml", "guid": "unrelated", "hidden": "True"}
        assert root.get("monitor") == "true"
        assert [elem.tag for elem in root] == ["tool", "section", "label"]
        section = root.find("section")
        assert section is not None
        assert dict(section.attrib.items()) == {"id": "example", "name": "Example", "version": "1"}
        assert [elem.tag for elem in section] == ["label", "tool", "tool", "tool"]


GUID_V2 = DEFAULT_GUID + "v/2"


def _new_install_elem_list():
    section = Element("section", {"id": "sec", "name": "Sec", "version": ""})
    SubElement(section, "tool", {"file": "repos/iuc/fastp/abc/fastp/fastp.xml", "guid": DEFAULT_GUID})
    top = Element("tool", {"file": "repos/iuc/other/def/other/other.xml", "guid": GUID_V2})
    return [section, top]


def test_collect_new_tool_paths_resolves_relative_tool_path_the_way_discovery_does(tmp_path):
    # The partial populate filters discovered tools on exact path strings, so
    # ``_collect_new_tool_paths`` must resolve a relative ``tool_path`` exactly
    # the way ``discover`` does — through the shared ``resolve_tool_path`` —
    # otherwise the strings never match. ``resolve_tool_path`` expands the
    # ``${tool_conf_dir}`` template but leaves a bare relative path relative
    # (CWD-relative, no abspath), so the collected paths stay relative too.
    conf = tmp_path / "config" / "shed_tool_conf.xml"
    path_guids = tool_panel_manager._collect_new_tool_paths(_new_install_elem_list(), "../shed_tools", str(conf))
    base = resolve_tool_path("../shed_tools", str(conf))
    assert path_guids == {
        os.path.normpath(os.path.join(base, "repos/iuc/fastp/abc/fastp/fastp.xml")): DEFAULT_GUID,
        os.path.normpath(os.path.join(base, "repos/iuc/other/def/other/other.xml")): GUID_V2,
    }


def test_collect_new_tool_paths_absolute_tool_path(tmp_path):
    base = str(tmp_path / "shed_tools")
    path_guids = tool_panel_manager._collect_new_tool_paths(
        _new_install_elem_list(), base, str(tmp_path / "shed_tool_conf.xml")
    )
    assert all(p.startswith(f"{base}/") for p in path_guids)
    assert set(path_guids.values()) == {DEFAULT_GUID, GUID_V2}


def test_config_rewrite_preserves_custom_toolbox_attributes(tmp_path):
    config_path = tmp_path / "shed_tool_conf.xml"
    config_path.write_text(
        '<?xml version="1.0"?>\n'
        '<toolbox tool_path="/old/tools" store="cvmfs_main" monitor="true" publisher="usegalaxy-tools">'
        '<tool file="old.xml"/>'
        "</toolbox>"
    )
    replacement = GalaxyElement("tool", {"file": "new.xml"})

    manager = tool_panel_manager.ToolPanelManager.__new__(tool_panel_manager.ToolPanelManager)
    manager.config_elems_to_xml_file([replacement], str(config_path), "/new/tools")

    root = parse_xml(config_path).getroot()
    attributes = {key: value for key, value in root.attrib.items() if isinstance(key, str) and isinstance(value, str)}
    assert attributes == {
        "tool_path": "/new/tools",
        "store": "cvmfs_main",
        "monitor": "true",
        "publisher": "usegalaxy-tools",
    }
    assert [child.get("file") for child in root] == ["new.xml"]
