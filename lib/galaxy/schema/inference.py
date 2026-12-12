"""API models for the inference usage Galaxy records per user."""

from datetime import date

from pydantic import Field

from galaxy.schema.fields import EncodedDatabaseIdField
from galaxy.schema.schema import Model


class InferenceTokens(Model):
    requests: int = Field(..., description="Model calls counted.")
    input_tokens: int = Field(..., description="Input (prompt) tokens.")
    output_tokens: int = Field(..., description="Output (completion) tokens, reasoning tokens included.")
    estimated: int = Field(0, description="Model calls whose tokens were estimated because the backend sent none.")


class InferenceSourceUsage(InferenceTokens):
    """A user's inference usage today on all sources together, on one source, or on one model of a source."""

    source: str | None = Field(..., description="The backend the tokens were spent on; null for all sources together.")
    model: str | None = Field(
        None, description="The model on the source, for a model with its own budget; null for the whole source."
    )
    total_tokens: int = Field(..., description="Input and output tokens, as the budgets count them.")
    daily_token_budget: int | None = Field(
        None,
        description="Tokens allowed per UTC day: for all sources the user's own budget (0 when AI is blocked for them), for a source the lowest budget a service on it sets, for a model its budget on the source. Null: none.",
    )
    remaining_tokens: int | None = Field(None, description="Tokens left today under the budget. Null: no budget.")
    budget_percent: float | None = Field(None, description="Percent of the budget used today. Null: no budget.")


class InferenceUsageRecord(InferenceTokens):
    """A user's usage on one UTC day by one plugin or agent, model and source."""

    day: date
    scope: str = Field(..., description="The plugin or agent, e.g. plugin:jupyterlite or agent:router.")
    model: str
    source: str


class InferenceUserUsage(InferenceTokens):
    """One user's usage of one model on one source over a range of days."""

    user_id: EncodedDatabaseIdField
    user_email: str
    model: str
    source: str
