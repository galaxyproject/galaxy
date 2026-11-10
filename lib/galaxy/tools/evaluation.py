import json
import logging
import os
import re
import shlex
import string
import tempfile
from collections.abc import Callable
from datetime import datetime
from typing import (
    Any,
    Literal,
    TYPE_CHECKING,
)

from boltons.iterutils import remap
from cwl_utils.errors import WorkflowException
from packaging.version import Version

from galaxy import model
from galaxy.authnz.util import provider_name_to_backend
from galaxy.exceptions import RequestParameterInvalidException
from galaxy.files import ProvidesFileSourcesUserContext
from galaxy.job_execution.compute_environment import ComputeEnvironment
from galaxy.job_execution.datasets import DeferrableObjectsT
from galaxy.job_execution.setup import ensure_configs_directory
from galaxy.managers.credentials import UserCredentialsEnvironmentBuilder
from galaxy.model import (
    InpDataDictT,
    OutCollectionsDictT,
    OutDataDictT,
)
from galaxy.model.deferred import (
    materialize_collection_input,
    materializer_factory,
)
from galaxy.model.none_like import NoneDataset
from galaxy.security.object_wrapper import wrap_with_safe_string
from galaxy.structured_app import (
    BasicSharedApp,
    MinimalManagerApp,
    MinimalToolApp,
    StructuredApp,
)
from galaxy.tool_util.data import TabularToolDataTable
from galaxy.tool_util.parameters import JobInternalToolState
from galaxy.tool_util.parameters.convert import (
    reference_data_runtime_json,
    runtimeify,
)
from galaxy.tool_util.parser.output_objects import ToolOutput
from galaxy.tool_util_models.parameters import ToolParameterBundleModel
from galaxy.tool_util_models.tool_source import (
    FileSourceConfigFile,
    InputConfigFile,
    TemplateConfigFile,
    XmlTemplateConfigFile,
    YamlTemplateConfigFile,
)
from galaxy.tools.expressions import (
    do_eval,
    expression_error_message,
    ExpressionTemplateError,
    ExpressionWorkerError,
)
from galaxy.tools.job_parameters import (
    CHROM_INFO,
    is_element_identifier_parameter,
)
from galaxy.tools.output_planning import determine_output_format
from galaxy.tools.parameters import (
    visit_input_values,
    wrapped_json,
)
from galaxy.tools.parameters.basic import (
    ColumnListParameter,
    DataCollectionToolParameter,
    DataToolParameter,
    ReferenceDataToolParameter,
    SelectToolParameter,
)
from galaxy.tools.parameters.grouping import (
    Conditional,
    Repeat,
    Section,
)
from galaxy.tools.runtime import (
    setup_for_reference_data,
    setup_for_runtimeify,
)
from galaxy.tools.wrappers import (
    DatasetCollectionWrapper,
    DatasetFilenameWrapper,
    DatasetListWrapper,
    ElementIdentifierMapper,
    InputValueWrapper,
    RawObjectWrapper,
    SelectToolParameterWrapper,
    ToolParameterValueWrapper,
)
from galaxy.util import (
    find_instance_nested,
    in_directory,
    listify,
    RW_R__R__,
    safe_makedirs,
    unicodify,
)
from galaxy.util.path import StrPath
from galaxy.util.template import (
    fill_template,
    InputNotFoundSyntaxError,
)
from galaxy.util.tree_dict import TreeDict
from galaxy.work.context import WorkRequestContext

if TYPE_CHECKING:
    from galaxy.tools import Tool

log = logging.getLogger(__name__)

# Name of the staged output parameter JSON in the job's configs directory.
OUTPUT_PARAMETER_JSON_NAME = "galaxy_output_parameters.json"


class ToolErrorLog:
    def __init__(self):
        self.error_stack = []
        self.max_errors = 100

    def add_error(self, file, phase, exception):
        self.error_stack.insert(
            0, {"file": file, "time": str(datetime.now()), "phase": phase, "error": unicodify(exception)}
        )
        if len(self.error_stack) > self.max_errors:
            self.error_stack.pop()


global_tool_errors = ToolErrorLog()


class ToolTemplatingException(Exception):
    def __init__(self, *args: object, tool_id: str | None, tool_version: str, is_latest: bool) -> None:
        super().__init__(*args)
        self.tool_id = tool_id
        self.tool_version = tool_version
        self.is_latest = is_latest


_GROUP_STATE_KEYS = frozenset(("__index__", "__current_case__"))


def _is_not_group_state_key(path, key, value) -> bool:
    """``remap`` visitor dropping repeat ``__index__`` and conditional ``__current_case__`` keys."""
    return key not in _GROUP_STATE_KEYS


def _reports_expression_error(exc: Exception, tool: "Tool") -> bool:
    """Whether a failed JavaScript expression is reported to the user with its error message.

    The message can quote values from the job's inputs, including dataset paths, so outside
    user-defined tools it is only shown where users may see dataset paths anyway.
    """
    if not isinstance(exc, WorkflowException) or isinstance(exc.__cause__, ExpressionWorkerError):
        return False
    return tool.tool_type == "user_defined" or tool.app.config.expose_dataset_path


def global_tool_logs(func, config_file: StrPath | None, action_str: str, tool: "Tool"):
    try:
        return func()
    except Exception as e:
        # capture and log parsing errors
        global_tool_errors.add_error(config_file, action_str, e)
        if isinstance(e, ExpressionTemplateError):
            # The job runner reports these to the user as they are; wrapping would hide the message.
            raise
        if _reports_expression_error(e, tool):
            raise ExpressionTemplateError(
                f"Error occurred while {action_str.lower()} for tool '{tool.id}': {expression_error_message(e)}"
            ) from e
        raise ToolTemplatingException(
            f"Error occurred while {action_str.lower()} for tool '{tool.id}'",
            tool_id=tool.id,
            tool_version=tool.version,
            is_latest=tool.is_latest_version,
        ) from e


def _check_materialized(materialized_objects: dict[str, DeferrableObjectsT]) -> None:
    """Fail the job if a deferred input could not be materialized."""
    for value in materialized_objects.values():
        for item in value if isinstance(value, list) else [value]:
            dataset_instances = [item] if isinstance(item, model.DatasetInstance) else item.dataset_instances
            for dataset_instance in dataset_instances:
                if dataset_instance.dataset and dataset_instance.dataset.state == model.Dataset.states.ERROR:
                    raise Exception(dataset_instance.info or "Failed to materialize deferred input dataset")


class ToolEvaluator:
    """An abstraction linking together a tool and a job runtime to evaluate
    tool inputs in an isolated, testable manner.
    """

    app: MinimalToolApp
    job: model.Job
    materialize_datasets: bool = True
    param_dict_style = "regular"

    def __init__(self, app: MinimalToolApp, tool: "Tool", job, local_working_directory):
        self.app = app
        self.job = job
        self.tool = tool
        self.local_working_directory = local_working_directory
        self.file_sources_dict: dict[str, Any] = {}
        self.param_dict: dict[str, Any] = {}
        self.extra_filenames: list[str] = []
        self.environment_variables: list[dict[str, str]] = []
        self.version_command_line: str | None = None
        self.command_line: str | None = None
        self.interactivetools: list[dict[str, Any]] = []
        self.consumes_names = False
        self.consumes_identifiers = False
        self.use_cached_job = False
        self.out_data: OutDataDictT = {}
        self.output_parameter_json_copy: tuple[str, str] | None = None

    def set_compute_environment(self, compute_environment: ComputeEnvironment, get_special: Callable | None = None):
        """
        Setup the compute environment and established the outline of the param_dict
        for evaluating command and config cheetah templates.
        """
        self.compute_environment = compute_environment

        job = self.job
        incoming = {p.name: p.value for p in job.parameters}
        incoming = self.tool.params_from_strings(incoming)
        if "__use_cached_job__" in incoming:
            self.use_cached_job = bool(incoming["__use_cached_job__"])
        incoming = self._template_job_parameters(incoming)

        self.file_sources_dict = compute_environment.get_file_sources_dict()

        # Full parameter validation
        self._validate_incoming(incoming)

        # Restore input / output data lists
        inp_data, out_data, out_collections = job.io_dicts()
        self.out_data = out_data

        # collect deferred datasets and collections.
        deferred_objects = self._deferred_objects(inp_data, incoming)

        # materialize deferred datasets
        materialized_objects = self._materialize_objects(deferred_objects, self.local_working_directory)
        self.compute_environment.materialized_objects = materialized_objects

        # replace materialized objects back into tool input parameters
        self._replaced_deferred_objects(inp_data, incoming, materialized_objects)

        # late update of format_source outputs
        self._eval_format_source(job, inp_data, out_data)

        if self.param_dict_style == "regular":
            if get_special:
                special = get_special()
                if special:
                    out_data["output_file"] = special

            # These can be passed on the command line if wanted as $__user_*__

            incoming.update(model.User.user_template_environment(self._user))

            # Build params, done before hook so hook can use
            self.param_dict = self.build_param_dict(
                incoming,
                inp_data,
                out_data,
                output_collections=out_collections,
            )
            self.execute_tool_hooks(inp_data=inp_data, out_data=out_data, incoming=incoming)

        else:
            tool_state: JobInternalToolState | None = None
            if job.tool_state:
                tool_state = JobInternalToolState(job.tool_state)
            self.param_dict = self.build_param_dict(
                incoming,
                inp_data,
                out_data,
                output_collections=out_collections,
                validated_tool_state=tool_state,
            )

    def _template_job_parameters(self, incoming: dict) -> dict:
        """Keep the job parameters that are tool inputs or that the tool's templates read."""
        tool = self.tool
        if tool.keeps_undeclared_job_parameters:
            return incoming
        # Job parameters are keyed by top-level input name. params_from_strings rebuilt the
        # values of conditionals, sections and repeats from their declared inputs.
        template_parameters = {}
        other_parameters = []
        for name, value in incoming.items():
            if name in tool.inputs or name in tool.template_job_parameters or is_element_identifier_parameter(name):
                template_parameters[name] = value
            else:
                other_parameters.append(name)
        if other_parameters:
            log.debug(
                "Job parameters %s of tool '%s' are not tool inputs, not passing them to the templates.",
                other_parameters,
                tool.id,
            )
        return template_parameters

    def execute_tool_hooks(self, inp_data: InpDataDictT, out_data: OutDataDictT, incoming):
        # Certain tools require tasks to be completed prior to job execution
        # ( this used to be performed in the "exec_before_job" hook, but hooks are deprecated ).
        self.tool.exec_before_job(self.app, inp_data, out_data, self.param_dict)
        # Run the before queue ("exec_before_job") hook
        self.tool.call_hook(
            "exec_before_job", self.app, inp_data=inp_data, out_data=out_data, tool=self.tool, param_dict=incoming
        )

    def build_param_dict(
        self,
        incoming,
        input_datasets: InpDataDictT,
        output_datasets: OutDataDictT,
        output_collections: OutCollectionsDictT,
        validated_tool_state: JobInternalToolState | None = None,
    ):
        """
        Build the dictionary of parameters for substituting into the command
        line. Each value is wrapped in a `InputValueWrapper`, which allows
        all the attributes of the value to be used in the template, *but*
        when the __str__ method is called it actually calls the
        `to_param_dict_string` method of the associated input.
        """
        compute_environment = self.compute_environment
        job_working_directory = compute_environment.working_directory()

        param_dict = TreeDict(self.param_dict)

        param_dict["__datatypes_config__"] = param_dict["GALAXY_DATATYPES_CONF_FILE"] = os.path.join(
            compute_environment.config_directory(), "registry.xml"
        )
        if self._history:
            param_dict["__history_id__"] = self.app.security.encode_id(self._history.id)
        param_dict["__galaxy_url__"] = self.compute_environment.galaxy_url()
        # All parameters go into the param_dict
        param_dict.update(incoming)
        # Template macros are tool text that is not sanitized, so they take precedence over job parameters.
        param_dict.update(self.tool.template_macro_params)

        self.__populate_wrappers(param_dict, input_datasets, job_working_directory)
        self.__populate_input_dataset_wrappers(param_dict, input_datasets)
        self.__populate_output_dataset_wrappers(param_dict, output_datasets, job_working_directory)
        self.__populate_output_collection_wrappers(param_dict, output_collections, job_working_directory)
        self.__populate_unstructured_path_rewrites(param_dict)
        # Call param dict sanitizer, before non-job params are added, as we don't want to sanitize filenames.
        self.__sanitize_param_dict(param_dict)
        # Parameters added after this line are not sanitized
        self.__populate_non_job_params(param_dict)

        # MinimalJobWrapper.__prepare_upload_paramfile copies the paramfile to the job's configs directory
        # so we should use it (otherwise the upload tool does not work in real user setups)
        if self.job.tool_id == "upload1":
            param_dict["paramfile"] = os.path.join(compute_environment.config_directory(), "upload_params.json")

        if "input" not in param_dict.data:

            def input():
                raise InputNotFoundSyntaxError(
                    "Unbound variable 'input'."
                )  # Don't let $input hang Python evaluation process.

            param_dict.data["input"] = input

        # Return the dictionary of parameters without injected parameters
        return param_dict.clean_copy()

    def _materialize_objects(
        self, deferred_objects: dict[str, DeferrableObjectsT], job_working_directory: str
    ) -> dict[str, DeferrableObjectsT]:
        if not self.materialize_datasets:
            return {}

        undeferred_objects: dict[str, DeferrableObjectsT] = {}
        transient_directory = os.path.join(job_working_directory, "inputs")
        safe_makedirs(transient_directory)
        user_context = ProvidesFileSourcesUserContext(
            WorkRequestContext(app=self.app, user=self._user, history=self._history)
        )
        dataset_materializer = materializer_factory(
            False,  # unattached to a session.
            transient_directory=transient_directory,
            file_sources=self.app.file_sources,
            user_context=user_context,
            datatypes_registry=self.app.datatypes_registry,
        )
        for key, value in deferred_objects.items():
            if isinstance(value, model.DatasetInstance):
                if value.state != model.Dataset.states.DEFERRED:
                    continue

                assert isinstance(value, (model.HistoryDatasetAssociation, model.LibraryDatasetDatasetAssociation))
                undeferred = dataset_materializer.ensure_materialized(value)
                undeferred_objects[key] = undeferred
            elif isinstance(value, list):
                undeferred_list: list[
                    model.DatasetInstance | model.HistoryDatasetCollectionAssociation | model.DatasetCollectionElement
                ] = []
                for potentially_deferred in value:
                    if isinstance(potentially_deferred, model.DatasetInstance):
                        if potentially_deferred.state != model.Dataset.states.DEFERRED:
                            undeferred_list.append(potentially_deferred)
                        else:
                            assert isinstance(
                                potentially_deferred,
                                (model.HistoryDatasetAssociation, model.LibraryDatasetDatasetAssociation),
                            )
                            undeferred = dataset_materializer.ensure_materialized(potentially_deferred)
                            undeferred_list.append(undeferred)
                    elif isinstance(
                        potentially_deferred,
                        (model.HistoryDatasetCollectionAssociation, model.DatasetCollectionElement),
                    ):
                        undeferred_collection = materialize_collection_input(potentially_deferred, dataset_materializer)
                        undeferred_list.append(undeferred_collection)
                undeferred_objects[key] = undeferred_list
            else:
                undeferred_collection = materialize_collection_input(value, dataset_materializer)
                undeferred_objects[key] = undeferred_collection

        _check_materialized(undeferred_objects)
        return undeferred_objects

    def _eval_format_source(
        self,
        job: model.Job,
        inp_data: dict[str, model.DatasetInstance | None],
        out_data: dict[str, model.DatasetInstance],
    ):
        for output_name, output in out_data.items():
            if (
                (tool_output := self.tool.outputs.get(output_name))
                and isinstance(tool_output, ToolOutput)
                and (tool_output.format_source or tool_output.change_format)
                and output.extension == "expression.json"
            ):
                input_collections = {jtidca.name: jtidca.dataset_collection for jtidca in job.input_dataset_collections}
                ext = determine_output_format(tool_output, self.param_dict, inp_data, input_collections, None)
                if ext:
                    output.extension = ext

    def _replaced_deferred_objects(
        self,
        inp_data: dict[str, model.DatasetInstance | None],
        incoming: dict,
        materalized_objects: dict[str, DeferrableObjectsT],
    ):
        for key, value in materalized_objects.items():
            if isinstance(value, model.DatasetInstance):
                inp_data[key] = value

        def replace_deferred(input, value, context, prefixed_name=None, **kwargs):
            if prefixed_name in materalized_objects:
                return materalized_objects[prefixed_name]

        visit_input_values(self.tool.inputs, incoming, replace_deferred)

    def _validate_incoming(self, incoming: dict):
        request_context = WorkRequestContext(
            app=self.app, user=self._user, history=self._history, galaxy_session=self.job.galaxy_session
        )

        def validate_inputs(input, value, context, **kwargs):
            value = input.from_json(value, request_context, context)
            input.validate(value, request_context)
            if isinstance(input, ColumnListParameter):
                # A column selected by its option label is evaluated as the column number.
                return value

        visit_input_values(self.tool.inputs, incoming, validate_inputs)

    def _deferred_objects(
        self,
        input_datasets: InpDataDictT,
        incoming: dict,
    ) -> dict[str, DeferrableObjectsT]:
        """Collect deferred objects required for execution.

        Walk input datasets and collections and find inputs that need to be materialized.
        """
        deferred_objects: dict[str, DeferrableObjectsT] = {}
        # Deferred inputs the tool consumes as URIs (``allow_uri_if_protocol``).
        uri_inputs: set[str] = set()

        def find_deferred_collections(input, value, context, prefixed_name=None, **kwargs):
            if (
                isinstance(value, (model.HistoryDatasetCollectionAssociation, model.DatasetCollectionElement))
                and value.has_deferred_data
            ):
                deferred_objects[prefixed_name] = value

        def find_deferred_datasets(input, value, context, prefixed_name=None, **kwargs):
            if isinstance(input, DataToolParameter):
                if isinstance(value, model.DatasetInstance) and value.state == model.Dataset.states.DEFERRED:
                    if self._should_materialize_deferred_input(input, value):
                        deferred_objects[prefixed_name] = value
                    else:
                        uri_inputs.add(prefixed_name)
                elif isinstance(value, list):
                    # handle single list reduction as a collection input
                    if (
                        value
                        and len(value) == 1
                        and isinstance(
                            value[0], (model.HistoryDatasetCollectionAssociation, model.DatasetCollectionElement)
                        )
                    ):
                        deferred_objects[prefixed_name] = value
                        return

                    for v in value:
                        if self._should_materialize_deferred_input(input, v):
                            deferred_objects[prefixed_name] = value
                            break

        visit_input_values(self.tool.inputs, incoming, find_deferred_datasets)
        visit_input_values(self.tool.inputs, incoming, find_deferred_collections)

        # now place the the inputX datasets hacked in for multiple inputs into the deferred
        # object array also. This is so messy. I think in this case - we only need these for
        # Pulsar staging up which uses the hackier input_datasets flat dict.
        for key, value in input_datasets.items():
            if (
                key not in deferred_objects
                and key not in uri_inputs
                and value is not None
                and value.state == model.Dataset.states.DEFERRED
            ):
                if self._should_materialize_deferred_input(self.tool.inputs.get(key), value):
                    deferred_objects[key] = value

        return deferred_objects

    def _should_materialize_deferred_input(self, deferred_input: Any, input_value: DeferrableObjectsT) -> bool:
        """
        We can skip materializing some deferred datasets if the input can work with URIs that are prefixed
        with a known prefix set in `allow_uri_if_protocol`.
        """
        if isinstance(deferred_input, DataToolParameter) and isinstance(input_value, model.DatasetInstance):
            source_uri = input_value.deferred_source_uri or ""
            for prefix in deferred_input.allow_uri_if_protocol:
                if prefix == "*" or source_uri.startswith(prefix):
                    return False
        return True

    def __walk_inputs(self, inputs, input_values, func):
        def do_walk(inputs, input_values):
            """
            Wraps parameters as neccesary.
            """
            for input in inputs.values():
                if isinstance(input, Repeat):
                    for d in input_values[input.name]:
                        do_walk(input.inputs, d)
                elif isinstance(input, Conditional):
                    values = input_values[input.name]
                    current = values["__current_case__"]
                    func(values, input.test_param)
                    do_walk(input.cases[current].inputs, values)
                elif isinstance(input, Section):
                    values = input_values[input.name]
                    do_walk(input.inputs, values)
                else:
                    func(input_values, input)

        do_walk(inputs, input_values)

    def __populate_wrappers(self, param_dict, input_datasets, job_working_directory):

        element_identifier_mapper = ElementIdentifierMapper(input_datasets)

        def wrap_input(input_values, input):
            value = input_values[input.name]
            if isinstance(input, DataToolParameter) and input.multiple:
                dataset_instances = DatasetListWrapper.to_dataset_instances(value)
                input_values[input.name] = DatasetListWrapper(
                    job_working_directory,
                    dataset_instances,
                    compute_environment=self.compute_environment,
                    datatypes_registry=self.app.datatypes_registry,
                    tool=self.tool,
                    name=input.name,
                    formats=input.formats,
                    tool_evaluator=self,
                )

            elif isinstance(input, DataToolParameter):
                dataset = input_values[input.name]
                element_identifier = element_identifier_mapper.identifier(dataset, param_dict)
                input_values[input.name] = DatasetFilenameWrapper(
                    dataset=dataset,
                    datatypes_registry=self.app.datatypes_registry,
                    tool=self.tool,
                    name=input.name,
                    compute_environment=self.compute_environment,
                    identifier=element_identifier,
                    formats=input.formats,
                    tool_evaluator=self,
                )
            elif isinstance(input, DataCollectionToolParameter):
                dataset_collection = value
                wrapper = DatasetCollectionWrapper(
                    job_working_directory=job_working_directory,
                    has_collection=dataset_collection,
                    datatypes_registry=self.app.datatypes_registry,
                    compute_environment=self.compute_environment,
                    tool=self.tool,
                    name=input.name,
                    tool_evaluator=self,
                )
                input_values[input.name] = wrapper
            elif isinstance(input, SelectToolParameter):
                if input.multiple:
                    value = listify(value)
                input_values[input.name] = SelectToolParameterWrapper(
                    input, value, other_values=param_dict, compute_environment=self.compute_environment
                )
            else:
                input_values[input.name] = InputValueWrapper(
                    input, value, param_dict, profile=self.tool and self.tool.profile or None
                )

        # HACK: only wrap if check_values is not false, this deals with external
        #       tools where the inputs don't even get passed through. These
        #       tools (e.g. UCSC) should really be handled in a special way.
        if self.tool.check_values:
            self.__walk_inputs(self.tool.inputs, param_dict, wrap_input)

    def __populate_input_dataset_wrappers(self, param_dict, input_datasets):
        # FIXME: when self.check_values==True, input datasets are being wrapped
        #        twice (above and below, creating 2 separate
        #        DatasetFilenameWrapper objects - first is overwritten by
        #        second), is this necessary? - if we get rid of this way to
        #        access children, can we stop this redundancy, or is there
        #        another reason for this?
        # - Only necessary when self.check_values is False (==external dataset
        #   tool?: can this be abstracted out as part of being a datasouce tool?)
        # For now we try to not wrap unnecessarily, but this should be untangled at some point.
        matches = None
        for name, data in input_datasets.items():
            param_dict_value = param_dict.get(name, None)
            if data and param_dict_value is None:
                # We may have a nested parameter that is not fully prefixed.
                # We try recovering from param_dict, but tool authors should really use fully-qualified
                # variables
                if matches is None:
                    matches = find_instance_nested(param_dict, instances=(DatasetFilenameWrapper, DatasetListWrapper))
                wrapper = matches.get(name)
                if wrapper:
                    param_dict[name] = wrapper
                    continue
            if not isinstance(param_dict_value, ToolParameterValueWrapper):
                param_dict[name] = DatasetFilenameWrapper(
                    dataset=data,
                    datatypes_registry=self.app.datatypes_registry,
                    tool=self.tool,
                    name=name,
                    compute_environment=self.compute_environment,
                    tool_evaluator=self,
                )

    def __populate_output_collection_wrappers(self, param_dict, output_collections, job_working_directory):
        tool = self.tool
        for name, out_collection in output_collections.items():
            if name not in tool.output_collections:
                continue
                # message_template = "Name [%s] not found in tool.output_collections %s"
                # message = message_template % ( name, tool.output_collections )
                # raise AssertionError( message )

            wrapper = DatasetCollectionWrapper(
                job_working_directory=job_working_directory,
                has_collection=out_collection,
                datatypes_registry=self.app.datatypes_registry,
                compute_environment=self.compute_environment,
                io_type="output",
                tool=tool,
                name=name,
            )
            param_dict[name] = wrapper
            # TODO: Handle nested collections...
            for element_identifier, output_def in tool.output_collections[name].outputs.items():
                if not output_def.implicit:
                    dataset_wrapper = wrapper[element_identifier]
                    param_dict[output_def.name] = dataset_wrapper
                    log.info(f"Updating param_dict for {output_def.name} with {dataset_wrapper}")

    def __populate_output_dataset_wrappers(self, param_dict, output_datasets, job_working_directory):
        for name, hda in output_datasets.items():
            # Write outputs to the working directory (for security purposes)
            # if desired.
            param_dict[name] = DatasetFilenameWrapper(
                hda, compute_environment=self.compute_environment, io_type="output"
            )
            if "|__part__|" in name:
                unqualified_name = name.split("|__part__|")[-1]
                if unqualified_name not in param_dict:
                    param_dict[unqualified_name] = param_dict[name]

        for out_name, output in self.tool.outputs.items():
            if out_name not in param_dict and output.filters:
                # Assume the reason we lack this output is because a filter
                # failed to pass; for tool writing convienence, provide a
                # NoneDataset
                ext = getattr(output, "format", None)  # populate only for output datasets (not collections)
                param_dict[out_name] = NoneDataset(datatypes_registry=self.app.datatypes_registry, ext=ext)

    def __populate_non_job_params(self, param_dict):
        # -- Add useful attributes/functions for use in creating command line.

        # Function for querying a data table.
        def get_data_table_entry(table_name, query_attr, query_val, return_attr):
            """
            Queries and returns an entry in a data table.
            """
            if table_name in self.app.tool_data_tables:
                table = self.app.tool_data_tables[table_name]
                if not isinstance(table, TabularToolDataTable):
                    raise Exception(f"Expected a TabularToolDataTable but got a {type(table)}: {table}.")
                return table.get_entry(query_attr, query_val, return_attr)

        param_dict["__tool_directory__"] = self.compute_environment.tool_directory()
        param_dict["__get_data_table_entry__"] = get_data_table_entry
        param_dict["__local_working_directory__"] = self.local_working_directory
        # We add access to app here, this allows access to app.config, etc
        param_dict["__app__"] = RawObjectWrapper(self.app)
        # More convienent access to app.config.new_file_path; we don't need to
        # wrap a string, but this method of generating additional datasets
        # should be considered DEPRECATED
        param_dict["__new_file_path__"] = self.compute_environment.new_file_path()
        # The following points to location (xxx.loc) files which are pointers
        # to locally cached data
        param_dict["__tool_data_path__"] = param_dict["GALAXY_DATA_INDEX_DIR"] = self.app.config.tool_data_path
        # For the upload tool, we need to know the root directory and the
        # datatypes conf path, so we can load the datatypes registry
        param_dict["__root_dir__"] = param_dict["GALAXY_ROOT_DIR"] = os.path.abspath(self.app.config.root)
        param_dict["__admin_users__"] = self.app.config.admin_users
        param_dict["__user__"] = RawObjectWrapper(param_dict.get("__user__", None))

    def __populate_unstructured_path_rewrites(self, param_dict):
        def rewrite_unstructured_paths(input_values, input):
            if isinstance(input, SelectToolParameter):
                input_values[input.name] = SelectToolParameterWrapper(
                    input,
                    input_values[input.name],
                    other_values=param_dict,
                    compute_environment=self.compute_environment,
                )

        if not self.tool.check_values and self.compute_environment:
            # The tools weren't "wrapped" yet, but need to be in order to get
            # the paths rewritten.
            self.__walk_inputs(self.tool.inputs, param_dict, rewrite_unstructured_paths)

    def _create_interactivetools_entry_points(self):
        if isinstance(self.app, MinimalManagerApp):
            self.interactivetools = self._populate_interactivetools_template()
            self.app.interactivetool_manager.create_interactivetool(self.job, self.tool, self.interactivetools)

    def _populate_interactivetools_template(self):
        """
        Populate InteractiveTools templated values.
        """
        it = []
        for ep in self.tool.ports:
            ep_dict = {}
            for key in (
                "port",
                "name",
                "label",
                "url",
                "requires_domain",
                "requires_path_in_url",
                "requires_path_in_header_named",
            ):
                val = ep.get(key, None)
                if val is not None and not isinstance(val, bool):
                    val = fill_template(
                        val, context=self.param_dict, python_template_version=self.tool.python_template_version
                    )
                    clean_val = []
                    for line in val.split("\n"):
                        clean_val.append(line.strip())
                    val = "\n".join(clean_val)
                    val = val.replace("\n", " ").replace("\r", " ").strip()
                ep_dict[key] = val
            it.append(ep_dict)
        return it

    def __sanitize_param_dict(self, param_dict):
        """
        Sanitize all values that will be substituted on the command line, with the exception of ToolParameterValueWrappers,
        which already have their own specific sanitization rules and also exclude special-cased named values.
        We will only examine the first level for values to skip; the wrapping function will recurse as necessary.

        Note: this method follows the style of the similar populate calls, in that param_dict is modified in-place.
        """
        # chromInfo is a filename, do not sanitize it.
        skip = [CHROM_INFO] + list(self.tool.template_macro_params.keys())
        if not self.tool or not self.tool.options or self.tool.options.sanitize:
            for key, value in list(param_dict.items()):
                if key not in skip:
                    # Remove key so that new wrapped object will occupy key slot
                    del param_dict[key]
                    # And replace with new wrapped key
                    param_dict[wrap_with_safe_string(key, no_wrap_classes=ToolParameterValueWrapper)] = (
                        wrap_with_safe_string(value, no_wrap_classes=ToolParameterValueWrapper)
                    )

    def build(self):
        """
        Build runtime description of job to execute, evaluate command and
        config templates corresponding to this tool with these inputs on this
        compute environment.
        """
        config_file = self.tool.config_file
        global_tool_logs(
            self._create_interactivetools_entry_points, config_file, "Building Interactive Tool Entry Points", self.tool
        )
        global_tool_logs(
            self._build_config_files,
            config_file,
            "Building Config Files",
            self.tool,
        )
        global_tool_logs(self._build_param_file, config_file, "Building Param File", self.tool)
        global_tool_logs(self._build_output_parameter_json, config_file, "Building Output Parameter JSON", self.tool)
        global_tool_logs(self._build_command_line, config_file, "Building Command Line", self.tool)
        global_tool_logs(self._build_version_command, config_file, "Building Version Command Line", self.tool)
        global_tool_logs(self._build_environment_variables, config_file, "Building Environment Variables", self.tool)
        return (
            self.command_line,
            self.version_command_line,
            self.extra_filenames,
            self.environment_variables,
            self.interactivetools,
        )

    def _build_command_line(self):
        """
        Build command line to invoke this tool given a populated param_dict
        """
        command = self.tool.command or ""
        param_dict = self.param_dict
        interpreter = self.tool.interpreter
        command_line = None
        if not command:
            return
        try:
            # Substituting parameters into the command
            command_line = fill_template(
                command, context=param_dict, python_template_version=self.tool.python_template_version
            )
            cleaned_command_line = []
            # Remove leading and trailing whitespace from each line for readability.
            for line in command_line.split("\n"):
                cleaned_command_line.append(line.strip())
            command_line = "\n".join(cleaned_command_line)
            # Remove newlines from command line, and any leading/trailing white space
            command_line = command_line.replace("\n", " ").replace("\r", " ").strip()
        except Exception:
            # Modify exception message to be more clear
            # e.args = ( 'Error substituting into command line. Params: %r, Command: %s' % ( param_dict, self.command ), )
            raise
        if interpreter:
            # TODO: path munging for cluster/dataset server relocatability
            executable = command_line.split()[0]
            assert self.tool.tool_dir
            tool_dir = os.path.abspath(self.tool.tool_dir)
            abs_executable = os.path.join(tool_dir, executable)
            command_line = command_line.replace(executable, f"{interpreter} {shlex.quote(abs_executable)}", 1)
        if self.output_parameter_json_copy:
            source, target = self.output_parameter_json_copy
            command_line = f"cp {shlex.quote(source)} {shlex.quote(target)} || exit $?; {command_line}"
        self.command_line = command_line

    def _build_version_command(self):
        if version_string_cmd_raw := self.tool.version_string_cmd:
            version_command_template = string.Template(version_string_cmd_raw)
            version_command = version_command_template.safe_substitute(
                {"__tool_directory__": self.compute_environment.tool_directory()}
            )
            self.version_command_line = f"{version_command} > {self.compute_environment.version_path()} 2>&1;\n"

    def _build_config_files(self):
        """
        Build temporary file for file based parameter transfer if needed
        """
        param_dict = self.param_dict
        config_filenames = []
        for config_file in self.tool.config_files:
            config_text, template_type = self._build_config_file_text(config_file)
            # If a particular filename was forced by the config use it
            directory = ensure_configs_directory(self.local_working_directory)
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
                config_filename = temp.name
            if config_file.filename is not None:
                self._link_config_file(config_filename, config_file.filename)
            self._write_workdir_file(config_filename, config_text, param_dict, template_type=template_type)
            self._register_extra_file(config_file.name, config_filename)
            config_filenames.append(config_filename)
        return config_filenames

    def _link_config_file(self, config_filename: str, filename: str) -> None:
        """Hard-link a config file under its explicit ``filename`` below the tool working directory."""
        directory = os.path.join(self.local_working_directory, "working")
        link_path = os.path.normpath(os.path.join(directory, filename))
        # in_directory resolves symlinks in the existing parents of link_path, so a
        # subdirectory that points elsewhere is refused as well as absolute and '..' names.
        if link_path == os.path.normpath(directory) or not in_directory(link_path, directory):
            raise RequestParameterInvalidException(
                f"Config file filename {filename!r} must be a relative path inside the job working directory"
            )
        safe_makedirs(os.path.dirname(link_path))
        os.link(config_filename, link_path)

    def _build_environment_variables(self):
        param_dict = self.param_dict
        environment_variables = self.environment_variables
        for environment_variable_def in self.tool.environment_variables:
            directory = self.local_working_directory
            environment_variable = environment_variable_def.copy()
            environment_variable_template = environment_variable_def["template"]
            inject = environment_variable_def.get("inject")
            template_type: Literal["cheetah"] | None = None
            if inject == "api_key":
                if self._user and isinstance(self.app, BasicSharedApp):
                    from galaxy.managers import api_keys

                    environment_variable_template = api_keys.ApiKeyManager(self.app).get_or_create_api_key(self._user)
                else:
                    environment_variable_template = ""
            elif inject and inject.startswith("oidc_"):
                environment_variable_template = self.get_oidc_token(inject)
            elif inject and inject == "entry_point_path_for_label" and environment_variable_template:
                from galaxy.managers.interactivetool import InteractiveToolManager

                entry_point_label = environment_variable_template
                matching_eps = [ep for ep in self.job.interactivetool_entry_points if ep.label == entry_point_label]
                if matching_eps:
                    entry_point = matching_eps[0]
                    assert isinstance(self.app, MinimalManagerApp)
                    entry_point_path = InteractiveToolManager(self.app).get_entry_point_path(entry_point)
                    environment_variable_template = entry_point_path.rstrip("/")
                else:
                    environment_variable_template = ""
            else:
                template_type = "cheetah"
            with tempfile.NamedTemporaryFile(dir=directory, prefix="tool_env_", delete=False) as temp:
                config_filename = temp.name
            self._write_workdir_file(
                config_filename,
                environment_variable_template,
                param_dict,
                template_type=template_type,
                strip=environment_variable_def.get("strip", False),
            )
            config_file_basename = os.path.basename(config_filename)
            # environment setup in job file template happens before `cd $working_directory`
            environment_variable["value"] = (
                f'`cat "{self.compute_environment.env_config_directory()}/{config_file_basename}"`'
            )
            environment_variable["raw"] = True
            environment_variable["job_directory_path"] = config_filename
            environment_variables.append(environment_variable)

        if home_dir := self.compute_environment.home_directory():
            environment_variable = dict(name="HOME", value=f'"{home_dir}"', raw=True)
            environment_variables.append(environment_variable)
        if tmp_dir := self.compute_environment.tmp_directory():
            for tmp_directory_var in self.tool.tmp_directory_vars:
                environment_variable = dict(name=tmp_directory_var, value=f'"{tmp_dir}"', raw=True)
                environment_variables.append(environment_variable)

        self._inject_credentials()

    def get_oidc_token(self, inject):
        if not self._user:
            return "token-unavailable"

        p = re.compile("^oidc_(id|access|refresh)_token_(.*)$")
        match = p.match(inject)
        provider_backend = None
        if match:
            token_type = match.group(1)
            provider_backend = provider_name_to_backend(match.group(2))
        if not match or not provider_backend:
            return "token-unavailable"

        tokens = self._user.get_oidc_tokens(provider_backend)
        environment_variable_template = tokens[token_type] or "token-unavailable"

        return environment_variable_template

    def _build_param_file(self):
        """
        Build temporary file for file based parameter transfer if needed
        """
        param_dict = self.param_dict
        directory = self.local_working_directory
        command = self.tool.command
        if Version(str(self.tool.profile)) < Version("16.04") and command and "$param_file" in command:
            with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as param:
                for key, value in param_dict.items():
                    # parameters can be strings or lists of strings, coerce to list
                    if not isinstance(value, list):
                        value = [value]
                    for elem in value:
                        param.write(f"{key}={elem}\n")
            self._register_extra_file("param_file", param.name)
            return param.name
        else:
            return None

    def _build_config_file_text(self, config_file: TemplateConfigFile | InputConfigFile | FileSourceConfigFile):
        if isinstance(config_file, (XmlTemplateConfigFile, YamlTemplateConfigFile)):
            return config_file.content, config_file.eval_engine

        assert not isinstance(config_file, TemplateConfigFile)
        config_type = config_file.content.type
        if isinstance(config_file, InputConfigFile):
            handle_files = config_file.content.handle_files
        elif config_type == "files":
            file_sources_dict = self.file_sources_dict
            rval = json.dumps(file_sources_dict)
            return rval, None
        else:
            raise Exception(f"Unknown config file type {config_type}")

        return (
            json.dumps(
                wrapped_json.json_wrap(self.tool.inputs, self.param_dict, self.tool.profile, handle_files=handle_files)
            ),
            None,
        )

    def _write_workdir_file(
        self,
        config_filename,
        content,
        context,
        template_type: Literal["cheetah", "ecmascript"] | None = None,
        strip=False,
    ):
        parent_dir = os.path.dirname(config_filename)
        if not os.path.exists(parent_dir):
            safe_makedirs(parent_dir)
        if template_type == "cheetah":
            value = fill_template(content, context=context, python_template_version=self.tool.python_template_version)
        elif template_type == "ecmascript":
            value = do_eval(
                content,
                self.param_dict["inputs"],
                javascript_requirements=self.tool.javascript_requirements,
                outdir=self.param_dict["outdir"],
            )
        else:
            value = unicodify(content)
        if strip:
            value = value.strip()
        with open(config_filename, "w", encoding="utf-8") as f:
            f.write(value)
        # For running jobs as the actual user, ensure the config file is globally readable
        os.chmod(config_filename, RW_R__R__)

    def _build_output_parameter_json(self):
        output_parameter_json = self.tool.output_parameter_json(self.out_data, self.param_dict)
        if output_parameter_json is None:
            return
        output_path, contents = output_parameter_json
        # The output path is only guaranteed to exist where the job runs, so the
        # JSON travels as a config file that the command copies into place.
        local_path = os.path.join(ensure_configs_directory(self.local_working_directory), OUTPUT_PARAMETER_JSON_NAME)
        self._write_workdir_file(local_path, contents, self.param_dict)
        self.output_parameter_json_copy = (self._stage_extra_file(local_path), output_path)

    def _register_extra_file(self, name, local_config_path):
        """
        Takes in the local path to a config file and registers the (potentially
        remote) ultimate path of the config file with the parameter dict.
        """
        self.param_dict[name] = self._stage_extra_file(local_config_path)

    def _stage_extra_file(self, local_config_path) -> str:
        """
        Stage a local config file with the job and return its (potentially
        remote) path.
        """
        self.extra_filenames.append(local_config_path)
        config_basename = os.path.basename(local_config_path)
        compute_config_path: str = self._join_for_compute(self.compute_environment.config_directory(), config_basename)
        return compute_config_path

    def _join_for_compute(self, *args):
        """
        os.path.join but with compute_environment.sep for cross-platform
        compat.
        """
        return self.compute_environment.sep().join(args)

    def _inject_credentials(self):
        """Inject credentials as environment variables if the tool has any service credentials defined.

        Prerequisites:
        - The tool must have credentials defined.
        - The app must have a vault set up.
        """
        if not self.tool.credentials:
            return
        if not isinstance(self.app, StructuredApp):
            log.warning("Tool credentials specified but app is not a StructuredApp, cannot set environment variables")
            return

        if self._user is not None:
            user_credential_env_vars = UserCredentialsEnvironmentBuilder(
                self.app.vault, self.app.model.session, self._user
            ).build_from_job_context(
                requirements=self.tool.credentials, context=self.job.credentials_context_associations
            )
            self.environment_variables.extend(user_credential_env_vars)

    @property
    def _history(self):
        return self.job.history

    @property
    def _user(self):
        if history := self._history:
            return history.user
        else:
            return self.job.user


class PartialToolEvaluator(ToolEvaluator):
    """
    ToolEvaluator that only builds Environment Variables.
    """

    materialize_datasets = False

    def build(self):
        config_file = self.tool.config_file
        global_tool_logs(self._build_environment_variables, config_file, "Building Environment Variables", self.tool)
        return (
            self.command_line,
            self.version_command_line,
            self.extra_filenames,
            self.environment_variables,
            self.interactivetools,
        )


class UserToolEvaluator(ToolEvaluator):
    param_dict_style = "json"

    def _build_config_files(self):
        """
        Build temporary file for file based parameter transfer if needed
        """
        param_dict = self.param_dict
        config_filenames = []
        for config_file in self.tool.config_files:
            if isinstance(config_file, (YamlTemplateConfigFile)):
                config_text, template_type = self._build_config_file_text(config_file)
                # If a particular filename was forced by the config use it
                directory = ensure_configs_directory(self.local_working_directory)
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
                    config_filename = temp.name
                if config_file.filename is not None:
                    self._link_config_file(config_filename, config_file.filename)
                self._write_workdir_file(config_filename, config_text, param_dict, template_type=template_type)
                self._register_extra_file(config_file.name, config_filename)
                config_filenames.append(config_filename)
        return config_filenames

    def _build_param_file(self):
        pass

    def _build_version_command(self):
        pass

    def __sanitize_param_dict(self, param_dict):
        pass

    def build_param_dict(
        self,
        incoming,
        input_datasets: InpDataDictT,
        output_datasets: OutDataDictT,
        output_collections: OutCollectionsDictT,
        validated_tool_state: JobInternalToolState | None = None,
    ):
        """
        Build the dictionary of parameters for substituting into the command
        line. We're effectively building the CWL job object here.
        """
        compute_environment = self.compute_environment
        job_working_directory = compute_environment.working_directory()
        # shell_command pastes values in unescaped, unlike base_command arguments, which take precedence.
        shell_quotable = not self.tool.base_command and bool(self.tool.shell_command)
        # Map-over hands each job an HDA; its element identifier is only kept in the job parameters.
        element_identifiers = ElementIdentifierMapper(input_datasets).identifiers_by_dataset(incoming)
        adapt_reference_data = setup_for_reference_data(self.app, compute_environment, self.tool.tool_source.trusted)
        secondary_file_datasets = self._datasets_with_secondary_files(incoming, input_datasets)
        hda_references: list[model.HistoryDatasetAssociation]
        if validated_tool_state is not None:
            # Get input collections from job for collection parameter support
            input_dataset_collections: list[
                model.HistoryDatasetCollectionAssociation | model.DatasetCollectionElement
            ] = [assoc.dataset_collection for assoc in self.job.input_dataset_collections]
            # Also include DCE associations for subcollection mapping
            input_dataset_collections.extend(
                assoc.dataset_collection_element for assoc in self.job.input_dataset_collection_elements
            )

            hda_references, adapt_datasets, adapt_collections, adapt_collection_datasets = setup_for_runtimeify(
                self.app,
                compute_environment,
                input_datasets,
                input_dataset_collections,
                shell_quotable=shell_quotable,
                element_identifiers=element_identifiers,
                secondary_file_datasets=secondary_file_datasets,
            )
            if self.tool.parameters is None:
                raise RequestParameterInvalidException(f"Tool {self.tool.id} has no parameters defined")
            parameter_bundle = ToolParameterBundleModel(parameters=self.tool.parameters)
            job_runtime_state = runtimeify(
                validated_tool_state,
                parameter_bundle,
                adapt_datasets,
                adapt_collections,
                yaml_origin=self.tool.yaml_origin,
                adapt_reference_data=adapt_reference_data,
                adapt_collection_datasets=adapt_collection_datasets,
            )
            cwl_style_inputs = job_runtime_state.input_state
        else:
            from galaxy.workflow.modules import to_cwl

            log.info(
                "Building CWL style inputs using deprecated to_cwl function - tool may work differently in the future."
            )
            hda_references = []

            def resolve_reference_data(input, value, **kwargs):
                if not isinstance(input, ReferenceDataToolParameter) or not value:
                    return None
                return reference_data_runtime_json(adapt_reference_data, input.table_name, input.multiple, value)

            if self.tool.has_data_table:
                visit_input_values(self.tool.inputs, incoming, resolve_reference_data)
            cwl_style_inputs = to_cwl(
                remap(incoming, visit=_is_not_group_state_key),
                hda_references=hda_references,
                compute_environment=compute_environment,
                shell_quotable=shell_quotable,
                element_identifiers=element_identifiers,
                secondary_file_datasets=secondary_file_datasets,
            )
        return {"inputs": cwl_style_inputs, "outdir": job_working_directory}

    def _datasets_with_secondary_files(
        self, incoming: dict, input_datasets: InpDataDictT
    ) -> set[model.DatasetInstance]:
        """Return the datasets given to inputs that set ``secondary_files``."""
        datasets: set[model.DatasetInstance] = set()

        def collect(input, value, **kwargs):
            if not getattr(input, "secondary_files", False):
                return
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, model.DatasetInstance):
                    datasets.add(item)
                elif isinstance(item, (model.HistoryDatasetCollectionAssociation, model.DatasetCollectionElement)):
                    datasets.update(item.dataset_instances)

        visit_input_values(self.tool.inputs, incoming, collect)
        # The job may have received an implicit conversion of the dataset the user picked.
        converted = {
            dataset
            for dataset in input_datasets.values()
            if dataset is not None
            and any(assoc.parent_hda in datasets for assoc in dataset.implicitly_converted_parent_datasets)
        }
        return datasets | converted

    def _build_command_line(self):
        if self.tool.base_command:
            base_command = self.tool.base_command
            arguments = self.tool.arguments or []
            bound_arguments = [*base_command]
            for argument in arguments:
                if (
                    bound_argument := do_eval(argument, self.param_dict["inputs"], outdir=self.param_dict["outdir"])
                ) != argument:
                    # variables will be shell-escaped, but you can of course still
                    # write invalid things into the literal portion of the arguments.
                    # The upside is that we can use `>`, `|`.
                    # Maybe we should wrap this in `sh -c` or something like that though.
                    bound_argument = shlex.quote(str(bound_argument))
                if bound_argument is not None:
                    bound_arguments.append(bound_argument)
            command_line = " ".join(bound_arguments)
        elif self.tool.shell_command:
            command_line = do_eval(
                self.tool.shell_command,
                self.param_dict["inputs"],
                javascript_requirements=self.tool.javascript_requirements,
                outdir=self.param_dict["outdir"],
            )
        else:
            raise Exception("Tool must define shell_command or base_command")
        self.command_line = command_line


class RemoteToolEvaluator(ToolEvaluator):
    """ToolEvaluator that skips unnecessary steps already executed during job setup."""

    materialize_datasets = True

    def execute_tool_hooks(self, inp_data, out_data, incoming):
        # These have already run while preparing the job
        pass

    def build(self):
        config_file = self.tool.config_file
        global_tool_logs(self._build_config_files, config_file, "Building Config Files", self.tool)
        global_tool_logs(self._build_param_file, config_file, "Building Param File", self.tool)
        global_tool_logs(self._build_output_parameter_json, config_file, "Building Output Parameter JSON", self.tool)
        global_tool_logs(self._build_command_line, config_file, "Building Command Line", self.tool)
        global_tool_logs(self._build_version_command, config_file, "Building Version Command Line", self.tool)
        return (
            self.command_line,
            self.version_command_line,
            self.extra_filenames,
            self.environment_variables,
            self.interactivetools,
        )


class RemoteUserToolEvaluator(RemoteToolEvaluator, UserToolEvaluator):
    """RemoteToolEvaluator for tools that declare ``base_command`` or ``shell_command``."""
