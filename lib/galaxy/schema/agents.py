"""
Pydantic schemas for AI agent responses and requests.
"""

from enum import StrEnum
from typing import (
    Annotated,
    Any,
    Literal,
)
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from galaxy.tool_util_models.user_tool_check import UserToolCheckResult


class ConfidenceLevel(StrEnum):
    """Confidence levels for agent responses."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ActionType(StrEnum):
    """Types of actions agents can suggest."""

    TOOL_RUN = "tool_run"
    SAVE_TOOL = "save_tool"
    CONTACT_SUPPORT = "contact_support"
    VIEW_EXTERNAL = "view_external"
    DOCUMENTATION = "documentation"
    WORKFLOW_IMPORT = "workflow_import"


class ActionSuggestion(BaseModel):
    """Structured suggestion for user action."""

    action_type: ActionType = Field(description="Type of action to take")
    description: str = Field(description="Human-readable description of the action")
    parameters: dict[str, Any] = Field(default_factory=dict, description="Parameters for the action")
    confidence: ConfidenceLevel = Field(description="Confidence in this suggestion")
    priority: int = Field(default=1, description="Priority level (1=high, 2=medium, 3=low)")

    @model_validator(mode="after")
    def validate_parameters(self) -> "ActionSuggestion":
        """Ensure required parameters exist for each action type."""
        if self.action_type == ActionType.TOOL_RUN:
            if not self.parameters.get("tool_id"):
                raise ValueError("TOOL_RUN requires 'tool_id' parameter")
        elif self.action_type == ActionType.SAVE_TOOL:
            if not self.parameters.get("tool_yaml"):
                raise ValueError("SAVE_TOOL requires 'tool_yaml' parameter")
        elif self.action_type == ActionType.VIEW_EXTERNAL:
            if not self.parameters.get("url"):
                raise ValueError("VIEW_EXTERNAL requires 'url' parameter")
        elif self.action_type == ActionType.WORKFLOW_IMPORT:
            if not self.parameters.get("trs_id"):
                raise ValueError("WORKFLOW_IMPORT requires 'trs_id' parameter")
        return self


class SourceCitation(BaseModel):
    """A source an agent drew on, taken from what its tools returned rather than model-written text."""

    title: str = Field(description="Title of the source")
    url: str = Field(description="URL of the source")
    source_type: str = Field(description="Kind of source, e.g. 'gtn_tutorial' or 'gtn_faq'")

    @field_validator("url")
    @classmethod
    def url_must_be_http(cls, url: str) -> str:
        # The client binds this straight into an href, and a forged router handoff can supply it.
        if urlparse(url).scheme.lower() not in ("http", "https"):
            raise ValueError("source url must be http(s)")
        return url


class AgentResponse(BaseModel):
    """Structured response from an AI agent."""

    content: str = Field(description="Main response content")
    confidence: ConfidenceLevel = Field(description="Confidence in the response")
    agent_type: str = Field(description="Type of agent that generated this response")
    suggestions: list[ActionSuggestion] = Field(default_factory=list, description="Actionable suggestions")
    sources: list[SourceCitation] = Field(default_factory=list, description="Verified sources behind the response")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Additional metadata")
    reasoning: str | None = Field(default=None, description="Explanation of the agent's reasoning")


class AgentQueryRequest(BaseModel):
    """Request to query an AI agent.

    DEPRECATED: Use /api/chat instead for new integrations.
    """

    query: str = Field(description="The user's question or request")
    agent_type: str = Field(default="auto", description="Preferred agent type ('auto' for routing)")
    context: dict[str, Any] = Field(default_factory=dict, description="Additional context for the query")


class AgentQueryResponse(BaseModel):
    """Response from an AI agent query.

    DEPRECATED: Use /api/chat instead for new integrations.
    """

    response: AgentResponse = Field(description="The agent's response")
    processing_time: float | None = Field(default=None, description="Time taken to process the query in seconds")


class AvailableAgent(BaseModel):
    """Information about an available agent."""

    agent_type: str = Field(description="Unique identifier for the agent")
    name: str = Field(description="Human-readable name")
    description: str = Field(description="Description of the agent's capabilities")
    enabled: bool = Field(description="Whether the agent is currently enabled")
    model: str | None = Field(default=None, description="LLM model used by the agent")
    specialties: list[str] = Field(default_factory=list, description="Areas of specialization")


class AgentListResponse(BaseModel):
    """Response listing available agents."""

    agents: list[AvailableAgent] = Field(description="List of available agents")
    total_count: int = Field(description="Total number of agents")


class RoutingDecision(BaseModel):
    """Decision made by the router agent."""

    primary_agent: str = Field(description="Primary agent to handle the query")
    secondary_agents: list[str] = Field(default_factory=list, description="Additional agents that might help")
    complexity: str = Field(description="Query complexity assessment")
    confidence: ConfidenceLevel = Field(description="Confidence in the routing decision")
    reasoning: str = Field(description="Explanation for the routing choice")
    direct_response: str = Field(default="", description="Direct response if routing is not needed")


class ErrorAnalysisRequest(BaseModel):
    """Request for error analysis."""

    query: str = Field(description="Description of the error or problem")
    job_id: int | None = Field(default=None, description="Galaxy job ID associated with the error")
    error_text: str | None = Field(default=None, description="Specific error message text")
    tool_id: str | None = Field(default=None, description="Tool that caused the error")


class ErrorCategory(BaseModel):
    """Classification of error types."""

    category: str = Field(description="Main error category")
    subcategory: str | None = Field(default=None, description="More specific error subcategory")
    severity: str = Field(description="Error severity level")


class ErrorAnalysisResponse(BaseModel):
    """Response from error analysis."""

    error_category: ErrorCategory = Field(description="Classification of the error")
    likely_cause: str = Field(description="Most probable cause of the error")
    solution_steps: list[str] = Field(description="Step-by-step solution")
    alternative_approaches: list[str] = Field(default_factory=list, description="Alternative solutions")
    confidence: ConfidenceLevel = Field(description="Confidence in the analysis")
    related_documentation: list[str] = Field(default_factory=list, description="Relevant documentation links")
    requires_admin: bool = Field(default=False, description="Whether admin intervention is needed")


class DatasetAnalysisRequest(BaseModel):
    """Request for dataset quality analysis."""

    dataset_id: str = Field(description="Galaxy dataset identifier")
    analysis_type: str = Field(default="comprehensive", description="Type of analysis to perform")
    focus_areas: list[str] = Field(default_factory=list, description="Specific areas to focus on")


class QualityIssue(BaseModel):
    """Description of a data quality issue."""

    issue_type: str = Field(description="Type of quality issue")
    severity: str = Field(description="Severity level")
    description: str = Field(description="Detailed description of the issue")
    suggested_fix: str = Field(description="Recommended solution")
    affected_records: int | None = Field(default=None, description="Number of affected records")


class DatasetAnalysisResponse(BaseModel):
    """Response from dataset quality analysis."""

    quality_score: float = Field(description="Overall quality score (0.0 to 1.0)")
    issues_found: list[QualityIssue] = Field(description="List of quality issues detected")
    recommendations: list[str] = Field(description="General recommendations for improvement")
    preprocessing_steps: list[str] = Field(description="Suggested preprocessing steps")
    confidence: ConfidenceLevel = Field(description="Confidence in the analysis")


class WorkflowOptimizationRequest(BaseModel):
    """Request for workflow optimization."""

    workflow_id: str | None = Field(default=None, description="Galaxy workflow identifier")
    workflow_structure: dict[str, Any] | None = Field(default=None, description="Workflow structure data")
    performance_goals: list[str] = Field(default_factory=list, description="Optimization goals")


class OptimizationSuggestion(BaseModel):
    """Suggestion for workflow optimization."""

    suggestion_type: str = Field(description="Type of optimization")
    description: str = Field(description="Detailed description of the suggestion")
    expected_benefit: str = Field(description="Expected improvement")
    implementation_difficulty: str = Field(description="Difficulty level to implement")
    priority: int = Field(description="Priority level")


class WorkflowOptimizationResponse(BaseModel):
    """Response from workflow optimization analysis."""

    optimization_suggestions: list[OptimizationSuggestion] = Field(description="List of optimization suggestions")
    performance_improvements: list[str] = Field(description="Expected performance improvements")
    bottlenecks_identified: list[str] = Field(description="Identified bottlenecks")
    estimated_time_savings: str | None = Field(default=None, description="Estimated time savings")
    confidence: ConfidenceLevel = Field(description="Confidence in the analysis")


class AgentMetrics(BaseModel):
    """Metrics for agent performance monitoring."""

    agent_type: str = Field(description="Type of agent")
    total_queries: int = Field(description="Total number of queries processed")
    success_rate: float = Field(description="Success rate (0.0 to 1.0)")
    average_response_time: float = Field(description="Average response time in seconds")
    confidence_distribution: dict[str, int] = Field(description="Distribution of confidence levels")
    last_update: str = Field(description="Last update timestamp")


class AgentStatus(BaseModel):
    """Current status of an agent."""

    agent_type: str = Field(description="Type of agent")
    enabled: bool = Field(description="Whether the agent is enabled")
    health_status: str = Field(description="Health status (healthy, degraded, unavailable)")
    last_response_time: float | None = Field(default=None, description="Last response time in seconds")
    error_rate: float = Field(description="Recent error rate")
    model_info: dict[str, Any] = Field(default_factory=dict, description="Information about the underlying model")


class SystemStatus(BaseModel):
    """Overall system status for all agents."""

    total_agents: int = Field(description="Total number of registered agents")
    healthy_agents: int = Field(description="Number of healthy agents")
    agent_statuses: list[AgentStatus] = Field(description="Status of each agent")
    system_health: str = Field(description="Overall system health")
    last_check: str = Field(description="Last health check timestamp")


class WorkflowReportResponse(BaseModel):
    """Response from the workflow report generation agent."""

    report: str = Field(description="Generated markdown report for the workflow")
    total_tokens: int | None = Field(default=None, description="Total tokens consumed by the generation")
    model: str | None = Field(default=None, description="LLM model used to generate the report")


class TextReplacement(BaseModel):
    """One exact replacement in the source text.

    Every replacement in a batch is located in the source as it was given, not in
    the text left by the other replacements, and all of them are applied together.
    """

    old_text: str = Field(
        description=(
            "The text to replace, copied character for character from the source, including "
            "indentation and line breaks. It must occur exactly once in the source: include enough "
            "surrounding lines to make it unique. It must not be empty and must not overlap the "
            "old_text of another replacement."
        )
    )
    new_text: str = Field(
        description=(
            "The text that takes the place of old_text. It must differ from old_text. Use an empty "
            "string to delete old_text. To insert text, put a neighbouring line in old_text and "
            "repeat it here together with the new lines."
        )
    )
    reason: str = Field(default="", description="A short phrase saying why this replacement is needed.")


TextReplacementFailureKind = Literal["empty_anchor", "no_op", "not_found", "ambiguous", "overlap"]


class TextReplacementFailure(BaseModel):
    """Why one replacement in a batch could not be applied."""

    index: int = Field(description="0-based position of the replacement in the batch")
    kind: TextReplacementFailureKind = Field(description="Which rule the replacement broke")
    message: str = Field(description="One sentence saying what is wrong, usable as is in a retry prompt")
    occurrences: int | None = Field(
        default=None,
        description="How often old_text occurs in the source: 0 for not_found, 2 or more for ambiguous, otherwise null",
    )
    conflicts_with: int | None = Field(
        default=None,
        description="For overlap, the index of the earlier replacement this one collides with; otherwise null",
    )


# Limits on a request to edit a user-defined tool and on the model's answer to it.
CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS = 4_000
# The same number as the cap on tool text the server will read as YAML.
CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS = 100_000
CUSTOM_TOOL_EDIT_MAX_MARKERS = 50
CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS = 500
CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS = 8_000
CUSTOM_TOOL_EDIT_MAX_EDITS = 40
CUSTOM_TOOL_EDIT_MAX_EDIT_CHARS = 20_000
CUSTOM_TOOL_EDIT_MAX_SUMMARY_CHARS = 2_000
CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS = 3
CUSTOM_TOOL_EDIT_DEADLINE_SECONDS = 180.0


class CustomToolEditMarker(BaseModel):
    """A problem the editor is showing on the tool source."""

    message: str = Field(
        description=(
            f"What the editor reports. Only the first {CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS} characters are kept."
        )
    )
    severity: Literal["error", "warning", "info", "hint"] = Field(default="error", description="How serious it is")
    start_line: int = Field(ge=1, description="1-based line in the source where the problem starts")
    start_column: int = Field(default=1, ge=1, description="1-based column where the problem starts")
    end_line: int | None = Field(default=None, description="1-based line where the problem ends, when known")
    end_column: int | None = Field(default=None, description="1-based column where the problem ends, when known")

    @field_validator("message")
    @classmethod
    def _keep_the_start(cls, message: str) -> str:
        return message[:CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS]


class CustomToolEditRequest(BaseModel):
    """A request to change the source of a user-defined tool."""

    instruction: str = Field(
        min_length=1,
        max_length=CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS,
        description="What to change, in the user's words. It cannot be blank.",
    )
    source: str = Field(
        max_length=CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS,
        description="The tool source as text, exactly as it is in the editor. It does not have to be valid.",
    )
    markers: list[CustomToolEditMarker] = Field(
        default_factory=list,
        description=(
            "Problems the editor is showing on the source. They are passed to the model as a hint and are "
            f"not trusted. Only the first {CUSTOM_TOOL_EDIT_MAX_MARKERS} are kept."
        ),
    )
    run_error: str | None = Field(
        default=None,
        description=(
            "Output of a failed run of the tool, when there is one. Only the last "
            f"{CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS} characters are kept."
        ),
    )

    @field_validator("instruction")
    @classmethod
    def _refuse_a_blank_instruction(cls, instruction: str) -> str:
        if not instruction.strip():
            raise ValueError("instruction must not be blank")
        return instruction

    @field_validator("markers", mode="before")
    @classmethod
    def _keep_the_first_markers(cls, markers: Any) -> Any:
        # Cut before the entries are validated, so a long list costs nothing past the cap.
        if isinstance(markers, list):
            return markers[:CUSTOM_TOOL_EDIT_MAX_MARKERS]
        return markers

    @field_validator("run_error")
    @classmethod
    def _keep_the_tail(cls, run_error: str | None) -> str | None:
        if run_error is None or not run_error.strip():
            return None
        # The end of a failed run's output is where the error is.
        return run_error[-CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS:]


CustomToolEditChange = Literal["changed", "unchanged", "unknown"]


class CustomToolEditChanges(BaseModel):
    """Whether a proposal touches the parts of a tool that decide what it runs.

    Worked out from the parsed source before and after the edits, never from the model's summary. Every
    field is ``unknown`` when either of the two could not be read as a mapping.
    """

    container: CustomToolEditChange = Field(description="Whether the container image differs")
    shell_command: CustomToolEditChange = Field(description="Whether the shell command differs")
    scripts: CustomToolEditChange = Field(
        description="Whether any configfiles entry was added, removed, renamed or given other content"
    )


ContainerVerification = Literal["unchanged", "verified", "not_verified", "unverifiable", "unknown"]


# An answer is always sent whole, so its schema lists every field as present. Without this the
# field that tells the three answers apart is optional in the schema, and no reader of it can rely on it.
_SENT_WHOLE = ConfigDict(json_schema_serialization_defaults_required=True)


class CustomToolEditProposal(BaseModel):
    """An edited tool source for the user to review, with what the server checked about it."""

    model_config = _SENT_WHOLE

    outcome: Literal["proposal"] = "proposal"
    proposed_source: str = Field(
        description=(
            "The source with the edits applied, with LF line endings. It is the edited text itself and is "
            "never written out again from a parsed form, so comments and layout outside the edits are kept."
        )
    )
    edits: list[TextReplacement] = Field(description="The replacements that were applied, each with its reason")
    summary: str = Field(description="The model's own account of what it changed")
    status: Literal["checked", "has_problems"] = Field(
        description=(
            "`checked` when the proposed source passed every check and none was left out. `has_problems` "
            "otherwise, which is only sent when the source in the request had problems of its own."
        )
    )
    check: UserToolCheckResult = Field(
        description=(
            "The problems found in the proposed source and the checks that did not run, including the check "
            "that every script the command runs by name is created by the tool."
        )
    )
    container_verification: ContainerVerification = Field(
        description=(
            "`unchanged`: the edits left the container alone. `verified`: the new image tag was looked up and "
            "exists. `not_verified`: the image changed and no lookup was made. `unverifiable`: the lookup gave "
            "no answer. `unknown`: the source could not be read before or after the edits."
        )
    )
    container_note: str | None = Field(default=None, description="More about the container, when there is any")
    representation: dict[str, Any] | None = Field(
        description=(
            "The proposed source as the server read and checked it, or null when it does not hold a mapping. "
            "If the same text reads differently on the client, the checks reported here are not about what "
            "the client would save."
        )
    )
    changes: CustomToolEditChanges = Field(description="Which sensitive parts of the tool the edits touch")
    model_calls: int = Field(
        ge=1, le=CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS, description="How many requests to the model this answer took"
    )


class CustomToolEditNoChange(BaseModel):
    """The model proposed nothing, or its edits left the source as it was."""

    model_config = _SENT_WHOLE

    outcome: Literal["no_change"] = "no_change"
    summary: str = Field(description="The model's own account of why nothing changes")
    model_calls: int = Field(
        ge=0, le=CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS, description="How many requests to the model this answer took"
    )


class CustomToolEditFailure(BaseModel):
    """No proposal could be made. The source in the request is untouched."""

    model_config = _SENT_WHOLE

    outcome: Literal["failure"] = "failure"
    reason: Literal["apply", "check", "container", "model", "deadline"] = Field(
        description=(
            "`apply`: the edits could not be located in the source. `check`: the edited source failed a check "
            "it had to pass. `container`: the edits moved the tool to a container that is not allowed or does "
            "not exist. `model`: the model gave no usable answer. `deadline`: the request ran out of time."
        )
    )
    message: str = Field(description="One sentence saying what went wrong")
    errors: list[str] = Field(default_factory=list, description="The details behind the message, one per entry")
    apply_failures: list[TextReplacementFailure] = Field(
        default_factory=list, description="For `apply`, each replacement that could not be applied"
    )
    check: UserToolCheckResult | None = Field(
        default=None, description="What checking the edited source found, when the edits could be applied"
    )
    model_calls: int = Field(
        ge=0, le=CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS, description="How many requests to the model this answer took"
    )


CustomToolEditResponse = Annotated[
    CustomToolEditProposal | CustomToolEditNoChange | CustomToolEditFailure,
    Field(discriminator="outcome"),
]
