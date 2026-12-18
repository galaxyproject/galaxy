"""
Support for running a tool in Galaxy via an internal job management system
"""

import abc
import copy
import datetime
import errno
import functools
import glob
import json
import logging
import os
import pwd
import shlex
import shutil
import sys
import threading
import time
import traceback
from collections import defaultdict
from collections.abc import (
    Callable,
    Iterable,
    Mapping,
)
from dataclasses import (
    dataclass,
    field,
)
from json import loads
from typing import (
    Any,
    cast,
    Optional,
    TYPE_CHECKING,
    TypedDict,
)

import yaml
from packaging.version import Version
from pulsar.client.staging import COMMAND_VERSION_FILENAME
from sqlalchemy import (
    func,
    inspect,
    or_,
    select,
    union,
    update,
)
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import joinedload

from galaxy import (
    model,
    util,
)
from galaxy.datatypes import sniff
from galaxy.exceptions import (
    InsufficientPermissionsException,
    MessageException,
    ObjectInvalid,
    ObjectNotFound,
)
from galaxy.files import ProvidesFileSourcesUserContext
from galaxy.job_execution.actions.post import ActionBox
from galaxy.job_execution.compute_environment import (
    ProtectedInputsComputeEnvironment,
    remote_evaluation_paths,
    SharedComputeEnvironment,
)
from galaxy.job_execution.datasets import DatasetPath
from galaxy.job_execution.output_collect import (
    collect_extra_files,
    collect_shrinked_content_from_path,
    escape_preserving_wildcards,
    PermissionProvider,
    rejected_work_dir_outputs_file,
)
from galaxy.job_execution.protection import (
    DATATYPES_CONFIG_FILENAME,
    JobProtectionPolicy,
    PLAN_FILENAME,
    ProtectionDestination,
    ProtectionError,
    ProtectionPlan,
)
from galaxy.job_execution.setup import (
    ensure_configs_directory,
    JobIO,
    JobWorkingDirectory,
    TOOL_PROVIDED_JOB_METADATA_FILE,
    TOOL_PROVIDED_JOB_METADATA_KEYS,
    validate_working_directory_path,
)
from galaxy.jobs.environment import (
    DestinationEnvironmentEntry,
    EnvironmentScope,
    EnvironmentStatement,
    normalize_environment_entry,
)
from galaxy.jobs.job_destination import (
    JobDestination,
    PERSISTED_RESUBMIT_KEY,
)
from galaxy.jobs.mapper import (
    JobMappingException,
    JobRunnerMapper,
)
from galaxy.jobs.runners import (
    BaseJobRunner,
    JobState,
)
from galaxy.metadata import (
    get_metadata_compute_strategy,
    job_metadata_directory,
    REMOTE_COMMAND_LINE_FILE,
)
from galaxy.model import (
    Dataset,
    Job,
    JobOutputNameTooLongError,
    LibraryDatasetDatasetAssociation,
    store,
    Task,
)
from galaxy.model.metadata import MetadataTempFilePathError
from galaxy.model.store import copy_dataset_instance_metadata_attributes
from galaxy.model.store.discover import (
    ensure_job_path_in_job_directory,
    MaxDiscoveredFilesExceededError,
    OutputCollectionSecurityError,
)
from galaxy.objectstore import (
    is_user_object_store,
    ObjectStorePopulator,
    serialize_static_object_store_config,
)
from galaxy.schema.tasks import ComputeDatasetHashTaskRequest
from galaxy.structured_app import MinimalManagerApp
from galaxy.tool_util.deps import requirements
from galaxy.tool_util.deps.container_classes import JOB_DIRECTORY_CONTAINER_SUBDIRECTORIES
from galaxy.tool_util.output_checker import (
    check_output,
    DETECTED_JOB_STATE,
    MaxDiscoveredFilesJobMessage,
    output_discovery_job_message,
    OutputCollectionSecurityJobMessage,
    runtime_environment_job_messages,
    unknown_datatype_job_message,
)
from galaxy.tool_util.parser.stdio import StdioErrorLevel
from galaxy.tool_util.runtime_environment import required_variable_names
from galaxy.tools.evaluation import (
    PartialToolEvaluator,
    ToolEvaluator,
    UserToolEvaluator,
)
from galaxy.tools.job_parameters import (
    DBKEY,
    ELEMENT_IDENTIFIER_SUFFIX,
    is_element_identifier_parameter,
)
from galaxy.tools.parameters import (
    collect_directory_uris,
    params_to_json_internal,
)
from galaxy.util import (
    parse_xml_string,
    RWXRWXRWX,
    safe_makedirs,
    unicodify,
)
from galaxy.util.bunch import Bunch
from galaxy.util.expressions import ExpressionContext
from galaxy.util.path import external_chown
from galaxy.util.properties import running_from_source
from galaxy.util.xml_macros import load
from galaxy.web_stack.handlers import ConfiguresHandlers
from galaxy.work.context import WorkRequestContext

if TYPE_CHECKING:
    from galaxy.jobs.handler import BaseJobHandlerQueue
    from galaxy.model import HistoryDatasetAssociation
    from galaxy.tools import Tool
    from galaxy.util import (
        Element,
        ElementTree,
    )

log = logging.getLogger(__name__)

# Override with config.default_job_shell.
DEFAULT_JOB_SHELL = "/bin/bash"
DEFAULT_LOCAL_WORKERS = 4

DEFAULT_CLEANUP_JOB = "always"
VALID_TOOL_CLASSES = ["local", "requires_galaxy", "user_defined"]


class ResubmitConfigDict(TypedDict, total=False):
    environment: str | None
    # Same as ``environment``, the name TPV uses.
    destination: str | None
    condition: str | None
    handler: str | None
    delay: str | None


class JobToolConfiguration(Bunch):
    """
    Provides details on what handler and destination a tool should use

    A JobToolConfiguration will have the required attribute 'id' and optional
    attributes 'handler', 'destination', and 'params'
    """

    def __init__(self, **kwds):
        self["handler"] = None
        self["destination"] = None
        self["params"] = {}
        super().__init__(**kwds)

    def get_resource_group(self):
        return self.get("resources", None)


def config_exception(e, file):
    abs_path = os.path.abspath(file)
    message = f"Problem parsing file '{abs_path}', "
    message += "please correct the indicated portion of the file and restart Galaxy. "
    message += unicodify(e)
    log.exception(message)
    return Exception(message)


def job_config_xml_to_dict(config, root: "Element") -> dict[str, Any]:
    config_dict: dict[str, Any] = {}

    runners: dict[str, dict[str, Any]] = {}
    config_dict["runners"] = runners

    # Parser plugins section populate 'runners' and 'dynamic' in config_dict.
    if (plugins := root.find("plugins")) is not None:
        for plugin in ConfiguresHandlers._findall_with_required(plugins, "plugin", ("id", "type", "load")):
            if plugin.get("type") == "runner":
                workers = plugin.get("workers", plugins.get("workers", JobConfiguration.DEFAULT_NWORKERS))
                runner_kwds = JobConfiguration.get_params(config, plugin)
                plugin_id = plugin.get("id")
                assert plugin_id is not None
                runner_info = dict(id=plugin_id, load=plugin.get("load"), workers=int(workers), kwds=runner_kwds)
                runners[plugin_id] = runner_info
            else:
                log.error(f"Unknown plugin type: {plugin.get('type')}")

        for plugin in ConfiguresHandlers._findall_with_required(plugins, "plugin", ("id", "type")):
            if plugin.get("id") == "dynamic" and plugin.get("type") == "runner":
                config_dict["dynamic"] = JobConfiguration.get_params(config, plugin)

    handling_config_dict = ConfiguresHandlers.xml_to_dict(config, root.find("handlers"))
    config_dict["handling"] = handling_config_dict

    # Parse destinations
    environments = []

    destinations = root.find("destinations")
    assert destinations is not None
    for destination in ConfiguresHandlers._findall_with_required(destinations, "destination", ("id", "runner")):
        destination_id = destination.get("id")
        destination_metrics = destination.get("metrics", None)

        environment: dict[str, Any] = {"id": destination_id}

        metrics_to_dict: dict[str, str | Element] = {"src": "default"}
        if destination_metrics:
            if not util.asbool(destination_metrics):
                metrics_to_dict = {"src": "disabled"}
            else:
                metrics_to_dict = {"src": "path", "path": destination_metrics}
        else:
            metrics_elements = ConfiguresHandlers._findall_with_required(destination, "job_metrics", ())
            if metrics_elements:
                metrics_to_dict = {"src": "xml_element", "xml_element": metrics_elements[0]}

        environment["metrics"] = metrics_to_dict

        params = JobConfiguration.get_params(config, destination)
        # Handle legacy XML enabling sudo when using docker by default.
        if "docker_sudo" not in params:
            params["docker_sudo"] = "true"

        # TODO: handle enabled/disabled in configure_from
        environment["params"] = params
        environment["_scoped_env"] = JobConfiguration.get_envs(destination)
        environment["_job_env_configured"] = bool(destination.findall("job_env"))
        destination_resubmits = JobConfiguration.get_resubmits(destination)
        if destination_resubmits:
            environment["resubmit"] = destination_resubmits
        # TODO: handle empty resubmits defaults in configure_from

        runner = destination.get("runner")
        if runner:
            environment["runner"] = runner

        tags = destination.get("tags")
        # Store tags as a list
        if tags is not None:
            environment["tags"] = [x.strip() for x in tags.split(",")]

        environments.append(environment)

    config_dict["execution"] = {
        "environments": environments,
    }
    default_destination = ConfiguresHandlers.get_xml_default(config, destinations)
    if default_destination:
        config_dict["execution"]["default"] = default_destination

    resources_config_dict: dict[str, Any] = {}
    resource_groups = {}

    # Parse resources...
    if (resources := root.find("resources")) is not None:
        default_resource_group = resources.get("default", None)
        if default_resource_group:
            resources_config_dict["default"] = default_resource_group

        for group in ConfiguresHandlers._findall_with_required(resources, "group"):
            group_id = group.get("id")
            fields_str = group.get("fields", None) or group.text or ""
            fields = [f for f in fields_str.split(",") if f]
            resource_groups[group_id] = fields

    resources_config_dict["groups"] = resource_groups
    config_dict["resources"] = resources_config_dict

    # Parse tool mappings
    config_dict["tools"] = []
    if (tools := root.find("tools")) is not None:
        for tool in tools.findall("tool"):
            # There can be multiple definitions with identical ids, but different params
            tool_mapping_conf = {}
            for key in ["handler", "destination", "id", "resources", "class"]:
                value = tool.get(key)
                if value:
                    if key == "destination":
                        key = "environment"
                    tool_mapping_conf[key] = value
            tool_mapping_conf["params"] = JobConfiguration.get_params(config, tool)
            config_dict["tools"].append(tool_mapping_conf)

    limits_config = []
    if (limits := root.find("limits")) is not None:
        for limit in JobConfiguration._findall_with_required(limits, "limit", ("type",)):
            limit_dict = {"value": limit.text}
            for key in ["type", "tag", "id", "window"]:
                value = limit.get(key)
                if value:
                    if key == "type" and value.startswith("destination_"):
                        value = f"environment_{value[len('destination_') :]}"
                    limit_dict[key] = value
            limits_config.append(limit_dict)

    config_dict["limits"] = limits_config
    return config_dict


@dataclass
class JobConfigurationLimits:
    registered_user_concurrent_jobs: int | None = None
    anonymous_user_concurrent_jobs: int | None = None
    walltime: str | None = None
    walltime_delta: datetime.timedelta | None = None
    total_walltime: dict[str, Any] = field(default_factory=dict)
    output_size: int | None = None
    destination_user_concurrent_jobs: dict[str, int] = field(default_factory=dict)
    destination_total_concurrent_jobs: dict[str, int] = field(default_factory=dict)


class DestinationTagRegistry:
    """Destination IDs by tag, registered per source.

    Each registration replaces everything the source registered before. Writers swap in a new mapping under a lock,
    so readers need none.
    """

    def __init__(self) -> None:
        self._tags: dict[str | None, dict[str, frozenset[str]]] = {}
        self._lock = threading.Lock()

    def register(self, source: str | None, tags: Mapping[str, Iterable[str]]) -> None:
        with self._lock:
            source_tags = dict(self._tags)
            if tags:
                source_tags[source] = {tag: frozenset(ids) for tag, ids in tags.items()}
            else:
                source_tags.pop(source, None)
            self._tags = source_tags

    def ids_for_tag(self, tag: str) -> set[str]:
        ids: set[str] = set()
        for source_tags in self._tags.values():
            ids.update(source_tags.get(tag, ()))
        return ids


class JobConfiguration(ConfiguresHandlers):
    """A parser and interface to advanced job management features.

    These features are configured in the job configuration, by default, ``job_conf.yml``
    """

    DEFAULT_BASE_HANDLER_POOLS = ("job-handlers",)

    DEFAULT_NWORKERS = 4

    DEFAULT_HANDLER_READY_WINDOW_SIZE = 100
    DEFAULT_UNASSIGNED_JOB_RECOVERY_MAX_AGE = 24 * 60 * 60

    JOB_RESOURCE_CONDITIONAL_XML = """<conditional name="__job_resource">
        <param name="__job_resource__select" type="select" label="Job Resource Parameters">
            <option value="no">Use default job resource parameters</option>
            <option value="yes">Specify job resource parameters</option>
        </param>
        <when value="no"/>
        <when value="yes"/>
    </conditional>"""

    def __init__(self, app: MinimalManagerApp) -> None:
        """Parse the job configuration XML."""
        super().__init__(app)
        self.runner_plugins: list[dict] = []
        self.dynamic_params: dict[str, Any] | None = None
        self.handler_runner_plugins: dict[str, str] = {}
        self.default_handler_id: str | None = None
        self.handler_ready_window_size: int | None = None
        # Seconds. Recovery of new jobs without a handler is disabled unless a minimum age is configured.
        self.handler_unassigned_job_recovery_min_age: int | None = None
        self.handler_unassigned_job_recovery_max_age: int = JobConfiguration.DEFAULT_UNASSIGNED_JOB_RECOVERY_MAX_AGE
        self.destinations: dict[str, list[JobDestination]] = {}
        self.destination_tags = DestinationTagRegistry()
        self.default_destination_id: str | None = None
        self.tools: dict[str, list[JobToolConfiguration]] = {}
        self.tool_classes: dict[str, list[JobToolConfiguration]] = {}
        self.resource_groups: dict[str, list[str]] = {}
        self.default_resource_group: str | None = None
        self.resource_parameters: dict[str, Any] = {}
        self.limits = JobConfigurationLimits()

        default_resubmits: list[ResubmitConfigDict] = []
        default_resubmit_condition = self.app.config.default_job_resubmission_condition
        if default_resubmit_condition:
            default_resubmits.append(
                dict(
                    environment=None,
                    condition=default_resubmit_condition,
                    handler=None,
                    delay=None,
                )
            )
        self.default_resubmits = default_resubmits

        self.__parse_resource_parameters()
        # Initialize the config
        try:
            if "job_config" in self.app.config.config_dict:
                job_config_dict = self.app.config.config_dict["job_config"]
                log.debug("Read job configuration inline from Galaxy config")
            else:
                job_config_file = self.app.config.job_config_file
                if not self.app.config.is_set("job_config_file") and not os.path.exists(job_config_file):
                    old_default_job_config_file = os.path.join(self.app.config.config_dir, "job_conf.xml")
                    if os.path.exists(old_default_job_config_file):
                        job_config_file = old_default_job_config_file
                        log.warning(
                            "Implicit loading of job_conf.xml has been deprecated and will be removed in a future"
                            f" release of Galaxy. Please convert to YAML at {self.app.config.job_config_file} or"
                            f" explicitly set `job_config_file` to {job_config_file} to remove this message"
                        )
                if not job_config_file:
                    raise OSError()
                if ".xml" in job_config_file:
                    tree = load(job_config_file)
                    job_config_dict = self.__parse_job_conf_xml(tree)
                else:
                    with open(job_config_file) as f:
                        job_config_dict = yaml.safe_load(f)
                log.debug(f"Read job configuration from file: {job_config_file}")

            # Load tasks if configured
            if self.app.config.use_tasked_jobs:
                job_config_dict["runners"]["tasks"] = dict(
                    id="tasks", load="tasks", workers=self.app.config.local_task_queue_workers, kwds={}
                )

            self._configure_from_dict(job_config_dict)

            log.debug("Done loading job configuration")

        except OSError:
            log.warning(
                'Job configuration "%s" does not exist, using default job configuration',
                self.app.config.job_config_file,
            )
            self.__set_default_job_conf()
        except Exception as e:
            raise config_exception(e, job_config_file)

    def _configure_from_dict(self, job_config_dict: dict[str, Any]) -> None:
        for runner_id, runner_info in job_config_dict["runners"].items():
            if "kwds" not in runner_info:
                # convert all 'extra' parameters into kwds, allows defining a runner
                # with a flat dictionary.
                kwds = {}
                for key, value in runner_info.items():
                    if key in ["id", "load", "workers"]:
                        continue
                    kwds[key] = value
                runner_info["kwds"] = kwds

            if not self.__is_enabled(runner_info.get("kwds")):
                continue
            runner_info["id"] = runner_id
            if runner_id == "dynamic":
                log.warning("Deprecated treatment of dynamic running configuration as an actual job runner.")
                self.dynamic_params = runner_info["kwds"]
                continue
            self.runner_plugins.append(runner_info)
        if "dynamic" in job_config_dict:
            self.dynamic_params = job_config_dict["dynamic"]

        # Parse handlers
        handling_config_dict = job_config_dict.get("handling", {})
        self._init_handler_assignment_methods(handling_config_dict)
        self._init_handlers(handling_config_dict)
        if not self.handler_assignment_methods_configured:
            self._set_default_handler_assignment_methods()
        else:
            self.app.application_stack.init_job_handling(self)
        log.info("Job handler assignment methods set to: %s", ", ".join(self.handler_assignment_methods))
        for tag, handlers in [(t, h) for t, h in self.handlers.items() if isinstance(h, list)]:
            log.info("Tag [%s] handlers: %s", tag, ", ".join(handlers))
        self.handler_ready_window_size = int(
            handling_config_dict.get("ready_window_size", JobConfiguration.DEFAULT_HANDLER_READY_WINDOW_SIZE)
        )
        if (min_age := handling_config_dict.get("unassigned_job_recovery_min_age")) is not None:
            self.handler_unassigned_job_recovery_min_age = int(min_age)
        self.handler_unassigned_job_recovery_max_age = int(
            handling_config_dict.get(
                "unassigned_job_recovery_max_age", JobConfiguration.DEFAULT_UNASSIGNED_JOB_RECOVERY_MAX_AGE
            )
        )

        # Parse environments
        job_metrics = self.app.job_metrics
        execution_dict = job_config_dict.get("execution", {})
        assert isinstance(execution_dict, dict)
        environments = execution_dict.get("environments", [])
        environments_list = list(
            ((e["id"], e) for e in environments) if isinstance(environments, list) else environments.items()
        )
        for _, environment_dict in environments_list:
            runner = environment_dict.get("runner")
            if runner == "dynamic_tpv":
                environment_dict["runner"] = "dynamic"
                environment_dict["type"] = "python"
                environment_dict["function"] = "map_tool_to_destination"
                environment_dict["rules_module"] = "tpv.rules"

        destination_tags: dict[str, set[str]] = {}
        for environment_id, environment_dict in environments_list:
            metrics = environment_dict.get("metrics")
            if metrics is None:
                metrics = {"src": "default"}
            if isinstance(metrics, list):
                job_metrics.set_destination_conf_dicts(environment_id, metrics)
            else:
                metrics_src = metrics.get("src") or "default"
                if metrics_src != "default":
                    # customized metrics for this environment.
                    if metrics_src == "disabled":
                        job_metrics.set_destination_instrumenter(environment_id, None)
                    elif metrics_src == "xml_element":
                        metrics_element = metrics.get("xml_element")
                        job_metrics.set_destination_conf_element(environment_id, metrics_element)
                    elif metrics_src == "path":
                        metrics_conf_path = self.app.config.resolve_path(metrics.get("path"))
                        job_metrics.set_destination_conf_file(environment_id, metrics_conf_path)

            xml_env = environment_dict.pop("_scoped_env", None)
            job_env_configured = environment_dict.pop("_job_env_configured", False) or bool(
                environment_dict.get("job_env")
            )
            params = environment_dict.get("params")
            if params is None:
                # Treat the excess keys in the environment as the destination parameters
                # allowing a flat configuration of these things.
                params = {}
                for key, value in environment_dict.items():
                    if key in ["id", "tags", "runner", "shell", "env", "job_env", "tool_env", "resubmit"]:
                        continue
                    params[key] = value
                environment_dict["params"] = params

            env_entries: list[DestinationEnvironmentEntry] = xml_env or []
            for key, entries in environment_dict.items():
                scope: EnvironmentScope
                if key == "env":
                    scope = "job"
                elif key == "job_env":
                    scope = "job"
                elif key == "tool_env":
                    scope = "tool"
                else:
                    continue
                env_entries.extend(normalize_environment_entry(entry, scope) for entry in entries)
            job_destination = JobDestination(
                id=environment_id,
                tags=environment_dict.get("tags"),
                runner=environment_dict.get("runner"),
                shell=environment_dict.get("shell"),
                resubmit=environment_dict.get("resubmit", []),
                params=params,
                env=env_entries,
                job_env_configured=job_env_configured,
            )
            if not self.__is_enabled(job_destination.params):
                continue

            if not job_destination.resubmit:
                job_destination.resubmit = self.default_resubmits

            self.destinations[environment_id] = [job_destination]
            if job_destination.tags is not None:
                for tag in job_destination.tags:
                    if tag not in self.destinations:
                        self.destinations[tag] = []
                    self.destinations[tag].append(job_destination)
                    destination_tags.setdefault(tag, set()).add(environment_id)
        self.destination_tags.register(None, destination_tags)

        # Determine the default destination
        self.default_destination_id = self._ensure_default_set(
            execution_dict.get("default"), list(self.destinations.keys()), auto=True
        )

        # Read in resources
        resources = job_config_dict.get("resources", {})
        self.default_resource_group = resources.get("default", None)
        for group_id, fields in resources.get("groups", {}).items():
            self.resource_groups[group_id] = fields

        tools = job_config_dict.get("tools", [])
        for tool in tools:
            raw_tool_id = tool.get("id")
            tool_class = tool.get("class")
            if raw_tool_id is not None:
                assert tool_class is None
                tool_id = raw_tool_id.lower().rstrip("/")
                if tool_id not in self.tools:
                    self.tools[tool_id] = []
            else:
                assert tool_class in VALID_TOOL_CLASSES, tool_class
                if tool_class not in self.tool_classes:
                    self.tool_classes[tool_class] = []

            params = tool.get("params")
            if params is None:
                params = {}
                for key, value in tool.items():
                    if key in ["environment", "handler", "id", "resources"]:
                        continue
                    params[key] = value
                tool["params"] = params
            if "environment" in tool:
                tool["destination"] = tool.pop("environment")

            jtc = JobToolConfiguration(**dict(tool.items()))
            if raw_tool_id:
                self.tools[tool_id].append(jtc)
            else:
                self.tool_classes[tool_class].append(jtc)

        types: dict[str, Callable] = dict(
            registered_user_concurrent_jobs=int,
            anonymous_user_concurrent_jobs=int,
            walltime=str,
            total_walltime=str,
            output_size=util.size_to_bytes,
        )

        # Parse job limits
        for limit_dict in job_config_dict.get("limits", []):
            limit_type = limit_dict.get("type")
            if limit_type.startswith("environment_"):
                limit_type = f"destination_{limit_type[len('environment_') :]}"

            limit_value = limit_dict.get("value")
            # concurrent_jobs renamed to destination_user_concurrent_jobs in job_conf.xml
            if limit_type in (
                "destination_user_concurrent_jobs",
                "concurrent_jobs",
                "destination_total_concurrent_jobs",
            ):
                id = limit_dict.get("tag", None) or limit_dict.get("id")
                if limit_type == "destination_total_concurrent_jobs":
                    self.limits.destination_total_concurrent_jobs[id] = int(limit_value)
                else:
                    self.limits.destination_user_concurrent_jobs[id] = int(limit_value)
            elif limit_type == "total_walltime":
                self.limits.total_walltime["window"] = int(limit_dict.get("window")) or 30
                self.limits.total_walltime["raw"] = types.get(limit_type, str)(limit_value)
            elif limit_value:
                self.limits.__dict__[limit_type] = types.get(limit_type, str)(limit_value)

        if self.limits.walltime is not None:
            h, m, s = (int(v) for v in self.limits.walltime.split(":"))
            self.limits.walltime_delta = datetime.timedelta(0, s, 0, 0, m, h)

        if "raw" in self.limits.total_walltime:
            h, m, s = (int(v) for v in self.limits.total_walltime["raw"].split(":"))
            self.limits.total_walltime["delta"] = datetime.timedelta(0, s, 0, 0, m, h)

    def __parse_job_conf_xml(self, tree: "ElementTree") -> dict[str, Any]:
        """Loads the new-style job configuration from options in the job config file (by default, job_conf.xml).

        :param tree: Object representing the root ``<job_conf>`` object in the job config file.
        :type tree: ``lxml.etree._Element``
        """
        root = tree.getroot()
        log.debug(f"Loading job configuration from {self.app.config.job_config_file}")

        job_config_dict = job_config_xml_to_dict(self.app.config, root)
        return job_config_dict

    def _parse_handler(self, handler_id, process_dict):
        for plugin_id in process_dict.get("plugins") or []:
            if handler_id not in self.handler_runner_plugins:
                self.handler_runner_plugins[handler_id] = []
            self.handler_runner_plugins[handler_id].append(plugin_id)

    def __set_default_job_conf(self):
        # Run jobs locally
        self.runner_plugins = [dict(id="local", load="local", workers=DEFAULT_LOCAL_WORKERS)]
        # Load tasks if configured
        if self.app.config.use_tasked_jobs:
            self.runner_plugins.append(dict(id="tasks", load="tasks", workers=DEFAULT_LOCAL_WORKERS))
        # Set the handlers
        self._init_handler_assignment_methods()
        if not self.handler_assignment_methods_configured:
            self._set_default_handler_assignment_methods()
        else:
            self.app.application_stack.init_job_handling(self)
        self.handler_ready_window_size = JobConfiguration.DEFAULT_HANDLER_READY_WINDOW_SIZE
        # Set the destination
        self.default_destination_id = "local"
        self.destinations["local"] = [JobDestination(id="local", runner="local")]
        log.debug("Done loading job configuration")

    def get_tool_resource_xml(self, tool_ids, tool_type):
        """Given a tool's IDs, return XML elements describing parameters to
        insert into job resources.

        :tool ids: The tool's IDs in lookup order (see ``Tool.all_ids``), as
            accepted by :meth:`get_job_tool_configurations`. The resource group
            of the first ID whose tool definition sets one is used.
        :tool type: A tool type (a string)

        :returns: List of parameter elements.
        """
        tool_ids = util.listify(tool_ids)
        if tool_ids and tool_type in ("default", "manage_data"):
            resource_group = None
            for tool_id in tool_ids:
                if tool_id in self.tools:
                    resource_group = self.tools[tool_id][0].get_resource_group()
                    if resource_group:
                        break
            resource_group = resource_group or self.default_resource_group
            if resource_group and resource_group in self.resource_groups:
                fields_names = self.resource_groups[resource_group]
                fields = []
                for field_name in fields_names:
                    if field_name not in self.resource_parameters:
                        raise KeyError(
                            f"Failed to find field for resource {field_name} in resource parameters {self.resource_parameters}"
                        )
                    fields.append(parse_xml_string(self.resource_parameters[field_name]))

                if fields:
                    conditional_element = parse_xml_string(self.JOB_RESOURCE_CONDITIONAL_XML)
                    when_yes_elem = conditional_element.findall("when")[1]
                    for parameter in fields:
                        when_yes_elem.append(parameter)
                    return conditional_element

    def __parse_resource_parameters(self):
        self.resource_parameters = util.parse_resource_parameters(self.app.config.job_resource_params_file)

    @staticmethod
    def get_params(config, parent):
        rval = {}
        for param in parent.findall("param"):
            key = param.get("id")
            if key in ["container", "container_override"]:
                containers = map(requirements.container_from_element, param.findall("container"))
                param_value = [c.to_dict() for c in containers]
            else:
                param_value = param.text

            if "from_environ" in param.attrib:
                environ_var = param.attrib["from_environ"]
                param_value = os.environ.get(environ_var, param_value)
            elif "from_config" in param.attrib:
                config_val = param.attrib["from_config"]
                param_value = config.config_dict.get(config_val, param_value)

            rval[key] = param_value
        return rval

    def __get_params(self, parent):
        """Parses any child <param> tags in to a dictionary suitable for persistence.

        :param parent: Parent element in which to find child <param> tags.
        :type parent: ``lxml.etree._Element``

        :returns: dict
        """
        return JobConfiguration.get_params(self.app.config, parent)

    @staticmethod
    def get_envs(parent: "Element") -> list[DestinationEnvironmentEntry]:
        """Parse XML environment setup elements directly into an ordered scoped list.

        ``env`` is the legacy alias for ``job_env``. Both produce job-scoped
        entries; ``tool_env`` produces tool-scoped name/value assignments.
        These entries remain separate from persisted runner parameters.
        """
        entries: list[DestinationEnvironmentEntry] = []
        for element in parent:
            if element.tag not in ("env", "job_env", "tool_env"):
                continue
            statement: EnvironmentStatement = {
                "name": element.get("id"),
                "value": element.text or "",
                "raw": util.asbool(element.get("raw", "false")),
            }
            if "file" in element.attrib:
                statement["file"] = element.get("file")
            if "exec" in element.attrib:
                statement["execute"] = element.get("exec")
            scope: EnvironmentScope = "tool" if element.tag == "tool_env" else "job"
            entries.append(normalize_environment_entry(statement, scope))
        return entries

    @staticmethod
    def get_resubmits(parent: "Element") -> list[ResubmitConfigDict]:
        """Parses any child <resubmit> tags in to a dictionary suitable for persistence.

        :param parent: Parent element in which to find child <resubmit> tags.
        :type parent: ``lxml.etree._Element``

        :returns: dict
        """
        rval: list[ResubmitConfigDict] = []
        for resubmit in parent.findall("resubmit"):
            rval.append(
                dict(
                    condition=resubmit.get("condition"),
                    environment=resubmit.get("destination"),
                    handler=resubmit.get("handler"),
                    delay=resubmit.get("delay"),
                )
            )
        return rval

    def __is_enabled(self, params):
        """Check for an enabled parameter - pop it out - and return as boolean."""
        enabled = True
        if "enabled" in (params or {}):
            raw_enabled = params.pop("enabled")
            enabled = util.asbool(raw_enabled)

        return enabled

    @property
    def default_job_tool_configuration(self):
        """
        The default JobToolConfiguration, used if a tool does not have an
        explicit defintion in the configuration.  It consists of a reference to
        the default handler and default destination.

        :returns: JobToolConfiguration -- a representation of a <tool> element that uses the default handler and destination
        """
        return JobToolConfiguration(
            id="_default_", handler=self.default_handler_id, destination=self.default_destination_id
        )

    # Called upon instantiation of a Tool object
    def get_job_tool_configurations(self, ids: str | list[str], tool_classes: list[str]) -> list[JobToolConfiguration]:
        """
        Get all configured JobToolConfigurations for a tool ID, or, if given
        a list of IDs, the JobToolConfigurations for the first id in ``ids``
        matching a tool definition.

        .. note:: You should not mix tool shed tool IDs, versionless tool shed
             IDs, and tool config tool IDs that refer to the same tool.

        :param ids: Tool ID or IDs to fetch the JobToolConfiguration of.
        :type ids: list or str.
        :returns: list -- JobToolConfiguration Bunches representing <tool> elements matching the specified ID(s).

        Example tool ID strings include:

        * Full tool shed id: ``toolshed.example.org/repos/nate/filter_tool_repo/filter_tool/1.0.0``
        * Tool shed id less version: ``toolshed.example.org/repos/nate/filter_tool_repo/filter_tool``
        * Tool config tool id: ``filter_tool``
        """
        rval: list[JobToolConfiguration] = []
        match_found = False
        # listify if ids is a single (string) id
        ids = util.listify(ids)
        for id in ids:
            if id in self.tools:
                # If a tool has definitions that include job params but not a
                # definition for jobs without params, include the default
                # config
                for job_tool_configuration in self.tools[id]:
                    if not job_tool_configuration.params:
                        break
                rval.extend(self.tools[id])
                match_found = True

        if not match_found:
            for tool_class in tool_classes:
                if tool_class in self.tool_classes:
                    rval.extend(self.tool_classes[tool_class])
                    match_found = True
                    break
        if not match_found:
            rval.append(self.default_job_tool_configuration)
        return rval

    def get_destination(self, id_or_tag: str | None) -> JobDestination:
        """Given a destination ID or tag, return the JobDestination matching the provided ID or tag

        :param id_or_tag: A destination ID or tag.
        :type id_or_tag: str

        :returns: JobDestination -- A valid destination

        Destinations are deepcopied as they are expected to be passed in to job
        runners, which will modify them for persisting params set at runtime.
        """
        if id_or_tag is None:
            assert self.default_destination_id is not None
            id_or_tag = self.default_destination_id
        return copy.deepcopy(self._get_single_item(self.destinations[id_or_tag]))

    def get_destinations(self, id_or_tag) -> Iterable[JobDestination]:
        """Given a destination ID or tag, return all JobDestinations matching the provided ID or tag

        :param id_or_tag: A destination ID or tag.
        :type id_or_tag: str

        :returns: list or tuple of JobDestinations

        Destinations are not deepcopied, so they should not be passed to
        anything which might modify them.
        """
        return self.destinations.get(id_or_tag, [])

    def set_dynamic_destination_tags(self, source: str, tags: Mapping[str, Iterable[str]]) -> None:
        """Register the IDs of destinations carrying each tag, for destinations created at runtime.

        Destinations returned by dynamic rules (e.g. TPV) are not in the job configuration, so tag-based concurrency
        limits only count jobs in them once their tags are registered here. Each call replaces everything previously
        registered by ``source``; an empty mapping removes it. Tags of destinations in the job configuration are held
        under the source ``None``, which only parsing the job configuration sets.

        :param source: Name identifying the caller, e.g. the ID of the dynamic destination that created them.
        :param tags: Destination IDs keyed by tag.
        """
        self.destination_tags.register(source, tags)

    def get_destination_ids_for_tag(self, tag: str) -> set[str]:
        """Return the IDs of all destinations carrying ``tag``, from both the job configuration and
        set_dynamic_destination_tags().
        """
        return self.destination_tags.ids_for_tag(tag)

    def destination_params_to_persist(self, job_destination: JobDestination) -> dict[str, Any]:
        """Return the params to store on a job sent to ``job_destination``.

        When a job is recovered, the resubmit rules of its destination are read back from
        this config. A destination missing from it, such as one made by a dynamic rule, has
        its resubmit rules stored with the params instead. Destinations without an id are
        left out: their jobs are recovered without reading the stored params back.
        """
        if job_destination.resubmit and job_destination.id is not None and job_destination.id not in self.destinations:
            return {**job_destination.params, PERSISTED_RESUBMIT_KEY: job_destination.resubmit}
        return job_destination.params

    def get_job_runner_plugins(self, handler_id: str):
        """Load all configured job runner plugins

        :returns: list of job runner plugins
        """
        rval: dict[str, BaseJobRunner] = {}
        if handler_id in self.handler_runner_plugins:
            plugins_to_load = [rp for rp in self.runner_plugins if rp["id"] in self.handler_runner_plugins[handler_id]]
            log.info(
                "Handler '%s' will load specified runner plugins: %s",
                handler_id,
                ", ".join(rp["id"] for rp in plugins_to_load),
            )
        else:
            plugins_to_load = self.runner_plugins
            log.info("Handler '%s' will load all configured runner plugins", handler_id)
        for runner in plugins_to_load:
            class_names = []
            module = None
            id = runner["id"]
            load = runner["load"]
            if ":" in load:
                # Name to load was specified as '<module>:<class>'
                module_name, class_name = load.rsplit(":", 1)
                class_names = [class_name]
                module = __import__(module_name)
            else:
                # Name to load was specified as '<module>'
                if "." not in load:
                    # For legacy reasons, try from galaxy.jobs.runners first if there's no '.' in the name
                    module_name = f"galaxy.jobs.runners.{load}"
                    try:
                        module = __import__(module_name)
                    except ImportError:
                        # No such module, we'll retry without prepending galaxy.jobs.runners.
                        # All other exceptions (e.g. something wrong with the module code) will raise
                        pass
                if module is None:
                    # If the name included a '.' or loading from the static runners path failed, try the original name
                    module = __import__(load)
                    module_name = load
            for comp in module_name.split(".")[1:]:
                module = getattr(module, comp)
            assert module  # make mypy happy
            if not class_names:
                # If there's not a ':', we check <module>.__all__ for class names
                try:
                    assert module.__all__
                    class_names = module.__all__
                except AssertionError:
                    log.error(f'Runner "{load}" does not contain a list of exported classes in __all__')
                    continue
            for class_name in class_names:
                runner_class = getattr(module, class_name)
                try:
                    assert issubclass(runner_class, BaseJobRunner)
                except TypeError:
                    log.warning(f"A non-class name was found in __all__, ignoring: {id}")
                    continue
                except AssertionError:
                    log.warning(
                        f"Job runner classes must be subclassed from BaseJobRunner, {id} has bases: {runner_class.__bases__}"
                    )
                    continue
                try:
                    rval[id] = runner_class(
                        self.app, runner.get("workers", JobConfiguration.DEFAULT_NWORKERS), **runner.get("kwds", {})
                    )
                except TypeError:
                    log.exception(
                        "Job runner '%s:%s' has not been converted to a new-style runner or encountered TypeError on load",
                        module_name,
                        class_name,
                    )
                    rval[id] = runner_class(self.app)
                self._warn_on_container_native_job_env(id, runner_class)
                log.debug(f"Loaded job runner '{module_name}:{class_name}' as '{id}'")
        return rval

    def _warn_on_container_native_job_env(self, runner_id: str, runner_class: type["BaseJobRunner"]) -> None:
        if not runner_class.runs_job_script_in_container:
            return
        destinations = {destination for entries in self.destinations.values() for destination in entries}
        for destination in destinations:
            if destination.runner == runner_id and destination.job_env_configured:
                log.warning(
                    "Destination %s uses job_env with a container-native runner; these variables also reach the tool container",
                    destination.id,
                )

    def is_id(self, collection):
        """Given a collection of handlers or destinations, indicate whether the collection represents a real ID

        :param collection: A representation of a destination or handler
        :type collection: tuple or list

        :returns: bool
        """
        return isinstance(collection, tuple)

    def is_tag(self, collection):
        """Given a collection of handlers or destinations, indicate whether the collection represents a tag

        :param collection: A representation of a destination or handler
        :type collection: tuple or list

        :returns: bool
        """
        return isinstance(collection, list)

    def convert_legacy_destinations(self, job_runners):
        """Converts legacy (from a URL) destinations to contain the appropriate runner params defined in the URL.

        :param job_runners: All loaded job runner plugins.
        :type job_runners: list of job runner plugins
        """
        for id, destination in [
            (id, destinations[0]) for id, destinations in self.destinations.items() if self.is_id(destinations)
        ]:
            # Only need to deal with real destinations, not members of tags
            if destination.legacy and not destination.converted:
                if destination.runner in job_runners:
                    destination.params = job_runners[destination.runner].url_to_destination(destination.url).params
                    destination.converted = True
                    if destination.params:
                        log.debug(f"Legacy destination with id '{id}', url '{destination.url}' converted, got params:")
                        for k, v in destination.params.items():
                            log.debug(f"    {k}: {v}")
                    else:
                        log.debug(f"Legacy destination with id '{id}', url '{destination.url}' converted, got params:")
                else:
                    log.warning(
                        f"Legacy destination with id '{id}' could not be converted: Unknown runner plugin: {destination.runner}"
                    )


class HasResourceParameters:
    tool: Optional["Tool"]

    def get_resource_parameters(self, job=None):
        # Find the dymically inserted resource parameters and give them
        # to rule.

        if job is None:
            job = self.get_job()

        assert self.tool
        param_values = self.tool.get_param_values(job, ignore_errors=True)
        resource_params = {}
        try:
            resource_params_raw = param_values["__job_resource"]
            if resource_params_raw["__job_resource__select"].lower() in ["1", "yes", "true"]:
                for key, value in resource_params_raw.items():
                    resource_params[key] = value
        except KeyError:
            pass

        return resource_params


class MinimalJobWrapper(HasResourceParameters):
    """
    Wraps a 'model.Job' with convenience methods for running processes and
    state management.
    """

    is_task = False

    def __init__(
        self,
        job: Job,
        app: MinimalManagerApp,
        use_persisted_destination: bool = False,
        tool: Optional["Tool"] = None,
    ) -> None:
        self.job_id = job.id
        self.session_id = job.session_id
        self.user_id = job.user_id
        self.app = app
        self.tool = tool
        self.sa_session = self.app.model.context
        self.extra_filenames: list[str] = []
        self.environment_variables: list[dict[str, str]] = []
        self.interactivetools: list[dict[str, Any]] = []
        self.command_line: str | None = None
        self.version_command_line = None
        self._dependency_shell_commands = None
        # Tool versioning variables
        self.version_string = ""
        self.__galaxy_lib_dir = None
        # If the job has an object_store_id ensure working directory is setup, otherwise
        # wait for that to be assigned before configuring it. Either way the working
        # directory does not to be configured on this object before prepare() is called.
        if job.object_store_id:
            self._setup_working_directory(job=job)
        # the path rewriter needs destination params, so it cannot be set up until after the destination has been
        # resolved
        self._job_io: JobIO | None = None
        self.tool_provided_job_metadata = None
        self.params = None  # unused
        self.runner_command_line = None

        # Wrapper holding the info required to restore and clean up from files used for setting metadata externally
        self.__external_output_metadata = None
        self.__has_tasks = bool(job.tasks)

        self.__commands_in_new_shell = True
        self.__user_system_pwent = None
        self.__galaxy_system_pwent = None
        self.__working_directory = None
        if use_persisted_destination:
            self.set_cached_job_destination(JobDestination(from_job=job))

    @property
    def external_output_metadata(self):
        if self.__external_output_metadata is None:
            self.__external_output_metadata = get_metadata_compute_strategy(
                self.app.config,
                self.job_id,
                metadata_strategy_override=self.metadata_strategy,
                tool_id=self.tool.id,
                tool_type=self.tool.tool_type,
            )
        return self.__external_output_metadata

    @property
    def metadata_strategy(self):
        try:
            metadata_strategy_override = self.get_destination_configuration("metadata_strategy", None)
        except JobMappingException:
            metadata_strategy_override = None
        if self.__has_tasks:
            metadata_strategy_override = "directory"
        return metadata_strategy_override

    @property
    def remote_command_line(self):
        if self.get_destination_configuration("tool_evaluation_strategy") != "remote":
            return False
        # Interactive tools register their entry points while the command is built, the
        # metadata tool is Galaxy's own job, and task splitting builds a command per task.
        if self.tool is None or self.tool.tool_type in ("interactive", "set_metadata") or self.__has_tasks:
            return False
        # It wouldn't be hard to support history export, but we want to do this in task queue workers anyway ...
        stmt = select(model.JobExportHistoryArchive).filter_by(job=self.get_job()).limit(1)
        return not self.sa_session.scalars(stmt).first()

    def tool_directory(self):
        tool_dir = self.tool and self.tool.tool_dir
        if tool_dir is not None:
            tool_dir = os.path.abspath(tool_dir)
        return tool_dir

    def _refresh_oidc_tokens_for_job(self, trans: WorkRequestContext) -> None:
        authnz_manager = getattr(self.app, "authnz_manager", None)
        if authnz_manager and trans.user:
            authnz_manager.refresh_expiring_oidc_tokens(trans, trans.user)

    def _referenced_file_source_uris(self, job: Job) -> set[str] | None:
        """Return required URIs, or ``None`` when action discovery is incomplete."""
        uris: set[str] = set()
        if self.tool is not None:
            tool_action = self.tool.tool_action
            if not tool_action.has_complete_file_source_uri_discovery():
                return None
            param_dict = self.get_param_dict(job)
            uris.update(collect_directory_uris(self.tool.inputs, param_dict))
            uris.update(tool_action.iter_referenced_file_source_uris(param_dict))
        for input_association in job.input_datasets + job.input_library_datasets:
            dataset = input_association.dataset
            if dataset is not None and dataset.has_deferred_data and dataset.dataset is not None:
                uris.update(dataset.dataset.source_uris)
        return uris

    def _check_can_add_to_library_folders(self, job: model.Job, import_model_store: store.ModelImportStore) -> None:
        # The import adds datasets to existing library folders by id, check the job's user may add to them.
        work_request = WorkRequestContext(self.app, user=job.user, galaxy_session=job.galaxy_session)
        for library_attrs in import_model_store.library_properties():
            if library_attrs["model_class"] == "LibraryFolder" and library_attrs.get("id"):
                self.app.library_folder_manager.get_for_adding(work_request, library_attrs["id"])

    def _set_new_library_item_permissions(
        self,
        work_request: WorkRequestContext,
        folder: model.LibraryFolder,
        item: model.LibraryFolder | model.LibraryDataset,
    ) -> None:
        # The import creates library items without permissions. Give them the permissions of their folder and the
        # user's default dataset permissions, as JobContext does for items a job adds to a library in the web session.
        security_agent = self.app.security_agent
        security_agent.copy_library_permissions(work_request, folder, item)
        if isinstance(item, model.LibraryFolder):
            for sub_folder in item.folders:
                self._set_new_library_item_permissions(work_request, item, sub_folder)
            for library_dataset in item.datasets:
                self._set_new_library_item_permissions(work_request, item, library_dataset)
        else:
            ldda = item.library_dataset_dataset_association
            security_agent.copy_library_permissions(work_request, item, ldda)
            security_agent.set_all_dataset_permissions(
                ldda.dataset, security_agent.user_get_default_permissions(work_request.user), new=True
            )

    @property
    def job_io(self) -> JobIO:
        if self._job_io is None:
            job = self.get_job()
            work_request = WorkRequestContext(self.app, user=job.user, galaxy_session=job.galaxy_session)
            user_context = ProvidesFileSourcesUserContext(work_request)
            self._refresh_oidc_tokens_for_job(work_request)
            referenced_uris = self._referenced_file_source_uris(job)
            tool_source = self.tool.tool_source.to_string() if self.tool else None
            tool_dir = self.tool.tool_dir if self.tool else None
            self._job_io = JobIO(
                sa_session=self.sa_session,
                job=job,
                working_directory=self.working_directory,
                outputs_directory=self.outputs_directory,
                outputs_to_working_directory=self.outputs_to_working_directory,
                galaxy_url=self.galaxy_url,
                version_path=self.get_version_string_path(),
                tool_directory=self.tool_directory(),
                home_directory=self.home_directory(),
                tmp_directory=self.tmp_directory(),
                tool_data_path=self.app.config.tool_data_path,
                galaxy_data_manager_data_path=self.app.config.galaxy_data_manager_data_path,
                new_file_path=self.app.config.new_file_path,
                builds_file_path=self.app.config.builds_file_path,
                len_file_path=self.app.config.len_file_path,
                file_sources_dict=self.app.file_sources.to_dict(
                    for_serialization=True,
                    user_context=user_context,
                    referenced_uris=referenced_uris,
                ),
                user_context=user_context,
                check_job_script_integrity=self.app.config.check_job_script_integrity,
                check_job_script_integrity_count=self.app.config.check_job_script_integrity_count,
                check_job_script_integrity_sleep=self.app.config.check_job_script_integrity_sleep,
                tool_source=tool_source,
                tool_source_class=type(self.tool.tool_source).__name__ if self.tool else None,
                tool_dir=tool_dir,
                is_task=self.is_task,
            )
        return self._job_io

    @property
    def protection_plan_path(self) -> str | None:
        """Where the compute host finds the protection plan, for jobs decrypting protected inputs."""
        return self._job_io.protection_plan_path if self._job_io else None

    @property
    def outputs_directory(self):
        """Default location of ``outputs_to_working_directory``."""
        return None if self.created_with_galaxy_version < Version("20.01") else "outputs"

    @property
    def outputs_to_working_directory(self):
        return util.asbool(self.get_destination_configuration("outputs_to_working_directory", False))

    @property
    def created_with_galaxy_version(self):
        galaxy_version = self.get_job().galaxy_version or "19.05"
        return Version(galaxy_version)

    @property
    def dependency_shell_commands(self):
        """Shell fragment to inject dependencies."""
        if self._dependency_shell_commands is None:
            self._dependency_shell_commands = self.tool.build_dependency_shell_commands(
                job_directory=self.working_directory
            )
        return self._dependency_shell_commands

    @property
    def protection(self) -> JobProtectionPolicy:
        """How the job keeps the data it decrypts safe, see :class:`JobProtectionPolicy`."""
        return self.app.dataset_protection.job_policy(self.get_job())

    @property
    def cleanup_job(self):
        """Remove the job after it is complete, should return "always", "onsuccess", or "never"."""
        if not self.protection.keeps_job_directory:
            return "always"
        return self.get_destination_configuration("cleanup_job", DEFAULT_CLEANUP_JOB)

    @property
    def requires_containerization(self):
        # User-defined tools run arbitrary commands, don't run them on the host.
        if (
            self.tool
            and self.tool.tool_type == "user_defined"
            and self.app.config.require_container_for_user_defined_tools
        ):
            return True
        return util.asbool(self.get_destination_configuration("require_container", "False"))

    @property
    def use_metadata_binary(self):
        return util.asbool(self.get_destination_configuration("use_metadata_binary", "False"))

    def can_split(self):
        # Should the job handler split this job up?
        return self.app.config.use_tasked_jobs and self.tool.parallelism

    @property
    def is_cwl_job(self):
        return self.tool.tool_type == "cwl"

    def get_job_runner_url(self):
        log.warning(f"({self.job_id}) Job runner URLs are deprecated, use destinations instead.")
        return self.job_destination.url

    def get_parallelism(self):
        return self.tool.parallelism

    @property
    def shell(self):
        return self.job_destination.shell or getattr(self.app.config, "default_job_shell", DEFAULT_JOB_SHELL)

    def disable_commands_in_new_shell(self):
        """Provide an extension point to disable this isolation,
        Pulsar builds its own job script so this is not needed for
        remote jobs."""
        self.__commands_in_new_shell = False

    @property
    def strict_shell(self):
        return self.tool.strict_shell

    @property
    def commands_in_new_shell(self):
        return self.__commands_in_new_shell

    @property
    def galaxy_lib_dir(self):
        if self.__galaxy_lib_dir is None and running_from_source:
            self.__galaxy_lib_dir = os.path.abspath("lib")  # cwd = galaxy root
        return self.__galaxy_lib_dir

    @property
    def galaxy_virtual_env(self):
        if virtual_env := os.environ.get("VIRTUAL_ENV"):
            return virtual_env
        if sys.prefix != sys.base_prefix:
            return sys.prefix
        return None

    # legacy naming
    get_job_runner = get_job_runner_url

    @property
    def job_destination(self) -> JobDestination:
        """Subclassses can return a configured job destination."""
        return JobDestination()

    @property
    def galaxy_url(self):
        return self.get_destination_configuration("galaxy_infrastructure_url")

    def get_job(self) -> Job:
        job = self.sa_session.get(Job, self.job_id)
        assert job
        return job

    def _charge_outputs(self, datasets: list[model.Dataset]) -> None:
        """
        Increase the disk usage of every user with an HDA of the outputs: the owner of the job's history, who is
        the user who logged in for a job run before logging in, and the owners of copies made while the job ran.
        """
        sizes = {dataset: int(dataset.total_size or 0) for dataset in datasets if not dataset.purged}
        holders = model.dataset_holders(self.sa_session, [dataset for dataset, size in sizes.items() if size])
        sizes_by_user_id: dict[int, dict[model.Dataset, int]] = defaultdict(dict)
        for dataset, user_ids in holders.items():
            for user_id in user_ids:
                sizes_by_user_id[user_id][dataset] = sizes[dataset]
        # Lock the users' rows in the order of their ids, so jobs charging the same users can't deadlock
        for user_id in sorted(sizes_by_user_id):
            user = self.sa_session.get(model.User, user_id)
            assert user
            user.adjust_disk_usage_for_datasets(sizes_by_user_id[user_id])
            self.sa_session.flush([user])

    def get_id_tag(self):
        # For compatibility with drmaa, which uses job_id right now, and TaskWrapper
        return self.get_job().get_id_tag()

    def get_param_dict(self, _job=None):
        """
        Restore the dictionary of parameters from the database.
        """
        job = _job or self.get_job()
        param_dict = {p.name: p.value for p in job.parameters}
        param_dict = self.tool.params_from_strings(param_dict)
        return param_dict

    @property
    def validate_outputs(self):
        job = self.get_job()
        for p in job.parameters:
            if p.name == "__validate_outputs__":
                log.info(f"validate... {p.value}")
                return loads(p.value)
        return False

    def get_version_string_path(self):
        return os.path.abspath(os.path.join(self.working_directory, "outputs", COMMAND_VERSION_FILENAME))

    def __prepare_upload_paramfile(self, job):
        """Copy the upload paramfile into the configs directory and use the stable path."""
        new = os.path.join(ensure_configs_directory(self.working_directory), "upload_params.json")
        paramfile_parameter = next(iter(param for param in job.parameters if param.name == "paramfile"))
        if (param_file_path := json.loads(paramfile_parameter.value)) != new:
            try:
                shutil.copy2(param_file_path, new)
            except OSError as exc:
                # It won't exist at the old path if setup was interrupted and tried again later
                if exc.errno != errno.ENOENT or not os.path.exists(new):
                    raise
            paramfile_parameter.value = json.dumps(new)

    def prepare(
        self,
        compute_environment=None,
        protection_destination: Callable[[], ProtectionDestination] | None = None,
    ):
        """
        Prepare the job to run by creating the working directory and the
        config files.

        ``protection_destination`` describes what the job's runner provides for protected jobs, it is only
        called for jobs decrypting protected inputs.
        """
        prepare_timer = util.ExecutionTimer()

        if not os.path.exists(self.working_directory):
            os.mkdir(self.working_directory)

        job = self._load_job()
        if (dynamic_tool := job.dynamic_tool) is not None and not dynamic_tool.public:
            # The owner's execution role is checked when the job is created and again
            # here, so revoking it also fails jobs that are already queued.
            self.app.dynamic_tool_manager.ensure_can_use_unprivileged_tool(job.user)
        assert self.tool
        if self.tool.tool_type == "user_defined":
            # Check the containers the tool declares, not the resolved container: container
            # resolvers may map an allowed image to e.g. a cached Singularity image path.
            allowlist = self.app.dynamic_tool_manager.container_allowlist
            for container_description in self.tool.containers:
                if rejection := allowlist.rejection(container_description.identifier):
                    raise InsufficientPermissionsException(rejection)

        def get_special():
            stmt = select(model.JobExportHistoryArchive).filter_by(job=job).limit(1)
            if jeha := self.sa_session.scalars(stmt).first():
                return jeha.fda
            stmt = select(model.GenomeIndexToolData).filter_by(job=job).limit(1)
            return self.sa_session.scalars(stmt).first()

        # TODO: The upload tool actions that create the paramfile can probably be turned in to a configfile to remove this special casing
        # A user defined tool picks its own id, so the id alone does not make it the upload tool.
        if job.tool_id == "upload1" and dynamic_tool is None:
            self.__prepare_upload_paramfile(job)

        tool_evaluator = self._get_tool_evaluator(job)
        compute_environment = compute_environment or self.default_compute_environment(job)
        if protection_plan := self._authorize_protected_job(job, compute_environment, protection_destination):
            compute_environment = ProtectedInputsComputeEnvironment(compute_environment, protection_plan)
        tool_evaluator.set_compute_environment(compute_environment, get_special=get_special)
        (
            self.command_line,
            self.version_command_line,
            self.extra_filenames,
            self.environment_variables,
            self.interactivetools,
        ) = tool_evaluator.build()
        if protection_plan:
            self.extra_filenames.extend(self._write_protection_plan(protection_plan))
        if (
            tool_evaluator.use_cached_job
            and job.user
            and job.tool_id
            and not tool_evaluator.consumes_names
            and self.protection.may_use_cached_job
        ):
            # search again, now we know tool doesn't require name match
            assert self.tool
            # Some wrappers (e.g. QIIME2) declare __-prefixed input sections.
            # Keep these scientific parameters while excluding internal state.
            param_dump = {
                p.name: p.value for p in job.parameters if p.name in self.tool.inputs or not p.name.startswith("__")
            }
            params = self.tool.params_from_strings(param_dump)
            json_internal = params_to_json_internal(self.tool.inputs, params, self.app)
            element_identifiers = None
            if tool_evaluator.consumes_identifiers:
                element_identifiers = {
                    name.removesuffix(ELEMENT_IDENTIFIER_SUFFIX): json.loads(value)
                    for name, value in param_dump.items()
                    if is_element_identifier_parameter(name)
                }
            job_to_copy = self.app.job_search.by_tool_input(
                job.user,
                job.tool_id,
                job.tool_version,
                param=params,
                param_dump=json_internal,
                require_name_match=False,
                element_identifiers=element_identifiers,
                dynamic_tool_id=job.dynamic_tool_id,
            )
            if job_to_copy and isinstance(job_to_copy, Job):
                job.copy_from_job(job_to_copy, copy_outputs=True)
                if job.history:
                    # The outputs are the cached job's datasets, possibly another user's from a published history
                    job.history.charge_added_datasets(job.output_hdas())
                # The copied job never reaches finish(), so run its post job actions here.
                for pjaa in job.post_job_actions:
                    if pjaa.post_job_action.action_type not in ActionBox.immediate_actions:
                        ActionBox.execute(
                            self.app, self.sa_session, pjaa.post_job_action, job, final_job_state=job.state
                        )
                self.sa_session.commit()
                return False
        job.command_line = self.command_line

        # Ensure galaxy_lib_dir is set in case there are any later chdirs
        self.galaxy_lib_dir  # noqa: B018
        if self.tool.requires_galaxy_python_environment or self.remote_command_line:
            # These tools (upload, metadata, data_source) may need access to the datatypes registry.
            self.app.datatypes_registry.to_xml_file(
                os.path.join(ensure_configs_directory(self.working_directory), "registry.xml")
            )
        if self.remote_command_line:
            export_directory = os.path.join(self.working_directory, "metadata", "outputs_new")
            os.makedirs(export_directory, exist_ok=True)
            with open(os.path.join(export_directory, "job_io.json"), "w") as f:
                json.dump(compute_environment.remote_evaluation_job_io(self.job_io), f)
            paths = remote_evaluation_paths(
                self.job_io, compute_environment, compute_environment.remote_evaluation_unstructured_paths()
            )
            with open(os.path.join(export_directory, "compute_environment.json"), "w") as f:
                json.dump(paths, f)
            self.app.tool_data_tables.to_json(path=os.path.join(export_directory, "tool_data_tables.json"))
        job.dependencies = self.tool.dependencies
        self.sa_session.add(job)
        self.sa_session.commit()
        log.debug(f"Job wrapper for Job [{job.id}] prepared {prepare_timer}")

    def _setup_working_directory(self, job=None):
        if job is None:
            job = self.get_job()
        # Resolve and set job.working_directory from destination params before
        # creating anything on disk.
        self._set_working_directory(job)
        try:
            working_directory = self._create_working_directory(job)
            self.__working_directory = working_directory
            # The tool execution is given a working directory beneath the
            # "job" working directory.
            safe_makedirs(self.tool_working_directory)
            for name in JOB_DIRECTORY_CONTAINER_SUBDIRECTORIES:
                safe_makedirs(os.path.join(working_directory, name))
            log.debug("(%s) Working directory for job is: %s", self.job_id, self.working_directory)
        except ObjectInvalid:
            raise Exception("(%s) Unable to create job working directory", job.id)

    @property
    def guest_ports(self):
        if hasattr(self, "interactivetools"):
            # This works when the job is being prepared
            guest_ports = [ep.get("port") for ep in self.interactivetools]
            return guest_ports
        else:
            # This works when handling a running job
            job = self._load_job()
            return [ep.tool_port for ep in job.interactivetool_entry_points]

    @property
    def working_directory(self):
        if self.__working_directory is None:
            job = self.get_job()
            self.__working_directory = JobWorkingDirectory(job, self.app.object_store).resolve()
        return self.__working_directory

    def working_directory_exists(self) -> bool:
        job = self.get_job()
        return JobWorkingDirectory(job, self.app.object_store).exists()

    @property
    def tool_working_directory(self):
        return os.path.join(self.working_directory, "working")

    def _create_working_directory(self, job):
        return JobWorkingDirectory(job, self.object_store).create()

    def clear_working_directory(self):
        job = self.get_job()
        if not os.path.exists(self.working_directory):
            log.warning(
                "(%s): Working directory clear requested but %s does not exist", self.job_id, self.working_directory
            )
            return

        jwd = JobWorkingDirectory(job, self.object_store)
        if not self.protection.keeps_job_directory:
            # E.g. decrypted data an interrupted protected job left behind.
            if jwd.delete():
                log.debug("(%s) Previous working directory deleted", self.job_id)
            else:
                log.error(
                    "(%s) Could not delete the previous working directory %s",
                    self.job_id,
                    self.working_directory,
                )
        else:
            base = jwd.cleared_contents_base()
            date_str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            arc_dir = os.path.join(base, date_str)
            shutil.move(self.working_directory, arc_dir)
            log.debug("(%s) Previous working directory moved to %s", self.job_id, arc_dir)
        self._setup_working_directory(job=job)
        # Flush so the working_directory column survives the sa_session.refresh()
        # that mark_as_resubmitted() performs at the end of the resubmit flow.
        self.sa_session.flush()

    def _authorize_protected_job(
        self,
        job: Job,
        compute_environment,
        protection_destination: Callable[[], ProtectionDestination] | None,
    ) -> ProtectionPlan | None:
        """Refuse jobs that may not decrypt their inputs, plan the decryption of the others."""
        protection = self.app.dataset_protection
        job.protection_scheme = None
        self.job_io.protection_plan_path = None
        if not protection.enabled or not protection.has_protected_inputs(job):
            # Most jobs: don't look at their parameters and destination.
            return None
        assert self.tool
        destination_id = self.job_destination.id

        def unknown_destination() -> ProtectionDestination:
            # Only asked for jobs decrypting their inputs, the runner didn't say what it provides for them.
            raise ProtectionError(f"The job runner of destination '{destination_id}' can't run protected jobs.")

        plan = protection.authorize_job(
            job,
            self.tool,
            self.tool.get_param_values(job),
            protection_destination or unknown_destination,
            compute_environment,
        )
        if plan:
            # Where the command line finds the plan on the compute host.
            self.job_io.protection_plan_path = os.path.join(compute_environment.config_directory(), PLAN_FILENAME)
        return plan

    def _write_protection_plan(self, plan: ProtectionPlan) -> list[str]:
        """Write the plan and the files it needs into the configs directory, return their paths."""
        configs_directory = ensure_configs_directory(self.working_directory)
        path = os.path.join(configs_directory, PLAN_FILENAME)
        plan.write(path)
        paths = [path]
        if plan.datatypes_config:
            # The compute host creates the metadata files of inputs with the datatypes of this Galaxy.
            datatypes_config = os.path.join(configs_directory, DATATYPES_CONFIG_FILENAME)
            self.app.datatypes_registry.to_xml_file(path=datatypes_config)
            paths.append(datatypes_config)
        return paths

    def default_compute_environment(self, job=None):
        if not job:
            job = self.get_job()
        return SharedComputeEnvironment(self.job_io, job)

    def _load_job(self):
        # Load job from database and verify it has user or session.
        # Restore parameters from the database
        job = self.get_job()
        if job.user is None and job.galaxy_session is None:
            raise Exception(f"Job {job.id} has no user and no session.")
        return job

    def _get_tool_evaluator(self, job):
        if self.remote_command_line:
            klass = PartialToolEvaluator
        elif self.tool.uses_user_tool_evaluator:
            klass = UserToolEvaluator
        else:
            klass = ToolEvaluator
        tool_evaluator = klass(
            app=self.app,
            job=job,
            tool=self.tool,
            local_working_directory=self.working_directory,
        )
        return tool_evaluator

    def _fix_output_permissions(self):
        if self._job_io is None:
            return
        for path in [dp.real_path for dp in self._job_io.get_mutable_output_fnames()]:
            if os.path.exists(path):
                util.umask_fix_perms(path, self.app.config.umask, 0o666, self.app.config.gid)

    def set_cached_job_destination(self, job_destination: JobDestination) -> JobDestination:
        # noop in this class
        return job_destination

    def fail(
        self,
        message,
        exception=False,
        tool_stdout="",
        tool_stderr="",
        exit_code=None,
        job_stdout=None,
        job_stderr=None,
        job_metrics_directory=None,
    ) -> None:
        """
        Indicate job failure by setting state and message on all output
        datasets.
        """
        job = self.get_job()
        self.sa_session.refresh(job)

        # If this fail method is being called because a dynamic rule raised JobMappingException, the call to
        # self.get_destination_configuration() below accesses self.job_destination and will just cause
        # JobMappingException to be raised again.
        try:
            self.job_destination  # noqa: B018
        except JobMappingException as exc:
            log.debug(
                "(%s) fail(): Job destination raised JobMappingException('%s'), caching fake '__fail__' "
                "destination for completion of fail method",
                self.get_id_tag(),
                unicodify(exc.failure_message),
            )
            self.set_cached_job_destination(JobDestination(id="__fail__"))

        # Might be AssertionError or other exception
        message = str(message)
        working_directory_exists = self.working_directory_exists()

        if not job.tasks and working_directory_exists:
            # If job was composed of tasks, don't attempt to recollect statistics
            self._collect_metrics(job, job_metrics_directory)

        # if the job was deleted, don't fail it
        if not job.state == job.states.DELETED:
            # Check if the failure is due to an exception
            if exception:
                # Save the traceback immediately in case we generate another
                # below
                job.traceback = unicodify(traceback.format_exc(), strip_null=True)
                # Get the exception and let the tool attempt to generate
                # a better message
                etype, evalue, tb = sys.exc_info()

            try:
                if (
                    self.outputs_to_working_directory
                    and not self.__link_file_check()
                    and working_directory_exists
                    and self.protection.stores_outputs_of_failed_jobs
                ):
                    for dataset_path in self.job_io.get_output_fnames():
                        try:
                            self._move_working_directory_output(dataset_path)
                            log.debug("fail(): Moved %s to %s", dataset_path.false_path, dataset_path.real_path)
                        except FileNotFoundError as e:
                            log.warning("fail(): Missing output file in working directory: %s", unicodify(e))
                        except OutputCollectionSecurityError as e:
                            log.warning("fail(): Not moving %s: %s", dataset_path.false_path, e)
            except Exception as e:
                log.exception(str(e))
            protection = self.protection
            if not protection.stores_outputs_of_failed_jobs:
                # The policy cleans up what the tool wrote instead.
                try:
                    if protection_error := protection.fail(job, self.working_directory):
                        # Keep why the job failed, the protection errors are a consequence of it.
                        message = f"{message} {protection_error}" if message else protection_error
                except Exception:
                    log.exception(
                        "(%s) fail(): Could not remove the outputs of a failed protected job", self.get_id_tag()
                    )
                # Before refreshing the outputs below, which would discard the removal of their data.
                self.sa_session.flush()
            # finish() sets the total size of the outputs in the same transaction that charges them to the user,
            # so outputs without a total size haven't been charged yet
            uncharged_datasets = [
                output_dataset
                for dataset_assoc in job.output_datasets
                if (output_dataset := dataset_assoc.dataset.dataset) is not None and output_dataset.total_size is None
            ]
            for dataset_assoc in job.output_datasets + job.output_library_datasets:
                dataset = dataset_assoc.dataset
                self.sa_session.refresh(dataset)
                dataset.state = dataset.states.ERROR
                dataset.blurb = "tool error"
                dataset.info = message
                dataset.mark_unhidden()
                if dataset.ext in ("auto", "_sniff_"):
                    dataset.extension = "data"
                try:
                    self.__update_output(job, dataset)
                except Exception:
                    # Failure to update the output of a failed job should not prevent completion of the failure method
                    log.exception(
                        "(%s) fail(): Failed to update job output dataset instance with id: %s",
                        self.get_id_tag(),
                        dataset.id,
                    )
                # Pause any dependent jobs (and those jobs' outputs)
                for dep_job_assoc in dataset.dependent_jobs:
                    self.pause(
                        dep_job_assoc.job,
                        "Execution of this dataset's job is paused because its input datasets are in an error state.",
                    )
            self._set_unknown_output_extensions_to_data(job)
            # Failed outputs keep their partial content, charge it like finish() does
            self._charge_outputs(uncharged_datasets)
            job.set_final_state(job.states.ERROR)
            job.command_line = self.command_line
            job.info = message
            # TODO: Put setting the stdout, stderr, and exit code in one place
            # (not duplicated with the finish method).
            job.set_streams(
                tool_stdout,
                tool_stderr,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
                store_tool_output=self.protection.stores_tool_output,
            )
            # Let the exit code be Null if one is not provided:
            if exit_code is not None:
                job.exit_code = exit_code

            self.sa_session.add(job)
            self.sa_session.commit()
        else:
            for dataset_assoc in job.output_datasets:
                dataset = dataset_assoc.dataset
                # Any reason for clean_only here? We should probably be more consistent and transfer
                # the partial files to the object store regardless of whether job.state == DELETED
                self.__update_output(job, dataset, clean_only=True)

        if working_directory_exists:
            self._fix_output_permissions()
        self._report_error()

        # If the job was deleted, call tool specific fail actions (used for e.g. external metadata) and clean up
        if self.tool:
            try:
                self.tool.job_failed(self, message, exception)
            except Exception:
                log.exception(f"Error occured while calling tool specific fail actions for job {job.id}")
        cleanup_job = self.cleanup_job
        delete_files = cleanup_job == "always" or (cleanup_job == "onsuccess" and job.state == job.states.DELETED)
        self.cleanup(delete_files=delete_files)

    def pause(self, job=None, message=None):
        if job is None:
            job = self.get_job()
        if message is None:
            message = "Execution of this dataset's job is paused"
        if job.state in (job.states.NEW, job.states.QUEUED):
            for dataset_assoc in job.output_datasets + job.output_library_datasets:
                dataset_assoc.dataset.dataset.state = dataset_assoc.dataset.dataset.states.PAUSED
                dataset_assoc.dataset.info = message
                self.sa_session.add(dataset_assoc.dataset)
            log.debug("Pausing Job '%d', %s", job.id, message)
            job.set_state(job.states.PAUSED)
            self.sa_session.add(job)
            return True
        return False

    def is_ready_for_resubmission(self, job=None):
        if job is None:
            job = self.get_job()

        if "__resubmit_delay_seconds" in (destination_params := job.destination_params):
            delay = float(destination_params["__resubmit_delay_seconds"])
            if job.seconds_since_updated < delay:
                return False

        return True

    def mark_as_resubmitted(self, info=None):
        job = self.get_job()
        self.sa_session.refresh(job)
        if info is not None:
            job.info = info
        job.set_state(Job.states.RESUBMITTED)
        self.sa_session.add(job)
        self.sa_session.commit()

    def change_state(self, state, info=False, flush=True, job=None, update_output_states=True):
        if job is None:
            job = self.get_job()
            self.sa_session.refresh(job)
        else:
            # job attributes may have been changed, so we can't refresh here,
            # but we want to make sure that the terminal state check below works
            # on the current job state value to minimize race conditions.
            self.sa_session.expire(job, ["state"])

        if job.state in Job.terminal_states:
            log.warning(
                "(%s) Ignoring state change from '%s' to '%s' for job that is already terminal",
                job.id,
                job.state,
                state,
            )
            return
        if info:
            job.info = info
        state_changed = job.set_state(state)
        self.sa_session.add(job)
        if state_changed and update_output_states:
            job.update_output_states(self.app.application_stack.supports_skip_locked())
        if flush:
            self.sa_session.commit()

    def get_state(self) -> str:
        job = self.get_job()
        self.sa_session.refresh(job)
        return job.state

    def set_runner(self, runner_url, external_id):
        log.warning("set_runner() is deprecated, use set_job_destination()")
        self.set_job_destination(self.job_destination, external_id)

    def set_external_id(self, external_id, job=None, flush=True):
        if job is None:
            job = self.get_job()
        job.job_runner_external_id = external_id
        self.sa_session.add(job)
        if flush:
            self.sa_session.commit()

    @property
    def home_target(self):
        home_target = self.tool and self.tool.home_target
        return home_target

    @property
    def tmp_target(self):
        return self.tool and self.tool.tmp_target

    def get_destination_configuration(self, key, default=None):
        """Get a destination parameter that can be defaulted back
        in app.config if it needs to be applied globally.
        """
        dest_params = self.job_destination.params
        return self.get_job().get_destination_configuration(dest_params, self.app.config, key, default)

    def queue_with_limit(self, job: Job, job_destination: JobDestination):
        anonymous_user_concurrent_jobs = self.app.job_config.limits.anonymous_user_concurrent_jobs
        registered_user_concurrent_jobs = self.app.job_config.limits.registered_user_concurrent_jobs
        destination_total_concurrent_jobs = self.app.job_config.limits.destination_total_concurrent_jobs
        destination_total_limit = (
            self.app.job_config.limits.destination_total_concurrent_jobs.get(job_destination.id)
            if job_destination.id
            else None
        )
        destination_user_limit = (
            self.app.job_config.limits.destination_user_concurrent_jobs.get(job_destination.id)
            if job_destination.id
            else None
        )
        destination_user_concurrent_jobs = self.app.job_config.limits.destination_user_concurrent_jobs
        destination_tag_limits: dict[str, int] = {}
        destination_user_tag_limits: dict[str, int] = {}
        # The destination being checked carries its tags even if they were never registered.
        own_destination_ids = {job_destination.id} if job_destination.id else set()
        if job_destination.tags:
            for tag in job_destination.tags:
                if tag_limit := destination_total_concurrent_jobs.get(tag):
                    destination_tag_limits[tag] = tag_limit
                if tag_limit := destination_user_concurrent_jobs.get(tag):
                    destination_user_tag_limits[tag] = tag_limit

        conditions = [Job.id == job.id, Job.state.in_((Job.states.NEW, Job.states.RESUBMITTED))]
        # The job being queued must not take up a slot itself. This only matters for
        # resubmitted jobs: new jobs aren't in a counted state. A resubmitted job only
        # counts resubmitted jobs with a lower id, so resubmitted jobs drain in order
        # instead of blocking each other forever when there are more than the limit.
        # A lower-id resubmitted job that isn't ready yet (still waiting out
        # __resubmit_delay_seconds, or assigned to a handler that isn't running) holds up
        # higher-id resubmitted jobs sharing a limit, including other users' jobs under
        # destination total or tag limits.
        if job.state == Job.states.RESUBMITTED:
            other_jobs = or_(
                Job.state != Job.states.RESUBMITTED,
                Job.id < job.id,
            )
        else:
            other_jobs = Job.id != job.id

        def active_job_count(*where):
            return (
                select(func.count(Job.id))
                .where(
                    Job.state.in_([Job.states.QUEUED, Job.states.RUNNING, Job.states.RESUBMITTED]), other_jobs, *where
                )
                .scalar_subquery()
            )

        if job.user_id:
            if registered_user_concurrent_jobs is not None:
                conditions.append(active_job_count(Job.user_id == job.user_id) < registered_user_concurrent_jobs)
            if destination_user_limit is not None:
                destination_job_count = active_job_count(
                    Job.destination_id == job_destination.id, Job.user_id == job.user_id
                )
                conditions.append(destination_job_count < destination_user_limit)
            for tag, limit in destination_user_tag_limits.items():
                destination_ids = self.app.job_config.get_destination_ids_for_tag(tag) | own_destination_ids
                user_tag_count = active_job_count(Job.destination_id.in_(destination_ids), Job.user_id == job.user_id)
                conditions.append(user_tag_count < limit)

        elif anonymous_user_concurrent_jobs is not None and job.galaxy_session and job.galaxy_session.id:
            anon_job_count = active_job_count(Job.session_id == job.galaxy_session.id)
            conditions.append(anon_job_count < anonymous_user_concurrent_jobs)

        if destination_total_limit is not None:
            destination_total_count = active_job_count(Job.destination_id == job_destination.id)
            conditions.append(destination_total_count < destination_total_limit)

        for tag, limit in destination_tag_limits.items():
            destination_ids = self.app.job_config.get_destination_ids_for_tag(tag) | own_destination_ids
            tag_count = active_job_count(Job.destination_id.in_(destination_ids))
            conditions.append(tag_count < limit)

        update_stmt = (
            update(Job)
            .where(*conditions)
            .values(
                state=Job.states.QUEUED,
                destination_id=job_destination.id,
                destination_params=self.app.job_config.destination_params_to_persist(job_destination),
                job_runner_name=job_destination.runner,
            )
        )

        # Not committed here: the row lock taken by this update is held until enqueue()
        # commits, so a concurrent job deletion cannot land between queueing and
        # update_output_states() and have its dataset state and info overwritten.
        result = cast(CursorResult, self.sa_session.execute(update_stmt))
        state_updated = result.rowcount > 0
        if state_updated:
            self.sa_session.refresh(job)
            job.state_history.append(model.JobStateHistory(job=job))
        else:
            self.sa_session.commit()

        return state_updated

    def enqueue(self):
        job = self.get_job()
        # Change to queued state before handing to worker thread so the runner won't pick it up again
        if self.is_task:
            self.change_state(Job.states.QUEUED, flush=False, job=job)
        elif not self.queue_with_limit(job, self.job_destination):
            return False
        job.update_output_states(self.app.application_stack.supports_skip_locked())
        # Set object store after job destination so can leverage parameters...
        self._set_object_store_ids(job)
        # Now that we have the object store id, check if we are over the limit
        self._pause_job_if_over_quota(job)
        self.sa_session.commit()
        if job.state == model.Job.states.PAUSED:
            return False
        return True

    def _pause_job_if_over_quota(self, job):
        quota_source_map = self.app.object_store.get_quota_source_map()
        if self.app.quota_agent.is_over_quota(quota_source_map, job):
            log.info("(%d) User (%s) is over quota: job paused", job.id, job.user_id)
            message = "Execution of this dataset's job is paused because you were over your disk quota at the time it was ready to run"
            self.pause(job, message)

    def set_job_destination(
        self,
        job_destination: JobDestination,
        external_id: str | None = None,
        flush: bool = True,
        job: Job | None = None,
    ) -> None:
        """Subclasses should implement this to persist a destination, if necessary."""

    def _set_object_store_ids(self, job: Job):
        if job.object_store_id:
            # We aren't setting this during job creation anymore, but some existing
            # jobs may have this set. Skip this following code if that is the case.
            return

        object_store = self.app.object_store
        if not object_store.object_store_allows_id_selection():
            self._set_object_store_ids_basic(job)
        else:
            self._set_object_store_ids_full(job)

    def _set_object_store_ids_basic(self, job: Job):
        object_store_id = self.get_destination_configuration("object_store_id", None)
        object_store_populator = ObjectStorePopulator(self.app, job.user)
        require_shareable = job.requires_shareable_storage(self.app.security_agent)

        if object_store_id:
            object_store_populator.object_store_id = object_store_id

        # Ideally we would do this without loading the actual job association
        # objects but change_state isn't yet optimized to do that so we need to
        # do that anyway. In the future though - this should be done with a
        # custom query that just loads Dataset.ids, passes them through object
        # store code, and sets object_store_id on those ids with a multi-update
        # afterward. State below needs to happen the same way.
        for dataset_assoc in job.output_datasets + job.output_library_datasets:
            dataset = dataset_assoc.dataset
            object_store_populator.set_object_store_id(dataset, require_shareable=require_shareable)

        job.object_store_id = object_store_populator.object_store_id
        self._setup_working_directory(job=job)

    def _set_working_directory(self, job: Job):
        """Resolve and persist ``job_working_directory`` from destination params.

        Validates the resolved path before persisting it via the canonical
        ``validate_working_directory_path`` (also enforced at disk-operation
        time by ``JobWorkingDirectory``).

        Does not flush the session. Callers that need the column to survive a
        subsequent ``sa_session.refresh()`` (notably the resubmit path via
        ``clear_working_directory``) must flush/commit themselves. The enqueue
        path is covered by the ``commit()`` in ``enqueue()``.
        """
        # Reads from ``job.destination_params`` (persisted) directly, not via
        # ``get_destination_configuration``. The latter would fall back to
        # ``app.config.job_working_directory`` (mapped to ``jobs_directory``) when
        # no destination param specifies the key, causing the column to be set to
        # the config default even for destinations that don't specify one. We only
        # want to persist the column when a destination param explicitly sets it.

        # Reading the persisted params is also what makes the resubmit reorder
        # load-bearing: ``set_job_destination`` persists the new params but does
        # not update the mapper's cached destination, so reading
        # ``self.job_destination.params`` directly would return stale values.
        working_directory = (job.destination_params or {}).get("job_working_directory", None)
        if isinstance(working_directory, str):
            validate_working_directory_path(working_directory)
            job.working_directory = working_directory
        else:
            # Reset to None so a resubmitted job whose new destination no longer
            # specifies a custom path falls back to the object-store strategy
            # instead of retaining the stale value from the prior attempt.
            job.working_directory = None
            if working_directory is not None:
                log.warning(
                    "(%s) job_working_directory destination param is not a string (%r), "
                    "falling back to object-store path.",
                    self.job_id,
                    working_directory,
                )

    def _validated_stored_preferred_object_store_id(
        self, user, object_store_id: str | None, owner_type: str, owner_id: int
    ) -> str | None:
        # Preferences stored on users and histories are validated when they are set,
        # but the object store configuration may have changed since (e.g. a backend
        # no longer allows selection), so ignore stale preferences here.
        if object_store_id is None:
            return None
        validation_error = self.app.object_store.validate_selected_object_store_id(user, object_store_id)
        if validation_error:
            log.warning(
                "Ignoring preferred object store id '%s' of %s %s: %s",
                object_store_id,
                owner_type,
                owner_id,
                validation_error,
            )
            return None
        return object_store_id

    def _set_object_store_ids_full(self, job: Job):
        user = job.user
        object_store_id = self.get_destination_configuration("object_store_id", None)
        split_object_stores: Callable[[str], ObjectStorePopulator] | None = None

        if object_store_id is None:
            object_store_id = job.preferred_object_store_id
        workflow_invocation_step = job.effective_workflow_invocation_step
        if object_store_id is None and workflow_invocation_step:
            invocation_object_stores = workflow_invocation_step.preferred_object_stores
            if invocation_object_stores.is_split_configuration:
                # Redo for subworkflows...
                outputs_object_store_populator = ObjectStorePopulator(self.app, user)
                preferred_outputs_object_store_id = invocation_object_stores.preferred_outputs_object_store_id
                outputs_object_store_populator.object_store_id = preferred_outputs_object_store_id

                intermediate_object_store_populator = ObjectStorePopulator(self.app, user)
                preferred_intermediate_object_store_id = invocation_object_stores.preferred_intermediate_object_store_id
                intermediate_object_store_populator.object_store_id = preferred_intermediate_object_store_id

                # default for the job... probably isn't used in anyway but for job working
                # directory?
                object_store_id = invocation_object_stores.preferred_outputs_object_store_id
                object_store_populator = intermediate_object_store_populator
                output_names = [
                    o.output_name
                    for o in workflow_invocation_step.workflow_step.unique_workflow_outputs
                    if o.output_name
                ]
                if invocation_object_stores.step_effective_outputs is not None:
                    output_names = [
                        o for o in output_names if invocation_object_stores.is_output_name_an_effective_output(o)
                    ]

                def split_object_stores(output_name: str):  # noqa: F811 https://github.com/PyCQA/pyflakes/issues/783
                    if "|__part__|" in output_name:
                        output_name = output_name.split("|__part__|", 1)[0]
                    if output_name in output_names:
                        return outputs_object_store_populator
                    else:
                        return intermediate_object_store_populator

            else:
                object_store_id = invocation_object_stores.preferred_object_store_id

        if object_store_id is None:
            history = job.history
            if history is not None:
                object_store_id = self._validated_stored_preferred_object_store_id(
                    user, history.preferred_object_store_id, "history", history.id
                )
        if object_store_id is None:
            if user is not None:
                object_store_id = self._validated_stored_preferred_object_store_id(
                    user, user.preferred_object_store_id, "user", user.id
                )

        require_shareable = job.requires_shareable_storage(self.app.security_agent)
        if split_object_stores is None:
            object_store_populator = ObjectStorePopulator(self.app, user)

            if object_store_id:
                object_store_populator.object_store_id = object_store_id

            for dataset_assoc in job.output_datasets + job.output_library_datasets:
                dataset = dataset_assoc.dataset
                object_store_populator.set_object_store_id(dataset, require_shareable=require_shareable)

            job.object_store_id = object_store_populator.object_store_id
            self._setup_working_directory(job=job)
        else:
            for dataset_assoc in job.output_datasets + job.output_library_datasets:
                dataset = dataset_assoc.dataset
                dataset_object_store_populator = split_object_stores(dataset_assoc.name)
                dataset_object_store_populator.set_object_store_id(dataset, require_shareable=require_shareable)
            job.object_store_id = object_store_populator.object_store_id
            # Datasets discovered after the job go to the store the precreated outputs settled on.
            job.object_store_id_overrides = dict.fromkeys(output_names, outputs_object_store_populator.object_store_id)
            self._setup_working_directory(job=job)

    def _set_unknown_output_extensions_to_data(self, job: Job) -> None:
        """Set datasets the job created whose extension is not a registered datatype, and all their copies, to ``data``.

        These are the job's outputs and the datasets it created without an output association, such as
        ``__unnamed_outputs`` in ``galaxy.json``. Each replaced extension is recorded as an ``unknown_datatype``
        job message.
        """
        datatypes_registry = self.app.datatypes_registry

        def is_unregistered(extension: str | None) -> bool:
            # auto is resolved on materialization of deferred outputs
            return (
                bool(extension)
                and extension != "auto"
                and datatypes_registry.get_datatype_by_extension(extension) is None
            )

        unregistered: dict[Dataset, str] = {}
        for dataset_assoc in job.output_datasets + job.output_library_datasets:
            dataset_instance = dataset_assoc.dataset
            if is_unregistered(dataset_instance.extension):
                assert dataset_instance.dataset is not None
                unregistered.setdefault(dataset_instance.dataset, dataset_instance.extension)
        # Also the datasets the job created without an output association. Output discovery leaves them unflushed.
        self.sa_session.flush()
        instance_classes = (model.HistoryDatasetAssociation, LibraryDatasetDatasetAssociation)
        created_extensions = self.sa_session.scalars(
            union(
                *(
                    select(instance_class.extension).join(instance_class.dataset).where(Dataset.job_id == job.id)
                    for instance_class in instance_classes
                )
            )
        )
        if unregistered_created_extensions := [
            extension for extension in created_extensions if is_unregistered(extension)
        ]:
            for instance_class in instance_classes:
                created_datasets = self.sa_session.execute(
                    select(Dataset, instance_class.extension)
                    .join(instance_class, instance_class.dataset_id == Dataset.id)
                    .where(Dataset.job_id == job.id, instance_class.extension.in_(unregistered_created_extensions))
                )
                for dataset, extension in created_datasets:
                    unregistered.setdefault(dataset, extension)
        replaced: dict[str, int] = {}
        for dataset, extension in unregistered.items():
            for dataset_instance in dataset.history_associations + dataset.library_associations:
                if dataset_instance.extension == extension:
                    dataset_instance.extension = "data"
            replaced[extension] = replaced.get(extension, 0) + 1
        if replaced:
            job.job_messages = [
                *(job.job_messages or []),
                *(unknown_datatype_job_message(extension, count) for extension, count in replaced.items()),
            ]

    def _finish_dataset(
        self,
        output_name: str,
        dataset: "HistoryDatasetAssociation | LibraryDatasetDatasetAssociation",
        job: Job,
        context,
        final_job_state,
        remote_metadata_directory,
    ):
        implicit_collection_jobs = job.implicit_collection_jobs_association
        assert dataset.dataset is not None
        purged = dataset.dataset.purged
        if not purged and dataset.dataset.external_filename is None:
            trynum = 0
            while trynum < self.app.config.retry_job_output_collection:
                try:
                    # Attempt to short circuit NFS attribute caching
                    os.stat(dataset.dataset.get_file_name())
                    os.chown(dataset.dataset.get_file_name(), os.getuid(), -1)
                    trynum = self.app.config.retry_job_output_collection
                except (OSError, ObjectNotFound) as e:
                    trynum += 1
                    log.warning("Error accessing dataset with ID %i, will retry: %s", dataset.dataset.id, unicodify(e))
                    time.sleep(2)
        if getattr(dataset, "hidden_beneath_collection_instance", None):
            dataset.visible = False
        dataset.blurb = "done"
        dataset.peek = "no peek"
        dataset.info = dataset.info or ""
        if self.protection.stores_tool_output:
            if context["stdout"].strip():
                # Ensure white space between entries
                dataset.info = f"{dataset.info.rstrip()}\n{context['stdout'].strip()}"
            if context["stderr"].strip():
                # Ensure white space between entries
                dataset.info = f"{dataset.info.rstrip()}\n{context['stderr'].strip()}"
        dataset.tool_version = self.version_string
        self.__update_output(job, dataset)
        if not purged:
            collect_extra_files(self.object_store, dataset, self.working_directory, self.outputs_to_working_directory)
        if job.states.ERROR == final_job_state:
            dataset.blurb = "error"
            if not implicit_collection_jobs:
                # Only unhide dataset outputs that are not part of a implicit collection
                dataset.mark_unhidden()
        elif not purged:
            # If the tool was expected to set the extension, attempt to retrieve it
            context_ext = context.get("ext", "data")
            if dataset.ext == "auto" or (dataset.ext == "data" and context_ext != "data"):
                dataset.extension = context_ext
                dataset.init_meta(copy_from=dataset)
            # if a dataset was copied, it won't appear in our dictionary:
            # either use the metadata from originating output dataset, or call set_meta on the copies
            # it would be quicker to just copy the metadata from the originating output dataset,
            # but somewhat trickier (need to recurse up the copied_from tree), for now we'll call set_meta()
            retry_internally = util.asbool(self.get_destination_configuration("retry_metadata_internally", True))
            assert self.tool
            if not retry_internally and self.tool.tool_type == "interactive":
                retry_internally = util.asbool(
                    self.get_destination_configuration("retry_interactivetool_metadata_internally", retry_internally)
                )
            metadata_set_successfully = self.external_output_metadata.external_metadata_set_successfully(
                dataset, output_name, self.sa_session, working_directory=self.working_directory
            )
            if not metadata_set_successfully:
                if self.tool.tool_type == "expression":
                    dataset.set_metadata_success_state()
                elif retry_internally:
                    # If Galaxy was expected to sniff type and didn't - do so.
                    if dataset.ext == "_sniff_":
                        extension = sniff.handle_uploaded_dataset_file(
                            dataset.dataset.get_file_name(), self.app.datatypes_registry
                        )
                        dataset.extension = extension

                    # call datatype.set_meta directly for the initial set_meta call during dataset creation
                    dataset.datatype.set_meta(dataset, overwrite=False)
                else:
                    dataset.state = model.HistoryDatasetAssociation.states.FAILED_METADATA
            else:
                try:
                    self.external_output_metadata.load_metadata(
                        dataset,
                        output_name,
                        self.sa_session,
                        working_directory=self.working_directory,
                        remote_metadata_directory=remote_metadata_directory,
                    )
                except MetadataTempFilePathError as e:
                    log.warning("(%s) Rejected metadata for output %s: %s", job.id, output_name, e)
                    dataset.state = model.HistoryDatasetAssociation.states.FAILED_METADATA
            if final_job_state != job.states.ERROR:
                line_count = context.get("line_count", None)
                dataset.set_peek(line_count=line_count)
        else:
            # Handle purged datasets.
            dataset.blurb = "empty"
            if dataset.ext == "auto":
                dataset.extension = context.get("ext", "txt")

        for context_key in TOOL_PROVIDED_JOB_METADATA_KEYS:
            if context_key in context:
                context_value = context[context_key]
                setattr(dataset, context_key, context_value)

        self.sa_session.add(dataset)

    def finish(
        self,
        tool_stdout: str,
        tool_stderr: str,
        tool_exit_code: int | None = None,
        job_stdout: str | None = None,
        job_stderr: str | None = None,
        check_output_detected_state: str | None = None,
        remote_metadata_directory: str | None = None,
        job_metrics_directory: str | None = None,
    ) -> None:
        """
        Called to indicate that the associated command has been run. Updates
        the output datasets based on stderr and stdout from the command, and
        the contents of the output files.
        """
        finish_timer = self.app.execution_timer_factory.get_timer(
            "internals.galaxy.jobs.job_wrapper_finish", "job_wrapper.finish for job ${job_id} executed"
        )

        # default post job setup
        job = self.get_job()

        def fail(message: str = job.info or "Unknown error", exception: Exception | None = None) -> None:
            if not isinstance(exception, (AssertionError, MessageException)):
                # Only attach MessageException and AssertionErrors to job.traceback
                exception = None
            return self.fail(
                message,
                tool_stdout=tool_stdout,
                tool_stderr=tool_stderr,
                exit_code=tool_exit_code,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
                exception=exception,
                job_metrics_directory=job_metrics_directory,
            )

        # TODO: After failing here, consider returning from the function.
        try:
            self.reclaim_ownership()
        except Exception:
            log.exception(f"({job.id}) Failed to change ownership of {self.working_directory}, failing")
            return fail()

        # if the job was deleted, don't finish it
        if job.state == job.states.DELETED or job.state == job.states.ERROR:
            # SM: Note that, at this point, the exit code must be saved in case
            # there was an error. Errors caught here could mean that the job
            # was deleted by an administrator (based on old comments), but it
            # could also mean that a job was broken up into tasks and one of
            # the tasks failed. So include the stderr, stdout, and exit code:
            return fail()

        if setup_failure := self.protection.setup_failure(self.working_directory):
            # The tool never ran, there are no outputs to collect. Runners only staging back
            # outputs_populated (Pulsar with remote extended metadata) don't see missing tool streams.
            return self.fail(
                f"Galaxy failed to prepare this job, so the tool was not run: {setup_failure}",
                tool_stdout="",
                tool_stderr="",
                exit_code=tool_exit_code,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
                job_metrics_directory=job_metrics_directory,
            )

        extended_metadata = self.external_output_metadata.extended

        # We collect the stderr from tools that write their stderr to galaxy.json
        tool_provided_metadata = self.get_tool_provided_job_metadata()

        # Check the tool's stdout, stderr, and exit code for errors, but only
        # if the job has not already been marked as having an error.
        # The job's stdout and stderr will be set accordingly.

        # We set final_job_state to use for dataset management, but *don't* set
        # job.state until after dataset discovery to prevent history issues
        if check_output_detected_state is None:
            check_output_detected_state = self.check_tool_output(
                tool_stdout,
                tool_stderr,
                tool_exit_code=tool_exit_code,
                job=job,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
            )

        if check_output_detected_state == DETECTED_JOB_STATE.OK and not tool_provided_metadata.has_failed_outputs():
            final_job_state = job.states.OK
        else:
            final_job_state = job.states.ERROR

        output_collection_security_error = None
        try:
            self._ensure_outputs_in_job_directory(job)
        except OutputCollectionSecurityError as e:
            log.warning("Job %s failed output collection: %s", job.id, e)
            output_collection_security_error = e
            final_job_state = job.states.ERROR

        if (
            output_collection_security_error is None
            and not extended_metadata
            and self.outputs_to_working_directory
            and not self.__link_file_check()
        ):
            # output will be moved by job if metadata_strategy is extended_metadata, so skip moving here
            for dataset_path in self.job_io.get_output_fnames():
                try:
                    self._move_working_directory_output(dataset_path)
                    log.debug(f"finish(): Moved {dataset_path.false_path} to {dataset_path.real_path}")
                except OutputCollectionSecurityError as e:
                    log.warning("Job %s failed output collection: %s", job.id, e)
                    output_collection_security_error = e
                    final_job_state = job.states.ERROR
                    break
                except OSError:
                    # this can happen if Galaxy is restarted during the job's
                    # finish method - the false_path file has already moved,
                    # and when the job is recovered, it won't be found.
                    if os.path.exists(dataset_path.real_path) and os.stat(dataset_path.real_path).st_size > 0:
                        log.warning(
                            "finish(): %s not found, but %s is not empty, so it will be used instead",
                            dataset_path.false_path,
                            dataset_path.real_path,
                        )
                    else:
                        # Prior to fail we need to set job.state
                        job.set_state(final_job_state)
                        return fail(f"Job {job.id}'s output dataset(s) could not be read")

        job_context = ExpressionContext(dict(stdout=tool_stdout, stderr=tool_stderr))
        assert self.tool is not None
        # Importing the compute host's report may purge outputs too, protected jobs check its claims against these.
        purged_outputs = self.protection.purged_outputs(job)
        if extended_metadata:
            # Commit the tool's streams and messages first, so that a refused or failed import can roll back
            # everything it imported.
            self.sa_session.commit()
            try:
                metadata_directory = os.path.join(self.working_directory, "metadata")
                # The job writes this model store, so it may only edit the job's own outputs. User-defined tools
                # can't link their outputs to server files or move them to another object store either.
                # Unregistered extensions are set to data, with a job message, by _set_unknown_output_extensions_to_data.
                user_defined_tool = bool(job.dynamic_tool and job.dynamic_tool.tool_format == "GalaxyUserTool")
                import_options = store.ImportOptions(
                    allow_dataset_object_edit=True,
                    allow_edit=True,
                    editable_objects=store.EditableObjects(
                        job,
                        allow_dataset_file_edit=not user_defined_tool,
                        can_add_to_library_folder=functools.partial(self._can_add_to_library_folder, job),
                    ),
                    datasets_attrs_at_job_setup=store.load_datasets_attrs_by_id(
                        os.path.join(metadata_directory, "outputs_new")
                    ),
                    keep_unregistered_extensions=True,
                )
                import_model_store = store.get_import_model_store_for_directory(
                    os.path.join(metadata_directory, "outputs_populated"),
                    app=self.app,
                    import_options=import_options,
                    user=job.user,
                    tag_handler=self.app.tag_handler.create_tag_handler_session(job.galaxy_session),
                    # The imported outputs are committed together with the final job state below.
                    commit=False,
                )
                self._check_can_add_to_library_folders(job, import_model_store)
                object_import_tracker = import_model_store.perform_import(history=job.history, job=job)
                if object_import_tracker.library_items_added_to_existing_folders:
                    work_request = WorkRequestContext(self.app, user=job.user, galaxy_session=job.galaxy_session)
                    for folder, item in object_import_tracker.library_items_added_to_existing_folders:
                        self._set_new_library_item_permissions(work_request, folder, item)
                # Datasets discovered by the job are created by the import, without permissions.
                # Precreated outputs (hdas_by_id) got their permissions when the job was created.
                # Load the new HDAs and their dataset permissions in one go.
                if discovered_hda_ids := [
                    inspect(hda, raiseerr=True).identity[0] for hda in object_import_tracker.hdas_by_key.values()
                ]:
                    discovered_hdas = self.sa_session.scalars(
                        select(model.HistoryDatasetAssociation)
                        .where(model.HistoryDatasetAssociation.id.in_(discovered_hda_ids))
                        .options(joinedload(model.HistoryDatasetAssociation.dataset).selectinload(Dataset.actions))
                    )
                    permission_provider = PermissionProvider(job.io_dicts()[0], self.app.security_agent, job)
                    # Copied HDAs share a Dataset.
                    for hda in {hda.dataset: hda for hda in discovered_hdas}.values():
                        permission_provider.set_default_hda_permissions(hda)
                # The import leaves job.state untouched so nothing polling the job can see it finish before
                # exec_after_process and the final commit below have run.
                if object_import_tracker.job_states_by_id.get(job.id) == job.states.ERROR:
                    final_job_state = job.states.ERROR
            except store.FileTracebackException as e:
                self.sa_session.rollback()
                job.traceback = e.traceback
                log.exception(f"Problem generating command line for Job {job.id}.\n{job.traceback}")
                return fail(str(e), exception=e)
            except Exception as e:
                self.sa_session.rollback()
                log.exception(f"problem importing job outputs. stdout [{job.stdout}] stderr [{job.stderr}]")
                return fail(str(e), exception=e)
        else:
            if self.remote_command_line:
                # The extended metadata export carries the command line; without it the evaluator leaves it here.
                command_line_path = os.path.join(
                    job_metadata_directory(self.working_directory), REMOTE_COMMAND_LINE_FILE
                )
                if os.path.exists(command_line_path):
                    with open(command_line_path) as fh:
                        job.command_line = fh.read()
            if self.tool.version_string_cmd:
                version_filename = self.get_version_string_path()
                self.version_string = collect_shrinked_content_from_path(version_filename)

        output_dataset_associations = job.output_datasets + job.output_library_datasets
        inp_data, out_data, out_collections = job.io_dicts()

        if not extended_metadata:
            # importing metadata will discover outputs if extended metadata
            try:
                self.discover_outputs(job, inp_data, out_data, out_collections, final_job_state=final_job_state)
            except (MaxDiscoveredFilesExceededError, JobOutputNameTooLongError, OutputCollectionSecurityError) as e:
                log.warning("Job %s failed during output discovery: %s", job.id, e)
                final_job_state = job.states.ERROR
                message = (
                    OutputCollectionSecurityJobMessage(
                        type="output_collection_security", desc=str(e), error_level=StdioErrorLevel.FATAL
                    )
                    if isinstance(e, OutputCollectionSecurityError)
                    else MaxDiscoveredFilesJobMessage(
                        type="max_discovered_files", desc=str(e), error_level=StdioErrorLevel.FATAL
                    )
                )
                job.job_messages = [
                    *(job.job_messages or []),
                    message,
                ]
            except MessageException as e:
                log.warning("Job %s failed during output discovery: %s", job.id, e)
                final_job_state = job.states.ERROR
                job.job_messages = [
                    *(job.job_messages or []),
                    output_discovery_job_message(unicodify(e)),
                ]
            except Exception:
                log.exception("Job %s failed unexpectedly during output discovery", job.id)
                final_job_state = job.states.ERROR
                job.traceback = unicodify(traceback.format_exc(), strip_null=True)
                job.job_messages = [
                    *(job.job_messages or []),
                    output_discovery_job_message(),
                ]

            for dataset_assoc in output_dataset_associations:
                is_discovered_dataset = getattr(dataset_assoc.dataset, "discovered", False)
                context = self.get_dataset_finish_context(job_context, dataset_assoc)
                # should this also be checking library associations? - can a library item be added from a history before the job has ended? -
                # lets not allow this to occur
                # need to update all associated output hdas, i.e. history was shared with job running
                assert dataset_assoc.dataset.dataset is not None
                for hda_or_ldda in (
                    dataset_assoc.dataset.dataset.history_associations
                    + dataset_assoc.dataset.dataset.library_associations
                ):
                    if is_discovered_dataset:
                        if hda_or_ldda is dataset_assoc.dataset:
                            continue
                        elif (
                            hda_or_ldda.extension == dataset_assoc.dataset.extension or hda_or_ldda.extension == "auto"
                        ):
                            copy_dataset_instance_metadata_attributes(dataset_assoc.dataset, hda_or_ldda)
                            continue
                    output_name = dataset_assoc.name

                    # Handles retry internally on error for instance...
                    self._finish_dataset(
                        output_name, hda_or_ldda, job, context, final_job_state, remote_metadata_directory
                    )
                if (
                    not final_job_state == job.states.ERROR
                    and not dataset_assoc.dataset.dataset.state == job.states.ERROR
                    and not dataset_assoc.dataset.dataset.state == Dataset.states.DEFERRED
                ):
                    # We don't set datsets in error state to OK because discover_outputs may have already set the state to error
                    dataset_assoc.dataset.dataset.state = Dataset.states.OK

        if output_collection_security_error:
            # Importing job outputs and output discovery replace the job's messages, so add this one afterwards.
            # Extended metadata may already have recorded the same rejection.
            message = {
                "type": "output_collection_security",
                "desc": str(output_collection_security_error),
                "error_level": StdioErrorLevel.FATAL,
            }
            job_messages = job.job_messages or []
            if not any(
                existing.get("type") == message["type"] and existing.get("desc") == message["desc"]
                for existing in job_messages
            ):
                job.job_messages = [*job_messages, message]
        if protection_error := self.protection.finish(job, self.working_directory, purged_outputs):
            log.warning("(%s) Protected job failed: %s", self.get_id_tag(), protection_error)
            final_job_state = job.states.ERROR
            job.info = protection_error
            for dataset_assoc in output_dataset_associations:
                dataset_assoc.dataset.info = protection_error

        if job.states.ERROR == final_job_state:
            for dataset_assoc in output_dataset_associations:
                assert dataset_assoc.dataset.dataset is not None
                log.debug("(%s) setting dataset %s state to ERROR", job.id, dataset_assoc.dataset.dataset.id)
                # TODO: This is where the state is being set to error. Change it!
                dataset_assoc.dataset.dataset.state = Dataset.states.ERROR
                # Pause any dependent jobs (and those jobs' outputs)
                for dep_job_assoc in dataset_assoc.dataset.dependent_jobs:
                    self.pause(
                        dep_job_assoc.job,
                        "Execution of this dataset's job is paused because its input datasets are in an error state.",
                    )

        for pja in job.post_job_actions:
            if pja.post_job_action.action_type not in ActionBox.immediate_actions:
                ActionBox.execute(self.app, self.sa_session, pja.post_job_action, job, final_job_state=final_job_state)

        # The exit code will be null if there is no exit code to be set.
        # This is so that we don't assign an exit code, such as 0, that
        # is either incorrect or has the wrong semantics.
        if tool_exit_code is not None:
            job.exit_code = tool_exit_code
        # custom post process setup

        # Once datasets are collected, set the total dataset size (includes extra files)
        purged_datasets = []
        for dataset_assoc in job.output_datasets:
            dataset = dataset_assoc.dataset.dataset
            assert dataset is not None
            dataset.set_total_size()
            if dataset.purged:
                # Purge, in case job wrote directly to object store
                dataset.full_delete()
                purged_datasets.append(dataset)

        # Calculate dataset hash - only if the job completed successfully,
        # otherwise dataset files may be missing/invalid (e.g. failed fetch from 404 URL).
        hash_requests: list[ComputeDatasetHashTaskRequest] = []
        if final_job_state == job.states.OK:
            for dataset_assoc in output_dataset_associations:
                dataset = dataset_assoc.dataset.dataset
                assert dataset is not None
                if not dataset.purged and dataset.state == Dataset.states.OK and not dataset.hashes:
                    if self.app.config.calculate_dataset_hash == "always" or (
                        self.app.config.calculate_dataset_hash == "upload"
                        and job.tool_id in ("upload1", "__DATA_FETCH__")
                    ):
                        # Calculate dataset hash via a celery task
                        if self.app.config.enable_celery_tasks:
                            extra_files_path = dataset.extra_files_path if dataset.extra_files_path_exists() else None
                            hash_requests.append(
                                ComputeDatasetHashTaskRequest(
                                    dataset_id=dataset.id,
                                    extra_files_path=extra_files_path,
                                    hash_function=self.app.config.hash_function,
                                )
                            )

        self._charge_outputs(
            [
                output_dataset
                for dataset_assoc in job.output_datasets
                if (output_dataset := dataset_assoc.dataset.dataset) is not None
            ]
        )

        # Certain tools require tasks to be completed after job execution
        # ( this used to be performed in the "exec_after_process" hook, but hooks are deprecated ).
        param_dict = self.get_param_dict(job)
        task_wrapper = None
        try:
            task_wrapper = self.tool.exec_after_process(
                self.app, inp_data, out_data, param_dict, job=job, final_job_state=final_job_state
            )
        except Exception as e:
            log.exception(f"exec_after_process hook failed for job {self.job_id}")
            return fail("exec_after_process hook failed", exception=e)

        # Call 'exec_after_process' hook
        self.tool.call_hook(
            "exec_after_process",
            self.app,
            inp_data=inp_data,
            out_data=out_data,
            param_dict=param_dict,
            tool=self.tool,
            stdout=job.stdout,
            stderr=job.stderr,
        )

        self._set_unknown_output_extensions_to_data(job)
        self._fix_output_permissions()

        # Outputs, metrics, the output collections' update_time and the final
        # job state are committed together, so readers never see finished
        # outputs on a job that is still running, or a finished job without its
        # metrics or with a history update_time that is about to change.
        if not job.tasks:
            # If job was composed of tasks, don't attempt to recollect statistics
            self._collect_metrics(job, job_metrics_directory)
        job.touch_collections_update_time()
        job.set_state(final_job_state)
        self.sa_session.commit()

        # The hash tasks load the datasets, which may have been created in the commit above.
        if hash_requests:
            from galaxy.celery.tasks import compute_dataset_hash

            for request in hash_requests:
                try:
                    compute_dataset_hash.delay(request=request)
                except Exception:
                    log.exception("Error queuing hash calculation for dataset %d", request.dataset_id)

        # The invocation step update_time bump wakes the workflow scheduler.
        # Every job of a mapped-over step bumps the same workflow_invocation_step
        # row, so it runs in its own short transaction after the outputs are
        # visible, not in the one that holds the user's disk usage row. A
        # failure here leaves the committed job state alone; the scheduler also
        # checks job states directly.
        try:
            job.touch_invocation_steps_update_time()
            self.sa_session.commit()
        except Exception:
            log.exception(f"Updating update_time of invocation steps failed for job {self.job_id}")
            self.sa_session.rollback()
        # With extended metadata the job sets the metadata of outputs purged while it ran, which can add
        # metadata files. Removing them flushes the session, so it runs once the finished job is committed.
        for dataset in purged_datasets:
            try:
                dataset.purge_metadata_files()
                self.sa_session.commit()
            except Exception:
                log.exception(f"Purging metadata files of dataset {dataset.id} failed for job {self.job_id}")
                self.sa_session.rollback()
        if job.state == job.states.ERROR:
            self._report_error()
        elif task_wrapper:
            # Only task is setting metadata (if necessary) on expression tool output.
            # The dataset state is SETTING_METADATA, which delays dependent jobs until the task completes.
            task_wrapper.delay()
        cleanup_job = self.cleanup_job
        delete_files = cleanup_job == "always" or (job.state == job.states.OK and cleanup_job == "onsuccess")
        self.cleanup(delete_files=delete_files)
        log.debug(finish_timer.to_str(job_id=self.job_id, tool_id=job.tool_id))

    def discover_outputs(self, job, inp_data, out_data, out_collections, final_job_state):
        # Try to just recover input_ext and dbkey from job parameters (used and set in
        # galaxy.tools.actions). Old jobs may have not set these in the job parameters
        # before persisting them.
        input_params = job.raw_param_dict()
        input_ext = input_params.get("__input_ext")
        input_dbkey = input_params.get(DBKEY)
        if input_ext is not None:
            input_ext = loads(input_ext)
            input_dbkey = loads(input_dbkey)
        else:
            # Legacy jobs without __input_ext.
            input_ext = "data"
            input_dbkey = "?"
            for _, data in inp_data.items():
                # For loop odd, but sort simulating behavior in galaxy.tools.actions
                if not data:
                    continue
                input_ext = data.ext
                input_dbkey = data.dbkey or "?"

        # Create generated output children and primary datasets.
        tool_working_directory = self.tool_working_directory
        tool_provided_job_metadata = self.get_tool_provided_job_metadata()
        self.tool.discover_outputs(
            out_data,
            out_collections,
            tool_provided_job_metadata,
            job=job,
            tool_working_directory=tool_working_directory,
            inp_data=inp_data,
            input_ext=input_ext,
            input_dbkey=input_dbkey,
            final_job_state=final_job_state,
            # Metadata set for legacy galaxy.json datasets writes its temp files here.
            metadata_tmp_files_dir=job_metadata_directory(self.working_directory),
        )

    def _can_add_to_library_folder(self, job: model.Job, folder_id: int) -> bool:
        folder = self.sa_session.get(model.LibraryFolder, folder_id)
        trans = WorkRequestContext(self.app, user=job.user, galaxy_session=job.galaxy_session)
        return folder is not None and self.app.library_folder_manager.can_add_item(trans, folder)

    def check_tool_output(self, tool_stdout, tool_stderr, tool_exit_code, job, job_stdout=None, job_stderr=None):
        state, tool_stdout, tool_stderr, job_messages = check_output(
            self.tool.stdio_regexes, self.tool.stdio_exit_codes, tool_stdout, tool_stderr, tool_exit_code
        )

        job_messages.extend(
            runtime_environment_job_messages(
                self.working_directory, required_variable_names(self.tool.runtime_environment_variables)
            )
        )

        # Store the modified stdout and stderr in the job:
        if job is not None:
            job.set_streams(
                tool_stdout,
                tool_stderr,
                job_messages=job_messages,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
                store_tool_output=self.protection.stores_tool_output,
            )

        return state

    def cleanup(self, delete_files: bool = True) -> None:
        # At least one of these tool cleanup actions (job import), is needed
        # for the tool to work properly, that is why one might want to run
        # cleanup but not delete files.
        try:
            if delete_files:
                for fname in self.extra_filenames:
                    try:
                        os.remove(fname)
                    except OSError as e:
                        if e.errno != errno.ENOENT:
                            raise
            if delete_files:
                job = self.get_job()
                JobWorkingDirectory(job, self.object_store).delete()
        except Exception:
            log.exception("Unable to cleanup job %d", self.job_id)

    def _collect_metrics(self, has_metrics, job_metrics_directory=None):
        job = has_metrics.get_job()
        if job_metrics_directory is None:
            try:
                # working directory might have been purged already
                job_metrics_directory = self.working_directory
            except Exception:
                log.exception("Could not recover job metrics")
                return
        per_plugin_properties = self.app.job_metrics.collect_properties(job.destination_id, job, job_metrics_directory)
        if per_plugin_properties:
            log.info(
                f"Collecting metrics for {type(has_metrics).__name__} {getattr(has_metrics, 'id', None)} in {job_metrics_directory}"
            )
        for plugin, properties in per_plugin_properties.items():
            for metric_name, metric_value in properties.items():
                if metric_value is not None:
                    has_metrics.add_metric(plugin, metric_name, metric_value)

    def get_output_sizes(self):
        sizes = []
        output_paths = self.job_io.get_output_fnames()
        for outfile in [unicodify(o) for o in output_paths]:
            if os.path.exists(outfile):
                sizes.append((outfile, os.stat(outfile).st_size))
            else:
                sizes.append((outfile, 0))
        return sizes

    def check_limits(self, runtime=None):
        if self.app.job_config.limits.output_size and self.app.job_config.limits.output_size > 0:
            for outfile, size in self.get_output_sizes():
                if size > self.app.job_config.limits.output_size:
                    log.warning(
                        "(%s) Job output size %s has exceeded the global output size limit",
                        self.get_id_tag(),
                        os.path.basename(outfile),
                    )
                    return (
                        JobState.runner_states.OUTPUT_SIZE_LIMIT,
                        f"Job output file grew too large (greater than {util.nice_size(self.app.job_config.limits.output_size)}), please try different inputs or parameters",
                    )
        if self.app.job_config.limits.walltime_delta is not None and runtime is not None:
            if runtime > self.app.job_config.limits.walltime_delta:
                log.warning(
                    "(%s) Job runtime %s has exceeded the global walltime, it will be terminated",
                    self.get_id_tag(),
                    runtime,
                )
                return (
                    JobState.runner_states.GLOBAL_WALLTIME_REACHED,
                    "Job ran longer than the maximum allowed execution time (runtime: {}, limit: {}), please try different inputs or parameters".format(
                        str(runtime).split(".")[0], self.app.job_config.limits.walltime
                    ),
                )
        if runtime is not None and self.tool:
            timelimit = self.tool.timelimit
            if timelimit and timelimit > 0:
                timelimit_delta = datetime.timedelta(seconds=timelimit)
                if runtime > timelimit_delta:
                    log.warning(
                        "(%s) Job runtime %s has exceeded the tool time limit of %ss, it will be terminated",
                        self.get_id_tag(),
                        runtime,
                        timelimit,
                    )
                    return (
                        JobState.runner_states.TOOL_TIMELIMIT_REACHED,
                        f"Job exceeded tool time limit (runtime: {str(runtime).split('.')[0]}, limit: {timelimit}s)",
                    )
        return None

    def has_limits(self):
        has_output_limit = self.app.job_config.limits.output_size and self.app.job_config.limits.output_size > 0
        has_walltime_limit = self.app.job_config.limits.walltime_delta is not None
        has_tool_timelimit = self.tool is not None and self.tool.timelimit is not None
        return has_output_limit or has_walltime_limit or has_tool_timelimit

    def get_command_line(self):
        """Return complete command line, including possible version command."""
        if self.remote_command_line:
            return None
        return f"{self.version_command_line or ''}{self.command_line}"

    def get_env_setup_clause(self):
        if self.app.config.environment_setup_file is None:
            return ""
        return f'[ -f "{self.app.config.environment_setup_file}" ] && . {self.app.config.environment_setup_file}'

    @property
    def object_store(self):
        return self.app.object_store

    @property
    def tmp_dir_creation_statement(self):
        tmp_dir = self.get_destination_configuration("tmp_dir", None)
        try:
            if not tmp_dir or util.asbool(tmp_dir):
                working_directory = self.working_directory
                return f"""$([ ! -e '{working_directory}/tmp' ] || mv '{working_directory}/tmp' '{working_directory}'/tmp.$(date +%Y%m%d-%H%M%S) ; mkdir '{working_directory}/tmp'; echo '{working_directory}/tmp')"""
            else:
                return tmp_dir
        except ValueError:
            # Catch case where tmp_dir is a complex expression and not a boolean value
            return tmp_dir

    def home_directory(self):
        home_target = self.home_target
        return self._target_to_directory(home_target)

    def tmp_directory(self):
        tmp_target = self.tmp_target
        return self._target_to_directory(tmp_target)

    def _target_to_directory(self, target):
        working_directory = self.working_directory
        tmp_dir = self.get_destination_configuration("tmp_dir", None)
        if target is None or (target == "job_tmp_if_explicit" and tmp_dir is None):
            return None
        elif target in ["job_tmp", "job_tmp_if_explicit"]:
            return "$_GALAXY_JOB_TMP_DIR"
        elif target == "shared_home":
            return self.get_destination_configuration("shared_home_dir", None)
        elif target == "job_home":
            return "$_GALAXY_JOB_HOME_DIR"
        elif target == "pwd":
            return os.path.join(working_directory, "working")
        else:
            raise Exception(f"Unknown target type [{target}]")

    def get_tool_provided_job_metadata(self):
        if self.tool_provided_job_metadata is None:
            self.tool_provided_job_metadata = self.tool.tool_provided_metadata(self)
        return self.tool_provided_job_metadata

    def get_dataset_finish_context(self, job_context, output_dataset_assoc):
        meta = {}
        tool_provided_metadata = self.get_tool_provided_job_metadata()
        dataset = output_dataset_assoc.dataset.dataset
        meta = tool_provided_metadata.get_dataset_meta(output_dataset_assoc.name, dataset.id, dataset.uuid)
        if meta:
            return ExpressionContext(meta, job_context)
        return job_context

    def setup_external_metadata(
        self,
        exec_dir=None,
        tmp_dir=None,
        dataset_files_path=None,
        config_root=None,
        config_file=None,
        datatypes_config=None,
        resolve_metadata_dependencies=False,
        set_extension=True,
        **kwds,
    ):
        # extension could still be 'auto' if this is the upload tool.
        job = self.get_job()
        if set_extension:
            for output_dataset_assoc in job.output_datasets:
                if output_dataset_assoc.dataset.ext == "auto":
                    context = self.get_dataset_finish_context({}, output_dataset_assoc)
                    output_dataset_assoc.dataset.extension = context.get("ext", "data")
            self.sa_session.commit()
        if tmp_dir is None:
            # this dir should should relative to the exec_dir
            tmp_dir = self.app.config.new_file_path
        if dataset_files_path is None:
            dataset_files_path = Dataset.file_path
        if config_root is None:
            config_root = self.app.config.root
        if config_file is None:
            config_file = self.app.config.config_file
        if datatypes_config is None:
            datatypes_config = os.path.join(self.working_directory, "metadata", "registry.xml")
            safe_makedirs(os.path.join(self.working_directory, "metadata"))
            self.app.datatypes_registry.to_xml_file(path=datatypes_config)

        inp_data, out_data, out_collections = job.io_dicts(exclude_implicit_outputs=True)

        required_user_object_store_uris = set()
        for out_dataset_instance in out_data.values():
            object_store_id = out_dataset_instance.dataset.object_store_id
            if is_user_object_store(object_store_id):
                required_user_object_store_uris.add(object_store_id)

        job_metadata = os.path.join(self.tool_working_directory, self.tool.provided_metadata_file)
        object_store_conf = serialize_static_object_store_config(self.object_store, required_user_object_store_uris)
        command = self.external_output_metadata.setup_external_metadata(
            out_data,
            out_collections,
            self.sa_session,
            exec_dir=exec_dir,
            tmp_dir=tmp_dir,
            dataset_files_path=dataset_files_path,
            config_root=config_root,
            config_file=config_file,
            datatypes_config=datatypes_config,
            job_metadata=job_metadata,
            provided_metadata_style=self.tool.provided_metadata_style,
            uses_tool_provided_metadata=self.tool.uses_tool_provided_metadata,
            allows_unnamed_outputs=self.tool.allows_unnamed_outputs,
            allows_external_output_paths=self.tool.allows_external_output_paths,
            object_store_conf=object_store_conf,
            tool=self.tool,
            job=job,
            max_metadata_value_size=self.app.config.max_metadata_value_size,
            max_discovered_files=self.app.config.max_discovered_files,
            validate_outputs=self.validate_outputs,
            link_data_only=self.__link_file_check(),
            protection_plan=self.protection_plan_path,
            **kwds,
        )
        if resolve_metadata_dependencies:
            metadata_tool = self.app.toolbox.get_tool("__SET_METADATA__")
            if metadata_tool is not None:
                metadata_tool = self.app.toolbox.materialize_tool(metadata_tool, reason="job_setup")
                # Due to tool shed hacks for migrate and installed tool tests...
                # see (``setup_shed_tools_for_test`` in test/base/driver_util.py).
                dependency_shell_commands = metadata_tool.build_dependency_shell_commands(
                    job_directory=self.working_directory, metadata=True
                )
                if dependency_shell_commands:
                    dependency_shell_commands = "; ".join(dependency_shell_commands)
                    command = f"{dependency_shell_commands}; {command}"
        return command

    def check_for_entry_points(self, check_already_configured: bool = True) -> bool:
        if self.tool and not self.tool.produces_entry_points:
            return True

        job = self.get_job()
        if check_already_configured and job.all_entry_points_configured:
            return True

        working_directory = self.working_directory
        container_runtime_path = os.path.join(working_directory, "container_runtime.json")
        if os.path.exists(container_runtime_path):
            with open(container_runtime_path) as f:
                try:
                    container_runtime = json.load(f)
                except ValueError:
                    # File exists, but is not fully populated yet
                    return False
            log.debug(f"found container runtime {container_runtime}")
            self.app.interactivetool_manager.configure_entry_points(job, container_runtime)
            return True
        container_exception_path = os.path.join(working_directory, "container_monitor_exception.txt")
        if os.path.exists(container_exception_path):
            with open(container_exception_path) as fh:
                exception_string = fh.read()
            error_message = "Monitoring interactive tool entry point failed"
            log.error(f"Monitoring interactive tool entry point for job {self.job_id} failed: {exception_string}")
            self.fail(error_message)
            # local job runner uses return value to determine if we're done polling
            return True
        return False

    def container_monitor_command(self, container, **kwds):
        if (
            not container
            or not self.tool.produces_entry_points
            or not self.get_destination_configuration("container_monitor", True)
        ):
            return None

        exec_dir = kwds.get("exec_dir", os.path.abspath(os.getcwd()))
        monitor_command = self.get_destination_configuration("container_monitor_command")
        get_ip_method = self.get_destination_configuration("container_monitor_get_ip_method")
        work_dir = self.working_directory
        configs_dir = ensure_configs_directory(work_dir)
        container_config = os.path.join(configs_dir, "container_config.json")
        self.extra_filenames.append(container_config)

        # What should be done with the result... 'file' or 'callback'
        result = self.get_destination_configuration("container_monitor_result", "file")
        galaxy_url = self.galaxy_url
        container_config_dict = {
            "container_name": container.container_name,
            "container_type": container.container_type,
            "connection_configuration": container.connection_configuration,
        }
        if result == "callback":
            job_id = self.job_id
            encoded_job_id = self.app.security.encode_id(job_id)
            job_key = self.app.security.encode_id(job_id, kind="jobs_files")
            endpoint_base = "%s/api/jobs/%s/ports?job_key=%s"
            callback_url = endpoint_base % (galaxy_url, encoded_job_id, job_key)
            container_config_dict["callback_url"] = callback_url

        if get_ip_method:
            assert get_ip_method.startswith("command:"), f"Unsupported get_ip_method: {get_ip_method}"
            container_config_dict["get_ip_method"] = get_ip_method

        with open(container_config, "w") as f:
            json.dump(container_config_dict, f)

        if not monitor_command:
            _monitor_py = shlex.quote(os.path.join(exec_dir, "lib/galaxy_ext/container_monitor/monitor.py"))
            monitor_command = f"python {_monitor_py}"
        return f"({monitor_command} &); sleep 1 "

    @property
    def user(self):
        job = self.get_job()
        if user_email := job.get_user_email():
            return user_email
        elif job.galaxy_session is not None:
            return f"anonymous@{job.galaxy_session.remote_addr.split()[-1]}"
        else:
            return "anonymous@unknown"

    def __update_output(
        self, job: Job, hda: "HistoryDatasetAssociation | LibraryDatasetDatasetAssociation", clean_only: bool = False
    ):
        """Handle writing outputs to the object store.

        This should be called regardless of whether the job was failed or not so
        that writing of partial results happens and so that the object store is
        cleaned up if the dataset has been purged.
        """
        dataset = hda.dataset
        assert dataset is not None
        dataset.set_total_size()
        if not isinstance(hda, LibraryDatasetDatasetAssociation):
            purged = dataset.purged
            if not purged and not clean_only:
                self.object_store.update_from_file(dataset, create=True)
            else:
                # If the dataset is purged and Galaxy is configured to write directly
                # to the object store from jobs - be sure that file is cleaned up. This
                # is a bit of hack - our object store abstractions would be stronger
                # and more consistent if tools weren't writing there directly.
                try:
                    dataset.full_delete(user=hda.user)
                except ObjectNotFound:
                    pass

    def _ensure_outputs_in_job_directory(self, job: Job) -> None:
        """Reject outputs and ``from_work_dir`` sources that resolve outside the job directory."""
        for dataset_path in self.job_io.get_output_fnames():
            if dataset_path.false_path:
                ensure_job_path_in_job_directory(dataset_path.false_path, self.working_directory)
        # Only check existence, the file is writable by the tool.
        if os.path.lexists(rejected_work_dir_outputs_file(self.working_directory)):
            raise OutputCollectionSecurityError(
                "The job script refused to collect a from_work_dir output "
                "that does not resolve to a path inside the job directory."
            )
        if not self.tool:
            return
        for dataset_assoc in job.output_datasets + job.output_library_datasets:
            output = self.tool.find_output_def(dataset_assoc.name)
            dataset = dataset_assoc.dataset.dataset
            if not output or not output.from_work_dir or not dataset or dataset.purged:
                continue
            source = os.path.join(self.tool_working_directory, output.from_work_dir)
            for path in glob.glob(escape_preserving_wildcards(source, glob.escape)):
                ensure_job_path_in_job_directory(path, self.working_directory)

    def _move_working_directory_output(self, dataset_path: DatasetPath) -> None:
        false_path = dataset_path.false_path
        assert false_path
        ensure_job_path_in_job_directory(false_path, self.working_directory)
        if os.path.islink(false_path):
            # Copy the target, the link itself would dangle once the job directory is cleaned up.
            shutil.copyfile(false_path, dataset_path.real_path)
        else:
            shutil.move(false_path, dataset_path.real_path)

    def __link_file_check(self):
        """outputs_to_working_directory breaks library uploads where data is
        linked.  This method is a hack that solves that problem, but is
        specific to the upload tool and relies on an injected job param.  This
        method should be removed ASAP and replaced with some properly generic
        and stateful way of determining link-only datasets. -nate
        """
        if self.tool and self.tool.id == "upload1":
            job = self.get_job()
            param_dict = self.tool.get_param_values(job)
            return param_dict.get("link_data_only") == "link_to_files"
        else:
            # The tool is unavailable, we try to move the outputs.
            return False

    def change_ownership_for_run(self):
        job = self.get_job()
        external_chown_script = self.get_destination_configuration("external_chown_script", None)
        if job.user is not None and external_chown_script:
            ret = external_chown(
                self.working_directory, self.user_system_pwent, external_chown_script, description="working directory"
            )
            if not ret:
                os.chmod(self.working_directory, RWXRWXRWX)

    def reclaim_ownership(self):
        job = self.get_job()
        external_chown_script = self.get_destination_configuration("external_chown_script", None)
        if job.user is not None and external_chown_script:
            external_chown(
                self.working_directory, self.galaxy_system_pwent, external_chown_script, description="working directory"
            )

    @property
    def user_system_pwent(self):
        if self.__user_system_pwent is None:
            job = self.get_job()
            self.__user_system_pwent = job.user.system_user_pwent(
                self.get_destination_configuration("real_system_username", self.app.config.real_system_username)
            )
        return self.__user_system_pwent

    @property
    def galaxy_system_pwent(self):
        if self.__galaxy_system_pwent is None:
            self.__galaxy_system_pwent = pwd.getpwuid(os.getuid())
        return self.__galaxy_system_pwent

    def get_output_destination(self, output_path):
        """
        Destination for outputs marked as from_work_dir. This is the normal case,
        just copy these files directly to the ultimate destination.
        """
        return output_path

    @property
    def requires_setting_metadata(self):
        if self.tool:
            return self.tool.requires_setting_metadata
        return False

    def _report_error(self):
        job = self.get_job()
        tool = self.tool
        if tool is None and (toolbox := self.app.toolbox_or_none) is not None:
            tool = toolbox.tool_for_job(job, check_access=False)
        for dataset in job.output_datasets:
            self.app.error_reports.default_error_plugin.submit_report(dataset, job, tool, user_submission=False)

    def set_container(self, container):
        if container:
            cont = model.JobContainerAssociation(
                job=self.get_job(),
                container_type=container.container_type,
                container_name=container.container_name,
                container_info=container.container_info,
            )
            self.sa_session.add(cont)
            self.sa_session.commit()


class JobWrapper(MinimalJobWrapper):
    def __init__(self, job: Job, queue: "BaseJobHandlerQueue", use_persisted_destination: bool = False) -> None:
        self.queue = queue
        app = self.queue.app
        self.job_runner_mapper = JobRunnerMapper(self, self.queue.dispatcher.url_to_destination, app.job_config)
        tool = app.toolbox.tool_for_job(job, exact=True, check_access=False)
        super().__init__(
            job,
            app=app,
            use_persisted_destination=use_persisted_destination,
            tool=tool,
        )

    @property
    def job_destination(self) -> JobDestination:
        """Return the JobDestination that this job will use to run.  This will
        either be a configured destination, a randomly selected destination if
        the configured destination was a tag, or a dynamically generated
        destination from the dynamic runner.

        Calling this method for the first time causes the dynamic runner to do
        its calculation, if any.

        :returns: ``JobDestination``
        """
        return self.job_runner_mapper.get_job_destination(self.params)

    def set_job_destination(
        self,
        job_destination: JobDestination,
        external_id: str | None = None,
        flush: bool = True,
        job: Job | None = None,
    ) -> None:
        """
        Persist job destination params in the database for recovery.

        self.job_destination is not used because a runner may choose to rewrite
        parts of the destination (e.g. the params).
        """
        if job is None:
            job = self.get_job()
        log.debug(f"({job.id}) Persisting job destination (destination id: {job_destination.id})")
        job.destination_id = job_destination.id
        job.destination_params = self.app.job_config.destination_params_to_persist(job_destination)
        job.job_runner_name = job_destination.runner
        job.job_runner_external_id = external_id
        self.sa_session.add(job)
        if flush:
            self.sa_session.commit()

    def set_cached_job_destination(self, job_destination: JobDestination) -> JobDestination:
        return self.job_runner_mapper.cache_job_destination(job_destination)


class TaskWrapper(JobWrapper):
    """
    Extension of JobWrapper intended for running tasks.
    Should be refactored into a generalized executable unit wrapper parent, then jobs and tasks.
    """

    # Abstract this to be more useful for running tasks that *don't* necessarily compose a job.

    is_task = True

    def __init__(self, task: Task, queue: "BaseJobHandlerQueue") -> None:
        self.task_id = task.id
        super().__init__(task.job, queue)
        self.prepare_input_files_cmds = (
            [task.prepare_input_files_cmd] if task.prepare_input_files_cmd is not None else None
        )
        self.status = task.states.NEW

    def can_split(self):
        # Should the job handler split this job up? TaskWrapper should
        # always return False as the job has already been split.
        return False

    def get_task(self):
        return self.sa_session.get(Task, self.task_id)

    def get_id_tag(self):
        # For compatibility with drmaa job runner and TaskWrapper, instead of using job_id directly
        return self.get_task().get_id_tag()

    def prepare(self, compute_environment=None, protection_destination=None):
        """
        Prepare the job to run by creating the working directory and the
        config files.

        Tasks don't check ``protection_destination``: jobs split into tasks can't decrypt protected inputs.
        """
        # Restore parameters from the database
        job = self._load_job()
        task = self.get_task()

        # DBTODO New method for generating command line for a task?

        tool_evaluator = self._get_tool_evaluator(job)
        compute_environment = compute_environment or self.default_compute_environment(job)
        tool_evaluator.set_compute_environment(compute_environment)

        self.sa_session.commit()

        if not self.remote_command_line:
            (
                self.command_line,
                self.version_command_line,
                extra_filenames,
                self.environment_variables,
                *_,
            ) = tool_evaluator.build()
            self.extra_filenames.extend(extra_filenames)

        # Ensure galaxy_lib_dir is set in case there are any later chdirs
        self.galaxy_lib_dir  # noqa: B018

        # We need command_line persisted to the db in order for Galaxy to re-queue the job
        # if the server was stopped and restarted before the job finished
        task.command_line = self.command_line
        self.sa_session.add(task)
        self.sa_session.commit()

        self.status = "prepared"
        return self.extra_filenames

    def fail(
        self,
        message,
        exception=False,
        tool_stdout="",
        tool_stderr="",
        exit_code=None,
        job_stdout=None,
        job_stderr=None,
        job_metrics_directory=None,
    ):
        log.error(f"TaskWrapper Failure {message}")
        self.status = "error"
        super().fail(
            message,
            exception=exception,
            tool_stdout=tool_stdout,
            tool_stderr=tool_stderr,
            exit_code=exit_code,
            job_stdout=job_stdout,
            job_stderr=job_stderr,
            job_metrics_directory=job_metrics_directory,
        )
        # How do we want to handle task failure?  Fail the job and let it clean up?

    def change_state(self, state, info=False, flush=True, job=None):
        task = self.get_task()
        self.sa_session.refresh(task)
        if info:
            task.info = info
        task.state = state
        self.sa_session.add(task)
        self.sa_session.commit()

    def get_state(self):
        task = self.get_task()
        self.sa_session.refresh(task)
        return task.state

    def get_exit_code(self):
        task = self.get_task()
        self.sa_session.refresh(task)
        return task.exit_code

    def set_runner(self, runner_url, external_id):
        task = self.get_task()
        self.sa_session.refresh(task)
        task.task_runner_name = runner_url
        task.task_runner_external_id = external_id
        # DBTODO Check task job_runner_stuff
        self.sa_session.add(task)
        self.sa_session.commit()

    def finish(self, stdout: str, stderr: str, tool_exit_code: int | None = None, **kwds):  # type: ignore[override]
        # DBTODO integrate previous finish logic.
        # Simple finish for tasks.  Just set the flag OK.
        """
        Called to indicate that the associated command has been run. Updates
        the output datasets based on stderr and stdout from the command, and
        the contents of the output files.
        """

        # This may have ended too soon
        log.debug(
            "task %s for job %d ended; exit code: %d",
            self.task_id,
            self.job_id,
            tool_exit_code if tool_exit_code is not None else -256,
        )
        # default post job setup_external_metadata
        task = self.get_task()
        # if the job was deleted, don't finish it
        if task.state == task.states.DELETED:
            # Job was deleted by an administrator
            delete_files = self.cleanup_job in ("always", "onsuccess")
            self.cleanup(delete_files=delete_files)
            return
        elif task.state == task.states.ERROR:
            self.fail(task.info)
            return

        # Check what the tool returned. If the stdout or stderr matched
        # regular expressions that indicate errors, then set an error.
        # The same goes if the tool's exit code was in a given range.
        if self.check_tool_output(stdout, stderr, tool_exit_code=tool_exit_code, job=task) == DETECTED_JOB_STATE.OK:
            task.state = task.states.OK
        else:
            task.state = task.states.ERROR

        # Save stdout and stderr
        task.set_streams(stdout, stderr, store_tool_output=self.protection.stores_tool_output)
        self._collect_metrics(task)
        task.exit_code = tool_exit_code
        task.command_line = self.command_line
        self.sa_session.commit()

    def cleanup(self, delete_files=True):
        # There is no task cleanup.  The job cleans up for all tasks.
        pass

    def get_command_line(self):
        return self.command_line

    def get_output_file_id(self, file):
        # There is no permanent output file for tasks.
        return None

    def get_tool_provided_job_metadata(self):
        # DBTODO Handle this as applicable for tasks.
        return None

    def get_dataset_finish_context(self, job_context, dataset):
        # Handled at the parent job level.  Do nothing here.
        pass

    def setup_external_metadata(
        self,
        exec_dir=None,
        tmp_dir=None,
        dataset_files_path=None,
        config_root=None,
        config_file=None,
        datatypes_config=None,
        set_extension=True,
        **kwds,
    ):
        # There is no metadata setting for tasks.  This is handled after the merge, at the job level.
        return ""

    def get_output_destination(self, output_path):
        """
        Destination for outputs marked as from_work_dir. These must be copied with
        the same basename as the path for the ultimate output destination. This is
        required in the task case so they can be merged.
        """
        return os.path.join(self.working_directory, os.path.basename(output_path))

    def _create_working_directory(self, job):
        task = self.get_task()
        working_directory = task.working_directory
        safe_makedirs(working_directory)
        return working_directory


class JobQueueI:
    @abc.abstractmethod
    def put(self, *args, **kwargs): ...

    @abc.abstractmethod
    def shutdown(self): ...


class NoopQueue(JobQueueI):
    """
    Implements the JobQueueI interface but does nothing
    """

    def put(self, *args, **kwargs):
        return

    def shutdown(self):
        return


__all__ = (
    "JobDestination",
    "NoopQueue",
    "JobToolConfiguration",
    "JobConfiguration",
    "JobWrapper",
    "TaskWrapper",
    "TOOL_PROVIDED_JOB_METADATA_FILE",
)
