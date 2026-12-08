import re
import unicodedata
from datetime import datetime
from enum import StrEnum
from typing import (
    Annotated,
    Any,
    Generic,
    Literal,
    Union,
)

from pydantic import (
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    PlainSerializer,
    RootModel,
)

from galaxy.schema.fields import (
    DecodedDatabaseIdField,
    EncodedDatabaseIdField,
)
from galaxy.schema.generics import (
    DatabaseIdT,
    GenericModel,
    PatchGenericPickle,
)
from galaxy.schema.schema import Model
from galaxy.schema.storage_operations import StorageOperationRunState
from galaxy.schema.types import (
    AbsoluteOrRelativeUrl,
    OffsetNaiveDatetime,
)


class NotificationVariant(StrEnum):
    """The notification variant communicates the intent or relevance of the notification."""

    info = "info"
    warning = "warning"
    urgent = "urgent"


# Register a new category by adding it to the corresponding Enum:
# - NotificationCategory: these notification categories will be always received by the user.
# - OptionalNotificationCategory: these notifications can be opt-out by the user.
# Then register the content model further down below.


class MandatoryNotificationCategory(StrEnum):
    """These notification categories cannot be opt-out by the user.

    The user will always receive notifications from these categories.
    """

    broadcast = "broadcast"


class PersonalNotificationCategory(StrEnum):
    """These notification categories can be opt-out by the user and will be
    displayed in the notification preferences.
    """

    message = "message"
    new_shared_item = "new_shared_item"
    storage_operation = "storage_operation"
    tool_installation_request = "tool_installation_request"
    workflow_execution_completed = "workflow_execution_completed"
    tool_execution_completed = "tool_execution_completed"
    history_janitor = "history_janitor"


NotificationCategory = MandatoryNotificationCategory | PersonalNotificationCategory


class MessageNotificationContentBase(Model):
    subject: str = Field(..., title="Subject", description="The subject of the notification.")
    message: str = Field(..., title="Message", description="The message of the notification (supports Markdown).")


class ActionLink(Model):
    """An action link to be displayed in the notification as a button."""

    action_name: str = Field(..., title="Action name", description="The name of the action, will be the button title.")
    link: AbsoluteOrRelativeUrl = Field(
        ..., title="Link", description="The link to be opened when the button is clicked."
    )
    target: Literal["_self", "_blank"] = Field(
        "_self", title="Target", description="Open the link in the current tab or a new tab."
    )


# Create the corresponding model for the registered category below and
# add it to AnyNotificationContent Union.


class BroadcastNotificationContent(MessageNotificationContentBase):
    category: Literal[MandatoryNotificationCategory.broadcast] = MandatoryNotificationCategory.broadcast
    action_links: list[ActionLink] | None = Field(
        None,
        title="Action links",
        description="The optional action links (buttons) to be displayed in the notification.",
    )


class MessageNotificationContent(MessageNotificationContentBase):
    category: Literal[PersonalNotificationCategory.message] = PersonalNotificationCategory.message


class RunNotificationContent(MessageNotificationContentBase):
    event: Literal["needs_attention", "completed"] = "completed"


class WorkflowCompletionNotificationContent(RunNotificationContent):
    # These IDs are encoded before storage. Keep them as strings to avoid encoding
    # them again when the notification is read through the API.
    invocation_id: str | None = Field(default=None, description="The encoded workflow invocation ID.")
    category: Literal[PersonalNotificationCategory.workflow_execution_completed] = (
        PersonalNotificationCategory.workflow_execution_completed
    )


class ToolCompletionNotificationContent(RunNotificationContent):
    job_id: str | None = Field(default=None, description="The encoded job ID for a single tool execution.")
    implicit_collection_jobs_id: str | None = Field(
        default=None, description="The encoded job group ID for a collection map-over."
    )
    category: Literal[PersonalNotificationCategory.tool_execution_completed] = (
        PersonalNotificationCategory.tool_execution_completed
    )


SharableItemType = Literal[
    "history",
    "workflow",
    "visualization",
    "page",
]


class NewSharedItemNotificationContent(Model):
    category: Literal[PersonalNotificationCategory.new_shared_item] = PersonalNotificationCategory.new_shared_item
    item_type: SharableItemType = Field(..., title="Item type", description="The type of the shared item.")
    item_name: str = Field(..., title="Item name", description="The name of the shared item.")
    owner_name: str = Field(..., title="Owner name", description="The name of the owner of the shared item.")
    slug: str = Field(..., title="Slug", description="The slug of the shared item. Used for the link to the item.")


class StorageOperationNotificationContent(MessageNotificationContentBase):
    category: Literal[PersonalNotificationCategory.storage_operation] = PersonalNotificationCategory.storage_operation
    history_id: EncodedDatabaseIdField = Field(..., title="History ID", description="The encoded history ID.")
    run_id: EncodedDatabaseIdField = Field(..., title="Run ID", description="The encoded storage operation run ID.")
    run_url: AbsoluteOrRelativeUrl = Field(
        ...,
        title="Run URL",
        description="Absolute or relative URL to the storage operation run status view.",
    )
    mode: str = Field(..., title="Mode", description="Storage operation mode.")
    state: StorageOperationRunState = Field(
        ...,
        title="State",
        description="The current state of the storage operation run when this notification was generated.",
    )
    total_count: int = Field(..., title="Total Count", description="Total datasets in the run.")
    succeeded_count: int = Field(default=0, title="Succeeded Count", description="Succeeded datasets count.")
    failed_count: int = Field(default=0, title="Failed Count", description="Failed datasets count.")
    skipped_count: int = Field(default=0, title="Skipped Count", description="Skipped datasets count.")


HistoryJanitorMessageKind = Literal["notice", "warning", "reminder", "deleted"]
# Notification content is stored with a python-mode dump, so dates must serialize to
# ISO strings in every mode, not only in JSON mode.
IsoDatetime = Annotated[datetime, PlainSerializer(lambda value: value.isoformat(), return_type=str)]


class HistoryJanitorHistoryItem(Model):
    """A history listed in a History Janitor message."""

    id: str = Field(..., title="History ID", description="The encoded history ID.")
    name: str = Field(..., title="Name", description="The name of the history.")
    update_time: IsoDatetime = Field(..., title="Last updated", description="When the history was last updated.")
    size: int = Field(0, title="Size", description="The size of the history in bytes.")
    scheduled_date: IsoDatetime | None = Field(
        None,
        title="Scheduled date",
        description=(
            "For warnings and reminders, the history is deleted on or after this date. "
            "For deleted histories, it is purged on or after this date."
        ),
    )


class HistoryJanitorNotificationContent(Model):
    """A History Janitor message: a stale-history notice, a deletion warning or reminder, or a deletion notice."""

    category: Literal[PersonalNotificationCategory.history_janitor] = PersonalNotificationCategory.history_janitor
    kind: HistoryJanitorMessageKind = Field(..., title="Kind", description="Which janitor message this is.")
    stale_days: int = Field(..., title="Stale days", description="Days without updates after which a history is stale.")
    histories: list[HistoryJanitorHistoryItem] = Field(
        ..., title="Histories", description="The histories this message is about."
    )
    notice_message: str | None = Field(
        None, title="Notice message", description="Optional text from the administrators (Markdown)."
    )
    help_url: str | None = Field(None, title="Help URL", description="Optional link to more information.")


# Tool-request fields are raw user input that ends up in emails (including the
# subject header) and notification cards. Control characters would allow forging
# extra lines in the plain-text emails or break SMTP header construction, and
# whitespace-only values would defeat the "must have an identifier" invariant,
# so all free-text fields are normalized on validation.
# C0/C1 controls and DEL, plus the Unicode line/paragraph separators, all of
# which can start a new line in Unicode-aware renderers.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_CONTROL_CHARS_EXCEPT_NEWLINE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]+")
# NEL and the Unicode line/paragraph separators, normalized to \n in multiline fields.
_UNICODE_LINE_BREAKS = re.compile(r"[\x85\u2028\u2029]")


def _strip_format_chars(value: str) -> str:
    """Drop every Unicode format character (general category ``Cf``).

    That class holds the zero-width characters that would render blank labels,
    the bidi embedding/override/isolate controls and marks (U+202A-U+202E,
    U+2066-U+2069, U+200E/U+200F, U+061C) that can visually reverse rendered
    text (RTL spoofing), invisible operators, and Unicode tag characters.
    Filtering on the category rather than an enumerated list closes the whole
    class. Line breaks are ``Cc``, so multiline handling is unaffected.
    """
    return "".join(c for c in value if unicodedata.category(c) != "Cf")


def _sanitize_single_line(value: str | None) -> str | None:
    """Collapse control characters (including any line break) and trim; empty becomes None."""
    if value is None:
        return None
    value = _CONTROL_CHARS.sub(" ", value)
    value = _strip_format_chars(value)
    return value.strip() or None


def _sanitize_multiline(value: str | None) -> str | None:
    """Normalize all line-break forms to newlines, drop other control characters, and trim; empty becomes None."""
    if value is None:
        return None
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = _UNICODE_LINE_BREAKS.sub("\n", value)
    value = _CONTROL_CHARS_EXCEPT_NEWLINE.sub(" ", value)
    value = _strip_format_chars(value)
    return value.strip() or None


class RequestedTool(Model):
    """A single requested tool in a tool installation request.

    This is the per-item model: each entry describes one tool. An installation
    request submits an array of these, wrapped by
    :class:`ToolInstallationRequestNotificationContent` which carries the
    request-level metadata. All fields are sanitized on validation: control
    characters are collapsed and whitespace-only values become ``None``.
    """

    name: str | None = Field(
        None,
        max_length=255,
        title="Tool name",
        description="The human-readable name of the tool, if known.",
    )
    tool_shed_id: str | None = Field(
        None,
        max_length=255,
        title="Tool shed ID",
        description="The fully qualified tool shed repository ID "
        "(e.g. ``toolshed.g2.bx.psu.edu/repos/devteam/bwa``), if known.",
    )
    tool_url: str | None = Field(
        None,
        max_length=2048,
        title="Tool URL",
        description="Homepage or repository URL for the requested tool. Must be an http(s) URL.",
    )
    requested_version: str | None = Field(
        None, max_length=255, title="Requested version", description="The version of the tool being requested, if any."
    )
    description: str | None = Field(
        None,
        max_length=5000,
        title="Description",
        description="Short description of the tool and its scientific use case.",
    )
    scientific_domain: str | None = Field(
        None, max_length=255, title="Scientific domain", description="The scientific domain for the requested tool."
    )

    # mode="before" so the max_length bounds apply to the sanitized value
    # (e.g. CRLF text that fits after normalization is not rejected).
    @field_validator("name", "tool_shed_id", "tool_url", "requested_version", "scientific_domain", mode="before")
    @classmethod
    def _sanitize_single_line_fields(cls, value: Any) -> Any:
        return _sanitize_single_line(value) if isinstance(value, str) else value

    @field_validator("description", mode="before")
    @classmethod
    def _sanitize_description(cls, value: Any) -> Any:
        return _sanitize_multiline(value) if isinstance(value, str) else value

    @field_validator("tool_url", mode="after")
    @classmethod
    def _tool_url_must_be_http(cls, value: str | None) -> str | None:
        # Scheme is case-insensitive per RFC 3986.
        if value and not value.lower().startswith(("http://", "https://")):
            raise ValueError("tool_url must be an http(s) URL")
        return value

    @model_validator(mode="after")
    def _has_identifier(self) -> "RequestedTool":
        # A requested tool must be identifiable somehow: a name, a shed id, or a URL.
        # Sanitization has already turned whitespace-only values into None.
        if not (self.name or self.tool_shed_id or self.tool_url):
            raise ValueError("a requested tool must provide at least one of name, tool_shed_id, or tool_url")
        return self


class ToolInstallationRequestCreateContent(Model):
    """A tool installation request as a user submits it.

    The requested ``tools`` plus request-level context: the workflow that needs
    them and any remarks for the admins.
    """

    category: Literal[PersonalNotificationCategory.tool_installation_request] = (
        PersonalNotificationCategory.tool_installation_request
    )
    tools: list[RequestedTool] = Field(
        ...,
        min_length=1,
        max_length=50,
        title="Requested tools",
        description="The tools being requested. Each entry describes a single tool.",
    )
    workflow_id: str | None = Field(
        None,
        max_length=255,
        title="Workflow ID",
        description="Encoded ID of the workflow requiring these tools, if applicable.",
    )
    additional_remarks: str | None = Field(
        None,
        max_length=5000,
        title="Additional remarks",
        description="Any additional information or context for the request.",
    )

    @field_validator("workflow_id", mode="before")
    @classmethod
    def _sanitize_workflow_id(cls, value: Any) -> Any:
        return _sanitize_single_line(value) if isinstance(value, str) else value

    @field_validator("additional_remarks", mode="before")
    @classmethod
    def _sanitize_additional_remarks(cls, value: Any) -> Any:
        return _sanitize_multiline(value) if isinstance(value, str) else value


class ToolInstallationRequestNotificationContent(ToolInstallationRequestCreateContent):
    """A tool installation request as delivered to its recipients.

    Adds ``requester_email``, taken from the authenticated submitter, so the
    admin's notification card can name and contact the requester.
    """

    requester_email: str | None = Field(
        None,
        title="Requester email",
        description="Email address of the user who made the request.",
    )


class StoredToolInstallationRequestContent(ToolInstallationRequestNotificationContent):
    """A tool installation request as persisted.

    ``is_confirmation`` selects the confirmation email template for the
    submitter's copy; ``workflow_name`` is the referenced workflow's name at
    submission time, so rendering needs no database lookup.
    """

    is_confirmation: bool = False
    workflow_name: str | None = None

    @field_validator("workflow_name", mode="before")
    @classmethod
    def _sanitize_workflow_name(cls, value: Any) -> Any:
        return _sanitize_single_line(value) if isinstance(value, str) else value


NotificationContentField = Field(
    default=...,
    discriminator="category",
    title="Content",
    description="The content of the notification. The structure depends on the category.",
)

# Content models shared verbatim between the response and create unions; the
# two unions below differ only in the tool-installation-request entry.
_CommonUserNotificationContent = (
    MessageNotificationContent
    | NewSharedItemNotificationContent
    | StorageOperationNotificationContent
    | WorkflowCompletionNotificationContent
    | ToolCompletionNotificationContent
    | HistoryJanitorNotificationContent
)

AnyUserNotificationContent = Annotated[
    _CommonUserNotificationContent | ToolInstallationRequestNotificationContent,
    NotificationContentField,
]

AnyNotificationContent = Annotated[
    AnyUserNotificationContent | BroadcastNotificationContent,
    NotificationContentField,
]

# Server-side content union for stored notifications. Same as
# ``AnyNotificationContent`` except the tool-installation-request entry is the
# stored model with its server-only fields. Never used in a response model.
AnyInternalNotificationContent = Annotated[
    _CommonUserNotificationContent | StoredToolInstallationRequestContent | BroadcastNotificationContent,
    NotificationContentField,
]

# Request-side content union. Same as ``AnyNotificationContent`` except the
# tool-installation-request entry uses the create-only model, which omits the
# server-stamped ``requester_email`` so clients cannot set it and it stays out
# of the POST request schema.
AnyUserNotificationCreateContent = Annotated[
    _CommonUserNotificationContent | ToolInstallationRequestCreateContent,
    NotificationContentField,
]

AnyNotificationCreateContent = Annotated[
    AnyUserNotificationCreateContent | BroadcastNotificationContent,
    NotificationContentField,
]


NotificationIdField = Field(
    ...,
    title="ID",
    description="The encoded ID of the notification.",
)

NotificationSourceField = Field(
    ...,
    title="Source",
    description="The source of the notification. Represents the agent that created the notification. E.g. 'galaxy' or 'admin'.",
)

NotificationCategoryField = Field(
    ...,
    title="Category",
    description="The category of the notification. Represents the type of the notification. E.g. 'message' or 'new_shared_item'.",
)

NotificationVariantField = Field(
    ...,
    title="Variant",
    description="The variant of the notification. Represents the intent or relevance of the notification. E.g. 'info' or 'urgent'.",
)

NotificationCreateTimeField = Field(
    ...,
    title="Create time",
    description="The time when the notification was created.",
)

NotificationUpdateTimeField = Field(
    ...,
    title="Update time",
    description="The time when the notification was last updated.",
)

NotificationPublicationTimeField = Field(
    ...,
    title="Publication time",
    description="The time when the notification was published. Notifications can be created and then published at a later time.",
)

NotificationExpirationTimeField = Field(
    None,
    title="Expiration time",
    description="The time when the notification will expire. If not set, the notification will never expire. Expired notifications will be permanently deleted.",
)


class NotificationResponse(Model):
    """Basic common fields for all notification responses."""

    id: EncodedDatabaseIdField = NotificationIdField
    source: str = NotificationSourceField
    category: NotificationCategory = NotificationCategoryField
    variant: NotificationVariant = NotificationVariantField
    create_time: datetime = NotificationCreateTimeField
    update_time: datetime = NotificationUpdateTimeField
    publication_time: datetime = NotificationPublicationTimeField
    expiration_time: datetime | None = NotificationExpirationTimeField
    content: AnyNotificationContent
    model_config = ConfigDict(from_attributes=True)


class UserNotificationResponse(NotificationResponse):
    """A notification response specific to the user."""

    category: PersonalNotificationCategory = NotificationCategoryField
    content: AnyUserNotificationContent
    seen_time: datetime | None = Field(
        None,
        title="Seen time",
        description="The time when the notification was seen by the user. If not set, the notification was not seen yet.",
    )
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether the notification is marked as deleted by the user. Deleted notifications don't show up in the notification list.",
    )


class BroadcastNotificationResponse(NotificationResponse):
    """A notification response specific for broadcasting."""

    category: Literal[MandatoryNotificationCategory.broadcast] = MandatoryNotificationCategory.broadcast
    content: BroadcastNotificationContent


class UserNotificationListResponse(RootModel):
    """A list of user notifications."""

    root: list[UserNotificationResponse]


class BroadcastNotificationListResponse(RootModel):
    """A list of broadcast notifications."""

    root: list[BroadcastNotificationResponse]


class NotificationStatusSummary(Model):
    """A summary of the notification status for a user. Contains only updates since a particular timestamp."""

    total_unread_count: int = Field(
        ..., title="Total unread count", description="The total number of unread notifications for the user."
    )
    notifications: list[UserNotificationResponse] = Field(
        ..., title="Notifications", description="The list of updated notifications for the user."
    )
    broadcasts: list[BroadcastNotificationResponse] = Field(
        ..., title="Broadcasts", description="The list of updated broadcasts."
    )


class NotificationCreateData(Model):
    """Basic common fields for all notification create requests."""

    source: str = NotificationSourceField
    category: NotificationCategory = NotificationCategoryField
    variant: NotificationVariant = NotificationVariantField
    content: AnyNotificationCreateContent
    publication_time: OffsetNaiveDatetime | None = Field(
        None,
        title="Publication time",
        description="The time when the notification should be published. Notifications can be created and then scheduled to be published at a later time.",
    )
    expiration_time: OffsetNaiveDatetime | None = Field(
        None,
        title="Expiration time",
        description="The time when the notification should expire. By default it will expire after 6 months. Expired notifications will be permanently deleted.",
    )

    @model_validator(mode="after")
    def _content_matches_category(self) -> "NotificationCreateData":
        # The content union is discriminated by its own category field; a
        # notification whose envelope category disagrees with it would render
        # and dispatch incorrectly, so reject it at validation time.
        if self.content.category != self.category:
            raise ValueError("The content category does not match the notification category.")
        return self


class InternalNotificationCreateData(NotificationCreateData):
    """Internal variant of :class:`NotificationCreateData` for server-built notifications.

    ``content`` is the stored content union instead of the client-submittable
    create union, so server-stamped content models (e.g. a tool installation
    request carrying ``requester_email`` and ``is_confirmation``) survive typed
    serialization round-trips such as the Celery task dispatch. This model
    never appears in the API schema; clients submit
    :class:`NotificationCreateData` instead.
    """

    content: AnyInternalNotificationContent


class GenericNotificationRecipients(GenericModel, Generic[DatabaseIdT], PatchGenericPickle):
    """The recipients of a notification. Can be a combination of users, groups and roles."""

    user_ids: list[DatabaseIdT] = Field(
        default=[],
        title="User IDs",
        description="The list of encoded user IDs of the users that should receive the notification.",
    )
    group_ids: list[DatabaseIdT] = Field(
        default=[],
        title="Group IDs",
        description="The list of encoded group IDs of the groups that should receive the notification.",
    )
    role_ids: list[DatabaseIdT] = Field(
        default=[],
        title="Role IDs",
        description="The list of encoded role IDs of the roles that should receive the notification.",
    )


class GenericNotificationCreate(GenericModel, Generic[DatabaseIdT]):
    """Contains the recipients and the notification to create."""

    recipients: GenericNotificationRecipients[DatabaseIdT] = Field(
        ...,
        title="Recipients",
        description="The recipients of the notification. Can be a combination of users, groups and roles.",
    )
    notification: NotificationCreateData = Field(
        ...,
        title="Notification",
        description="The notification to create. The structure depends on the category.",
    )


class NotificationCreateRequest(GenericNotificationCreate[int]):
    notification: InternalNotificationCreateData = Field(
        ...,
        title="Notification",
        description="The notification to create. The structure depends on the category.",
    )
    galaxy_url: str | None = Field(
        None,
        title="Galaxy URL",
        description="The URL of the Galaxy instance. Used to generate links in the notification content.",
    )
    dispatch_now: bool = Field(
        False,
        title="Dispatch now",
        description=(
            "Whether to deliver the notification through the other channels (e.g. email) right after it is created,"
            " instead of with the next run of the pending notifications dispatcher."
        ),
    )


NotificationRecipients = GenericNotificationRecipients[int]


NotificationCreateRequestBody = GenericNotificationCreate[DecodedDatabaseIdField]


class BroadcastNotificationCreateRequest(NotificationCreateData):
    """A notification create request specific for broadcasting."""

    category: Literal[MandatoryNotificationCategory.broadcast] = MandatoryNotificationCategory.broadcast
    content: BroadcastNotificationContent = Field(
        ...,
        title="Content",
        description="The content of the broadcast notification. Broadcast notifications are displayed prominently to all users and can contain action links to redirect the user to a specific page.",
    )


class NotificationCreatedResponse(Model):
    total_notifications_sent: int = Field(
        ...,
        title="Total notifications sent",
        description="The total number of notifications that were sent to the recipients.",
    )
    notification: NotificationResponse = Field(
        ...,
        title="Notification",
        description="The notification that was created. The structure depends on the category.",
    )


class NotificationUpdateRequest(Model):
    def has_changes(self) -> bool:
        """Whether the notification update request contains at least one change."""
        return any(getattr(self, field) is not None for field in type(self).model_fields)


class UserNotificationUpdateRequest(NotificationUpdateRequest):
    """A notification update request specific to the user."""

    seen: bool | None = Field(
        None,
        title="Seen",
        description="Whether the notification should be marked as seen by the user. If not set, the notification will not be changed.",
    )
    deleted: bool | None = Field(
        None,
        title="Deleted",
        description="Whether the notification should be marked as deleted by the user. If not set, the notification will not be changed.",
    )


class NotificationBroadcastUpdateRequest(NotificationUpdateRequest):
    """A notification update request specific for broadcasting."""

    source: str | None = Field(
        None,
        title="Source",
        description="The source of the notification. Represents the agent that created the notification.",
    )
    variant: NotificationVariant | None = Field(
        None,
        title="Variant",
        description="The variant of the notification. Used to express the importance of the notification.",
    )
    publication_time: OffsetNaiveDatetime | None = Field(
        None,
        title="Publication time",
        description="The time when the notification should be published. Notifications can be created and then scheduled to be published at a later time.",
    )
    expiration_time: OffsetNaiveDatetime | None = Field(
        None,
        title="Expiration time",
        description="The time when the notification should expire. By default it will expire after 6 months. Expired notifications will be permanently deleted.",
    )
    content: BroadcastNotificationContent | None = Field(
        None,
        title="Content",
        description="The content of the broadcast notification. Broadcast notifications are displayed prominently to all users and can contain action links to redirect the user to a specific page.",
    )


class NotificationsBatchRequest(Model):
    notification_ids: list[DecodedDatabaseIdField] = Field(
        ...,
        title="Notification IDs",
        description="The list of encoded notification IDs of the notifications that should be updated.",
    )


class UserNotificationsBatchUpdateRequest(NotificationsBatchRequest):
    """A batch update request specific for user notifications."""

    changes: UserNotificationUpdateRequest = Field(
        ...,
        title="Changes",
        description="The changes that should be applied to the notifications. Only the fields that are set will be changed.",
    )


class NotificationsBatchUpdateResponse(Model):
    """The response of a batch update request."""

    updated_count: int = Field(
        ...,
        title="Updated count",
        description="The number of notifications that were updated.",
    )


class NotificationChannelSettings(Model):
    """The settings for each channel of a notification category."""

    push: bool = Field(
        default=True,
        title="Push",
        description="Whether the user wants to receive push notifications in the browser for this category.",
    )
    email: bool = Field(
        default=True,
        title="Email",
        description=(
            "Whether the user wants to receive email notifications for this category. "
            "This setting will be ignored unless the server supports asynchronous tasks."
        ),
    )
    # TODO: Add more channels here and implement the corresponding plugin in lib/galaxy/managers/notification.py
    # matrix: bool # Possible future Matrix.org integration?


class NotificationCategorySettings(Model):
    """The settings for a notification category."""

    enabled: bool = Field(
        default=True, title="Enabled", description="Whether the user wants to receive notifications for this category."
    )
    channels: NotificationChannelSettings = Field(
        default=NotificationChannelSettings(),
        title="Channels",
        description="The channels that the user wants to receive notifications from for this category.",
    )


PersonalNotificationPreferences = dict[PersonalNotificationCategory, NotificationCategorySettings]


def default_category_settings(category: PersonalNotificationCategory) -> NotificationCategorySettings:
    if category in (
        PersonalNotificationCategory.workflow_execution_completed,
        PersonalNotificationCategory.tool_execution_completed,
    ):
        # Completion is shown in-app by default; email requires opting in.
        return NotificationCategorySettings(channels=NotificationChannelSettings(email=False))
    return NotificationCategorySettings()


def get_default_personal_notification_preferences() -> PersonalNotificationPreferences:
    """Get the default personal notification preferences."""
    return {category: default_category_settings(category) for category in PersonalNotificationCategory}


def get_default_personal_notification_preferences_example() -> dict[str, Any]:
    return {
        category: default_category_settings(category).model_dump()
        for category in PersonalNotificationCategory.__members__.values()
    }


class UserNotificationPreferences(Model):
    """Contains the full notification preferences of a user."""

    preferences: PersonalNotificationPreferences = Field(
        ...,
        title="Preferences",
        description="The notification preferences of the user.",
    )

    def update(
        self,
        other: Union["UserNotificationPreferences", PersonalNotificationPreferences],
    ):
        """Convenience method to update the preferences with the preferences of another object."""
        if isinstance(other, UserNotificationPreferences):
            self.preferences.update(other.preferences)
        else:
            self.preferences.update(other)

    def get(self, category: PersonalNotificationCategory) -> NotificationCategorySettings:
        """Get the notification preferences for a specific category.

        Falls back to default settings when the category is absent from the stored
        preferences -- e.g. for users who saved preferences before this category was
        introduced (no migration backfills newly added categories).
        """
        return self.preferences.get(category, default_category_settings(category))

    @classmethod
    def default(cls):
        """Create a new instance with default preferences."""
        return cls(preferences=get_default_personal_notification_preferences())

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "preferences": get_default_personal_notification_preferences_example(),
                }
            ]
        }
    )


class UpdateUserNotificationPreferencesRequest(Model):
    """Contains the new notification preferences of a user."""

    preferences: PersonalNotificationPreferences = Field(
        ...,
        title="Preferences",
        description="The new notification preferences of the user.",
    )
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "preferences": get_default_personal_notification_preferences_example(),
                }
            ]
        }
    )
