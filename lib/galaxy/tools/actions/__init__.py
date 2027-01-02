import json
import logging
import os
from abc import abstractmethod
from collections.abc import (
    Iterable,
    Mapping,
)
from typing import (
    Any,
    cast,
    NamedTuple,
    TYPE_CHECKING,
)

from pydantic import BaseModel

from galaxy import model
from galaxy.exceptions import (
    AuthenticationRequired,
    ItemAccessibilityException,
    RequestParameterInvalidException,
)
from galaxy.job_execution.actions.post import ActionBox
from galaxy.managers.context import (
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.model import (
    Dataset,
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    ItemTagAssociation,
    Job,
    JobCredentialsContextAssociation,
    LibraryDatasetDatasetAssociation,
    WorkflowRequestInputParameter,
)
from galaxy.model.dataset_collections.adapters import CollectionAdapter
from galaxy.model.dataset_collections.builder import CollectionBuilder
from galaxy.model.dataset_collections.matching import MatchingCollections
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.objectstore import ObjectStorePopulator
from galaxy.schema.credentials import CredentialsContext
from galaxy.tool_util.parser.output_objects import tool_output_is_collection
from galaxy.tools._types import ToolStateJobInstancePopulatedT
from galaxy.tools.execute import (
    DatasetCollectionElementsSliceT,
    DEFAULT_DATASET_COLLECTION_ELEMENTS,
    DEFAULT_JOB_CALLBACK,
    DEFAULT_PREFERRED_OBJECT_STORE_ID,
    DEFAULT_RERUN_REMAP_JOB_ID,
    DEFAULT_SET_OUTPUT_HID,
    JobCallbackT,
)
from galaxy.tools.execution_helpers import (
    on_text_for_dataset_and_collections,
    ToolExecutionCache,
    UNRESOLVED_EXTENSIONS,
)
from galaxy.tools.job_parameters import (
    CHROM_INFO,
    DBKEY,
    element_identifier_parameter,
    is_element_identifier_parameter,
)
from galaxy.tools.output_actions import (
    form_restores_output_changes,
    is_requested_output_change,
    job_belongs_to_workflow,
)
from galaxy.tools.output_planning import (
    input_ext_for,
    output_collection_type,
    OutputPlanner,
)
from galaxy.tools.parameters import update_dataset_ids
from galaxy.tools.parameters.basic import (
    BaseDataToolParameter,
    DataCollectionToolParameter,
    DataToolParameter,
    SelectToolParameter,
)
from galaxy.tools.parameters.workflow_utils import RuntimeValue
from galaxy.tools.parameters.wrapped import (
    LegacyUnprefixedDict,
    WrappedParameters,
)
from galaxy.util import ExecutionTimer
from galaxy.workflow.scheduling_dependencies import (
    dataset_dependencies,
    input_readiness_dependencies,
    ToolInputsNotReadyWithDependencies,
)

if TYPE_CHECKING:
    from galaxy.model import (
        DatasetCollection,
        DatasetInstance,
    )
    from galaxy.tools import Tool
    from galaxy.webapps.base.webapp import GalaxyWebTransaction

log = logging.getLogger(__name__)


OutputDatasetsT = dict[str, "DatasetInstance"]
PreservedTagsT = dict[str | None, ItemTagAssociation]
ToolActionExecuteResult = tuple[Job, OutputDatasetsT, History | None] | tuple[Job, OutputDatasetsT]


class InputConversions:
    """How collecting the inputs of a job handles inputs it can only use after a datatype conversion."""

    def convert_dataset(
        self, data: "DatasetInstance", target_ext: str, prefixed_name: str, param_values, history
    ) -> "DatasetInstance":
        """Return what the job gets for ``data``, which has no converted dataset in ``target_ext`` yet."""
        raise NotImplementedError

    def accepts_unconverted(self, data: "DatasetInstance", conversion_datatypes) -> bool:
        """Whether an explicit conversion input may get ``data`` in a datatype the conversion can't take."""
        raise NotImplementedError

    def convert_collection(
        self,
        collection: "DatasetCollection | CollectionAdapter",
        converted: dict["DatasetInstance", "DatasetInstance"],
        prefixed_name: str,
    ) -> "DatasetCollection | None":
        """Return the collection the job gets instead of ``collection``, or ``None`` to keep it."""
        raise NotImplementedError


class ConvertInputs(InputConversions):
    """Convert the inputs, creating the converted datasets and collections; what a run does."""

    def __init__(self, trans: ProvidesHistoryContext):
        self.trans = trans

    def convert_dataset(self, data, target_ext, prefixed_name, param_values, history):
        return data.get_converted_dataset(
            self.trans,
            target_ext,
            target_context=param_values,
            history=history,
            use_cached_job=param_values.get("__use_cached_job__", False),
        )

    def accepts_unconverted(self, data, conversion_datatypes):
        return False

    def convert_collection(self, collection, converted, prefixed_name):
        collection_type_description = (
            self.trans.app.dataset_collection_manager.collection_type_descriptions.for_collection_type(
                collection.collection_type
            )
        )
        collection_builder = CollectionBuilder(collection_type_description)
        collection_builder.replace_elements_in_collection(template_collection=collection, replacement_dict=converted)
        return collection_builder.build()


class RecordUnconvertedInputs(InputConversions):
    """Leave the inputs unconverted and record their names, so nothing is created; what the outputs preview does."""

    def __init__(self) -> None:
        self.names: set[str] = set()

    def convert_dataset(self, data, target_ext, prefixed_name, param_values, history):
        self.names.add(prefixed_name)
        return data

    def accepts_unconverted(self, data, conversion_datatypes):
        # A run converts it if a converter exists.
        return bool(data.find_conversion_destination(conversion_datatypes)[1])

    def convert_collection(self, collection, converted, prefixed_name):
        self.names.add(prefixed_name)
        return None


class CollectedToolInputs(NamedTuple):
    history: History
    inp_data: LegacyUnprefixedDict
    inp_dataset_collections: LegacyUnprefixedDict
    input_collection_parameters: dict[str, BaseDataToolParameter]
    preserved_tags: PreservedTagsT
    preserved_hdca_tags: PreservedTagsT
    all_permissions: Any


class ToolAction:
    """
    The actions to be taken when a tool is run (after parameters have
    been converted and validated).
    """

    produces_real_jobs: bool
    file_source_uri_discovery_complete = False

    def has_complete_file_source_uri_discovery(self) -> bool:
        """Return whether this concrete action has audited URI discovery."""
        return type(self).__dict__.get("file_source_uri_discovery_complete", False)

    def iter_referenced_file_source_uris(self, param_dict: ToolStateJobInstancePopulatedT) -> Iterable[str]:
        """Yield file source URIs embedded in action-specific parameters."""
        return ()

    @abstractmethod
    def execute(
        self,
        tool: "Tool",
        trans: ProvidesHistoryContext,
        incoming: ToolStateJobInstancePopulatedT | None = None,
        history: History | None = None,
        job_params=None,
        rerun_remap_job_id: int | None = DEFAULT_RERUN_REMAP_JOB_ID,
        execution_cache: ToolExecutionCache | None = None,
        dataset_collection_elements: DatasetCollectionElementsSliceT | None = DEFAULT_DATASET_COLLECTION_ELEMENTS,
        completed_job: Job | None = None,
        collection_info: MatchingCollections | None = None,
        job_callback: JobCallbackT | None = DEFAULT_JOB_CALLBACK,
        preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
        credentials_context: CredentialsContext | None = None,
        set_output_hid: bool = DEFAULT_SET_OUTPUT_HID,
        flush_job: bool = True,
        skip: bool = False,
    ) -> ToolActionExecuteResult:
        """Perform target tool action."""

    @abstractmethod
    def get_output_name(
        self,
        output,
        dataset=None,
        tool=None,
        on_text=None,
        trans: ProvidesHistoryContext | None = None,
        incoming=None,
        history=None,
        params=None,
        job_params=None,
    ) -> str:
        """Get name to assign a tool output."""


class DefaultToolAction(ToolAction):
    """Default tool action is to run an external command"""

    produces_real_jobs: bool = True
    file_source_uri_discovery_complete = True

    def _collect_input_datasets(
        self,
        tool,
        param_values,
        trans: ProvidesHistoryContext,
        history,
        current_user_roles=None,
        dataset_collection_elements=None,
        collection_info=None,
        input_conversions: "InputConversions | None" = None,
    ):
        """
        Collect any dataset inputs from incoming. Returns a mapping from
        parameter name to Dataset instance for each tool parameter that is
        of the DataToolParameter type.

        :param input_conversions: how inputs that need a datatype conversion are handled; by default they
            are converted, as for a run
        """
        input_conversions = input_conversions or ConvertInputs(trans)
        if current_user_roles is None:
            current_user_roles = trans.get_current_user_roles()
        input_datasets = LegacyUnprefixedDict()
        all_permissions: dict[str, set[str]] = {}

        def record_permission(action, role_id):
            if action not in all_permissions:
                all_permissions[action] = set()
            all_permissions[action].add(role_id)

        def visitor(input, value, prefix, prefixed_name: str, parent=None, **kwargs):
            def process_dataset(data, formats=None):
                if not data or isinstance(data, RuntimeValue):
                    return None
                if formats is None:
                    formats = input.formats

                data = getattr(data, "hda", data)

                direct_match, target_ext, converted_dataset = data.find_conversion_destination(formats)
                if not direct_match and target_ext:
                    element_identifier = getattr(data, "element_identifier", None)
                    if converted_dataset:
                        data = converted_dataset
                    else:
                        data = input_conversions.convert_dataset(data, target_ext, prefixed_name, param_values, history)
                    if element_identifier is not None:
                        data.element_identifier = element_identifier

                input_name = prefixed_name
                # Checked security of whole collection all at once if mapping over this input, else
                # fetch dataset details for this input from the database.
                if collection_info and collection_info.is_mapped_over(input_name):
                    action_tuples = collection_info.map_over_action_tuples(input_name)
                    if not trans.user_is_admin and not trans.app.security_agent.can_access_datasets(
                        current_user_roles, action_tuples
                    ):
                        raise ItemAccessibilityException(
                            "User does not have permission to use a dataset provided for input."
                        )
                    for action, role_id in action_tuples:
                        record_permission(action, role_id)
                else:
                    if not trans.user_is_admin and not trans.app.security_agent.can_access_dataset(
                        current_user_roles, data.dataset
                    ):
                        raise ItemAccessibilityException(
                            f"User does not have permission to use dataset ({data.name}) provided for input."
                        )
                    permissions = trans.app.security_agent.get_permissions(data.dataset)
                    for action, roles in permissions.items():
                        for role in roles:
                            record_permission(action.action, model.cached_id(role))
                return data

            def converted_or_convertible(data, conversion_datatypes) -> bool:
                return data.datatype.matches_any(conversion_datatypes) or input_conversions.accepts_unconverted(
                    data, conversion_datatypes
                )

            if isinstance(input, DataToolParameter):
                if isinstance(value, list):
                    # If there are multiple inputs with the same name, they
                    # are stored as name1, name2, ...
                    for i, v in enumerate(value):
                        processed_dataset = process_dataset(v)
                        if i == 0:
                            # Allow copying metadata to output, first item will be source.
                            input_datasets[prefixed_name] = processed_dataset
                            input_datasets.set_legacy_alias(new_key=prefixed_name, old_key=prefix + input.name)
                        input_datasets[prefixed_name + str(i + 1)] = processed_dataset
                        input_datasets.set_legacy_alias(
                            new_key=prefixed_name + str(i + 1), old_key=prefix + input.name + str(i + 1)
                        )
                        conversions = []
                        for conversion_name, conversion_extensions, conversion_datatypes in input.conversions:
                            new_data = process_dataset(input_datasets[prefixed_name + str(i + 1)], conversion_datatypes)
                            if not new_data or converted_or_convertible(new_data, conversion_datatypes):
                                input_datasets[prefixed_name[: -len(input.name)] + conversion_name + str(i + 1)] = (
                                    new_data
                                )
                                input_datasets.set_legacy_alias(
                                    new_key=prefixed_name[: -len(input.name)] + conversion_name + str(i + 1),
                                    old_key=prefix + conversion_name + str(i + 1),
                                )
                                conversions.append((conversion_name, new_data))
                            else:
                                raise Exception(
                                    f"A path for explicit datatype conversion has not been found: {input_datasets[prefixed_name + str(i + 1)].extension} --/--> {conversion_extensions}"
                                )
                        if parent:
                            parent[input.name][i] = input_datasets[prefixed_name + str(i + 1)]
                            for conversion_name, conversion_data in conversions:
                                # allow explicit conversion to be stored in job_parameter table
                                parent[conversion_name][
                                    i
                                ] = conversion_data.id  # a more robust way to determine JSONable value is desired
                        else:
                            param_values[input.name][i] = input_datasets[prefixed_name + str(i + 1)]
                            for conversion_name, conversion_data in conversions:
                                # allow explicit conversion to be stored in job_parameter table
                                param_values[conversion_name][
                                    i
                                ] = conversion_data.id  # a more robust way to determine JSONable value is desired
                else:
                    input_datasets[prefixed_name] = process_dataset(value)
                    input_datasets.set_legacy_alias(new_key=prefixed_name, old_key=prefix + input.name)
                    conversions = []
                    for conversion_name, conversion_extensions, conversion_datatypes in input.conversions:
                        new_data = process_dataset(input_datasets[prefixed_name], conversion_datatypes)
                        if not new_data or converted_or_convertible(new_data, conversion_datatypes):
                            input_datasets[prefix + conversion_name] = new_data
                            conversions.append((conversion_name, new_data))
                        else:
                            raise Exception(
                                f"A path for explicit datatype conversion has not been found: {input_datasets[prefixed_name].extension} --/--> {conversion_extensions}"
                            )
                    target_dict = parent
                    if not target_dict:
                        target_dict = param_values
                    target_dict[input.name] = input_datasets[prefixed_name]
                    for conversion_name, conversion_data in conversions:
                        # allow explicit conversion to be stored in job_parameter table
                        target_dict[conversion_name] = (
                            conversion_data.id
                        )  # a more robust way to determine JSONable value is desired
            elif isinstance(input, DataCollectionToolParameter):
                if not value:
                    return

                child_collection = False
                if isinstance(value, CollectionAdapter):
                    # collection was created for this execution, use it as is
                    collection: CollectionAdapter | DatasetCollection = value
                elif hasattr(value, "child_collection"):
                    # if we are mapping a collection over a tool, so value is a DCE and
                    # we only require the child_collection
                    child_collection = True
                    collection = value.child_collection
                else:
                    # else the tool takes the collection as input so we need everything
                    collection = value.collection

                assert collection
                action_tuples = collection.dataset_action_tuples
                if not trans.user_is_admin and not trans.app.security_agent.can_access_datasets(
                    current_user_roles, action_tuples
                ):
                    raise ItemAccessibilityException(
                        "User does not have permission to use a dataset provided for input."
                    )
                for action, role_id in action_tuples:
                    record_permission(action, role_id)

                extensions = collection.dataset_states_and_extensions_summary.extensions
                unresolved = set(extensions).intersection(UNRESOLVED_EXTENSIONS)
                if unresolved:
                    # Wait for a member whose job may still resolve its datatype. Ready members are
                    # left out, so one that finished unresolved does not hide one that is still running.
                    dependencies = input_readiness_dependencies(
                        collection,
                        states=(*Dataset.non_ready_states, Dataset.states.PAUSED),
                        extensions=unresolved,
                    )
                    if dependencies:
                        raise ToolInputsNotReadyWithDependencies(
                            f"Extensions {sorted(unresolved)} not yet resolved, cannot use dataset collection as input",
                            dependencies=dependencies,
                        )
                    # The summary is cached for the session, so it can predate that check: a job that
                    # finished in between left it with an unresolved datatype the member no longer has.
                    # Read it again. An unresolved datatype that is still there belongs to a member that
                    # was ready during the check, and is rejected as unknown below.
                    extensions = collection.refresh_dataset_states_and_extensions_summary().extensions
                conversion_required = False
                for ext in extensions:
                    if ext:
                        datatype = trans.app.datatypes_registry.get_datatype_by_extension(ext)
                        if not datatype:
                            raise RequestParameterInvalidException(
                                f"Extension '{ext}' unknown, cannot use dataset collection as input"
                            )
                        if not datatype.matches_any(input.formats):
                            conversion_required = True
                            break
                dataset_instances = collection.dataset_instances
                for dataset_instance in dataset_instances:
                    # The summary above is queried, but a dataset this session loaded before its datatype
                    # was resolved keeps the unresolved one. Everything decided on a dataset (conversions,
                    # output filters and formats) would be wrong, so wait for an attempt with a new session.
                    ext = dataset_instance.extension
                    if ext in UNRESOLVED_EXTENSIONS and ext not in extensions:
                        raise ToolInputsNotReadyWithDependencies(
                            f"Extension '{ext}' was only just resolved, cannot use dataset collection as input yet",
                            dependencies=dataset_dependencies(dataset_instance),
                        )
                processed_dataset_dict: dict[DatasetInstance, DatasetInstance] = {}
                for i, v in enumerate(dataset_instances):
                    processed_dataset = None
                    if conversion_required:
                        processed_dataset = process_dataset(v)
                        if processed_dataset is not v:
                            processed_dataset_dict[v] = processed_dataset
                    input_datasets[prefixed_name + str(i + 1)] = processed_dataset or v
                    input_datasets.set_legacy_alias(
                        new_key=prefixed_name + str(i + 1), old_key=prefix + input.name + str(i + 1)
                    )
                new_collection = (
                    input_conversions.convert_collection(collection, processed_dataset_dict, prefixed_name)
                    if conversion_required
                    else None
                )
                if new_collection is not None:
                    if child_collection:
                        value.child_collection = new_collection
                    else:
                        value.collection = new_collection
            elif isinstance(input, SelectToolParameter) and isinstance(value, HistoryDatasetAssociation):
                input_datasets[prefixed_name] = value

        tool.visit_inputs(param_values, visitor)
        return input_datasets, all_permissions

    def collect_input_dataset_collections(
        self, tool, param_values
    ) -> tuple[LegacyUnprefixedDict, dict[str, BaseDataToolParameter]]:
        def append_to_key(the_dict: LegacyUnprefixedDict, key, legacy_key, value):
            if key not in the_dict:
                the_dict[key] = []
            the_dict.set_legacy_alias(new_key=key, old_key=legacy_key)
            the_dict[key].append(value)

        input_dataset_collections = LegacyUnprefixedDict()
        input_collection_parameters: dict[str, BaseDataToolParameter] = {}

        def record(input: BaseDataToolParameter, value: Any, prefix: str, prefixed_name: str, reduced: bool) -> None:
            append_to_key(input_dataset_collections, prefixed_name, prefix + input.name, (value, reduced))
            input_collection_parameters[prefixed_name] = input

        def visitor(input, value, prefix, parent=None, prefixed_name=None, **kwargs):
            if isinstance(input, DataToolParameter):
                values = value
                if not isinstance(values, list):
                    values = [value]
                for i, value in enumerate(values):
                    if isinstance(value, model.HistoryDatasetCollectionAssociation) or isinstance(
                        value, model.DatasetCollectionElement
                    ):
                        record(input, value, prefix, prefixed_name, True)
                        target_dict = parent
                        if not target_dict:
                            target_dict = param_values
                        # This is just a DataToolParameter, so replace this
                        # collection with individual datasets. Database will still
                        # record collection which should be enought for workflow
                        # extraction and tool rerun.
                        if isinstance(value, model.DatasetCollectionElement):
                            if value.child_collection:
                                # if we are mapping a collection over a tool, we only require the child_collection
                                dataset_instances = value.child_collection.dataset_instances
                            else:
                                continue
                        else:
                            # else the tool takes a collection as input so we need everything
                            dataset_instances = value.collection.dataset_instances
                        if i == 0:
                            target_dict[input.name] = []
                        target_dict[input.name].extend(dataset_instances)
            elif isinstance(input, DataCollectionToolParameter):
                record(input, value, prefix, prefixed_name, False)

        tool.visit_inputs(param_values, visitor)
        return input_dataset_collections, input_collection_parameters

    def _check_access(self, tool, trans: ProvidesUserContext):
        assert tool.allow_user_access(trans.user), f"User ({trans.user}) is not allowed to access this tool."

    def _collect_inputs(
        self, tool, trans: ProvidesHistoryContext, incoming, history, current_user_roles, collection_info
    ) -> "CollectedToolInputs":
        """Collect history as well as input datasets and collections."""
        # Set history.
        if not history:
            history = tool.get_default_history_by_trans(trans, create=True)

        # Track input dataset collections - but replace with simply lists so collect
        # input datasets can process these normally.
        inp_dataset_collections, input_collection_parameters = self.collect_input_dataset_collections(tool, incoming)
        # Collect any input datasets from the incoming parameters
        inp_data, all_permissions = self._collect_input_datasets(
            tool,
            incoming,
            trans,
            history=history,
            current_user_roles=current_user_roles,
            collection_info=collection_info,
        )

        preserved_tags: PreservedTagsT = {}
        preserved_hdca_tags: PreservedTagsT = {}
        # grab tags from incoming HDAs
        for data in inp_data.values():
            if not data:
                continue
            for tag in data.auto_propagated_tags:
                preserved_tags[tag.value] = tag
        # grab tags from incoming HDCAs
        for collection_pairs in inp_dataset_collections.values():
            for collection, _ in collection_pairs:
                # if sub-collection mapping, this will be an DC not an HDCA
                # (e.g. part of collection not a collection instance) and thus won't have tags.
                if hasattr(collection, "tags"):
                    for tag in collection.auto_propagated_tags:
                        preserved_hdca_tags[tag.value] = tag
        preserved_tags.update(preserved_hdca_tags)
        return CollectedToolInputs(
            history,
            inp_data,
            inp_dataset_collections,
            input_collection_parameters,
            preserved_tags,
            preserved_hdca_tags,
            all_permissions,
        )

    def execute(
        self,
        tool: "Tool",
        trans: ProvidesHistoryContext,
        incoming: ToolStateJobInstancePopulatedT | None = None,
        history: History | None = None,
        job_params=None,
        rerun_remap_job_id: int | None = DEFAULT_RERUN_REMAP_JOB_ID,
        execution_cache: ToolExecutionCache | None = None,
        dataset_collection_elements: DatasetCollectionElementsSliceT | None = DEFAULT_DATASET_COLLECTION_ELEMENTS,
        completed_job: Job | None = None,
        collection_info: MatchingCollections | None = None,
        job_callback: JobCallbackT | None = DEFAULT_JOB_CALLBACK,
        preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
        credentials_context: CredentialsContext | None = None,
        set_output_hid: bool = DEFAULT_SET_OUTPUT_HID,
        flush_job: bool = True,
        skip: bool = False,
    ) -> ToolActionExecuteResult:
        """
        Executes a tool, creating job and tool outputs, associating them, and
        submitting the job to the job queue. If history is not specified, use
        trans.history as destination for tool's output datasets.
        """
        trans.check_user_activation()
        incoming = incoming or {}
        self._check_access(tool, trans)
        app = trans.app
        if execution_cache is None:
            execution_cache = ToolExecutionCache(trans)
        current_user_roles = execution_cache.current_user_roles
        (
            history,
            inp_data,
            inp_dataset_collections,
            input_collection_parameters,
            preserved_tags,
            preserved_hdca_tags,
            all_permissions,
        ) = self._collect_inputs(tool, trans, incoming, history, current_user_roles, collection_info)
        assert history  # tell type system we've set history and it is no longer optional
        # Build name for output datasets based on tool name and input names
        on_text = self._get_on_text(inp_data, inp_dataset_collections)
        if not completed_job:
            for name, data in list(inp_data.items()):
                if isinstance(data, LibraryDatasetDatasetAssociation):
                    inp_data[name] = data.to_history_dataset_association(None)
        input_ext = self._add_input_details(tool, incoming, inp_data)
        # Collect chromInfo dataset and add as parameters to incoming
        chrom_info, db_dataset = execution_cache.get_chrom_info(tool.id, incoming[DBKEY])
        if db_dataset:
            inp_data.update({CHROM_INFO: db_dataset})
        incoming[CHROM_INFO] = chrom_info
        planner = self._output_planner(
            trans,
            tool,
            incoming,
            history,
            inp_data,
            inp_dataset_collections,
            input_ext,
            on_text,
            execution_cache,
            job_params=job_params,
            mapping_over=dataset_collection_elements is not None,
            input_collection_parameters=input_collection_parameters,
        )
        on_text = planner.on_text
        input_collections = planner.input_collections
        input_dbkey = incoming[DBKEY]

        if not completed_job:
            # Determine output dataset permission/roles list
            default_history_permissions = app.security_agent.history_get_default_permissions(history)
            if all_permissions:
                output_permissions = app.security_agent.guess_derived_permissions(all_permissions)
                # Ensure history default access restrictions are applied even when
                # inputs are less restrictive (e.g. public library datasets). The
                # history defaults reflect the user's intent for output privacy.
                # See https://github.com/galaxyproject/galaxy/issues/21802
                access_action = app.security_agent.get_action("access")
                if access_action in default_history_permissions and access_action not in output_permissions:
                    output_permissions[access_action] = default_history_permissions[access_action]
                    # This restriction comes from the history defaults, not from the inputs, so the
                    # history's default managers (usually the user) must be able to lift it again.
                    manage_action = app.security_agent.get_action("manage permissions")
                    output_managers = output_permissions.setdefault(manage_action, [])
                    for role in default_history_permissions.get(manage_action, []):
                        if role.id not in output_managers:
                            output_managers.append(role.id)
            else:
                # No valid inputs, we will use history defaults
                output_permissions = default_history_permissions

        out_data: dict[str, DatasetInstance] = {}
        output_collections = OutputCollections(
            trans,
            history,
            tool=tool,
            tool_action=self,
            input_collections=input_collections,
            input_collection_parameters=input_collection_parameters,
            dataset_collection_elements=dataset_collection_elements,
            on_text=on_text,
            incoming=incoming,
            params=planner.params,
            job_params=job_params,
            tags=preserved_tags,
            hdca_tags=preserved_hdca_tags,
        )
        async_tool = tool.tool_type == "data_source_async"

        def handle_output(name, output, hidden=None):
            assert incoming is not None
            if async_tool and name in incoming:
                # HACK: output data has already been created as a result of the async controller
                dataid = incoming[name]
                data = trans.sa_session.get(HistoryDatasetAssociation, dataid)
                assert data is not None
                out_data[name] = data
            else:
                ext = planner.format(output)
                create_datasets = True
                dataset = None

                if completed_job:
                    for output_dataset in completed_job.output_datasets:
                        if output_dataset.name == name:
                            create_datasets = False
                            completed_data = output_dataset.dataset
                            ext = completed_data.extension
                            dataset = output_dataset.dataset.dataset
                            break

                data = HistoryDatasetAssociation(
                    extension=ext, dataset=dataset, create_dataset=create_datasets, flush=False
                )
                assert data.dataset is not None
                if create_datasets:
                    from_work_dir = output.from_work_dir
                    if from_work_dir is not None:
                        data.dataset.created_from_basename = os.path.basename(from_work_dir)
                if hidden is None:
                    hidden = planner.hidden(output)
                if hidden:
                    data.visible = False
                if dataset_collection_elements is not None and name in dataset_collection_elements:
                    dataset_collection_elements[name].hda = data
                trans.sa_session.add(data)
                if not completed_job:
                    trans.app.security_agent.set_all_dataset_permissions(
                        data.dataset, output_permissions, new=True, flush=False
                    )
            data.copy_tags_to(preserved_tags.values())

            # This may not be necessary with the new parent/child associations
            data.designation = name
            # Copy metadata from one of the inputs if requested.

            # metadata source can be either a string referencing an input
            # or an actual object to copy.
            metadata_source = output.metadata_source
            if metadata_source:
                if isinstance(metadata_source, str):
                    metadata_source = inp_data.get(metadata_source)

            if metadata_source is not None:
                data.init_meta(copy_from=metadata_source)
            else:
                data.init_meta()
            # Take dbkey from LAST input
            data.dbkey = str(input_dbkey)
            # Set state
            if completed_job:
                data.blurb = completed_data.blurb
                data.peek = completed_data.peek
                # Copy metadata files into rows this output owns, so purging completed_data keeps them.
                data.metadata = completed_data.metadata
            else:
                data.blurb = "queued"
            # Set output label
            data.name = planner.name(output, data)
            # Store output
            out_data[name] = data
            if output.actions:
                # Apply pre-job tool-output-dataset actions; e.g. setting metadata, changing format
                output_action_params: dict[str, Any] = dict(out_data)
                output_action_params.update(planner.params)
                output_action_params["__python_template_version__"] = tool.python_template_version
                output.actions.apply_action(data, output_action_params)
            # Flush all datasets at once.
            return data

        child_dataset_names: set[str] = set()

        def known_element_identifiers(output, create_element) -> list[dict[str, Any]]:
            """Build the element identifiers of an output collection whose structure is known up front."""
            element_identifiers: list[dict[str, Any]] = []
            known_outputs = output.known_outputs(input_collections, app.dataset_collection_manager.type_registry)
            # Just to echo TODO elsewhere - this should be restructured to allow
            # nested collections.
            for output_part_def in known_outputs:
                # Add elements to top-level collection, unless nested...
                current_element_identifiers = element_identifiers
                current_collection_type = output.structure.collection_type
                assert current_collection_type

                for parent_id in output_part_def.parent_ids or []:
                    # Get subcollection type
                    # TODO: replace following line with formal abstractions for doing this.
                    current_collection_type = current_collection_type.partition(":")[2]
                    name_to_index = {value["name"]: index for (index, value) in enumerate(current_element_identifiers)}
                    if parent_id not in name_to_index:
                        if parent_id not in current_element_identifiers:
                            index = len(current_element_identifiers)
                            current_element_identifiers.append(
                                dict(
                                    name=parent_id,
                                    collection_type=current_collection_type,
                                    src="new_collection",
                                    element_identifiers=[],
                                )
                            )
                        else:
                            index = name_to_index[parent_id]
                    current_element_identifiers = current_element_identifiers[index]["element_identifiers"]

                current_element_identifiers.append(
                    {
                        "__object__": create_element(output_part_def),
                        "name": output_part_def.element_identifier,
                    }
                )
            return element_identifiers

        def handle_collection_part(output_part_def):
            effective_output_name = output_part_def.effective_output_name
            child_dataset_names.add(effective_output_name)
            element = handle_output(effective_output_name, output_part_def.output_def, hidden=True)
            history.stage_addition(element)
            # TODO: this shouldn't exist in the top-level of the history at all
            # but for now we are still working around that by hiding the contents
            # there.
            # Following hack causes dataset to no be added to history...
            trans.sa_session.add(element)
            return element

        for name, output in planner.included_outputs():
            handle_output_timer = ExecutionTimer()
            if tool_output_is_collection(output):  # Only XML tools include collections in tool.outputs
                if completed_job and dataset_collection_elements and name in dataset_collection_elements:
                    # Output collection is mapped over and has already been copied from original job
                    continue
                if output.dynamic_structure:
                    element_kwds = dict(elements=app.dataset_collection_manager.ELEMENTS_UNINITIALIZED)
                else:
                    element_kwds = dict(
                        element_identifiers=known_element_identifiers(output, handle_collection_part),
                        fields=output.structure.fields,
                    )
                output_collections.create_collection(
                    output=output, name=name, completed_job=completed_job, **element_kwds
                )
                log.info(f"Handled collection output named {name} for tool {tool.id} {handle_output_timer}")
            else:
                handle_output(name, output)
                log.info(f"Handled output named {name} for tool {tool.id} {handle_output_timer}")

        # A mapped-over job fills the implicit collection element of an output that its filters
        # drop with a skipped placeholder, the null value a skipped job produces. The placeholders
        # are not outputs of the job, the tool never writes them.
        placeholders: list[HistoryDatasetAssociation] = []
        if dataset_collection_elements is not None:
            placeholder_permissions = (
                output_permissions if not completed_job else app.security_agent.history_get_default_permissions(history)
            )

            def skipped_placeholder(name, output) -> HistoryDatasetAssociation:
                data = HistoryDatasetAssociation(extension="expression.json", create_dataset=True, flush=False)
                assert data.dataset is not None
                data.visible = False
                data.designation = name
                data.dbkey = str(input_dbkey)
                data.name = planner.name(output, data)
                data.info = "Not produced, the output filter excluded this output for this element."
                trans.sa_session.add(data)
                app.security_agent.set_all_dataset_permissions(
                    data.dataset, placeholder_permissions, new=True, flush=False
                )
                history.stage_addition(data)
                placeholders.append(data)
                return data

            for name, output in planner.excluded_outputs():
                if name not in dataset_collection_elements:
                    continue
                if tool_output_is_collection(output):
                    collection_type = output_collection_type(
                        trans, output, input_collections, input_collection_parameters
                    )
                    element_identifiers = (
                        []
                        if output.dynamic_structure
                        else known_element_identifiers(
                            output,
                            lambda part: skipped_placeholder(part.effective_output_name, part.output_def),
                        )
                    )
                    dc = app.dataset_collection_manager.create_dataset_collection(
                        trans,
                        collection_type=collection_type,
                        element_identifiers=element_identifiers,
                        fields=output.structure.fields,
                    )
                    dc.mark_as_populated()
                    dataset_collection_elements[name].child_collection = dc
                else:
                    dataset_collection_elements[name].hda = skipped_placeholder(name, output)

        add_datasets_timer = tool.app.execution_timer_factory.get_timer(
            "internals.galaxy.tools.actions.add_datasets",
            "Added output datasets to history",
        )
        # Add all the top-level (non-child) datasets to the history unless otherwise specified
        for name, data in out_data.items():
            if name not in incoming and name not in child_dataset_names:
                # don't add already existing datasets, i.e. async created
                history.stage_addition(data)
        history.add_pending_items(set_output_hid=set_output_hid)

        log.info(add_datasets_timer)
        job_setup_timer = ExecutionTimer()
        # Create the job object
        job, galaxy_session = self._new_job_for_session(trans, tool, history)
        if skip:
            job.state = job.states.SKIPPED
            for output_collection in output_collections.out_collections.values():
                output_collection.mark_as_populated()
            for hdca in output_collections.out_collection_instances.values():
                hdca.visible = False
                hdca.collection.mark_as_populated()
            object_store_populator = ObjectStorePopulator(trans.app, trans.user)
            for data in out_data.values():
                data.set_skipped(object_store_populator, replace_dataset=False)
        if placeholders:
            placeholder_populator = ObjectStorePopulator(trans.app, trans.user)
            for data in placeholders:
                data.set_skipped(placeholder_populator, replace_dataset=False)
        job.preferred_object_store_id = preferred_object_store_id
        self._handle_credentials_context(trans.sa_session, job, credentials_context)
        self._record_inputs(trans, tool, job, incoming, inp_data, inp_dataset_collections)
        self._record_outputs(job, out_data, output_collections)
        if completed_job:
            # The outputs are the cached job's datasets, possibly another user's from a published history
            history.charge_added_datasets(job.output_hdas())
        if completed_job:
            job.set_copied_from_job_id(completed_job.id)
        trans.sa_session.add(job)
        # Remap any outputs if this is a rerun and the user chose to continue dependent jobs
        # This functionality requires tracking jobs in the database.
        if app.config.track_jobs_in_database and rerun_remap_job_id is not None:
            self._remap_job_on_rerun(
                trans=trans,
                tool=tool,
                galaxy_session=galaxy_session,
                rerun_remap_job_id=rerun_remap_job_id,
                current_job=job,
                out_data=out_data,
            )
        # execute immediate post job actions and associate post job actions that are to be executed after the job is complete;
        # after the remap, so the changes asked for this run win over the inherited ones of a workflow step
        if job_callback:
            job_callback(job)
        log.info(f"Setup for job {job.log_str()} complete, ready to be enqueued {job_setup_timer}")

        # Some tools are not really executable, but jobs are still created for them ( for record keeping ).
        # Examples include tools that redirect to other applications ( epigraph ).  These special tools must
        # include something that can be retrieved from the params ( e.g., REDIRECT_URL ) to keep the job
        # from being queued.
        if "REDIRECT_URL" in incoming:
            # Get the dataset - there should only be 1
            for name in inp_data.keys():
                dataset = inp_data[name]
            redirect_url = tool.parse_redirect_url(dataset, incoming)
            # GALAXY_URL should be include in the tool params to enable the external application
            # to send back to the current Galaxy instance
            GALAXY_URL = incoming.get("GALAXY_URL", None)
            assert GALAXY_URL is not None, "GALAXY_URL parameter missing in tool config."
            redirect_url += f"&GALAXY_URL={GALAXY_URL}"
            # Job should not be queued, so set state to ok
            job.set_state(Job.states.OK)
            job.info = f"Redirected to: {redirect_url}"
            trans.sa_session.add(job)
            trans.sa_session.commit()
            cast("GalaxyWebTransaction", trans).response.send_redirect(redirect_url)
        else:
            if flush_job:
                # Set HID and add to history.
                job_flush_timer = ExecutionTimer()
                trans.sa_session.commit()
                log.info(f"Flushed transaction for job {job.log_str()} {job_flush_timer}")

        return job, out_data, history

    def _remap_job_on_rerun(
        self,
        trans: ProvidesHistoryContext,
        tool: "Tool",
        galaxy_session: model.GalaxySession | None,
        rerun_remap_job_id: int,
        current_job: Job,
        out_data,
    ):
        """
        Re-connect dependent datasets for a job that is being rerun (because it failed initially).

        If a job fails, the user has the option to try the job again with changed parameters.
        To be able to resume jobs that depend on this jobs output datasets we change the dependent's job
        input datasets to be those of the job that is being rerun.
        """
        old_job = trans.sa_session.get(Job, rerun_remap_job_id)
        if not old_job:
            # I don't think that can really happen
            raise RequestParameterInvalidException("rerun_remap_job_id parameter is invalid")
        old_tool = trans.app.toolbox.get_tool(old_job.tool_id, exact=False)
        new_tool = trans.app.toolbox.get_tool(current_job.tool_id, exact=False)
        if old_tool and new_tool and old_tool.old_id != new_tool.old_id:
            # If we currently only have the old or new tool installed we'll find the other tool anyway with `exact=False`.
            # If we don't have the tool at all we'll fail anyway, no need to worry here.
            raise RequestParameterInvalidException(
                f"Old tool id ({old_job.tool_id}) does not match rerun tool id ({current_job.tool_id})"
            )
        if trans.user is not None:
            if old_job.user_id != trans.user.id:
                raise RequestParameterInvalidException(
                    "Cannot remap job dependencies for job not created by current user."
                )
        elif trans.user is None and galaxy_session:
            if old_job.session_id != galaxy_session.id:
                raise RequestParameterInvalidException(
                    "Cannot remap job dependencies for job not created by current user."
                )
        else:
            raise AuthenticationRequired("Authentication required to remap job dependencies")
        # Need to flush here so that referencing outputs by id works
        session = trans.sa_session()
        try:
            session.expire_on_commit = False
            session.commit()
        finally:
            session.expire_on_commit = True
        try:
            # Start by hiding current job outputs before taking over the old job's (implicit) outputs.
            current_job.hide_outputs(flush=False)
            # Duplicate the PJAs of the old job before remap. The output changes asked for a tool
            # run come with the rerun request when the rerun form restores them; other actions,
            # e.g. of a remapped workflow job, stay.
            keep_all = job_belongs_to_workflow(old_job) or not form_restores_output_changes(tool)
            for pjaa in old_job.post_job_actions:
                if keep_all or not is_requested_output_change(pjaa.post_job_action):
                    current_job.add_post_job_action(pjaa.post_job_action)
            if old_job.workflow_invocation_step:
                replacement_dict = {}
                for parameter in old_job.workflow_invocation_step.workflow_invocation.input_parameters:
                    if parameter.type == WorkflowRequestInputParameter.types.REPLACEMENT_PARAMETERS:
                        replacement_dict[parameter.name] = parameter.value
                for pja in old_job.workflow_invocation_step.workflow_step.post_job_actions:
                    # execute immediate actions here, with workflow context.
                    if pja.action_type in ActionBox.immediate_actions:
                        ActionBox.execute(trans.app, trans.sa_session, pja, current_job, replacement_dict)
            for p in old_job.parameters:
                if is_element_identifier_parameter(p.name):
                    current_job.parameters.append(p.copy())
            remapped_hdas = self.__remap_data_inputs(old_job=old_job, current_job=current_job)
            for jtod in old_job.output_datasets:
                for job_to_remap, jtid in [(jtid.job, jtid) for jtid in jtod.dataset.dependent_jobs]:
                    if (trans.user is not None and job_to_remap.user_id == trans.user.id) or (
                        trans.user is None and galaxy_session and job_to_remap.session_id == galaxy_session.id
                    ):
                        self.__remap_parameters(job_to_remap, jtid, jtod, out_data)
                        trans.sa_session.add(job_to_remap)
                        trans.sa_session.add(jtid)
                        job_to_remap.resume()
                jtod.dataset.visible = False
                trans.sa_session.add(jtod)
            for jtodc in old_job.output_dataset_collection_instances:
                # Update JobToOutputDatasetCollectionAssociation to the current job
                jtodc.job = current_job
                hdca = jtodc.dataset_collection_instance
                hdca.collection.replace_failed_elements(remapped_hdas)
                if hdca.implicit_collection_jobs:
                    for job in hdca.implicit_collection_jobs.jobs:
                        if job.job_id == old_job.id:
                            job.job_id = current_job.id
                hdca.update()
            for jtoidca in old_job.output_dataset_collections:
                jtoidca.dataset_collection.replace_failed_elements(remapped_hdas)
        except Exception:
            log.exception("Cannot remap rerun dependencies.")

    def __remap_data_inputs(self, old_job, current_job):
        """Record output datasets from old_job and build a dictionary that maps the old output HDAs to the new output HDAs."""
        remapped_hdas = {}
        old_output_datasets = {jtod.name: jtod.dataset for jtod in old_job.output_datasets}
        for jtod in current_job.output_datasets:
            remapped_hdas[old_output_datasets[jtod.name]] = jtod.dataset
        return remapped_hdas

    def __remap_parameters(self, job_to_remap, jtid, jtod, out_data):
        input_values = {p.name: json.loads(p.value) for p in job_to_remap.parameters if p.value is not None}
        old_dataset_id = jtod.dataset_id
        new_dataset_id = out_data[jtod.name].id
        input_values = update_dataset_ids(input_values, {old_dataset_id: new_dataset_id}, src="hda")
        for p in job_to_remap.parameters:
            if p.name in input_values:
                p.value = json.dumps(input_values[p.name])
        if job_to_remap.tool_state:
            # Jobs from tool requests are evaluated from this state, which names the inputs by id.
            job_to_remap.tool_state = update_dataset_ids(
                job_to_remap.tool_state, {old_dataset_id: new_dataset_id}, src="hda"
            )
        jtid.dataset = out_data[jtod.name]
        jtid.dataset.hid = jtod.dataset.hid
        log.info(f"Job {job_to_remap.id} input HDA {jtod.dataset.id} remapped to new HDA {jtid.dataset.id}")

    def _add_input_details(self, tool: "Tool", incoming: ToolStateJobInstancePopulatedT, inp_data) -> str:
        """Add the dbkey, ``__input_ext`` and element identifiers of the inputs to ``incoming``.

        Output filters and labels read them. Returns the datatype of the inputs that outputs with
        ``format="input"`` take.
        """
        input_dbkey = incoming.get(DBKEY, "?")
        for name, data in reversed(list(inp_data.items())):
            if not data:
                continue
            if data.dbkey not in [None, "?"]:
                input_dbkey = data.dbkey
            identifier = getattr(data, "element_identifier", None)
            if identifier is not None:
                incoming[element_identifier_parameter(name)] = identifier
        input_ext = input_ext_for(tool, inp_data)
        incoming[DBKEY] = input_dbkey
        incoming["__input_ext"] = input_ext
        return input_ext

    def _output_planner(
        self,
        trans: ProvidesHistoryContext,
        tool: "Tool",
        incoming: ToolStateJobInstancePopulatedT,
        history: History,
        inp_data: LegacyUnprefixedDict,
        inp_dataset_collections: LegacyUnprefixedDict,
        input_ext: str,
        on_text: str,
        execution_cache: ToolExecutionCache,
        job_params=None,
        mapping_over: bool = False,
        input_collection_parameters: dict[str, BaseDataToolParameter] | None = None,
        unconverted_inputs: Iterable[str] = (),
    ) -> OutputPlanner:
        """Return the planner of the outputs of a job with the prepared ``incoming`` and inputs."""
        # wrapped params are used by change_format action and by output.label; only perform this wrapping once, as needed
        wrapped_params = self._wrapped_params(trans, tool, incoming, inp_data)
        return OutputPlanner(
            trans,
            tool,
            self,
            incoming,
            wrapped_params.params,
            inp_data,
            inp_dataset_collections.map_values(lambda pairs: pairs[0][0]),
            input_ext,
            on_text,
            history=history,
            job_params=job_params,
            execution_cache=execution_cache,
            mapping_over=mapping_over,
            input_collection_parameters=input_collection_parameters or {},
            unconverted_inputs=unconverted_inputs,
        )

    def preview_output_planner(
        self,
        trans: ProvidesHistoryContext,
        tool: "Tool",
        incoming: ToolStateJobInstancePopulatedT,
        history: History,
        collection_info: MatchingCollections | None = None,
    ) -> OutputPlanner:
        """Return the output planner for a job with ``incoming`` without creating anything.

        Input access is checked as for a run. Inputs that would need a new datatype conversion
        stay unconverted; the planner names them in ``unconverted_inputs``. ``chromInfo`` is not
        resolved.
        """
        self._check_access(tool, trans)
        # The planner reads what is added to the params; the request keeps its own.
        incoming = dict(incoming)
        execution_cache = ToolExecutionCache(trans)
        inp_dataset_collections, input_collection_parameters = self.collect_input_dataset_collections(tool, incoming)
        input_conversions = RecordUnconvertedInputs()
        inp_data, _ = self._collect_input_datasets(
            tool,
            incoming,
            trans,
            history,
            current_user_roles=execution_cache.current_user_roles,
            collection_info=collection_info,
            input_conversions=input_conversions,
        )
        on_text = self._get_on_text(inp_data, inp_dataset_collections)
        input_ext = self._add_input_details(tool, incoming, inp_data)
        # Finding the chromosome lengths can convert the fasta of a custom build.
        incoming[CHROM_INFO] = None
        return self._output_planner(
            trans,
            tool,
            incoming,
            history,
            inp_data,
            inp_dataset_collections,
            input_ext,
            on_text,
            execution_cache,
            mapping_over=collection_info is not None,
            input_collection_parameters=input_collection_parameters,
            unconverted_inputs=input_conversions.names,
        )

    def _wrapped_params(
        self,
        trans: ProvidesHistoryContext,
        tool: "Tool",
        incoming: "ToolStateJobInstancePopulatedT",
        input_datasets: LegacyUnprefixedDict | None = None,
    ) -> WrappedParameters:
        wrapped_params = WrappedParameters(trans, tool, incoming, input_datasets=input_datasets)
        return wrapped_params

    def _get_on_text(self, inp_data, inp_dataset_collections):
        input_hids = []
        collection_hids = []
        for collections in inp_dataset_collections.values():
            for dataset_collection, _ in collections:
                if isinstance(dataset_collection, HistoryDatasetCollectionAssociation):
                    assert dataset_collection.hid
                    collection_hids.append(dataset_collection.hid)

        for input_name in inp_data:
            data = inp_data[input_name]
            # Skip collection inputs and any suffixed dataset names derived from them (e.g., "datasets1", "datasets2")
            if input_name in inp_dataset_collections:
                continue
            # Also skip if the name starts with a collection input key and the remainder is a numeric suffix
            if any(input_name.startswith(key) and input_name[len(key) :].isdigit() for key in inp_dataset_collections):
                continue
            if getattr(data, "hid", None):
                input_hids.append(data.hid)
        return on_text_for_dataset_and_collections(dataset_hids=input_hids, collection_hids=collection_hids)

    def _new_job_for_session(
        self, trans: ProvidesHistoryContext, tool: "Tool", history: History | None
    ) -> tuple[Job, model.GalaxySession | None]:
        job = Job()
        job.galaxy_version = trans.app.config.version_major
        galaxy_session = None

        if hasattr(trans, "get_galaxy_session"):
            galaxy_session = trans.get_galaxy_session()
            # If we're submitting from the API, there won't be a session.
            if isinstance(galaxy_session, model.GalaxySession):
                job.session_id = model.cached_id(galaxy_session)
        if trans.user is not None:
            job.user_id = model.cached_id(trans.user)
            job.user = trans.user
        if history:
            job.history_id = model.cached_id(history)
            job.history = history
        job.tool_id = tool.id
        try:
            # For backward compatibility, some tools may not have versions yet.
            job.tool_version = tool.version
        except AttributeError:
            job.tool_version = "1.0.0"
        if tool.dynamic_tool:
            job.dynamic_tool_id = model.cached_id(tool.dynamic_tool)
        return job, galaxy_session

    def _handle_credentials_context(
        self, sa_session: galaxy_scoped_session, job: Job, credentials_context: CredentialsContext | None
    ) -> None:
        if credentials_context is None:
            return

        # Create database associations for vault-based credentials
        for service_context in credentials_context.root:
            association = JobCredentialsContextAssociation(
                job=job,
                user_credentials_id=service_context.user_credentials_id,
                service_name=service_context.name,
                service_version=service_context.version,
                selected_group_id=service_context.selected_group.id,
                selected_group_name=service_context.selected_group.name,
            )
            sa_session.add(association)

    def _record_inputs(self, trans: ProvidesHistoryContext, tool, job, incoming, inp_data, inp_dataset_collections):
        # FIXME: Don't need all of incoming here, just the defined parameters
        #        from the tool. We need to deal with tools that pass all post
        #        parameters to the command as a special case.
        reductions: dict[str, list[str]] = {}
        for name, dataset_collection_info_pairs in inp_dataset_collections.items():
            for dataset_collection, reduced in dataset_collection_info_pairs:
                if reduced:
                    if name not in reductions:
                        reductions[name] = []
                    reductions[name].append(dataset_collection)

                # TODO: verify can have multiple with same name, don't want to lose traceability
                if isinstance(dataset_collection, model.HistoryDatasetCollectionAssociation):
                    job.add_input_dataset_collection(name, dataset_collection)
                elif isinstance(dataset_collection, model.DatasetCollectionElement):
                    job.add_input_dataset_collection_element(name, dataset_collection)
                elif isinstance(dataset_collection, CollectionAdapter):
                    adapter = dataset_collection
                    # we are recording the adapter json in the database for tracking but it isn't
                    # actually used in the code and we don't track the adapter json for like list
                    # of datasets -> collection adaption because it isn't clear where to track that
                    # (see elif isinstance(adapting, list) branch below).
                    adapting = adapter.adapting
                    adapter_model = cast(BaseModel, adapter.to_adapter_model())
                    if isinstance(adapting, model.DatasetCollectionElement):
                        job.add_input_dataset_collection_element(
                            name, adapting, adapter_json=adapter_model.model_dump()
                        )
                    elif isinstance(adapting, model.HistoryDatasetAssociation):
                        job.add_input_dataset(name, dataset=adapting, adapter_json=adapter_model.model_dump())
                    elif isinstance(adapting, list):
                        for element in adapting:
                            input_key = f"{name}|__adapter_part__|{element.element_identifier}"
                            job.add_input_dataset(input_key, dataset=element.hda)
                else:
                    log.info(f"not recording something as a collection in here... for name {name}")

        # If this an input collection is a reduction, we expanded it for dataset security, type
        # checking, and such, but the persisted input must be the original collection
        # so we can recover things like element identifier during tool command evaluation.
        def restore_reduction_visitor(input, value, prefix, parent=None, prefixed_name=None, **kwargs):
            if prefixed_name in reductions and isinstance(input, DataToolParameter):
                target_dict = parent
                if not target_dict:
                    target_dict = incoming

                target_dict[input.name] = []
                for reduced_collection in reductions[prefixed_name]:
                    if hasattr(reduced_collection, "child_collection"):
                        target_dict[input.name].append({"id": model.cached_id(reduced_collection), "src": "dce"})
                    else:
                        target_dict[input.name].append({"id": model.cached_id(reduced_collection), "src": "hdca"})

        if reductions:
            tool.visit_inputs(incoming, restore_reduction_visitor)

        for name, value in tool.params_to_strings(incoming, trans.app).items():
            job.add_parameter(name, value)
        self._record_input_datasets(trans, job, inp_data)

    def _record_outputs(
        self, job: Job, out_data: Mapping[str, "DatasetInstance"], output_collections: "OutputCollections"
    ):
        out_collections = output_collections.out_collections
        out_collection_instances = output_collections.out_collection_instances
        for name, dataset in out_data.items():
            assert isinstance(dataset, HistoryDatasetAssociation)
            job.add_output_dataset(name, dataset)
        for name, dataset_collection in out_collections.items():
            job.add_implicit_output_dataset_collection(name, dataset_collection)
        for name, dataset_collection_instance in out_collection_instances.items():
            job.add_output_dataset_collection(name, dataset_collection_instance)
            dataset_collection_instance.job = job

    def _record_input_datasets(self, trans: ProvidesHistoryContext, job, inp_data):
        for name, dataset in inp_data.items():
            # TODO: figure out why can't pass dataset_id here.
            job.add_input_dataset(name, dataset=dataset)

    def get_output_name(
        self,
        output,
        dataset=None,
        tool=None,
        on_text=None,
        trans: ProvidesHistoryContext | None = None,
        incoming=None,
        history=None,
        params=None,
        job_params=None,
    ) -> str:
        if output.label:
            return tool.render_output_label(output.label, params, on_text, tool_state=incoming)
        else:
            return self._get_default_data_name(
                dataset,
                tool,
                on_text=on_text,
                trans=trans,
                incoming=incoming,
                history=history,
                params=params,
                job_params=job_params,
            )

    def _get_default_data_name(
        self,
        dataset,
        tool,
        on_text=None,
        trans: ProvidesHistoryContext | None = None,
        incoming=None,
        history=None,
        params=None,
        job_params=None,
        **kwd,
    ):
        name = tool.name
        if on_text:
            name += f" on {on_text}"
        return name


class OutputCollections:
    """Keeps track of collections (DC or HDCA) created by actions.

    Actions do fairly different things depending on whether we are creating
    just part of an collection or a whole output collection (mapping_over_collection
    parameter).
    """

    def __init__(
        self,
        trans: ProvidesHistoryContext,
        history,
        tool,
        tool_action,
        input_collections,
        input_collection_parameters,
        dataset_collection_elements,
        on_text,
        incoming,
        params,
        job_params,
        tags: PreservedTagsT,
        hdca_tags: PreservedTagsT,
    ):
        self.trans = trans
        self.tag_handler = trans.tag_handler
        self.history = history
        self.tool = tool
        self.tool_action = tool_action
        self.input_collections = input_collections
        self.input_collection_parameters = input_collection_parameters
        self.dataset_collection_elements = dataset_collection_elements
        self.on_text = on_text
        self.incoming = incoming
        self.params = params
        self.job_params = job_params
        self.out_collections: dict[str, DatasetCollection] = {}
        self.out_collection_instances: dict[str, HistoryDatasetCollectionAssociation] = {}
        self.tags = tags  # all inherited tags
        self.hdca_tags = hdca_tags  # only tags inherited from input HDCAs

    def create_collection(
        self, output, name, collection_type=None, completed_job=None, propagate_hda_tags=True, **element_kwds
    ):
        input_collections = self.input_collections
        collections_manager = self.trans.app.dataset_collection_manager
        collection_type = collection_type or output_collection_type(
            self.trans, output, input_collections, self.input_collection_parameters
        )

        if "elements" in element_kwds:

            def check_elements(elements):
                if hasattr(elements, "items"):  # else it is ELEMENTS_UNINITIALIZED object.
                    for value in elements.values():
                        # Either a HDA (if) or a DatasetCollection or a recursive dict.
                        if getattr(value, "history_content_type", None) == "dataset":
                            assert value.history is not None or value.history_id is not None
                        elif hasattr(value, "dataset_instances"):
                            for dataset in value.dataset_instances:
                                assert dataset.history is not None or dataset.history_id is not None
                        else:
                            assert value["src"] == "new_collection"
                            check_elements(value["elements"])

            elements = element_kwds["elements"]
            check_elements(elements)

        if self.dataset_collection_elements is not None:
            dc = collections_manager.create_dataset_collection(
                self.trans, collection_type=collection_type, **element_kwds
            )
            if name in self.dataset_collection_elements:
                self.dataset_collection_elements[name].child_collection = dc
                # self.trans.sa_session.add(self.dataset_collection_elements[name])
            self.out_collections[name] = dc
        else:
            hdca_name = self.tool_action.get_output_name(
                output,
                None,
                self.tool,
                self.on_text,
                self.trans,
                self.incoming,
                self.history,
                self.params,
                self.job_params,
            )
            hdca = collections_manager.create(
                self.trans,
                self.history,
                name=hdca_name,
                collection_type=collection_type,
                trusted_identifiers=True,
                tags=self.tags if propagate_hda_tags else self.hdca_tags,
                set_hid=False,
                flush=False,
                completed_job=completed_job,
                output_name=name,
                **element_kwds,
            )
            # name here is name of the output element - not name
            # of the hdca.
            self.history.stage_addition(hdca)
            self.out_collection_instances[name] = hdca
