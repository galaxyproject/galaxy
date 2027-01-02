import json
from datetime import datetime
from enum import StrEnum
from typing import (
    Annotated,
    Any,
    Literal,
)

from pydantic import (
    AfterValidator,
    Field,
    field_validator,
    model_validator,
    UUID4,
)

from galaxy.schema.fields import (
    DecodedDatabaseIdField,
    EncodedDatabaseIdField,
)
from galaxy.schema.schema import (
    AnnotationField,
    BasedOnWork,
    CreatorOrganization,
    HistoryContentType,
    InputDataCollectionStep,
    InputDataStep,
    InputParameterStep,
    Model,
    PauseStep,
    Person,
    StoredWorkflowSummary,
    SubworkflowStep,
    ToolStep,
    WorkflowInput,
)
from galaxy.schema.states import DatasetState

TargetHistoryIdField = Field(
    None,
    title="History ID",
    # description="The history to import the workflow into.",
    description="The encoded history id into which to import.",
)
INPUTS_BY_DESCRIPTION = (
    "How the 'inputs' field maps its inputs (datasets/collections/step parameters) to workflows steps."
)
STEP_PARAMETERS_NORMALIZED_TITLE = "Legacy Step Parameters Normalized"
STEP_PARAMETERS_NORMALIZED_DESCRIPTION = "Indicates if legacy parameters are already normalized to be indexed by the order_index and are specified as a dictionary per step. Legacy-style parameters could previously be specified as one parameter per step or by tool ID."
STEP_PARAMETERS_TITLE = "Legacy Step Parameters"
STEP_PARAMETERS_DESCRIPTION = "Parameters specified per-step for the workflow invocation, this is legacy and you should generally use inputs and only specify the formal parameters of a workflow instead. For a workflow parameter input step, the legacy format is {'<step_index>': {'input': <value>}}."
ReplacementParametersField = Field(
    None,
    title="Replacement Parameters",
    description="Class of parameters mostly used for string replacement in PJAs. In best practice workflows, these should be replaced with input parameters",
)
UseCachedJobField = Field(
    False,
    title="Use cached job",
    description="Indicated whether to use a cached job for workflow invocation.",
)
PreferredObjectStoreIdField = Field(
    default=None,
    title="Preferred Object Store ID",
    description="The ID of the object store that should be used to store all datasets (can instead specify object store IDs for intermediate and outputs datasts separately) -  - Galaxy's job configuration may override this in some cases but this workflow preference will override tool and user preferences",
)
PreferredIntermediateObjectStoreIdField = Field(
    None,
    title="Preferred Intermediate Object Store ID",
    description="The ID of the object store that should be used to store the intermediate datasets of this workflow -  - Galaxy's job configuration may override this in some cases but this workflow preference will override tool and user preferences",
)
PreferredOutputsObjectStoreIdField = Field(
    None,
    title="Preferred Outputs Object Store ID",
    description="The ID of the object store that should be used to store the marked output datasets of this workflow - Galaxy's job configuration may override this in some cases but this workflow preference will override tool and user preferences.",
)
ResourceParametersField = Field(
    None,
    title="Resource Parameters",
    description="If a workflow_resource_params_file file is defined and the target workflow is configured to consumer resource parameters, they can be specified with this parameter. See https://github.com/galaxyproject/galaxy/pull/4830 for more information.",
)

VALID_INPUTS_BY_ITEMS = ["step_id", "step_index", "step_uuid", "name"]


def validateInputsBy(inputsBy: str | None) -> str | None:
    if inputsBy is not None:
        if not isinstance(inputsBy, str):
            raise ValueError(f"Invalid type for inputsBy {inputsBy}")
        inputsByArray: list[str] = inputsBy.split("|")
        for inputsByItem in inputsByArray:
            if inputsByItem not in VALID_INPUTS_BY_ITEMS:
                raise ValueError(f"Invalid inputsBy delineation {inputsByItem}")
    return inputsBy


InputsByValidator = AfterValidator(validateInputsBy)


class GetTargetHistoryPayload(Model):
    # TODO - Are the descriptions correct?
    history: str | None = Field(
        None,
        title="History",
        # description="The encoded history id - passed exactly like this 'hist_id=...' -  to import the workflow into. Or the name of the new history to import the workflow into.",
        description="The encoded history id - passed exactly like this 'hist_id=...' -  into which to import. Or the name of the new history into which to import.",
    )
    history_id: str | None = TargetHistoryIdField
    new_history_name: str | None = Field(
        None,
        title="New History Name",
        # description="The name of the new history to import the workflow into.",
        description="The name of the new history into which to import.",
    )


class InvokeWorkflowPayload(GetTargetHistoryPayload):
    rerun_of_invocation_id: DecodedDatabaseIdField | None = Field(
        None,
        title="Rerun of invocation ID",
        description=(
            "The encoded ID of the invocation this run was derived from, recorded on the new invocation as lineage. "
            "It doesn't change how the workflow runs. Galaxy's run forms set it when a user submits from an "
            "invocation's Rerun button; API clients may set it when deriving a run from an earlier one, such as in "
            "a parameter sweep. The source must be accessible to the caller and an invocation of the same stored "
            "workflow (any version)."
        ),
    )
    # TODO - Are the descriptions correct?
    version: int | None = Field(
        None,
        title="Version",
        description="The version of the workflow to invoke.",
    )
    instance: bool | None = Field(
        False,
        title="Is instance",
        description="True when fetching by Workflow ID, False when fetching by StoredWorkflow ID",
    )
    scheduler: str | None = Field(
        None,
        title="Scheduler",
        description="Scheduler to use for workflow invocation.",
    )
    batch: bool | None = Field(
        False,
        title="Batch",
        description="Indicates if the workflow is invoked as a batch.",
    )
    require_exact_tool_versions: bool | None = Field(
        True,
        title="Require Exact Tool Versions",
        description="If true, exact tool versions are required for workflow invocation.",
        # description="TODO",
    )
    allow_tool_state_corrections: bool | None = Field(
        False,
        title="Allow tool state corrections",
        description="Indicates if tool state corrections are allowed for workflow invocation.",
    )
    landing_uuid: UUID4 | None = Field(
        None,
        title="Landing UUID",
        description="The UUID of the workflow landing request associated with this invocation.",
    )
    use_cached_job: bool | None = UseCachedJobField
    parameters_normalized: bool | None = Field(
        False,
        title=STEP_PARAMETERS_NORMALIZED_TITLE,
        description=STEP_PARAMETERS_NORMALIZED_DESCRIPTION,
    )
    on_complete: list[dict[str, Any]] | None = Field(
        None,
        title="On Complete Actions",
        description=(
            "List of actions to execute when the workflow invocation completes, fails or is cancelled, "
            "once the jobs it created have finished. "
            "Each action is an object with the action name as key and configuration as value. "
            "Available actions: 'send_notification' (notify user, no config required), "
            "'export_to_file_source' (export results, requires target_uri). "
            "Example: [{'send_notification': {}}, {'export_to_file_source': {"
            "'target_uri': 'gxfiles://my_storage/exports/', 'format': 'rocrate.zip'}}]"
        ),
    )

    @field_validator(
        "parameters",
        "inputs",
        "ds_map",
        "resource_params",
        "replacement_params",
        mode="before",
        check_fields=False,
    )
    @classmethod
    def inputs_string_to_json(cls, v):
        if isinstance(v, str):
            return json.loads(v)
        return v

    parameters: dict[str, dict[str, Any]] | None = Field(
        {},
        title=STEP_PARAMETERS_TITLE,
        description=STEP_PARAMETERS_DESCRIPTION,
    )
    inputs: dict[str, Any] | None = Field(
        None,
        title="Inputs",
        description=(
            "Specify values for formal inputs to the workflow. Dataset and collection inputs use objects with 'src' "
            "and 'id' fields. Parameter inputs use the values directly, without a 'parameter_value' wrapper, "
            'for example {"integer_input": 100, "float_input": 0.1, "boolean_input": false, "text_input": "example"}. '
            "Input keys are interpreted according to 'inputs_by'."
        ),
    )
    ds_map: dict[str, dict[str, Any]] | None = Field(
        {},
        title="Legacy Dataset Map",
        description="An older alternative to specifying inputs using database IDs, do not use this and use inputs instead",
        deprecated=True,
    )
    resource_params: dict[str, Any] | None = ResourceParametersField
    replacement_params: dict[str, Any] | None = ReplacementParametersField
    no_add_to_history: bool | None = Field(
        False,
        title="No Add to History",
        description="If true, workflow inputs from other histories or libraries are not copied into the target history.",
    )
    legacy: bool | None = Field(
        False,
        title="Legacy",
        description="Indicating if to use legacy workflow invocation.",
    )
    inputs_by: Annotated[str | None, InputsByValidator] = Field(
        None,
        title="Inputs By",
        # lib/galaxy/workflow/run_request.py - see line 60
        description=INPUTS_BY_DESCRIPTION,
    )
    effective_outputs: Any | None = Field(
        None,
        title="Effective Outputs",
        # lib/galaxy/workflow/run_request.py - see line 455
        description="TODO",
    )
    preferred_object_store_id: str | None = PreferredObjectStoreIdField
    preferred_intermediate_object_store_id: str | None = PreferredIntermediateObjectStoreIdField
    preferred_outputs_object_store_id: str | None = PreferredOutputsObjectStoreIdField


class StoredWorkflowDetailed(StoredWorkflowSummary):
    annotation: str | None = AnnotationField  # Inconsistency? See comment on StoredWorkflowSummary.annotations
    license: str | None = Field(
        None, title="License", description="SPDX Identifier of the license associated with this workflow."
    )
    version: int = Field(
        ..., title="Version", description="The version of the workflow represented by an incremental number."
    )
    inputs: dict[int, WorkflowInput] = Field(
        {}, title="Inputs", description="A dictionary containing information about all the inputs of the workflow."
    )
    creator: list[Person | CreatorOrganization] | None = Field(
        None,
        title="Creator",
        description=("Additional information about the creator (or multiple creators) of this workflow."),
    )
    creator_deleted: bool = Field(
        ...,
        title="Creator deleted",
        description="Whether the creator of this Workflow has been deleted.",
    )
    doi: list[str] | None = Field(
        None, title="DOI", description="A list of Digital Object Identifiers associated with this workflow."
    )
    is_based_on: list[BasedOnWork] | None = Field(
        None,
        title="Is Based On",
        description="Upstream works (e.g. a pipeline in another workflow language) this workflow was derived from.",
    )
    steps: dict[
        int,
        Annotated[
            InputDataStep | InputDataCollectionStep | InputParameterStep | PauseStep | ToolStep | SubworkflowStep,
            Field(discriminator="type"),
        ],
    ] = Field(
        {},
        title="Steps",
        description="A dictionary with information about all the steps of the workflow.",
    )
    importable: bool | None = Field(
        ...,
        title="Importable",
        description="Indicates if the workflow is importable by the current user.",
    )
    email_hash: str | None = Field(
        ...,
        title="Email Hash",
        description="The hash of the email of the creator of this workflow",
    )
    readme: str | None = Field(
        ...,
        title="Readme",
        description="The detailed markdown readme of the workflow.",
    )
    help: str | None = Field(
        ...,
        title="Help",
        description="The detailed help text for how to use the workflow and debug problems with it.",
    )
    slug: str | None = Field(
        ...,
        title="Slug",
        description="The slug of the workflow.",
    )
    source_metadata: dict[str, Any] | None = Field(
        ...,
        title="Source Metadata",
        description="The source metadata of the workflow.",
    )


class WorkflowExtractionOutput(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Encoded ID of the history content item.",
    )
    hid: int = Field(
        ...,
        title="HID",
        description="The history item ID (position in history).",
    )
    name: str = Field(
        ...,
        title="Name",
        description="The name of the dataset or collection.",
    )
    state: DatasetState = Field(
        ...,
        title="State",
        description="The state of the dataset or collection.",
    )
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether this item has been deleted.",
    )
    history_content_type: HistoryContentType = Field(
        ...,
        title="History Content Type",
        description="Whether this is a dataset or dataset_collection.",
    )
    output_name: str | None = Field(
        None,
        title="Output Name",
        description="Workflow/tool output port name for this concrete output, when known.",
    )
    suggested_name: str | None = Field(
        None,
        title="Suggested Name",
        description="Suggested workflow output label for this concrete output.",
    )
    suggested_name_source: Literal["renamed", "rendered_label", "bare_label", "port_name"] | None = Field(
        None,
        title="Suggested Name Source",
        description="Source used to derive the suggested workflow output label.",
    )
    exposed: bool = Field(
        False,
        title="Exposed",
        description="Whether this output should be preselected for exposure as a workflow output.",
    )


class OutputLabelHint(Model):
    id: DecodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Decoded ID of the concrete HDA/HDCA output to expose.",
    )
    src: Literal["hda", "hdca"] = Field(
        ...,
        title="Source",
        description="Whether the output ID identifies an HDA or an HDCA.",
    )
    label: str = Field(
        ...,
        title="Label",
        description="Workflow output label to assign to the exposed output.",
    )


class StepLabelHint(Model):
    src: Literal["job", "implicit_collection_jobs"] = Field(
        ...,
        title="Source",
        description="Whether the ID identifies a plain tool job or an ImplicitCollectionJobs (mapped step).",
    )
    id: DecodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Decoded ID of the selected tool job or ImplicitCollectionJobs to label.",
    )
    label: str = Field(
        ...,
        title="Label",
        description="Workflow step label to assign to the extracted tool step.",
    )


class InvalidWorkflowExtractionJobReason(StrEnum):
    """Reasons a workflow extraction job may be invalid and disabled for extraction."""

    TOOL_MISSING_OR_INACCESSIBLE = "tool_missing_or_inaccessible"
    CUSTOM_TOOL_INACCESSIBLE = "custom_tool_inaccessible"


class WorkflowExtractionJob(Model):
    id: EncodedDatabaseIdField | None = Field(
        ...,
        title="ID",
        description="Encoded job ID, or null for fake input dataset entries.",
    )
    step_type: Literal["tool", "input_dataset", "input_collection"] = Field(
        ...,
        title="Step Type",
        description="The role this job plays in the extracted workflow.",
    )
    tool_id: str | None = Field(
        None,
        title="Tool ID",
        description="The tool ID that created this job.",
    )
    tool_name: str | None = Field(
        None,
        title="Tool Name",
        description="Human-readable name of the tool.",
    )
    tool_version: str | None = Field(
        None,
        title="Tool Version",
        description="The tool version used by this job.",
    )
    checked: bool = Field(
        ...,
        title="Checked",
        description="Whether this job should be preselected for extraction (True if any outputs are not deleted).",
    )
    seeded: bool = Field(
        False,
        title="Seeded",
        description=(
            "Whether this job is part of the producing subgraph of the outputs a page/notebook references. "
            "Always False for the plain history summary; set when the summary is computed for a page."
        ),
    )
    tool_version_warning: str | None = Field(
        None,
        title="Tool Version Warning",
        description="Warning when the current tool version differs from the version used by this job.",
    )
    seed_warning: str | None = Field(
        None,
        title="Seed Warning",
        description=(
            "Warning when this row was seeded directly by a notebook job directive but its tool is not a "
            "workflow step (e.g. an upload referenced via job_metrics), so it was seeded as an input instead."
        ),
    )
    outputs: list[WorkflowExtractionOutput] = Field(
        default_factory=list,
        title="Outputs",
        description="The history items produced by this job.",
    )
    invalid: InvalidWorkflowExtractionJobReason | None = Field(
        None,
        title="Invalid",
        description="Reason this job is invalid for extraction.",
    )
    implicit_collection_jobs_id: EncodedDatabaseIdField | None = Field(
        None,
        title="Implicit Collection Jobs ID",
        description=(
            "Encoded ID of the ImplicitCollectionJobs this job belongs to, "
            "or null if the job is not part of a mapped/implicit collection. "
            "Callers should submit mapped jobs via implicit_collection_jobs_ids "
            "rather than job_ids in the extract-by-ids payload."
        ),
    )
    implicit_collection_jobs_size: int | None = Field(
        None,
        title="Implicit Collection Jobs Size",
        description="Number of constituent jobs in the ICJ (only set when implicit_collection_jobs_id is non-null).",
    )


class WorkflowExtractionSummary(Model):
    history_id: EncodedDatabaseIdField = Field(
        ...,
        title="History ID",
        description="The encoded ID of the history being extracted from.",
    )
    warnings: list[str] = Field(
        default_factory=list,
        title="Warnings",
        description="Any warnings generated during summarization (e.g. datasets still running).",
    )
    jobs: list[WorkflowExtractionJob] = Field(
        default_factory=list,
        title="Jobs",
        description="Ordered list of jobs (and fake input entries) found in the history.",
    )


class WorkflowExtractionPayload(Model):
    workflow_name: str = Field(
        ...,
        title="Workflow Name",
        description="The name for the extracted workflow.",
    )
    job_ids: list[DecodedDatabaseIdField] = Field(
        default_factory=list,
        title="Job IDs",
        description="Encoded IDs of compatible tool jobs to include as workflow steps.",
    )
    dataset_hids: list[int] = Field(
        default_factory=list,
        title="Dataset HIDs",
        description="History item IDs (HIDs) of datasets to treat as workflow inputs.",
    )
    dataset_collection_hids: list[int] = Field(
        default_factory=list,
        title="Dataset Collection HIDs",
        description="History item IDs (HIDs) of dataset collections to treat as workflow inputs.",
    )
    dataset_names: list[str] = Field(
        default_factory=list,
        title="Dataset Names",
        description="Names for the input datasets, parallel to dataset_hids.",
    )
    dataset_collection_names: list[str] = Field(
        default_factory=list,
        title="Dataset Collection Names",
        description="Names for the input dataset collections, parallel to dataset_collection_hids.",
    )


class WorkflowExtractionByIdsPayload(Model):
    workflow_name: str = Field(
        ...,
        title="Workflow Name",
        description="The name for the extracted workflow.",
    )
    job_ids: list[DecodedDatabaseIdField] = Field(
        default_factory=list,
        title="Job IDs",
        description="Decoded IDs of compatible tool jobs to include as workflow steps.",
    )
    hda_ids: list[DecodedDatabaseIdField] = Field(
        default_factory=list,
        title="HDA IDs",
        description="Decoded IDs of HistoryDatasetAssociations to treat as workflow inputs.",
    )
    hdca_ids: list[DecodedDatabaseIdField] = Field(
        default_factory=list,
        title="HDCA IDs",
        description="Decoded IDs of HistoryDatasetCollectionAssociations to treat as workflow inputs.",
    )
    implicit_collection_jobs_ids: list[DecodedDatabaseIdField] = Field(
        default_factory=list,
        title="Implicit Collection Jobs IDs",
        description=(
            "Decoded IDs of ImplicitCollectionJobs (map-over job groups) to include as mapped "
            "workflow steps. Use this for steps that ran with a map/over instead of passing a "
            "constituent job id in job_ids."
        ),
    )
    dataset_names: list[str] = Field(
        default_factory=list,
        title="Dataset Names",
        description="Names for the input datasets, parallel to hda_ids.",
    )
    dataset_collection_names: list[str] = Field(
        default_factory=list,
        title="Dataset Collection Names",
        description="Names for the input dataset collections, parallel to hdca_ids.",
    )
    output_labels: list[OutputLabelHint] = Field(
        default_factory=list,
        title="Output Labels",
        description="Concrete tool outputs to expose as workflow outputs, with labels.",
    )
    step_labels: list[StepLabelHint] = Field(
        default_factory=list,
        title="Step Labels",
        description="Labels to assign to extracted tool steps. Steps not listed are left unlabeled.",
    )
    from_page_id: DecodedDatabaseIdField | None = Field(
        None,
        title="From Page ID",
        description=(
            "Decoded ID of a notebook page to carry into the extracted workflow as its report: the page's "
            "markdown is rewritten so each dataset/collection/job directive references the workflow's "
            "inputs/outputs/steps by label."
        ),
    )

    @model_validator(mode="after")
    def _at_least_one_input(self):
        if not (self.hda_ids or self.hdca_ids or self.job_ids or self.implicit_collection_jobs_ids):
            raise ValueError("At least one of hda_ids, hdca_ids, job_ids, implicit_collection_jobs_ids required")
        return self


class WorkflowExtractionResult(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Workflow ID",
        description="The encoded ID of the newly created workflow.",
    )
    report_warnings: list[str] = Field(
        default_factory=list,
        title="Report Warnings",
        description=(
            "Warnings from building the workflow report when from_page_id was supplied (e.g. a page directive "
            "that had to be dropped because it has no workflow-relative form)."
        ),
    )


class SubworkflowStoredVersion(Model):
    version: int = Field(
        ..., title="Version", description="The version of the stored workflow, counted from 0 for the oldest."
    )
    workflow_id: EncodedDatabaseIdField = Field(
        ..., title="Workflow ID", description="The id of this workflow version, the `content_id` of a step using it."
    )
    update_time: datetime = Field(..., title="Update Time")
    steps: int = Field(..., title="Steps", description="The number of steps in this version.")


class SubworkflowTrsVersion(Model):
    trs_version_id: str = Field(
        ...,
        title="TRS Version ID",
        description="The version as it appears in a TRS version URL, the `trs_version_id` of an `upgrade_subworkflow` action.",
    )
    name: str = Field(..., title="Name")


class SubworkflowVersionsResponse(Model):
    workflow_id: EncodedDatabaseIdField = Field(..., title="Workflow ID", description="The current workflow version.")
    stored_workflow_id: EncodedDatabaseIdField = Field(..., title="Stored Workflow ID")
    current_version: int = Field(
        ..., title="Current Version", description="The version of the stored workflow that the step uses now."
    )
    versions: list[SubworkflowStoredVersion] = Field(
        ..., title="Versions", description="The versions of the stored workflow, oldest first."
    )
    trs_tool_id: str | None = Field(
        None, title="TRS Tool ID", description="The TRS tool this workflow was imported from, if any."
    )
    trs_version_id: str | None = Field(None, title="TRS Version ID", description="The imported TRS version.")
    trs_versions: list[SubworkflowTrsVersion] | None = Field(
        None,
        title="TRS Versions",
        description="The versions the TRS server offers: numbered versions newest first, then the others by name.",
    )
    trs_upgrade_version_id: str | None = Field(
        None,
        title="TRS Upgrade Version ID",
        description="The TRS version an `upgrade_subworkflow` action without a target moves to, if any.",
    )
    trs_error: str | None = Field(
        None, title="TRS Error", description="Why the TRS versions could not be listed, if they could not."
    )
