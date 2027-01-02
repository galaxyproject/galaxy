import collections
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from typing import (
    Any,
)

from beaker.cache import CacheManager
from beaker.util import parse_cache_config_options

import galaxy.model
import galaxy.model.security
import galaxy.queues
import galaxy.security
from galaxy import (
    auth,
    config,
    jobs,
    tools,
)
from galaxy.carbon_emissions import get_carbon_intensity_entry
from galaxy.celery.base_task import (
    GalaxyTaskAfterReturn,
    GalaxyTaskAfterReturnConcurrencyLimit,
    GalaxyTaskBeforeStart,
    GalaxyTaskBeforeStartCombined,
    GalaxyTaskBeforeStartConcurrencyLimitPostgres,
    GalaxyTaskBeforeStartConcurrencyLimitStandard,
    GalaxyTaskBeforeStartUserRateLimitPostgres,
    GalaxyTaskBeforeStartUserRateLimitStandard,
)
from galaxy.config import GalaxyAppConfiguration
from galaxy.config_watchers import ConfigWatchers
from galaxy.datatypes.registry import Registry
from galaxy.di import Container
from galaxy.exceptions import ConfigurationError
from galaxy.files import (
    ConfiguredFileSources,
    ConfiguredFileSourcesConf,
    UserDefinedFileSources,
)
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.plugins import FileSourcePluginLoader
from galaxy.files.templates import ConfiguredFileSourceTemplates
from galaxy.job_metrics import JobMetrics
from galaxy.jobs.manager import JobManager
from galaxy.managers.admin_extensions import AdminExtensionsManager
from galaxy.managers.admin_settings import (
    AdminSettingsManager,
    AdminSettingsStore,
)
from galaxy.managers.api_keys import ApiKeyManager
from galaxy.managers.change_events import ChangeEventPublisher
from galaxy.managers.citations import CitationsManager
from galaxy.managers.collections import DatasetCollectionManager
from galaxy.managers.dbkeys import GenomeBuilds
from galaxy.managers.file_source_instances import (
    FileSourceInstancesManager,
    UserDefinedFileSourcesConfig,
    UserDefinedFileSourcesImpl,
)
from galaxy.managers.folders import FolderManager
from galaxy.managers.hdas import HDAManager
from galaxy.managers.histories import HistoryManager
from galaxy.managers.history_audit_monitor import HistoryAuditMonitor
from galaxy.managers.interactivetool import InteractiveToolManager
from galaxy.managers.jobs import JobSearch
from galaxy.managers.landing import LandingRequestManager
from galaxy.managers.libraries import LibraryManager
from galaxy.managers.library_datasets import LibraryDatasetsManager
from galaxy.managers.notification import NotificationManager
from galaxy.managers.object_store_instances import UserObjectStoreResolverImpl
from galaxy.managers.roles import RoleManager
from galaxy.managers.run_notifications import RunNotificationMonitor
from galaxy.managers.session import GalaxySessionManager
from galaxy.managers.sse import (
    SSEConnectionGaugeEmitter,
    SSEConnectionManager,
)
from galaxy.managers.sse_dispatch import SSEEventDispatcher
from galaxy.managers.tasks import (
    AsyncTasksManager,
    CeleryAsyncTasksManager,
)
from galaxy.managers.tools import DynamicToolManager
from galaxy.managers.users import UserManager
from galaxy.managers.workflow_completion import WorkflowCompletionManager
from galaxy.managers.workflows import (
    WorkflowContentsManager,
    WorkflowsManager,
)
from galaxy.model import (
    custom_types,
    mapping,
)
from galaxy.model.base import (
    ModelMapping,
    SharedModelMapping,
)
from galaxy.model.database_heartbeat import (
    DatabaseHeartbeat,
    WEBAPP,
)
from galaxy.model.database_listener import DatabaseChangeListener
from galaxy.model.database_utils import (
    database_exists,
    is_one_database,
    is_postgres,
)
from galaxy.model.mapping import GalaxyModelMapping
from galaxy.model.migrations import verify_databases
from galaxy.model.orm.engine_factory import build_engine
from galaxy.model.scoped_session import (
    galaxy_scoped_session,
    install_model_scoped_session,
)
from galaxy.model.tags import GalaxyTagHandler
from galaxy.model.tool_shed_install import (
    HasToolBox,
    mapping as install_mapping,
)
from galaxy.model.user_quota_updates import (
    send_user_quota_updates_on_commit,
    UserQuotaUpdateBatcher,
    UserQuotaUpdates,
)
from galaxy.objectstore import (
    BaseObjectStore,
    build_object_store_from_config,
    UserObjectStoreResolver,
    UserObjectStoresAppConfig,
)
from galaxy.objectstore.templates import ConfiguredObjectStoreTemplates
from galaxy.queue_worker import (
    GalaxyQueueWorker,
    reload_toolbox,
    send_local_control_task,
)
from galaxy.quota import (
    get_quota_agent,
    QuotaAgent,
)
from galaxy.schema.fields import Security
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.security.vault import (
    is_vault_configured,
    Vault,
    VaultFactory,
)
from galaxy.short_term_storage import (
    ShortTermStorageAllocator,
    ShortTermStorageConfiguration,
    ShortTermStorageManager,
    ShortTermStorageMonitor,
)
from galaxy.structured_app import (
    BasicSharedApp,
    MinimalManagerApp,
    StructuredApp,
)
from galaxy.tool_shed.cache import ToolShedRepositoryCache
from galaxy.tool_shed.galaxy_install.client import (
    INSTALLATION_RELOAD_TIMEOUT,
    InstallationTarget,
)
from galaxy.tool_shed.galaxy_install.installed_repository_manager import (
    InstalledRepositoryManager,
)
from galaxy.tool_shed.galaxy_install.update_repository_manager import (
    UpdateRepositoryManager,
)
from galaxy.tool_util.data import (
    DataTableColumnMismatch,
    tool_data_table_config_sources,
    ToolDataTableManager as BaseToolDataTableManager,
    UserToolTableAccess,
)
from galaxy.tool_util.deps import containers
from galaxy.tool_util.deps.dependencies import AppInfo
from galaxy.tool_util.deps.views import DependencyResolversView
from galaxy.tool_util.ontologies.ontology_data import configure_tool_tag_mapping
from galaxy.tool_util.verify.test_data import TestDataResolver
from galaxy.tools.biotools import get_galaxy_biotools_metadata_source
from galaxy.tools.cache import ToolCache
from galaxy.tools.cached_toolbox import CachedToolBox
from galaxy.tools.data import ToolDataTableManager
from galaxy.tools.data_manager.manager import DataManagers
from galaxy.tools.error_reports import ErrorReports
from galaxy.tools.evaluation import ToolTemplatingException
from galaxy.tools.patches import tool_patch_database_from_config
from galaxy.tools.search import (
    CachedToolboxSearch,
    ToolBoxSearch,
)
from galaxy.tools.source_store import (
    build_tool_source_store,
    ToolSourceStore,
)
from galaxy.tools.special_tools import load_lib_tools
from galaxy.tours import (
    build_tours_registry,
    ToursRegistry,
)
from galaxy.util import (
    ExecutionTimer,
    heartbeat,
    listify,
    StructuredExecutionTimer,
)
from galaxy.util.task import IntervalTask
from galaxy.util.tool_shed import tool_shed_registry
from galaxy.visualization.data_providers.registry import DataProviderRegistry
from galaxy.visualization.genomes import Genomes
from galaxy.visualization.plugins.registry import VisualizationsRegistry
from galaxy.web import url_for
from galaxy.web.framework.base import server_starttime
from galaxy.web.proxy import ProxyManager
from galaxy.web_stack import (
    application_stack_instance,
    ApplicationStack,
)
from galaxy.webhooks import WebhooksRegistry
from galaxy.workflow import scheduling_manager
from galaxy.workflow.completion_hooks import WorkflowCompletionHookRegistry
from galaxy.workflow.completion_monitor import WorkflowCompletionMonitor
from galaxy.workflow.trs_proxy import TrsProxy

log = logging.getLogger(__name__)
app = None


def data_table_conflict_message(e: DataTableColumnMismatch, shed_tool_data_table_config: str) -> str:
    # Point at the shed definition even when admin-ordered sources load the shed config first.
    remove_from = e.config_filename
    if e.repository_info is None:
        shed_identity = os.path.realpath(shed_tool_data_table_config)
        remove_from = next(
            (f for f in e.existing_config_filenames if os.path.realpath(f) == shed_identity),
            remove_from,
        )
    return (
        f"{e} To start Galaxy, remove the <table name=\"{e.table_name}\"> element from '{remove_from}' "
        f"or remove the other definition of {e.table_name!r}; tools that rely on the removed definition will "
        "not work until the conflict is resolved."
    )


class HaltableContainer(Container):
    haltables: list[tuple[str, Callable]]

    def __init__(self) -> None:
        super().__init__()
        self.haltables = []

    def shutdown(self):
        exception = None
        for what, haltable in self.haltables:
            try:
                haltable()
            except Exception as e:
                log.exception(f"Failed to shutdown {what} cleanly")
                exception = exception or e
        if exception is not None:
            raise exception


class SentryClientMixin:
    config: GalaxyAppConfiguration
    application_stack: ApplicationStack
    is_webapp: bool

    def configure_sentry_client(self):
        self.sentry_client = None
        if self.config.sentry_dsn:
            event_level = self.config.sentry_event_level.upper()
            assert event_level in [
                "DEBUG",
                "INFO",
                "WARNING",
                "ERROR",
                "CRITICAL",
            ], f"Invalid sentry event level '{self.config.sentry.event_level}'"

            import sentry_sdk
            from sentry_sdk.integrations import (
                DidNotEnable,
                Integration,
            )
            from sentry_sdk.integrations.celery import CeleryIntegration
            from sentry_sdk.integrations.logging import LoggingIntegration
            from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration
            from sentry_sdk.integrations.starlette import StarletteIntegration

            sentry_logging = LoggingIntegration(
                level=logging.INFO,  # Capture info and above as breadcrumbs
                event_level=getattr(logging, event_level),  # Send errors as events
            )
            integrations: list[Integration] = [
                sentry_logging,
                StarletteIntegration(),
                CeleryIntegration(),
                SqlalchemyIntegration(),
            ]
            try:
                # galaxy-app installs without the web apps do not ship FastAPI.
                from sentry_sdk.integrations.fastapi import FastApiIntegration
            except DidNotEnable:
                pass
            else:
                integrations.append(FastApiIntegration())
            if self.is_webapp:
                # The web app serves the agent and MCP APIs, so it loads these libraries anyway.
                from sentry_sdk.integrations.pydantic_ai import PydanticAIIntegration

                integrations.append(PydanticAIIntegration())
                try:
                    # Older sentry-sdk releases do not support the installed MCP SDK.
                    from sentry_sdk.integrations.mcp import MCPIntegration
                except DidNotEnable as e:
                    log.warning("Sentry MCP integration not enabled: %s", e)
                else:
                    integrations.append(MCPIntegration())

            def before_send(event, hint):
                if "exc_info" in hint:
                    exc_type, exc_value, tb = hint["exc_info"]
                    if isinstance(exc_value, ToolTemplatingException):
                        # We set a custom fingerprint that may look like:
                        # ["Error occurred while {action_str.lower()} for tool '{tool.id}'",
                        #  "1.0",
                        #  "cannot find 'file_name' while searching for 'species_chromosomes.file_name'"]
                        # If we don't do this issues are never properly grouped since by default the calling stack is inspected,
                        # and that is always unique in cheetah as it is dynamically generated.
                        event["fingerprint"] = [
                            str(exc_value),
                            str(exc_value.tool_version),
                            str(exc_value.__cause__),
                        ]
                        event.setdefault("tags", {}).update(
                            {
                                "tool_is_latest": exc_value.is_latest,
                                "tool_id": str(exc_value.tool_id),
                                "tool_version": exc_value.tool_version,
                            }
                        )
                return event

            self.sentry_client = sentry_sdk.init(
                self.config.sentry_dsn,
                release=f"{self.config.version_major}.{self.config.version_minor}",
                # Auto-enabling integrations import every installed library Sentry
                # supports, including the AI SDKs Galaxy only loads when an agent runs.
                auto_enabling_integrations=False,
                integrations=integrations,
                traces_sample_rate=self.config.sentry_traces_sample_rate,
                ca_certs=self.config.sentry_ca_certs,
                before_send=before_send,
            )


class MinimalGalaxyApplication(BasicSharedApp, HaltableContainer, SentryClientMixin, HasToolBox):
    """Encapsulates the state of a minimal Galaxy application"""

    model: GalaxyModelMapping
    config: GalaxyAppConfiguration
    tool_cache: ToolCache
    job_config: jobs.JobConfiguration
    toolbox_search: ToolBoxSearch
    container_finder: containers.ContainerFinder
    install_model: ModelMapping
    object_store: BaseObjectStore
    _tool_data_tables: BaseToolDataTableManager | None
    _genome_builds: GenomeBuilds | None
    _toolbox: tools.ToolBox | None

    def __init__(self, fsmon=False, **kwargs) -> None:
        super().__init__()
        self._genome_builds = None
        self._tool_data_tables = None
        self._toolbox = None
        self.haltables = [
            ("object store", self._shutdown_object_store),
            ("database connection", self._shutdown_model),
        ]
        self._register_singleton(BasicSharedApp, self)
        if not log.handlers:
            # Paste didn't handle it, so we need a temporary basic log
            # configured.  The handler added here gets dumped and replaced with
            # an appropriately configured logger in configure_logging below.
            logging.basicConfig(level=logging.DEBUG)
        log.debug("python path is: %s", ", ".join(sys.path))
        self.name = "galaxy"
        self.is_webapp = kwargs.get("is_webapp", False)
        # Read config file and check for errors
        self.config = self._register_singleton(GalaxyAppConfiguration, GalaxyAppConfiguration(**kwargs))
        self.config.check()
        config_file = kwargs.get("global_conf", {}).get("__file__", None)
        if config_file:
            log.debug('Using "galaxy.ini" config file: %s', config_file)
        self._configure_models(
            check_migrate_databases=self.config.check_migrate_databases,
            config_file=config_file,
        )
        # Security helper
        self._configure_security()
        self._register_singleton(IdEncodingHelper, self.security)
        self._register_singleton(SharedModelMapping, self.model)
        self._register_singleton(GalaxyModelMapping, self.model)
        self._register_singleton(galaxy_scoped_session, self.model.context)
        self._register_singleton(install_model_scoped_session, self.install_model.context)
        # Load quota management.
        self.quota_agent = self._register_singleton(QuotaAgent, get_quota_agent(self.config, self.model))
        self.vault = self._register_singleton(Vault, VaultFactory.from_app(self))  # type: ignore[type-abstract]
        self._configure_object_store(fsmon=True)
        self._register_singleton(BaseObjectStore, self.object_store)
        galaxy.model.setup_global_object_store_for_models(self.object_store)

    def configure_fluent_log(self):
        if self.config.fluent_log:
            from galaxy.util.custom_logging.fluent_log import FluentTraceLogger

            self.trace_logger: FluentTraceLogger | None = FluentTraceLogger(
                "galaxy", self.config.fluent_host, self.config.fluent_port
            )
        else:
            self.trace_logger = None

    def _configure_genome_builds(self, data_table_name="__dbkeys__", load_old_style=True):
        self._genome_builds = GenomeBuilds(self, data_table_name=data_table_name, load_old_style=load_old_style)

    # lazy initialize genome_builds so tool_data_tables is also lazy
    @property
    def genome_builds(self) -> GenomeBuilds:
        if self._genome_builds is None:
            self._configure_genome_builds()
        assert self._genome_builds is not None
        return self._genome_builds

    def _configure_tool_config_files(self):
        self.config.tool_configs = self.config.all_tool_config_files()

    def _configure_toolbox(self):
        self.citations_manager = self._register_singleton(CitationsManager, CitationsManager(self))
        self.biotools_metadata_source = get_galaxy_biotools_metadata_source(self.config)

        # Apply the optional admin override of the curated tool→tag mapping
        # before any Tool is constructed, so the first tool load sees the
        # right TOOL_TAG_MAPPING.
        configure_tool_tag_mapping(self.config.tool_tag_mappings_file)

        # Loaded once: tool patch collection changes need a restart.
        self.tool_patches = tool_patch_database_from_config(self.config)

        # Initialize tool source store if configured
        self._init_tool_source_store()

        self.dynamic_tool_manager = DynamicToolManager(self)
        self._toolbox_lock = threading.RLock()

        # Use CachedToolBox if tool source store is available and populated
        if self._use_cached_toolbox():
            self._toolbox = self._create_cached_toolbox()
        else:
            self._toolbox = tools.ToolBox(self.config.tool_configs, self.config.tool_path, self)

        if self.tool_patches is not None:
            log.info("%s (parsed at startup; stored sources keep their recorded state)", self.tool_patches.summary())

        # Initialize container finder and toolbox search (requires toolbox)
        self._init_container_finder()
        self._set_enabled_container_types()
        index_help = self.config.index_tool_help
        if self._use_cached_toolbox():
            # Build search corpora from rendered cached panel views without
            # materializing their tool stubs.
            cached_toolbox = self.toolbox
            assert isinstance(cached_toolbox, CachedToolBox)
            search_singleton: ToolBoxSearch = CachedToolboxSearch(self.config, cached_toolbox)
        else:
            search_singleton = ToolBoxSearch(
                self.toolbox, index_dir=self.config.tool_search_index_dir, index_help=index_help
            )
        self.toolbox_search = self._register_singleton(ToolBoxSearch, search_singleton)

    def _init_tool_source_store(self) -> None:
        """Initialize the tool source store for efficient tool loading.

        Default deployments never touch the store: it is only built when the
        operator opted into ``use_cached_toolbox``. Misconfiguration (bad
        backend name, missing required setting) raises ``ConfigurationError``
        from ``build_tool_source_store`` — we let it propagate so the
        operator sees the failure at startup.
        """
        self.tool_source_store: ToolSourceStore | None = None
        if not self.config.use_cached_toolbox:
            return
        self.tool_source_store = self._register_singleton(
            ToolSourceStore,  # type: ignore[type-abstract,unused-ignore]
            build_tool_source_store(self.config),
        )
        stats = self.tool_source_store.get_stats()
        tool_count = stats.get("count", 0)
        log.info(f"Initialized tool source store (backend: {stats.get('backend', 'unknown')}, tools: {tool_count})")
        # Close cached state before a replacement application boot wires its
        # own store and toolbox, so no prior ToolIndex survives the handoff.
        self.haltables.insert(1, ("tool source store", self._shutdown_tool_source_store))
        self.haltables.insert(2, ("cached toolbox", self._shutdown_cached_toolbox))

    def _shutdown_tool_source_store(self) -> None:
        if self.tool_source_store is not None:
            try:
                self.tool_source_store.close()
            finally:
                self.tool_source_store = None

    def _shutdown_cached_toolbox(self) -> None:
        toolbox = self._toolbox
        if isinstance(toolbox, CachedToolBox):
            try:
                toolbox.close()
            except Exception as e:
                log.debug(f"_shutdown_cached_toolbox: {e}")

    def _use_cached_toolbox(self) -> bool:
        """Determine whether to use CachedToolBox instead of regular ToolBox.

        Opt-in is explicit: only ``use_cached_toolbox: true`` activates the
        cached toolbox. A populated store on its own (e.g. brought in by a
        per-conf ``store="..."`` attribute) does *not* flip a default
        deployment to cached-toolbox mode — that has to be a deliberate choice.
        """
        if self.tool_source_store is None:
            return False
        return bool(self.config.use_cached_toolbox)

    def _create_cached_toolbox(self) -> "tools.ToolBox":
        """Create a CachedToolBox instance."""
        cache_size = self.config.cached_toolbox_cache_size
        log.info(f"Using CachedToolBox with cache_size={cache_size}")

        return CachedToolBox(
            config_filenames=self.config.tool_configs,
            tool_root_dir=self.config.tool_path,
            app=self,  # type: ignore[arg-type]
            tool_source_store=self.tool_source_store,
            cache_size=cache_size,
        )

    def _init_container_finder(self):
        """Initialize the container finder for dependency resolution."""
        galaxy_root_dir = os.path.abspath(self.config.root)
        file_path = os.path.abspath(self.config.file_path)
        app_info = AppInfo(
            galaxy_root_dir=galaxy_root_dir,
            default_file_path=file_path,
            tool_data_path=self.config.tool_data_path,
            galaxy_data_manager_data_path=self.config.galaxy_data_manager_data_path,
            shed_tool_data_path=self.config.shed_tool_data_path,
            outputs_to_working_directory=self.config.outputs_to_working_directory,
            container_image_cache_path=self.config.container_image_cache_path,
            library_import_dir=self.config.library_import_dir,
            enable_mulled_containers=self.config.enable_mulled_containers,
            container_resolvers_config_file=self.config.container_resolvers_config_file,
            container_resolvers_config_dict=self.config.container_resolvers,
            involucro_path=self.config.involucro_path,
            involucro_auto_init=self.config.involucro_auto_init,
            mulled_channels=self.config.mulled_channels,
        )
        mulled_resolution_cache = None
        if self.config.mulled_resolution_cache_type:
            cache_opts = {
                "cache.type": self.config.mulled_resolution_cache_type,
                "cache.data_dir": self.config.mulled_resolution_cache_data_dir,
                "cache.lock_dir": self.config.mulled_resolution_cache_lock_dir,
                "cache.expire": self.config.mulled_resolution_cache_expire,
                "cache.url": self.config.mulled_resolution_cache_url,
                "cache.table_name": self.config.mulled_resolution_cache_table_name,
                "cache.schema_name": self.config.mulled_resolution_cache_schema_name,
            }
            mulled_resolution_cache = CacheManager(**parse_cache_config_options(cache_opts)).get_cache(
                "mulled_resolution"
            )
        self.container_finder = containers.ContainerFinder(app_info, mulled_resolution_cache=mulled_resolution_cache)

    @property
    def toolbox(self) -> tools.ToolBox:
        assert self._toolbox is not None
        return self._toolbox

    @property
    def toolbox_or_none(self) -> tools.ToolBox | None:
        return self._toolbox

    def _set_enabled_container_types(self):
        container_types_to_destinations = collections.defaultdict(list)
        for destinations in self.job_config.destinations.values():
            for destination in destinations:
                for enabled_container_type in self.container_finder._enabled_container_types(destination.params):
                    container_types_to_destinations[enabled_container_type].append(destination)
        self.toolbox.dependency_manager.set_enabled_container_types(container_types_to_destinations)
        self.toolbox.dependency_manager.resolver_classes.update(
            self.container_finder.default_container_registry.resolver_classes
        )
        self.toolbox.dependency_manager.dependency_resolvers.extend(
            self.container_finder.default_container_registry.container_resolvers
        )

    def _configure_tool_data_tables(self, from_shed_config):
        sources = tool_data_table_config_sources(
            self.config.tool_data_table_config_path,
            self.config.shed_tool_data_table_config,
            from_shed_config=from_shed_config,
            managed_optional=not self.config.is_set("shed_tool_data_table_config"),
        )
        try:
            self._tool_data_tables = ToolDataTableManager(
                tool_data_path=self.config.tool_data_path,
                config_sources=sources,
                other_config_dict=self.config,
                on_registration=self._tool_data_tables_registered,
                user_tool_access=UserToolTableAccess(denied=self.config.user_defined_tool_denied_data_tables),
            )
        except DataTableColumnMismatch as e:
            raise ConfigurationError(data_table_conflict_message(e, self.config.shed_tool_data_table_config)) from e

    def _tool_data_tables_registered(self, table_names: list[str]) -> None:
        if isinstance(self, StructuredApp):
            self.watchers.update_watch_data_table_paths()
        queue_worker: GalaxyQueueWorker | None = getattr(self, "queue_worker", None)
        if queue_worker is not None:
            queue_worker.send_control_task(
                "reload_tool_data_tables", noop_self=True, kwargs={"table_name": list(table_names)}
            )

    @property
    def tool_data_tables(self) -> BaseToolDataTableManager:
        if self._tool_data_tables is None:
            self._configure_tool_data_tables(from_shed_config=False)
        assert self._tool_data_tables is not None
        return self._tool_data_tables

    def _configure_datatypes_registry(self, use_display_applications=True, use_converters=True):
        # Create an empty datatypes registry.
        self.datatypes_registry = Registry(self.config)
        # Load the data types in the Galaxy distribution, which are defined in self.config.datatypes_config.
        datatypes_configs = self.config.datatypes_config
        for datatypes_config in listify(datatypes_configs):
            # Setting override=False would make earlier files would take
            # precedence - but then they wouldn't override tool shed
            # datatypes.
            self.datatypes_registry.load_datatypes(
                self.config.root,
                datatypes_config,
                override=True,
                use_display_applications=use_display_applications,
                use_converters=use_converters,
            )

    def _configure_object_store(self, **kwds):
        app_config = UserObjectStoresAppConfig(
            jobs_directory=self.config.jobs_directory,
            new_file_path=self.config.new_file_path,
            umask=self.config.umask,
            gid=self.config.gid,
            object_store_cache_size=self.config.object_store_cache_size,
            object_store_cache_path=self.config.object_store_cache_path,
            user_config_templates_use_saved_configuration=self.config.user_config_templates_use_saved_configuration,
        )
        self._register_singleton(UserObjectStoresAppConfig, app_config)
        vault_configured = is_vault_configured(self.vault)
        templates = ConfiguredObjectStoreTemplates.from_app_config(self.config, vault_configured=vault_configured)
        self.object_store_templates = self._register_singleton(ConfiguredObjectStoreTemplates, templates)
        user_object_store_resolver = self._register_abstract_singleton(
            UserObjectStoreResolver,  # type: ignore[type-abstract]  # https://github.com/python/mypy/issues/4717
            UserObjectStoreResolverImpl,
        )
        kwds["user_object_store_resolver"] = user_object_store_resolver
        self.object_store = build_object_store_from_config(self.config, **kwds)

    def _configure_security(self):
        self.security = IdEncodingHelper(id_secret=self.config.id_secret)
        Security.security = self.security

    def _configure_engines(self, db_url, install_db_url, combined_install_database):
        trace_logger = getattr(self, "trace_logger", None)
        engine = build_engine(
            db_url,
            self.config.database_engine_options,
            self.config.database_query_profiling_proxy,
            trace_logger,
            self.config.slow_query_log_threshold,
            self.config.thread_local_log,
            self.config.database_log_query_counts,
        )
        install_engine = None
        if not combined_install_database:
            install_engine = build_engine(install_db_url, self.config.install_database_engine_options)
        return engine, install_engine

    def _configure_models(self, check_migrate_databases=False, config_file=None):
        """Preconditions: object_store must be set on self."""
        # TODO this block doesn't seem to belong in this method
        if getattr(self.config, "max_metadata_value_size", None):
            custom_types.MAX_METADATA_VALUE_SIZE = self.config.max_metadata_value_size

        db_url = self.config.database_connection
        install_db_url = self.config.install_database_connection
        combined_install_database = is_one_database(db_url, install_db_url)
        engine, install_engine = self._configure_engines(db_url, install_db_url, combined_install_database)

        if self.config.database_wait:
            self._wait_for_database(db_url)

        if check_migrate_databases:
            self._verify_databases(engine, install_engine, combined_install_database)

        self.model = mapping.configure_model_mapping(
            self.config.file_path,
            self.config.use_pbkdf2,
            engine,
            combined_install_database,
            self.config.thread_local_log,
        )

        if combined_install_database:
            log.info("Install database targeting Galaxy's database configuration.")  # TODO this message is ambiguous
            self.install_model = self.model
        else:
            self.install_model = install_mapping.configure_model_mapping(install_engine)
            log.info(f"Install database using its own connection {install_db_url}")

    def _verify_databases(self, engine, install_engine, combined_install_database):
        install_template, install_encoding = None, None
        if not combined_install_database:  # Otherwise these options are not used.
            install_template = getattr(self.config, "install_database_template", None)
            install_encoding = getattr(self.config, "install_database_encoding", None)

        verify_databases(
            engine,
            self.config.database_template,
            self.config.database_encoding,
            install_engine,
            install_template,
            install_encoding,
            self.config.database_auto_migrate,
        )

    def _configure_signal_handlers(self, handlers):
        for sig, handler in handlers.items():
            signal.signal(sig, handler)

    def _wait_for_database(self, url):
        attempts = self.config.database_wait_attempts
        pause = self.config.database_wait_sleep
        for i in range(1, attempts):
            try:
                database_exists(url)
                break
            except Exception:
                log.info("Waiting for database: attempt %d of %d", i, attempts)
                time.sleep(pause)

    @property
    def tool_dependency_dir(self) -> str | None:
        return self.toolbox.dependency_manager.default_base_path

    def _shutdown_object_store(self):
        self.object_store.shutdown()

    def _shutdown_model(self):
        self.model.engine.dispose()


class GalaxyManagerApplication(MinimalManagerApp, MinimalGalaxyApplication):
    """Extends the MinimalGalaxyApplication with most managers that are not tied to a web or job handling context."""

    model: GalaxyModelMapping

    def wait_for_toolbox_reload(self, old_toolbox):
        timer = ExecutionTimer()
        log.debug("Waiting for toolbox reload")
        while timer.elapsed < INSTALLATION_RELOAD_TIMEOUT:
            if self.toolbox.has_reloaded(old_toolbox):
                log.debug("Finished waiting for toolbox reload %s", timer)
                break
            time.sleep(0.1)
        else:
            log.warning("Waiting for toolbox reload timed out after %s seconds", INSTALLATION_RELOAD_TIMEOUT)

    def __init__(
        self,
        configure_logging=True,
        use_converters=True,
        use_display_applications=True,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._register_singleton(MinimalManagerApp, self)  # type: ignore[type-abstract]
        self.execution_timer_factory = self._register_singleton(
            ExecutionTimerFactory, ExecutionTimerFactory(self.config)
        )
        self.configure_fluent_log()
        self.application_stack = self._register_singleton(ApplicationStack, application_stack_instance(app=self))
        if configure_logging:
            config.configure_logging(self.config, self.application_stack.facts)
        # Carbon emissions configuration
        carbon_intensity_entry = get_carbon_intensity_entry(self.config.geographical_server_location_code)
        self.carbon_intensity = carbon_intensity_entry["carbon_intensity"]
        self.geographical_server_location_name = carbon_intensity_entry["location_name"]
        # Initialize job metrics manager, needs to be in place before
        # config so per-destination modifications can be made.
        self.job_metrics = self._register_singleton(
            JobMetrics,
            JobMetrics(self.config.job_metrics_config_file, self.config.job_metrics, app=self),
        )
        # Initialize the job management configuration
        self.job_config = self._register_singleton(jobs.JobConfiguration)

        # Setup infrastructure for short term storage manager.
        short_term_storage_config_kwds: dict[str, Any] = {}
        short_term_storage_config_kwds["short_term_storage_directory"] = self.config.short_term_storage_dir
        short_term_storage_default_duration = self.config.short_term_storage_default_duration
        short_term_storage_maximum_duration = self.config.short_term_storage_maximum_duration
        if short_term_storage_default_duration is not None:
            short_term_storage_config_kwds["default_storage_duration"] = short_term_storage_default_duration
        if short_term_storage_maximum_duration:
            short_term_storage_config_kwds["maximum_storage_duration"] = short_term_storage_maximum_duration

        short_term_storage_config = ShortTermStorageConfiguration(**short_term_storage_config_kwds)
        short_term_storage_manager = ShortTermStorageManager(config=short_term_storage_config)
        self._register_singleton(ShortTermStorageAllocator, short_term_storage_manager)  # type: ignore[type-abstract]
        self._register_singleton(ShortTermStorageMonitor, short_term_storage_manager)  # type: ignore[type-abstract]

        # Tag handler
        tag_handler = GalaxyTagHandler(self.model.context)
        self.tag_handler = self._register_singleton(GalaxyTagHandler, tag_handler)
        self.user_manager = self._register_singleton(UserManager)
        self._register_singleton(GalaxySessionManager)
        self.hda_manager = self._register_singleton(HDAManager)
        self.history_manager = self._register_singleton(HistoryManager)
        self.job_search = self._register_singleton(JobSearch)
        self.dataset_collection_manager = self._register_singleton(DatasetCollectionManager)
        self.dynamic_tool_manager = self._register_singleton(DynamicToolManager)
        self.workflow_manager = self._register_singleton(WorkflowsManager)
        self.workflow_contents_manager = self._register_singleton(WorkflowContentsManager)
        self.landing_request_manager = self._register_singleton(LandingRequestManager)
        self.library_folder_manager = self._register_singleton(FolderManager)
        self.library_manager = self._register_singleton(LibraryManager)
        self.library_datasets_manager = self._register_singleton(LibraryDatasetsManager)
        self.role_manager = self._register_singleton(RoleManager)
        # Wakes the job handler and workflow scheduler of this process on changes the
        # database announces, once started after forking.
        self.database_change_listener = self._register_singleton(
            DatabaseChangeListener, DatabaseChangeListener(self.model.engine)
        )
        self.job_manager = self._register_singleton(JobManager)

        # AMQP connection + a publisher-ready queue worker. Celery worker processes
        # inherit this via GalaxyManagerApplication so they can fan out SSE events
        # to web workers (no consumer thread is started here — see bind_publisher).
        self.amqp_internal_connection_obj = galaxy.queues.connection_from_config(self.config)
        if self.amqp_internal_connection_obj is not None:
            self.queue_worker = self._register_singleton(GalaxyQueueWorker, GalaxyQueueWorker(self))
            self.queue_worker.bind_publisher()

        # SSE dispatcher must be registered before NotificationManager so Lagom
        # can auto-inject the Optional[SSEEventDispatcher] constructor arg.
        sse_dispatcher = self._register_singleton(
            SSEEventDispatcher,
            SSEEventDispatcher(
                queue_worker=getattr(self, "queue_worker", None),
                application_stack=self.application_stack,
                statsd_client=self.execution_timer_factory.galaxy_statsd_client,
            ),
        )

        def send_user_quota_updates(updates: UserQuotaUpdates) -> None:
            sse_dispatcher.user_quota_update(sorted(updates.user_ids), broadcast=updates.broadcast)

        self.user_quota_update_batcher = UserQuotaUpdateBatcher(send_user_quota_updates)
        if self.config.enable_sse_updates:
            send_user_quota_updates_on_commit(self.model.session, self.user_quota_update_batcher.add)
        self.haltables.insert(0, ("user quota updates", self.user_quota_update_batcher.flush))
        if self.config.enable_sse_updates:
            ChangeEventPublisher(self[SSEEventDispatcher]).register(self.model.session)
        self.notification_manager = self._register_singleton(NotificationManager)
        self.interactivetool_manager = InteractiveToolManager(self)

        self.task_manager = self._register_abstract_singleton(
            AsyncTasksManager,  # type: ignore[type-abstract]  # https://github.com/python/mypy/issues/4717
            CeleryAsyncTasksManager,
        )

        # ConfiguredFileSources
        vault_configured = is_vault_configured(self.vault)
        templates = ConfiguredFileSourceTemplates.from_app_config(self.config, vault_configured=vault_configured)
        file_sources_config: FileSourcePluginsConfig = FileSourcePluginsConfig.from_app_config(
            self.config, is_webapp=self.is_webapp
        )
        self._register_singleton(FileSourcePluginsConfig, file_sources_config)
        file_source_plugin_loader = FileSourcePluginLoader()
        self._register_singleton(FileSourcePluginLoader, file_source_plugin_loader)
        self.file_source_templates = self._register_singleton(ConfiguredFileSourceTemplates, templates)
        self._register_singleton(
            UserDefinedFileSourcesConfig,
            UserDefinedFileSourcesConfig.from_app_config(self.config),
        )
        user_defined_file_sources = self._register_abstract_singleton(
            UserDefinedFileSources,  # type: ignore[type-abstract]  # https://github.com/python/mypy/issues/4717
            UserDefinedFileSourcesImpl,
        )
        configured_file_source_conf: ConfiguredFileSourcesConf = ConfiguredFileSourcesConf.from_app_config(self.config)
        file_sources = ConfiguredFileSources(
            file_sources_config,
            configured_file_source_conf,
            load_stock_plugins=True,
            plugin_loader=file_source_plugin_loader,
            user_defined_file_sources=user_defined_file_sources,
        )
        self.file_sources = self._register_singleton(ConfiguredFileSources, file_sources)
        self._register_singleton(FileSourceInstancesManager)

        # Load security policy.
        self.security_agent = self.model.security_agent
        self.host_security_agent = galaxy.model.security.HostAgent(
            self.security_agent.sa_session,
            permitted_actions=self.security_agent.permitted_actions,
        )

        # We need the datatype registry for running certain tasks that modify HDAs, and to build the registry we need
        # to setup the installed repositories ... this is not ideal
        self._configure_tool_config_files()
        self.trs_proxy = self._register_singleton(TrsProxy, TrsProxy(self.config))
        self._configure_datatypes_registry(
            use_converters=use_converters,
            use_display_applications=use_display_applications,
        )
        self._register_singleton(Registry, self.datatypes_registry)
        galaxy.model.set_datatypes_registry(self.datatypes_registry)
        self.configure_sentry_client()
        # Load dbkey / genome build manager
        self._configure_genome_builds(data_table_name="__dbkeys__", load_old_style=True)
        # Tool Data Tables
        self._configure_tool_data_tables(from_shed_config=False)

        self._configure_tool_shed_registry()
        self._register_singleton(tool_shed_registry.Registry, self.tool_shed_registry)
        self._register_celery_galaxy_task_components()

        # Celery manager apps also finish jobs and submit automatic error reports.
        self._error_reports = self._register_singleton(
            ErrorReports, ErrorReports(self.config.error_report_file, app=self)
        )
        self.tool_cache = self._register_singleton(ToolCache)

    def _register_celery_galaxy_task_components(self):
        """
        Register subtype class instances for user rate limiting and concurrency
        limiting of celery task executions. Both can be enabled independently
        or together (combined via GalaxyTaskBeforeStartCombined).
        """
        hooks: list[GalaxyTaskBeforeStart] = []

        # Rate limiting hook
        if self.config.celery_user_rate_limit:
            if is_postgres(self.config.database_connection):  # type: ignore[arg-type]
                hooks.append(
                    GalaxyTaskBeforeStartUserRateLimitPostgres(self.config.celery_user_rate_limit, self.model.session)
                )
            else:
                hooks.append(
                    GalaxyTaskBeforeStartUserRateLimitStandard(self.config.celery_user_rate_limit, self.model.session)
                )

        # Concurrency limiting hook
        if self.config.celery_user_concurrency_limit:
            if is_postgres(self.config.database_connection):  # type: ignore[arg-type]
                hooks.append(
                    GalaxyTaskBeforeStartConcurrencyLimitPostgres(
                        self.config.celery_user_concurrency_limit, self.model.session
                    )
                )
            else:
                hooks.append(
                    GalaxyTaskBeforeStartConcurrencyLimitStandard(
                        self.config.celery_user_concurrency_limit, self.model.session
                    )
                )

        # Register the appropriate before_start hook
        if len(hooks) > 1:
            task_before_start: GalaxyTaskBeforeStart = GalaxyTaskBeforeStartCombined(*hooks)
        elif len(hooks) == 1:
            task_before_start = hooks[0]
        else:
            task_before_start = GalaxyTaskBeforeStart()
        self._register_singleton(GalaxyTaskBeforeStart, task_before_start)

        # Register after_return hook for concurrency tracking cleanup
        task_after_return: GalaxyTaskAfterReturn
        if self.config.celery_user_concurrency_limit:
            task_after_return = GalaxyTaskAfterReturnConcurrencyLimit(self.model.session)
        else:
            task_after_return = GalaxyTaskAfterReturn()
        self._register_singleton(GalaxyTaskAfterReturn, task_after_return)

    def _configure_tool_shed_registry(self) -> None:
        # Set up the tool sheds registry
        if os.path.isfile(self.config.tool_sheds_config_file):
            self.tool_shed_registry = tool_shed_registry.Registry(self.config.tool_sheds_config_file)
        else:
            self.tool_shed_registry = tool_shed_registry.Registry()

    @property
    def is_job_handler(self) -> bool:
        return (
            self.config.track_jobs_in_database and self.job_config.is_handler
        ) or not self.config.track_jobs_in_database

    @property
    def error_reports(self) -> ErrorReports:
        return self._error_reports

    @property
    def writes_tool_search_index(self) -> bool:
        """Whether this process writes the shared ``tool_search_index_dir``."""
        return False

    def reindex_tool_search(self) -> None:
        # Call this when tools are added or removed. Defined here rather than on
        # MinimalGalaxyApplication so it wins over the MinimalManagerApp
        # interface stub in the MRO, the same way is_job_handler does.
        # Celery manager apps intentionally have no toolbox or search index.
        if self.toolbox_or_none is None or not self.writes_tool_search_index:
            return
        self.toolbox_search.build_index(
            tool_cache=self.tool_cache,
            toolbox=self.toolbox,
            index_help=self.config.index_tool_help,
        )
        self.tool_cache.reset_status()

    def ensure_tool_search_index(self) -> None:
        """Index the toolbox once per toolbox reload."""
        if self.toolbox_or_none is None or not self.writes_tool_search_index:
            return
        if self.toolbox_search.build_index_if_stale(
            tool_cache=self.tool_cache,
            toolbox=self.toolbox,
            index_help=self.config.index_tool_help,
        ):
            self.tool_cache.reset_status()


class UniverseApplication(StructuredApp, GalaxyManagerApplication, InstallationTarget[tools.ToolBox]):
    """Encapsulates the state of a Universe application"""

    model: GalaxyModelMapping

    def __init__(self, **kwargs) -> None:
        startup_timer = ExecutionTimer()
        super().__init__(fsmon=True, **kwargs)
        self.haltables = [
            # Before the queue worker, which sends them
            ("user quota updates", self.user_quota_update_batcher.flush),
            ("queue worker", self._shutdown_queue_worker),
            ("file watcher", self._shutdown_watcher),
            ("database heartbeat", self._shutdown_database_heartbeat),
            ("run notification monitor", self._shutdown_run_notification_monitor),
            ("SSE connection gauge emitter", self._shutdown_sse_connection_gauge_emitter),
            ("history audit monitor", self._shutdown_history_audit_monitor),
            ("database change listener", self.database_change_listener.shutdown),
            ("workflow scheduler", self._shutdown_scheduling_manager),
            ("object store", self._shutdown_object_store),
            ("job manager", self._shutdown_job_manager),
            ("application heartbeat", self._shutdown_heartbeat),
            ("repository manager", self._shutdown_repo_manager),
            ("database connection", self._shutdown_model),
            ("application stack", self._shutdown_application_stack),
        ]
        self._register_singleton(StructuredApp, self)  # type: ignore[type-abstract]
        # A lot of postfork initialization depends on the server name, ensure it is set immediately after forking before other postfork functions
        self.application_stack.register_postfork_function(self.application_stack.set_postfork_server_name, self)
        self.config.reload_sanitize_allowlist(explicit="sanitize_allowlist_file" in kwargs)
        # amqp_internal_connection_obj and queue_worker are built in GalaxyManagerApplication
        # (so Celery workers also get a publisher); here we only register the consumer path,
        # which is started later via the application_stack postfork hook.
        # SSE connection manager for real-time notification push.
        # Consumed via ``depends(SSEConnectionManager)`` / ``app[SSEConnectionManager]``,
        # so no module-level attribute is needed — keep the container wiring only.
        self._register_singleton(
            SSEConnectionManager,
            SSEConnectionManager(
                statsd_client=self.execution_timer_factory.galaxy_statsd_client,
            ),
        )

        self.dependency_resolvers_view = self._register_singleton(
            DependencyResolversView, DependencyResolversView(self)
        )
        self.test_data_resolver = self._register_singleton(
            TestDataResolver,
            TestDataResolver(file_dirs=self.config.tool_test_data_directories),
        )
        self.api_keys_manager = self._register_singleton(ApiKeyManager)

        # Genomes
        self.genomes = self._register_singleton(Genomes)
        # Data providers registry.
        self.data_provider_registry = self._register_singleton(DataProviderRegistry)

        self.tool_shed_repository_cache = self._register_singleton(ToolShedRepositoryCache)
        # Watch various config files for immediate reload
        self.watchers = self._register_singleton(ConfigWatchers)
        self._configure_toolbox()
        # Load Data Manager
        self.data_managers = self._register_singleton(DataManagers)
        self.installed_repository_manager = self._register_singleton(
            InstalledRepositoryManager, InstalledRepositoryManager(self)
        )
        # Load the update repository manager.
        self.update_repository_manager = self._register_singleton(
            UpdateRepositoryManager, UpdateRepositoryManager(self)
        )
        # Load datatype display applications defined in local datatypes_conf.xml
        self.datatypes_registry.load_display_applications(self)
        # Load datatype converters defined in local datatypes_conf.xml
        self.datatypes_registry.load_datatype_converters(self.toolbox)
        # Load external metadata tool
        self.datatypes_registry.load_external_metadata_tool(self.toolbox)
        # Load history import/export tools.
        load_lib_tools(self.toolbox)
        # visualizations registry: associates resources with visualizations, controls how to render
        self.visualizations_registry = self._register_singleton(
            VisualizationsRegistry,
            VisualizationsRegistry(
                self,
                directories_setting=self.config.visualization_plugins_directory,
            ),
        )
        # Tours registry
        tour_registry = build_tours_registry(self.config.tour_config_dir)
        self.tour_registry = tour_registry
        self[ToursRegistry] = tour_registry  # type: ignore[type-abstract]
        # Webhooks registry
        self.webhooks_registry = self._register_singleton(WebhooksRegistry, WebhooksRegistry(self.config.webhooks_dir))
        self._register_singleton(AdminExtensionsManager)
        self._register_singleton(AdminSettingsStore)
        self._register_singleton(AdminSettingsManager)
        # Heartbeat for thread profiling
        self.heartbeat = None
        self.auth_manager = self._register_singleton(auth.AuthManager, auth.AuthManager(self.config))
        # Start the heartbeat process if configured and available
        if self.config.use_heartbeat:
            self.heartbeat = heartbeat.Heartbeat(
                self.config,
                period=self.config.heartbeat_interval,
                fname=self.config.heartbeat_log,
            )
            self.heartbeat.daemon = True
            self.application_stack.register_postfork_function(self.heartbeat.start)

        self.authnz_manager = None
        if self.config.enable_oidc:
            from galaxy.authnz import managers

            self.authnz_manager = managers.AuthnzManager(
                self,
                self.config.oidc_config_file,
                self.config.oidc_backends_config_file,
            )

            # If there is only a single external authentication provider in use
            # TODO: Future work will expand on this and provide an interface for
            # multiple auth providers allowing explicit authenticated association.
            self.config.fixed_delegated_auth = (
                len(list(self.config.oidc)) == 1 and len(list(self.auth_manager.authenticators)) == 0
            )
            # The default pipeline associates a login by email only for a user who is logged in
            # (associate_by_email_if_logged_in). A configured pipeline can still use the step of social_core,
            # which associates a first login with the account that has its email.
            configured_pipeline = [
                *(self.config.oidc_auth_pipeline or []),
                *(self.config.oidc_auth_pipeline_extra or []),
            ]
            self.config.oidc_logins_associate_by_email = (
                "social_core.pipeline.social_auth.associate_by_email" in configured_pipeline
            )

        if not self.config.enable_celery_tasks and self.config.history_audit_table_prune_interval > 0:
            self.prune_history_audit_task = IntervalTask(
                func=lambda: galaxy.model.HistoryAudit.prune(self.model.session),
                name="HistoryAuditTablePruneTask",
                interval=self.config.history_audit_table_prune_interval,
                immediate_start=False,
                time_execution=True,
            )
            self.application_stack.register_postfork_function(self.prune_history_audit_task.start)
            self.haltables.append(("HistoryAuditTablePruneTask", self.prune_history_audit_task.shutdown))
        self.proxy_manager = ProxyManager(self.config)

        # Must be initialized after job_config.
        self.workflow_scheduling_manager = self._register_singleton(
            scheduling_manager.WorkflowSchedulingManager, scheduling_manager.WorkflowSchedulingManager(self)
        )

        # Monitor workflow completion on workflow handlers.
        self.workflow_completion_manager = WorkflowCompletionManager(self)
        self.workflow_completion_hook_registry = self._register_singleton(
            WorkflowCompletionHookRegistry, WorkflowCompletionHookRegistry(self)
        )
        self.workflow_completion_monitor: WorkflowCompletionMonitor | None = None
        if self.workflow_scheduling_manager._is_workflow_handler():
            self.workflow_completion_monitor = WorkflowCompletionMonitor(
                self,
                self.workflow_completion_manager,
                self.workflow_completion_hook_registry,
            )
            self.application_stack.register_postfork_function(self.workflow_completion_monitor.start)
            self.haltables.append(
                (
                    "WorkflowCompletionMonitor",
                    self.workflow_completion_monitor.shutdown_monitor,
                )
            )

        # Start the job manager
        self.application_stack.register_postfork_function(self.job_manager.start)
        # After the job handler and workflow scheduler subscribed to their notifications.
        self.application_stack.register_postfork_function(self.database_change_listener.start)
        # Must be initialized after any component that might make use of stack messaging is configured. Alternatively if
        # it becomes more commonly needed we could create a prefork function registration method like we do with
        # postfork functions.
        self.application_stack.init_late_prefork()

        # Configure handling of signals
        handlers = {}
        if self.heartbeat:
            handlers[signal.SIGUSR1] = self.heartbeat.dump_signal_handler
        self._configure_signal_handlers(handlers)

        self.database_heartbeat = DatabaseHeartbeat(
            application_stack=self.application_stack,
            app_type=WEBAPP if self.is_webapp else None,
        )
        self.database_heartbeat.add_change_callback(self.watchers.change_state)
        self.database_heartbeat.add_change_callback(self._on_config_watcher_change)
        if self.is_webapp and (self.config.enable_notification_system or self.config.smtp_server):
            run_notification_monitor = self._register_singleton(RunNotificationMonitor)
            self.database_heartbeat.add_change_callback(run_notification_monitor.on_role_change)
        self.application_stack.register_postfork_function(self.database_heartbeat.start)

        # History audit monitor for SSE-based history updates. The monitor only
        # runs on the single process elected via DatabaseHeartbeat's
        # is_history_audit_monitor role — a standalone ``galaxy-sse-monitor``
        # daemon wins that election when present, otherwise one webapp picks it
        # up. start/stop are driven by heartbeat role transitions rather than
        # postfork, so the monitor cleanly migrates when the leader dies.
        if self.config.enable_sse_updates:
            monitor = self._register_singleton(HistoryAuditMonitor)
            self.database_heartbeat.add_audit_monitor_change_callback(monitor.on_role_change)

        # Per-worker SSE connection-count gauge. The SSEConnectionManager is
        # per-process state, so it must be sampled here in each web worker
        # rather than from the Celery beat task (which holds no connections and
        # would always report zero). Opt-in (enable_sse_connection_metrics) and
        # only when statsd is actually configured (a non-None client) and the
        # shared queue_metrics_interval cadence is enabled. The server_name is
        # read post-fork so each worker tags its own series.
        self.sse_connection_gauge_emitter: SSEConnectionGaugeEmitter | None = None
        statsd_client = self.execution_timer_factory.galaxy_statsd_client
        if (
            statsd_client is not None
            and self.config.enable_sse_connection_metrics
            and self.config.queue_metrics_interval > 0
        ):

            def _start_sse_connection_gauge_emitter():
                self.sse_connection_gauge_emitter = SSEConnectionGaugeEmitter(
                    self[SSEConnectionManager],
                    self.config.server_name,
                    interval=self.config.queue_metrics_interval,
                )
                self.sse_connection_gauge_emitter.start()

            self.application_stack.register_postfork_function(_start_sse_connection_gauge_emitter)

        # Start web stack message handling
        self.application_stack.register_postfork_function(self.application_stack.start)
        self.application_stack.register_postfork_function(self.queue_worker.bind_and_start)
        # Reload toolbox to pick up changes to toolbox made after master was ready
        self.application_stack.register_postfork_function(
            lambda: reload_toolbox(self, save_integrated_tool_panel=False),
            post_fork_only=True,
        )
        # Delay toolbox index until after startup
        self.application_stack.register_postfork_function(
            lambda: send_local_control_task(self, "rebuild_toolbox_search_index")
        )

        # Inject url_for for components to more easily optionally depend
        # on url_for.
        self.url_for = url_for

        self.server_starttime = server_starttime  # used for cachebusting
        # Limit lifetime of tool shed repository cache to app startup
        self.tool_shed_repository_cache = None
        self.api_spec = None
        self.legacy_mapper = None
        self.application_stack.register_postfork_function(self.object_store.start)
        log.info(f"Galaxy app startup finished {startup_timer}")

    def _shutdown_queue_worker(self):
        self.queue_worker.shutdown()

    def _shutdown_watcher(self):
        self.watchers.shutdown()

    def _on_config_watcher_change(self, is_config_watcher: bool) -> None:
        # The election runs on the heartbeat thread and can land after the
        # postfork ``rebuild_toolbox_search_index`` task has already skipped
        # this not-yet-elected process, so the new watcher queues its own.
        if is_config_watcher:
            send_local_control_task(self, "rebuild_toolbox_search_index")

    @property
    def writes_tool_search_index(self) -> bool:
        # Every process searches the shared tool_search_index_dir and reopens it
        # per query, so the elected config watcher is its only writer.
        return bool(self.is_webapp and self.database_heartbeat.is_config_watcher)

    def _shutdown_database_heartbeat(self):
        self.database_heartbeat.shutdown()

    def _shutdown_run_notification_monitor(self):
        if self.is_webapp and (self.config.enable_notification_system or self.config.smtp_server):
            self[RunNotificationMonitor].shutdown()

    def _shutdown_sse_connection_gauge_emitter(self):
        if self.sse_connection_gauge_emitter is not None:
            self.sse_connection_gauge_emitter.shutdown()

    def _shutdown_history_audit_monitor(self):
        if not self.config.enable_sse_updates:
            return
        self[HistoryAuditMonitor].shutdown()

    def _shutdown_scheduling_manager(self):
        self.workflow_scheduling_manager.shutdown()

    def _shutdown_job_manager(self):
        self.job_manager.shutdown()

    def _shutdown_heartbeat(self):
        if self.heartbeat:
            self.heartbeat.shutdown()

    def _shutdown_repo_manager(self):
        self.update_repository_manager.shutdown()

    def _shutdown_application_stack(self):
        self.application_stack.shutdown()


class StatsdStructuredExecutionTimer(StructuredExecutionTimer):
    def __init__(self, galaxy_statsd_client, *args, **kwds):
        self.galaxy_statsd_client = galaxy_statsd_client
        super().__init__(*args, **kwds)

    def to_str(self, **kwd):
        self.galaxy_statsd_client.timing(self.timer_id, self.elapsed * 1000.0, kwd)
        return super().to_str(**kwd)


class ExecutionTimerFactory:
    def __init__(self, config):
        if statsd_host := getattr(config, "statsd_host", None):
            from galaxy.web.statsd_client import GalaxyStatsdClient

            self.galaxy_statsd_client: GalaxyStatsdClient | None = GalaxyStatsdClient(
                statsd_host,
                getattr(config, "statsd_port", 8125),
                getattr(config, "statsd_prefix", "galaxy"),
                getattr(config, "statsd_influxdb", False),
                getattr(config, "statsd_mock_calls", False),
            )
        else:
            self.galaxy_statsd_client = None

    def get_timer(self, *args, **kwd):
        if self.galaxy_statsd_client:
            return StatsdStructuredExecutionTimer(self.galaxy_statsd_client, *args, **kwd)
        else:
            return StructuredExecutionTimer(*args, **kwd)
