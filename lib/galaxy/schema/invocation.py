from datetime import datetime
from enum import StrEnum
from typing import (
    Annotated,
    Any,
    Generic,
    Literal,
)

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    UUID1,
    UUID4,
)
from typing_extensions import (
    TypeAliasType,
)

from galaxy.schema import schema
from galaxy.schema.fields import (
    DecodedDatabaseIdField,
    EncodedDatabaseIdField,
    literal_to_value,
    ModelClassField,
)
from galaxy.schema.generics import (
    DatabaseIdT,
    GenericModel,
)
from galaxy.schema.schema import (
    CreateTimeField,
    DataItemSourceType,
    IMPLICIT_COLLECTION_JOBS_MODEL_CLASS,
    INVOCATION_MODEL_CLASS,
    INVOCATION_STEP_MODEL_CLASS,
    JOB_MODEL_CLASS,
    Model,
    StoreContentSource,
    UpdateTimeField,
    WithModelClass,
)
from galaxy.schema.states import (
    InvocationState,
    InvocationStepState,
    JobState,
)
from .workflows import (
    INPUTS_BY_DESCRIPTION,
    PreferredIntermediateObjectStoreIdField,
    PreferredObjectStoreIdField,
    PreferredOutputsObjectStoreIdField,
    ReplacementParametersField,
    ResourceParametersField,
    STEP_PARAMETERS_DESCRIPTION,
    STEP_PARAMETERS_NORMALIZED_DESCRIPTION,
    STEP_PARAMETERS_NORMALIZED_TITLE,
    STEP_PARAMETERS_TITLE,
    UseCachedJobField,
)

INVOCATION_STEP_OUTPUT_SRC = Literal["hda"]
INVOCATION_STEP_COLLECTION_OUTPUT_SRC = Literal["hdca"]
REPORT_RENDER_FORMAT_MARKDOWN = Literal["markdown"]


InvocationStepActionField = Field(
    title="Action",
    description="Whether to take action on the invocation step.",
)

InvocationIdField: EncodedDatabaseIdField = Field(
    default=...,
    title="ID",
    description="The encoded ID of the workflow invocation.",
)


class WarningReason(StrEnum):
    workflow_output_not_found = "workflow_output_not_found"


class FailureReason(StrEnum):
    dataset_failed = "dataset_failed"
    collection_failed = "collection_failed"
    job_failed = "job_failed"
    output_not_found = "output_not_found"
    expression_evaluation_failed = "expression_evaluation_failed"
    when_not_boolean = "when_not_boolean"
    unexpected_failure = "unexpected_failure"
    workflow_parameter_invalid = "workflow_parameter_invalid"
    step_input_deleted = "step_input_deleted"
    loop_failed = "loop_failed"


# The reasons below are attached to the invocation and user-actionable.
# Not included are `unexpected_failure` and `expression_evaluation_failed`.
# If expression evaluation fails we're not attaching the templated
# expression to the invocation, as it could contain secrets.
# If the failure reason is not in `FAILURE_REASONS_EXPECTED` we should
# log an exception so admins can debug and/or submit bug reports.
FAILURE_REASONS_EXPECTED = (
    FailureReason.dataset_failed,
    FailureReason.collection_failed,
    FailureReason.job_failed,
    FailureReason.output_not_found,
    FailureReason.when_not_boolean,
    FailureReason.step_input_deleted,
    FailureReason.workflow_parameter_invalid,
    FailureReason.loop_failed,
)


class CancelReason(StrEnum):
    """Possible reasons for a cancelled workflow."""

    history_deleted = "history_deleted"
    user_request = "user_request"
    cancelled_on_review = "cancelled_on_review"


class InvocationMessageBase(GenericModel):
    reason: CancelReason | FailureReason | WarningReason
    workflow_step_index_path: list[int] | None = Field(
        None,
        description="Path of workflow step IDs from parent workflow through subworkflows (excludes the failing step itself).",
    )
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class GenericInvocationCancellationReviewFailed(InvocationMessageBase, Generic[DatabaseIdT]):
    reason: Literal[CancelReason.cancelled_on_review]
    workflow_step_id: int = Field(
        ...,
        description="Workflow step id of paused step that did not pass review.",
        validation_alias="workflow_step_index",
    )


class GenericInvocationCancellationHistoryDeleted(InvocationMessageBase, Generic[DatabaseIdT]):
    reason: Literal[CancelReason.history_deleted]
    history_id: DatabaseIdT = Field(..., title="History ID", description="History ID of history that was deleted.")


class GenericInvocationCancellationUserRequest(InvocationMessageBase, Generic[DatabaseIdT]):
    reason: Literal[CancelReason.user_request]


class InvocationFailureMessageBase(InvocationMessageBase, Generic[DatabaseIdT]):
    workflow_step_id: int = Field(
        ..., description="Workflow step id of step that failed.", validation_alias="workflow_step_index"
    )


class GenericInvocationFailureDatasetFailed(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.dataset_failed]
    hda_id: DatabaseIdT = Field(
        ..., title="HistoryDatasetAssociation ID", description="HistoryDatasetAssociation ID that relates to failure."
    )
    dependent_workflow_step_id: int | None = Field(
        None,
        description="Workflow step id of step that caused failure.",
        validation_alias="dependent_workflow_step_index",
    )


class GenericInvocationFailureCollectionFailed(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.collection_failed]
    hdca_id: DatabaseIdT = Field(
        ...,
        title="HistoryDatasetCollectionAssociation ID",
        description="HistoryDatasetCollectionAssociation ID that relates to failure.",
    )
    dependent_workflow_step_id: int = Field(
        ...,
        description="Workflow step id of step that caused failure.",
        validation_alias="dependent_workflow_step_index",
    )


class GenericInvocationFailureJobFailed(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.job_failed]
    job_id: DatabaseIdT = Field(..., title="Job ID", description="Job ID that relates to failure.")
    dependent_workflow_step_id: int = Field(
        ...,
        description="Workflow step id of step that caused failure.",
        validation_alias="dependent_workflow_step_index",
    )


class GenericInvocationFailureOutputNotFound(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.output_not_found]
    output_name: str = Field(..., title="Tool or module output name that was referenced but not produced")
    dependent_workflow_step_id: int = Field(
        ...,
        description="Workflow step id of step that caused failure.",
        validation_alias="dependent_workflow_step_index",
    )


class GenericInvocationFailureExpressionEvaluationFailed(
    InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]
):
    reason: Literal[FailureReason.expression_evaluation_failed]
    details: str | None = Field(None, description="May contain details to help troubleshoot this problem.")


class GenericInvocationFailureWhenNotBoolean(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.when_not_boolean]
    details: str = Field(..., description="Contains details to help troubleshoot this problem.")


class GenericInvocationUnexpectedFailure(InvocationMessageBase, Generic[DatabaseIdT]):
    reason: Literal[FailureReason.unexpected_failure]
    details: str | None = Field(None, description="May contains details to help troubleshoot this problem.")
    workflow_step_id: int | None = Field(
        None, description="Workflow step id of step that failed.", validation_alias="workflow_step_index"
    )


class GenericInvocationWarning(InvocationMessageBase, Generic[DatabaseIdT]):
    reason: WarningReason = Field(..., title="Failure Reason", description="Reason for warning")
    workflow_step_id: int | None = Field(
        None, title="Workflow step id of step that caused a warning.", validation_alias="workflow_step_index"
    )


class GenericInvocationEvaluationWarningWorkflowOutputNotFound(
    GenericInvocationWarning[DatabaseIdT], Generic[DatabaseIdT]
):
    reason: Literal[WarningReason.workflow_output_not_found]
    workflow_step_id: int = Field(
        ..., title="Workflow step id of step that caused a warning.", validation_alias="workflow_step_index"
    )
    output_name: str = Field(
        ..., description="Output that was designated as workflow output but that has not been found"
    )


class GenericInvocationFailureWorkflowParameterInvalid(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.workflow_parameter_invalid]
    workflow_step_id: int = Field(
        ..., title="Workflow parameter step that failed validation", validation_alias="workflow_step_index"
    )
    details: str = Field(..., description="Message raised by validator")


class GenericInvocationFailureStepInputDeleted(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.step_input_deleted]
    hda_id: DatabaseIdT | None = Field(
        None,
        title="HistoryDatasetAssociation ID",
        description="HistoryDatasetAssociation ID of the deleted dataset, if applicable.",
    )
    hdca_id: DatabaseIdT | None = Field(
        None,
        title="HistoryDatasetCollectionAssociation ID",
        description="HistoryDatasetCollectionAssociation ID of the deleted collection, if applicable.",
    )
    details: str = Field(..., description="Details about which input referenced a deleted dataset.")


class GenericInvocationFailureLoopFailed(InvocationFailureMessageBase[DatabaseIdT], Generic[DatabaseIdT]):
    reason: Literal[FailureReason.loop_failed]
    details: str = Field(..., description="Why the workflow loop of this step failed.")


InvocationCancellationReviewFailed = GenericInvocationCancellationReviewFailed[int]
InvocationCancellationHistoryDeleted = GenericInvocationCancellationHistoryDeleted[int]
InvocationCancellationUserRequest = GenericInvocationCancellationUserRequest[int]
InvocationFailureDatasetFailed = GenericInvocationFailureDatasetFailed[int]
InvocationFailureCollectionFailed = GenericInvocationFailureCollectionFailed[int]
InvocationFailureJobFailed = GenericInvocationFailureJobFailed[int]
InvocationFailureOutputNotFound = GenericInvocationFailureOutputNotFound[int]
InvocationFailureExpressionEvaluationFailed = GenericInvocationFailureExpressionEvaluationFailed[int]
InvocationFailureWhenNotBoolean = GenericInvocationFailureWhenNotBoolean[int]
InvocationUnexpectedFailure = GenericInvocationUnexpectedFailure[int]
InvocationWarningWorkflowOutputNotFound = GenericInvocationEvaluationWarningWorkflowOutputNotFound[int]
InvocationFailureWorkflowParameterInvalid = GenericInvocationFailureWorkflowParameterInvalid[int]
InvocationFailureStepInputDeleted = GenericInvocationFailureStepInputDeleted[int]
InvocationFailureLoopFailed = GenericInvocationFailureLoopFailed[int]

InvocationMessageUnion = (
    InvocationCancellationReviewFailed
    | InvocationCancellationHistoryDeleted
    | InvocationCancellationUserRequest
    | InvocationFailureDatasetFailed
    | InvocationFailureCollectionFailed
    | InvocationFailureJobFailed
    | InvocationFailureOutputNotFound
    | InvocationFailureExpressionEvaluationFailed
    | InvocationFailureWhenNotBoolean
    | InvocationUnexpectedFailure
    | InvocationWarningWorkflowOutputNotFound
    | InvocationFailureWorkflowParameterInvalid
    | InvocationFailureStepInputDeleted
    | InvocationFailureLoopFailed
)


InvocationCancellationReviewFailedResponseModel = GenericInvocationCancellationReviewFailed[EncodedDatabaseIdField]
InvocationCancellationHistoryDeletedResponseModel = GenericInvocationCancellationHistoryDeleted[EncodedDatabaseIdField]
InvocationCancellationUserRequestResponseModel = GenericInvocationCancellationUserRequest[EncodedDatabaseIdField]
InvocationFailureDatasetFailedResponseModel = GenericInvocationFailureDatasetFailed[EncodedDatabaseIdField]
InvocationFailureCollectionFailedResponseModel = GenericInvocationFailureCollectionFailed[EncodedDatabaseIdField]
InvocationFailureJobFailedResponseModel = GenericInvocationFailureJobFailed[EncodedDatabaseIdField]
InvocationFailureOutputNotFoundResponseModel = GenericInvocationFailureOutputNotFound[EncodedDatabaseIdField]
InvocationFailureExpressionEvaluationFailedResponseModel = GenericInvocationFailureExpressionEvaluationFailed[
    EncodedDatabaseIdField
]
InvocationFailureWhenNotBooleanResponseModel = GenericInvocationFailureWhenNotBoolean[EncodedDatabaseIdField]
InvocationUnexpectedFailureResponseModel = GenericInvocationUnexpectedFailure[EncodedDatabaseIdField]
InvocationWarningWorkflowOutputNotFoundResponseModel = GenericInvocationEvaluationWarningWorkflowOutputNotFound[
    EncodedDatabaseIdField
]
InvocationFailureWorkflowParameterInvalidResponseModel = GenericInvocationFailureWorkflowParameterInvalid[
    EncodedDatabaseIdField
]
InvocationFailureStepInputDeletedResponseModel = GenericInvocationFailureStepInputDeleted[EncodedDatabaseIdField]
InvocationFailureLoopFailedResponseModel = GenericInvocationFailureLoopFailed[EncodedDatabaseIdField]

_InvocationMessageResponseUnion = Annotated[
    InvocationCancellationReviewFailedResponseModel
    | InvocationCancellationHistoryDeletedResponseModel
    | InvocationCancellationUserRequestResponseModel
    | InvocationFailureDatasetFailedResponseModel
    | InvocationFailureCollectionFailedResponseModel
    | InvocationFailureJobFailedResponseModel
    | InvocationFailureOutputNotFoundResponseModel
    | InvocationFailureExpressionEvaluationFailedResponseModel
    | InvocationFailureWhenNotBooleanResponseModel
    | InvocationUnexpectedFailureResponseModel
    | InvocationWarningWorkflowOutputNotFoundResponseModel
    | InvocationFailureWorkflowParameterInvalidResponseModel
    | InvocationFailureStepInputDeletedResponseModel
    | InvocationFailureLoopFailedResponseModel,
    Field(discriminator="reason"),
]

InvocationMessageResponseUnion = TypeAliasType("InvocationMessageResponseUnion", _InvocationMessageResponseUnion)


class InvocationMessageResponseModel(RootModel):
    root: InvocationMessageResponseUnion
    model_config = ConfigDict(from_attributes=True)


class InvocationStepOutput(Model):
    src: INVOCATION_STEP_OUTPUT_SRC = Field(
        literal_to_value(INVOCATION_STEP_OUTPUT_SRC),
        title="src",
        description="The source model of the output.",
    )
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Dataset ID",
        description="Dataset ID of the workflow step output.",
    )
    uuid: UUID4 | None = Field(
        None,
        title="UUID",
        description="Universal unique identifier of the workflow step output dataset.",
    )


class InvocationStepCollectionOutput(Model):
    src: INVOCATION_STEP_COLLECTION_OUTPUT_SRC = Field(
        literal_to_value(INVOCATION_STEP_COLLECTION_OUTPUT_SRC),
        title="src",
        description="The source model of the output.",
    )
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Dataset Collection ID",
        description="Dataset Collection ID of the workflow step output.",
    )


class LoopOutcome(StrEnum):
    """What a workflow loop decided after one of its iterations."""

    # The iteration finished and the test on the next iteration's inputs was true.
    CONTINUE = "continue"
    # The iteration finished and the test was false: its outputs are the step's outputs.
    STOP = "stop"
    # The test was false before the first iteration: no body job ran.
    SKIPPED = "skipped"
    # A body job failed, or the test or the feedback after the iteration failed.
    FAILED = "failed"
    # The test was true, but the server's iteration limit was reached.
    LIMIT = "limit"


class InvocationStepIteration(Model):
    """One iteration of a workflow loop step"""

    iteration: int = Field(..., title="Iteration", description="The number of the iteration, starting at 0.")
    element_index: int = Field(
        default=0,
        title="Element index",
        description="The position of the element that this iteration is of, when the loop is mapped over a collection.",
    )
    element_identifiers: list[str] | None = Field(
        default=None,
        title="Element identifiers",
        description="The identifiers of the element that this iteration is of, outermost first. Null when the loop is not mapped over a collection.",
    )
    subworkflow_invocation_id: EncodedDatabaseIdField = Field(
        ...,
        title="Subworkflow invocation ID",
        description="The encoded ID of the subworkflow invocation that runs the iterations, the same for all of them.",
    )
    loop_outcome: LoopOutcome | None = Field(
        default=None,
        title="Loop outcome",
        description="What the loop decided after this iteration. Null while the iteration runs.",
    )


class InvocationStep(Model, WithModelClass):
    """Information about workflow invocation step"""

    model_class: INVOCATION_STEP_MODEL_CLASS = ModelClassField(INVOCATION_STEP_MODEL_CLASS)
    id: Annotated[EncodedDatabaseIdField, Field(..., title="Invocation Step ID")]
    update_time: datetime | None = schema.UpdateTimeField
    job_id: Annotated[
        EncodedDatabaseIdField | None,
        Field(
            default=None,
            title="Job ID",
            description="The encoded ID of the job associated with this workflow invocation step.",
        ),
    ]
    workflow_step_id: Annotated[
        EncodedDatabaseIdField,
        Field(
            ...,
            title="Workflow step ID",
            description="The encoded ID of the workflow step associated with this workflow invocation step.",
        ),
    ]
    subworkflow_invocation_id: Annotated[
        EncodedDatabaseIdField | None,
        Field(
            default=None,
            title="Subworkflow invocation ID",
            description="The encoded ID of the subworkflow invocation.",
        ),
    ]
    state: InvocationStepState | JobState | None = Field(
        default=None,
        title="State of the invocation step",
        description="Describes where in the scheduling process the workflow invocation step is.",
    )
    action: bool | None = InvocationStepActionField
    order_index: int = Field(
        ...,
        title="Order index",
        description="The index of the workflow step in the workflow.",
    )
    workflow_step_label: str | None = Field(
        default=None,
        title="Step label",
        description="The label of the workflow step",
    )
    workflow_step_uuid: UUID4 | None = Field(
        None,
        title="UUID",
        description="Universal unique identifier of the workflow step.",
    )
    outputs: dict[str, InvocationStepOutput] = Field(
        {},
        title="Outputs",
        description="The outputs of the workflow invocation step.",
    )
    output_collections: dict[str, InvocationStepCollectionOutput] = Field(
        {},
        title="Output collections",
        description="The dataset collection outputs of the workflow invocation step.",
    )
    jobs: list[schema.JobBaseModel] = Field(
        [],
        title="Jobs",
        description="Jobs associated with the workflow invocation step.",
    )
    implicit_collection_jobs_id: EncodedDatabaseIdField | None = Field(
        None,
        title="Implicit Collection Jobs ID",
        description="The implicit collection job ID associated with the workflow invocation step.",
    )
    iterations: list[InvocationStepIteration] = Field(
        [],
        title="Iterations",
        description="The iterations of a workflow loop step, in order. Empty for other steps.",
    )


class InvocationLoopRound(Model):
    """One round of the loop that a workflow invocation is the body of."""

    id: EncodedDatabaseIdField = Field(..., title="ID", description="The encoded ID of the round.")
    parent_round_id: EncodedDatabaseIdField | None = Field(
        None,
        title="Parent round ID",
        description="The encoded ID of the round of the enclosing loop, for a loop inside another one.",
    )
    iteration: int = Field(..., title="Iteration", description="The number of the round, starting at 0.")
    element_index: int = Field(
        ...,
        title="Element index",
        description="The position of the element that this round is of, when the loop is mapped over a collection.",
    )
    element_identifiers: list[str] | None = Field(
        None,
        title="Element identifiers",
        description="The identifiers of the element that this round is of, outermost first. Null when the loop is not mapped over a collection.",
    )
    state: str = Field(..., title="State", description="How far this round is scheduled.")
    loop_outcome: LoopOutcome | None = Field(
        None, title="Loop outcome", description="What the loop decided after this round. Null until then."
    )
    steps: list[InvocationStep] = Field([], title="Steps", description="The steps of this round.")
    output_values: dict[str, Any] = Field(
        {}, title="Output values", description="The workflow outputs of this round that are parameter values."
    )


class InvocationReport(Model, WithModelClass):
    """Report describing workflow invocation"""

    render_format: REPORT_RENDER_FORMAT_MARKDOWN = Field(
        literal_to_value(REPORT_RENDER_FORMAT_MARKDOWN),
        title="Render format",
        description="Format of the invocation report.",
    )
    markdown: str | None = Field(
        default=None,
        title="Markdown",
        description="Raw galaxy-flavored markdown contents of the report.",
    )
    invocation_markdown: str | None = Field(
        default=None,
        title="Markdown",
        description="Raw galaxy-flavored markdown contents of the report.",
    )
    model_class: schema.INVOCATION_REPORT_MODEL_CLASS = ModelClassField(schema.INVOCATION_REPORT_MODEL_CLASS)
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Workflow ID",
        description="The workflow this invocation has been triggered for.",
    )
    username: str = Field(
        ...,
        title="Username",
        description="The name of the user who owns this report.",
    )
    title: str = Field(
        ...,
        title="Title",
        description="The name of the report.",
    )
    generate_time: str | None = schema.GenerateTimeField
    generate_version: str | None = schema.GenerateVersionField

    errors: list[dict[str, Any]] | None = Field(
        default=None,
        title="Errors",
        description="Errors associated with the invocation.",
    )


class ReportInvocationErrorPayload(Model):
    invocation_id: DecodedDatabaseIdField = Field(
        default=...,
        title="Invocation ID",
        description="The ID of the invocation related to the error.",
    )
    email: str | None = Field(
        default=None,
        title="Email",
        description="Email address for communication with the user. Only required for anonymous users.",
    )
    message: str | None = Field(
        default=None,
        title="Message",
        description="The optional message sent with the error report.",
    )


class InvocationUpdatePayload(Model):
    action: bool = InvocationStepActionField


class InvocationIOBase(Model):
    id: EncodedDatabaseIdField | None = Field(
        default=None, title="ID", description="The encoded ID of the dataset/dataset collection."
    )
    workflow_step_id: EncodedDatabaseIdField = Field(
        ...,
        title="Workflow step ID",
        description="The encoded ID of the workflow step associated with the dataset/dataset collection.",
    )


class InvocationInput(InvocationIOBase):
    label: str | None = Field(
        default=None,
        title="Label",
        description="Label of the workflow step associated with the input dataset/dataset collection.",
    )
    src: Literal[DataItemSourceType.hda] | Literal[DataItemSourceType.hdca] = Field(
        default=..., title="Source", description="Source type of the input dataset/dataset collection."
    )


class InvocationInputParameter(Model):
    # TODO - Change the type of parameter_value, when all valid types are known
    parameter_value: Any = Field(default=..., title="Parameter value", description="Value of the input parameter.")
    label: str = Field(
        default=..., title="Label", description="Label of the workflow step associated with the input parameter."
    )
    workflow_step_id: EncodedDatabaseIdField = Field(
        default=...,
        title="Workflow step ID",
        description="The encoded ID of the workflow step associated with the input parameter.",
    )


class InvocationOutput(InvocationIOBase):
    src: Literal[DataItemSourceType.hda] = Field(
        default=..., title="Source", description="Source model of the output dataset."
    )


class InvocationOutputCollection(InvocationIOBase):
    src: Literal[DataItemSourceType.hdca] = Field(
        default=..., title="Source", description="Source model of the output dataset collection."
    )


InvocationWorkflowIdField = Field(
    title="Workflow ID", description="The encoded Workflow ID associated with the invocation."
)


class WorkflowInvocationCollectionView(Model, WithModelClass):
    id: EncodedDatabaseIdField = InvocationIdField
    create_time: datetime = CreateTimeField
    update_time: datetime = UpdateTimeField
    workflow_id: EncodedDatabaseIdField = InvocationWorkflowIdField
    history_id: EncodedDatabaseIdField = Field(
        default=...,
        title="History ID",
        description="The encoded ID of the history associated with the invocation.",
    )
    # The uuid version here is 1, which deviates from the other UUIDs used as they are version 4.
    uuid: UUID4 | UUID1 | None = Field(
        default=None, title="UUID", description="Universal unique identifier of the workflow invocation."
    )
    state: InvocationState = Field(
        default=...,
        title="Invocation state",
        description=(
            "State of workflow invocation. `completed` means every job reached a terminal state "
            "(ok, error, deleted, skipped, paused or stopped), not that every job succeeded; "
            "see `job_state_summary` in `/api/invocations/{invocation_id}/completion`."
        ),
    )
    landing_uuid: UUID4 | None = Field(
        default=None,
        title="Landing UUID",
        description="The UUID of the workflow landing request associated with this invocation.",
    )
    on_complete: list[dict[str, Any]] | None = Field(
        default=None,
        title="On Complete Actions",
        description="Actions to be executed when the workflow invocation completes.",
    )
    model_class: INVOCATION_MODEL_CLASS = ModelClassField(INVOCATION_MODEL_CLASS)


class WorkflowInvocationElementView(WorkflowInvocationCollectionView):
    steps: list[InvocationStep] = Field(default=..., title="Steps", description="Steps of the workflow invocation.")
    inputs: dict[str, InvocationInput] = Field(
        default=..., title="Inputs", description="Input datasets/dataset collections of the workflow invocation."
    )
    input_step_parameters: dict[str, InvocationInputParameter] = Field(
        default=..., title="Input step parameters", description="Input step parameters of the workflow invocation."
    )
    outputs: dict[str, InvocationOutput] = Field(
        default=..., title="Outputs", description="Output datasets of the workflow invocation."
    )
    output_collections: dict[str, InvocationOutputCollection] = Field(
        default=...,
        title="Output collections",
        description="Output dataset collections of the workflow invocation.",
    )
    output_values: dict[str, Any] = Field(
        default=..., title="Output values", description="Output values of the workflow invocation."
    )
    messages: list[InvocationMessageResponseUnion] = Field(
        default=...,
        title="Messages",
        description="A list of messages about why the invocation did not succeed.",
    )


class WorkflowInvocationResponse(RootModel):
    root: Annotated[WorkflowInvocationElementView | WorkflowInvocationCollectionView, Field(union_mode="left_to_right")]


class WorkflowInvocationRequestModel(Model):
    """Model a workflow invocation request (InvokeWorkflowPayload) for an existing invocation."""

    history_id: str = Field(
        ...,
        title="History ID",
        description="The encoded history id the workflow was run in.",
    )
    workflow_id: str = Field(title="Workflow ID", description="The encoded Workflow ID associated with the invocation.")
    inputs: dict[str, Any] = Field(
        ...,
        title="Inputs",
        description="Values for inputs",
    )
    inputs_by: str = Field(
        ...,
        title="Inputs by",
        description=INPUTS_BY_DESCRIPTION,
    )
    replacement_params: dict[str, Any] | None = ReplacementParametersField
    resource_params: dict[str, Any] | None = ResourceParametersField
    use_cached_job: bool = UseCachedJobField
    preferred_object_store_id: str | None = PreferredObjectStoreIdField
    preferred_intermediate_object_store_id: str | None = PreferredIntermediateObjectStoreIdField
    preferred_outputs_object_store_id: str | None = PreferredOutputsObjectStoreIdField
    parameters_normalized: Literal[True] = Field(
        True,
        title=STEP_PARAMETERS_NORMALIZED_TITLE,
        description=STEP_PARAMETERS_NORMALIZED_DESCRIPTION,
    )
    parameters: dict[str, Any] | None = Field(
        None,
        title=STEP_PARAMETERS_TITLE,
        description=f"{STEP_PARAMETERS_DESCRIPTION} If these are set, the workflow was not executed in a best-practice fashion and we the resulting invocation request may not fully reflect the executed workflow state.",
    )
    instance: Literal[True] = Field(
        True,
        title="Is instance",
        description="This API yields a particular workflow instance, newer workflows belonging to the same storedworkflow may have different state.",
    )


class InvocationJobsSummaryBaseModel(Model):
    id: EncodedDatabaseIdField = InvocationIdField
    states: dict[JobState, int] = Field(
        default=..., title="States", description="The states of all the jobs related to the Invocation."
    )
    populated_state: JobState = Field(
        default=...,
        title="Populated state",
        description="The absolute state of all the jobs related to the Invocation.",
    )


class InvocationJobsResponse(InvocationJobsSummaryBaseModel):
    model: INVOCATION_MODEL_CLASS


class InvocationStepJobsResponseStepModel(InvocationJobsSummaryBaseModel):
    model: INVOCATION_STEP_MODEL_CLASS


class InvocationStepJobsResponseJobModel(InvocationJobsSummaryBaseModel):
    model: JOB_MODEL_CLASS
    id: EncodedDatabaseIdField = Field(
        default=...,
        title="ID",
        description="The encoded ID of the job.",
    )


class InvocationStepJobsResponseCollectionJobsModel(InvocationJobsSummaryBaseModel):
    model: IMPLICIT_COLLECTION_JOBS_MODEL_CLASS
    id: EncodedDatabaseIdField = Field(
        default=...,
        title="ID",
        description="The encoded ID of the collection job.",
    )


class WorkflowInvocationCompletionResponse(Model):
    """Response model for workflow invocation completion details."""

    completion_time: datetime = Field(
        ...,
        title="Completion Time",
        description="The time when the workflow invocation completed.",
    )
    job_state_summary: dict[str, int] = Field(
        ...,
        title="Job State Summary",
        description="Summary of job states, mapping state names to counts.",
    )
    hooks_executed: list[str] = Field(
        default_factory=list,
        title="Hooks Executed",
        description=(
            "Completion hooks that ran, or that did not apply to the invocation, such as an export of a failed "
            "or cancelled invocation."
        ),
    )
    hooks_failed: list[str] = Field(
        default_factory=list,
        title="Hooks Failed",
        description=(
            "Completion hooks that will not be run again, after an error that retrying cannot fix or after "
            "the last attempt."
        ),
    )
    hook_errors: dict[str, str] = Field(
        default_factory=dict,
        title="Hook Errors",
        description=(
            "The last error of each completion hook that has not run, by hook name. "
            "Only shown to the invocation's owner and to admins."
        ),
    )


class CreateInvocationFromStore(StoreContentSource):
    history_id: int = Field(
        default=..., title="History ID", description="The ID of the history associated with the invocations."
    )


class InvocationSerializationView(StrEnum):
    element = "element"
    collection = "collection"


class InvocationSerializationParams(BaseModel):
    """Contains common parameters for customizing model serialization."""

    view: InvocationSerializationView | None = Field(
        default=None,
        title="View",
        description=(
            "The name of the view used to serialize this item. "
            "This will return a predefined set of attributes of the item."
        ),
        examples=["element"],
    )
    step_details: bool = Field(
        default=False,
        title="Include step details",
        description="Include details for individual invocation steps and populate a steps attribute in the resulting dictionary",
    )
    legacy_job_state: bool = Field(
        default=False,
        description="""Populate the invocation step state with the job state instead of the invocation step state.
        This will also produce one step per job in mapping jobs to mimic the older behavior with respect to collections.
        Partially scheduled steps may provide incomplete information and the listed steps outputs
        are not the mapped over step outputs but the individual job outputs.""",
        # TODO: also deprecate on python side, https://github.com/pydantic/pydantic/issues/2255
        json_schema_extra={"deprecated": True},
    )


class CreateInvocationsFromStorePayload(CreateInvocationFromStore, InvocationSerializationParams):
    history_id: DecodedDatabaseIdField = Field(
        default=...,
        title="History ID",
        description="The ID of the history associated with the invocations.",
    )
