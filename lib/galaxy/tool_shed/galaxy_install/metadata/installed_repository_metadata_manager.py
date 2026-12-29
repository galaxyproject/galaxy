import copy
import logging
import os
from typing import (
    Any,
)

from sqlalchemy import false

from galaxy import util
from galaxy.model.tool_shed_install import ToolShedRepository
from galaxy.tool_shed.galaxy_install.client import InstallationTarget
from galaxy.tool_shed.galaxy_install.repository_operation_lock import with_repository_operation_lock
from galaxy.tool_shed.galaxy_install.tools import tool_panel_manager
from galaxy.tool_shed.metadata.metadata_generator import GalaxyMetadataGenerator
from galaxy.tool_shed.util.repository_util import (
    get_installed_tool_shed_repository,
    get_repository_owner,
)
from galaxy.tool_shed.util.tool_util import generate_message_for_invalid_tools
from galaxy.tool_util.patches import UnreadableToolPatchError
from galaxy.util import inflector
from galaxy.util.tool_shed import (
    common_util,
    xml_util,
)

log = logging.getLogger(__name__)


class InstalledRepositoryMetadataManager(GalaxyMetadataGenerator):
    def __init__(
        self,
        app: InstallationTarget,
        tpm: tool_panel_manager.ToolPanelManager | None = None,
        repository: ToolShedRepository | None = None,
        changeset_revision: str | None = None,
        repository_clone_url: str | None = None,
        shed_config_dict: dict[str, Any] | None = None,
        relative_install_dir: str | None = None,
        repository_files_dir: str | None = None,
        resetting_all_metadata_on_repository: bool = False,
        updating_installed_repository: bool = False,
        persist: bool = False,
        metadata_dict: dict[str, Any] | None = None,
    ):
        super().__init__(
            app,
            repository,
            changeset_revision,
            repository_clone_url,
            shed_config_dict,
            relative_install_dir,
            repository_files_dir,
            resetting_all_metadata_on_repository,
            updating_installed_repository,
            persist,
            metadata_dict=metadata_dict,
            user=None,
        )
        if tpm is None:
            self.tpm = tool_panel_manager.ToolPanelManager(self.app)
        else:
            self.tpm = tpm

    def get_query_for_setting_metadata_on_repositories(self, order=True):
        """
        Return a query containing repositories for resetting metadata.  The order parameter
        is used for displaying the list of repositories ordered alphabetically for display on
        a page.  When called from the Galaxy API, order is False.
        """
        if order:
            return (
                self.app.install_model.context.query(self.app.install_model.ToolShedRepository)
                .filter(self.app.install_model.ToolShedRepository.uninstalled == false())
                .order_by(
                    self.app.install_model.ToolShedRepository.name,
                    self.app.install_model.ToolShedRepository.owner,
                )
            )
        else:
            return self.app.install_model.context.query(self.app.install_model.ToolShedRepository).filter(
                self.app.install_model.ToolShedRepository.uninstalled == false()
            )

    def get_repository_tools_tups(self):
        """
        Return a list of tuples of the form (relative_path, guid, tool) for each tool defined
        in the received tool shed repository metadata.
        """
        repository_tools_tups = []
        shed_conf_dict = self.tpm.get_shed_tool_conf_dict(self.metadata_dict.get("shed_config_filename"))
        tool_path = shed_conf_dict.get("tool_path") or ""
        tool_files = []
        for tool_dict in self.metadata_dict.get("tools") or []:
            relative_path = tool_dict.get("tool_config", None)
            guid = tool_dict.get("guid", None)
            if relative_path and guid:
                tool_files.append((relative_path, guid, os.path.abspath(os.path.join(tool_path, relative_path))))
        if tool_files:
            # On a new install none of these tools is in a conf yet, so each
            # load below would miss the index and populate on its own.
            try:
                self.app.toolbox.index_tool_files({load_path: guid for _, guid, load_path in tool_files})
            except Exception:
                log.exception("Error while indexing the tools of repository %s", self.repository)
        for relative_path, guid, load_path in tool_files:
            try:
                try:
                    tool = self.app.toolbox.load_tool(load_path, guid=guid, use_cached=False)
                    # Install-time bookkeeping downstream inspects parsed
                    # parameter state (``params_with_missing_data_table_entry``,
                    # ``params_with_missing_index_file``), so hand consumers a
                    # fully parsed tool like the eager toolbox always did.
                    tool = self.app.toolbox.materialize_tool(tool, reason="installation")
                except UnreadableToolPatchError as e:
                    # The toolbox keeps refusing the tool, but its config file entries are still written, so it
                    # loads once Galaxy can read the patch file.
                    log.error("%s", e)
                    tool = self.app.toolbox.load_tool_for_config(load_path, guid=guid)
            except Exception:
                log.exception("Error while loading tool at path '%s'", load_path)
                continue
            if tool:
                repository_tools_tups.append((relative_path, guid, tool))
        return repository_tools_tups

    @with_repository_operation_lock
    def reset_all_metadata_on_installed_repository(self):
        """Reset all metadata on a single tool shed repository installed into a Galaxy instance."""
        if self.relative_install_dir:
            assert self.repository
            # The caller loaded the repository before taking the lock; another operation may have changed it since.
            session = self.app.install_model.context
            session.refresh(self.repository)
            if self.repository.uninstalled:
                log.info("Repository %s is uninstalled, skipping its metadata reset", self.repository.name)
                return
            original_metadata_dict = self.repository.metadata_
            self.generate_metadata_for_changeset_revision()
            if self.metadata_dict != original_metadata_dict:
                self.repository.metadata_ = self.metadata_dict  # type: ignore[assignment]
                self.update_in_shed_tool_config()

                session.add(self.repository)
                session.commit()

                log.debug(f"Metadata has been reset on repository {self.repository.name}.")
            else:
                log.debug(f"Metadata did not need to be reset on repository {self.repository.name}.")
        else:
            log.debug(
                f"Error locating installation directory for repository {self.repository and self.repository.name}."
            )

    def reset_metadata_on_selected_repositories(self, user, **kwd):
        """
        Inspect the repository changelog to reset metadata for all appropriate changeset revisions.
        This method is called from both Galaxy and the Tool Shed.
        """
        message = ""
        status = "done"
        if repository_ids := util.listify(kwd.get("repository_ids", None)):
            successful_count = 0
            unsuccessful_count = 0
            for repository_id in repository_ids:
                try:
                    repository = get_installed_tool_shed_repository(self.app, repository_id)
                    self.set_repository(repository)
                    self.reset_all_metadata_on_installed_repository()
                    if self.invalid_file_tups:
                        message = generate_message_for_invalid_tools(
                            self.app, self.invalid_file_tups, repository, None, as_html=False
                        )
                        log.debug(message)
                        unsuccessful_count += 1
                    else:
                        log.debug(
                            "Successfully reset metadata on repository %s owned by %s",
                            repository.name,
                            repository.owner,
                        )
                        successful_count += 1
                except Exception:
                    log.exception("Error attempting to reset metadata on repository %s", str(repository.name))
                    unsuccessful_count += 1
            message = "Successfully reset metadata on {} {}.  ".format(
                successful_count,
                inflector.cond_plural(successful_count, "repository"),
            )
            if unsuccessful_count:
                message += "Error setting metadata on {} {} - see the galaxy log for details.  ".format(
                    unsuccessful_count,
                    inflector.cond_plural(unsuccessful_count, "repository"),
                )
        else:
            message = "Select at least one repository to on which to reset all metadata."
            status = "error"
        return message, status

    def set_repository(
        self, repository, relative_install_dir: str | None = None, changeset_revision: str | None = None
    ):
        super().set_repository(repository)
        self.repository_clone_url = common_util.generate_clone_url_for_installed_repository(self.app, repository)

    def tool_shed_from_repository_clone_url(self) -> str:
        """Given a repository clone URL, return the tool shed that contains the repository."""
        repository_clone_url = self.repository_clone_url
        assert repository_clone_url
        cleaned_repository_clone_url = common_util.remove_protocol_and_user_from_clone_url(repository_clone_url)
        return (
            common_util.remove_protocol_and_user_from_clone_url(cleaned_repository_clone_url)
            .split("/repos/")[0]
            .rstrip("/")
        )

    @with_repository_operation_lock
    def update_in_shed_tool_config(self):
        """
        A tool shed repository is being updated so change the shed_tool_conf file.  Parse the config
        file to generate the entire list of config_elems instead of using the in-memory list.
        """
        assert self.repository
        shed_conf_dict = self.shed_config_dict or self.repository.get_shed_config_dict(self.app)
        shed_tool_conf = shed_conf_dict["config_filename"]
        tool_path = shed_conf_dict["tool_path"]
        self.tpm.generate_tool_panel_dict_from_shed_tool_conf_entries(self.repository)
        repository_tools_tups = self.get_repository_tools_tups()
        clone_url = common_util.generate_clone_url_for_installed_repository(self.app, self.repository)
        tool_shed = self.tool_shed_from_repository_clone_url()
        owner = self.repository.owner
        if not owner:
            cleaned_repository_clone_url = common_util.remove_protocol_and_user_from_clone_url(clone_url)
            owner = get_repository_owner(cleaned_repository_clone_url)
        guid_to_tool_elem_dict = {}
        for tool_config_filename, guid, tool in repository_tools_tups:
            guid_to_tool_elem_dict[guid] = self.tpm.generate_tool_elem(
                tool_shed,
                self.repository.name,
                self.repository.installed_changeset_revision,
                self.repository.owner or "",
                tool_config_filename,
                tool,
                None,
            )
        tree, error_message = xml_util.parse_xml(shed_tool_conf)
        if tree:
            root = tree.getroot()
            for tool_elem in root.findall("tool") + root.findall("section/tool"):
                guid = tool_elem.get("guid")
                if guid in guid_to_tool_elem_dict:
                    updated_tool_elem = guid_to_tool_elem_dict[guid]
                    # Keep placement attributes such as hidden while refreshing tool metadata.
                    tool_elem.attrib.update(updated_tool_elem.attrib)
                    # A tool can appear more than once; lxml moves children unless copied.
                    tool_elem[:] = copy.deepcopy(list(updated_tool_elem))
            self.tpm.config_elems_to_xml_file(list(root), shed_tool_conf, tool_path)
