"""
Classes encapsulating galaxy tools and tool configuration.
"""

import json
import logging
import math
import os
import re
import tarfile
import tempfile
from collections.abc import (
    Iterator,
    Mapping,
    MutableMapping,
    Sequence,
)
from contextlib import (
    contextmanager,
    nullcontext,
)
from datetime import datetime
from itertools import (
    chain,
    islice,
)
from typing import (
    Any,
    cast,
    Optional,
    TYPE_CHECKING,
)
from urllib.parse import (
    unquote_plus,
    urlencode,
)
from uuid import UUID

import webob.exc
from packaging.version import Version
from sqlalchemy import (
    delete,
    func,
    select,
)

from galaxy import (
    exceptions,
    model,
)
from galaxy.exceptions import (
    RequestParameterInvalidException,
    ToolInputsNotOKException,
    ToolInputsNotReadyException,
)
from galaxy.job_execution import output_collect
from galaxy.job_execution.compute_environment import dataset_path_to_extra_path
from galaxy.job_execution.output_collect import (
    BaseJobContext,
    MetadataSourceProvider,
    PermissionProvider,
)
from galaxy.job_execution.setup import (
    ensure_configs_directory,
    JobWorkingDirectory,
)
from galaxy.managers.credentials import build_credentials_context_response
from galaxy.metadata import get_metadata_compute_strategy
from galaxy.model import (
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    InpDataDictT,
    Job,
    JobToOutputDatasetAssociation,
    OutDataDictT,
    StoredWorkflow,
    ToolRequest,
)
from galaxy.model.dataset_collections.matching import MatchingCollections
from galaxy.model.dataset_collections.types.paired_or_unpaired import SINGLETON_IDENTIFIER
from galaxy.model.dataset_collections.types.sample_sheet_workbook import _sample_sheet_to_list_collection_type
from galaxy.model.store.discover import safe_path_from_directory
from galaxy.objectstore import ObjectStorePopulator
from galaxy.schema.credentials import CredentialsContext
from galaxy.schema.tool_outputs import (
    ToolOutputActions,
    ToolOutputsPreview,
)
from galaxy.tool_shed.util.repository_util import get_installed_repository
from galaxy.tool_shed.util.shed_util_common import (
    has_local_image_paths,
    make_image_paths_relative,
    set_image_paths,
    strip_path_to_images,
)
from galaxy.tool_util.abstract_tool import AbstractTool
from galaxy.tool_util.deps import (
    build_dependency_manager,
    CachedDependencyManager,
    NullDependencyManager,
)
from galaxy.tool_util.deps.requirements import CredentialsRequirement
from galaxy.tool_util.fetcher import ToolLocationFetcher
from galaxy.tool_util.identifiers import uri_safe_tool_id
from galaxy.tool_util.loader import template_macro_params
from galaxy.tool_util.loader_directory import looks_like_a_tool
from galaxy.tool_util.ontologies.ontology_data import expand_ontology_data
from galaxy.tool_util.output_checker import DETECTED_JOB_STATE
from galaxy.tool_util.parameters import (
    fill_static_defaults,
    input_models_for_pages,
    JobInternalToolState,
    RequestInternalDereferencedToolState,
    UnmodelableToolInputs,
    validate_against_model,
)
from galaxy.tool_util.parameters.data_inputs import (
    data_inputs_for_parameters,
    ToolDataInput,
)
from galaxy.tool_util.parser import (
    get_tool_source,
    RequiredFiles,
)
from galaxy.tool_util.parser.interface import (
    InputSource,
    PageSource,
    ToolSource,
)
from galaxy.tool_util.parser.output_objects import (
    ToolOutputBase,
    ToolOutputCollection,
)
from galaxy.tool_util.parser.util import (
    parse_profile_version,
    parse_tool_version_with_defaults,
)
from galaxy.tool_util.parser.xml import (
    XmlPageSource,
    XmlToolSource,
)
from galaxy.tool_util.parser.yaml import YamlToolSource
from galaxy.tool_util.patches import (
    patches_as_dicts,
    ToolPatchInfo,
)
from galaxy.tool_util.provided_metadata import (
    NullToolProvidedMetadata,
    parse_tool_provided_metadata,
)
from galaxy.tool_util.toolbox import (
    AbstractToolBox,
    AbstractToolTagManager,
    panel_item_types,
    ToolLoadConfigurationConflict,
    ToolLoadError,
    ToolSection,
)
from galaxy.tool_util.toolbox.base import (
    ToolConfRepository,
    ToolLike,
)
from galaxy.tool_util.toolbox.entry import (
    ToolPanelEntry,
    ToolShedRepositoryInfo,
)
from galaxy.tool_util.toolbox.views.sources import StaticToolBoxViewSources
from galaxy.tool_util.verify.interactor import ToolTestDescription
from galaxy.tool_util.verify.test_data import TestDataNotFoundError
from galaxy.tool_util.version import (
    parse_tool_version,
    parse_version,
)
from galaxy.tool_util.version_updates import WORKFLOW_SAFE_TOOL_VERSION_UPDATES
from galaxy.tool_util.version_util import AnyVersionT
from galaxy.tool_util_models import (
    lift_user_tool_source,
    UserToolSource,
)
from galaxy.tool_util_models.parameters import (
    MaybeToolParameterBundle,
    ToolParameterBundleModel,
    ToolParameterT,
)
from galaxy.tool_util_models.tool_source import (
    HelpContent,
    JavascriptRequirement,
)
from galaxy.tool_util_models.untrusted import (
    is_loading_untrusted_tools,
    loading_untrusted_tools,
)
from galaxy.tools import expressions
from galaxy.tools.actions import (
    DefaultToolAction,
    ToolAction,
)
from galaxy.tools.actions.data_manager import DataManagerToolAction
from galaxy.tools.actions.data_source import DataSourceToolAction
from galaxy.tools.actions.model_operations import ModelOperationToolAction
from galaxy.tools.evaluation import (
    global_tool_errors,
    OUTPUT_PARAMETER_JSON_NAME,
)
from galaxy.tools.execution_helpers import ToolExecutionCache
from galaxy.tools.expressions.labels import render_yaml_tool_label
from galaxy.tools.imp_exp import JobImportHistoryArchiveWrapper
from galaxy.tools.job_parameters import (
    DATA_MANAGER_MODE,
    EXPORT_TO_URI,
    TEMPLATE_JOB_PARAMETERS,
)
from galaxy.tools.output_actions import (
    form_restores_output_changes,
    output_actions_of_job,
    post_job_actions_for_outputs,
)
from galaxy.tools.output_planning import planned_implicit_outputs
from galaxy.tools.parameters import (
    check_param,
    fill_dynamic_defaults,
    params_from_strings,
    params_to_incoming,
    params_to_json,
    params_to_json_internal,
    params_to_strings,
    populate_state,
    populate_state_async,
    qualify_legacy_data_input_reference,
    visit_input_values,
)
from galaxy.tools.parameters.basic import (
    BaseURLToolParameter,
    BooleanToolParameter,
    ColumnListParameter,
    DataCollectionToolParameter,
    DataToolParameter,
    HiddenToolParameter,
    ParameterValueError,
    SelectTagParameter,
    SelectToolParameter,
    ToolParameter,
)
from galaxy.tools.parameters.data_tables import (
    conditional_selectors,
    is_data_table_select,
    uses_data_table,
)
from galaxy.tools.parameters.dataset_matcher import (
    set_dataset_matcher_factory,
    unset_dataset_matcher_factory,
)
from galaxy.tools.parameters.grouping import (
    Conditional,
    ConditionalWhen,
    DroppedCaseValuesT,
    Repeat,
    Section,
    UploadDataset,
)
from galaxy.tools.parameters.input_translation import ToolInputTranslator
from galaxy.tools.parameters.meta import (
    expand_meta_parameters,
    expand_meta_parameters_async,
)
from galaxy.tools.parameters.pagination import OptionsPaginationT
from galaxy.tools.parameters.populate_model import populate_model
from galaxy.tools.parameters.workflow_utils import (
    RuntimeValue,
    workflow_building_modes,
)
from galaxy.tools.parameters.wrapped_json import json_wrap
from galaxy.tools.patches import apply_tool_patches
from galaxy.util import (
    asbool,
    in_directory,
    Params,
    parse_xml_string,
    string_as_bool,
    unicodify,
    UNKNOWN,
    XML,
)
from galaxy.util.bunch import Bunch
from galaxy.util.compression_utils import get_fileobj_raw
from galaxy.util.dictifiable import UsesDictVisibleKeys
from galaxy.util.expressions import ExpressionContext
from galaxy.util.json import (
    safe_loads,
    swap_inf_nan,
)
from galaxy.util.path import StrPath
from galaxy.util.rules_dsl import RuleSet
from galaxy.util.template import fill_template
from galaxy.util.tool_shed.common_util import (
    get_tool_shed_repository_url,
    get_tool_shed_url_from_tool_shed_registry,
)
from galaxy.version import VERSION_MAJOR
from galaxy.work.context import (
    proxy_work_context_for_history,
    WorkRequestContext,
)
from galaxy.workflow.scheduling_dependencies import (
    dataset_dependencies,
    ToolInputsNotReadyWithDependencies,
    unpopulated_collection_dependencies,
)
from ._types import (
    InputFormatT,
    ParameterValidationErrorsT,
    ToolRequestT,
    ToolStateDumpedToJsonInternalT,
    ToolStateDumpedToJsonT,
    ToolStateJobInstanceExpansionT,
    ToolStateJobInstancePopulatedT,
    ToolStateJobInstanceT,
)
from .execute import (
    DatasetCollectionElementsSliceT,
    DEFAULT_JOB_CALLBACK,
    DEFAULT_PREFERRED_OBJECT_STORE_ID,
    DEFAULT_RERUN_REMAP_JOB_ID,
    DEFAULT_SET_OUTPUT_HID,
    DEFAULT_USE_CACHED_JOB,
    execute as execute_sync,
    execute_async,
    ExecutionSlice,
    JobCallbackT,
    MappingParameters,
    ToolExecutionTracker,
)

if TYPE_CHECKING:
    from sqlalchemy.orm.scoping import scoped_session

    from galaxy.app import UniverseApplication
    from galaxy.jobs import JobToolConfiguration
    from galaxy.jobs.job_destination import JobDestination
    from galaxy.managers.context import (
        ProvidesAppContext,
        ProvidesHistoryContext,
        ProvidesUserContext,
    )
    from galaxy.managers.jobs import JobSearch
    from galaxy.model import (
        DynamicTool,
        LibraryFolder,
        Workflow,
    )
    from galaxy.model.tool_shed_install import ToolShedRepository
    from galaxy.objectstore import ObjectStore
    from galaxy.schema.states import JobState
    from galaxy.tool_util.provided_metadata import BaseToolProvidedMetadata
    from galaxy.tools.actions.metadata import SetMetadataToolAction
    from galaxy.tools.parameters import ToolInputsT

log = logging.getLogger(__name__)

REQUIRES_JS_RUNTIME_MESSAGE = (
    "The tool [%s] requires a nodejs runtime to execute "
    "but node or nodejs could not be found. Please contact the Galaxy adminstrator"
)

MODEL_TOOLS_PATH = os.path.abspath(os.path.dirname(__file__))
# Tools that require Galaxy's Python environment to be preserved.
GALAXY_LIB_TOOLS_UNVERSIONED = [
    "upload1",
    "send_to_cloud",
    "__DATA_FETCH__",
    "directory_uri",
    "export_remote",
    # Legacy tools bundled with Galaxy.
    "laj_1",
    "gff2bed1",
    "gff_filter_by_feature_count",
    "Interval_Maf_Merged_Fasta2",
    "GeneBed_Maf_Fasta2",
    "maf_stats1",
    "Interval2Maf_pairwise1",
    "MAF_To_Interval1",
    "MAF_filter",
    "MAF_To_Fasta1",
    "MAF_Reverse_Complement_1",
    "MAF_split_blocks_by_species1",
    "MAF_Limit_To_Species1",
    "maf_by_block_number1",
    # Converters
    "CONVERTER_bed_to_fli_0",
    "CONVERTER_gff_to_fli_0",
    "CONVERTER_gff_to_interval_index_0",
    "CONVERTER_maf_to_fasta_0",
    "CONVERTER_maf_to_interval_0",
    # Tools improperly migrated to the tool shed (devteam)
    "qualityFilter",
    "pileup_interval",
    "count_gff_features",
    "lastz_paired_reads_wrapper",
    "subRate1",
    "find_diag_hits",
    # Tools improperly migrated using Galaxy (from shed other)
    "column_join",
    "gd_coverage_distributions",  # Genome Diversity tools from miller-lab
    "gd_dpmix",
    "gd_pca",
    "gd_phylogenetic_tree",
    "gd_population_structure",
    "gd_prepare_population_structure",
]
# Tools that needed galaxy on the PATH in the past but no longer do along
# with the version at which they were fixed.
GALAXY_LIB_TOOLS_VERSIONED = {
    "meme_fimo": parse_version("5.0.5"),
    "Extract genomic DNA 1": parse_version("3.0.0"),
    "fetchflank": parse_version("1.0.1"),
    "gops_intersect_1": parse_version("1.0.0"),
    "lastz_wrapper_2": parse_version("1.3"),
    "PEsortedSAM2readprofile": parse_version("1.1.1"),
    "sam_to_bam": parse_version("1.1.3"),
    "sam_pileup": parse_version("1.1.3"),
    "vcf_to_maf_customtrack1": parse_version("1.0.1"),
    "secure_hash_message_digest": parse_version("0.0.2"),
    "join1": parse_version("2.1.3"),
    "wiggle2simple1": parse_version("1.0.1"),
    "CONVERTER_wiggle_to_interval_0": parse_version("1.0.1"),
    "aggregate_scores_in_intervals2": parse_version("1.1.4"),
    "CONVERTER_fastq_to_fqtoc0": parse_version("1.0.1"),
    "CONVERTER_tar_to_directory": parse_version("1.0.1"),
    "tabular_to_dbnsfp": parse_version("1.0.1"),
    "cufflinks": parse_version("2.2.1.3"),
    "Convert characters1": parse_version("1.0.1"),
    "substitutions1": parse_version("1.0.1"),
    "winSplitter": parse_version("1.0.1"),
    "Interval2Maf1": parse_tool_version("1.0.1+galaxy0"),
}


def tool_requires_galaxy_python_environment(
    *,
    tool_type: str,
    profile: float,
    preserve_python_environment: str,
    tool_shed: str | None,
    old_id: str | None,
    version: str | None,
) -> bool:
    """Return the runtime-environment policy from metadata available at population time."""
    if tool_type not in {
        "default",
        "manage_data",
        "interactive",
        "data_source",
        "data_source_async",
        "user_defined",
    }:
        return True
    if tool_type == "manage_data" and Version(str(profile)) < Version("18.09"):
        return True
    if tool_type == "data_source" and Version(str(profile)) < Version("21.09"):
        return True
    if tool_type == "data_source_async" and profile < 24.0:
        return True
    if preserve_python_environment == "always":
        return True
    if preserve_python_environment == "legacy_and_local" and tool_shed is None:
        return True
    if old_id in GALAXY_LIB_TOOLS_UNVERSIONED:
        return True
    if old_id is None:
        return False
    fixed_version = GALAXY_LIB_TOOLS_VERSIONED.get(old_id)
    if fixed_version is None:
        return False
    parsed_version = parse_tool_version(version or "")
    return parsed_version < fixed_version


def load_tool_action_class(module_name: str, class_name: str) -> type[ToolAction]:
    """Load and validate a configured tool action class."""
    module = __import__(module_name, globals(), locals(), [class_name])
    try:
        action_class: object = getattr(module, class_name)
    except AttributeError as exc:
        raise AttributeError(f"Tool action module {module_name!r} has no class {class_name!r}") from exc
    if not isinstance(action_class, type) or not issubclass(action_class, ToolAction):
        raise TypeError(f"Configured tool action {module_name}.{class_name} is not a ToolAction subclass")
    return action_class


def tool_produces_real_jobs(tool_type: str, action_module: tuple[str, str] | None) -> bool:
    """Return the action policy without constructing a complete tool."""
    if action_module is not None:
        action_class = load_tool_action_class(*action_module)
    else:
        action_class = tool_types.get(tool_type, Tool).default_tool_action
    return action_class.produces_real_jobs


def tool_runner_link(url_prefix: str, tool_id: str, is_data_source: bool) -> str:
    """Return the panel link for a tool; data sources go through the redirect.

    Built from ``galaxy_url_prefix`` rather than routes' ``url_for`` so the
    link does not depend on per-request state and can be cached across requests.
    """
    path = "tool_runner/data_source_redirect" if is_data_source else "tool_runner"
    return f"{url_prefix.rstrip('/')}/{path}?{urlencode({'tool_id': tool_id})}"


REQUIRE_FULL_DIRECTORY = {
    "includes": [{"path": "**", "path_type": "glob"}],
}
# Main script at the top level, helper modules imported from utils/
REQUIRE_PY_SCRIPTS_AND_UTILS = {
    "includes": [{"path": "*.py", "path_type": "glob"}, {"path": "utils/*", "path_type": "glob"}],
}
IMPLICITLY_REQUIRED_TOOL_FILES: dict[str, dict] = {
    "deseq2": {
        "version": parse_version("2.11.40.6"),
        "required": {"includes": [{"path": "*.R", "path_type": "glob"}]},
    },
    # minimum example:
    # "foobar": {"required": REQUIRE_FULL_DIRECTORY}
    # if no version is specified, all versions without explicit RequiredFiles will be selected
    # For tools whose declared <required_files> is incomplete, set "extend_declared": True to add
    # "required" to the declared includes. Such an entry must set "version", so that fixed
    # wrappers use their own list. Write +galaxyN bounds as "+galaxy.N", the form
    # Tool.version_object compares against.
    # charts.r sources the module script named by -m from the -w tool directory
    "charts": {"required": {"includes": [{"path": "*.r", "path_type": "glob"}]}},
    "circos": {"required": REQUIRE_FULL_DIRECTORY},
    "cp_image_math": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    # the script path sits in \'...\' inside a $'...' parallel argument
    "docking": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    "enumerate_charges": {"required": REQUIRE_FULL_DIRECTORY},
    # <required_files> lists extract_genomic_dna_utils.py but not the extract_genomic_dna.py it runs
    "Extract genomic DNA 1": {
        "version": parse_version("3.0.3+galaxy.5"),
        "extend_declared": True,
        "required": {"includes": [{"path": "extract_genomic_dna.py", "path_type": "literal"}]},
    },
    "fasta_compute_length": {"required": REQUIRE_PY_SCRIPTS_AND_UTILS},
    "fasta_concatenate0": {"required": REQUIRE_PY_SCRIPTS_AND_UTILS},
    "filter_tabular": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    "flanking_features_1": {"required": REQUIRE_PY_SCRIPTS_AND_UTILS},
    "gops_intersect_1": {"required": REQUIRE_PY_SCRIPTS_AND_UTILS},
    "gops_subtract_1": {"required": REQUIRE_PY_SCRIPTS_AND_UTILS},
    "maxquant": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    "maxquant_mqpar": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    "query_tabular": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    # ruvseq.R sources get_deseq_dataset.R from its own directory
    "ruvseq": {"required": {"includes": [{"path": "*.R", "path_type": "glob"}]}},
    # the script path sits in \"...\" inside an Rscript -e argument
    "seurat": {"required": {"includes": [{"path": "*.R", "path_type": "glob"}]}},
    "shasta": {"required": {"includes": [{"path": "configs/*", "path_type": "glob"}]}},
    "sqlite_to_tabular": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    "sucos_max_score": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
    # transformation_wrapper.R sources transformation_script.R from its own directory
    "Transformation": {"required": {"includes": [{"path": "*.R", "path_type": "glob"}]}},
    "translate_bed": {"required": {"includes": [{"path": "*.py", "path_type": "glob"}]}},
}


def _describe_default(input: ToolParameter, value: Any) -> str:
    """How a parameter's default reads in an upgrade message; runtime markers and datasets have no useful repr."""
    if isinstance(value, RuntimeValue):
        return "a value set at runtime"
    if isinstance(input, (DataToolParameter, DataCollectionToolParameter)):
        return f"'{input.to_text(value)}'"
    return f"'{value}'"


def implicitly_required_files(
    old_id: str | None, version: AnyVersionT, declared: RequiredFiles | None
) -> RequiredFiles | None:
    """Apply the IMPLICITLY_REQUIRED_TOOL_FILES backfill to a tool's declared required files."""
    lineage_requirement = IMPLICITLY_REQUIRED_TOOL_FILES.get(old_id) if old_id else None
    if lineage_requirement is None:
        return declared
    lineage_requirement_until = lineage_requirement.get("version")
    if declared is None:
        if lineage_requirement_until is None or version < lineage_requirement_until:
            return RequiredFiles.from_dict(lineage_requirement["required"])
        return declared
    if lineage_requirement.get("extend_declared") and lineage_requirement_until is not None:
        if version < lineage_requirement_until:
            backfill = RequiredFiles.from_dict(lineage_requirement["required"])
            return RequiredFiles(
                declared.includes + backfill.includes, declared.excludes, declared.extend_default_excludes
            )
    return declared


def get_safe_version(tool: "Tool", requested_tool_version: str) -> str | None:
    if tool.id:
        safe_version = WORKFLOW_SAFE_TOOL_VERSION_UPDATES.get(tool.id)
        if (
            safe_version
            and tool.lineage
            and safe_version.current_version >= parse_version(requested_tool_version) >= safe_version.min_version
        ):
            # tool versions are sorted from old to new, so check newest version first
            for lineage_version in reversed(tool.lineage.tool_versions):
                if safe_version.current_version >= parse_version(lineage_version) >= safe_version.min_version:
                    return lineage_version
    return None


def get_safe_version_tool(toolbox: AbstractToolBox, tool: "Tool", requested_tool_version: str) -> ToolLike | None:
    """The installed workflow-safe update of ``tool`` for ``requested_tool_version``, if any."""
    safe_version = get_safe_version(tool, requested_tool_version)
    return toolbox.get_tool(tool.id, tool_version=safe_version, exact=True) if safe_version else None


class ToolNotFoundException(Exception):
    pass


def create_tool_from_source(app, tool_source: ToolSource, config_file: StrPath | None = None, **kwds):
    # Allow specifying a different tool subclass to instantiate
    ToolClass: type[Tool] | None = None
    if tool_source.parse_class() == "GalaxyUserTool":
        ToolClass = UserDefinedTool
    elif (tool_module := tool_source.parse_tool_module()) is not None:
        module, cls = tool_module
        mod = __import__(module, globals(), locals(), [cls])
        ToolClass = getattr(mod, cls)
        assert issubclass(ToolClass, Tool)
    elif tool_type := tool_source.parse_tool_type():
        ToolClass = tool_types.get(tool_type)
        if ToolClass is None:
            if tool_type == "cwl":
                raise ToolLoadError("Runtime support for CWL tools is not implemented currently")
            else:
                raise ToolLoadError(f"Parsed unrecognized tool type ({tool_type}) from tool")
    else:
        # Normal tool
        root = getattr(tool_source, "root", None)
        ToolClass = Tool
    tool = ToolClass(config_file, tool_source, app, **kwds)
    return tool


def create_tool_from_representation(
    app,
    raw_tool_source: str,
    tool_dir: StrPath | None = None,
    tool_source_class="XmlToolSource",
    guid: str | None = None,
) -> "Tool":
    tool_source = get_tool_source(tool_source_class=tool_source_class, raw_tool_source=raw_tool_source)
    return create_tool_from_source(app, tool_source=tool_source, tool_dir=tool_dir, guid=guid)


class NullToolTagManager(AbstractToolTagManager):
    def reset_tags(self):
        return None

    def handle_tags(self, tool_id, tool_definition_source):
        return None


class PersistentToolTagManager(AbstractToolTagManager):
    def __init__(self, app):
        self.app = app
        self.sa_session = app.model.context

    def reset_tags(self):
        log.info(
            f"removing all tool tag associations ({str(self.sa_session.scalar(select(func.count(model.ToolTagAssociation.id))))})"
        )
        self.sa_session.execute(delete(model.ToolTagAssociation))
        self.sa_session.commit()

    def handle_tags(self, tool_id, tool_definition_source):
        elem = tool_definition_source
        if self.app.config.get_bool("enable_tool_tags", False):
            tag_names = elem.get("tags", "").split(",")
            for tag_name in tag_names:
                if tag_name == "":
                    continue
                stmt = select(model.Tag).filter_by(name=tag_name).limit(1)
                tag = self.sa_session.scalars(stmt).first()
                if not tag:
                    tag = model.Tag(name=tag_name)
                    self.sa_session.add(tag)
                    self.sa_session.commit()
                    tta = model.ToolTagAssociation(tool_id=tool_id, tag_id=tag.id)
                    self.sa_session.add(tta)
                    self.sa_session.commit()
                else:
                    for tagged_tool in tag.tagged_tools:
                        if tagged_tool.tool_id == tool_id:
                            break
                    else:
                        tta = model.ToolTagAssociation(tool_id=tool_id, tag_id=tag.id)
                        self.sa_session.add(tta)
                        self.sa_session.commit()


def _lift_stored_user_tool(dynamic_tool: "DynamicTool", representation: dict) -> tuple[dict, list[str]]:
    """Validate a stored user-defined tool against the current schema before it is parsed.

    Stored rows are not revalidated on upgrade and the YAML parser accepts more
    than the schema does, so the tool is built from the validated model. Fields
    the schema no longer accepts are dropped and returned; a row that cannot be
    recovered that way is refused.
    """
    status, lifted, errors = lift_user_tool_source(representation)
    if status == "invalid":
        raise exceptions.ToolMissingException(
            f"User-defined tool '{dynamic_tool.tool_id}' can no longer be loaded because its stored definition is "
            f"not valid for this Galaxy version: {'; '.join(errors)}. Open it in the tool editor, correct these "
            "fields and save it as a new tool.",
            tool_id=dynamic_tool.tool_id,
        )
    assert isinstance(lifted, UserToolSource)
    if status == "lifted":
        log.warning("Dropped unsupported fields from user-defined tool %s: %s", dynamic_tool.uuid, ", ".join(errors))
    return lifted.model_dump(by_alias=True), errors


class ToolBox(AbstractToolBox):
    """
    A derivative of AbstractToolBox with Galaxy tooling-specific functionality
    and knowledge about Tool internals - how to construct them, action types,
    dependency management, etc.
    """

    app: "UniverseApplication"

    def __init__(
        self, config_filenames: list[str], tool_root_dir, app, save_integrated_tool_panel: bool = True
    ) -> None:
        self._reload_count = 0
        self._tools_loaded_from_store = 0
        self._tools_parsed_from_file = 0
        self.tool_location_fetcher = ToolLocationFetcher()
        # This is here to deal with the old default value, which doesn't make
        # sense in an "installed Galaxy" world.
        # FIXME: ./
        if tool_root_dir == "./tools":
            tool_root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "bundled"))
        view_sources = StaticToolBoxViewSources(
            view_directories=app.config.panel_views_dir,
            view_dicts=app.config.panel_views,
        )
        default_panel_view = app.config.default_panel_view

        super().__init__(
            config_filenames=config_filenames,
            tool_root_dir=tool_root_dir,
            app=app,
            view_sources=view_sources,
            default_panel_view=default_panel_view,
            save_integrated_tool_panel=save_integrated_tool_panel,
            load_panel_views=not app.config.display_builtin_converters,
        )
        # Load built-in converters
        if app.config.display_builtin_converters:
            self.load_builtin_converters()
        if old_toolbox := app.toolbox_or_none:
            self.dependency_manager = old_toolbox.dependency_manager
        else:
            self._init_dependency_manager()

        # Log tool loading summary
        self._log_tool_loading_summary()

    def _log_tool_loading_summary(self):
        """Log a summary of how tools were loaded (from store vs parsed from file)."""
        total_tools = len(self._tools_by_id)
        store_count = self._tools_loaded_from_store
        file_count = self._tools_parsed_from_file

        if store_count > 0 or file_count > 0:
            store = self.app.tool_source_store
            backend = "unknown"
            if store:
                try:
                    stats = store.get_stats()
                    backend = stats.get("backend", "unknown")
                except Exception:
                    pass

            if store_count > 0 and file_count == 0:
                log.info(f"Loaded {total_tools} tools from tool source store ({backend}), 0 parsed from files")
            elif store_count == 0:
                log.info(f"Loaded {total_tools} tools by parsing from files (no store configured or empty)")
            else:
                log.info(
                    f"Loaded {total_tools} tools: {store_count} from store ({backend}), "
                    f"{file_count} parsed from files"
                )

    def tool_tag_manager(self):
        if hasattr(self.app.config, "get_bool") and self.app.config.get_bool("enable_tool_tags", False):
            return PersistentToolTagManager(self.app)
        else:
            return NullToolTagManager()

    @property
    def sa_session(self):
        """
        Returns a SQLAlchemy session
        """
        return self.app.model.context

    def reload_dependency_manager(self):
        self._init_dependency_manager()

    def load_builtin_converters(self):
        registry = self.app.datatypes_registry
        if registry.datatype_converters:
            # Refresh converters from the previous toolbox before rendering
            # panels so edits without a version bump don't retain stale tools.
            registry.load_datatype_converters(self, use_cached=True)
        id = "builtin_converters"
        section = ToolSection({"name": "Built-in Converters", "id": id})
        self._tool_panel[id] = section

        # Create a separate section for the integrated tool panel as well
        # (so panel views that include the section id "builtin_converters" will get this section from the integrated tool panel)
        integrated_section = ToolSection({"name": "Built-in Converters", "id": id})
        self._integrated_tool_panel[id] = integrated_section

        converters = {tool for target in registry.datatype_converters.values() for tool in target.values()}
        for tool in converters:
            tool.hidden = False
            # Ensure every displayed converter is registered before views resolve its id.
            # The registry only holds materialized converters.
            self.register_tool(cast("Tool", tool))
            section.elems.append_tool(tool)
            integrated_section.elems.append_tool(tool)

        # Load panel views so built in converter sections are included in panel views that have the id "builtin_converters"
        if self.app.name == "galaxy":
            self._load_tool_panel_views()

    def can_load_config_file(self, config_filename):
        if config_filename == self.app.config.shed_tool_config_file and not self.app.config.is_set(
            "shed_tool_config_file"
        ):
            if self.dynamic_confs():
                # Do not load or create a default shed_tool_config_file if another shed_tool_config file has already been loaded
                return False
        elif self.app.config.is_set("tool_config_file"):
            log.warning(
                "The default shed tool config file (%s) has been added to the tool_config_file option, if this is "
                "not the desired behavior, please set shed_tool_config_file to your primary shed-enabled tool "
                "config file",
                self.app.config.shed_tool_config_file,
            )
        return True

    def has_reloaded(self, other_toolbox):
        return self._reload_count != other_toolbox._reload_count

    def data_inputs_by_tool_id(
        self, trans: "ProvidesUserContext", tool_type: str | None = None
    ) -> dict[str, list[ToolDataInput]]:
        """Data inputs of the tools ``to_dict(in_panel=False)`` lists, skipping tools without any."""
        filter_method = self._build_filter_method(trans)
        mapping: dict[str, list[ToolDataInput]] = {}
        for _, tool in self.tools():
            if tool_type is not None and tool.tool_type != tool_type:
                continue
            if not filter_method(tool, panel_item_types.TOOL):
                continue
            if data_inputs := tool.data_inputs:
                mapping[tool.id] = data_inputs
        return mapping

    @contextmanager
    def batch_index_writes(self) -> Iterator[None]:
        """Group the tool index writes made inside the block (``CachedToolBox`` persists an index)."""
        yield

    @property
    def all_requirements(self):
        reqs = {req for _, tool in self.tools() for req in tool.tool_requirements}
        return [r.to_dict() for r in reqs]

    @property
    def tools_by_id(self):
        # Deprecated method, TODO - eliminate calls to this in test/.
        return self._tools_by_id

    def create_tool(self, config_file: StrPath, apply_patches: bool = True, **kwds) -> "Tool":
        # Pass guid to enable direct store lookup for shed tools
        guid = kwds.get("guid")
        tool_source = self.get_expanded_tool_source(config_file, tool_id=guid, apply_patches=apply_patches)
        return self._create_tool_from_source(tool_source, config_file=config_file, **kwds)

    def get_expanded_tool_source(
        self, config_file: StrPath, tool_id: str | None = None, apply_patches: bool = True
    ) -> ToolSource:
        # Try to load from tool source store first (pre-parsed, macro-expanded)
        tool_source = self._get_tool_source_from_store(config_file, tool_id=tool_id) if apply_patches else None
        if tool_source is not None:
            self._tools_loaded_from_store += 1
            return tool_source

        # Fall back to parsing from file
        try:
            tool_source = get_tool_source(
                config_file,
                enable_beta_formats=getattr(self.app.config, "enable_beta_tool_formats", False),
                tool_location_fetcher=self.tool_location_fetcher,
            )
            self._tools_parsed_from_file += 1
            if not apply_patches:
                return tool_source
            return apply_tool_patches(self.app.tool_patches, tool_source, tool_id, config_file)
        except Exception as e:
            # capture and log parsing errors
            global_tool_errors.add_error(config_file, "Tool XML parsing", e)
            raise e

    def _get_tool_source_from_store(self, config_file: StrPath, tool_id: str | None = None) -> ToolSource | None:
        """
        Try to load tool source from the pre-parsed store.

        Args:
            config_file: Path to the tool XML file.
            tool_id: Optional tool ID (guid for shed tools) to look up directly.

        Returns:
            ToolSource if found in store, None otherwise.
        """
        # Default (eager) deployments parse from disk; only consult the store
        # when the operator opted into ``use_cached_toolbox``. The silent-wrong-source
        # defect that used to live on this path only manifested under the cached
        # toolbox, so default deployments stay on the eager parse path.
        if not self.app.config.use_cached_toolbox:
            return None

        # Stored rows carry no patch state, so with tool patches configured the file is parsed and patched.
        if self.app.tool_patches is not None:
            return None

        store = self.app.tool_source_store
        if store is None:
            return None

        # Resolve by the on-disk file path first. ``source_path`` is recorded
        # at populate time and the populator updates that per-path row in place,
        # so a hit here is content-current and exact (no regex shortcut, no
        # ``sources[0]`` fallback that could silently return a different tool's
        # source).
        stored = store.get_by_source_path(os.path.abspath(str(config_file)))

        # Shed installs hand us the full guid; fall back to it only when the
        # path lookup misses. ``get_by_tool_id`` has no ORDER BY and the
        # append-only store accumulates superseded content rows for the same
        # tool_id, so pick the most recently stored one rather than an
        # arbitrary row.
        if stored is None and tool_id:
            sources = store.get_by_tool_id(tool_id)
            if sources:
                stored = max(sources, key=lambda s: (s.stored_at is not None, s.stored_at or datetime.min))

        if stored is None:
            return None

        # Create tool source from stored content
        try:
            tool_source = get_tool_source(
                raw_tool_source=stored.raw_source,
                tool_source_class=stored.tool_source_class,
            )
            log.debug(f"Loaded tool source from store: {stored.tool_id} ({config_file})")
            return tool_source
        except Exception as e:
            log.warning(f"Error loading tool source from store for {config_file}: {e}")
            return None

    def _create_tool_from_source(self, tool_source: ToolSource, **kwds):
        return create_tool_from_source(self.app, tool_source, **kwds)

    def get_unprivileged_tool(self, user: model.User, tool_uuid: UUID | str) -> Optional["Tool"]:
        dynamic_tool = self.app.dynamic_tool_manager.get_unprivileged_tool_by_uuid(user, tool_uuid)
        return self.dynamic_tool_to_tool(dynamic_tool)

    def get_unprivileged_tool_or_none(self, user: model.User, tool_uuid: UUID | str) -> Optional["Tool"]:
        try:
            return self.get_unprivileged_tool(user, tool_uuid=tool_uuid)
        except exceptions.InsufficientPermissionsException:
            return None

    def dynamic_tool_to_tool(self, dynamic_tool: Optional["DynamicTool"]) -> Optional["Tool"]:
        if not dynamic_tool:
            return None
        if not dynamic_tool.active:
            log.debug("Tool %s is not active", dynamic_tool.uuid)
            return None
        if (tool_representation := dynamic_tool.value) is None:
            log.debug("Tool %s has empty representation", dynamic_tool.uuid)
            return None
        if "name" not in tool_representation:
            tool_representation["name"] = f"dynamic tool {dynamic_tool.uuid}"
        tool_format = dynamic_tool.tool_format
        dropped_fields: list[str] = []
        if tool_format == "GalaxyUserTool":
            tool_representation, dropped_fields = _lift_stored_user_tool(dynamic_tool, tool_representation)
        if tool_format in ("GalaxyTool", "GalaxyUserTool"):
            tool_source = YamlToolSource(tool_representation)
        else:
            raise Exception(f"Unknown tool representation format [{tool_format}].")
        tool = create_tool_from_source(self.app, tool_source=tool_source, tool_dir=None, dynamic=True)
        if isinstance(tool, UserDefinedTool):
            tool.dropped_representation_fields = dropped_fields
        tool.dynamic_tool = dynamic_tool
        # Snapshot while the ORM row is session-attached; later reads would raise
        # DetachedInstanceError.
        tool.dynamic_tool_id = dynamic_tool.id
        tool.dynamic_tool_uuid = dynamic_tool.uuid if isinstance(dynamic_tool.uuid, UUID) else None
        tool.is_unprivileged_tool = not bool(dynamic_tool.public)
        tool.dynamic_tool_active = bool(dynamic_tool.active)
        return tool

    def tool_for_job(
        self,
        job: model.Job,
        exact=True,
        check_access=True,
        user: model.User | None = None,
        tool_version: str | None = None,
    ) -> Optional["Tool"]:
        if (dynamic_tool := job.dynamic_tool) is not None:
            try:
                if check_access and not dynamic_tool.public:
                    if user is None or dynamic_tool.uuid is None:
                        raise exceptions.ItemAccessibilityException("Tool not accessible.")
                    tool = self.get_unprivileged_tool(user, tool_uuid=dynamic_tool.uuid)
                    if tool is None:
                        raise exceptions.ItemAccessibilityException("Tool not accessible.")
                    return tool
                return self.dynamic_tool_to_tool(dynamic_tool)
            except exceptions.ToolMissingException as e:
                # Callers treat None as a tool that is no longer installed; the job
                # handler fails the job instead of preparing it.
                log.info("Tool for job %s cannot be loaded: %s", job.id, e)
                return None
        tool_like = self.get_tool(job.tool_id, tool_version=tool_version or job.tool_version, exact=exact)
        return self.materialize_tool(tool_like, reason="execution") if tool_like else None

    def create_dynamic_tool(self, dynamic_tool: "DynamicTool") -> "Tool":
        tool = self.dynamic_tool_to_tool(dynamic_tool)
        assert tool
        if not tool.id:
            assert dynamic_tool.tool_id
            tool.id = dynamic_tool.tool_id
        if not tool.name:
            tool.name = tool.id
        return tool

    def _path_template_kwds(self):
        return {
            "model_tools_path": MODEL_TOOLS_PATH,
        }

    def _get_tool_shed_repository(
        self, tool_shed: str, name: str, owner: str, installed_changeset_revision: str | None
    ) -> "ToolShedRepository":
        # Abstract toolbox doesn't have a dependency on the database, so
        # override _get_tool_shed_repository here to provide this information.

        return get_installed_repository(
            self.app,
            tool_shed=tool_shed,
            name=name,
            owner=owner,
            installed_changeset_revision=installed_changeset_revision,
            from_cache=True,
        )

    def _looks_like_a_tool(self, path):
        return looks_like_a_tool(path, enable_beta_formats=getattr(self.app.config, "enable_beta_tool_formats", False))

    def _init_dependency_manager(self):
        use_tool_dependency_resolution = getattr(self.app, "use_tool_dependency_resolution", True)
        if not use_tool_dependency_resolution:
            self.dependency_manager = NullDependencyManager()
            return
        app_config_dict = self.app.config.config_dict
        conf_file = app_config_dict.get("dependency_resolvers_config_file")
        default_tool_dependency_dir = os.path.join(
            self.app.config.data_dir, self.app.config.schema.defaults["tool_dependency_dir"]
        )
        self.dependency_manager = build_dependency_manager(
            app_config_dict=app_config_dict,
            conf_file=conf_file,
            default_tool_dependency_dir=default_tool_dependency_dir,
        )

    def _load_workflow(self, workflow_id: str) -> "Workflow":
        """
        Return an instance of 'Workflow' identified by `id`,
        which is encoded in the tool panel.
        """
        id = self.app.security.decode_id(workflow_id)
        session = self.app.model.context
        stored = session.get_one(StoredWorkflow, id)
        return stored.latest_workflow


class DefaultToolState:
    """
    Keeps track of the state of a users interaction with a tool between
    requests.
    """

    def __init__(self):
        self.page = 0
        self.rerun_remap_job_id = None
        self.inputs = {}

    def initialize(self, trans: "ProvidesHistoryContext", tool):
        """
        Create a new `DefaultToolState` for this tool. It will be initialized
        with default values for inputs. Grouping elements are filled in recursively.
        """
        self.inputs = {}
        context = ExpressionContext(self.inputs)
        for input in tool.inputs.values():
            self.inputs[input.name] = input.get_initial_value(trans, context)

    def encode(self, tool, app, nested=False, dropped_case_values: DroppedCaseValuesT | None = None):
        """
        Convert the data to a string
        """
        value = cast(
            dict[str, Any],
            params_to_strings(tool.inputs, self.inputs, app, nested=nested, dropped_case_values=dropped_case_values),
        )
        value["__page__"] = self.page
        value["__rerun_remap_job_id__"] = self.rerun_remap_job_id
        return value

    def decode(self, values, tool, app, dropped_case_values: DroppedCaseValuesT | None = None):
        """
        Restore the state from a string
        """
        values = safe_loads(values) or {}
        self.page = values.pop("__page__") if "__page__" in values else 0
        self.rerun_remap_job_id = values.pop("__rerun_remap_job_id__") if "__rerun_remap_job_id__" in values else None
        self.inputs = params_from_strings(
            tool.inputs, values, app, ignore_errors=True, dropped_case_values=dropped_case_values
        )

    def copy(self):
        """
        Shallow copy of the state
        """
        new_state = DefaultToolState()
        new_state.page = self.page
        new_state.rerun_remap_job_id = self.rerun_remap_job_id
        new_state.inputs = self.inputs
        return new_state


class _Options(Bunch):
    sanitize: str
    refresh: str


class JobContext(BaseJobContext):
    def __init__(
        self,
        tool: "Tool",
        tool_provided_metadata: "BaseToolProvidedMetadata",
        job: Job,
        job_working_directory: str,
        permission_provider,
        metadata_source_provider,
        input_dbkey,
        object_store: "ObjectStore",
        final_job_state: "JobState",
        max_discovered_files: int | None,
        flush_per_n_datasets=None,
        metadata_tmp_files_dir: str | None = None,
    ):
        self.tool = tool
        self._metadata_source_provider = metadata_source_provider
        self._permission_provider = permission_provider
        self._input_dbkey = input_dbkey
        self.app = tool.app
        self._sa_session = tool.sa_session
        self._job = job
        self.job_working_directory = job_working_directory
        self.tool_provided_metadata = tool_provided_metadata
        self._object_store = object_store
        self.final_job_state = final_job_state
        self._flush_per_n_datasets = flush_per_n_datasets
        self.max_discovered_files = float("inf") if max_discovered_files is None else max_discovered_files
        self.discovered_file_count = 0
        self._tag_handler = None
        self.allows_unnamed_outputs = tool.allows_unnamed_outputs
        self.allows_external_output_paths = tool.allows_external_output_paths
        self.metadata_tmp_files_dir = metadata_tmp_files_dir

    @property
    def change_datatype_actions(self):
        return self.job.get_change_datatype_actions()

    @property
    def tag_handler(self):
        if self._tag_handler is None:
            self._tag_handler = self.app.tag_handler.create_tag_handler_session(self.job.galaxy_session)
        return self._tag_handler

    @property
    def work_context(self):
        return WorkRequestContext(self.app, user=self.user, galaxy_session=self.job.galaxy_session)

    @property
    def sa_session(self) -> "scoped_session":
        return self._sa_session

    @property
    def permission_provider(self) -> PermissionProvider:
        return self._permission_provider

    @property
    def metadata_source_provider(self) -> MetadataSourceProvider:
        return self._metadata_source_provider

    @property
    def job(self) -> Job:
        return self._job

    @property
    def flush_per_n_datasets(self) -> int | None:
        return self._flush_per_n_datasets

    @property
    def input_dbkey(self) -> str:
        return self._input_dbkey

    @property
    def object_store(self) -> "ObjectStore":
        return self._object_store

    @property
    def user(self):
        if self.job:
            user = self.job.user
        else:
            user = None
        return user

    def persist_object(self, obj):
        self.sa_session.add(obj)

    def flush(self):
        self.sa_session.commit()

    def get_library_folder(self, destination: dict[str, Any]):
        folder_id = destination.get("library_folder_id")
        assert folder_id
        library_folder = self.app.library_folder_manager.get_for_adding(self.work_context, folder_id)
        return library_folder

    def get_hdca(self, object_id):
        hdca = self.sa_session.get(HistoryDatasetCollectionAssociation, int(object_id))
        return hdca

    def create_library_folder(self, parent_folder: "LibraryFolder", name: str, description: str):
        nested_folder = self.app.library_folder_manager.create(self.work_context, parent_folder.id, name, description)
        return nested_folder

    def create_hdca(self, name, structure):
        history = self.job.history
        trans = self.work_context
        collection_manager = self.app.dataset_collection_manager
        hdca = collection_manager.precreate_dataset_collection_instance(trans, history, name, structure=structure)
        return hdca

    def add_output_dataset_association(self, name, dataset):
        Job._check_name_length(name)
        assoc = JobToOutputDatasetAssociation(name, dataset)
        assoc.job = self.job
        self.sa_session.add(assoc)

    def add_library_dataset_to_folder(self, library_folder, ld):
        trans = self.work_context
        ldda = ld.library_dataset_dataset_association
        # Discovered datasets record the job that created them, as in an extended metadata import.
        ldda.dataset.job = self.job
        trans.sa_session.add(ldda)

        trans = self.work_context
        trans.app.security_agent.copy_library_permissions(trans, library_folder, ld)
        trans.sa_session.add(ld)
        trans.sa_session.commit()

        # Permissions must be the same on the LibraryDatasetDatasetAssociation and the associated LibraryDataset
        trans.app.security_agent.copy_library_permissions(trans, ld, ldda)
        # Copy the current user's DefaultUserPermissions to the new LibraryDatasetDatasetAssociation.dataset
        trans.app.security_agent.set_all_dataset_permissions(
            ldda.dataset, trans.app.security_agent.user_get_default_permissions(trans.user), flush=False, new=True
        )
        library_folder.add_library_dataset(ld, genome_build=ldda.dbkey)
        trans.sa_session.add(library_folder)
        trans.sa_session.commit()

        trans.sa_session.add(ld)
        trans.sa_session.commit()

    def add_datasets_to_history(self, datasets, for_output_dataset=None):
        sa_session = self.sa_session
        for dataset in datasets:
            # Discovered datasets record the job that created them, as in an extended metadata import.
            dataset.dataset.job = self.job
        assert self.job.history
        self.job.history.stage_addition(datasets)
        pending_histories = {self.job.history}
        if for_output_dataset is not None:
            # Need to update all associated output hdas, i.e. history was
            # shared with job running
            for copied_dataset in for_output_dataset.dataset.history_associations:
                if copied_dataset == for_output_dataset:
                    continue
                for dataset in datasets:
                    new_data = dataset.copy()
                    copied_dataset.history.stage_addition(new_data)
                    pending_histories.add(copied_dataset.history)
                    sa_session.add(new_data)
        for history in pending_histories:
            history.add_pending_items()

    def output_collection_def(self, name):
        tool = self.tool
        if name not in tool.output_collections:
            return None
        output_collection_def = tool.output_collections[name]
        return output_collection_def

    def output_def(self, name):
        tool = self.tool
        if name not in tool.outputs:
            return None
        output_collection_def = tool.outputs[name]
        return output_collection_def

    def job_id(self):
        return self.job.id

    def get_job_id(self):
        return self.job.id

    def get_implicit_collection_jobs_association_id(self):
        return self.job.implicit_collection_jobs_association and self.job.implicit_collection_jobs_association.id


class Tool(AbstractTool, UsesDictVisibleKeys, MaybeToolParameterBundle):
    """
    Represents a computational tool that can be executed through Galaxy.
    """

    job_tool_configurations: list["JobToolConfiguration"]
    tool_type = "default"
    requires_setting_metadata = True
    produces_entry_points = False
    default_tool_action = DefaultToolAction
    tool_action: ToolAction
    tool_type_local = False
    # Jobs of the tool never reach the finish step, so their post job actions run when they are created.
    runs_post_job_actions_at_creation = False
    # Files the tool writes to the job directory while the job is prepared; runners
    # that stage the job elsewhere (Pulsar) transfer them with the job.
    job_directory_files: tuple[str, ...] = ()
    dict_collection_visible_keys = ["id", "name", "version", "description", "labels"]
    _conf_tool_shed_repository: ToolConfRepository | None = None
    job_search: "JobSearch"
    uses_tool_provided_metadata: bool
    allows_unnamed_outputs: bool
    # Job parameters that are not tool inputs and that the tool's templates read.
    template_job_parameters: frozenset[str] = TEMPLATE_JOB_PARAMETERS

    def __init__(
        self,
        config_file: StrPath | None,
        tool_source: ToolSource,
        app: "UniverseApplication",
        guid: str | None = None,
        repository_id=None,
        tool_shed_repository=None,
        allow_code_files: bool = True,
        dynamic: bool = False,
        tool_dir: StrPath | None = None,
    ):
        """Load a tool from the config named by `config_file`"""
        self.config_file = os.path.realpath(config_file) if config_file else None
        # Determine the full path of the directory where the tool config is
        if self.config_file is not None:
            tool_dir = tool_dir or os.path.dirname(self.config_file)
        self.tool_dir = tool_dir

        self.app = app
        self.repository_id = repository_id
        self._allow_code_files = allow_code_files
        # setup initial attribute values
        self.stdio_exit_codes: list = []
        self.stdio_regexes: list = []
        self.inputs_by_page: list[dict] = []
        self.display_by_page: list = []
        self.action: str | tuple[str, str] = "/tool_runner/index"
        self.method = "post"
        self.labels: list = []
        self.check_values = True
        self.nginx_upload = False
        self.input_required = False
        self.display_interface = True
        self.require_login = False
        self.rerun = False
        # This will be non-None for tools loaded from the database (DynamicTool objects).
        self.dynamic_tool: DynamicTool | None = None
        # Primitives snapshotted from DynamicTool so allow_user_access never
        # touches a possibly-detached ORM row.
        self.dynamic_tool_id: int | None = None
        self.dynamic_tool_uuid: UUID | None = None
        self.is_unprivileged_tool: bool = False
        self.dynamic_tool_active: bool = True
        # Define a place to keep track of all input   These
        # differ from the inputs dictionary in that inputs can be page
        # elements like conditionals, but input_params are basic form
        # parameters like SelectField objects.  This enables us to more
        # easily ensure that parameter dependencies like index files or
        # tool_data_table_conf.xml entries exist.
        self.input_params: list[ToolParameter] = []
        # Attributes of tools installed from Galaxy tool sheds.
        self.tool_shed: str | None = None
        self.repository_name: str | None = None
        self.repository_owner: str | None = None
        self.changeset_revision: str | None = None
        self.installed_changeset_revision: str | None = None
        self.sharable_url: str | None = None
        self.npages = 0
        # The tool.id value will be the value of guid, but we'll keep the
        # guid attribute since it is useful to have.
        self.guid = guid
        self.old_id: str | None = None
        self.python_template_version: Version | None = None
        self._lineage = None
        self.dependencies: list = []
        # populate toolshed repository info, if available
        self.populate_tool_shed_info(tool_shed_repository)
        self.tool_errors: str | None = None
        # Parse XML element containing configuration
        self.tool_source = tool_source
        self.outputs: dict[str, ToolOutputBase] = {}
        self.output_collections: dict[str, ToolOutputCollection] = {}
        self.command: str | None = None
        self.base_command: list[str] | None = None
        self.arguments: list[str] | None = []
        self.shell_command: str | None = None
        self.javascript_requirements: list[JavascriptRequirement] | None = None
        self.credentials: list[CredentialsRequirement] | None = None
        self._tests: str | None = None
        self._tests_parsed: bool = False
        # tests are parsed later, in the same trust context as the tool itself
        self._loaded_untrusted = is_loading_untrusted_tools()
        self.parameters: list[ToolParameterT] | None = None
        self.template_macro_params: dict = {}
        self._macro_paths: list = []
        self.ports: list = []
        try:
            self.parse(tool_source, guid=guid, dynamic=dynamic)
            self.is_workflow_compatible = self.check_workflow_compatible(self.tool_source)
        except Exception as e:
            global_tool_errors.add_error(self.config_file, "Tool Loading", e)
            raise e
        mem_optimize = getattr(self.tool_source, "mem_optimize", None)
        if mem_optimize is not None:
            mem_optimize()
        # The job search is only relevant in a galaxy context, and breaks
        # loading tools into the toolshed for validation.
        if self.app.name == "galaxy":
            self.job_search = self.app.job_search

    @property
    def history_manager(self):
        return self.app.history_manager

    @property
    def _view(self):
        return self.app.dependency_resolvers_view

    @property
    def yaml_origin(self) -> bool:
        """Whether this is a GalaxyTool/GalaxyUserTool YAML tool, following the canonical parameter contract."""
        return self.tool_source.is_yaml_origin()

    @property
    def uses_user_tool_evaluator(self) -> bool:
        """Whether the command comes from ``shell_command`` or ``base_command`` rather than a Cheetah ``command``."""
        return bool(self.base_command or self.shell_command)

    @property
    def sa_session(self):
        """Returns a SQLAlchemy session"""
        return self.app.model.context

    @property
    def hidden_tool_versions(self):
        if not self.lineage or not self.id:
            return []
        versions_by_id = self.app.toolbox._tool_versions_by_id.get(self.id, {})
        hidden_versions = []
        for version in self.lineage.tool_versions:
            tool = versions_by_id.get(version)
            if tool and tool.hidden:
                hidden_versions.append(version)
        return hidden_versions

    @property
    def latest_version(self):
        if self.is_latest_version:
            return self
        else:
            assert self.lineage is not None
            return self.app.tool_cache.get_tool_by_id(self.lineage.get_versions()[-1].id)

    @property
    def is_datatype_converter(self):
        return self in self.app.datatypes_registry.converter_tools

    @property
    def tool_shed_repository(self):
        # If this tool is included in an installed tool shed repository, return it.
        if self.tool_shed:
            repository = get_installed_repository(
                self.app,
                tool_shed=self.tool_shed,
                name=self.repository_name,
                owner=self.repository_owner,
                installed_changeset_revision=self.installed_changeset_revision,
                from_cache=True,
            )
            # Conf-only repositories outlive the startup-scoped repository cache.
            return repository or self._conf_tool_shed_repository

    @property
    def valid_input_states(self):
        return model.Dataset.valid_input_states

    @property
    def requires_galaxy_python_environment(self):
        """Indicates this tool's runtime requires Galaxy's Python environment."""
        return tool_requires_galaxy_python_environment(
            tool_type=self.tool_type,
            profile=self.profile,
            preserve_python_environment=self.app.config.preserve_python_environment,
            tool_shed=self.tool_shed,
            old_id=self.old_id,
            version=self.version,
        )

    @property
    def produces_real_jobs(self) -> bool:
        return self.tool_action.produces_real_jobs

    def __get_job_tool_configuration(self, job_params: dict | None = None) -> "JobToolConfiguration":
        """Generalized method for getting this tool's job configuration.

        :type job_params: dict or None
        :returns: `galaxy.jobs.JobToolConfiguration` -- JobToolConfiguration that matches this `Tool` and the given `job_params`
        """
        rval = None
        if len(self.job_tool_configurations) == 1:
            # If there's only one config, use it rather than wasting time on comparisons
            rval = self.job_tool_configurations[0]
        elif job_params is None:
            for job_tool_config in self.job_tool_configurations:
                if not job_tool_config.params:
                    rval = job_tool_config
                    break
        else:
            for job_tool_config in self.job_tool_configurations:
                if job_tool_config.params:
                    # There are job params and this config has params defined
                    for param, value in job_params.items():
                        if param not in job_tool_config.params or job_tool_config.params[param] != value:
                            break
                    else:
                        # All params match, use this config
                        rval = job_tool_config
                        break
                else:
                    rval = job_tool_config
        assert (
            rval is not None
        ), f"Could not get a job tool configuration for Tool {self.id} with job_params {job_params}, this is a bug"
        return rval

    def get_configured_job_handler(self) -> str | None:
        """Get the configured job handler for this `Tool`.

        Unlike the former ``get_job_handler()`` method, this does not perform "preassignment" (random selection of
        a configured handler ID from a tag).

        :returns: str or None -- The configured handler for a job run of this `Tool`
        """
        return self.__get_job_tool_configuration().handler

    def get_job_destination(self, job_params: dict | None = None) -> "JobDestination":
        """
        :returns: The destination definition and runner parameters.
        """
        return self.app.job_config.get_destination(self.__get_job_tool_configuration(job_params=job_params).destination)

    def get_panel_section(self) -> tuple[str, str] | tuple[None, None]:
        return self.app.toolbox.get_section_for_tool(self)

    def allow_user_access(self, user, attempting_access: bool = True) -> bool:
        """
        :returns: bool -- Whether the user is allowed to access the tool.
        """
        if self.require_login and user is None:
            return False
        if not self.is_unprivileged_tool:
            return True
        if user is None or not self.dynamic_tool_active or self.dynamic_tool_uuid is None:
            return False
        try:
            owned = self.app.dynamic_tool_manager.get_unprivileged_tool_by_uuid(user, self.dynamic_tool_uuid)
        except exceptions.InsufficientPermissionsException:
            return False
        return owned is not None

    def parse(self, tool_source: ToolSource, guid: str | None = None, dynamic: bool = False) -> None:
        """
        Read tool configuration from the element `root` and fill in `self`.
        """
        self.profile = parse_profile_version(tool_source)
        self.patch: ToolPatchInfo | None = tool_source.patch_state
        # Get the UNIQUE id for the tool
        self.old_id = tool_source.parse_id()
        if guid is None:
            self.id = self.old_id
        else:
            self.id = guid

        if not dynamic and not self.id:
            raise Exception(f"Missing tool 'id' for tool at '{tool_source}'")

        profile = Version(str(self.profile))
        if self.app.name == "galaxy" and profile >= Version("16.04") and Version(VERSION_MAJOR) < profile:
            message = f"The tool [{self.id}] targets version {self.profile} of Galaxy, you should upgrade Galaxy to ensure proper functioning of this tool."
            raise Exception(message)

        self.python_template_version = tool_source.parse_python_template_version()
        if self.python_template_version is None:
            # If python_template_version not specified we assume tools with profile versions >= 19.05 are python 3 ready
            if profile >= Version("19.05"):
                self.python_template_version = Version("3.5")
            else:
                self.python_template_version = Version("2.7")

        # Get the (user visible) name of the tool
        self.name = tool_source.parse_name()
        if not self.name and dynamic and self.id:
            self.name = self.id
        if not dynamic and not self.name:
            raise Exception(f"Missing tool 'name' for tool with id '{self.id}' at '{tool_source}'")

        version = parse_tool_version_with_defaults(self.id, tool_source, profile)
        self.version = version

        # Legacy feature, ignored by UI.
        self.force_history_refresh = False

        self.display_interface = tool_source.parse_display_interface(default=self.display_interface)

        self.require_login = tool_source.parse_require_login(self.require_login)

        request_param_translation_elem = tool_source.parse_request_param_translation_elem()
        if request_param_translation_elem is not None:
            # Load input translator, used by datasource tools to change names/values of incoming parameters
            self.input_translator = ToolInputTranslator.from_element(request_param_translation_elem)
        else:
            self.input_translator = None

        self.parse_command(tool_source)
        self.parse_shell_command(tool_source)
        self.parse_base_command(tool_source)
        self.parse_arguments(tool_source)
        self.environment_variables = self.parse_environment_variables(tool_source)
        self.tmp_directory_vars = tool_source.parse_tmp_directory_vars()

        home_target = tool_source.parse_home_target()
        tmp_target = tool_source.parse_tmp_target()
        # If a tool explicitly sets one of these variables just respect that and turn off
        # explicit processing by Galaxy.
        for environment_variable in self.environment_variables:
            if environment_variable.get("name") == "HOME":
                home_target = None
                continue
            for tmp_directory_var in self.tmp_directory_vars:
                if environment_variable.get("name") == tmp_directory_var:
                    tmp_target = None
                    break
        self.home_target = home_target
        self.tmp_target = tmp_target
        self.runtime_environment_variables = tool_source.parse_runtime_environment_variables(strict=False)
        if self.tool_type == "user_defined" and self.runtime_environment_variables:
            raise ValueError("User-defined tools cannot declare runtime_environment_variable")
        self.docker_env_pass_through = tool_source.parse_docker_env_pass_through()
        self.docker_env_pass_through.extend(variable.name for variable in self.runtime_environment_variables)
        if self.environment_variables:
            if not self.docker_env_pass_through:
                self.docker_env_pass_through = []
            self.docker_env_pass_through.extend(x["name"] for x in self.environment_variables)

        # Parameters used to build URL for redirection to external app
        redirect_url_params = tool_source.parse_redirect_url_params_elem()
        if redirect_url_params is not None and redirect_url_params.text is not None:
            # get rid of leading / trailing white space
            redirect_url_params = redirect_url_params.text.strip()
            # Replace remaining white space with something we can safely split on later
            # when we are building the params
            self.redirect_url_params = redirect_url_params.replace(" ", "**^**")
        else:
            self.redirect_url_params = ""

        # Short description of the tool
        self.description = tool_source.parse_description()
        self.icon = tool_source.parse_icon()

        # Versioning for tools
        self.version_string_cmd = None
        if (version_command := tool_source.parse_version_command()) is not None:
            self.version_string_cmd = version_command.strip()

            version_cmd_interpreter = tool_source.parse_version_command_interpreter()
            if version_cmd_interpreter:
                executable = self.version_string_cmd.split()[0]
                assert self.tool_dir is not None
                abs_executable = os.path.abspath(os.path.join(self.tool_dir, executable))
                command_line = self.version_string_cmd.replace(executable, abs_executable, 1)
                self.version_string_cmd = f"{version_cmd_interpreter} {command_line}"

        # Parallelism for tasks, read from tool config.
        self.parallelism = tool_source.parse_parallelism()

        # Get JobToolConfiguration(s) valid for this particular Tool.  At least
        # a 'default' will be provided that uses the 'default' handler and
        # 'default' destination.  I thought about moving this to the
        # job_config, but it makes more sense to store here. -nate
        if self.id:
            self_ids = [self.id.lower()]
            if self.old_id and self.old_id != self.id:
                # Handle toolshed guids
                self_ids = [self.id.lower(), self.id.lower().rsplit("/", 1)[0], self.old_id.lower()]
        else:
            self_ids = []
        self.all_ids = self_ids

        # In the toolshed context, there is no job config.
        if hasattr(self.app, "job_config"):
            # Order of this list must match documentation in job_conf.sample_advanced.yml
            tool_classes: list[str] = []
            if self.tool_type_local:
                tool_classes.append("local")
            elif self.old_id in ["upload1", "__DATA_FETCH__"]:
                tool_classes.append("local")
            if self.requires_galaxy_python_environment:
                tool_classes.append("requires_galaxy")
            if self.tool_type == "user_defined":
                tool_classes.append("user_defined")

            self.job_tool_configurations = self.app.job_config.get_job_tool_configurations(self_ids, tool_classes)
            # Adds the job resource conditional to the tool's XML inputs, so it must run before parse_inputs.
            self.populate_resource_parameters(tool_source)

        # Is this a 'hidden' tool (hidden in tool menu)
        self.hidden = tool_source.parse_hidden()
        self.license = tool_source.parse_license()
        self.creator = tool_source.parse_creator()
        self.funding = tool_source.parse_funding()
        self.parse_inputs(self.tool_source)
        self.parse_outputs(self.tool_source)
        self.raw_help = None

        if self.app.is_webapp:
            self.raw_help = self._parse_help(tool_source)
        self._parse_legacy_features(tool_source)

        # Load any tool specific options (optional)
        self.options = _Options(
            **dict(
                sanitize=tool_source.parse_sanitize(),
                refresh=tool_source.parse_refresh(),
            )
        )

        # Read in name of galaxy.json metadata file and how to parse it.
        self.provided_metadata_file = tool_source.parse_provided_metadata_file()
        self.provided_metadata_style = tool_source.parse_provided_metadata_style()
        self.uses_tool_provided_metadata = self._uses_tool_provided_metadata(tool_source)
        self.allows_unnamed_outputs = tool_source.allows_tool_provided_metadata()

        # Parse result handling for tool exit codes and stdout/stderr messages:
        self.parse_stdio(tool_source)

        self.strict_shell = tool_source.parse_strict_shell()

        # Any extra generated config files for the tool
        self._parse_config_files(tool_source)
        # Action
        action = tool_source.parse_action_module()
        if action is None:
            self.tool_action = self.default_tool_action()
        else:
            module, cls = action
            self.tool_action = load_tool_action_class(module, cls)()
            if getattr(self.tool_action, "requires_js_runtime", False):
                try:
                    # Register the QuickJS worker as the cwl_utils JS engine.
                    expressions.register()
                except Exception:
                    message = REQUIRES_JS_RUNTIME_MESSAGE % self.id or getattr(self, "uuid", "unknown tool id")
                    raise Exception(message)

        # Requirements (dependencies)
        requirements, containers, resource_requirements, javasscript_requirements, credentials = (
            tool_source.parse_requirements()
        )
        self.requirements = requirements
        self.containers = containers
        self.resource_requirements = resource_requirements
        self.javascript_requirements = javasscript_requirements
        self.credentials = credentials

        # Add credential inject_as_env names to docker_env_pass_through
        # so they are passed into containerized environments (Docker -e, Singularity SINGULARITYENV_)
        if self.credentials:
            if not self.docker_env_pass_through:
                self.docker_env_pass_through = []
            for credential in self.credentials:
                for secret in credential.secrets:
                    self.docker_env_pass_through.append(secret.inject_as_env)
                for variable in credential.variables:
                    self.docker_env_pass_through.append(variable.inject_as_env)

        self.required_files = implicitly_required_files(
            self.old_id, self.version_object, tool_source.parse_required_files()
        )

        self.citations = self._parse_citations(tool_source)
        biotools_metadata_source = getattr(self.app, "biotools_metadata_source", None)
        ontology_data = expand_ontology_data(
            tool_source,
            self.all_ids,
            biotools_metadata_source,
        )
        self.xrefs = ontology_data.xrefs
        self.edam_operations = ontology_data.edam_operations
        self.edam_topics = ontology_data.edam_topics
        self.tool_tags = ontology_data.tool_tags

        # Record macro paths so we can reload a tool if any of its macro has changes
        self._macro_paths = tool_source.macro_paths
        self.ports = tool_source.parse_interactivetool()

        self.timelimit = None
        for rr in self.resource_requirements:
            if rr.resource_type == "timelimit" and not rr.runtime_required:
                self.timelimit = rr.get_value()
                break

    @property
    def tests(self) -> list[ToolTestDescription] | None:
        # Deferred parse: the ``<tests>`` block is only needed by the
        # test-data and tarball endpoints, so pay the (potentially
        # seconds-long) validation cost on first access rather than at
        # construction.
        if not self._tests_parsed and self.app.is_webapp:
            with loading_untrusted_tools() if self._loaded_untrusted else nullcontext():
                self.parse_tests()
        if self._tests:
            return [ToolTestDescription(d) for d in json.loads(self._tests)]
        return None

    def test_data_path(self, filename):
        test_data = None
        if repository_dir := self._repository_dir:
            test_data = self.__walk_test_data(dir=repository_dir, filename=filename)
        else:
            if self.tool_dir:
                tool_dir = self.tool_dir
                if isinstance(self, DataManagerTool):
                    tool_dir = os.path.dirname(self.tool_dir)
                test_data = self.__walk_test_data(tool_dir, filename=filename)
        if not test_data:
            # Fallback to Galaxy test data directory for builtin tools, tools
            # under development, and some older ToolShed published tools that
            # used stock test data.
            try:
                test_data = self.app.test_data_resolver.get_filename(filename)
            except TestDataNotFoundError:
                test_data = None
        return test_data

    def __walk_test_data(self, dir, filename):
        for root, dirs, _ in os.walk(dir):
            if ".hg" in dirs:
                dirs.remove(".hg")
            if "test-data" in dirs:
                test_data_dir = os.path.join(root, "test-data")
                result = os.path.abspath(os.path.join(test_data_dir, filename))
                if not in_directory(result, test_data_dir):
                    # Don't raise an explicit exception and reveal details about what
                    # files are or are not on the path, simply return None and let the
                    # API raise a 404.
                    return None
                else:
                    if os.path.exists(result):
                        return result

    def tool_provided_metadata(self, job_wrapper):
        if not self.uses_tool_provided_metadata:
            return NullToolProvidedMetadata()
        meta_file = safe_path_from_directory(self.provided_metadata_file, job_wrapper.tool_working_directory)
        return parse_tool_provided_metadata(
            meta_file, provided_metadata_style=self.provided_metadata_style, job_wrapper=job_wrapper
        )

    def parse_inputs(self, tool_source: ToolSource):
        """
        Parse the "<inputs>" element and create appropriate `ToolParameter` s.
        This implementation supports multiple pages and grouping constructs.
        """
        # Load parameters (optional)
        self.inputs: ToolInputsT = {}
        pages = tool_source.parse_input_pages()
        enctypes: set[str] = set()
        try:
            parameters = input_models_for_pages(pages, self.profile)
            self.parameters = parameters
        except UnmodelableToolInputs as e:
            # Expected for the upload tools rather than a failure. Leaving parameters unset keeps
            # every consumer on the path it already takes for a tool without a parameter schema.
            log.debug("No parameter model for tool '%s': %s", self.id, e)
        except Exception:
            log.warning("Failed to generate parameter models for tool '%s'", self.id, exc_info=True)
        if pages.inputs_defined:
            if hasattr(pages, "input_elem"):
                input_elem = pages.input_elem
                # Handle properties of the input form
                self.check_values = string_as_bool(input_elem.get("check_values", self.check_values))
                self.nginx_upload = string_as_bool(input_elem.get("nginx_upload", self.nginx_upload))
                self.action = input_elem.get("action", self.action)
                # If we have an nginx upload, save the action as a tuple instead of
                # a string. The actual action needs to get url_for run to add any
                # prefixes, and we want to avoid adding the prefix to the
                # nginx_upload_path.
                if self.nginx_upload and self.app.config.nginx_upload_path and not isinstance(self.action, tuple):
                    if "?" in unquote_plus(self.action):
                        raise Exception(
                            "URL parameters in a non-default tool action can not be used "
                            "in conjunction with nginx upload.  Please convert them to "
                            "hidden POST parameters"
                        )
                    self.action = (
                        f"{self.app.config.nginx_upload_path}?nginx_redir=",
                        unquote_plus(self.action),
                    )
                self.method = input_elem.get("method", self.method)
                # Parse the actual parameters
                # Handle multiple page case
            for page_source in pages.page_sources:
                inputs = self.parse_input_elem(page_source, enctypes)
                display = page_source.parse_display()
                self.inputs_by_page.append(inputs)
                self.inputs.update(inputs)
                self.display_by_page.append(display)
        else:
            self.inputs_by_page.append(self.inputs)
            self.display_by_page.append(None)
        self.display = self.display_by_page[0]
        self.npages = len(self.inputs_by_page)
        self.last_page = len(self.inputs_by_page) - 1
        self.has_multiple_pages = bool(self.last_page)
        # Determine the needed enctype for the form
        if len(enctypes) == 0:
            self.enctype = "application/x-www-form-urlencoded"
        elif len(enctypes) == 1:
            self.enctype = enctypes.pop()
        else:
            raise Exception(f"Conflicting required enctypes: {str(enctypes)}")
        # Check if the tool either has no parameters or only hidden (and
        # thus hardcoded)  FIXME: hidden parameters aren't
        # parameters at all really, and should be passed in a different
        # way, making this check easier.
        template_macros = {}
        if isinstance(tool_source, XmlToolSource):
            template_macros = template_macro_params(tool_source.root)
        self.template_macro_params = template_macros
        for param in self.inputs.values():
            if not isinstance(param, (HiddenToolParameter, BaseURLToolParameter)):
                self.input_required = True
                break

    def parse_outputs(self, tool_source: ToolSource):
        """
        Parse <outputs> elements and fill in self.outputs (keyed by name)
        """
        self.outputs, self.output_collections = tool_source.parse_outputs(self.app)
        for name, output_collection in self.output_collections.items():
            type_source = output_collection.structure.collection_type_source
            if type_source and (qualified := qualify_legacy_data_input_reference(self.inputs, type_source)):
                raise ToolLoadError(
                    f"Output collection '{name}' has type_source '{type_source}', which must be qualified as '{qualified}'."
                )

    def _parse_citations(self, tool_source):
        citation_models = tool_source.parse_citations()
        citations_manager = getattr(self.app, "citations_manager", None)
        citations = []
        if citations_manager is not None:
            for citation_model in citation_models:
                citation = citations_manager.parse_citation(citation_model)
                if citation:
                    citations.append(citation)
        return citations

    def parse_input_elem(self, page_source: PageSource, enctypes, context=None) -> "ToolInputsT":
        """
        Parse a parent element whose children are inputs -- these could be
        groups (repeat, conditional) or param elements. Groups will be parsed
        recursively.
        """
        rval: ToolInputsT = {}
        context = ExpressionContext(rval, context)
        for input_source in page_source.parse_input_sources():
            # Repeat group
            input_type = input_source.parse_input_type()
            if input_type == "repeat":
                repeat_name = input_source.get("name")
                group_r = Repeat(repeat_name)
                group_r.title = input_source.get("title")
                group_r.help = input_source.get("help", None)
                page_source = input_source.parse_nested_inputs_source()
                group_r.inputs = self.parse_input_elem(page_source, enctypes, context)
                group_r.default = int(input_source.get("default", 0))
                # Canonical YAML models serialize an unset min/max as null.
                min_raw = input_source.get("min")
                group_r.min = int(min_raw) if min_raw is not None else 0
                max_raw = input_source.get("max")
                # Use float instead of int so that math.inf can be used for no max
                group_r.max = float(max_raw) if max_raw is not None else math.inf
                assert group_r.min <= group_r.max, ValueError(
                    f"Tool with id '{self.id}': min repeat count must be less-than-or-equal to the max."
                )
                # Force default to be within min-max range
                group_r.default = cast(int, min(max(group_r.default, group_r.min), group_r.max))
                rval[group_r.name] = group_r
            elif input_type == "conditional":
                cond_name = input_source.get("name")
                group_c = Conditional(cond_name)
                value_ref = input_source.get("value_ref", None)
                group_c.value_ref = value_ref
                group_c.value_ref_in_group = input_source.get_bool("value_ref_in_group", True)
                value_from = input_source.get("value_from", None)
                if value_from:
                    value_from = value_from.split(":")
                    temp_value_from = locals().get(value_from[0])
                    assert value_ref
                    group_c_test_param = rval[value_ref]
                    assert isinstance(group_c_test_param, ToolParameter)
                    group_c.test_param = group_c_test_param
                    group_c.test_param.refresh_on_change = True
                    for attr in value_from[1].split("."):
                        temp_value_from = getattr(temp_value_from, attr)
                    assert callable(temp_value_from)
                    group_c.value_from = temp_value_from
                    for case_value, case_inputs in group_c.value_from(context, group_c, self).items():
                        case = ConditionalWhen()
                        case.value = case_value
                        if case_inputs:
                            page_source = XmlPageSource(XML(f"<when>{case_inputs}</when>"))
                            case.inputs = self.parse_input_elem(page_source, enctypes, context)
                        else:
                            case.inputs = {}
                        group_c.cases.append(case)
                else:
                    # Should have one child "input" which determines the case
                    test_param_input_source = input_source.parse_test_input_source()
                    group_c.test_param = self.parse_param_elem(test_param_input_source, enctypes, context)
                    assert isinstance(group_c.test_param, (BooleanToolParameter, SelectToolParameter))
                    if group_c.test_param.optional:
                        log.debug(
                            f"Tool with id '{self.id}': declares a conditional test parameter as optional, this is invalid and will be ignored."
                        )
                        group_c.test_param.optional = False
                        if isinstance(group_c.test_param, BooleanToolParameter) and group_c.test_param.checked is None:
                            # Covered by parameters/gx_conditional_boolean_optional.
                            group_c.test_param.checked = False
                    possible_cases = list(
                        group_c.test_param.legal_values
                    )  # store possible cases, undefined whens will have no inputs
                    # Must refresh when test_param changes
                    group_c.test_param.refresh_on_change = True
                    # And a set of possible cases
                    for value, case_inputs_source in input_source.parse_when_input_sources():
                        case = ConditionalWhen()
                        case.value = value
                        case.inputs = self.parse_input_elem(case_inputs_source, enctypes, context)
                        group_c.cases.append(case)
                        try:
                            possible_cases.remove(case.value)
                        except Exception:
                            log.debug(
                                "Tool with id '%s': a when tag has been defined for '%s (%s) --> %s', but does not appear to be selectable.",
                                self.id,
                                group_c.name,
                                group_c.test_param.name,
                                case.value,
                            )
                    for unspecified_case in possible_cases:
                        log.warning(
                            "Tool with id '%s': a when tag has not been defined for '%s (%s) --> %s', assuming empty inputs.",
                            self.id,
                            group_c.name,
                            group_c.test_param.name,
                            unspecified_case,
                        )
                        case = ConditionalWhen()
                        case.value = unspecified_case
                        case.inputs = {}
                        group_c.cases.append(case)
                rval[group_c.name] = group_c
            elif input_type == "section":
                section_name = input_source.get("name")
                group_s = Section(section_name)
                group_s.title = input_source.get("title")
                group_s.help = input_source.get("help", None)
                group_s.expanded = input_source.get_bool("expanded", False)
                page_source = input_source.parse_nested_inputs_source()
                group_s.inputs = self.parse_input_elem(page_source, enctypes, context)
                rval[group_s.name] = group_s
            elif input_type == "upload_dataset":
                elem = input_source.elem()
                upload_name = elem.get("name")
                group_u = UploadDataset(upload_name)
                group_u.title = elem.get("title")
                group_u.file_type_name = elem.get("file_type_name", group_u.file_type_name)
                group_u.default_file_type = elem.get("default_file_type", group_u.default_file_type)
                group_u.metadata_ref = elem.get("metadata_ref", group_u.metadata_ref)
                file_type_param = rval.get(group_u.file_type_name)
                if file_type_param:
                    assert isinstance(file_type_param, ToolParameter)
                    file_type_param.refresh_on_change = True
                group_page_source = XmlPageSource(elem)
                group_u.inputs = self.parse_input_elem(group_page_source, enctypes, context)
                rval[group_u.name] = group_u
            elif input_type == "param":
                param = self.parse_param_elem(input_source, enctypes, context)
                rval[param.name] = param
                if isinstance(param, (SelectTagParameter, ColumnListParameter)):
                    param.ref_input = context[param.data_ref]
                self.input_params.append(param)
        return rval

    def parse_param_elem(self, input_source: InputSource, enctypes, context) -> ToolParameter:
        """
        Parse a single "<param>" element and return a ToolParameter instance.
        Also, if the parameter has a 'required_enctype' add it to the set
        enctypes.
        """
        param = ToolParameter.build(self, input_source)
        if param_enctype := param.get_required_enctype():
            enctypes.add(param_enctype)
        # If parameter depends on any other paramters, we must refresh the
        # form when it changes
        for name in param.get_dependencies():
            for dependency in self._resolve_param_dependency(name, param, context):
                dependency.refresh_on_change = True
        return param

    def _resolve_param_dependency(self, name: str, param: ToolParameter, context) -> list[Any]:
        """Find the inputs named by ``name``; ``a.b`` names input ``b`` in section, conditional or repeat ``a``."""
        root, *path = name.split(".")
        # Let it throw exception, but give some hint what the problem might be
        assert (
            root in context
        ), f"Tool with id '{self.id}': Could not find dependency '{name}' of parameter '{param.name}'"
        targets = [context[root]]
        for part in path:
            candidates = []
            for target in targets:
                if isinstance(target, (Section, Repeat)):
                    candidates.append(target.inputs.get(part))
                elif isinstance(target, Conditional):
                    if target.test_param is not None and part == target.test_param.name:
                        candidates.append(target.test_param)
                    else:
                        candidates.extend(case.inputs.get(part) for case in target.cases if case.inputs)
            targets = [candidate for candidate in candidates if candidate is not None]
            assert targets, f"Tool with id '{self.id}': Could not find dependency '{name}' of parameter '{param.name}'"
        return targets

    def populate_resource_parameters(self, tool_source):
        root = getattr(tool_source, "root", None)
        if root is not None and hasattr(self.app.job_config, "get_tool_resource_xml"):
            resource_xml = self.app.job_config.get_tool_resource_xml(self.all_ids, self.tool_type)
            if resource_xml is not None:
                inputs = root.find("inputs")
                if inputs is None:
                    inputs = parse_xml_string("<inputs/>")
                    root.append(inputs)
                inputs.append(resource_xml)

    def populate_tool_shed_info(self, tool_shed_repository):
        if isinstance(tool_shed_repository, ToolConfRepository):
            self._conf_tool_shed_repository = tool_shed_repository
        if tool_shed_repository:
            self.tool_shed = tool_shed_repository.tool_shed
            assert self.tool_shed
            self.repository_name = tool_shed_repository.name
            self.repository_owner = tool_shed_repository.owner
            self.changeset_revision = tool_shed_repository.changeset_revision
            self.installed_changeset_revision = tool_shed_repository.installed_changeset_revision
            assert self.repository_owner
            assert self.repository_name
            self.sharable_url = get_tool_shed_repository_url(
                self.app, self.tool_shed, self.repository_owner, self.repository_name
            )

    @property
    def output_labels_read_tool_state(self) -> bool:
        """Whether render_output_label reads tool_state, so callers know to build it.

        YAML tools, admin and user-defined alike, fill in only parameter references, the
        same ``$(inputs.<name>)`` syntax their commands use. Other tools fill labels as Cheetah.
        """
        return self.yaml_origin

    def render_output_label(
        self,
        label: str,
        cheetah_context: dict[str, Any],
        on_text: str | None,
        tool_state: Mapping[str, Any] | None = None,
    ) -> str:
        """Render an output ``label``.

        A YAML tool fills in the parameter references of ``label`` from ``tool_state``. Any other
        tool fills ``label`` as a Cheetah template, and ``cheetah_context`` gains ``tool`` and
        ``on_string``.
        """
        if self.output_labels_read_tool_state:
            # The Cheetah context holds wrappers labels can't read.
            return render_yaml_tool_label(label, self.inputs, tool_state or {}, on_text)
        if self.is_unprivileged_tool:
            # Unprivileged tools are YAML tools, which never fill labels as Cheetah.
            raise exceptions.ConfigurationError("Output labels of unprivileged tools are never Cheetah templates")
        cheetah_context["tool"] = self
        cheetah_context["on_string"] = on_text
        return fill_template(label, context=cheetah_context, python_template_version=self.python_template_version)

    def _parse_help(self, tool_source: ToolSource) -> HelpContent | None:
        return self.__get_help_with_images(tool_source.parse_help())

    def __get_help_with_images(self, help_content: HelpContent | None) -> HelpContent | None:
        if help_content and help_content.format == "restructuredtext":
            help_text = help_content.content or ""
            try:
                if self.repository_id:
                    if help_text.find(".. image:: ") >= 0:
                        help_text = set_image_paths(self.app, help_text, encoded_repository_id=self.repository_id)
                elif has_local_image_paths(help_text) and self.tool_shed_repository:
                    # Text check first: after startup tool_shed_repository may query the install database.
                    help_text = make_image_paths_relative(help_text)
                elif "$PATH_TO_IMAGES/" in help_text:
                    # Lets shed-style help render the same when the tool is loaded from a checkout.
                    help_text = strip_path_to_images(help_text)
            except Exception:
                log.exception(
                    "Exception in parse_help, so images may not be properly displayed for tool with id '%s'", self.id
                )
            help_content = HelpContent(format="restructuredtext", content=help_text)
        return help_content

    @property
    def keeps_undeclared_job_parameters(self) -> bool:
        """Pass job parameters that are not tool inputs to the templates.

        Tools that do not check their values (data source tools) take the request
        parameters as they are sent.
        """
        return not self.check_values

    def new_state(self, trans: "ProvidesHistoryContext"):
        """
        Create a new `DefaultToolState` for this tool. It will be initialized
        with default values for inputs. Grouping elements are filled in recursively.
        """
        state = DefaultToolState()
        state.initialize(trans, self)
        return state

    def visit_inputs(self, values, callback):
        """
        Call the function `callback` on each parameter of this tool. Visits
        grouping parameters recursively and constructs unique prefixes for
        each nested set of  The callback method is then called as:

        `callback( level_prefix, parameter, parameter_value )`
        """
        # HACK: Yet another hack around check_values -- WHY HERE?
        if self.check_values:
            visit_input_values(self.inputs, values, callback)

    def expand_incoming_async(
        self,
        request_context: WorkRequestContext,
        tool_request_internal_state: RequestInternalDereferencedToolState,
        rerun_remap_job_id: int | None,
    ) -> tuple[
        list[ToolStateJobInstancePopulatedT],
        list[ParameterValidationErrorsT],
        MatchingCollections | None,
        list[JobInternalToolState],
    ]:
        """The tool request API+tasks version of expand_incoming.

        This is responsible for breaking the map over job requests into individual jobs for execution.
        """
        all_params, all_errors, collection_info, internal_states, _ = self._expand_incoming_async(
            request_context, tool_request_internal_state, rerun_remap_job_id
        )
        return all_params, all_errors, collection_info, internal_states

    def _expand_incoming_async(
        self,
        request_context: WorkRequestContext,
        tool_request_internal_state: RequestInternalDereferencedToolState,
        rerun_remap_job_id: int | None,
        limit: int | None = None,
    ) -> tuple[
        list[ToolStateJobInstancePopulatedT],
        list[ParameterValidationErrorsT],
        MatchingCollections | None,
        list[JobInternalToolState],
        int,
    ]:
        """Expand the request into jobs, populating and validating at most ``limit`` of them.

        Also returns the number of jobs the request expands to.
        """
        if self.input_translator:
            raise exceptions.RequestParameterInvalidException(
                "Failure executing tool request with id '%s' (cannot validate inputs from this type of data source tool - please POST to /api/tools).",
                self.id,
            )

        set_dataset_matcher_factory(request_context, self)

        expanded_incomings: list[ToolStateJobInstanceExpansionT]
        job_tool_states: list[ToolStateJobInstanceT]
        collection_info: MatchingCollections | None
        expanded_incomings, job_tool_states, collection_info = expand_meta_parameters_async(
            request_context.app, self, tool_request_internal_state
        )

        self._ensure_expansion_is_valid(job_tool_states, rerun_remap_job_id)

        # Process incoming data
        validation_timer = self.app.execution_timer_factory.get_timer(
            "internals.galaxy.tools.validation",
            "Validated and populated state for tool request",
        )
        all_errors = []
        all_params: list[ToolStateJobInstancePopulatedT] = []
        internal_states: list[JobInternalToolState] = []
        if self.parameters is None:
            raise RequestParameterInvalidException(f"Tool {self.id} has no parameters defined")
        parameter_bundle = ToolParameterBundleModel(parameters=self.parameters)
        # The model depends only on the tool and can take a second to build, so build it once for all jobs.
        job_internal_model = JobInternalToolState.lazy_parameter_model_for(
            parameter_bundle, name=f"{self.id} (job internal model)"
        )
        for expanded_incoming, job_tool_state in islice(zip(expanded_incomings, job_tool_states), limit):
            expanded_incoming = fill_static_defaults(
                expanded_incoming, parameter_bundle, self.profile, yaml_origin=self.yaml_origin
            )
            job_tool_state = fill_static_defaults(
                job_tool_state, parameter_bundle, self.profile, yaml_origin=self.yaml_origin
            )
            params, errors = self._populate_async(request_context, expanded_incoming)
            # params have had dynamic defaults requiring like dataset contents expanded out
            # so we can use that backfill job_tool_state
            fill_dynamic_defaults(request_context, self.inputs, job_tool_state, params)
            internal_tool_state = JobInternalToolState(job_tool_state)
            validate_against_model(job_internal_model(), internal_tool_state.input_state)

            internal_states.append(internal_tool_state)
            all_errors.append(errors)
            all_params.append(params)
        unset_dataset_matcher_factory(request_context)

        log.info(validation_timer)
        return all_params, all_errors, collection_info, internal_states, len(expanded_incomings)

    def expand_incoming(
        self, request_context: WorkRequestContext, incoming: ToolRequestT, input_format: InputFormatT = "legacy"
    ) -> tuple[
        list[ToolStateJobInstancePopulatedT],
        list[ParameterValidationErrorsT],
        int | None,
        MatchingCollections | None,
    ]:
        rerun_remap_job_id = _rerun_remap_job_id(request_context, incoming, self.id)
        set_dataset_matcher_factory(request_context, self)
        # Fixed set of input parameters may correspond to any number of jobs.
        # Expand these out to individual parameters for given jobs (tool executions).
        expanded_incomings: list[ToolStateJobInstanceExpansionT]
        collection_info: MatchingCollections | None
        expanded_incomings, collection_info = expand_meta_parameters(
            request_context, self, incoming, input_format=input_format
        )

        self._ensure_expansion_is_valid(expanded_incomings, rerun_remap_job_id)

        # Process incoming data
        validation_timer = self.app.execution_timer_factory.get_timer(
            "internals.galaxy.tools.validation",
            "Validated and populated state for tool request",
        )
        all_errors: list[ParameterValidationErrorsT] = []
        all_params: list[ToolStateJobInstancePopulatedT] = []

        for expanded_incoming in expanded_incomings:
            params, errors = self._populate(request_context, expanded_incoming, input_format)
            all_errors.append(errors)
            all_params.append(params)
        unset_dataset_matcher_factory(request_context)

        log.info(validation_timer)
        return all_params, all_errors, rerun_remap_job_id, collection_info

    def _ensure_expansion_is_valid(
        self,
        expanded_incomings: list[JobInternalToolState] | list[ToolStateJobInstanceT],
        rerun_remap_job_id: int | None,
    ) -> None:
        """If the request corresponds to multiple jobs but this doesn't work with request configuration - raise an error.

        In particular check if this is a data source job or if we're remapping a single job - in either case we should
        not have any expansion occuring.
        """
        produces_multiple_jobs = len(expanded_incomings) > 1
        if rerun_remap_job_id and produces_multiple_jobs:
            raise exceptions.RequestParameterInvalidException(
                f"Failure executing tool with id '{self.id}' (cannot create multiple jobs when remapping existing job)."
            )

        if self.input_translator and produces_multiple_jobs:
            raise exceptions.RequestParameterInvalidException(
                f"Failure executing tool with id '{self.id}' (cannot create multiple jobs with this type of data source tool)."
            )

    def _populate(
        self, request_context, expanded_incoming: ToolStateJobInstanceT, input_format: InputFormatT
    ) -> tuple[ToolStateJobInstancePopulatedT, ParameterValidationErrorsT]:
        """Validate expanded parameters for a job to replace references with model objects.

        So convert a ToolStateJobInstanceT to a ToolStateJobInstancePopulatedT.
        """
        params: ToolStateJobInstancePopulatedT = {}
        errors: ParameterValidationErrorsT = {}
        if self.input_translator:
            self.input_translator.translate(expanded_incoming)
        if not self.check_values:
            # If `self.check_values` is false we don't do any checking or
            # processing on input  This is used to pass raw values
            # through to/from external sites.
            params = expanded_incoming
        else:
            # Update state for all inputs on the current page taking new
            # values from `incoming`.
            populate_state(
                request_context,
                self.inputs,
                expanded_incoming,
                params,
                errors,
                simple_errors=False,
                input_format=input_format,
            )
            self._handle_validate_input_hook(request_context, params, errors)
        return params, errors

    def _populate_async(
        self, request_context, expanded_incoming: ToolStateJobInstanceT
    ) -> tuple[ToolStateJobInstancePopulatedT, ParameterValidationErrorsT]:
        """Validate expanded parameters for a job to replace references with model objects.

        So convert a ToolStateJobInstanceT to a ToolStateJobInstancePopulatedT.
        """
        params: ToolStateJobInstancePopulatedT = {}
        errors: ParameterValidationErrorsT = {}
        if self.input_translator:
            self.input_translator.translate(expanded_incoming)
        if not self.check_values:
            # If `self.check_values` is false we don't do any checking or
            # processing on input  This is used to pass raw values
            # through to/from external sites.
            params = expanded_incoming
        else:
            populate_state_async(
                request_context,
                self.inputs,
                expanded_incoming,
                params,
                errors,
            )
            self._handle_validate_input_hook(request_context, params, errors)
        return params, errors

    def _handle_validate_input_hook(
        self, request_context, params: ToolStateJobInstancePopulatedT, errors: ParameterValidationErrorsT
    ) -> None:
        # If the tool provides a `validate_input` hook, call it.
        if validate_input := self.get_hook("validate_input"):
            # hooks are so terrible ... this is specifically for https://github.com/galaxyproject/tools-devteam/blob/main/tool_collections/gops/basecoverage/operation_filter.py
            legacy_non_dce_params = {
                k: v.hda if isinstance(v, model.DatasetCollectionElement) and v.hda else v for k, v in params.items()
            }
            validate_input(request_context, errors, legacy_non_dce_params, self.inputs)

    def completed_jobs(
        self,
        trans: "ProvidesUserContext",
        use_cached_job: bool,
        all_params: list[ToolStateJobInstancePopulatedT],
        recorded_job_indexes: set[int] | None = None,
    ) -> dict[int, Job | None]:
        completed_jobs: dict[int, Job | None] = {}
        for i, param in enumerate(all_params):
            if use_cached_job and trans.user and not (recorded_job_indexes and i in recorded_job_indexes):
                tool_id = self.id
                assert tool_id
                param_dump: ToolStateDumpedToJsonInternalT = params_to_json_internal(self.inputs, param, self.app)
                require_name_match = param.get("__when_value__") is not False
                completed_jobs[i] = self.job_search.by_tool_input(
                    user=trans.user,
                    tool_id=tool_id,
                    tool_version=self.version,
                    param=param,
                    param_dump=param_dump,
                    require_name_match=require_name_match,
                    dynamic_tool_id=self.dynamic_tool_id,
                )
            else:
                completed_jobs[i] = None
        return completed_jobs

    def handle_input_async(
        self,
        request_context: WorkRequestContext,
        tool_request: ToolRequest,
        tool_state: RequestInternalDereferencedToolState,
        history: model.History | None = None,
        use_cached_job: bool = DEFAULT_USE_CACHED_JOB,
        preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
        rerun_remap_job_id: int | None = None,
        credentials_context: CredentialsContext | None = None,
        input_format: str = "legacy",
        output_actions: Mapping[str, ToolOutputActions] | None = None,
    ):
        """The tool request API+tasks version of handle_input."""
        all_params, all_errors, collection_info, job_tool_states = self.expand_incoming_async(
            request_context, tool_state, rerun_remap_job_id
        )
        self.handle_incoming_errors(all_errors)

        mapping_params = MappingParameters(tool_request.request, all_params, tool_state, job_tool_states)
        completed_jobs: dict[int, model.Job | None] = self.completed_jobs(request_context, use_cached_job, all_params)
        post_job_actions = post_job_actions_for_outputs(self, output_actions or {})
        execution_tracker = execute_async(
            request_context,
            self,
            mapping_params,
            request_context.history,
            tool_request,
            completed_jobs,
            rerun_remap_job_id=rerun_remap_job_id,
            preferred_object_store_id=preferred_object_store_id,
            credentials_context=credentials_context,
            collection_info=collection_info,
            post_job_actions=post_job_actions,
        )
        return execution_tracker

    @property
    def runs_post_job_actions(self) -> bool:
        """Whether runs of this tool apply post job actions, e.g. the changes asked for their outputs."""
        return isinstance(self.tool_action, DefaultToolAction)

    @property
    def can_preview_outputs(self) -> bool:
        """Whether ``preview_outputs`` can describe this tool's outputs before it runs.

        Model operations create their outputs while executing, data source tools translate their
        inputs from another site, and tools without typed parameters can't take tool requests.
        """
        return (
            self.runs_post_job_actions
            and not isinstance(self.tool_action, ModelOperationToolAction)
            and self.input_translator is None
            and self.parameters is not None
        )

    def preview_outputs(
        self,
        request_context: WorkRequestContext,
        request_template: ToolRequestT,
        tool_state: RequestInternalDereferencedToolState,
    ) -> ToolOutputsPreview:
        """Describe the jobs and outputs a tool request would create, without creating anything.

        :param request_template: the decoded request state, as ``handle_input_async`` gets it from
            the stored tool request
        :param tool_state: the dereferenced request state
        """
        assert self.can_preview_outputs
        tool_action = cast(DefaultToolAction, self.tool_action)
        # The outputs only depend on the first job; the others only count.
        all_params, all_errors, collection_info, job_tool_states, job_count = self._expand_incoming_async(
            request_context, tool_state, None, limit=1
        )
        self.handle_incoming_errors(all_errors)
        history = request_context.history
        implicit_plans = None
        if collection_info is not None:
            # Planned before the first job's planner adds to its params, as a run precreates them.
            mapping_params = MappingParameters(request_template, all_params, tool_state, job_tool_states)
            tracker = ToolExecutionTracker(request_context, self, mapping_params, collection_info)
            implicit_plans = tracker.plan_implicit_outputs(history, request_template)
        job_planner = None
        if all_params:
            job_planner = tool_action.preview_output_planner(
                request_context, self, all_params[0], history, collection_info=collection_info
            )
        if implicit_plans is not None:
            outputs = planned_implicit_outputs(implicit_plans, job_planner)
        elif job_planner is not None:
            outputs = job_planner.planned_outputs()
        else:
            # A request that expands to no jobs creates nothing.
            outputs = []
        return ToolOutputsPreview(supported=True, job_count=job_count, outputs=outputs)

    def handle_input(
        self,
        trans: "ProvidesHistoryContext",
        incoming: ToolRequestT,
        history: History | None = None,
        use_cached_job: bool = DEFAULT_USE_CACHED_JOB,
        preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
        credentials_context: CredentialsContext | None = None,
        input_format: InputFormatT = "legacy",
        tags: list[str] | None = None,
        send_email_notification: bool = False,
        send_notification: bool = False,
        output_actions: Mapping[str, ToolOutputActions] | None = None,
    ):
        """
        Process incoming parameters for this tool from the dict `incoming`,
        update the tool state (or create if none existed), and either return
        to the form or execute the tool (only if 'execute' was clicked and
        there were no errors).
        """
        request_context = proxy_work_context_for_history(trans, history=history)
        all_params, all_errors, rerun_remap_job_id, collection_info = self.expand_incoming(
            request_context, incoming=incoming, input_format=input_format
        )

        # If there were errors, we stay on the same page and display them
        self.handle_incoming_errors(all_errors)

        mapping_params = MappingParameters(incoming, all_params, None, None)
        if use_cached_job:
            mapping_params.param_template["__use_cached_job__"] = use_cached_job
        completed_jobs: dict[int, Job | None] = self.completed_jobs(trans, use_cached_job, all_params)
        post_job_actions = post_job_actions_for_outputs(self, output_actions or {})
        execution_tracker = execute_sync(
            trans,
            self,
            mapping_params,
            history=request_context.history,
            rerun_remap_job_id=rerun_remap_job_id,
            preferred_object_store_id=preferred_object_store_id,
            credentials_context=credentials_context,
            collection_info=collection_info,
            completed_jobs=completed_jobs,
            post_job_actions=post_job_actions,
        )

        if tags:
            execution_tracker.apply_tags(trans.tag_handler, trans.user, tags)
            trans.sa_session.commit()
        # Completion requests are recorded only when notifications or SMTP are configured.
        if send_notification or send_email_notification:
            execution_tracker.request_completion_notification(trans.user, request_context.history)
            trans.sa_session.commit()

        # Raise an exception if there were jobs to execute and none of them were submitted,
        # if at least one is submitted or there are no jobs to execute - return aggregate
        # information including per-job errors. Arguably we should just always return the
        # aggregate information - we just haven't done that historically.
        raise_execution_exception = not execution_tracker.successful_jobs and len(all_params) > 0

        if raise_execution_exception:
            example_error = execution_tracker.execution_errors[0]
            assert example_error
            if isinstance(example_error, exceptions.MessageException):
                raise example_error
            else:
                # Fallback, though everything here should already be a MessageException.
                raise exceptions.MessageException(str(example_error))

        return dict(
            out_data=execution_tracker.output_datasets,
            num_jobs=len(execution_tracker.successful_jobs),
            job_errors=execution_tracker.execution_errors,
            jobs=execution_tracker.successful_jobs,
            output_collections=execution_tracker.output_collections,
            implicit_collections=execution_tracker.implicit_collections,
        )

    def handle_incoming_errors(self, all_errors: list[ParameterValidationErrorsT]) -> None:
        if any(all_errors):
            # simple param_key -> message string for tool form.
            err_data = {key: unicodify(value) for d in all_errors for (key, value) in d.items()}
            param_errors = {}
            for d in all_errors:
                for key, value in d.items():
                    if isinstance(value, ParameterValueError):
                        value_obj = value.to_dict()
                    else:
                        value_obj = {"message": unicodify(value)}
                    param_errors[key] = value_obj
            raise exceptions.RequestParameterInvalidException(
                ", ".join(msg for msg in err_data.values()), err_data=err_data, param_errors=param_errors
            )

    def handle_single_execution(
        self,
        trans: "ProvidesHistoryContext",
        rerun_remap_job_id: int | None,
        execution_slice: ExecutionSlice,
        history: History,
        execution_cache: ToolExecutionCache,
        completed_job: Job | None,
        collection_info: MatchingCollections | None,
        job_callback: JobCallbackT | None,
        preferred_object_store_id: str | None,
        credentials_context: CredentialsContext | None,
        flush_job: bool,
        skip: bool,
    ):
        """
        Return a pair with whether execution is successful as well as either
        resulting output data or an error message indicating the problem.
        """
        try:
            rval = self._execute(
                trans,
                incoming=execution_slice.param_combination,
                validated_parameters=execution_slice.validated_param_combination,
                history=history,
                rerun_remap_job_id=rerun_remap_job_id,
                execution_cache=execution_cache,
                dataset_collection_elements=execution_slice.dataset_collection_elements,
                completed_job=completed_job,
                collection_info=collection_info,
                job_callback=job_callback,
                preferred_object_store_id=preferred_object_store_id,
                credentials_context=credentials_context,
                flush_job=flush_job,
                skip=skip,
            )
            job = rval[0]
            out_data = rval[1]
            if len(rval) > 2:
                execution_slice.history = rval[2]
        except (webob.exc.HTTPFound, exceptions.MessageException) as e:
            # if it's a webob redirect exception, pass it up the stack
            raise e
        except ToolInputsNotReadyException as e:
            return False, e
        except Exception as e:
            log.exception("Exception caught while attempting to execute tool with id '%s':", self.id)
            message = f"Error executing tool with id '{self.id}': {unicodify(e)}"
            return False, message
        if isinstance(out_data, dict):
            return job, list(out_data.items())
        else:
            if isinstance(out_data, str):
                message = out_data
            else:
                message = f"Failure executing tool with id '{self.id}' (invalid data returned from tool execution)"
            return False, message

    @property
    def has_data_table(self) -> bool:
        """Whether any select input, including inactive branches, uses ``from_data_table`` options."""
        params = chain(self.input_params, conditional_selectors(self.inputs))
        return any(is_data_table_select(param) for param in params)

    def is_using_data_table(self, job: Job) -> bool:
        """Whether the job selected an installed data table entry in its active parameter state.

        History datasets supplied to a table-backed select do not count. Job
        parameters are only read for tools that have data table inputs.
        """
        return self.has_data_table and uses_data_table(self.inputs, job.raw_param_dict())

    @property
    def params_with_missing_data_table_entry(self):
        """
        Return all parameters that are dynamically generated select lists whose
        options require an entry not currently in the tool_data_table_conf.xml file.
        """
        params = []
        for input_param in self.input_params:
            if isinstance(input_param, SelectToolParameter) and input_param.is_dynamic:
                options = input_param.options
                if options and options.missing_tool_data_table_name and input_param not in params:
                    params.append(input_param)
        return params

    @property
    def params_with_missing_index_file(self):
        """
        Return all parameters that are dynamically generated
        select lists whose options refer to a  missing .loc file.
        """
        params = []
        for input_param in self.input_params:
            if isinstance(input_param, SelectToolParameter) and input_param.is_dynamic:
                options = input_param.options
                if (
                    options
                    and options.tool_data_table
                    and options.tool_data_table.missing_index_file
                    and input_param not in params
                ):
                    params.append(input_param)
        return params

    def get_static_param_values(self, trans: "ProvidesHistoryContext"):
        """
        Returns a map of parameter names and values if the tool does not
        require any user input. Will raise an exception if any parameter
        does require input.
        """
        args = {}
        for key, param in self.inputs.items():
            # BaseURLToolParameter is now a subclass of HiddenToolParameter, so
            # we must check if param is a BaseURLToolParameter first
            if isinstance(param, BaseURLToolParameter):
                args[key] = param.get_initial_value(trans, None)
            elif isinstance(param, HiddenToolParameter):
                args[key] = model.User.expand_user_properties(trans.user, param.value)
            else:
                args[key] = param.get_initial_value(trans, None)
        if self.tool_type == "data_source_async":
            for environment_variable in self.environment_variables:
                # no user logged: no api_key to inject
                if trans.user:
                    if environment_variable["inject"]:
                        # we need to get the value of api_key as there is no template for it
                        from galaxy.managers import api_keys

                        # aki_key is always created?
                        api_key = api_keys.ApiKeyManager(trans.app).get_or_create_api_key(trans.user)
                        if api_key:
                            args[environment_variable["name"]] = api_key
                            continue
                args[environment_variable["name"]] = environment_variable["template"]
        return args

    def execute(
        self,
        trans: "ProvidesHistoryContext",
        incoming: ToolStateJobInstancePopulatedT | None = None,
        history: History | None = None,
        set_output_hid: bool = DEFAULT_SET_OUTPUT_HID,
        flush_job: bool = True,
        completed_job: Job | None = None,
    ):
        """
        Execute the tool using parameter values in `incoming`. This just
        dispatches to the `ToolAction` instance specified by
        `self.tool_action`. In general this will create a `Job` that
        when run will build the tool's outputs, e.g. `DefaultToolAction`.

        _execute has many more options but should be accessed through
        handle_single_execution. The public interface to execute should be
        rarely used and in more specific ways.
        """
        return self._execute(
            trans,
            incoming=incoming,
            history=history,
            set_output_hid=set_output_hid,
            flush_job=flush_job,
            completed_job=completed_job,
        )

    def _execute(
        self,
        trans: "ProvidesHistoryContext",
        incoming: ToolStateJobInstancePopulatedT | None = None,
        validated_parameters: JobInternalToolState | None = None,
        history: History | None = None,
        rerun_remap_job_id: int | None = DEFAULT_RERUN_REMAP_JOB_ID,
        execution_cache: ToolExecutionCache | None = None,
        dataset_collection_elements: DatasetCollectionElementsSliceT | None = None,
        completed_job: Job | None = None,
        collection_info: MatchingCollections | None = None,
        job_callback: JobCallbackT | None = DEFAULT_JOB_CALLBACK,
        preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
        credentials_context: CredentialsContext | None = None,
        set_output_hid: bool = DEFAULT_SET_OUTPUT_HID,
        flush_job: bool = True,
        skip: bool = False,
    ):
        if incoming is None:
            incoming = {}
        try:
            return self.tool_action.execute(
                self,
                trans,
                incoming=incoming,
                history=history,
                job_params=None,
                rerun_remap_job_id=rerun_remap_job_id,
                execution_cache=execution_cache,
                dataset_collection_elements=dataset_collection_elements,
                completed_job=completed_job,
                collection_info=collection_info,
                job_callback=job_callback,
                preferred_object_store_id=preferred_object_store_id,
                credentials_context=credentials_context,
                set_output_hid=set_output_hid,
                flush_job=flush_job,
                skip=skip,
            )
        except exceptions.ToolExecutionError as exc:
            job = exc.job
            job_id = UNKNOWN
            if job is not None:
                job.mark_failed(info=exc.err_msg, blurb=exc.err_code.default_error_message)
                job_id = job.id
            log.error("Tool execution failed for job: %s", job_id)
            raise

    def params_to_strings(self, params: ToolStateJobInstancePopulatedT, app, nested=False):
        return params_to_strings(self.inputs, params, app, nested)

    def params_from_strings(self, params: dict, ignore_errors: bool = False) -> dict:
        return params_from_strings(self.inputs, params, self.app, ignore_errors)

    def get_param_values(self, job: Job, ignore_errors: bool = False) -> dict:
        """
        Read encoded parameter values from the database and turn back into a
        dict of tool parameter values.
        """
        param_dict = job.raw_param_dict()
        return self.params_from_strings(param_dict, ignore_errors=ignore_errors)

    def check_and_update_param_values(
        self,
        values,
        trans: "ProvidesHistoryContext",
        update_values: bool = True,
        workflow_building_mode: bool = False,
        filled_defaults: dict[str, str] | None = None,
    ):
        """
        Check that all parameters have values, and fill in with default
        values where necessary. This could be called after loading values
        from a database in case new parameters have been added.

        If ``filled_defaults`` is given, parameters that had no value and got their default are reported
        there instead of in the returned messages, which then only hold values that had to be replaced.
        """
        messages: dict[str, Any] = {}
        request_context = proxy_work_context_for_history(trans, workflow_building_mode=workflow_building_mode)

        def validate_inputs(input, value, error, parent, context, prefixed_name: str, prefixed_label, **kwargs):
            if not error:
                value, error = check_param(request_context, input, value, context)
            if error:
                if update_values and not hasattr(input, "data_ref"):
                    try:
                        previous_value = value
                        value = input.get_initial_value(request_context, context)
                        if not prefixed_name.startswith("__"):
                            message = (
                                error
                                if previous_value == value
                                else f"{error} Using default: {_describe_default(input, value)}."
                            )
                            # a required parameter whose default lookup gave None was not filled; it stays a problem
                            missing = input.name not in parent
                            if missing and filled_defaults is not None and (value is not None or input.optional):
                                default = "no value" if value is None else _describe_default(input, value)
                                filled_defaults[prefixed_name] = f"Default for '{prefixed_label}': {default}."
                            else:
                                messages[prefixed_name] = message
                        parent[input.name] = value
                    except Exception:
                        messages[prefixed_name] = f"Attempt to replace invalid value for '{prefixed_label}' failed."
                else:
                    messages[prefixed_name] = error

        visit_input_values(self.inputs, values, validate_inputs)
        return messages

    def build_dependency_cache(self, **kwds):
        if isinstance(self.app.toolbox.dependency_manager, CachedDependencyManager):
            self.app.toolbox.dependency_manager.build_cache(
                requirements=self.requirements,
                installed_tool_dependencies=self.installed_tool_dependencies,
                tool_dir=self.tool_dir,
                job_directory=None,
                metadata=False,
                tool_instance=self,
                **kwds,
            )

    def build_dependency_shell_commands(self, job_directory=None, metadata=False):
        """
        Return a list of commands to be run to populate the current environment to include this tools requirements.
        """
        return self.app.toolbox.dependency_manager.dependency_shell_commands(
            requirements=self.requirements,
            installed_tool_dependencies=self.installed_tool_dependencies,
            tool_dir=self.tool_dir,
            job_directory=job_directory,
            preserve_python_environment=self.requires_galaxy_python_environment,
            metadata=metadata,
            tool_instance=self,
        )

    @property
    def installed_tool_dependencies(self):
        if self.tool_shed_repository:
            installed_tool_dependencies = self.tool_shed_repository.tool_dependencies_installed_or_in_error
        else:
            installed_tool_dependencies = None
        return installed_tool_dependencies

    @property
    def tool_requirements_status(self):
        """
        Return a list of dictionaries for all tool dependencies with their associated status
        """
        return self._view.get_requirements_status({self.id: self.tool_requirements}, self.installed_tool_dependencies)

    def parse_redirect_url(self, data, param_dict):
        """
        Parse the REDIRECT_URL tool param. Tools that send data to an external
        application via a redirect must include the following 3 tool params:

        1) REDIRECT_URL - the url to which the data is being sent

        2) DATA_URL - the url to which the receiving application will send an
           http post to retrieve the Galaxy data

        3) GALAXY_URL - the url to which the external application may post
           data as a response
        """
        redirect_url = param_dict.get("REDIRECT_URL")
        redirect_url_params = self.build_redirect_url_params(param_dict)
        assert redirect_url_params is not None
        # Add the parameters to the redirect url.  We're splitting the param
        # string on '**^**' because the self.parse() method replaced white
        # space with that separator.
        params = redirect_url_params.split("**^**")
        rup_dict = {}
        for param in params:
            p_list = param.split("=")
            p_name = p_list[0]
            p_val = p_list[1]
            rup_dict[p_name] = p_val
        DATA_URL = param_dict.get("DATA_URL", None)
        assert DATA_URL is not None, "DATA_URL parameter missing in tool config."
        DATA_URL += f"/{str(data.id)}/display"
        redirect_url += f"?DATA_URL={DATA_URL}"
        # Add the redirect_url_params to redirect_url
        for p_name in rup_dict:
            redirect_url += f"&{p_name}={rup_dict[p_name]}"
        # Add the current user email to redirect_url
        if data.user:
            USERNAME = str(data.user.email)
        else:
            USERNAME = "Anonymous"
        redirect_url += f"&USERNAME={USERNAME}"
        return redirect_url

    def exec_before_job(self, app, inp_data: InpDataDictT, out_data: OutDataDictT, param_dict=None):
        pass

    def output_parameter_json(self, out_data: OutDataDictT, param_dict) -> tuple[str, str] | None:
        """Return the compute-side output path to seed with JSON parameters, and that JSON."""
        return None

    def exec_after_process(self, app, inp_data, out_data, param_dict, job, final_job_state: str | None = None):
        pass

    def job_failed(self, job_wrapper, message, exception=False):
        """
        Called when a job has failed
        """

    def discover_outputs(
        self,
        out_data,
        out_collections,
        tool_provided_metadata,
        tool_working_directory,
        job: Job,
        input_ext,
        input_dbkey,
        inp_data=None,
        final_job_state="ok",
        metadata_tmp_files_dir: str | None = None,
    ):
        """
        Find any additional datasets generated by a tool and attach (for
        cases where number of outputs is not known in advance).
        """
        # given the job_execution import is the only one, probably makes sense to refactor this out
        # into job_wrapper.
        tool = self
        permission_provider = PermissionProvider(inp_data, tool.app.security_agent, job)
        metadata_source_provider = MetadataSourceProvider(inp_data)
        job_context = JobContext(
            tool,
            tool_provided_metadata,
            job,
            tool_working_directory,
            permission_provider,
            metadata_source_provider,
            input_dbkey,
            object_store=tool.app.object_store,
            final_job_state=final_job_state,
            flush_per_n_datasets=tool.app.config.flush_per_n_datasets,
            max_discovered_files=tool.app.config.max_discovered_files,
            metadata_tmp_files_dir=metadata_tmp_files_dir,
        )
        collected = output_collect.collect_primary_datasets(
            job_context,
            out_data,
            input_ext,
        )
        output_collect.collect_dynamic_outputs(
            job_context,
            out_collections,
        )
        # Return value only used in unit tests. Probably should be returning number of collected
        # bytes instead?
        return collected

    def to_archive(self):
        tarball_files = []
        temp_files = []
        assert self.config_file
        with open(os.path.abspath(self.config_file)) as fh1:
            tool_xml = fh1.read()
        # Retrieve tool help images and rewrite the tool's xml into a temporary file with the path
        # modified to be relative to the repository root.
        image_found = False
        if self.raw_help is not None and self.raw_help.format == "restructuredtext":
            tool_help = self.help_html
            # Check each line of the rendered tool help for an image tag that points to a location under static/
            for help_line in tool_help.split("\n"):
                image_regex = re.compile(r'img alt="[^"]+" src="\${static_path}/([^"]+)"')
                matches = re.search(image_regex, help_line)
                if matches is not None:
                    tool_help_image = matches.group(1)
                    tarball_path = tool_help_image
                    filesystem_path = os.path.abspath(os.path.join(self.app.config.root, "static", tool_help_image))
                    if os.path.exists(filesystem_path):
                        tarball_files.append((filesystem_path, tarball_path))
                        image_found = True
                        tool_xml = tool_xml.replace(f"${{static_path}}/{tarball_path}", tarball_path)
        # If one or more tool help images were found, add the modified tool XML to the tarball instead of the original.
        if image_found:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".xml", delete=False) as fh2:
                new_tool_config = fh2.name
                fh2.write(tool_xml)
            tool_tup = (new_tool_config, os.path.split(self.config_file)[-1])
            temp_files.append(new_tool_config)
        else:
            tool_tup = (os.path.abspath(self.config_file), os.path.split(self.config_file)[-1])
        tarball_files.append(tool_tup)
        # TODO: This feels hacky.
        if self.command:
            tool_command = self.command.strip().split()[0]
            tool_path = os.path.dirname(os.path.abspath(self.config_file))
            # Add the tool XML to the tuple that will be used to populate the tarball.
            if os.path.exists(os.path.join(tool_path, tool_command)):
                tarball_files.append((os.path.join(tool_path, tool_command), tool_command))
        # Find and add macros and code files.
        for external_file in self.get_externally_referenced_paths(os.path.abspath(self.config_file)):
            external_file_abspath = os.path.abspath(os.path.join(tool_path, external_file))
            tarball_files.append((external_file_abspath, external_file))
        if os.path.exists(os.path.join(tool_path, "Dockerfile")):
            tarball_files.append((os.path.join(tool_path, "Dockerfile"), "Dockerfile"))
        # Find tests, and check them for test data.
        if (tests := self.tests) is not None:
            for test in tests:
                # Add input file tuples to the list.
                for input in test.inputs:
                    for input_value in test.inputs[input]:
                        input_filename = str(input_value)
                        input_path = os.path.abspath(os.path.join("test-data", input_filename))
                        if os.path.exists(input_path):
                            td_tup = (input_path, os.path.join("test-data", input_filename))
                            tarball_files.append(td_tup)
                # And add output file tuples to the list.
                for _, filename, _ in test.outputs:
                    output_filepath = os.path.abspath(os.path.join("test-data", filename))
                    if os.path.exists(output_filepath):
                        td_tup = (output_filepath, os.path.join("test-data", filename))
                        tarball_files.append(td_tup)
        for param in self.input_params:
            # Check for tool data table definitions.
            param_options = getattr(param, "options", None)
            if param_options is not None:
                if hasattr(param_options, "tool_data_table"):
                    data_table = param_options.tool_data_table
                    if hasattr(data_table, "filenames"):
                        data_table_definitions = []
                        for data_table_filename in data_table.filenames:
                            # FIXME: from_shed_config seems to always be False.
                            if not data_table.filenames[data_table_filename]["from_shed_config"]:
                                tar_file = f"{data_table.filenames[data_table_filename]['filename']}.sample"
                                sample_file = os.path.join(
                                    data_table.filenames[data_table_filename]["tool_data_path"], tar_file
                                )
                                # Use the .sample file, if one exists. If not, skip this data table.
                                if os.path.exists(sample_file):
                                    tarfile_path, tarfile_name = os.path.split(tar_file)
                                    tarfile_path = os.path.join("tool-data", tarfile_name)
                                    tarball_files.append((sample_file, tarfile_path))
                                data_table_definitions.append(data_table.xml_string)
                        if len(data_table_definitions) > 0:
                            # Put the data table definition XML in a temporary file.
                            table_definition = '<?xml version="1.0" encoding="utf-8"?>\n<tables>\n    %s</tables>'
                            table_definition = table_definition % "\n".join(data_table_definitions)
                            with tempfile.NamedTemporaryFile(mode="w", delete=False) as fh3:
                                table_conf = fh3.name
                                fh3.write(table_definition)
                            tarball_files.append(
                                (table_conf, os.path.join("tool-data", "tool_data_table_conf.xml.sample"))
                            )
                            temp_files.append(table_conf)
        # Create the tarball.
        with tempfile.NamedTemporaryFile(suffix=".tgz", delete=False) as fh4:
            tarball_archive = fh4.name
        tarball = tarfile.open(name=tarball_archive, mode="w:gz")
        # Add the files from the previously generated list.
        for fspath, tarpath in tarball_files:
            tarball.add(fspath, arcname=tarpath)
        tarball.close()
        # Delete any temporary files that were generated.
        for temp_file in temp_files:
            os.remove(temp_file)
        return tarball_archive

    @property
    def data_inputs(self) -> list[ToolDataInput]:
        """Dataset and collection inputs of the tool; empty when its inputs have no parameter model."""
        return data_inputs_for_parameters(self.parameters) if self.parameters is not None else []

    def to_panel_entry(self, trans: "ProvidesUserContext") -> dict[str, Any]:
        """The complete per-tool panel/listing payload — see
        :class:`galaxy.tool_util.toolbox.entry.ToolPanelEntry` for the
        contract. ``to_dict`` layers io/help extras on top of this.
        """
        panel_section_id, panel_section_name = self.get_panel_section()
        # FIXME: the Tool class should declare directly, instead of ad hoc inspection
        regular_form = self.__class__ == Tool or isinstance(self, (DatabaseOperationTool, InteractiveTool))
        assert self.id, "Tool id must be set to build the panel entry"
        link = tool_runner_link(self.app.config.galaxy_url_prefix, self.id, isinstance(self, DataSourceTool))
        kwargs: dict[str, Any] = self._dictify_view_keys()
        kwargs.update(
            icon=self.icon,
            edam_operations=self.edam_operations,
            edam_topics=self.edam_topics,
            hidden=self.hidden,
            is_workflow_compatible=self.is_workflow_compatible,
            xrefs=self.xrefs,
            versions=self.tool_versions,
            hidden_versions=self.hidden_tool_versions,
            link=link,
            has_parameters=self.parameters is not None,
            panel_section_id=panel_section_id,
            panel_section_name=panel_section_name,
            form_style="regular" if regular_form else "special",
        )
        if self.dynamic_tool_uuid:
            kwargs["uuid"] = str(self.dynamic_tool_uuid)
        if getattr(self, "tool_shed", None):
            kwargs["tool_shed_repository"] = ToolShedRepositoryInfo(
                name=self.repository_name,
                owner=self.repository_owner,
                changeset_revision=self.changeset_revision,
                tool_shed=self.tool_shed,
            )
        if trans.user_is_admin:
            kwargs["config_file"] = None if not self.config_file else os.path.abspath(self.config_file)
            if (patches := patches_as_dicts(self.patch)) is not None:
                kwargs["patches"] = patches
        return ToolPanelEntry(**kwargs).model_dump(exclude_unset=True)

    def to_dict(self, trans: "ProvidesHistoryContext", link_details=False, io_details=False, tool_help=False):
        """Returns dict of tool.

        ``link_details`` is accepted for backwards compatibility and no
        longer gates any field.
        """
        tool_dict = self.to_panel_entry(trans)

        # Add input and output details.
        if io_details:
            tool_dict["inputs"] = [input.to_dict(trans) for input in self.inputs.values()]
            tool_dict["outputs"] = [output.to_dict(app=self.app) for output in self.outputs.values()]
        if tool_help:
            # The toolbox index returns this for every tool at once, so help is
            # returned as written rather than rendered.
            help_content = self.raw_help
            tool_dict["help"] = help_content.content if help_content else ""
            tool_dict["help_format"] = help_content.format if help_content else "restructuredtext"

        return tool_dict

    def to_json(
        self,
        trans: "ProvidesHistoryContext",
        kwd=None,
        job: Job | None = None,
        workflow_building_mode=False,
        history: History | None = None,
        options_pagination: OptionsPaginationT | None = None,
    ):
        """
        Recursively creates a tool dictionary containing repeats, dynamic options and updated states.

        ``options_pagination`` is forwarded to data/data_collection parameters'
        ``to_dict`` via :func:`populate_model`. Map keys are full dotted parameter
        names (Galaxy ``|``-separated convention).
        """
        if kwd is None:
            kwd = {}
        if (
            workflow_building_mode is workflow_building_modes.USE_HISTORY
            or workflow_building_mode is workflow_building_modes.DISABLED
        ):
            # We don't need a history when exporting a workflow for the workflow editor or when downloading a workflow
            history = history or trans.history
            if history is None and job is not None:
                assert job.history
                history = self.history_manager.get_owned(job.history.id, trans.user, current_history=trans.history)
            # We can show the tool form if the current user is anonymous and doesn't have a history
            user = trans.get_user()
            if history is None and user is not None:
                raise exceptions.MessageException("History unavailable. Please specify a valid history id")

        # build request context
        request_context = proxy_work_context_for_history(trans, history, workflow_building_mode=workflow_building_mode)

        # load job parameters into incoming
        tool_message = ""
        tool_warnings = None
        if job:
            try:
                job_params = self.get_param_values(job, ignore_errors=True)
                tool_warnings = self.check_and_update_param_values(job_params, request_context, update_values=True)
                self._map_source_to_history(request_context, self.inputs, job_params)
                tool_message = self._compare_tool_version(job)
                params_to_incoming(kwd, self.inputs, job_params, self.app)
            except Exception as e:
                raise exceptions.MessageException(unicodify(e))

        # create parameter object
        params = Params(kwd, sanitize=False)

        # do param translation here, used by datasource tools
        if self.input_translator:
            self.input_translator.translate(params)

        set_dataset_matcher_factory(request_context, self)
        # create tool state
        state_inputs: dict[str, str] = {}
        state_errors: ParameterValidationErrorsT = {}
        populate_state(request_context, self.inputs, params.__dict__, state_inputs, state_errors)

        # create tool model
        tool_model = self.to_dict(request_context)
        tool_model["inputs"] = []
        self.populate_model(
            request_context,
            self.inputs,
            state_inputs,
            tool_model["inputs"],
            options_pagination=options_pagination,
            incoming=params.__dict__,
        )
        unset_dataset_matcher_factory(request_context)

        # create tool help
        tool_help = ""
        tool_help_format = "restructuredtext"
        if self.raw_help and self.raw_help.format == "restructuredtext":
            tool_help = self.render_help(
                static_path=self.app.url_for("/static"), host_url=self.app.url_for("/", qualified=True)
            )
        elif self.raw_help:
            tool_help = self.raw_help.content
            tool_help_format = self.raw_help.format

        if isinstance(self.action, tuple):
            action = self.action[0] + self.app.url_for(self.action[1])
        else:
            action = self.app.url_for(self.action)

        state_inputs_json: ToolStateDumpedToJsonT = params_to_json(self.inputs, state_inputs, self.app)

        job_credentials_context = None
        # if we have a job, we can extract the credentials context used for the job
        if job and job.credentials_context_associations:
            job_credentials_context = build_credentials_context_response(job.credentials_context_associations)

        # update tool model
        tool_model.update(
            {
                "id": self.id,
                "help": tool_help,
                "help_format": tool_help_format,
                "citations": bool(self.citations),
                "sharable_url": self.sharable_url,
                "message": tool_message,
                "warnings": tool_warnings,
                "versions": self.tool_versions,
                "hidden_versions": self.hidden_tool_versions,
                "requirements": [{"name": r.name, "version": r.version} for r in self.requirements],
                "credentials": [credential.to_dict() for credential in self.credentials] if self.credentials else [],
                "errors": state_errors,
                "tool_errors": self.tool_errors,
                "state_inputs": state_inputs_json,
                "job_id": trans.security.encode_id(job.id) if job else None,
                "job_remap": job.remappable() if job else None,
                "job_credentials_context": job_credentials_context.model_dump() if job_credentials_context else None,
                "job_output_actions": (
                    {
                        output_name: actions.model_dump()
                        for output_name, actions in output_actions_of_job(job).items()
                        if output_name in self.outputs
                    }
                    if job and form_restores_output_changes(self)
                    else None
                ),
                "output_names": list(self.outputs),
                "history_id": trans.security.encode_id(history.id) if history else None,
                "display": self.display_interface,
                "action": action,
                "license": self.license,
                "creator": self.creator,
                "funding": self.funding,
                "method": self.method,
                "enctype": self.enctype,
            }
        )
        return swap_inf_nan(tool_model)

    def populate_model(
        self,
        request_context,
        inputs,
        state_inputs,
        group_inputs,
        other_values=None,
        options_pagination: OptionsPaginationT | None = None,
        incoming: dict[str, Any] | None = None,
    ):
        """
        Populates the tool model consumed by the client form builder.
        """
        populate_model(
            request_context=request_context,
            inputs=inputs,
            state_inputs=state_inputs,
            group_inputs=group_inputs,
            other_values=other_values,
            options_pagination=options_pagination,
            incoming=incoming,
        )

    def _map_source_to_history(self, trans: WorkRequestContext, tool_inputs: "ToolInputsT", params: dict) -> None:
        # Need to remap dataset parameters. Job parameters point to original
        # dataset used; parameter should be the analygous dataset in the
        # current history.
        history = trans.history
        assert history

        # Create index for hdas.
        hda_source_dict: dict[int | str, HistoryDatasetAssociation] = {}
        for hda in history.datasets:
            key = f"{hda.hid}_{hda.dataset.id}"
            hda_source_dict[hda.dataset.id] = hda_source_dict[key] = hda

        # Ditto for dataset collections.
        hdca_source_dict: dict[int | str, HistoryDatasetCollectionAssociation] = {}
        for hdca in history.dataset_collections:
            key = f"{hdca.hid}_{hdca.collection.id}"
            hdca_source_dict[hdca.collection.id] = hdca_source_dict[key] = hdca

        # Map dataset or collection to current history
        def map_to_history(value):
            if isinstance(value, HistoryDatasetAssociation):
                assert value.dataset is not None
                id = value.dataset.id
                source: (
                    dict[int | str, HistoryDatasetAssociation] | dict[int | str, HistoryDatasetCollectionAssociation]
                ) = hda_source_dict
            elif isinstance(value, HistoryDatasetCollectionAssociation):
                id = value.collection.id
                source = hdca_source_dict
            else:
                return None
            if (key := f"{value.hid}_{id}") in source:
                return source[key]
            elif id in source:
                return source[id]
            else:
                return None

        def mapping_callback(input, value, **kwargs):
            if isinstance(input, DataToolParameter):
                if isinstance(value, list):
                    values = []
                    for val in value:
                        new_val = map_to_history(val)
                        if new_val:
                            values.append(new_val)
                        else:
                            values.append(val)
                    return values
                else:
                    return map_to_history(value)
            elif isinstance(input, DataCollectionToolParameter):
                return map_to_history(value)

        visit_input_values(tool_inputs, params, mapping_callback)

    def _compare_tool_version(self, job: Job):
        """
        Compares a tool version with the tool version from a job (from ToolRunner).
        """
        tool_id = job.tool_id
        tool_version = job.tool_version
        if job.dynamic_tool_id:
            # This is the exact tool that was used to run the job.
            # We don't need to compare the version.
            return None
        message = ""
        try:
            tools = self.app.toolbox.get_tool(tool_id, tool_version=tool_version, get_all_versions=True) or []
            tool = self.app.toolbox.get_tool(tool_id, tool_version=tool_version) if tools else None
            if tool is None:
                raise exceptions.MessageException(
                    f"This dataset was created by an obsolete tool ({tool_id}). Can't re-run."
                )
            tool = self.app.toolbox.materialize_tool(tool, reason="detail")
            assert tool_id
            if (self.id != tool_id and self.old_id != tool_id) or self.version != tool_version:
                if self.id == tool_id:
                    if tool_version:
                        message = f'This job was run with tool version "{tool_version}", which is not available. '
                        if len(tools) > 1:
                            message += (
                                "You can re-run the job with the selected tool or choose another version of the tool. "
                            )
                        else:
                            message += "You can re-run the job with this tool version, which is a different version of the original tool. "
                else:
                    new_tool_shed_url = f"{tool.sharable_url}/{tool.changeset_revision}/"
                    old_tool_shed_url = get_tool_shed_url_from_tool_shed_registry(self.app, tool_id.split("/repos/")[0])
                    old_tool_shed_url = f"{old_tool_shed_url}/view/{tool.repository_owner}/{tool.repository_name}/"
                    message = f'This job was run with <a href="{old_tool_shed_url}" target="_blank">tool id "{tool_id}"</a>, version "{tool_version}", which is not available. '
                    if len(tools) > 1:
                        message += f'You can re-run the job with the selected <a href="{new_tool_shed_url}" target="_blank">tool id "{self.id}"</a> or choose another derivation of the tool. '
                    else:
                        message += f'You can re-run the job with <a href="{new_tool_shed_url}" target="_blank">tool id "{self.id}"</a>, which is a derivation of the original tool. '
            if not self.is_latest_version:
                message += "There is a newer version of this tool available."
        except Exception as e:
            raise exceptions.MessageException(unicodify(e))
        return message

    def get_default_history_by_trans(self, trans: "ProvidesHistoryContext", create=False):
        return trans.get_history(create=create)


class OutputParameterJSONTool(Tool):
    """
    Alternate implementation of Tool that provides parameters and other values
    JSONified within the contents of an output dataset
    """

    tool_type = "output_parameter_json"

    def _prepare_json_list(self, param_list):
        rval = []
        for value in param_list:
            if isinstance(value, dict):
                rval.append(self._prepare_json_param_dict(value))
            elif isinstance(value, list):
                rval.append(self._prepare_json_list(value))
            else:
                rval.append(str(value))
        return rval

    def _prepare_json_param_dict(self, param_dict):
        rval = {}
        for key, value in param_dict.items():
            if isinstance(value, MutableMapping):
                rval[key] = self._prepare_json_param_dict(value)
            elif isinstance(value, list):
                rval[key] = self._prepare_json_list(value)
            else:
                rval[key] = str(value)
        return rval

    def output_parameter_json(self, out_data: OutDataDictT, param_dict) -> tuple[str, str]:
        json_params = {}
        json_params["param_dict"] = self._prepare_json_param_dict(
            param_dict
        )  # it would probably be better to store the original incoming parameters here, instead of the Galaxy modified ones?
        json_params["output_data"] = []
        json_params["job_config"] = dict(
            GALAXY_DATATYPES_CONF_FILE=param_dict.get("GALAXY_DATATYPES_CONF_FILE"),
            GALAXY_ROOT_DIR=param_dict.get("GALAXY_ROOT_DIR"),
            TOOL_PROVIDED_JOB_METADATA_FILE=self.provided_metadata_file,
            FETCH_URL_ALLOWLIST=[str(ip) for ip in self.app.config.fetch_url_allowlist_ips],
        )
        json_filename = None
        for out_name, data in out_data.items():
            # use wrapped dataset to access certain values
            wrapped_data = param_dict.get(out_name)
            # allow multiple files to be created
            file_name = str(wrapped_data)
            extra_files_path = str(wrapped_data.files_path)
            assert data.dataset is not None
            data_dict = dict(
                out_data_name=out_name,
                ext=data.ext,
                dataset_id=data.dataset.id,
                hda_id=data.id,
                file_name=file_name,
                extra_files_path=extra_files_path,
            )
            json_params["output_data"].append(data_dict)
            if json_filename is None:
                json_filename = file_name
        if json_filename is None:
            raise Exception("Must call 'output_parameter_json' with 'out_data' containing at least one entry.")
        return json_filename, json.dumps(json_params)


class UserDefinedTool(Tool):
    tool_type = "user_defined"
    requires_js_runtime = True
    # Stored fields that the current schema no longer accepts and that were
    # dropped when the tool was loaded; reported with the same keys the
    # unprivileged tools API uses.
    dropped_representation_fields: Sequence[str] = ()

    def to_dict(self, trans, link_details=False, io_details=False, tool_help=False):
        tool_dict = super().to_dict(trans, link_details=link_details, io_details=io_details, tool_help=tool_help)
        if self.dropped_representation_fields:
            tool_dict["representation_status"] = "lifted"
            tool_dict["representation_errors"] = list(self.dropped_representation_fields)
        return tool_dict

    def to_json(self, *args, **kwargs):
        tool_model = super().to_json(*args, **kwargs)
        if self.dropped_representation_fields and not tool_model["message"]:
            tool_model["message"] = (
                "Parts of this tool's stored definition are not supported by this Galaxy version and were ignored: "
                f"{'; '.join(self.dropped_representation_fields)}. Edit the tool and save it again to remove them."
            )
        return tool_model

    def _parse_help(self, tool_source: ToolSource) -> HelpContent | None:
        # Help is author text and is only ever rendered as Markdown, including
        # stored tools whose help declares another format.
        help_content = tool_source.parse_help()
        if help_content and help_content.format != "markdown":
            help_content = HelpContent(format="markdown", content=help_content.content)
        return help_content


class ExpressionTool(Tool):
    requires_js_runtime = True
    tool_type = "expression"
    tool_type_local = True
    EXPRESSION_INPUTS_NAME = "_expression_inputs_.json"
    # Written to configs/ by exec_before_job.
    job_directory_files = (f"configs/{expressions.EXPRESSION_SCRIPT_NAME}", f"configs/{EXPRESSION_INPUTS_NAME}")

    def parse(self, tool_source: ToolSource, guid: str | None = None, dynamic: bool = False) -> None:
        super().parse(tool_source, guid, dynamic)
        if self.profile < 19.05:
            # Expression tools were introduced in 19.05 and we don't want crazy stuff like failing on stderr
            self.profile = 19.05

    def parse_command(self, tool_source):
        self.command = f"cd ../; {expressions.EXPRESSION_SCRIPT_CALL}"
        self.interpreter = None
        self._expression = tool_source.parse_expression().strip()

    def parse_outputs(self, tool_source):
        # Setup self.outputs and self.output_collections
        super().parse_outputs(tool_source)

        # Validate these outputs for expression tools.
        if len(self.output_collections) != 0:
            message = "Expression tools may not declare output collections at this time."
            raise Exception(message)
        for output in self.outputs.values():
            if not hasattr(output, "from_expression"):
                message = "Expression tools may not declare output datasets at this time."
                raise Exception(message)

    def exec_before_job(self, app, inp_data: InpDataDictT, out_data: OutDataDictT, param_dict=None):
        super().exec_before_job(app, inp_data, out_data, param_dict=param_dict)
        configs_directory = ensure_configs_directory(param_dict["__local_working_directory__"])
        expression_inputs_path = os.path.join(configs_directory, ExpressionTool.EXPRESSION_INPUTS_NAME)

        outputs = []
        for out_name in out_data.keys():
            output_def = self.outputs[out_name]
            wrapped_data = param_dict.get(out_name)
            file_name = str(wrapped_data)

            outputs.append(
                dict(
                    name=out_name,
                    from_expression=output_def.from_expression,
                    path=file_name,
                )
            )

        if param_dict is None:
            raise Exception("Internal error - param_dict is empty.")

        job: dict[str, str] = {}
        json_wrap(self.inputs, param_dict, self.profile, job, handle_files="OBJECT")
        expression_inputs = {
            "job": job,
            "script": self._expression,
            "outputs": outputs,
        }
        expressions.write_evalute_script(configs_directory)
        with open(expression_inputs_path, "w") as f:
            json.dump(expression_inputs, f)

    def exec_after_process(self, app, inp_data, out_data, param_dict, job, final_job_state=None):
        for key, val in self.outputs.items():
            if key not in out_data:
                # Skip filtered outputs
                continue
            if val.output_type == "data":
                with open(out_data[key].get_file_name()) as f:
                    src = json.load(f)
                if src is None:
                    continue
                assert isinstance(src, dict), f"Expected dataset 'src' to be a dictionary - actual type is {type(src)}"
                dataset_id = src["id"]
                copy_object = None
                for input_dataset in inp_data.values():
                    if input_dataset and input_dataset.id == dataset_id:
                        copy_object = input_dataset
                        break
                if copy_object is None:
                    raise exceptions.MessageException("Failed to find dataset output.")
                output = out_data[key]
                # if change_datatype PJA is associated with expression tool output the new output already has
                # the desired datatype, so we use it. If the extension is "data" there's no change_dataset PJA and
                # we want to use the existing extension.
                new_ext = (
                    output.extension if output.extension not in ("data", "expression.json") else copy_object.extension
                )
                require_metadata_regeneration = copy_object.extension != new_ext
                visible = output.visible
                output.copy_from(copy_object, include_metadata=not require_metadata_regeneration)
                output.visible = visible
                output.extension = new_ext
                if require_metadata_regeneration:
                    if app.config.enable_celery_tasks:
                        from galaxy.celery.tasks import set_metadata

                        output._state = model.Dataset.states.SETTING_METADATA
                        return set_metadata.si(
                            dataset_id=output.id, task_user_id=output.history.user_id, ensure_can_set_metadata=False
                        )
                    else:
                        # TODO: move exec_after_process into metadata script so this doesn't run on the headnode ?
                        output.init_meta()
                        try:
                            output.set_meta()
                            output.set_metadata_success_state()
                        except Exception:
                            output.state = HistoryDatasetAssociation.states.FAILED_METADATA
                            log.exception("Exception occured while setting metdata")

    def parse_environment_variables(self, tool_source):
        """Setup environment variable for inputs file."""
        environmnt_variables_raw = super().parse_environment_variables(tool_source)
        expression_script_inputs = dict(
            name="GALAXY_EXPRESSION_INPUTS",
            # Relative to the job directory, which the expression script runs from.
            template=f"configs/{ExpressionTool.EXPRESSION_INPUTS_NAME}",
        )
        environmnt_variables_raw.append(expression_script_inputs)
        return environmnt_variables_raw


class DataSourceTool(OutputParameterJSONTool):
    """
    Alternate implementation of Tool for data_source tools -- those that
    allow the user to query and extract data from another web site.
    """

    tool_type = "data_source"
    default_tool_action = DataSourceToolAction

    @property
    def wants_params_cleaned(self):
        """Indicates whether received, but undeclared request params should be cleaned."""
        if self.profile < 24.0:
            return False
        return True

    def _build_GALAXY_URL_parameter(self):
        assert self.id, "Tool id must be set to build GALAXY_URL parameter for data_source tool"
        return ToolParameter.build(
            self,
            XML(f'<param name="GALAXY_URL" type="baseurl" value="/tool_runner?tool_id={uri_safe_tool_id(self.id)}" />'),
        )

    def parse_inputs(self, tool_source):
        super().parse_inputs(tool_source)
        # data_source tools cannot check param values
        self.check_values = False
        if "GALAXY_URL" not in self.inputs:
            self.inputs["GALAXY_URL"] = self._build_GALAXY_URL_parameter()
            self.inputs_by_page[0]["GALAXY_URL"] = self.inputs["GALAXY_URL"]

    def exec_before_job(self, app, inp_data: InpDataDictT, out_data: OutDataDictT, param_dict=None):
        if param_dict is None:
            param_dict = {}
        dbkey = param_dict.get("dbkey")
        info = param_dict.get("info")
        data_type = param_dict.get("data_type")
        name = param_dict.get("name")

        for out_name, data in out_data.items():
            cur_base_param_name = f"GALAXY|{out_name}|"
            cur_name = param_dict.get(f"{cur_base_param_name}name", name)
            cur_dbkey = param_dict.get(f"{cur_base_param_name}dkey", dbkey)
            cur_info = param_dict.get(f"{cur_base_param_name}info", info)
            cur_data_type = param_dict.get(f"{cur_base_param_name}data_type", data_type)
            if cur_name:
                data.name = cur_name
            if not data.info and cur_info:
                data.info = cur_info
            if cur_dbkey:
                data.dbkey = cur_dbkey
            if cur_data_type:
                data.extension = cur_data_type


class AsyncDataSourceTool(DataSourceTool):
    tool_type = "data_source_async"

    def _build_GALAXY_URL_parameter(self):
        assert self.id, "Tool id must be set to build GALAXY_URL parameter for data_source_async tool"
        return ToolParameter.build(
            self, XML(f'<param name="GALAXY_URL" type="baseurl" value="/async/{uri_safe_tool_id(self.id)}" />')
        )


class DataDestinationTool(Tool):
    tool_type = "data_destination"


class SetMetadataTool(Tool):
    """
    Tool implementation for special tool that sets metadata on an existing
    dataset.
    """

    tool_type = "set_metadata"
    requires_setting_metadata = False
    tool_action: "SetMetadataToolAction"

    def regenerate_imported_metadata_if_needed(
        self,
        hda: HistoryDatasetAssociation,
        history: History,
        user: model.User | None,
        session_id: int | None,
    ) -> None:
        if hda.has_metadata_files:
            job, *_ = self.tool_action.execute_via_app(
                self,
                self.app,
                session_id,
                history.id,
                user,
                incoming={"input1": hda},
                overwrite=False,
            )
            self.app.job_manager.enqueue(job=job, tool=self)

    def exec_after_process(self, app, inp_data, out_data, param_dict, job, final_job_state=None):
        working_directory = JobWorkingDirectory(job, app.object_store).resolve()
        for name, dataset in inp_data.items():
            external_metadata = get_metadata_compute_strategy(app.config, job.id, tool_id=self.id)
            sa_session = app.model.context
            metadata_set_successfully = external_metadata.external_metadata_set_successfully(
                dataset, name, sa_session, working_directory=working_directory
            )
            if metadata_set_successfully:
                try:
                    # external_metadata_set_successfully is only an approximation (the metadata json file exists),
                    # things can still go wrong, but we don't want to fail here since it can lead to a resubmission loop
                    external_metadata.load_metadata(dataset, name, sa_session, working_directory=working_directory)
                except Exception:
                    metadata_set_successfully = False
                    log.exception("Exception occured while loading metadata results")
            if not metadata_set_successfully:
                dataset.state = model.DatasetInstance.states.FAILED_METADATA
                self.sa_session.add(dataset)
                self.sa_session.commit()
                return
            # If setting external metadata has failed, how can we inform the
            # user? For now, we'll leave the default metadata and set the state
            # back to its original.
            dataset.datatype.after_setting_metadata(dataset)
            if job and job.tool_id == "1.0.0":
                dataset.state = param_dict.get("__ORIGINAL_DATASET_STATE__")
            else:
                # Revert dataset.state to fall back to dataset.dataset.state
                dataset.set_metadata_success_state()
            # Need to reset the peek, which may rely on metadata
            # TODO: move this into metadata setting, setting the peek requires dataset access,
            # and large chunks of the dataset may be read here.
            try:
                dataset.set_peek()
            except Exception:
                log.exception("Exception occured while setting dataset peek")
            self.sa_session.add(dataset)
            self.sa_session.commit()

    def job_failed(self, job_wrapper, message, exception=False):
        job = job_wrapper.sa_session.get(Job, job_wrapper.job_id)
        if job:
            inp_data = {}
            for dataset_assoc in job.input_datasets:
                inp_data[dataset_assoc.name] = dataset_assoc.dataset
            return self.exec_after_process(job_wrapper.app, inp_data, {}, job_wrapper.get_param_dict(), job=job)


class ExportHistoryTool(Tool):
    tool_type = "export_history"
    template_job_parameters = Tool.template_job_parameters | {EXPORT_TO_URI}


class ImportHistoryTool(Tool):
    tool_type = "import_history"

    def exec_after_process(self, app, inp_data, out_data, param_dict, job, final_job_state=None):
        super().exec_after_process(app, inp_data, out_data, param_dict, job=job, final_job_state=final_job_state)
        if final_job_state != DETECTED_JOB_STATE.OK:
            return
        JobImportHistoryArchiveWrapper(self.app, job.id).cleanup_after_job()


class InteractiveTool(Tool):
    tool_type = "interactive"
    produces_entry_points = True

    def __init__(self, config_file, tool_source, app, **kwd):
        if not app.config.interactivetools_enable:
            raise ToolLoadConfigurationConflict(
                "Trying to load an InteractiveTool, but InteractiveTools are not enabled."
            )
        super().__init__(config_file, tool_source, app, **kwd)

    def __remove_interactivetool_by_job(self, job):
        if job:
            eps = job.interactivetool_entry_points
            log.debug("__remove_interactivetool_by_job: %s", eps)
            self.app.interactivetool_manager.remove_entry_points(eps)
        else:
            log.warning("Could not determine job to stop InteractiveTool: %s", job)

    def exec_after_process(self, app, inp_data, out_data, param_dict, job, final_job_state=None):
        super().exec_after_process(app, inp_data, out_data, param_dict, job=job, final_job_state=final_job_state)
        self.__remove_interactivetool_by_job(job)

    def job_failed(self, job_wrapper, message, exception=False):
        super().job_failed(job_wrapper, message, exception=exception)
        job = job_wrapper.sa_session.get(Job, job_wrapper.job_id)
        self.__remove_interactivetool_by_job(job)


def _data_manager_source_extra_files_paths(app, job, out_data: dict[str, Any]) -> dict[str, str]:
    """Return the compute-side extra-files roots for data manager outputs.

    Data managers running with ``outputs_to_working_directory`` or on a remote
    compute environment receive an extra-files path that differs from the path
    the handler later obtains from the object store. The staged output parameter
    JSON records the paths handed to the job. Jobs prepared without it fall back
    to the rules in ``OutputsToWorkingDirectoryPathRewriter``.
    """
    job_working_directory = JobWorkingDirectory(job, app.object_store).resolve()
    staged_parameters = os.path.join(job_working_directory, "configs", OUTPUT_PARAMETER_JSON_NAME)
    if os.path.exists(staged_parameters):
        with open(staged_parameters) as f:
            output_data = json.load(f)["output_data"]
        return {
            output["out_data_name"]: output["extra_files_path"]
            for output in output_data
            if out_data[output["out_data_name"]].ext == "data_manager_json"
        }

    outputs_to_working_directory = asbool(
        job.get_destination_configuration({}, app.config, "outputs_to_working_directory", False)
    )
    if not outputs_to_working_directory:
        return {}

    outputs_directory = None if Version(job.galaxy_version or "19.05") < Version("20.01") else "outputs"
    if outputs_directory is not None:
        job_working_directory = os.path.join(job_working_directory, outputs_directory)

    source_extra_files_paths = {}
    for output_name, dataset in out_data.items():
        if dataset.ext != "data_manager_json":
            continue
        hda = cast(HistoryDatasetAssociation, dataset)
        assert hda.dataset is not None
        output_path = os.path.join(job_working_directory, f"dataset_{hda.dataset.uuid}.dat")
        source_extra_files_paths[output_name] = dataset_path_to_extra_path(output_path)
    return source_extra_files_paths


class DataManagerTool(OutputParameterJSONTool):
    tool_type = "manage_data"
    default_tool_action = DataManagerToolAction

    def __init__(self, config_file, root, app, guid=None, data_manager_id=None, **kwds):
        self.data_manager_id = data_manager_id
        super().__init__(config_file, root, app, guid=guid, **kwds)
        if self.data_manager_id is None:
            self.data_manager_id = self.id

    def exec_after_process(self, app, inp_data, out_data, param_dict, job, final_job_state=None):
        assert self.allow_user_access(job.user), "You must be an admin to access this tool."
        if final_job_state != DETECTED_JOB_STATE.OK:
            return
        super().exec_after_process(app, inp_data, out_data, param_dict, job=job, final_job_state=final_job_state)
        # process results of tool
        # Use self.data_manager_id (from data_manager_conf.xml, set at toolbox load time) because
        # the async API reconstructs the tool from raw XML without data_manager_id, causing the
        # DataManagerJobAssociation to store the tool XML id instead of the conf id when those differ.
        data_manager_id = self.data_manager_id or job.data_manager_association.data_manager_id
        data_manager = self.app.data_managers.get_manager(data_manager_id)
        assert (
            data_manager is not None
        ), f"Invalid data manager ({data_manager_id}) requested. It may have been removed before the job completed."
        data_manager_mode = param_dict.get(DATA_MANAGER_MODE, "populate")
        if data_manager_mode == "populate":
            data_manager.process_result(out_data, _data_manager_source_extra_files_paths(app, job, out_data))
        elif data_manager_mode == "dry_run":
            pass
        elif data_manager_mode == "bundle":
            source_extra_files_paths = _data_manager_source_extra_files_paths(app, job, out_data)
            for bundle_path, dataset in data_manager.write_bundle(out_data, source_extra_files_paths).items():
                hda = cast(HistoryDatasetAssociation, dataset)
                assert hda.dataset is not None
                assert hda.dataset.object_store is not None
                hda.dataset.object_store.update_from_file(
                    hda.dataset,
                    extra_dir=hda.dataset.extra_files_path_name,
                    file_name=bundle_path,
                    alt_name=os.path.basename(bundle_path),
                    create=True,
                    preserve_symlinks=True,
                )
                # Initial metadata extraction predates the bundle index. Refresh
                # it now from the normalized index used for bundle consumption.
                for association in hda.dataset.history_associations + hda.dataset.library_associations:
                    if association.extension == "data_manager_json":
                        association.metadata.is_bundle = True
                        association.datatype.set_meta(association)

        else:
            raise Exception("Unknown data manager mode encountered type...")

    def get_default_history_by_trans(self, trans: "ProvidesHistoryContext", create=False):
        def _create_data_manager_history(user):
            history = History(name="Data Manager History (automatically created)", user=user)
            data_manager_association = model.DataManagerHistoryAssociation(user=user, history=history)
            trans.sa_session.add_all((history, data_manager_association))
            trans.sa_session.commit()
            return history

        user = trans.user
        assert user, "You must be logged in to use this tool."
        assert self.allow_user_access(user), "You must be an admin to access this tool."
        dm_history_associations = user.data_manager_histories
        if not dm_history_associations:
            # create
            if create:
                history = _create_data_manager_history(user)
            else:
                history = None
        else:
            for dm_history_association in reversed(dm_history_associations):
                history = dm_history_association.history
                if not history.deleted:
                    break
            if history.deleted:
                if create:
                    history = _create_data_manager_history(user)
                else:
                    history = None
        return history

    def allow_user_access(self, user, attempting_access=True) -> bool:
        """Check user access to this tool.

        :param user: model object representing user.
        :type user: galaxy.model.User
        :param attempting_access: is the user attempting to do something with the
                                  the tool (set false for incidental checks like toolbox
                                  listing)
        :type attempting_access:  bool

        :returns: Whether the user is allowed to access the tool.
                  Data Manager tools are only accessible to admins.
        """
        if super().allow_user_access(user) and self.app.config.is_admin_user(user):
            return True
        # If this is just an incidental check - do not log the scary message
        # about users attempting to do something problematic.
        if attempting_access:
            if user:
                user = user.id
            log.debug("User (%s) attempted to access a data manager tool (%s), but is not an admin.", user, self.id)
        return False


def _element_count(collection: model.DatasetCollection) -> int:
    if collection.element_count is not None:
        return collection.element_count
    return len(collection.elements)


class DatabaseOperationTool(Tool):
    default_tool_action = ModelOperationToolAction
    runs_post_job_actions_at_creation = True
    require_terminal_states = True
    require_dataset_ok = True
    tool_type_local = True
    require_terminal_or_paused_states = False

    @property
    def valid_input_states(self):
        if self.require_dataset_ok:
            return (model.Dataset.states.OK,)
        elif self.require_terminal_states:
            return model.Dataset.terminal_states
        elif self.require_terminal_or_paused_states:
            return model.Dataset.terminal_states or model.Dataset.states.PAUSED
        else:
            return model.Dataset.valid_input_states

    @property
    def allow_errored_inputs(self):
        return not self.require_dataset_ok

    def check_inputs_ready(self, input_datasets, input_dataset_collections, security):
        def check_dataset_state(input_key, input_dataset):
            state = input_dataset.state
            if self.require_terminal_states and state in model.Dataset.non_ready_states:
                raise ToolInputsNotReadyWithDependencies(
                    "An input dataset is pending.", dependencies=dataset_dependencies(input_dataset)
                )
            if state == model.Dataset.states.PAUSED and not self.require_terminal_or_paused_states:
                raise ToolInputsNotReadyWithDependencies(
                    f"Input '{input_key}' is paused; the file is not yet available.",
                    dependencies=dataset_dependencies(input_dataset),
                )
            if self.require_dataset_ok and state != model.Dataset.states.OK:
                raise ToolInputsNotOKException(
                    f"Tool requires inputs to be in valid state, but dataset with hid {input_dataset.hid} is in state '{state}'",
                    src="hda",
                    id=input_dataset.id,
                    input_name=input_key,
                )

        # Collection inputs are flattened into input_datasets as well, so this
        # also covers their members. The first wait becomes the step's blocker.
        for input_key, input_dataset in input_datasets.items():
            if input_dataset is not None:
                check_dataset_state(input_key, input_dataset)

        for pairs in input_dataset_collections.values():
            for input_collection, _ in pairs:
                if input_collection is None:
                    continue
                collection = input_collection.collection
                if not collection.populated_optimized:
                    raise ToolInputsNotReadyWithDependencies(
                        "An input collection is not populated.",
                        dependencies=unpopulated_collection_dependencies(collection),
                    )

    def _check_output_count(self, count: int) -> None:
        max_outputs = self.app.config.max_discovered_files
        if max_outputs is not None and count > max_outputs:
            raise exceptions.RequestParameterInvalidException(
                f"{self.name} would create {count} datasets, "
                f"more than the maximum number ({max_outputs}) of output datasets"
            )

    def _add_datasets_to_history(self, history, elements, datasets_visible=False):
        for element_object in elements:
            if getattr(element_object, "history_content_type", None) == "dataset":
                element_object.visible = datasets_visible
                history.stage_addition(element_object)

    @staticmethod
    def _read_text_file_lines(path: str, size_hint: int = 10000000) -> list[str]:
        try:
            with open(path) as fh:
                return fh.readlines(size_hint)
        except UnicodeDecodeError:
            raise exceptions.MessageException("Please provide the file as valid UTF-8.")

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        return self._outputs_dict()

    def _outputs_dict(self):
        return {}


class UnzipCollectionTool(DatabaseOperationTool):
    tool_type = "unzip_collection"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        has_collection = incoming["input"]
        if hasattr(has_collection, "element_type"):
            # It is a DCE
            collection = has_collection.element_object
        else:
            # It is an HDCA
            collection = has_collection.collection

        if collection.collection_type != "paired":
            raise exceptions.RequestParameterInvalidException(
                f"Unzip collection takes a collection of type 'paired', got '{collection.collection_type}'."
            )
        forward_o, reverse_o = collection.dataset_instances
        forward, reverse = (
            forward_o.copy(copy_tags=forward_o.tags, flush=False),
            reverse_o.copy(copy_tags=reverse_o.tags, flush=False),
        )
        self._add_datasets_to_history(history, [forward, reverse])

        out_data["forward"] = forward
        out_data["reverse"] = reverse


class ZipCollectionTool(DatabaseOperationTool):
    tool_type = "zip_collection"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        forward_o = incoming["input_forward"]
        reverse_o = incoming["input_reverse"]

        forward, reverse = (
            forward_o.copy(copy_tags=forward_o.tags, flush=False),
            reverse_o.copy(copy_tags=reverse_o.tags, flush=False),
        )
        new_elements = {}
        new_elements["forward"] = forward
        new_elements["reverse"] = reverse
        self._add_datasets_to_history(history, [forward, reverse])
        output_collections.create_collection(
            next(iter(self.outputs.values())), "output", elements=new_elements, propagate_hda_tags=False
        )


class CrossProductFlatCollectionTool(DatabaseOperationTool):
    tool_type = "cross_product_flat"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        input_a = incoming["input_a"]
        input_b = incoming["input_b"]
        join_identifier = incoming["join_identifier"]
        self._check_output_count(2 * _element_count(input_a.collection) * _element_count(input_b.collection))

        output_a = {}
        output_b = {}
        all_copied_hdas = []

        for input_a_dce in input_a.collection.elements:
            element_identifier_a = input_a_dce.element_identifier
            for input_b_dce in input_b.collection.elements:
                element_identifier_b = input_b_dce.element_identifier
                identifier = f"{element_identifier_a}{join_identifier}{element_identifier_b}"

                hda_a_copy = input_a_dce.element_object.copy(copy_tags=input_a_dce.element_object.tags, flush=False)
                hda_b_copy = input_b_dce.element_object.copy(copy_tags=input_b_dce.element_object.tags, flush=False)
                all_copied_hdas.append(hda_a_copy)
                all_copied_hdas.append(hda_b_copy)
                output_a[identifier] = hda_a_copy
                output_b[identifier] = hda_b_copy

        self._add_datasets_to_history(history, all_copied_hdas)
        output_collections.create_collection(
            self.outputs["output_a"], "output_a", elements=output_a, propagate_hda_tags=False
        )
        output_collections.create_collection(
            self.outputs["output_b"], "output_b", elements=output_b, propagate_hda_tags=False
        )


class CrossProductNestedCollectionTool(DatabaseOperationTool):
    tool_type = "cross_product_nested"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        input_a = incoming["input_a"]
        input_b = incoming["input_b"]
        self._check_output_count(2 * _element_count(input_a.collection) * _element_count(input_b.collection))

        output_a = {}
        output_b = {}
        all_copied_hdas = []

        for input_a_dce in input_a.collection.elements:
            element_identifier_a = input_a_dce.element_identifier

            iter_elements_a = {}
            iter_elements_b = {}

            for input_b_dce in input_b.collection.elements:
                element_identifier_b = input_b_dce.element_identifier

                hda_a_copy = input_a_dce.element_object.copy(copy_tags=input_a_dce.element_object.tags, flush=False)
                hda_b_copy = input_b_dce.element_object.copy(copy_tags=input_b_dce.element_object.tags, flush=False)
                all_copied_hdas.append(hda_a_copy)
                all_copied_hdas.append(hda_b_copy)
                iter_elements_a[element_identifier_b] = hda_a_copy
                iter_elements_b[element_identifier_b] = hda_b_copy

            sub_collection_a: dict[str, Any] = {}
            sub_collection_a["src"] = "new_collection"
            sub_collection_a["collection_type"] = "list"
            sub_collection_a["elements"] = iter_elements_a

            output_a[element_identifier_a] = sub_collection_a

            sub_collection_b: dict[str, Any] = {}
            sub_collection_b["src"] = "new_collection"
            sub_collection_b["collection_type"] = "list"
            sub_collection_b["elements"] = iter_elements_b

            output_b[element_identifier_a] = sub_collection_b

        self._add_datasets_to_history(history, all_copied_hdas)
        output_collections.create_collection(
            self.outputs["output_a"], "output_a", elements=output_a, propagate_hda_tags=False
        )
        output_collections.create_collection(
            self.outputs["output_b"], "output_b", elements=output_b, propagate_hda_tags=False
        )


class BuildListCollectionTool(DatabaseOperationTool):
    tool_type = "build_list"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        new_elements = {}

        for i, incoming_repeat in enumerate(incoming["datasets"]):
            if incoming_repeat["input"]:
                try:
                    id_select = incoming_repeat["id_cond"]["id_select"]
                except KeyError:
                    # Prior to tool version 1.2.0
                    id_select = "idx"
                if id_select == "idx":
                    identifier = str(i)
                elif id_select == "identifier":
                    identifier = getattr(incoming_repeat["input"], "element_identifier", incoming_repeat["input"].name)
                elif id_select == "manual":
                    identifier = incoming_repeat["id_cond"]["identifier"]
                new_elements[identifier] = incoming_repeat["input"].copy(
                    copy_tags=incoming_repeat["input"].tags, flush=False
                )

        self._add_datasets_to_history(history, new_elements.values())
        output_collections.create_collection(
            next(iter(self.outputs.values())), "output", elements=new_elements, propagate_hda_tags=False
        )


class SplitPairedAndUnpairedTool(DatabaseOperationTool):
    tool_type = "split_paired_and_unpaired"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        has_collection = incoming["input"]
        if hasattr(has_collection, "element_type"):
            # It is a DCE
            collection = has_collection.element_object
        else:
            # It is an HDCA
            collection = has_collection.collection

        collection_type = collection.collection_type
        assert collection_type in ["list", "list:paired", "list:paired_or_unpaired"]

        unpaired_dce_copies = {}
        unpaired_dce_columns = {}
        paired_dce_copies = {}
        paired_dce_columns = {}
        paired_datasets = []

        def _handle_unpaired(dce):
            element_identifier = dce.element_identifier
            element_object = dce.element_object
            # In list:paired_or_unpaired collections, unpaired elements are
            # wrapped in a 1-element sub-collection. Unwrap to get the dataset.
            if getattr(element_object, "elements", None):
                inner_element = element_object.elements[0]
                assert inner_element.element_identifier == SINGLETON_IDENTIFIER
                element_object = inner_element.element_object
            assert element_object.history_content_type == "dataset"
            copied_value = element_object.copy(copy_tags=element_object.tags, flush=False)
            unpaired_dce_copies[element_identifier] = copied_value
            unpaired_dce_columns[element_identifier] = dce.columns

        def _handle_paired(dce):
            element_identifier = dce.element_identifier
            copied_value = dce.element_object.copy(flush=False)
            # Normalize to 'paired' for list:paired output, since a
            # list:paired_or_unpaired input may contain 2-element
            # paired_or_unpaired sub-collections that are structurally
            # equivalent to paired but carry the wider collection_type.
            copied_value.collection_type = "paired"
            paired_dce_copies[element_identifier] = copied_value
            paired_datasets.append(copied_value.elements[0].element_object)
            paired_datasets.append(copied_value.elements[1].element_object)
            paired_dce_columns[element_identifier] = dce.columns

        if collection_type == "list":
            for element in collection.elements:
                _handle_unpaired(element)
        elif collection_type == "list:paired":
            for element in collection.elements:
                _handle_paired(element)
        elif collection_type == "list:paired_or_unpaired":
            for element in collection.elements:
                sub_collection = element.element_object
                if len(sub_collection.elements) == 1:
                    _handle_unpaired(element)
                else:
                    _handle_paired(element)

        self._add_datasets_to_history(history, unpaired_dce_copies.values())
        self._add_datasets_to_history(history, paired_datasets)
        output_collections.create_collection(
            self.outputs["output_unpaired"],
            "output_unpaired",
            elements=unpaired_dce_copies,
            propagate_hda_tags=False,
            rows=unpaired_dce_columns,
            column_definitions=collection.column_definitions,
        )
        output_collections.create_collection(
            self.outputs["output_paired"],
            "output_paired",
            elements=paired_dce_copies,
            propagate_hda_tags=False,
            rows=paired_dce_columns,
            column_definitions=collection.column_definitions,
        )


class ExtractDatasetCollectionTool(DatabaseOperationTool):
    tool_type = "extract_dataset"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        has_collection = incoming["input"]
        if hasattr(has_collection, "element_type"):
            # It is a DCE
            collection = has_collection.element_object
        else:
            # It is an HDCA
            collection = has_collection.collection

        collection_type = collection.collection_type
        if collection_type not in ["list", "paired", "record", "paired_or_unpaired"]:
            raise AssertionError(f"Unsupported collection type ({collection_type})")
        how = incoming["which"]["which_dataset"]
        if how == "first":
            extracted_element = collection.first_dataset_element
            if not extracted_element:
                raise exceptions.RequestParameterInvalidException("Input collection has no dataset elements.")
        elif how == "by_identifier":
            try:
                extracted_element = collection[incoming["which"]["identifier"]]
            except KeyError as e:
                raise exceptions.RequestParameterInvalidException(e.args[0])
        elif how == "by_index":
            try:
                extracted_element = collection[int(incoming["which"]["index"])]
            except KeyError as e:
                raise exceptions.RequestParameterInvalidException(e.args[0])
        else:
            raise exceptions.RequestParameterInvalidException("Invalid tool parameters.")
        extracted = extracted_element.element_object
        extracted_o = extracted.copy(
            copy_tags=extracted.tags, new_name=extracted_element.element_identifier, flush=False
        )
        self._add_datasets_to_history(history, [extracted_o], datasets_visible=True)

        out_data["output"] = extracted_o


class MergeCollectionTool(DatabaseOperationTool):
    tool_type = "merge_collection"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        input_lists = []

        for incoming_repeat in incoming["inputs"]:
            input_lists.append(incoming_repeat["input"])

        all_column_definitions = [input_list.collection.column_definitions for input_list in input_lists]
        column_definitions = (
            all_column_definitions[0]
            if all_column_definitions and all(cd == all_column_definitions[0] for cd in all_column_definitions)
            else None
        )

        dupl_actions = "keep_first"
        suffix_pattern = None
        if (advanced := incoming.get("advanced", None)) is not None:
            dupl_actions = advanced["conflict"]["duplicate_options"]

            if dupl_actions in ["suffix_conflict", "suffix_every", "suffix_conflict_rest"]:
                suffix_pattern = advanced["conflict"]["suffix_pattern"]

        new_element_structure = {}
        new_rows = {}

        # Which inputs does the identifier appear in.
        identifiers_map: dict[str, list[int]] = {}
        for input_num, input_list in enumerate(input_lists):
            for dce in input_list.collection.elements:
                element_identifier = dce.element_identifier
                if element_identifier not in identifiers_map:
                    identifiers_map[element_identifier] = []
                elif dupl_actions == "fail":
                    raise exceptions.MessageException(
                        f"Duplicate collection element identifiers found for [{element_identifier}]"
                    )
                identifiers_map[element_identifier].append(input_num)

        for copy, input_list in enumerate(input_lists):
            for dce in input_list.collection.elements:
                element = dce.element_object
                element_identifier = dce.element_identifier
                identifier_seen = element_identifier in new_element_structure
                appearances = identifiers_map[element_identifier]
                add_suffix = False
                if dupl_actions == "suffix_every":
                    add_suffix = True
                elif dupl_actions == "suffix_conflict" and len(appearances) > 1:
                    add_suffix = True
                elif dupl_actions == "suffix_conflict_rest" and len(appearances) > 1 and appearances[0] != copy:
                    add_suffix = True

                if dupl_actions == "keep_first" and identifier_seen:
                    continue

                if add_suffix and suffix_pattern:
                    suffix = suffix_pattern.replace("#", str(copy + 1))
                    effective_identifer = f"{element_identifier}{suffix}"
                else:
                    effective_identifer = element_identifier

                new_element_structure[effective_identifer] = element
                new_rows[effective_identifer] = dce.columns

        # Don't copy until we know everything is fine and we have the structure of the list ready to go.
        new_elements = {}
        for key, value in new_element_structure.items():
            if getattr(value, "history_content_type", None) == "dataset":
                copied_value = value.copy(copy_tags=value.tags, flush=False)
            else:
                copied_value = value.copy(flush=False)
            new_elements[key] = copied_value

        self._add_datasets_to_history(history, new_elements.values())
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            elements=new_elements,
            propagate_hda_tags=False,
            column_definitions=column_definitions,
            rows=new_rows if column_definitions else None,
        )


class FilterDatasetsTool(DatabaseOperationTool):
    require_terminal_states = True
    require_dataset_ok = False

    def _get_new_elements(self, history, elements_to_copy, element_identifiers_to_replace, replacement_dataset):
        new_elements = {}
        for dce in elements_to_copy:
            element_identifier = dce.element_identifier
            if element_identifier in element_identifiers_to_replace:
                new_elements[element_identifier] = replacement_dataset.copy(
                    copy_tags=dce.element_object.tags, flush=False
                )
                continue
            if getattr(dce.element_object, "history_content_type", None) == "dataset":
                copied_value = dce.element_object.copy(copy_tags=dce.element_object.tags, flush=False)
            else:
                copied_value = dce.element_object.copy(flush=False)
            new_elements[element_identifier] = copied_value
        return new_elements

    @staticmethod
    def element_is_valid(element: model.DatasetCollectionElement):
        element_object = element.element_object
        assert isinstance(element_object, model.DatasetInstance)
        return element_object.is_ok

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        collection = incoming["input"]
        replacement_dataset = incoming.get("replacement")
        if hasattr(collection, "element_object"):
            # A list
            elements = collection.element_object.elements
            collection_type = collection.element_object.collection_type
        else:
            # A list of pairs
            elements = collection.collection.elements
            collection_type = collection.collection.collection_type
        # We only process list or list of pair collections. Higher order collection will be mapped over
        assert collection_type in ("list", "list:paired", "sample_sheet", "sample_sheet:paired")

        elements_to_copy = []
        element_identifiers_to_replace = []
        for element in elements:
            if collection_type in ("list", "sample_sheet"):
                if self.element_is_valid(element):
                    elements_to_copy.append(element)
                elif replacement_dataset:
                    element_identifiers_to_replace.append(element.element_identifier)
                    elements_to_copy.append(element)
            else:
                if replacement_dataset:
                    message = f"Input collection has type {collection_type}, but replacing invalid elements with another dataset is only supported for simple list collections"
                    raise exceptions.RequestParameterInvalidException(message)
                valid = True
                for child_element in element.child_collection.elements:
                    if not self.element_is_valid(child_element):
                        valid = False
                if valid:
                    elements_to_copy.append(element)

        new_elements = self._get_new_elements(
            history=history,
            elements_to_copy=elements_to_copy,
            element_identifiers_to_replace=element_identifiers_to_replace,
            replacement_dataset=replacement_dataset,
        )
        self._add_datasets_to_history(history, new_elements.values())
        column_definitions = collection.column_definitions if isinstance(collection, model.DatasetCollection) else None
        rows = {e.element_identifier: e.columns for e in elements_to_copy} if column_definitions else None
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            elements=new_elements,
            propagate_hda_tags=False,
            rows=rows,
            column_definitions=column_definitions,
        )


class FilterFailedDatasetsTool(FilterDatasetsTool):
    tool_type = "filter_failed_datasets_collection"
    require_dataset_ok = False

    @staticmethod
    def element_is_valid(element: model.DatasetCollectionElement):
        element_object = element.element_object
        assert isinstance(element_object, model.DatasetInstance)
        return element_object.is_ok


class KeepSuccessDatasetsTool(FilterDatasetsTool):
    tool_type = "keep_success_datasets_collection"
    require_terminal_states = False
    require_dataset_ok = False
    require_terminal_or_paused_states = True

    @staticmethod
    def element_is_valid(element: model.DatasetCollectionElement):
        element_object = element.element_object
        assert isinstance(element_object, model.DatasetInstance)
        if element_object.is_pending:
            raise ToolInputsNotReadyWithDependencies(
                "An input dataset is pending.", dependencies=dataset_dependencies(element_object)
            )
        return element_object.is_ok


class FilterEmptyDatasetsTool(FilterDatasetsTool):
    tool_type = "filter_empty_datasets_collection"
    require_dataset_ok = True

    @staticmethod
    def element_is_valid(element: model.DatasetCollectionElement):
        element_object = element.element_object
        assert isinstance(element_object, model.DatasetInstance)
        if element_object.has_data():
            # We have data, but it might just be a compressed archive of nothing
            file_name = element_object.get_file_name()
            _, fh = get_fileobj_raw(file_name, mode="rb")
            if len(fh.read(1)):
                return True
        return False


class FilterNullTool(FilterDatasetsTool):
    tool_type = "filter_null"
    require_dataset_ok = True

    @staticmethod
    def element_is_valid(element: model.DatasetCollectionElement):
        element_object = element.element_object
        assert isinstance(element_object, model.DatasetInstance)
        return not element_object.is_null_expression()


class FlattenTool(DatabaseOperationTool):
    tool_type = "flatten_collection"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        join_identifier = incoming["join_identifier"]
        new_elements = {}
        new_rows = {}
        copied_datasets = []

        def add_elements(collection, prefix="", columns=None):
            for dce in collection.elements:
                columns = columns or dce.columns
                dce_object = dce.element_object
                dce_identifier = dce.element_identifier
                identifier = f"{prefix}{join_identifier}{dce_identifier}" if prefix else dce_identifier
                if dce.is_collection:
                    add_elements(dce_object, prefix=identifier, columns=columns)
                else:
                    copied_dataset = dce_object.copy(copy_tags=dce_object.tags, flush=False)
                    new_elements[identifier] = copied_dataset
                    new_rows[identifier] = dce.columns
                    copied_datasets.append(copied_dataset)

        add_elements(hdca.collection)
        self._add_datasets_to_history(history, copied_datasets)
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            elements=new_elements,
            propagate_hda_tags=False,
            column_definitions=hdca.collection.column_definitions,
            rows=new_rows,
        )


class NestTool(DatabaseOperationTool):
    tool_type = "nest_collection"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        new_elements = {}
        copied_datasets = []

        for dce in hdca.collection.elements:
            element_identifier = dce.element_identifier

            if getattr(dce.element_object, "history_content_type", None) == "dataset":
                copied_dataset = dce.element_object.copy(copy_tags=dce.element_object.tags, flush=False)
            else:
                copied_dataset = dce.element_object.copy(flush=False)
            copied_datasets.append(copied_dataset)

            sub_collection: dict[str, Any] = {}
            sub_collection["src"] = "new_collection"
            sub_collection["collection_type"] = "list"
            sub_collection["elements"] = {element_identifier: copied_dataset}

            new_elements[element_identifier] = sub_collection

        self._add_datasets_to_history(history, copied_datasets)
        output_collections.create_collection(
            self.outputs["output"], "output", elements=new_elements, propagate_hda_tags=False
        )


class SortTool(DatabaseOperationTool):
    tool_type = "sort_collection"
    require_terminal_states = True
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        sorttype = incoming["sort_type"]["sort_type"]
        new_elements = {}
        new_rows = {}
        elements = hdca.collection.elements
        presort_elements = None
        if sorttype == "alpha":
            presort_elements = [(dce.element_identifier, dce) for dce in elements]
        elif sorttype == "numeric":
            presort_elements = [(int(re.sub("[^0-9]", "", dce.element_identifier)), dce) for dce in elements]
        elif sorttype == "file":
            hda = incoming["sort_type"]["sort_file"]
            data_lines = hda.metadata.get("data_lines", 0)
            if data_lines == len(elements):
                old_elements_dict = {}
                for element in elements:
                    old_elements_dict[element.element_identifier] = element
                sort_lines = self._read_text_file_lines(hda.get_file_name())
                try:
                    sorted_elements = [old_elements_dict[line.strip()] for line in sort_lines]
                except KeyError:
                    message = "List of element identifiers does not match element identifiers in collection"
                    if isinstance(hdca, model.HistoryDatasetCollectionAssociation):
                        # Collection adapters have no hid and name
                        message = f"{message} '{hdca.hid}: {hdca.name}'"
                    raise exceptions.MessageException(message)
            else:
                message = f"Number of lines must match number of list elements ({len(elements)}), but file has {data_lines} lines"
                raise exceptions.MessageException(message)
        else:
            raise exceptions.MessageException(f"Unknown sort_type '{sorttype}'")

        if presort_elements is not None:
            sorted_elements = [x[1] for x in sorted(presort_elements, key=lambda x: x[0])]

        for dce in sorted_elements:
            dce_object = dce.element_object
            if getattr(dce_object, "history_content_type", None) == "dataset":
                copied_dataset = dce_object.copy(copy_tags=dce_object.tags, flush=False)
            else:
                copied_dataset = dce_object.copy(flush=False)
            new_elements[dce.element_identifier] = copied_dataset
            new_rows[dce.element_identifier] = dce.columns

        self._add_datasets_to_history(history, new_elements.values())
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            elements=new_elements,
            propagate_hda_tags=False,
            rows=new_rows,
            column_definitions=hdca.collection.column_definitions,
        )


class HarmonizeTool(DatabaseOperationTool):
    tool_type = "harmonize_list"
    require_terminal_states = False
    require_dataset_ok = False

    def check_inputs_ready(self, input_datasets, input_dataset_collections, security):
        # input2 is optional — drop it from the collection check when not provided
        filtered_collections = {
            key: pairs
            for key, pairs in input_dataset_collections.items()
            if key != "input2" or any(hdca is not None for hdca, _ in pairs)
        }
        super().check_inputs_ready(input_datasets, filtered_collections, security)

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca1 = incoming["input1"]
        hdca2 = incoming.get("input2")
        elements1 = hdca1.collection.elements

        if hdca2 is None:
            self._produce_outputs_with_optional_nulls(trans, output_collections, hdca1, elements1, history)
            return

        elements2 = hdca2.collection.elements
        # Put elements in dictionary with identifiers:
        old_elements1_dict = {}
        for element in elements1:
            old_elements1_dict[element.element_identifier] = element
        old_elements2_dict = {}
        for element in elements2:
            old_elements2_dict[element.element_identifier] = element
        # Get the list of final identifiers
        final_sorted_identifiers = [
            element.element_identifier for element in elements1 if element.element_identifier in old_elements2_dict
        ]
        if len(final_sorted_identifiers) == 0:
            # Create empty collections:
            output_collections.create_collection(
                self.outputs["output1"], "output1", elements={}, propagate_hda_tags=False
            )
            output_collections.create_collection(
                self.outputs["output2"], "output2", elements={}, propagate_hda_tags=False
            )
            return

        def output_with_selected_identifiers(old_elements_dict, output_label):
            # Create a new dictionary with the elements in the good order
            new_elements = {}
            new_rows = {}
            for identifier in final_sorted_identifiers:
                dce_object = old_elements_dict[identifier].element_object
                if getattr(dce_object, "history_content_type", None) == "dataset":
                    copied_dataset = dce_object.copy(copy_tags=dce_object.tags, flush=False)
                else:
                    copied_dataset = dce_object.copy(flush=False)
                new_elements[identifier] = copied_dataset
                new_rows[identifier] = old_elements_dict[identifier].columns
            # Add datasets:
            self._add_datasets_to_history(history, new_elements.values())
            # Create collections:
            output_collections.create_collection(
                self.outputs[output_label],
                output_label,
                elements=new_elements,
                propagate_hda_tags=False,
                rows=new_rows,
                column_definitions=hdca1.collection.column_definitions,
            )

        # Create outputs:
        output_with_selected_identifiers(old_elements1_dict, "output1")
        output_with_selected_identifiers(old_elements2_dict, "output2")

    def _produce_outputs_with_optional_nulls(
        self, trans: "ProvidesUserContext", output_collections, hdca1, elements1, history
    ):
        """When input2 is not provided, output1 is a copy of input1 and output2
        mirrors input1's structure but with expression.json null datasets."""
        object_store_populator = ObjectStorePopulator(trans.app, trans.user)
        collection_type = hdca1.collection.collection_type

        # Build output1 as a copy of input1
        new_elements1 = {}
        new_rows1 = {}
        for element in elements1:
            dce_object = element.element_object
            identifier = element.element_identifier
            if element.is_collection:
                copied_dataset = dce_object.copy(flush=False)
            else:
                copied_dataset = dce_object.copy(copy_tags=dce_object.tags, flush=False)
            new_elements1[identifier] = copied_dataset
            new_rows1[identifier] = element.columns
        self._add_datasets_to_history(history, new_elements1.values())
        output_collections.create_collection(
            self.outputs["output1"],
            "output1",
            elements=new_elements1,
            propagate_hda_tags=False,
            rows=new_rows1,
            column_definitions=hdca1.collection.column_definitions,
        )

        # Build output2 mirroring input1's structure with null expression.json datasets
        null_hda = self._create_null_dataset(trans, history, object_store_populator)
        new_elements2 = {}
        for element in elements1:
            identifier = element.element_identifier
            dce_object = element.element_object
            if element.is_collection:
                # Sub-collection (e.g. paired) — create matching structure with null datasets
                new_elements2[identifier] = self._create_null_subcollection(dce_object, null_hda)
            else:
                new_elements2[identifier] = null_hda
        self._add_datasets_to_history(history, [null_hda])
        output_collections.create_collection(
            self.outputs["output2"],
            "output2",
            collection_type=collection_type,
            elements=new_elements2,
            propagate_hda_tags=False,
        )

    def _create_null_dataset(self, trans: "ProvidesUserContext", history, object_store_populator):
        """Create a new HDA with expression.json null content (skipped marker)."""
        null_hda = HistoryDatasetAssociation(
            extension="expression.json",
            create_dataset=True,
            sa_session=trans.sa_session,
            history=history,
        )
        null_hda.set_skipped(object_store_populator, replace_dataset=False)
        return null_hda

    def _create_null_subcollection(self, source_collection, null_hda):
        """Recursively create a sub-collection structure mirroring source_collection but with null datasets."""
        sub_elements = {}
        for dce in source_collection.elements:
            if dce.is_collection:
                sub_elements[dce.element_identifier] = self._create_null_subcollection(dce.element_object, null_hda)
            else:
                sub_elements[dce.element_identifier] = null_hda
        return {"src": "new_collection", "collection_type": source_collection.collection_type, "elements": sub_elements}


class RelabelFromFileTool(DatabaseOperationTool):
    tool_type = "relabel_from_file"

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        how_type = incoming["how"]["how_select"]
        new_labels_dataset_assoc = incoming["how"]["labels"]
        strict = string_as_bool(incoming["how"]["strict"])
        new_elements = {}
        new_rows = {}

        def add_copied_value_to_new_elements(new_label, dce_object, columns):
            new_label = new_label.strip()
            if not re.match(r"^[\w\- \.,]+$", new_label):
                raise exceptions.MessageException(f"Invalid new collection identifier [{new_label}]")
            if new_label in new_elements:
                raise exceptions.MessageException(
                    f"New identifier [{new_label}] appears twice in resulting collection, these values must be unique."
                )
            if getattr(dce_object, "history_content_type", None) == "dataset":
                copied_value = dce_object.copy(copy_tags=dce_object.tags, flush=False)
            else:
                copied_value = dce_object.copy(flush=False)
            new_elements[new_label] = copied_value
            new_rows[new_label] = columns

        new_labels_path = new_labels_dataset_assoc.get_file_name()
        new_labels = self._read_text_file_lines(new_labels_path)
        if strict and len(hdca.collection.elements) != len(new_labels):
            raise exceptions.MessageException("Relabel mapping file contains incorrect number of identifiers")
        if how_type in ["tabular", "tabular_extended"]:
            # We have a tabular file, where one column lists existing element identifiers,
            # another one the corresponding new element identifiers.
            # In tabular_extended mode the two columns ("from" and "to") are user-specified,
            # while in simple tabular mode they default to the first and second column and
            # these must be the only two columns in the input.
            from_index = int(incoming["how"].get("from", 1)) - 1
            to_index = int(incoming["how"].get("to", 2)) - 1
            if from_index < 0 or to_index < 0:
                raise exceptions.MessageException(
                    "Column < 1 specified for relabel mapping file. Column count starts at 1."
                )
            new_labels_dict = {}
            try:
                for i, line in enumerate(new_labels, 1):
                    cols = line.strip().split("\t")
                    if how_type == "tabular" and len(cols) != 2:
                        raise exceptions.MessageException(
                            f"Relabel mapping file contains {len(cols)} columns on line {i}, but 2 are required"
                        )
                    new_labels_dict[cols[from_index]] = cols[to_index]
            except IndexError:
                raise exceptions.MessageException(
                    f"Specified column number > number of columns [{len(cols)}] on line {i} of relabel mapping file."
                )
            for dce in hdca.collection.elements:
                dce_object = dce.element_object
                element_identifier = dce.element_identifier
                default = None if strict else element_identifier
                new_label = new_labels_dict.get(element_identifier, default)
                if not new_label:
                    raise exceptions.MessageException(f"Failed to find original identifier [{element_identifier}]")
                add_copied_value_to_new_elements(new_label, dce_object, dce.columns)
        else:
            # If new_labels_dataset_assoc is not a two-column tabular dataset we label with the current line of the dataset
            if hdca.collection.element_count > len(new_labels):
                raise exceptions.MessageException(
                    "Relabel mapping file contains less lines than there are collection elements to relabel."
                )
            for i, dce in enumerate(hdca.collection.elements):
                dce_object = dce.element_object
                add_copied_value_to_new_elements(new_labels[i], dce_object, dce.columns)
        self._add_datasets_to_history(history, new_elements.values())
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            elements=new_elements,
            propagate_hda_tags=False,
            rows=new_rows,
            column_definitions=hdca.collection.column_definitions,
        )


class ApplyRulesTool(DatabaseOperationTool):
    tool_type = "apply_rules"

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        rule_set = RuleSet(incoming["rules"])
        copied_datasets = []

        def copy_dataset(dataset, tags):
            copied_dataset = dataset.copy(copy_tags=dataset.tags, flush=False)
            copied_dataset.history_id = history.id
            copied_dataset.history = history
            if tags is not None:
                trans.tag_handler.set_tags_from_list(
                    trans.get_user(),
                    copied_dataset,
                    tags,
                    flush=False,
                )
            copied_datasets.append(copied_dataset)
            return copied_dataset

        new_elements = self.app.dataset_collection_manager.apply_rules(
            hdca, rule_set, copy_dataset, check_row_count=self._check_output_count
        )
        self._add_datasets_to_history(history, copied_datasets)
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            collection_type=rule_set.collection_type,
            elements=new_elements,
            propagate_hda_tags=False,
        )


class TagFromFileTool(DatabaseOperationTool):
    tool_type = "tag_from_file"
    # We don't currently discriminate which input has to be in which state
    # so we do need all inputs to be "ok", when in fact only the file input
    # needs to be ok.
    # require_terminal_states = True
    # require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        how = incoming["how"]
        new_tags_dataset_assoc = incoming["tags"]
        new_elements = {}
        new_rows = {}
        new_datasets = []

        def add_copied_value_to_new_elements(new_tags_dict, dce):
            tag_handler = trans.tag_handler
            new_rows[dce.element_identifier] = dce.columns
            if getattr(dce.element_object, "history_content_type", None) == "dataset":
                copied_value = dce.element_object.copy(copy_tags=dce.element_object.tags, flush=False)
                # copy should never be visible, since part of a collection
                copied_value.visble = False
                new_datasets.append(copied_value)
                new_tags = new_tags_dict.get(dce.element_identifier)
                if new_tags:
                    if how in ("add", "remove") and dce.element_object.tags:
                        # We need get the original tags and update them with the new tags
                        old_tags = {tag for tag in tag_handler.get_tags_str(dce.element_object.tags).split(",") if tag}
                        if how == "add":
                            old_tags.update(set(new_tags))
                        elif how == "remove":
                            old_tags = old_tags - set(new_tags)
                        new_tags = old_tags
                    tag_handler.add_tags_from_list(
                        user=history.user,
                        item=copied_value,
                        new_tags_list=new_tags,
                        flush=False,
                    )
            else:
                # We have a collection, and we copy the elements so that we don't manipulate the original tags
                copied_value = dce.element_object.copy(element_destination=history, flush=False)
                for new_element, old_element in zip(copied_value.dataset_elements, dce.element_object.dataset_elements):
                    # TODO: This should be eliminated, but collections created by the collection builder
                    # don't set `visible` to `False` if you don't hide the original elements.
                    new_element.element_object.visible = False
                    new_tags = new_tags_dict.get(new_element.element_identifier)
                    if how in ("add", "remove"):
                        old_tags = {
                            tag for tag in tag_handler.get_tags_str(old_element.element_object.tags).split(",") if tag
                        }
                        if new_tags:
                            if how == "add":
                                old_tags.update(set(new_tags))
                            elif how == "remove":
                                old_tags = old_tags - set(new_tags)
                        new_tags = old_tags
                    tag_handler.add_tags_from_list(
                        user=history.user, item=new_element.element_object, new_tags_list=new_tags, flush=False
                    )
            new_elements[dce.element_identifier] = copied_value

        new_tags_path = new_tags_dataset_assoc.get_file_name()
        new_tags = self._read_text_file_lines(new_tags_path)
        # We have a tabular file, where the first column is an existing element identifier,
        # and the remaining columns represent new tags.
        source_new_tags = (line.strip().split("\t") for line in new_tags)
        new_tags_dict = {item[0]: item[1:] for item in source_new_tags}
        for dce in hdca.collection.elements:
            add_copied_value_to_new_elements(new_tags_dict, dce)
        self._add_datasets_to_history(history, new_datasets)
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            elements=new_elements,
            propagate_hda_tags=False,
            rows=new_rows,
            column_definitions=hdca.collection.column_definitions,
        )


class FilterFromFileTool(DatabaseOperationTool):
    tool_type = "filter_from_file"

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hdca = incoming["input"]
        how_filter = incoming["how"]["how_filter"]
        filter_dataset_assoc = incoming["how"]["filter_source"]
        filtered_elements = {}
        filtered_rows = {}
        discarded_elements = {}
        discarded_rows = {}

        filtered_path = filter_dataset_assoc.get_file_name()
        filtered_identifiers = [i.strip() for i in self._read_text_file_lines(filtered_path)]

        # If filtered_dataset_assoc is not a two-column tabular dataset we label with the current line of the dataset
        for dce in hdca.collection.elements:
            dce_object = dce.element_object
            element_identifier = dce.element_identifier
            in_filter_file = element_identifier in filtered_identifiers
            passes_filter = in_filter_file if how_filter == "remove_if_absent" else not in_filter_file

            if getattr(dce_object, "history_content_type", None) == "dataset":
                copied_value = dce_object.copy(copy_tags=dce_object.tags, flush=False)
            else:
                copied_value = dce_object.copy(flush=False)

            if passes_filter:
                filtered_elements[element_identifier] = copied_value
                filtered_rows[element_identifier] = dce.columns
            else:
                discarded_elements[element_identifier] = copied_value
                discarded_rows[element_identifier] = dce.columns

        self._add_datasets_to_history(history, filtered_elements.values())
        output_collections.create_collection(
            self.outputs["output_filtered"],
            "output_filtered",
            elements=filtered_elements,
            propagate_hda_tags=False,
            rows=filtered_rows,
            column_definitions=hdca.collection.column_definitions,
        )
        self._add_datasets_to_history(history, discarded_elements.values())
        output_collections.create_collection(
            self.outputs["output_discarded"],
            "output_discarded",
            elements=discarded_elements,
            propagate_hda_tags=False,
            rows=discarded_rows,
            column_definitions=hdca.collection.column_definitions,
        )


class DuplicateFileToCollectionTool(DatabaseOperationTool):
    tool_type = "duplicate_file_to_collection"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        hda = incoming["input"]
        number = int(incoming["number"])
        self._check_output_count(number)
        element_identifier = incoming["element_identifier"]
        elements = {
            f"{element_identifier} {n}": hda.copy(copy_tags=hda.tags, flush=False) for n in range(1, number + 1)
        }

        self._add_datasets_to_history(history, elements.values())
        output_collections.create_collection(
            next(iter(self.outputs.values())), "output", elements=elements, propagate_hda_tags=False
        )


class ConvertSampleSheetTool(DatabaseOperationTool):
    """Convert a sample sheet collection back to its corresponding non-sample-sheet type.

    This tool strips the sample sheet metadata (column_definitions and row columns)
    and converts the collection type from sample_sheet variants to list variants.
    """

    tool_type = "convert_sample_sheet"
    require_terminal_states = False
    require_dataset_ok = False

    def produce_outputs(self, trans: "ProvidesUserContext", out_data, output_collections, incoming, history, **kwds):
        has_collection = incoming["input"]
        if hasattr(has_collection, "element_type"):
            # It is a DCE
            collection = has_collection.element_object
        else:
            # It is an HDCA
            collection = has_collection.collection

        input_collection_type = collection.collection_type
        output_collection_type = _sample_sheet_to_list_collection_type(input_collection_type)

        new_elements: dict[str, Any] = {}
        copied_datasets = []

        def copy_elements(source_collection, target_dict):
            for dce in source_collection.elements:
                element_identifier = dce.element_identifier
                dce_object = dce.element_object
                if dce.is_collection:
                    # Handle nested collections (e.g., paired within sample_sheet:paired)
                    sub_collection: dict[str, Any] = {}
                    sub_collection["src"] = "new_collection"
                    sub_collection["collection_type"] = dce_object.collection_type
                    sub_elements = {}
                    for sub_dce in dce_object.elements:
                        sub_element_identifier = sub_dce.element_identifier
                        sub_dce_object = sub_dce.element_object
                        copied_dataset = sub_dce_object.copy(copy_tags=sub_dce_object.tags, flush=False)
                        sub_elements[sub_element_identifier] = copied_dataset
                        copied_datasets.append(copied_dataset)
                    sub_collection["elements"] = sub_elements
                    target_dict[element_identifier] = sub_collection
                else:
                    copied_dataset = dce_object.copy(copy_tags=dce_object.tags, flush=False)
                    target_dict[element_identifier] = copied_dataset
                    copied_datasets.append(copied_dataset)

        copy_elements(collection, new_elements)
        self._add_datasets_to_history(history, copied_datasets)
        output_collections.create_collection(
            next(iter(self.outputs.values())),
            "output",
            collection_type=output_collection_type,
            elements=new_elements,
            propagate_hda_tags=False,
        )


# Populate tool_type to ToolClass mappings
TOOL_CLASSES: list[type[Tool]] = [
    Tool,
    SetMetadataTool,
    OutputParameterJSONTool,
    ExpressionTool,
    InteractiveTool,
    DataManagerTool,
    DataSourceTool,
    AsyncDataSourceTool,
    UnzipCollectionTool,
    ZipCollectionTool,
    MergeCollectionTool,
    RelabelFromFileTool,
    FilterFromFileTool,
    DuplicateFileToCollectionTool,
    BuildListCollectionTool,
    ExtractDatasetCollectionTool,
    DataDestinationTool,
    ConvertSampleSheetTool,
]
tool_types = {tool_class.tool_type: tool_class for tool_class in TOOL_CLASSES}

# ---- Utility classes to be factored out -----------------------------------


def _rerun_remap_job_id(trans: "ProvidesAppContext", incoming, tool_id: str | None) -> int | None:
    rerun_remap_job_id = None
    if "rerun_remap_job_id" in incoming:
        try:
            rerun_remap_job_id = trans.app.security.decode_id(incoming["rerun_remap_job_id"])
        except Exception as exception:
            log.error(str(exception))
            raise exceptions.MessageException(
                "Failure executing tool with id '%s' (attempting to rerun invalid job).", tool_id
            )
    return rerun_remap_job_id


class SetParamAction:
    """Set parameter action."""

    def __init__(self, name, output_name):
        self.name = name
        self.output_name = output_name

    @staticmethod
    def parse(elt):
        """Parse action from element."""
        return SetParamAction(elt.get("name"), elt.get("output_name"))


class BadValue:
    def __init__(self, value):
        self.value = value


class InterruptedUpload(Exception):
    pass
