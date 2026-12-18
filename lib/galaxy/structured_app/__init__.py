"""Typed description of Galaxy's app object."""

import abc
import threading
from typing import (
    Any,
    TYPE_CHECKING,
)

from kombu.connection import Connection
from typing_extensions import Protocol

from galaxy.auth import AuthManager
from galaxy.datatypes.registry import Registry
from galaxy.di import Container
from galaxy.files import ConfiguredFileSources
from galaxy.job_metrics import JobMetrics
from galaxy.managers.dbkeys import GenomeBuilds
from galaxy.model.base import (
    ModelMapping,
    SharedModelMapping,
)
from galaxy.model.database_listener import DatabaseChangeListener
from galaxy.model.mapping import GalaxyModelMapping
from galaxy.model.security import (
    GalaxyRBACAgent,
    HostAgent,
)
from galaxy.model.tags import GalaxyTagHandler
from galaxy.objectstore import BaseObjectStore
from galaxy.quota import QuotaAgent
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.security.vault import Vault
from galaxy.tool_shed.cache import ToolShedRepositoryCache
from galaxy.tool_util.deps.containers import ContainerFinder
from galaxy.tool_util.deps.views import DependencyResolversView
from galaxy.tool_util.verify import test_data
from galaxy.util.tool_shed.tool_shed_registry import Registry as ToolShedRegistry
from galaxy.web_stack import ApplicationStack
from galaxy.webhooks import WebhooksRegistry
from galaxy.workflow.trs_proxy import TrsProxy

if TYPE_CHECKING:
    from galaxy.app import ExecutionTimerFactory
    from galaxy.config_watchers import ConfigWatchers
    from galaxy.jobs import JobConfiguration
    from galaxy.jobs.manager import JobManager
    from galaxy.managers.collections import DatasetCollectionManager
    from galaxy.managers.dataset_protection import DatasetProtectionManager
    from galaxy.managers.folders import FolderManager
    from galaxy.managers.hdas import HDAManager
    from galaxy.managers.histories import HistoryManager
    from galaxy.managers.interactivetool import InteractiveToolManager
    from galaxy.managers.jobs import JobSearch
    from galaxy.managers.tools import DynamicToolManager
    from galaxy.managers.users import UserManager
    from galaxy.managers.workflows import (
        WorkflowContentsManager,
        WorkflowsManager,
    )
    from galaxy.tool_shed.galaxy_install.client import DataManagersInterface
    from galaxy.tool_shed.galaxy_install.installed_repository_manager import (
        InstalledRepositoryManager,
    )
    from galaxy.tool_util.data import ToolDataTableManager
    from galaxy.tools import ToolBox
    from galaxy.tools.cache import ToolCache
    from galaxy.tools.error_reports import ErrorReports
    from galaxy.util.custom_logging.fluent_log import FluentTraceLogger
    from galaxy.visualization.genomes import Genomes


class BasicSharedApp(Container):
    """Stripped down version of the ``app`` shared between Galaxy and ToolShed.

    Code that is shared between Galaxy and the Tool Shed should be annotated as
    using BasicSharedApp instead of StructuredApp below.
    """

    name: str
    config: Any  # 'galaxy.config.BaseAppConfiguration'
    datatypes_registry: Registry
    application_stack: ApplicationStack
    model: SharedModelMapping
    security: IdEncodingHelper
    auth_manager: AuthManager
    security_agent: Any
    quota_agent: QuotaAgent

    @property
    def tool_data_tables(self) -> "ToolDataTableManager":
        raise NotImplementedError()

    @property
    def toolbox(self) -> "ToolBox":
        raise NotImplementedError()

    @property
    def toolbox_or_none(self) -> "ToolBox | None":
        """The registered toolbox, or None before one has been configured."""
        raise NotImplementedError()


class MinimalToolApp(Protocol):
    is_webapp: bool
    name: str
    # Leave config as Any: in a full Galaxy app this is a GalaxyAppConfiguration object, but this is mostly dynamically
    # generated, and here we want to also allow other kinds of configuration objects (e.g. a Bunch).
    config: Any
    datatypes_registry: Registry
    object_store: BaseObjectStore
    file_sources: ConfiguredFileSources
    security: IdEncodingHelper

    @property
    def tool_data_tables(self) -> "ToolDataTableManager":
        raise NotImplementedError()


class MinimalApp(BasicSharedApp):
    is_webapp: bool  # is_webapp will be set to true when building WSGI app
    tag_handler: GalaxyTagHandler
    model: GalaxyModelMapping
    install_model: ModelMapping
    security_agent: GalaxyRBACAgent
    host_security_agent: HostAgent
    server_starttime: int
    trace_logger: "FluentTraceLogger | None"


class MinimalManagerApp(MinimalApp):
    # Minimal App that is sufficient to run Celery tasks
    amqp_internal_connection_obj: Connection | None
    database_change_listener: DatabaseChangeListener
    vault: Vault
    execution_timer_factory: "ExecutionTimerFactory"
    carbon_intensity: float
    file_sources: ConfiguredFileSources
    genome_builds: GenomeBuilds
    geographical_server_location_name: str
    interactivetool_manager: "InteractiveToolManager"
    dataset_collection_manager: "DatasetCollectionManager"
    history_manager: "HistoryManager"
    hda_manager: "HDAManager"
    dataset_protection: "DatasetProtectionManager"
    workflow_manager: "WorkflowsManager"
    workflow_contents_manager: "WorkflowContentsManager"
    library_folder_manager: "FolderManager"
    library_manager: Any  # 'galaxy.managers.libraries.LibraryManager'
    role_manager: Any  # 'galaxy.managers.roles.RoleManager'
    user_manager: "UserManager"
    job_config: "JobConfiguration"
    job_manager: "JobManager"
    job_search: "JobSearch"
    job_metrics: JobMetrics
    dynamic_tool_manager: "DynamicToolManager"
    genomes: "Genomes"
    tool_cache: "ToolCache"
    notification_manager: Any  # 'galaxy.managers.notification.NotificationManager'
    object_store: BaseObjectStore
    tool_shed_registry: ToolShedRegistry

    @property
    @abc.abstractmethod
    def is_job_handler(self) -> bool: ...

    @property
    @abc.abstractmethod
    def error_reports(self) -> "ErrorReports": ...

    def wait_for_toolbox_reload(self, old_toolbox: "ToolBox") -> None: ...

    def reindex_tool_search(self) -> None: ...


class StructuredApp(MinimalManagerApp):
    """Interface defining typed description of the Galaxy UniverseApplication.

    Ideally nothing that depends on StructuredApp should require
    StructuredApp so we can have a clean import dag. This will
    require setting up a lot more distinction between interfaces
    and implementations in Galaxy though. In the meantime, for
    imports that would bring in StructuredApp if properly type
    (cyclical imports), we're just setting the class attributes to
    Any.
    """

    data_managers: "DataManagersInterface"
    dependency_resolvers_view: DependencyResolversView
    installed_repository_manager: "InstalledRepositoryManager"
    container_finder: ContainerFinder
    tool_dependency_dir: str | None
    test_data_resolver: test_data.TestDataResolver
    trs_proxy: TrsProxy
    webhooks_registry: WebhooksRegistry
    queue_worker: Any  # 'galaxy.queue_worker.GalaxyQueueWorker'
    data_provider_registry: Any  # 'galaxy.visualization.data_providers.registry.DataProviderRegistry'
    tool_shed_repository_cache: ToolShedRepositoryCache | None
    watchers: "ConfigWatchers"
    workflow_scheduling_manager: Any  # 'galaxy.workflow.scheduling_manager.WorkflowSchedulingManager'
    api_keys_manager: Any  # 'galaxy.managers.api_keys.ApiKeyManager'
    visualizations_registry: Any  # 'galaxy.visualization.plugins.registry.VisualizationsRegistry'
    _toolbox_lock: threading.RLock
