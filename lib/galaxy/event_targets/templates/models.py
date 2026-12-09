from typing import (
    Annotated,
    Any,
    Literal,
)

from pydantic import (
    Field,
    RootModel,
)

from galaxy.util.config_templates import (
    EnvironmentDict,
    expand_raw_config,
    MarkdownContent,
    populate_default_variables,
    SecretsDict,
    StrictModel,
    TemplateEnvironmentEntry,
    TemplateExpansion,
    TemplateSecret,
    TemplateVariable,
    TemplateVariableValueType,
    UserDetailsDict,
)

EventTargetTemplateType = Literal["http", "github_dispatch"]

DEFAULT_GITHUB_EVENT_TYPE = "galaxy-workflow-invocation"


class HttpEventTargetTemplateConfiguration(StrictModel):
    """POST each event as JSON to a URL."""

    type: Literal["http"]
    url: str | TemplateExpansion
    # Extra request headers, e.g. an Authorization header built from a secret.
    headers: dict[str, str | TemplateExpansion] | None = None
    # Signs each request with the Standard Webhooks HMAC-SHA256 headers when set.
    signing_secret: str | TemplateExpansion | None = None
    template_start: str | None = None
    template_end: str | None = None


class HttpEventTargetConfiguration(StrictModel):
    type: Literal["http"]
    url: str
    headers: dict[str, str] | None = None
    signing_secret: str | None = None


class GitHubDispatchEventTargetTemplateConfiguration(StrictModel):
    """Send each event as a GitHub repository_dispatch event, which GitHub Actions workflows can react to."""

    type: Literal["github_dispatch"]
    repository: str | TemplateExpansion
    token: str | TemplateExpansion
    event_type: str | TemplateExpansion = DEFAULT_GITHUB_EVENT_TYPE
    template_start: str | None = None
    template_end: str | None = None


class GitHubDispatchEventTargetConfiguration(StrictModel):
    type: Literal["github_dispatch"]
    repository: str
    token: str
    event_type: str = DEFAULT_GITHUB_EVENT_TYPE


EventTargetTemplateConfiguration = Annotated[
    HttpEventTargetTemplateConfiguration | GitHubDispatchEventTargetTemplateConfiguration,
    Field(discriminator="type"),
]
EventTargetConfiguration = Annotated[
    HttpEventTargetConfiguration | GitHubDispatchEventTargetConfiguration,
    Field(discriminator="type"),
]


class EventTargetTemplateBase(StrictModel):
    """Version of EventTargetTemplate we can send to the UI/API.

    The configuration key in the child type may have secrets and isn't exposed over the API.
    """

    id: str
    name: str | None
    description: MarkdownContent | None
    # The UI shows the most recent version, older versions stay in the catalog for existing instances.
    version: int = 0
    # Hidden templates stay in the catalog for existing instances but are not offered for new ones.
    hidden: bool = False
    variables: list[TemplateVariable] | None = None
    secrets: list[TemplateSecret] | None = None


class EventTargetTemplateSummary(EventTargetTemplateBase):
    type: EventTargetTemplateType


class EventTargetTemplate(EventTargetTemplateBase):
    configuration: EventTargetTemplateConfiguration
    environment: list[TemplateEnvironmentEntry] | None = None

    @property
    def type(self) -> EventTargetTemplateType:
        return self.configuration.type


EventTargetTemplateCatalog = RootModel[list[EventTargetTemplate]]


class EventTargetTemplateSummaries(RootModel[list[EventTargetTemplateSummary]]):
    root: list[EventTargetTemplateSummary]


class _ConfigurationRoot(RootModel[EventTargetConfiguration]):
    root: EventTargetConfiguration


def template_to_configuration(
    template: EventTargetTemplate,
    variables: dict[str, TemplateVariableValueType],
    secrets: SecretsDict,
    user_details: UserDetailsDict,
    environment: EnvironmentDict,
    implicit: Any = None,
) -> EventTargetConfiguration:
    """Expand the template's configuration with an instance's variables and secrets."""
    populate_default_variables(template.variables, variables)
    raw_config = expand_raw_config(template.configuration, variables, secrets, user_details, environment)
    return _ConfigurationRoot.model_validate(raw_config).root
