"""This module contains general pydantic models and common schema field annotations for them."""

import base64
from datetime import (
    date,
    datetime,
)
from enum import StrEnum
from typing import (
    Annotated,
    Any,
    Literal,
    NotRequired,
    Optional,
    TypeAlias,
)
from uuid import UUID

from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    AnyUrl,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    HttpUrl,
    Json,
    model_validator,
    RootModel,
    Tag,
    UUID4,
)
from pydantic_core import core_schema
from typing_extensions import (
    TypedDict,
)

from galaxy.schema.agents import AgentResponse
from galaxy.schema.bco import XrefItem
from galaxy.schema.fields import (
    DecodedDatabaseIdField,
    EncodedDatabaseIdField,
    EncodedLibraryFolderDatabaseIdField,
    is_optional,
    LibraryFolderDatabaseIdField,
    literal_to_value,
    message_rule_validator,
    ModelClassField,
)
from galaxy.schema.states import (
    DatasetCollectionPopulatedState,
    DatasetSourceTransformActionType,
    DatasetState,
    DatasetValidatedState,
    InvocationState,
    JobState,
    ToolRequestState,
)
from galaxy.schema.tours import TourDetails
from galaxy.schema.types import (
    OffsetNaiveDatetime,
    OmittableNotNull,
    RelativeUrl,
)
from galaxy.tool_util_models.sample_sheet import (
    SampleSheetColumnDefinitions,
    SampleSheetRow,
    SampleSheetRows,
)
from galaxy.tool_util_models.tool_source import FieldDict
from galaxy.util import string_as_bool
from galaxy.util.config_templates import partial_model
from galaxy.util.hash_util import HashFunctionNameEnum
from galaxy.util.sanitize_html import sanitize_html
from galaxy.util.user_input import (
    canonicalize_display_name,
    canonicalize_email,
    DISPLAY_NAME_MAX_LEN,
    EMAIL_MAX_LEN,
    PUBLICNAME_MAX_LEN,
    validate_display_name_str,
    validate_email_str,
    validate_publicname_str,
)

MAX_ANNOTATION_SIZE = 65536  # Unicode characters, not UTF-8 bytes.

USER_MODEL_CLASS = Literal["User"]
GROUP_MODEL_CLASS = Literal["Group"]
HDA_MODEL_CLASS = Literal["HistoryDatasetAssociation"]
DC_MODEL_CLASS = Literal["DatasetCollection"]
DCE_MODEL_CLASS = Literal["DatasetCollectionElement"]
HDCA_MODEL_CLASS = Literal["HistoryDatasetCollectionAssociation"]
HISTORY_MODEL_CLASS = Literal["History"]
JOB_MODEL_CLASS = Literal["Job"]
STORED_WORKFLOW_MODEL_CLASS = Literal["StoredWorkflow"]
PAGE_MODEL_CLASS = Literal["Page"]
INVOCATION_MODEL_CLASS = Literal["WorkflowInvocation"]
INVOCATION_STEP_MODEL_CLASS = Literal["WorkflowInvocationStep"]
INVOCATION_REPORT_MODEL_CLASS = Literal["Report"]
IMPLICIT_COLLECTION_JOBS_MODEL_CLASS = Literal["ImplicitCollectionJobs"]

OptionalNumberT = int | float | None

TAG_ITEM_PATTERN = r"^([^\s.:])+(\.[^\s.:]+)*(:\S+)?$"


# Create dictionary for ElementsStatesDict using class syntax
class ElementsStatesDict(TypedDict, total=False):
    # Add fields for each DatasetState value
    new: NotRequired[int]
    upload: NotRequired[int]
    queued: NotRequired[int]
    running: NotRequired[int]
    ok: NotRequired[int]
    empty: NotRequired[int]
    error: NotRequired[int]
    paused: NotRequired[int]
    setting_metadata: NotRequired[int]
    failed_metadata: NotRequired[int]
    deferred: NotRequired[int]
    discarded: NotRequired[int]


# Generic and common Field annotations that can be reused across models

RelativeUrlField = Annotated[
    RelativeUrl,
    Field(
        ...,
        title="URL",
        description="The relative URL to access this item.",
        # TODO: also deprecate on python side, https://github.com/pydantic/pydantic/issues/2255
        json_schema_extra={"deprecated": True},
    ),
]

DownloadUrlField: RelativeUrl = Field(
    ...,
    title="Download URL",
    description="The URL to download this item from the server.",
)

AnnotationField: str | None = Field(
    ...,
    title="Annotation",
    description="An annotation to provide details or to help understand the purpose and usage of this item.",
)

AccessibleField: bool = Field(
    ...,
    title="Accessible",
    description="Whether this item is accessible to the current user due to permissions.",
)

DatasetCollectionId = Annotated[EncodedDatabaseIdField, Field(..., title="Dataset Collection ID")]
DatasetCollectionElementId = Annotated[EncodedDatabaseIdField, Field(..., title="Dataset Collection Element ID")]
HistoryID = Annotated[EncodedDatabaseIdField, Field(..., title="History ID")]
HistoryDatasetAssociationId = Annotated[EncodedDatabaseIdField, Field(..., title="History Dataset Association ID")]
JobId = Annotated[EncodedDatabaseIdField, Field(..., title="Job ID")]


DatasetStateField = Annotated[
    DatasetState,
    BeforeValidator(lambda v: "discarded" if v == "deleted" else v),
    Field(..., title="State", description="The current state of this dataset."),
]

CreateTimeField = Field(
    title="Create Time",
    description="The time and date this item was created.",
)

UpdateTimeField = Field(
    title="Update Time",
    description="The last time and date this item was updated.",
)

CollectionType = str  # str alias for now

CollectionTypeField = Field(
    title="Collection Type",
    description=(
        "The type of the collection, can be `list`, `paired`, or define subcollections using `:` "
        "as separator like `list:paired` or `list:list`."
    ),
)

OptionalCollectionTypeField = Field(
    None,
    title="Collection Type",
    description=(
        "The type of the collection, can be `list`, `paired`, or define subcollections using `:` "
        "as separator like `list:paired` or `list:list`."
    ),
)

PopulatedStateField: DatasetCollectionPopulatedState = Field(
    ...,
    title="Populated State",
    description=(
        "Indicates the general state of the elements in the dataset collection:"
        "- 'new': new dataset collection, unpopulated elements."
        "- 'ok': collection elements populated (HDAs may or may not have errors)."
        "- 'failed': some problem populating, won't be populated."
    ),
)

PopulatedStateMessageField: str | None = Field(
    None,
    title="Populated State Message",
    description="Optional message with further information in case the population of the dataset collection failed.",
)

ElementCountField = Annotated[
    int | None,
    Field(
        None,
        title="Element Count",
        description=(
            "The number of elements contained in the dataset collection. "
            "It may be None or undefined if the collection could not be populated."
        ),
    ),
]

PopulatedField = Annotated[
    bool | None,
    Field(
        title="Populated",
        description="Whether the dataset collection elements (and any subcollections elements) were successfully populated.",
    ),
]

ElementsField: list["DCESummary"] = Field(
    [],
    title="Elements",
    description="The summary information of each of the elements inside the dataset collection.",
)

UuidField = Annotated[
    UUID4,
    Field(
        ...,
        title="UUID",
        description="Universal unique identifier for this dataset.",
    ),
]

GenomeBuildField: str | None = Field(
    "?",
    title="Genome Build",
    description="TODO",
)

ContentsUrlField = Annotated[
    RelativeUrl,
    Field(
        ...,
        title="Contents URL",
        description="The relative URL to access the contents of this History.",
    ),
]

UserId = Annotated[EncodedDatabaseIdField, Field(title="ID", description="Encoded ID of the user")]
UserEmailField = Field(title="Email", description="Email of the user")


def _canonicalize_email_input(value: Any) -> Any:
    # Anything that is not a string is left for the str schema to reject.
    return canonicalize_email(value) if isinstance(value, str) else value


# An email address as a client may submit it, checked for format only. Whether
# it is taken, banned or on an allowed domain depends on the server's
# configuration and database, so the managers check that.
EmailAddress = Annotated[
    Annotated[str, Field(max_length=EMAIL_MAX_LEN)],
    BeforeValidator(_canonicalize_email_input),
    AfterValidator(message_rule_validator(validate_email_str)),
]

UserDescriptionField = Field(title="Description", description="Description of the user")
UserNameField = Field(default=..., title="user_name", description="The name of the user.")
UserDisplayNameField = Field(
    default=None,
    title="Display name",
    description=(
        "Free-form name shown in place of the username. Not unique, and never used in URLs, slugs or as an identifier."
    ),
)


def _canonicalize_display_name_input(value: Any) -> Any:
    # Anything that is not a string is left for the str | None schema to reject.
    return canonicalize_display_name(value) if isinstance(value, str) else value


# A display name as a client may submit it. The length limit applies to the
# canonical form, so padding a name does not push it over, and a blank name
# arrives as None, which clears the field.
DisplayName = Annotated[
    Annotated[str, Field(max_length=DISPLAY_NAME_MAX_LEN)] | None,
    BeforeValidator(_canonicalize_display_name_input),
    AfterValidator(message_rule_validator(validate_display_name_str)),
]


# A username for a new account, checked for format only. Whether it is taken
# depends on the database, so the managers check that.
NewUsername = Annotated[
    Annotated[str, Field(max_length=PUBLICNAME_MAX_LEN)],
    AfterValidator(message_rule_validator(validate_publicname_str)),
]

# A username as an update may carry it. Accounts created under older rules can
# hold names the format check would refuse, and must be able to send them back
# unchanged, so the managers check the format only when the name changes.
StoredUsername = Annotated[str, Field(max_length=PUBLICNAME_MAX_LEN)]

QuotaPercentField = Field(
    default=None, title="Quota percent", description="Percentage of the storage quota applicable to the user."
)
UserDeletedField = Field(default=..., title="Deleted", description=" User is deleted")
PreferredObjectStoreIdField = Field(
    default=None,
    title="Preferred Object Store ID",
    description="The ID of the object store that should be used to store new datasets in this history.",
)

TotalDiskUsageField = Field(
    default=...,
    title="Total disk usage",
    description="Size of all non-purged, unique datasets of the user in bytes.",
)
NiceTotalDiskUsageField = Field(
    default=...,
    title="Nice total disc usage",
    description="Size of all non-purged, unique datasets of the user in a nice format.",
)
FlexibleUserIdType = DecodedDatabaseIdField | Literal["current"]


class Model(BaseModel):
    """Base model definition with common configuration used by all derived models."""

    model_config = ConfigDict(populate_by_name=True, use_enum_values=True, protected_namespaces=())


class RequireOneSetOption(Model):
    # TODO: model in json schema
    @model_validator(mode="after")
    def check_some_ids_passed(self):
        if not self.model_fields_set:
            raise ValueError("Specify at least one ID to apply actions to")
        return self


class BaseUserModel(Model):
    id: UserId
    username: str = UserNameField
    email: str = UserEmailField
    deleted: bool = UserDeletedField


class WithModelClass:
    model_class: str

    @model_validator(mode="before")
    @classmethod
    def set_default(cls, data):
        if isinstance(data, dict):
            if "model_class" not in data and issubclass(cls, BaseModel):
                model_class_annotation = cls.model_fields["model_class"].annotation
                if is_optional(model_class_annotation):
                    return data
                data = data.copy()
                data["model_class"] = literal_to_value(model_class_annotation)
        return data


class UserModel(BaseUserModel, WithModelClass):
    """User in a transaction context."""

    active: bool = Field(title="Active", description="User is active")
    model_class: USER_MODEL_CLASS = ModelClassField(USER_MODEL_CLASS)
    last_password_change: datetime | None = Field(title="Last password change", description="")


class LimitedUserModel(Model):
    """This is used when config options (expose_user_name and expose_user_email) are in place."""

    id: UserId
    username: str | None = None
    email: str | None = None


MaybeLimitedUserModel = UserModel | LimitedUserModel


class DiskUsageUserModel(Model):
    total_disk_usage: float = TotalDiskUsageField
    nice_total_disk_usage: str = NiceTotalDiskUsageField


class CreatedUserModel(UserModel, DiskUsageUserModel):
    preferred_object_store_id: str | None = PreferredObjectStoreIdField


class AnonUserModel(DiskUsageUserModel):
    quota_percent: float | None = QuotaPercentField


class DetailedUserModel(BaseUserModel, AnonUserModel):
    display_name: str | None = UserDisplayNameField
    is_admin: bool = Field(default=..., title="Is admin", description="User is admin")
    purged: bool = Field(default=..., title="Purged", description="User is purged")
    preferences: dict[Any, Any] = Field(default=..., title="Preferences", description="Preferences of the user")
    preferred_object_store_id: str | None = PreferredObjectStoreIdField
    quota: str = Field(default=..., title="Quota", description="Quota applicable to the user")
    quota_bytes: int | None = Field(
        default=None, title="Quota in bytes", description="Quota applicable to the user in bytes."
    )


class UserUpdatePayload(Model):
    # The deserializer skips keys it does not know, so without this a misspelt
    # field, or one this route cannot change (`is_admin`, `password`), would
    # be dropped and the request would still succeed.
    model_config = ConfigDict(extra="forbid")

    active: Annotated[
        OmittableNotNull[bool],
        Field(title="Active", description="Whether the account is active. Only an administrator can change this."),
    ] = None
    username: Annotated[
        OmittableNotNull[StoredUsername],
        Field(
            title="Username",
            description=(
                "The name of the user. A new name may contain only lower-case letters, numbers, '.', '_' and '-'; "
                "the current name is accepted as stored."
            ),
        ),
    ] = None
    display_name: Annotated[DisplayName, UserDisplayNameField] = None
    preferred_object_store_id: Annotated[str | None, PreferredObjectStoreIdField]
    # Declared last so that a payload combining it with `active` ends on the
    # deactivation, not on a stale activation. UserDeserializer only lets an
    # administrator set `active`, so this ordering is belt and braces.
    email: Annotated[
        OmittableNotNull[EmailAddress],
        Field(
            title="Email",
            description=(
                "New email address. When `user_activation_on` is set, changing the email deactivates the account "
                "and sends an activation link to the new address."
            ),
        ),
    ] = None


ExtraPreferenceScalar = str | int | float | bool
# A list is the value of a `select` input with `multiple: true`.
ExtraPreferenceValue = ExtraPreferenceScalar | list[ExtraPreferenceScalar]

SENSITIVE_EXTRA_PREFERENCE_TYPES = frozenset({"password", "secret"})


class ExtraPreferenceInputDefinition(Model):
    """One input of an administrator-defined extra preferences section.

    Keys beyond the declared fields are form options the administrator set in
    ``user_preferences_extra_conf.yml`` and are passed through unchanged.
    """

    model_config = ConfigDict(extra="allow", coerce_numbers_to_str=True)

    name: str = Field(..., title="Name", description="Name of the input within its section.")
    label: str | None = Field(default=None, title="Label")
    type: str | None = Field(
        default=None,
        title="Type",
        description=(
            "Form input type, such as `text`, `select`, `boolean`, `password` or `secret`. Without a type, an input "
            "with `options` is a `select` and any other input is `text`. The extra preferences endpoints never "
            "return values of `password` and `secret` inputs."
        ),
    )
    help: str | None = Field(default=None, title="Help")
    required: Annotated[bool, BeforeValidator(lambda v: string_as_bool(v) if isinstance(v, str) else v)] = Field(
        default=False,
        title="Required",
        description="Whether a stored value is protected from being cleared or set to an empty string.",
    )
    store: str | None = Field(
        default=None,
        title="Store",
        description="`vault` when the value is kept in Galaxy's vault rather than in the user's preferences.",
    )
    options: list[tuple[str, ExtraPreferenceScalar] | tuple[str, ExtraPreferenceScalar, bool]] | None = Field(
        default=None,
        title="Options",
        description="`[label, value]` or `[label, value, selected]` entries of a `select` input.",
    )
    multiple: bool = Field(
        default=False, title="Multiple", description="Whether a `select` input takes a list of its options."
    )
    value: ExtraPreferenceValue | None = Field(default=None, title="Default value")

    @property
    def kind(self) -> str:
        return self.type or ("select" if self.options else "text")

    @property
    def sensitive(self) -> bool:
        return self.kind in SENSITIVE_EXTRA_PREFERENCE_TYPES

    @property
    def in_vault(self) -> bool:
        return self.store == "vault"

    @property
    def option_values(self) -> set[ExtraPreferenceScalar]:
        return {option[1] for option in self.options or []}


class ExtraPreferenceSectionDefinition(Model):
    name: str = Field(..., title="Name", description="Name of the section, the first part of each stored key.")
    description: str = Field(..., title="Description")
    inputs: list[ExtraPreferenceInputDefinition] = Field(default_factory=list, title="Inputs")


class ExtraPreferenceSecretState(Model):
    is_set: bool = Field(
        ..., title="Is set", description="Whether a value is stored. The value itself is never returned."
    )


class UserExtraPreferences(RootModel[dict[str, dict[str, ExtraPreferenceValue | ExtraPreferenceSecretState | None]]]):
    """A user's values for the extra preferences, by section and input name.

    Inputs without a stored value are null. `password` and `secret` inputs report
    whether a value is stored instead of the value.
    """


class UserExtraPreferencesUpdatePayload(RootModel[dict[str, dict[str, ExtraPreferenceValue | None]]]):
    """Values to change, by section and input name.

    Inputs that are left out keep their stored value; null clears one.
    """


class UserCreationPayload(Model):
    password: str = Field(default=..., title="user_password", description="The password of the user.")
    email: Annotated[EmailAddress, UserEmailField]
    username: Annotated[NewUsername, UserNameField]


class RemoteUserCreationPayload(Model):
    remote_user_email: Annotated[EmailAddress, UserEmailField]


class UserPasswordResetPayload(Model):
    password: str = Field(default=..., title="Password", description="The new password of the user.")


class UserDeletionPayload(Model):
    purge: bool = Field(
        default=False,
        title="Purge user",
        description="Purge the user. Deprecated, please use the `purge` query parameter instead.",
        json_schema_extra={"deprecated": True},
    )


class FavoriteObject(Model):
    object_id: str = Field(
        default=..., title="Object ID", description="The id of an object the user wants to favorite."
    )


class FavoriteObjectType(StrEnum):
    tools = "tools"
    tags = "tags"
    edam_operations = "edam_operations"
    edam_topics = "edam_topics"


class FavoriteOrderItem(Model):
    object_type: FavoriteObjectType = Field(
        default=...,
        title="Favorite object type",
        description="The type of favorite object in the ordered favorites list.",
    )
    object_id: str = Field(
        default=...,
        title="Favorite object ID",
        description="The ID of the favorite object in the ordered favorites list.",
    )


class FavoriteOrderPayload(Model):
    order: list[FavoriteOrderItem] = Field(
        default_factory=list,
        title="Favorite order",
        description="The complete ordered list of top-level favorite entries.",
    )


class FavoriteObjectsSummary(Model):
    tools: list[str] = Field(
        default_factory=list,
        title="Favorite tools",
        description="The name of the tools the user favored.",
    )
    tags: list[str] = Field(
        default_factory=list,
        title="Favorite tags",
        description="The curated tool tags the user favored.",
    )
    edam_operations: list[str] = Field(
        default_factory=list,
        title="Favorite EDAM operations",
        description="The EDAM operation identifiers the user favored.",
    )
    edam_topics: list[str] = Field(
        default_factory=list,
        title="Favorite EDAM topics",
        description="The EDAM topic identifiers the user favored.",
    )
    order: list[FavoriteOrderItem] = Field(
        default_factory=list,
        title="Favorite order",
        description="The persisted order of top-level favorite tools and favorite sections.",
    )


class DeletedCustomBuild(Model):
    message: str = Field(
        default=..., title="Deletion message", description="Confirmation of the custom build deletion."
    )


class CustomBuildBaseModel(Model):
    name: str = Field(default=..., title="Name", description="The name of the custom build.")


class CustomBuildLenType(StrEnum):
    file = "file"
    fasta = "fasta"
    text = "text"


# TODO Evaluate if the titles and descriptions are fitting
class CustomBuildCreationPayload(CustomBuildBaseModel):
    len_type: CustomBuildLenType = Field(
        default=...,
        alias="len|type",
        title="Length type",
        description="The type of the len file.",
    )
    len_value: str = Field(
        default=...,
        alias="len|value",
        title="Length value",
        description="The content of the length file.",
    )


class CreatedCustomBuild(CustomBuildBaseModel):
    len: EncodedDatabaseIdField = Field(default=..., title="Length", description="The primary id of the len file.")
    count: str | None = Field(default=None, title="Count", description="The number of chromosomes/contigs.")
    fasta: EncodedDatabaseIdField | None = Field(
        default=None, title="Fasta", description="The primary id of the fasta file from a history."
    )
    linecount: EncodedDatabaseIdField | None = Field(
        default=None, title="Line count", description="The primary id of a linecount dataset."
    )


class CustomBuildModel(CreatedCustomBuild):
    id: str = Field(default=..., title="ID", description="The ID of the custom build.")


class CustomBuildsCollection(RootModel):
    root: list[CustomBuildModel] = Field(
        default=..., title="Custom builds collection", description="The custom builds associated with the user."
    )


class GroupModel(Model, WithModelClass):
    """User group model"""

    model_class: GROUP_MODEL_CLASS = ModelClassField(GROUP_MODEL_CLASS)
    id: EncodedDatabaseIdField = Field(
        ...,  # ...
        title="ID",
        description="Encoded group ID",
    )
    name: str = Field(
        ...,  # ...
        title="Name",
        description="The name of the group.",
    )


class JobSourceType(StrEnum):
    """Available types of job sources (model classes) that produce dataset collections."""

    Job = "Job"
    ImplicitCollectionJobs = "ImplicitCollectionJobs"
    WorkflowInvocation = "WorkflowInvocation"


class HistoryContentType(StrEnum):
    """Available types of History contents."""

    dataset = "dataset"
    dataset_collection = "dataset_collection"


class HistoryImportArchiveSourceType(StrEnum):
    """Available types of History archive sources."""

    url = "url"
    file = "file"


class DCEType(StrEnum):  # TODO: suspiciously similar to HistoryContentType
    """Available types of dataset collection elements."""

    hda = "hda"
    dataset_collection = "dataset_collection"


class DatasetSourceType(StrEnum):
    hda = "hda"
    ldda = "ldda"


class DataItemSourceType(StrEnum):
    hda = "hda"
    ldda = "ldda"
    hdca = "hdca"
    dce = "dce"
    dc = "dc"


class CollectionSourceType(StrEnum):
    hda = "hda"
    ldda = "ldda"
    hdca = "hdca"
    new_collection = "new_collection"


class HistoryContentSource(StrEnum):
    hda = "hda"
    hdca = "hdca"
    library = "library"
    library_folder = "library_folder"
    new_collection = "new_collection"


DatasetCollectionInstanceType = Literal["history", "library"]


TagItem: TypeAlias = Annotated[str, Field(pattern=TAG_ITEM_PATTERN)]
TagCollection: TypeAlias = Annotated[
    list[TagItem],
    Field(
        title="Tags",
        description="The collection of tags associated with an item.",
        examples=["COVID-19", "#myFancyTag", "covid19.galaxyproject.org"],
    ),
]


class MetadataFile(Model):
    """Metadata file associated with a dataset."""

    file_type: str = Field(
        ...,
        title="File Type",
        description="TODO",
    )
    download_url: RelativeUrl = DownloadUrlField


class DatasetPermissions(Model):
    """Role-based permissions for accessing and managing a dataset."""

    manage: list[DecodedDatabaseIdField] = Field(
        [],
        title="Management",
        description="The set of roles (encoded IDs) that can manage this dataset.",
    )
    access: list[DecodedDatabaseIdField] = Field(
        [],
        title="Access",
        description="The set of roles (encoded IDs) that can access this dataset.",
    )


class Hyperlink(Model):
    """Represents some text with an Hyperlink."""

    target: str = Field(
        ..., title="Target", description="Specifies where to open the linked document.", examples=["_blank"]
    )
    href: Annotated[RelativeUrl, Field(..., title="Href", description="The URL of the linked document.")]
    text: str = Field(
        ...,
        title="Text",
        description="The text placeholder for the link.",
    )


class DisplayApp(Model):
    """Basic linked information about an application that can display certain datatypes."""

    label: str = Field(
        ...,
        title="Label",
        description="The label or title of the Display Application.",
    )
    links: list[Hyperlink] = Field(
        ...,
        title="Links",
        description="The collection of link details for this Display Application.",
    )


class Visualization(Model):  # TODO annotate this model
    # TODO[pydantic]: The following keys were removed: `json_encoders`.
    # Check https://docs.pydantic.dev/dev-v2/migration/#changes-to-config for more information.
    model_config = ConfigDict(
        use_enum_values=True,
        populate_by_name=True,
    )


class HistoryItemBase(Model):
    """Basic information provided by items contained in a History."""

    id: EncodedDatabaseIdField
    name: str | None = Field(
        title="Name",
        description="The name of the item.",
    )
    history_id: HistoryID
    hid: int = Field(
        ...,
        title="HID",
        description="The index position of this item in the History.",
    )
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether this item is marked as deleted.",
    )
    visible: bool = Field(
        ...,
        title="Visible",
        description="Whether this item is visible or hidden to the user by default.",
    )


class HistoryItemCommon(HistoryItemBase):
    """Common information provided by items contained in a History."""

    type_id: str | None = Field(
        default=None,
        title="Type - ID",
        description="The type and the encoded ID of this item. Used for caching.",
        examples=["dataset-616e371b2cc6c62e"],
    )
    type: str = Field(
        ...,
        title="Type",
        description="The type of this item.",
    )
    create_time: datetime = CreateTimeField
    update_time: datetime | None = UpdateTimeField
    url: RelativeUrlField
    tags: TagCollection


class HDACommon(HistoryItemCommon):
    history_content_type: Annotated[
        Literal["dataset"],
        Field(
            title="History Content Type",
            description="This is always `dataset` for datasets.",
        ),
    ]
    copied_from_ldda_id: EncodedDatabaseIdField | None = None


class HDASummary(HDACommon):
    """History Dataset Association summary information."""

    dataset_id: EncodedDatabaseIdField = Field(
        ...,
        title="Dataset ID",
        description="The encoded ID of the dataset associated with this item.",
    )
    state: DatasetStateField
    extension: str | None = Field(
        ...,
        title="Extension",
        description="The extension of the dataset.",
        examples=["txt"],
    )
    purged: bool = Field(
        ...,
        title="Purged",
        description="Whether this dataset has been removed from disk.",
    )
    genome_build: str | None = GenomeBuildField
    object_store_id: str | None = Field(
        None,
        title="Object Store ID",
        description="The ID of the object store that this dataset is stored in.",
    )


class HDAInaccessible(HDACommon):
    """History Dataset Association information when the user can not access it."""

    accessible: Literal[False]
    state: DatasetStateField


HdaLddaField = Field(
    DatasetSourceType.hda,
    title="HDA or LDDA",
    description="Whether this dataset belongs to a history (HDA) or a library (LDDA).",
)


class DatasetHash(Model):
    model_class: Literal["DatasetHash"] = ModelClassField(Literal["DatasetHash"])
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Encoded ID of the dataset hash.",
    )
    hash_function: HashFunctionNameEnum = Field(
        ...,
        title="Hash Function",
        description="The hash function used to generate the hash.",
    )
    hash_value: str = Field(
        ...,
        title="Hash Value",
        description="The hash value.",
    )
    extra_files_path: str | None = Field(
        None,
        title="Extra Files Path",
        description="The path to the extra files used to generate the hash.",
    )


HdaLddaField = Field(
    DatasetSourceType.hda,
    title="HDA or LDDA",
    description="Whether this dataset belongs to a history (HDA) or a library (LDDA).",
)

DatasetSourceTransformActionField: DatasetSourceTransformActionType = Field(
    ...,
    title="Action",
    description="Action that was applied to dataset source content to transform it into the dataset",
)
DatasetSourceTransformActionDatatypeExtField: str | None = Field(
    None,
    title="Datatype Extension",
    description="If action is 'datatype_groom', this is the datatype that was used to find and run the grooming code as part of the transform action.",
)


class DatasetSourceTransform(Model):
    action: DatasetSourceTransformActionType = DatasetSourceTransformActionField
    datatype_ext: str | None = DatasetSourceTransformActionDatatypeExtField


class DatasetSource(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Encoded ID of the dataset source.",
    )
    source_uri: Annotated[RelativeUrl, Field(..., title="Source URI", description="The URI of the dataset source.")]
    extra_files_path: Annotated[
        str | None, Field(title="Extra Files Path", description="The path to the extra files.")
    ] = None
    transform: Annotated[
        list[DatasetSourceTransform] | None,
        Field(
            title="Transform",
            description="The transformations applied to the dataset source.",
        ),
    ] = None


class HDADetailed(HDASummary, WithModelClass):
    """History Dataset Association detailed information."""

    model_class: Annotated[HDA_MODEL_CLASS, ModelClassField(HDA_MODEL_CLASS)]
    hda_ldda: DatasetSourceType = HdaLddaField
    accessible: bool = AccessibleField
    misc_info: str | None = Field(
        default=None,
        title="Miscellaneous Information",
        description="TODO",
    )
    misc_blurb: str | None = Field(
        default=None,
        title="Miscellaneous Blurb",
        description="TODO",
    )
    file_ext: str = Field(  # Is this a duplicate of HDASummary.extension?
        ...,
        title="File extension",
        description="The extension of the file.",
    )
    file_size: int = Field(
        ...,
        title="File Size",
        description="The file size in bytes.",
    )
    resubmitted: bool = Field(
        ...,
        title="Resubmitted",
        description="Whether the job creating this dataset has been resubmitted.",
    )
    metadata: Any | None = Field(  # TODO: create pydantic model for metadata?
        default=None,
        title="Metadata",
        description="The metadata associated with this dataset.",
    )
    meta_files: list[MetadataFile] = Field(
        ...,
        title="Metadata Files",
        description="Collection of metadata files associated with this dataset.",
    )
    data_type: str = Field(
        ...,
        title="Data Type",
        description="The fully qualified name of the class implementing the data type of this dataset.",
        examples=["galaxy.datatypes.data.Text"],
    )
    peek: str | None = Field(
        default=None,
        title="Peek",
        description="A few lines of contents from the start of the file.",
    )
    creating_job: str = Field(
        ...,
        title="Creating Job ID",
        description="The encoded ID of the job that created this dataset.",
    )
    rerunnable: bool = Field(
        ...,
        title="Rerunnable",
        description="Whether the job creating this dataset can be run again.",
    )
    uuid: UuidField
    permissions: DatasetPermissions = Field(
        ...,
        title="Permissions",
        description="Role-based access and manage control permissions for the dataset.",
    )
    file_name: str | None = Field(
        default=None,
        title="File Name",
        description="The full path to the dataset file.",
    )
    display_apps: list[DisplayApp] = Field(
        ...,
        title="Display Applications",
        description="Contains new-style display app urls.",
    )
    display_types: list[DisplayApp] = Field(
        ...,
        title="Legacy Display Applications",
        description="Contains old-style display app urls.",
        # https://github.com/pydantic/pydantic/issues/2255
        # deprecated=False,  # TODO: Should this field be deprecated in favor of display_apps?
    )
    validated_state: DatasetValidatedState = Field(
        ...,
        title="Validated State",
        description="The state of the datatype validation for this dataset.",
    )
    validated_state_message: str | None = Field(
        None,
        title="Validated State Message",
        description="The message with details about the datatype validation result for this dataset.",
    )
    annotation: str | None = AnnotationField
    download_url: RelativeUrl = DownloadUrlField
    type: Annotated[
        Literal["file"],
        Field(
            title="Type",
            description="This is always `file` for datasets.",
        ),
    ] = "file"
    api_type: Annotated[
        Literal["file"],
        Field(
            title="API Type",
            description="TODO",
            json_schema_extra={
                "deprecated": True
            },  # TODO: Should this field be deprecated as announced in release 16.04?
        ),
    ] = "file"
    created_from_basename: str | None = Field(
        None,
        title="Created from basename",
        description="The basename of the output that produced this dataset.",  # TODO: is that correct?
    )
    hashes: Annotated[
        list[DatasetHash],
        Field(
            ...,
            title="Hashes",
            description="The list of hashes associated with this dataset.",
        ),
    ]
    drs_id: Annotated[
        str,
        Field(
            ...,
            title="DRS ID",
            description="The DRS ID of the dataset.",
        ),
    ]
    sources: Annotated[
        list[DatasetSource],
        Field(
            ...,
            title="Sources",
            description="The list of sources associated with this dataset.",
        ),
    ]
    copied_from_history_dataset_association_id: Annotated[
        EncodedDatabaseIdField | None, Field(description="ID of HDA this HDA was copied from.")
    ] = None
    copied_from_library_dataset_dataset_association_id: Annotated[
        EncodedDatabaseIdField | None, Field(description="ID of LDDA this HDA was copied from.")
    ] = None


class HDAExtended(HDADetailed):
    """History Dataset Association extended information."""

    tool_version: str = Field(
        ...,
        title="Tool Version",
        description="The version of the tool that produced this dataset.",
    )
    parent_id: DecodedDatabaseIdField | None = Field(
        None,
        title="Parent ID",
        description="TODO",
    )
    designation: str | None = Field(
        None,
        title="Designation",
        description="TODO",
    )


class DCSummary(Model, WithModelClass):
    """Dataset Collection summary information."""

    model_class: DC_MODEL_CLASS = ModelClassField(DC_MODEL_CLASS)
    id: DatasetCollectionId
    create_time: datetime = CreateTimeField
    update_time: datetime = UpdateTimeField
    collection_type: CollectionType = CollectionTypeField
    populated_state: DatasetCollectionPopulatedState = PopulatedStateField
    populated_state_message: str | None = PopulatedStateMessageField
    element_count: ElementCountField


class HDAObject(Model, WithModelClass):
    """History Dataset Association Object"""

    # TODO: Does it need to be serialized differently from HDASummary ?
    # If so at least merge models
    id: HistoryDatasetAssociationId
    model_class: HDA_MODEL_CLASS = ModelClassField(HDA_MODEL_CLASS)
    state: DatasetStateField
    hda_ldda: DatasetSourceType = HdaLddaField
    history_id: HistoryID
    tags: list[str]
    copied_from_ldda_id: EncodedDatabaseIdField | None = None
    accessible: bool | None = None
    purged: bool
    model_config = ConfigDict(extra="allow")


class DCObject(Model, WithModelClass):
    """Dataset Collection Object"""

    id: DatasetCollectionId
    model_class: DC_MODEL_CLASS = ModelClassField(DC_MODEL_CLASS)
    collection_type: CollectionType = CollectionTypeField
    populated: PopulatedField = None
    element_count: ElementCountField
    contents_url: ContentsUrlField | None = None
    elements: list["DCESummary"] = ElementsField
    elements_states: ElementsStatesDict = Field(
        ..., description="A dictionary containing counts for each dataset state in the collection."
    )
    elements_deleted: int = Field(
        ...,
        title="Datasets deleted",
        description="The number of elements in the collection that are marked as deleted.",
    )
    elements_purged: int = Field(
        ...,
        title="Datasets purged",
        description="The number of elements in the collection that are purged. Purged elements are also counted as deleted.",
    )
    elements_datatypes: set[str] = Field(
        ..., description="A set containing all the different element datatypes in the collection."
    )
    column_definitions: SampleSheetColumnDefinitions | None = Field(
        None, description="Column definitions for sample sheet collections."
    )


class DCESummary(Model, WithModelClass):
    """Dataset Collection Element summary information."""

    id: DatasetCollectionElementId
    model_class: DCE_MODEL_CLASS = ModelClassField(DCE_MODEL_CLASS)
    element_index: int = Field(
        ...,
        title="Element Index",
        description="The position index of this element inside the collection.",
    )
    element_identifier: str = Field(
        ...,
        title="Element Identifier",
        description="The actual name of this element.",
    )
    element_type: DCEType | None = Field(
        None,
        title="Element Type",
        description="The type of the element. Used to interpret the `object` field.",
    )
    object: HDAObject | HDADetailed | DCObject | None = Field(
        None,
        title="Object",
        description="The element's specific data depending on the value of `element_type`.",
    )
    columns: SampleSheetRow | None = Field(
        None,
        title="Columns",
        description="A row (or list of columns) of data associated with this element",
    )


DCObject.model_rebuild()


class DCDetailed(DCSummary):
    """Dataset Collection detailed information."""

    populated: PopulatedField = None
    elements: list[DCESummary] = ElementsField


class HDCJobStateSummary(Model):
    """Overview of the job states working inside a dataset collection."""

    all_jobs: int = Field(
        0,
        title="All jobs",
        description="Total number of jobs associated with a dataset collection.",
    )
    new: int = Field(
        0,
        title="New jobs",
        description="Number of jobs in the `new` state.",
    )
    waiting: int = Field(
        0,
        title="Waiting jobs",
        description="Number of jobs in the `waiting` state.",
    )
    running: int = Field(
        0,
        title="Running jobs",
        description="Number of jobs in the `running` state.",
    )
    error: int = Field(
        0,
        title="Jobs with errors",
        description="Number of jobs in the `error` state.",
    )
    paused: int = Field(
        0,
        title="Paused jobs",
        description="Number of jobs in the `paused` state.",
    )
    skipped: int = Field(
        0,
        title="Skipped jobs",
        description="Number of jobs that were skipped due to conditional workflow step execution.",
    )
    deleted_new: int = Field(
        0,
        title="Deleted new jobs",
        description="Number of jobs in the `deleted_new` state.",
    )
    resubmitted: int = Field(
        0,
        title="Resubmitted jobs",
        description="Number of jobs in the `resubmitted` state.",
    )
    queued: int = Field(
        0,
        title="Queued jobs",
        description="Number of jobs in the `queued` state.",
    )
    ok: int = Field(
        0,
        title="OK jobs",
        description="Number of jobs in the `ok` state.",
    )
    failed: int = Field(
        0,
        title="Failed jobs",
        description="Number of jobs in the `failed` state.",
    )
    deleted: int = Field(
        0,
        title="Deleted jobs",
        description="Number of jobs in the `deleted` state.",
    )
    upload: int = Field(
        0,
        title="Upload jobs",
        description="Number of jobs in the `upload` state.",
    )


class HDCACommon(HistoryItemCommon):
    history_content_type: Annotated[
        Literal["dataset_collection"],
        Field(
            title="History Content Type",
            description="This is always `dataset_collection` for dataset collections.",
        ),
    ]


class OldestCreateTimeByObjectStoreId(Model):
    """Represents the oldest creation time of a set of datasets stored in a specific object store."""

    object_store_id: str = Field(
        ...,
        title="Object Store ID",
        description="The ID of the object store.",
    )
    oldest_create_time: datetime = Field(
        ...,
        title="Oldest Create Time",
        description="The oldest creation time of a set of datasets stored in this object store.",
    )


class HDCASummary(HDCACommon, WithModelClass):
    """History Dataset Collection Association summary information."""

    model_class: HDCA_MODEL_CLASS = ModelClassField(HDCA_MODEL_CLASS)
    type: Annotated[
        Literal["collection"],
        Field(
            title="Type",
            description="This is always `collection` for dataset collections.",
        ),
    ] = "collection"

    collection_type: CollectionType = CollectionTypeField
    populated_state: DatasetCollectionPopulatedState = PopulatedStateField
    populated_state_message: str | None = PopulatedStateMessageField
    element_count: ElementCountField
    elements_datatypes: set[str] = Field(
        ..., description="A set containing all the different element datatypes in the collection."
    )
    elements_states: ElementsStatesDict = Field(
        ..., description="A dictionary containing counts for each dataset state in the collection."
    )
    elements_deleted: int = Field(
        ...,
        title="Datasets deleted",
        description="The number of elements in the collection that are marked as deleted.",
    )
    elements_purged: int = Field(
        ...,
        title="Datasets purged",
        description="The number of elements in the collection that are purged. Purged elements are also counted as deleted.",
    )
    job_source_id: EncodedDatabaseIdField | None = Field(
        None,
        title="Job Source ID",
        description="The encoded ID of the Job that produced this dataset collection. Used to track the state of the job.",
    )
    job_source_type: JobSourceType | None = Field(
        None,
        title="Job Source Type",
        description="The type of job (model class) that produced this dataset collection. Used to track the state of the job.",
    )
    job_state_summary: HDCJobStateSummary | None = Field(
        None,
        title="Job State Summary",
        description="Overview of the job states working inside the dataset collection.",
    )
    contents_url: ContentsUrlField
    collection_id: DatasetCollectionId
    store_times_summary: list[OldestCreateTimeByObjectStoreId] | None = Field(
        None,
        title="Store Times Summary",
        description=(
            "A list of objects containing the object store ID and the oldest creation time of the datasets stored in that object store "
            "for this collection."
            "This is used to determine the age of the datasets in the collection when the object store is short-lived."
        ),
    )


class HDCADetailed(HDCASummary):
    """History Dataset Collection Association detailed information."""

    populated: PopulatedField = None
    elements: list[DCESummary] = ElementsField
    implicit_collection_jobs_id: EncodedDatabaseIdField | None = Field(
        None,
        description="Encoded ID for the ICJ object describing the collection of jobs corresponding to this collection",
    )
    annotation: str | None = Field(
        None,
        title="Annotation",
        description="An annotation to provide details or to help understand the purpose and usage of this item.",
    )
    column_definitions: SampleSheetColumnDefinitions | None = Field(
        None,
        description="Column data associated with each element of this collection.",
    )


class HistoryContentItemBase(Model):
    """Identifies a dataset or collection contained in a History."""

    history_content_type: HistoryContentType = Field(
        ...,
        title="Content Type",
        description="The type of this item.",
    )


class HistoryContentItem(HistoryContentItemBase):
    id: DecodedDatabaseIdField


class EncodedHistoryContentItem(HistoryContentItemBase):
    id: EncodedDatabaseIdField


class UpdateContentItem(HistoryContentItem):
    """Used for updating a particular history item. All fields are optional."""

    model_config = ConfigDict(use_enum_values=True, extra="allow")


class UpdateHistoryContentsBatchPayload(Model):
    """Contains property values that will be updated for all the history `items` provided."""

    items: list[UpdateContentItem] = Field(
        ...,
        title="Items",
        description="A list of content items to update with the changes.",
    )
    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "example": {
                "items": [{"history_content_type": "dataset", "id": "string"}],
                "visible": False,
            }
        },
    )


class HistoryContentItemOperation(StrEnum):
    hide = "hide"
    unhide = "unhide"
    delete = "delete"
    undelete = "undelete"
    purge = "purge"
    change_datatype = "change_datatype"
    change_dbkey = "change_dbkey"
    add_tags = "add_tags"
    remove_tags = "remove_tags"


class BulkOperationParams(Model):
    type: str


class ChangeDatatypeOperationParams(BulkOperationParams):
    type: Literal["change_datatype"]
    datatype: str


class ChangeDbkeyOperationParams(BulkOperationParams):
    type: Literal["change_dbkey"]
    dbkey: str


class TagOperationParams(BulkOperationParams):
    type: Literal["add_tags"] | Literal["remove_tags"]
    tags: list[str]


AnyBulkOperationParams = ChangeDatatypeOperationParams | ChangeDbkeyOperationParams | TagOperationParams


class HistoryContentBulkOperationPayload(Model):
    operation: HistoryContentItemOperation
    items: list[HistoryContentItem] | None = None
    params: AnyBulkOperationParams | None = None


PurgeTasksField: list["AsyncTaskResultSummary"] = Field(
    default=[],
    title="Purge Tasks",
    description=(
        "Background tasks purging the datasets. Wait for them to finish to know that the "
        "underlying files have been removed. Empty if purging finished during the request."
    ),
)


class BulkOperationItemError(Model):
    item: EncodedHistoryContentItem
    error: str


class HistoryContentBulkOperationResult(Model):
    success_count: int
    errors: list[BulkOperationItemError]
    purge_tasks: list["AsyncTaskResultSummary"] = PurgeTasksField


class UpdateHistoryContentsPayload(Model):
    """Can contain arbitrary/dynamic fields that will be updated for a particular history item."""

    name: str | None = Field(
        None,
        title="Name",
        description="The new name of the item.",
    )
    deleted: bool | None = Field(
        None,
        title="Deleted",
        description="Whether this item is marked as deleted.",
    )
    visible: bool | None = Field(
        None,
        title="Visible",
        description="Whether this item is visible in the history.",
    )
    annotation: str | None = Field(
        None,
        title="Annotation",
        description="A user-defined annotation for this item.",
        max_length=MAX_ANNOTATION_SIZE,
    )
    tags: TagCollection | None = Field(
        None,
        title="Tags",
        description="A list of tags to add to this item.",
    )
    metadata: dict[str, Any] | None = Field(
        None,
        title="Metadata",
        description="A dictionary of metadata key/value pairs to update for this dataset. "
        "Readonly and unknown metadata keys are silently ignored.",
    )
    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "example": {
                "visible": False,
                "annotation": "Test",
            }
        },
    )


class HistorySummary(Model, WithModelClass):
    """History summary information."""

    model_class: HISTORY_MODEL_CLASS = ModelClassField(HISTORY_MODEL_CLASS)
    id: HistoryID
    name: str = Field(
        ...,
        title="Name",
        description="The name of the history.",
    )
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether this item is marked as deleted.",
    )
    purged: bool = Field(
        ...,
        title="Purged",
        description="Whether this item has been permanently removed.",
    )
    archived: bool = Field(
        ...,
        title="Archived",
        description="Whether this item has been archived and is no longer active.",
    )
    url: RelativeUrlField
    published: bool = Field(
        ...,
        title="Published",
        description="Whether this resource is currently publicly available to all users.",
    )
    count: int = Field(
        ...,
        title="Count",
        description="The number of items in the history.",
    )
    annotation: str | None = AnnotationField
    tags: TagCollection
    update_time: datetime = UpdateTimeField
    preferred_object_store_id: str | None = PreferredObjectStoreIdField
    purge_task: Optional["AsyncTaskResultSummary"] = Field(
        None,
        title="Purge Task",
        description="Summary of the async task purging datasets in this history. Only present when purge is performed via a background task.",
    )


class HistoryActiveContentCounts(Model):
    """Contains the number of active, deleted or hidden items in a History."""

    active: int = Field(
        ...,
        title="Active",
        description="Number of active datasets.",
    )
    hidden: int = Field(
        ...,
        title="Hidden",
        description="Number of hidden datasets.",
    )
    deleted: int = Field(
        ...,
        title="Deleted",
        description="Number of deleted datasets.",
    )


# TODO: https://github.com/galaxyproject/galaxy/issues/17785
HistoryStateCounts = dict[DatasetState, int]
HistoryStateIds = dict[DatasetState, list[DecodedDatabaseIdField]]

HistoryContentStates = DatasetState | DatasetCollectionPopulatedState
HistoryContentStateCounts = dict[HistoryContentStates, int]


class HistoryDetailed(HistorySummary):  # Equivalent to 'dev-detailed' view, which seems the default
    """History detailed information."""

    contents_url: ContentsUrlField
    size: int = Field(
        ...,
        title="Size",
        description="The total size of the contents of this history in bytes.",
    )
    user_id: EncodedDatabaseIdField | None = Field(
        None,
        title="User ID",
        description="The encoded ID of the user that owns this History.",
    )
    create_time: datetime = CreateTimeField
    importable: bool = Field(
        ...,
        title="Importable",
        description="Whether this History can be imported by other users with a shared link.",
    )
    slug: str | None = Field(
        None,
        title="Slug",
        description="Part of the URL to uniquely identify this History by link in a readable way.",
    )
    username: str | None = Field(
        None,
        title="Username",
        description="Owner of the history",
    )
    username_and_slug: str | None = Field(
        None,
        title="Username and slug",
        description="The relative URL in the form of /u/{username}/h/{slug}",
    )
    genome_build: str | None = GenomeBuildField
    state: DatasetState = Field(
        ...,
        title="State",
        description="The current state of the History based on the states of the datasets it contains.",
    )
    state_ids: HistoryStateIds = Field(
        ...,
        title="State IDs",
        description=(
            "A dictionary keyed to possible dataset states and valued with lists "
            "containing the ids of each HDA in that state."
        ),
    )
    state_details: HistoryStateCounts = Field(
        ...,
        title="State Counts",
        description=(
            "A dictionary keyed to possible dataset states and valued with the number "
            "of datasets in this history that have those states."
        ),
    )


@partial_model()
class CustomHistoryView(HistoryDetailed):
    """History Response with all optional fields.

    It is used for serializing only specific attributes using the "keys"
    query parameter. Unfortunately, we cannot know the exact fields that
    will be requested, so we have to allow all fields to be optional.
    """

    # Define a few more useful fields to be optional that are not part of HistoryDetailed
    contents_active: HistoryActiveContentCounts | None = Field(
        default=None,
        title="Contents Active",
        description=("Contains the number of active, deleted or hidden items in a History."),
    )
    contents_states: HistoryContentStateCounts | None = Field(
        default=None,
        title="Contents States",
        description="A dictionary keyed to possible dataset states and valued with the number of datasets in this history that have those states.",
    )
    nice_size: str | None = Field(
        default=None,
        title="Nice Size",
        description="The total size of the contents of this history in a human-readable format.",
    )
    paused_jobs_count: int | None = Field(
        default=None,
        title="Paused Jobs Count",
        description="The number of paused jobs in this history, including those with only hidden outputs.",
    )


AnyHistoryView = Annotated[
    CustomHistoryView | HistoryDetailed | HistorySummary,
    Field(union_mode="left_to_right"),
]


class UpdateHistoryPayload(Model):
    name: str | None = None
    annotation: str | None = Field(default=None, max_length=MAX_ANNOTATION_SIZE)
    tags: TagCollection | None = None
    published: bool | None = None
    importable: bool | None = None
    deleted: bool | None = None
    purged: bool | None = None
    genome_build: str | None = None
    preferred_object_store_id: str | None = None


class ExportHistoryArchivePayload(Model):
    gzip: bool | None = Field(
        default=True,
        title="GZip",
        description="Whether to export as gzip archive.",
    )
    include_hidden: bool | None = Field(
        default=False,
        title="Include Hidden",
        description="Whether to include hidden datasets in the exported archive.",
    )
    include_deleted: bool | None = Field(
        default=False,
        title="Include Deleted",
        description="Whether to include deleted datasets in the exported archive.",
    )
    file_name: str | None = Field(
        default=None,
        title="File Name",
        description="The name of the file containing the exported history.",
    )
    directory_uri: str | None = Field(
        default=None,
        title="Directory URI",
        description=(
            "A writable directory destination where the history will be exported "
            "using the `galaxy.files` URI infrastructure."
        ),
    )
    force: bool | None = Field(  # Hack to force rebuild everytime during dev
        default=None,
        title="Force Rebuild",
        description="Whether to force a rebuild of the history archive.",
    )


WorkflowSortByEnum = Literal["create_time", "update_time", "name"]


class WorkflowIndexQueryPayload(Model):
    show_deleted: bool = False
    show_hidden: bool = False
    show_published: bool | None = None
    show_shared: bool | None = None
    sort_by: WorkflowSortByEnum | None = Field(None, title="Sort By", description="Sort workflows by this attribute")
    sort_desc: bool | None = Field(
        None, title="Sort descending", description="Explicitly sort by descending if sort_by is specified."
    )
    limit: int | None = Field(
        default=None,
        lt=1000,
    )
    offset: int | None = Field(default=0, description="Number of workflows to skip")
    search: str | None = Field(default=None, title="Filter text", description="Freetext to search.")
    skip_step_counts: bool = False


class WorkflowIndexPayload(WorkflowIndexQueryPayload):
    missing_tools: bool = False


class CuratedWorkflowSourceEnum(StrEnum):
    """Where the curated workflow listing was drawn from."""

    iwc = "iwc"
    local = "local"
    preparing = "preparing"
    unavailable = "unavailable"


class CuratedWorkflowsQueryPayload(Model):
    search: str | None = Field(default=None, title="Filter text", description="Freetext to search.")
    sort_by: WorkflowSortByEnum | None = Field(
        None, title="Sort By", description="Sort curated workflows by this attribute"
    )
    sort_desc: bool | None = Field(
        None, title="Sort descending", description="Explicitly sort by descending if sort_by is specified."
    )
    limit: int = Field(default=24, title="Limit", description="Maximum number of curated workflows to return.")
    offset: int = Field(default=0, title="Offset", description="Number of curated workflows to skip.")


class CuratedWorkflow(Model):
    id: str = Field(
        ...,
        title="ID",
        description=(
            "Stable identifier for this curated workflow. The encoded stored workflow id when the catalog is "
            "served from this Galaxy, otherwise the identifier of the workflow in the public catalog."
        ),
    )
    name: str = Field(..., title="Name", description="The name of the workflow.")
    description: str = Field(default="", title="Description", description="Short annotation describing the workflow.")
    tags: list[str] = Field(default_factory=list, title="Tags", description="Tags associated with the workflow.")
    collections: list[str] = Field(
        default_factory=list,
        title="Collections",
        description="Names of the curated collections this workflow belongs to.",
    )
    number_of_steps: int | None = Field(
        default=None, title="Number of Steps", description="The number of steps in the workflow."
    )
    update_time: datetime | None = Field(
        default=None, title="Update Time", description="The last time the workflow was updated."
    )
    release: str | None = Field(
        default=None, title="Release", description="The release version of the workflow, if published with one."
    )
    doi: str | None = Field(default=None, title="DOI", description="The DOI of the workflow, if it has one.")
    external_url: str | None = Field(
        default=None,
        title="External URL",
        description="Link to the workflow on the external catalog that published it.",
    )
    owner: str | None = Field(
        default=None,
        title="Owner",
        description="Username of the account owning the workflow on this Galaxy, if it is hosted here.",
    )
    stored_workflow_id: str | None = Field(
        default=None,
        title="Stored Workflow ID",
        description=(
            "Encoded id of the stored workflow on this Galaxy. Only set when the workflow is hosted here, in which "
            "case it can be run directly."
        ),
    )
    trs_url: str | None = Field(
        default=None,
        title="TRS URL",
        description="Full TRS URL of the workflow version to import, pinned to its release when it has one.",
    )
    trs_fallback_url: str | None = Field(
        default=None,
        title="TRS Fallback URL",
        description=(
            "TRS URL of the workflow's development branch, to import when the TRS server has not yet published "
            "the release that trs_url pins."
        ),
    )
    missing_tools: list[str] | None = Field(
        default=None,
        title="Missing Tools",
        description=(
            "Ids of the tools this workflow uses that are not installed on this Galaxy in any version. Empty when "
            "the workflow will run here after import; null when this Galaxy did not check."
        ),
    )
    imported_workflow_id: str | None = Field(
        default=None,
        title="Imported Workflow ID",
        description=(
            "Encoded id of the requesting user's import of this catalog workflow, if they have one. With several "
            "imports, the most recent one. Always null for anonymous requests and for workflows hosted here."
        ),
    )
    imported_version: str | None = Field(
        default=None,
        title="Imported Version",
        description="The TRS version the user's import came from, such as v0.3, when it was recorded.",
    )


class CuratedWorkflowCollection(Model):
    name: str = Field(..., title="Name", description="The collection's name.")
    count: int = Field(..., title="Count", description="How many curated workflows belong to the collection.")


class CuratedWorkflowsIndexResponse(Model):
    source: CuratedWorkflowSourceEnum = Field(
        ...,
        title="Source",
        description=(
            "Where the listing came from: the public IWC catalog, this Galaxy's own curated owners, or a state "
            "indicating the catalog is being prepared or could not be reached."
        ),
    )
    total_matches: int = Field(
        ...,
        title="Total Matches",
        description="Total number of curated workflows matching the query, ignoring limit and offset.",
    )
    workflows: list[CuratedWorkflow] = Field(
        default_factory=list, title="Workflows", description="The requested page of curated workflows."
    )
    message: str | None = Field(
        default=None,
        title="Message",
        description="Human readable explanation shown when no workflows could be listed.",
    )
    collections: list[CuratedWorkflowCollection] = Field(
        default_factory=list,
        title="Collections",
        description=(
            "Every collection in the catalog with its size, largest first, regardless of the search. Empty when "
            "the listing has no collections, as for workflows curated on this Galaxy."
        ),
    )


class JobIndexSortByEnum(StrEnum):
    create_time = "create_time"
    update_time = "update_time"


class JobIndexQueryPayload(Model):
    states: list[str] | None = None
    user_details: bool = False
    user_id: DecodedDatabaseIdField | None = None
    tool_ids: list[str] | None = None
    tool_ids_like: list[str] | None = None
    date_range_min: OffsetNaiveDatetime | date | None = None
    date_range_max: OffsetNaiveDatetime | date | None = None
    history_id: DecodedDatabaseIdField | None = None
    workflow_id: DecodedDatabaseIdField | None = None
    invocation_id: DecodedDatabaseIdField | None = None
    implicit_collection_jobs_id: DecodedDatabaseIdField | None = None
    tool_request_id: DecodedDatabaseIdField | None = None
    order_by: JobIndexSortByEnum = JobIndexSortByEnum.update_time
    search: str | None = None
    limit: int = 500
    offset: int = 0


class InvocationSortByEnum(StrEnum):
    create_time = "create_time"
    update_time = "update_time"


class InvocationIndexQueryPayload(Model):
    workflow_id: int | None = Field(
        None, title="Workflow ID", description="Return only invocations for this Workflow ID"
    )
    history_id: int | None = Field(None, title="History ID", description="Return only invocations for this History ID")
    search: str | None = Field(
        None, title="Search", description="Return only invocations whose workflow or history matches these terms"
    )
    job_id: int | None = Field(None, title="Job ID", description="Return only invocations for this Job ID")
    user_id: int | None = Field(None, title="User ID", description="Return invocations for this User ID")
    date_range_min: OffsetNaiveDatetime | date | None = Field(
        None,
        title="Date Range Minimum",
        description=(
            "Return only invocations created on or after this date or time (e.g. '2014-01-01'). "
            "A date without a time means 00:00 UTC on that day."
        ),
    )
    date_range_max: OffsetNaiveDatetime | date | None = Field(
        None,
        title="Date Range Maximum",
        description=(
            "Return only invocations created on or before this date or time (e.g. '2014-01-31T23:59:59'). "
            "A date without a time means 00:00 UTC on that day, so the rest of that day is left out."
        ),
    )
    state: list[InvocationState] | None = Field(
        None,
        title="States",
        description=(
            "Return only invocations in one of these states. "
            "With `include_terminal=false`, only the non-terminal states given here can match."
        ),
    )
    sort_by: InvocationSortByEnum | None = Field(
        None, title="Sort By", description="Sort Workflow Invocations by this attribute"
    )
    sort_desc: bool = Field(default=False, description="Sort in descending order?")
    include_terminal: bool = Field(default=True, description="Set to false to only include terminal Invocations.")
    limit: int | None = Field(
        default=100,
        lt=1000,
    )
    offset: int | None = Field(default=0, description="Number of invocations to skip")
    include_nested_invocations: bool = True


class InvocationIndexPayload(InvocationIndexQueryPayload):
    instance: bool = Field(default=False, description="Is provided workflow id for Workflow instead of StoredWorkflow?")


PageSortByEnum = Literal["create_time", "title", "update_time", "username"]


class PageIndexQueryPayload(Model):
    deleted: bool = False
    limit: int | None = Field(default=100, lt=1000, title="Limit", description="Maximum number of pages to return.")
    offset: int | None = Field(default=0, title="Offset", description="Number of pages to skip.")
    show_own: bool | None = None
    show_published: bool | None = None
    show_shared: bool | None = None
    search: str | None = Field(default=None, title="Filter text", description="Freetext to search.")
    sort_by: PageSortByEnum = Field("update_time", title="Sort By", description="Sort pages by this attribute.")
    sort_desc: bool | None = Field(default=False, title="Sort descending", description="Sort in descending order.")
    user_id: DecodedDatabaseIdField | None = None
    invocation_id: DecodedDatabaseIdField | None = Field(
        default=None, title="Invocation ID", description="Filter pages by workflow invocation."
    )
    history_id: DecodedDatabaseIdField | None = Field(
        default=None, title="History ID", description="Filter pages by history."
    )


class CreateHistoryPayload(Model):
    name: str | None = Field(
        default=None,
        title="Name",
        description="The new history name.",
    )
    annotation: str | None = Field(
        default=None,
        max_length=MAX_ANNOTATION_SIZE,
        title="Annotation",
        description="The new history annotation.",
    )
    history_id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="History ID",
        description=(
            "The encoded ID of the history to copy. Provide this value only if you want to copy an existing history."
        ),
    )
    all_datasets: bool | None = Field(
        default=True,
        title="All Datasets",
        description=(
            "Whether to copy also deleted HDAs/HDCAs. Only applies when providing a `history_id` to copy from."
        ),
    )
    archive_source: str | None = Field(
        default=None,
        title="Archive Source",
        description=("The URL that will generate the archive to import when `archive_type='url'`. "),
    )
    archive_type: HistoryImportArchiveSourceType | None = Field(
        default=HistoryImportArchiveSourceType.url,
        title="Archive Type",
        description="The type of source from where the new history will be imported.",
    )
    archive_file: Any | None = Field(
        default=None,
        title="Archive File",
        description="Uploaded file information when importing the history from a file.",
    )


class CollectionElementIdentifier(Model):
    name: str | None = Field(
        None,
        title="Name",
        description="The name of the element.",
    )
    src: CollectionSourceType = Field(
        ...,
        title="Source",
        description="The source of the element.",
    )
    id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="ID",
        description="The encoded ID of the element.",
    )
    collection_type: CollectionType | None = OptionalCollectionTypeField
    element_identifiers: list["CollectionElementIdentifier"] | None = Field(
        default=None,
        title="Element Identifiers",
        description="List of elements that should be in the new sub-collection.",
    )
    tags: list[str] | None = Field(
        default=None,
        title="Tags",
        description="The list of tags associated with the element.",
    )


class CreateNewCollectionPayload(Model):
    collection_type: CollectionType | None = OptionalCollectionTypeField
    element_identifiers: list[CollectionElementIdentifier] | None = Field(
        default=None,
        title="Element Identifiers",
        description="List of elements that should be in the new collection.",
    )
    column_definitions: SampleSheetColumnDefinitions | None = Field(
        default=None,
        title="Column Definitions",
        description="Specify definitions for row data if collection_type is sample_sheet",
    )
    rows: SampleSheetRows | None = Field(
        default=None,
        title="Row data",
        description="Specify rows of metadata data corresponding to an identifier if collection_type is sample_sheet",
    )
    name: str | None = Field(
        default=None,
        title="Name",
        description="The name of the new collection.",
    )
    hide_source_items: bool | None = Field(
        default=False,
        title="Hide Source Items",
        description="Whether to mark the original HDAs as hidden.",
    )
    copy_elements: bool | None = Field(
        default=True,
        title="Copy Elements",
        description="Whether to create a copy of the source HDAs for the new collection.",
    )
    instance_type: DatasetCollectionInstanceType | None = Field(
        default="history",
        title="Instance Type",
        description="The type of the instance, either `history` (default) or `library`.",
    )
    history_id: DecodedDatabaseIdField | None = Field(
        default=None,
        description="The ID of the history that will contain the collection. Required if `instance_type=history`.",
    )
    folder_id: LibraryFolderDatabaseIdField | None = Field(
        default=None,
        description="The ID of the library folder that will contain the collection. Required if `instance_type=library`.",
    )
    fields_: str | list[FieldDict] | None = Field(
        default=[],
        description="List of fields to create for this collection. Set to 'auto' to guess fields from identifiers.",
        alias="fields",
    )


class ModelStoreFormat(StrEnum):
    """Available types of model stores for export."""

    TGZ = "tgz"
    TAR = "tar"
    TAR_DOT_GZ = "tar.gz"
    BAG_DOT_ZIP = "bag.zip"
    BAG_DOT_TAR = "bag.tar"
    BAG_DOT_TGZ = "bag.tgz"
    ROCRATE_ZIP = "rocrate.zip"
    BCO_JSON = "bco.json"

    @classmethod
    def is_compressed(cls, value: "ModelStoreFormat"):
        return value in [cls.TAR_DOT_GZ, cls.TGZ, cls.TAR, cls.ROCRATE_ZIP]

    @classmethod
    def is_bag(cls, value: "ModelStoreFormat"):
        return value in [cls.BAG_DOT_TAR, cls.BAG_DOT_TGZ, cls.BAG_DOT_ZIP]


class DiscardedDataType(StrEnum):
    """Options for handling discarded datasets on import."""

    # Don't allow discarded 'okay' datasets on import, datasets will be marked deleted.
    FORBID = "forbid"
    # Allow datasets to be imported as DISCARDED datasets that are not deleted if file data is unavailable.
    ALLOW = "allow"
    # Import all datasets as discarded regardless of whether file data is available in the store.
    FORCE = "force"


class StoreContentSource(Model):
    store_content_uri: str | None = None
    store_dict: dict[str, Any] | None = None
    model_store_format: Optional["ModelStoreFormat"] = None
    discarded_data: DiscardedDataType = Field(
        default=DiscardedDataType.ALLOW,
        title="Discarded Data",
        description="How to handle datasets with unavailable data. 'forbid': mark as deleted, "
        "'allow': import as discarded but not deleted, 'force': import all datasets as discarded "
        "regardless of whether file data is available (useful for importing metadata only).",
    )


class CreateHistoryFromStore(StoreContentSource):
    pass


class StoreExportPayload(Model):
    model_store_format: ModelStoreFormat = Field(
        default=ModelStoreFormat.TAR_DOT_GZ,
        description="format of model store to export",
    )
    include_files: bool = Field(
        default=True,
        description="include materialized files in export when available",
    )
    include_deleted: bool = Field(
        default=False,
        title="Include deleted",
        description="Include file contents for deleted datasets (if include_files is True).",
    )
    include_hidden: bool = Field(
        default=False,
        title="Include hidden",
        description="Include file contents for hidden datasets (if include_files is True).",
    )


class ShortTermStoreExportPayload(StoreExportPayload):
    short_term_storage_request_id: UUID
    duration: OptionalNumberT = None


class BcoGenerationParametersMixin(BaseModel):
    bco_merge_history_metadata: bool = Field(
        default=False, description="When reading tags/annotations to generate BCO object include history metadata."
    )
    bco_override_environment_variables: dict[str, str] | None = Field(
        default=None,
        description="Override environment variables for 'execution_domain' when generating BioCompute object.",
    )
    bco_override_empirical_error: dict[str, str] | None = Field(
        default=None,
        description="Override empirical error for 'error domain' when generating BioCompute object.",
    )
    bco_override_algorithmic_error: dict[str, str] | None = Field(
        default=None,
        description="Override algorithmic error for 'error domain' when generating BioCompute object.",
    )
    bco_override_xref: list[XrefItem] | None = Field(
        default=None,
        description="Override xref for 'description domain' when generating BioCompute object.",
    )


class WriteStoreToPayload(StoreExportPayload):
    target_uri: str = Field(
        ...,
        title="Target URI",
        description="Galaxy Files URI to write mode store content to.",
    )
    ignore_errors: bool | None = Field(
        default=None,
        description=(
            "Last resort. If True, skip serialization errors caused by missing "
            "provenance (e.g. orphan implicit collection job associations, null "
            "job param refs from older histories that pre-date collections) "
            "instead of failing. For history exports, datasets in state ok whose "
            "file cannot be found in the object store are exported as discarded, "
            "without file contents. Exported data may be incomplete or corrupt."
        ),
    )


class ObjectExportResponseBase(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="The encoded database ID of the export request.",
    )
    ready: bool = Field(
        ...,
        title="Ready",
        description="Whether the export has completed successfully and the archive is ready",
    )
    preparing: bool = Field(
        ...,
        title="Preparing",
        description="Whether the archive is currently being built or in preparation.",
    )
    up_to_date: bool = Field(
        ...,
        title="Up to Date",
        description="False, if a new export archive should be generated.",
    )


class JobExportHistoryArchiveModel(ObjectExportResponseBase):
    job_id: EncodedDatabaseIdField = Field(
        ...,
        title="Job ID",
        description="The encoded database ID of the job that generated this history export archive.",
    )
    download_url: RelativeUrl = Field(
        ...,
        title="Download URL",
        description="Relative API URL to download the exported history archive.",
    )
    external_download_latest_url: AnyUrl = Field(
        ...,
        title="External Download Latest URL",
        description="Fully qualified URL to download the latests version of the exported history archive.",
    )
    external_download_permanent_url: AnyUrl = Field(
        ...,
        title="External Download Permanent URL",
        description="Fully qualified URL to download this particular version of the exported history archive.",
    )


class ExportObjectType(StrEnum):
    """Types of objects that can be exported."""

    HISTORY = "history"
    INVOCATION = "invocation"


def _store_export_payload_discriminator(value: Any) -> str:
    # Route untagged persisted/constructed payloads to the right union branch
    # without requiring a tag field on the payload classes themselves.
    if isinstance(value, dict):
        return "short_term" if "short_term_storage_request_id" in value else "write"
    return "short_term" if isinstance(value, ShortTermStoreExportPayload) else "write"


class ExportObjectRequestMetadata(Model):
    object_id: EncodedDatabaseIdField
    object_type: ExportObjectType
    user_id: EncodedDatabaseIdField | None = None
    payload: Annotated[
        Annotated[WriteStoreToPayload, Tag("write")] | Annotated[ShortTermStoreExportPayload, Tag("short_term")],
        Discriminator(_store_export_payload_discriminator),
    ]


class ExportObjectResultMetadata(Model):
    success: bool
    uri: str | None = None
    error: str | None = None

    @model_validator(mode="after")
    def validate_success(self):
        """
        Ensure successful exports do not have error text.
        """
        if self.success and self.error is not None:
            raise ValueError("successful exports cannot have error text")

        return self

    @model_validator(mode="after")
    def validate_uri(self):
        """
        Ensure unsuccessful exports do not have a URI.
        """

        if not self.success and self.uri:
            raise ValueError("unsuccessful exports cannot have a URI")

        return self


class ExportObjectMetadata(Model):
    request_data: ExportObjectRequestMetadata
    result_data: ExportObjectResultMetadata | None = None

    def is_short_term(self):
        """Whether the export is a short term export."""
        return isinstance(self.request_data.payload, ShortTermStoreExportPayload)

    def is_ready(self):
        """Whether the export has finished and it's ready to be used."""
        return self.result_data is not None and self.result_data.success


class ObjectExportTaskResponse(ObjectExportResponseBase):
    task_uuid: UUID4 = Field(
        ...,
        title="Task ID",
        description="The identifier of the task processing the export.",
    )
    create_time: datetime = CreateTimeField
    export_metadata: ExportObjectMetadata | None = None


class JobExportHistoryArchiveListResponse(RootModel):
    root: list[JobExportHistoryArchiveModel]


class ExportTaskListResponse(RootModel):
    root: list[ObjectExportTaskResponse]
    __accept_type__ = "application/vnd.galaxy.task.export+json"


class ArchiveHistoryRequestPayload(Model):
    archive_export_id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="Export Record ID",
        description=(
            "The encoded ID of the export record to associate with this history archival."
            "This is used to be able to recover the history from the export record."
        ),
    )
    purge_history: bool = Field(
        default=False,
        title="Purge History",
        description="Whether to purge the history after archiving it. It requires an `archive_export_id` to be set.",
    )


class ExportRecordData(WriteStoreToPayload):
    """Data of an export record associated with a history that was archived."""

    # Initially this is just a WriteStoreToPayload, but we may want to add more data to
    # this in the future to support more complex export scenarios or target destinations.
    pass


class ExportAssociationData(Model):
    export_record_data: ExportRecordData | None = Field(
        default=None,
        title="Export Record Data",
        description="The export record data associated with this archived history. Used to recover the history.",
    )


class ArchivedHistorySummary(HistorySummary, ExportAssociationData):
    pass


class ArchivedHistoryDetailed(HistoryDetailed, ExportAssociationData):
    pass


@partial_model()
class CustomArchivedHistoryView(CustomHistoryView, ExportAssociationData):
    """Archived History Response with all optional fields.

    It is used for serializing only specific attributes using the "keys"
    query parameter.
    """

    pass


AnyArchivedHistoryView = Annotated[
    CustomArchivedHistoryView | ArchivedHistoryDetailed | ArchivedHistorySummary,
    Field(union_mode="left_to_right"),
]


class LabelValuePair(Model):
    """Generic Label/Value pair model."""

    label: str = Field(
        ...,
        title="Label",
        description="The label of the item.",
    )
    value: str = Field(
        ...,
        title="Value",
        description="The value of the item.",
    )


class CustomBuildsMetadataResponse(Model):
    installed_builds: list[LabelValuePair] = Field(
        ...,
        title="Installed Builds",
        description="TODO",
    )
    fasta_hdas: list[LabelValuePair] = Field(
        ...,
        title="Fasta HDAs",
        description=(
            "A list of label/value pairs with all the datasets of type `FASTA` contained in the History.\n"
            " - `label` is item position followed by the name of the dataset.\n"
            " - `value` is the encoded database ID of the dataset.\n"
        ),
    )


class JobIdResponse(Model):
    """Contains the ID of the job associated with a particular request."""

    job_id: JobId


class JobBaseModel(Model, WithModelClass):
    id: JobId
    history_id: EncodedDatabaseIdField | None = Field(
        None,
        title="History ID",
        description="The encoded ID of the history associated with this item.",
    )
    model_class: JOB_MODEL_CLASS = ModelClassField(JOB_MODEL_CLASS)
    tool_id: str = Field(
        ...,
        title="Tool ID",
        description="Identifier of the tool that generated this job.",
    )
    state: JobState = Field(
        ...,
        title="State",
        description="Current state of the job.",
    )
    exit_code: int | None = Field(
        None,
        title="Exit Code",
        description="The exit code returned by the tool. Can be unset if the job is not completed yet.",
    )
    create_time: datetime = CreateTimeField
    update_time: datetime = UpdateTimeField
    galaxy_version: str | None = Field(
        default=None,
        title="Galaxy Version",
        description="The (major) version of Galaxy used to create this job.",
        examples=["21.05"],
    )


class JobImportHistoryResponse(JobBaseModel):
    message: str = Field(
        ...,
        title="Message",
        description="Text message containing information about the history import.",
    )


class ItemStateSummary(Model):
    id: EncodedDatabaseIdField
    populated_state: DatasetCollectionPopulatedState = PopulatedStateField
    states: dict[JobState, int] = Field(
        {}, title="States", description=("A dictionary of job states and the number of jobs in that state.")
    )


class JobStateSummary(ItemStateSummary):
    model: Literal["Job"] = ModelClassField(Literal["Job"])


class ImplicitCollectionJobsStateSummary(ItemStateSummary):
    model: Literal["ImplicitCollectionJobs"] = ModelClassField(Literal["ImplicitCollectionJobs"])


class WorkflowInvocationStateSummary(ItemStateSummary):
    model: Literal["WorkflowInvocation"] = ModelClassField(Literal["WorkflowInvocation"])


class JobSummary(JobBaseModel):
    """Basic information about a job."""

    external_id: str | None = Field(
        None,
        title="External ID",
        description="The job id used by the external job runner (Condor, Pulsar, etc.). Only administrator can see this value.",
    )
    handler: str | None = Field(
        None,
        title="Job Handler",
        description="The job handler process assigned to handle this job. Only administrator can see this value.",
    )
    job_runner_name: str | None = Field(
        None,
        title="Job Runner Name",
        description="Name of the job runner plugin that handles this job. Only administrator can see this value.",
    )
    command_line: str | None = Field(
        None,
        title="Command Line",
        description=(
            "The command line produced by the job. "
            "Users can see this value if allowed in the configuration, administrator can always see this value."
        ),
    )
    user_email: str | None = Field(
        None,
        title="User Email",
        description=(
            "The email of the user that owns this job. Only the owner of the job and administrators can see this value."
        ),
    )
    user_id: EncodedDatabaseIdField | None = Field(
        None,
        title="User ID",
        description="The encoded ID of the user that owns this job.",
    )


class DatasetSourceIdBase(Model):
    src: DatasetSourceType = Field(
        ...,
        title="Source",
        description="The source of this dataset, either `hda` or `ldda` depending of its origin.",
    )


class DatasetSourceId(DatasetSourceIdBase):
    id: DecodedDatabaseIdField


class EncodedDatasetSourceId(DatasetSourceIdBase):
    id: EncodedDatabaseIdField


class EncodedDataItemSourceId(Model):
    id: EncodedDatabaseIdField
    src: DataItemSourceType = Field(
        ...,
        title="Source",
        description="The source of this dataset, either `hda`, `ldda`, `hdca`, `dce` or `dc` depending of its origin.",
    )


class EncodedJobParameterHistoryItem(EncodedDataItemSourceId):
    hid: int | None = None
    name: str


class DatasetJobInfo(DatasetSourceId):
    uuid: UuidField


class JobDetails(JobSummary):
    command_version: str = Field(
        ...,
        title="Command Version",
        description="Tool version indicated during job execution.",
    )
    params: Any = Field(
        None,
        title="Parameters",
        description=(
            "Object containing all the parameters of the tool associated with this job. "
            "The specific parameters depend on the tool itself."
        ),
    )
    inputs: dict[str, DatasetJobInfo] = Field(
        {},
        title="Inputs",
        description="Dictionary mapping all the tool inputs (by name) with the corresponding dataset information.",
    )
    outputs: dict[str, DatasetJobInfo] = Field(
        {},
        title="Outputs",
        description="Dictionary mapping all the tool outputs (by name) with the corresponding dataset information.",
    )


class JobMetric(Model):
    title: str = Field(
        ...,
        title="Title",
        description="A descriptive title for this metric.",
    )
    value: str = Field(
        ...,
        title="Value",
        description="The textual representation of the metric value.",
    )
    plugin: str = Field(
        ...,
        title="Plugin",
        description="The instrumenter plugin that generated this metric.",
    )
    name: str = Field(
        ...,
        title="Name",
        description="The name of the metric variable.",
    )
    raw_value: str = Field(
        ...,
        title="Raw Value",
        description="The raw value of the metric as a string.",
    )
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "title": "Job Start Time",
                "value": "2021-02-25 14:55:40",
                "plugin": "core",
                "name": "start_epoch",
                "raw_value": "1614261340.0000000",
            }
        }
    )


class WorkflowJobMetric(JobMetric):
    tool_id: str
    job_id: str
    step_index: int | str  # int for top-level steps, str for subworkflow steps (e.g., "1.0")
    step_label: str | None


class JobMetricCollection(RootModel):
    """Represents a collection of metrics associated with a Job."""

    root: list[JobMetric] = Field(
        [],
        title="Job Metrics",
        description="Collections of metrics provided by `JobInstrumenter` plugins on a particular job.",
    )


class JobFullDetails(JobDetails):
    tool_stdout: str = Field(
        ...,
        title="Tool Standard Output",
        description="The captured standard output of the tool executed by the job.",
    )
    tool_stderr: str = Field(
        ...,
        title="Tool Standard Error",
        description="The captured standard error of the tool executed by the job.",
    )
    job_stdout: str = Field(
        ...,
        title="Job Standard Output",
        description="The captured standard output of the job execution.",
    )
    job_stderr: str = Field(
        ...,
        title="Job Standard Error",
        description="The captured standard error of the job execution.",
    )
    stdout: str = Field(  # Redundant? it seems to be (tool_stdout + "\n" + job_stdout)
        ...,
        title="Standard Output",
        description="Combined tool and job standard output streams.",
    )
    stderr: str = Field(  # Redundant? it seems to be (tool_stderr + "\n" + job_stderr)
        ...,
        title="Standard Error",
        description="Combined tool and job standard error streams.",
    )
    job_messages: list[str] = Field(
        ...,
        title="Job Messages",
        description="List with additional information and possible reasons for a failed job.",
    )
    job_metrics: JobMetricCollection | None = Field(
        None,
        title="Job Metrics",
        description=(
            "Collections of metrics provided by `JobInstrumenter` plugins on a particular job. "
            "Only administrators can see these metrics."
        ),
    )


class StoredWorkflowSummary(Model, WithModelClass):
    id: EncodedDatabaseIdField
    model_class: STORED_WORKFLOW_MODEL_CLASS = ModelClassField(STORED_WORKFLOW_MODEL_CLASS)
    create_time: datetime = CreateTimeField
    update_time: datetime = UpdateTimeField
    name: str = Field(
        ...,
        title="Name",
        description="The name of the history.",
    )
    url: RelativeUrlField
    published: bool = Field(
        ...,
        title="Published",
        description="Whether this workflow is currently publicly available to all users.",
    )
    annotations: list[str] | None = (
        Field(  # Inconsistency? Why workflows summaries use a list instead of an optional string?
            None,
            title="Annotations",
            description="An list of annotations to provide details or to help understand the purpose and usage of this workflow.",
        )
    )
    tags: TagCollection
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether this item is marked as deleted.",
    )
    hidden: bool = Field(
        ...,
        title="Hidden",
        description="TODO",
    )
    owner: str = Field(
        ...,
        title="Owner",
        description="The name of the user who owns this workflow.",
    )
    latest_workflow_uuid: UUID4 | None = Field(
        None,
        title="Latest workflow UUID",
        description="TODO",
    )
    number_of_steps: int | None = Field(
        None,
        title="Number of Steps",
        description="The number of steps that make up this workflow.",
    )
    show_in_tool_panel: bool | None = Field(
        None,
        title="Show in Tool Panel",
        description="Whether to display this workflow in the Tools Panel.",
    )


class WorkflowInput(Model):
    label: str | None = Field(
        ...,
        title="Label",
        description="Label of the input.",
    )
    value: Any | None = Field(
        ...,
        title="Value",
        description="TODO",
    )
    uuid: UUID4 | None = Field(
        ...,
        title="UUID",
        description="Universal unique identifier of the input.",
    )


class WorkflowOutput(Model):
    label: str | None = Field(
        None,
        title="Label",
        description="Label of the output.",
    )
    output_name: str = Field(
        ...,
        title="Output Name",
        description="The name assigned to the output.",
    )
    uuid: UUID4 | None = Field(
        None,
        title="UUID",
        description="Universal unique identifier of the output.",
    )


class InputStep(Model):
    source_step: int = Field(
        ...,
        title="Source Step",
        description="The identifier of the workflow step connected to this particular input.",
    )
    step_output: str = Field(
        ...,
        title="Step Output",
        description="The name of the output generated by the source step.",
    )


class WorkflowStepBase(Model):
    id: int = Field(
        ...,
        title="ID",
        description="The identifier of the step. It matches the index order of the step inside the workflow.",
    )
    annotation: str | None = AnnotationField
    input_steps: dict[str, InputStep] = Field(
        ...,
        title="Input Steps",
        description="A dictionary containing information about the inputs connected to this workflow step.",
    )
    when: str | None
    # TODO: these should move to ToolStep, however we might be breaking scripts that iterate over steps and
    # assume tool_id is a valid key for every step.
    tool_id: str | None = Field(
        None, title="Tool ID", description="The unique name of the tool associated with this step."
    )
    tool_uuid: UUID4 | None = Field(
        None,
        title="Tool UUID",
        description="The universal unique identifier of the tool associated with this step. Takes precedence over tool_id if set.",
    )
    tool_version: str | None = Field(
        None, title="Tool Version", description="The version of the tool associated with this step."
    )
    tool_inputs: Any = Field(None, title="Tool Inputs", description="TODO")


class InputDataStep(WorkflowStepBase):
    type: Literal["data_input"]


class InputDataCollectionStep(WorkflowStepBase):
    type: Literal["data_collection_input"]


class InputParameterStep(WorkflowStepBase):
    type: Literal["parameter_input"]


class PauseStep(WorkflowStepBase):
    type: Literal["pause"]


class ToolStep(WorkflowStepBase):
    type: Literal["tool"]


class SubworkflowStep(WorkflowStepBase):
    type: Literal["subworkflow"]
    workflow_id: EncodedDatabaseIdField = Field(
        ..., title="Workflow ID", description="The encoded ID of the workflow that will be run on this step."
    )


class Thing(Model):
    class_: str = Field(..., alias="class", title="Class", description="The class representing this thing.")
    name: str | None = Field(None, title="Name", description="The name of the thing.")
    alternate_name: str | None = Field(
        None,
        alias="alternateName",
        title="Alternate Name",
    )
    description: str | None = Field(
        None,
        title="Description",
    )
    identifier: str | None = Field(None, title="Identifier")
    image: AnyHttpUrl | None = Field(
        None,
        title="Image URL",
    )
    url: AnyHttpUrl | None = Field(
        None,
        title="URL",
    )


class Creator(Thing):
    class_: str = Field(..., alias="class", title="Class", description="The class representing this creator.")
    name: str | None = Field(None, title="Name", description="The name of the creator.")
    address: str | None = Field(
        None,
        title="Address",
    )
    email: str | None = Field(
        None,
        title="Email",
    )
    fax_number: str | None = Field(
        None,
        alias="faxNumber",
        title="Fax Number",
    )
    identifier: str | None = Field(None, title="Identifier", description="Identifier (typically an orcid.org ID)")
    telephone: str | None = Field(
        None,
        title="Telephone",
    )


class CreatorOrganization(Creator):
    class_: str = Field(
        "Organization",
        alias="class",
    )


class Person(Creator):
    class_: str = Field(
        "Person",
        alias="class",
    )
    family_name: str | None = Field(
        None,
        alias="familyName",
        title="Family Name",
    )
    givenName: str | None = Field(
        None,
        alias="givenName",
        title="Given Name",
    )
    honorific_prefix: str | None = Field(
        None,
        alias="honorificPrefix",
        title="Honorific Prefix",
        description="Honorific Prefix (e.g. Dr/Mrs/Mr)",
    )
    honorific_suffix: str | None = Field(
        None, alias="honorificSuffix", title="Honorific Suffix", description="Honorific Suffix (e.g. M.D.)"
    )
    job_title: str | None = Field(
        None,
        alias="jobTitle",
        title="Job Title",
    )


class Grant(Thing):
    class_: str = Field(
        "Grant",
        alias="class",
    )


class BasedOnWork(Thing):
    """An upstream work (https://schema.org/isBasedOn) a workflow was derived from, e.g. an nf-core pipeline."""

    class_: str = Field(
        "SoftwareSourceCode",
        alias="class",
        description="The schema.org class of the upstream work, e.g. SoftwareSourceCode or ComputationalWorkflow.",
    )
    name: str = Field(..., title="Name", description="The name of the upstream work.")
    version: str | None = Field(None, title="Version", description="The version of the upstream work.")
    license: str | None = Field(
        None, title="License", description="SPDX Identifier of the license of the upstream work."
    )
    creator: list[Person | CreatorOrganization] | None = Field(
        None,
        title="Creator",
        description="The creators of the upstream work.",
    )


class Input(Model):
    name: str = Field(..., title="Name", description="The name of the input.")
    description: str = Field(..., title="Description", description="The annotation or description of the input.")


class Output(Model):
    name: str = Field(..., title="Name", description="The name of the output.")
    type: str = Field(..., title="Type", description="The extension or type of output.")


class InputConnection(Model):
    id: int = Field(..., title="ID", description="The identifier of the input.")
    output_name: str = Field(
        ...,
        title="Output Name",
        description="The name assigned to the output.",
    )
    input_subworkflow_step_id: int | None = Field(
        None,
        title="Input Subworkflow Step ID",
        description="TODO",
    )


class WorkflowStepLayoutPosition(Model):
    """Position and dimensions of the workflow step represented by a box on the graph."""

    bottom: int = Field(..., title="Bottom", description="Position in pixels of the bottom of the box.")
    top: int = Field(..., title="Top", description="Position in pixels of the top of the box.")
    left: int = Field(..., title="Left", description="Left margin or left-most position of the box.")
    right: int = Field(..., title="Right", description="Right margin or right-most position of the box.")
    x: int = Field(..., title="X", description="Horizontal pixel coordinate of the top right corner of the box.")
    y: int = Field(..., title="Y", description="Vertical pixel coordinate of the top right corner of the box.")
    height: int = Field(..., title="Height", description="Height of the box in pixels.")
    width: int = Field(..., title="Width", description="Width of the box in pixels.")


InvocationsStateCounts = RootModel[dict[str, int]]


class WorkflowStepToExportBase(Model):
    id: int = Field(
        ...,
        title="ID",
        description="The identifier of the step. It matches the index order of the step inside the workflow.",
    )
    type: str = Field(..., title="Type", description="The type of workflow module.")
    name: str = Field(..., title="Name", description="The descriptive name of the module or step.")
    annotation: str | None = AnnotationField
    tool_id: str | None = Field(  # Duplicate of `content_id` or viceversa?
        None, title="Tool ID", description="The unique name of the tool associated with this step."
    )
    uuid: UUID4 = Field(
        ...,
        title="UUID",
        description="Universal unique identifier of the workflow.",
    )
    label: str | None = Field(
        None,
        title="Label",
    )
    inputs: list[Input] = Field(
        ...,
        title="Inputs",
        description="TODO",
    )
    outputs: list[Output] = Field(
        ...,
        title="Outputs",
        description="TODO",
    )
    input_connections: dict[str, InputConnection] = Field(
        {},
        title="Input Connections",
        description="TODO",
    )
    position: WorkflowStepLayoutPosition = Field(
        ...,
        title="Position",
        description="Layout position of this step in the graph",
    )
    workflow_outputs: list[WorkflowOutput] = Field(
        [], title="Workflow Outputs", description="Workflow outputs associated with this step."
    )


class WorkflowStepToExport(WorkflowStepToExportBase):
    content_id: str | None = Field(None, title="Content ID", description="TODO")  # Duplicate of `tool_id` or viceversa?
    tool_version: str | None = Field(
        None, title="Tool Version", description="The version of the tool associated with this step."
    )
    tool_state: Json = Field(
        ...,
        title="Tool State",
        description="JSON string containing the serialized representation of the persistable state of the step.",
    )
    errors: str | None = Field(
        None,
        title="Errors",
        description="An message indicating possible errors in the step.",
    )


class ToolShedRepositorySummary(Model):
    name: str = Field(
        ...,
        title="Name",
        description="The name of the repository.",
    )
    owner: str = Field(
        ...,
        title="Owner",
        description="The owner of the repository.",
    )
    changeset_revision: str = Field(
        ...,
        title="Changeset Revision",
        description="TODO",
    )
    tool_shed: str = Field(
        ...,
        title="Tool Shed",
        description="The Tool Shed base URL.",
    )


class PostJobAction(Model):
    action_type: str = Field(
        ...,
        title="Action Type",
        description="The type of action to run.",
    )
    output_name: str = Field(
        ...,
        title="Output Name",
        description="The name of the output that will be affected by the action.",
    )
    action_arguments: dict[str, Any] = Field(
        ...,
        title="Action Arguments",
        description="Any additional arguments needed by the action.",
    )


class WorkflowToolStepToExport(WorkflowStepToExportBase):
    tool_shed_repository: ToolShedRepositorySummary = Field(
        ..., title="Tool Shed Repository", description="Information about the origin repository of this tool."
    )
    post_job_actions: dict[str, PostJobAction] = Field(
        ..., title="Post-job Actions", description="Set of actions that will be run when the job finish."
    )


class SubworkflowStepToExport(WorkflowStepToExportBase):
    subworkflow: "WorkflowToExport" = Field(
        ..., title="Subworkflow", description="Full information about the subworkflow associated with this step."
    )


class WorkflowToExport(Model):
    a_galaxy_workflow: str = Field(  # Is this meant to be a bool instead?
        "true", title="Galaxy Workflow", description="Whether this workflow is a Galaxy Workflow."
    )
    format_version: str = Field(
        "0.1",
        alias="format-version",  # why this field uses `-` instead of `_`?
        title="Galaxy Workflow",
        description="Whether this workflow is a Galaxy Workflow.",
    )
    name: str = Field(..., title="Name", description="The name of the workflow.")
    annotation: str | None = AnnotationField
    tags: TagCollection
    uuid: UUID4 | None = Field(
        None,
        title="UUID",
        description="Universal unique identifier of the workflow.",
    )
    creator: list[Person | CreatorOrganization] | None = Field(
        None,
        title="Creator",
        description=("Additional information about the creator (or multiple creators) of this workflow."),
    )
    is_based_on: list[BasedOnWork] | None = Field(
        None,
        title="Is Based On",
        description="Upstream works (e.g. a pipeline in another workflow language) this workflow was derived from.",
    )
    license: str | None = Field(
        None, title="License", description="SPDX Identifier of the license associated with this workflow."
    )
    version: int = Field(
        ..., title="Version", description="The version of the workflow represented by an incremental number."
    )
    steps: dict[int, SubworkflowStepToExport | WorkflowToolStepToExport | WorkflowStepToExport] = Field(
        {}, title="Steps", description="A dictionary with information about all the steps of the workflow."
    )


# Roles -----------------------------------------------------------------

RoleIdField = Annotated[EncodedDatabaseIdField, Field(title="ID", description="Encoded ID of the role")]
RoleNameField = Annotated[str, Field(title="Name", description="Name of the role")]
RoleDescriptionField = Annotated[str, Field(title="Description", description="Description of the role")]


class BasicRoleModel(Model):
    id: RoleIdField
    name: RoleNameField
    type: str = Field(title="Type", description="Type or category of the role")


class RoleModelResponse(BasicRoleModel, WithModelClass):
    description: RoleDescriptionField | None
    url: RelativeUrlField
    model_class: Literal["Role"] = ModelClassField(Literal["Role"])


class RoleDefinitionModel(Model):
    name: RoleNameField
    description: RoleDescriptionField
    user_ids: list[DecodedDatabaseIdField] | None = Field(title="User IDs", default=[])
    group_ids: list[DecodedDatabaseIdField] | None = Field(title="Group IDs", default=[])
    role_type: Literal["admin", "user_tool_create", "user_tool_execute"] = "admin"


class RoleUpdatePayload(Model):
    name: RoleNameField | None = None
    description: RoleDescriptionField | None = None
    user_ids: list[DecodedDatabaseIdField] | None = Field(
        default=None,
        title="User IDs",
        description="Users to associate with the role, replacing the current ones. Omit to leave them unchanged.",
    )
    group_ids: list[DecodedDatabaseIdField] | None = Field(
        default=None,
        title="Group IDs",
        description="Groups to associate with the role, replacing the current ones. Omit to leave them unchanged.",
    )


class RoleListResponse(RootModel):
    root: list[RoleModelResponse]


class RoleUserResponse(Model):
    id: EncodedDatabaseIdField
    email: str = UserEmailField


class RoleUserListResponse(RootModel):
    root: list[RoleUserResponse]


class GroupModelListResponse(RootModel):
    root: list[GroupModel]


class UserRolesUpdatePayload(Model):
    role_ids: list[DecodedDatabaseIdField] = Field(
        title="Role IDs",
        description="Roles to associate with the user, replacing the current ones. The user's private role is always kept.",
    )


class UserGroupsUpdatePayload(Model):
    group_ids: list[DecodedDatabaseIdField] = Field(
        title="Group IDs",
        description="Groups the user is a member of, replacing the current ones.",
    )


# The tuple should probably be another proper model instead?
# Keeping it as a Tuple for now for backward compatibility
# TODO: Use Tuple again when `make update-client-api-schema` supports them
RoleNameIdTuple = list[str]  # Tuple[str, DecodedDatabaseIdField]

# Group_Roles -----------------------------------------------------------------


class GroupRoleResponse(Model):
    id: RoleIdField
    name: RoleNameField
    url: RelativeUrlField


class GroupRoleListResponse(RootModel):
    root: list[GroupRoleResponse]


# Users -----------------------------------------------------------------------
# Group_Users -----------------------------------------------------------------


class GroupUserResponse(Model):
    id: EncodedDatabaseIdField
    email: str = UserEmailField
    url: RelativeUrlField


class GroupUserListResponse(RootModel):
    root: list[GroupUserResponse]


class ImportToolDataBundleUriSource(Model):
    src: Literal["uri"] = Field(title="src", description="Indicates that the tool data should be resolved by a URI.")
    uri: str = Field(
        title="uri",
        description="URI to fetch tool data bundle from (file:// URIs are fine because this is an admin-only operation)",
    )


class ImportToolDataBundleDatasetSource(Model):
    src: Literal["hda", "ldda"] = Field(
        title="src", description="Indicates that the tool data should be resolved from a dataset."
    )
    id: DecodedDatabaseIdField


ImportToolDataBundleSource = ImportToolDataBundleDatasetSource | ImportToolDataBundleUriSource


class ToolShedRepository(Model):
    tool_shed_url: str = Field(
        title="Tool Shed URL", default="https://toolshed.g2.bx.psu.edu/", description="Tool Shed target"
    )
    name: str = Field(title="Name", description="Name of repository")
    owner: str = Field(title="Owner", description="Owner of repository")


class ToolShedRepositoryChangeset(ToolShedRepository):
    changeset_revision: str


class InstalledRepositoryToolShedStatus(Model):
    # See https://github.com/galaxyproject/galaxy/issues/10453 , bad booleans
    # See https://github.com/galaxyproject/galaxy/issues/16135 , optional fields
    latest_installable_revision: str | None = Field(
        None, title="Latest installed revision", description="Most recent version available on the tool shed"
    )
    revision_update: str
    revision_upgrade: str | None = None
    repository_deprecated: str | None = Field(
        None, title="Repository deprecated", description="Repository has been depreciated on the tool shed"
    )


class InstalledToolShedRepository(Model, WithModelClass):
    model_class: Literal["ToolShedRepository"] = ModelClassField(Literal["ToolShedRepository"])
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Encoded ID of the install tool shed repository.",
    )
    status: str
    name: str = Field(title="Name", description="Name of repository")
    owner: str = Field(title="Owner", description="Owner of repository")
    deleted: bool
    # This should be an int... but it would break backward compatiblity. Probably switch it at some point anyway?
    ctx_rev: str | None = Field(
        title="Changeset revision number",
        description="The linearized 0-based index of the changeset on the tool shed (0, 1, 2,...)",
    )
    error_message: str = Field("Installation error message, the empty string means no error was recorded")
    installed_changeset_revision: str = Field(
        title="Installed changeset revision",
        description="Initially installed changeset revision. Used to construct path to repository within Galaxies filesystem. Does not change if a repository is updated.",
    )
    tool_shed: str = Field(title="Tool shed", description="Hostname of the tool shed this was installed from")
    dist_to_shed: bool
    uninstalled: bool
    changeset_revision: str = Field(
        title="Changeset revision", description="Changeset revision of the repository - a mercurial commit hash"
    )
    tool_shed_status: InstalledRepositoryToolShedStatus | None = Field(
        None, title="Latest updated status from the tool shed"
    )


class InstalledToolShedRepositories(RootModel):
    root: list[InstalledToolShedRepository]


CheckForUpdatesResponseStatusT = Literal["ok", "error"]


class CheckForUpdatesResponse(Model):
    status: CheckForUpdatesResponseStatusT = Field(title="Status", description="'ok' or 'error'")
    message: str = Field(
        title="Message", description="Unstructured description of tool shed updates discovered or failure"
    )


# Libraries -----------------------------------------------------------------


class LibraryPermissionScope(StrEnum):
    current = "current"
    available = "available"


class LibraryLegacySummary(Model, WithModelClass):
    model_class: Literal["Library"] = ModelClassField(Literal["Library"])
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="Encoded ID of the Library.",
    )
    name: str = Field(
        ...,
        title="Name",
        description="The name of the Library.",
    )
    description: str | None = Field(
        "",
        title="Description",
        description="A detailed description of the Library.",
    )
    synopsis: str | None = Field(
        None,
        title="Description",
        description="A short text describing the contents of the Library.",
    )
    root_folder_id: EncodedLibraryFolderDatabaseIdField = Field(
        ...,
        title="Root Folder ID",
        description="Encoded ID of the Library's base folder.",
    )
    create_time: datetime = Field(
        ...,
        title="Create Time",
        description="The time and date this item was created.",
    )
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether this Library has been deleted.",
    )


class LibrarySummary(LibraryLegacySummary):
    create_time_pretty: str = Field(  # This is somewhat redundant, maybe the client can do this with `create_time`?
        ...,
        title="Create Time Pretty",
        description="Nice time representation of the creation date.",
        examples=["2 months ago"],
    )
    public: bool = Field(
        ...,
        title="Public",
        description="Whether this Library has been deleted.",
    )
    can_user_add: bool = Field(
        ...,
        title="Can User Add",
        description="Whether the current user can add contents to this Library.",
    )
    can_user_modify: bool = Field(
        ...,
        title="Can User Modify",
        description="Whether the current user can modify this Library.",
    )
    can_user_manage: bool = Field(
        ...,
        title="Can User Manage",
        description="Whether the current user can manage the Library and its contents.",
    )


class LibrarySummaryList(RootModel):
    root: list[LibrarySummary] = Field(
        default=[],
        title="List with summary information of Libraries.",
    )


class CreateLibraryPayload(Model):
    name: str = Field(
        ...,
        title="Name",
        description="The name of the Library.",
    )
    description: str | None = Field(
        "",
        title="Description",
        description="A detailed description of the Library.",
    )
    synopsis: str | None = Field(
        "",
        title="Synopsis",
        description="A short text describing the contents of the Library.",
    )


class CreateLibrariesFromStore(StoreContentSource):
    pass


class UpdateLibraryPayload(Model):
    name: str | None = Field(
        None,
        title="Name",
        description="The new name of the Library. Leave unset to keep the existing.",
    )
    description: str | None = Field(
        None,
        title="Description",
        description="A detailed description of the Library. Leave unset to keep the existing.",
    )
    synopsis: str | None = Field(
        None,
        title="Synopsis",
        description="A short text describing the contents of the Library. Leave unset to keep the existing.",
    )


class DeleteLibraryPayload(Model):
    undelete: bool = Field(
        ...,
        title="Undelete",
        description="Whether to restore this previously deleted library.",
    )


class LibraryCurrentPermissions(Model):
    access_library_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Access Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which have access to the Library.",
    )
    modify_library_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Modify Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which can modify the Library.",
    )
    manage_library_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Manage Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which can manage the Library.",
    )
    add_library_item_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Add Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which can add items to the Library.",
    )


RoleIdList = (
    list[DecodedDatabaseIdField] | DecodedDatabaseIdField
)  # Should we support just List[DecodedDatabaseIdField] in the future?


class LegacyLibraryPermissionsPayload(RequireOneSetOption):
    LIBRARY_ACCESS_in: RoleIdList | None = Field(
        [],
        title="Access IDs",
        description="A list of role encoded IDs defining roles that should have access permission on the library.",
    )
    LIBRARY_MODIFY_in: RoleIdList | None = Field(
        [],
        title="Add IDs",
        description="A list of role encoded IDs defining roles that should be able to add items to the library.",
    )
    LIBRARY_ADD_in: RoleIdList | None = Field(
        [],
        title="Manage IDs",
        description="A list of role encoded IDs defining roles that should have manage permission on the library.",
    )
    LIBRARY_MANAGE_in: RoleIdList | None = Field(
        [],
        title="Modify IDs",
        description="A list of role encoded IDs defining roles that should have modify permission on the library.",
    )


class LibraryPermissionAction(StrEnum):
    set_permissions = "set_permissions"
    remove_restrictions = "remove_restrictions"  # name inconsistency? should be `make_public`?


class DatasetPermissionAction(StrEnum):
    set_permissions = "set_permissions"
    make_private = "make_private"
    remove_restrictions = "remove_restrictions"


class LibraryPermissionsPayloadBase(RequireOneSetOption):
    add_ids: RoleIdList | None = Field(
        [],
        alias="add_ids[]",
        title="Add IDs",
        description="A list of role encoded IDs defining roles that should be able to add items to the library.",
    )
    manage_ids: RoleIdList | None = Field(
        [],
        alias="manage_ids[]",
        title="Manage IDs",
        description="A list of role encoded IDs defining roles that should have manage permission on the library.",
    )
    modify_ids: RoleIdList | None = Field(
        [],
        alias="modify_ids[]",
        title="Modify IDs",
        description="A list of role encoded IDs defining roles that should have modify permission on the library.",
    )


class LibraryPermissionsPayload(LibraryPermissionsPayloadBase):
    action: LibraryPermissionAction | None = Field(
        None,
        title="Action",
        description="Indicates what action should be performed on the Library.",
    )
    access_ids: RoleIdList | None = Field(
        [],
        alias="access_ids[]",  # Added for backward compatibility but it looks really ugly...
        title="Access IDs",
        description="A list of role encoded IDs defining roles that should have access permission on the library.",
    )


# Library Folders -----------------------------------------------------------------


class LibraryFolderPermissionAction(StrEnum):
    set_permissions = "set_permissions"


FolderNameField: str = Field(
    ...,
    title="Name",
    description="The name of the library folder.",
)
FolderDescriptionField: str | None = Field(
    "",
    title="Description",
    description="A detailed description of the library folder.",
)


class LibraryFolderPermissionsPayload(LibraryPermissionsPayloadBase):
    action: LibraryFolderPermissionAction | None = Field(
        None,
        title="Action",
        description="Indicates what action should be performed on the library folder.",
    )


class LibraryFolderDetails(Model, WithModelClass):
    model_class: Literal["LibraryFolder"] = ModelClassField(Literal["LibraryFolder"])
    id: EncodedLibraryFolderDatabaseIdField = Field(
        ...,
        title="ID",
        description="Encoded ID of the library folder.",
    )
    name: str = FolderNameField
    description: str | None = FolderDescriptionField
    item_count: int = Field(
        ...,
        title="Item Count",
        description="A detailed description of the library folder.",
    )
    parent_library_id: EncodedDatabaseIdField = Field(
        ...,
        title="Parent Library ID",
        description="Encoded ID of the Library this folder belongs to.",
    )
    parent_id: EncodedLibraryFolderDatabaseIdField | None = Field(
        None,
        title="Parent Folder ID",
        description="Encoded ID of the parent folder. Empty if it's the root folder.",
    )
    genome_build: str | None = GenomeBuildField
    update_time: datetime = UpdateTimeField
    deleted: bool = Field(
        ...,
        title="Deleted",
        description="Whether this folder is marked as deleted.",
    )
    library_path: list[str] = Field(
        [],
        title="Path",
        description="The list of folder names composing the path to this folder.",
    )


class CreateLibraryFolderPayload(Model):
    name: str = FolderNameField
    description: str | None = FolderDescriptionField


class UpdateLibraryFolderPayload(Model):
    name: str | None = Field(
        default=None,
        title="Name",
        description="The new name of the library folder.",
    )
    description: str | None = Field(
        default=None,
        title="Description",
        description="The new description of the library folder.",
    )


class LibraryAvailablePermissions(Model):
    roles: list[BasicRoleModel] = Field(
        ...,
        title="Roles",
        description="A list containing available roles that can be assigned to a particular permission.",
    )
    page: int = Field(
        ...,
        title="Page",
        description="Current page.",
    )
    page_limit: int = Field(
        ...,
        title="Page Limit",
        description="Maximum number of items per page.",
    )
    total: int = Field(
        ...,
        title="Total",
        description="Total number of items",
    )


class LibraryFolderCurrentPermissions(Model):
    modify_folder_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Modify Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which can modify the Library folder.",
    )
    manage_folder_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Manage Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which can manage the Library folder.",
    )
    add_library_item_role_list: list[RoleNameIdTuple] = Field(
        ...,
        title="Add Role List",
        description="A list containing pairs of role names and corresponding encoded IDs which can add items to the Library folder.",
    )


LibraryFolderContentsIndexSortByEnum = Literal["name", "description", "type", "size", "update_time"]


class LibraryFolderContentsIndexQueryPayload(Model):
    limit: int = 10
    offset: int = 0
    search_text: str | None = None
    include_deleted: bool | None = None
    order_by: LibraryFolderContentsIndexSortByEnum = "name"
    sort_desc: bool | None = False


class LibraryFolderItemBase(Model):
    name: str
    type: str
    create_time: datetime = CreateTimeField
    update_time: datetime = UpdateTimeField
    can_manage: bool
    deleted: bool


class FolderLibraryFolderItem(LibraryFolderItemBase):
    id: EncodedLibraryFolderDatabaseIdField
    type: Literal["folder"]
    can_modify: bool
    description: str | None = FolderDescriptionField


class FileLibraryFolderItem(LibraryFolderItemBase):
    id: EncodedDatabaseIdField
    type: Literal["file"]
    file_ext: str
    date_uploaded: datetime
    is_unrestricted: bool
    is_private: bool
    state: DatasetStateField
    file_size: str
    raw_size: int
    ldda_id: EncodedDatabaseIdField
    tags: TagCollection
    message: str | None = None


AnyLibraryFolderItem = Annotated[FileLibraryFolderItem | FolderLibraryFolderItem, Field(discriminator="type")]


class LibraryFolderMetadata(Model):
    parent_library_id: EncodedDatabaseIdField
    folder_name: str
    folder_description: str | None
    total_rows: int
    can_modify_folder: bool
    can_add_library_item: bool
    full_path: list[tuple[EncodedLibraryFolderDatabaseIdField, str]]
    readme: str | None = None


class LibraryFolderContentsIndexResult(Model):
    metadata: LibraryFolderMetadata
    folder_contents: list[AnyLibraryFolderItem]


class CreateLibraryFilePayload(Model):
    from_hda_id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="From HDA ID",
        description="The ID of an accessible HDA to copy into the library.",
    )
    from_hdca_id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="From HDCA ID",
        description=(
            "The ID of an accessible HDCA to copy into the library. "
            "Nested collections are not allowed, you must flatten the collection first."
        ),
    )
    ldda_message: str | None = Field(
        default="",
        title="LDDA Message",
        description="The new message attribute of the LDDA created.",
    )


class DatasetAssociationRoles(Model):
    access_dataset_roles: list[RoleNameIdTuple] = Field(
        default=[],
        title="Access Roles",
        description=(
            "A list of roles that can access the dataset. "
            "The user has to **have all these roles** in order to access this dataset. "
            "Users without access permission **cannot** have other permissions on this dataset. "
            "If there are no access roles set on the dataset it is considered **unrestricted**."
        ),
    )
    manage_dataset_roles: list[RoleNameIdTuple] = Field(
        default=[],
        title="Manage Roles",
        description=(
            "A list of roles that can manage permissions on the dataset. "
            "Users with **any** of these roles can manage permissions of this dataset. "
            "If you remove yourself you will lose the ability to manage this dataset unless you are an admin."
        ),
    )
    modify_item_roles: list[RoleNameIdTuple] = Field(
        default=[],
        title="Modify Roles",
        description=(
            "A list of roles that can modify the library item. This is a library related permission. "
            "User with **any** of these roles can modify name, metadata, and other information about this library item."
        ),
    )


class UpdateDatasetPermissionsPayloadBase(Model):
    action: DatasetPermissionAction | None = Field(
        DatasetPermissionAction.set_permissions,
        title="Action",
        description="Indicates what action should be performed on the dataset.",
    )


AccessIdsField = Annotated[
    RoleIdList | None,
    Field(
        default=None,
        title="Access IDs",
        description="A list of role encoded IDs defining roles that should have access permission on the dataset.",
    ),
]

ManageIdsField = Annotated[
    RoleIdList | None,
    Field(
        default=None,
        title="Manage IDs",
        description="A list of role encoded IDs defining roles that should have manage permission on the dataset.",
    ),
]

ModifyIdsField = Annotated[
    RoleIdList | None,
    Field(
        default=None,
        title="Modify IDs",
        description="A list of role encoded IDs defining roles that should have modify permission on the dataset.",
    ),
]


class UpdateDatasetPermissionsPayload(UpdateDatasetPermissionsPayloadBase):
    access_ids: Annotated[RoleIdList | None, Field(alias="access_ids[]")] = None
    manage_ids: Annotated[RoleIdList | None, Field(alias="manage_ids[]")] = None
    modify_ids: Annotated[RoleIdList | None, Field(alias="modify_ids[]")] = None


class UpdateDatasetPermissionsPayloadAliasB(UpdateDatasetPermissionsPayloadBase):
    access: AccessIdsField = None
    manage: ManageIdsField = None
    modify: ModifyIdsField = None


class UpdateDatasetPermissionsPayloadAliasC(UpdateDatasetPermissionsPayloadBase):
    access_ids: AccessIdsField = None
    manage_ids: ManageIdsField = None
    modify_ids: ModifyIdsField = None


UpdateDatasetPermissionsPayloadAliases = (
    UpdateDatasetPermissionsPayload | UpdateDatasetPermissionsPayloadAliasB | UpdateDatasetPermissionsPayloadAliasC
)


@partial_model()
class HDACustom(HDADetailed):
    """Can contain any serializable property of an HDA.

    Allows arbitrary custom keys to be specified in the serialization
    parameters without a particular view (predefined set of keys).
    """

    # TODO: Fix this workaround for partial_model not supporting UUID fields for some reason.
    # The error otherwise is: `PydanticUserError: 'UuidVersion' cannot annotate 'nullable'.`
    # Also ignoring mypy complaints about the type redefinition.
    uuid: UUID4 | None  # type: ignore[assignment]

    # Add fields that are not part of any view here
    visualizations: Annotated[
        list[Visualization] | None,
        Field(
            None,
            title="Visualizations",
            description="The collection of visualizations that can be applied to this dataset.",
        ),
    ]

    # We need to allow extra fields so we can have the metadata_* fields serialized.
    # TODO: try to find a better way to handle this.
    model_config = ConfigDict(extra="allow")


@partial_model()
class HDCACustom(HDCADetailed):
    """Can contain any serializable property of an HDCA.

    Allows arbitrary custom keys to be specified in the serialization
    parameters without a particular view (predefined set of keys).
    """


AnyHDA = HDACustom | HDADetailed | HDASummary | HDAInaccessible
AnyHDCA = HDCACustom | HDCADetailed | HDCASummary
AnyHistoryContentItem = Annotated[
    AnyHDA | AnyHDCA,
    Field(union_mode="left_to_right"),
]


AnyJobStateSummary = Annotated[
    JobStateSummary | ImplicitCollectionJobsStateSummary | WorkflowInvocationStateSummary,
    Field(..., discriminator="model"),
]


HistoryArchiveExportResult = JobExportHistoryArchiveModel | JobIdResponse


class DeleteHistoryContentPayload(Model):
    purge: bool = Field(
        default=False,
        title="Purge",
        description="Whether to remove the dataset from storage. Datasets will only be removed from storage once all HDAs or LDDAs that refer to this datasets are deleted.",
    )
    recursive: bool = Field(
        default=False,
        title="Recursive",
        description="When deleting a dataset collection, whether to also delete containing datasets.",
    )
    stop_job: bool = Field(
        default=False,
        title="Stop Job",
        description="Whether to stop the creating job if all the job's outputs are deleted.",
    )


class HistoryContentsArchiveDryRunResult(RootModel):
    """
    Contains a collection of filepath/filename entries that represent
    the contents that would have been included in the archive.
    This is returned when the `dry_run` flag is active when
    creating an archive with the contents of the history.

    This is used for debugging purposes.
    """

    root: list[tuple[str, str]]


class HistoryContentStats(Model):
    total_matches: int = Field(
        ...,
        title="Total Matches",
        description=("The total number of items that match the search query without any pagination"),
    )


class HistoryContentsResult(RootModel):
    """List of history content items.
    Can contain different views and kinds of items.
    """

    root: list[AnyHistoryContentItem]


class HistoryContentsWithStatsResult(Model):
    """Includes stats with items counting"""

    stats: HistoryContentStats = Field(
        ...,
        title="Stats",
        description=("Contains counting stats for the query."),
    )
    contents: list[AnyHistoryContentItem] = Field(
        ...,
        title="Contents",
        description=(
            "The items matching the search query. Only the items fitting in the current page limit will be returned."
        ),
    )

    # This field is ignored and contains the content type associated with this model
    __accept_type__ = "application/vnd.galaxy.history.contents.stats+json"


# Sharing -----------------------------------------------------------------
class SharingOptions(StrEnum):
    """Options for sharing resources that may have restricted access to all or part of their contents."""

    make_public = "make_public"
    make_accessible_to_shared = "make_accessible_to_shared"
    no_changes = "no_changes"


class ShareWithExtra(Model):
    can_share: bool = Field(
        False,
        title="Can Share",
        description="Indicates whether the resource can be directly shared or requires further actions.",
    )


UserIdentifier = DecodedDatabaseIdField | str


class ShareWithPayload(Model):
    user_ids: list[UserIdentifier] = Field(
        ...,
        title="User Identifiers",
        description=(
            "A collection of encoded IDs (or email addresses) of users that this resource will be shared with."
        ),
    )
    share_option: SharingOptions | None = Field(
        None,
        title="Share Option",
        description=(
            "User choice for sharing resources which its contents may be restricted:\n"
            " - None: The user did not choose anything yet or no option is needed.\n"
            f" - {SharingOptions.make_public.value}: The contents of the resource will be made publicly accessible.\n"
            f" - {SharingOptions.make_accessible_to_shared.value}: This will automatically create a new `sharing role` allowing protected contents to be accessed only by the desired users.\n"
            f" - {SharingOptions.no_changes.value}: This won't change the current permissions for the contents. The user which this resource will be shared may not be able to access all its contents.\n"
        ),
    )


class SetSlugPayload(Model):
    new_slug: str = Field(
        ...,
        title="New Slug",
        description="The slug that will be used to access this shared item.",
    )


class UserEmail(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="User ID",
        description="The encoded ID of the user.",
    )
    email: str = Field(
        ...,
        title="Email",
        description="The email of the user.",
    )


class UserBeaconSetting(Model):
    enabled: bool = Field(
        ...,
        title="Enabled",
        description="True if beacon sharing is enabled",
    )


class SharingStatus(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="ID",
        description="The encoded ID of the resource to be shared.",
    )
    title: str = Field(
        ...,
        title="Title",
        description="The title or name of the resource.",
    )
    importable: bool = Field(
        ...,
        title="Importable",
        description="Whether this resource can be published using a link.",
    )
    published: bool = Field(
        ...,
        title="Published",
        description="Whether this resource is currently published.",
    )
    users_shared_with: list[UserEmail] = Field(
        [],
        title="Users shared with",
        description="The list of encoded ids for users the resource has been shared.",
    )
    email_hash: str | None = Field(
        None,
        title="Encoded Email",
        description="Encoded owner email.",
    )
    username: str | None = Field(
        None,
        title="Username",
        description="The owner's username.",
    )
    username_and_slug: str | None = Field(
        None,
        title="Username and slug",
        description="The relative URL in the form of /u/{username}/{resource_single_char}/{slug}",
    )


class HDABasicInfo(Model):
    id: EncodedDatabaseIdField
    name: str


class ShareHistoryExtra(ShareWithExtra):
    can_change: list[HDABasicInfo] = Field(
        [],
        title="Can Change",
        description=(
            "A collection of datasets that are not accessible by one or more of the target users "
            "and that can be made accessible for others by the user sharing the history."
        ),
    )
    cannot_change: list[HDABasicInfo] = Field(
        [],
        title="Cannot Change",
        description=(
            "A collection of datasets that are not accessible by one or more of the target users "
            "and that cannot be made accessible for others by the user sharing the history."
        ),
    )
    accessible_count: int = Field(
        0,
        title="Accessible Count",
        description=("The number of datasets in the history that are public or accessible by all the target users."),
    )


class ShareWithStatus(SharingStatus):
    errors: list[str] = Field(
        [],
        title="Errors",
        description="Collection of messages indicating that the resource was not shared with some (or all users) due to an error.",
    )
    extra: ShareWithExtra | None = Field(
        None,
        title="Extra",
        description=(
            "Optional extra information about this shareable resource that may be of interest. "
            "The contents of this field depend on the particular resource."
        ),
    )


class ShareHistoryWithStatus(ShareWithStatus):
    extra: ShareHistoryExtra = Field(
        ...,
        title="Extra",
        description=(
            "Optional extra information about this shareable resource that may be of interest. "
            "The contents of this field depend on the particular resource."
        ),
    )


# Pages -------------------------------------------------------


class PageContentFormat(StrEnum):
    markdown = "markdown"
    html = "html"


ContentFormatField: PageContentFormat = Field(
    default=PageContentFormat.html,
    title="Content format",
    description="Either `markdown` or `html`.",
)

ContentField: str | None = Field(
    default="",
    title="Content",
    description="Text contents of the last page revision with embedded directives expanded (type dependent on content_format).",
)

ContentEditorField: str | None = Field(
    default="",
    title="Content for Editor",
    description="Raw text contents of the last page revision (type dependent on content_format).",
)


class PageSummaryBase(Model):
    title: str = Field(
        ...,  # Required
        title="Title",
        description="The name of the page.",
        min_length=1,
    )
    slug: str | None = Field(
        default=None,
        title="Identifier",
        description="The identifying slug for the page URL, must be unique. Required for non-history pages.",
        pattern=r"^[^/:?#]+$",
    )


class MaterializeDatasetInstanceAPIRequest(Model):
    source: DatasetSourceType = Field(
        title="Source",
        description="The source of the content. Can be other history element to be copied or library elements.",
    )
    content: DecodedDatabaseIdField = Field(
        title="Content",
        description=(
            "Depending on the `source` it can be:\n"
            "- The encoded id of the source library dataset\n"
            "- The encoded id of the HDA\n"
        ),
    )


class MaterializeDatasetInstanceRequest(MaterializeDatasetInstanceAPIRequest):
    history_id: DecodedDatabaseIdField


class EntityReference(Model):
    type: str = Field(
        ...,
        title="Entity Type",
        description="The type of entity being referenced (e.g. 'dataset', 'history').",
    )
    identifier: str = Field(
        ...,
        title="Identifier",
        description="The identifier as typed by the user (HID number or name).",
    )
    id: str | None = Field(
        default=None,
        title="Entity ID",
        description="The resolved encoded ID of the entity.",
    )
    name: str = Field(
        default="",
        title="Name",
        description="The display name of the entity.",
    )
    extension: str | None = Field(default=None, title="Extension")
    state: str | None = Field(default=None, title="State")
    hid: int | None = Field(default=None, title="HID")


class ChatEntityContext(Model):
    datasets: list[EntityReference] = Field(default_factory=list, title="Datasets")
    histories: list[EntityReference] = Field(default_factory=list, title="Histories")


class ChatPayload(Model):
    query: str = Field(
        ...,
        title="Query",
        description="The query to be sent to the chatbot.",
    )
    context: str | None = Field(
        default="",
        title="Context",
        description="The context for the chatbot.",
    )
    entity_context: ChatEntityContext | None = Field(
        default=None,
        title="Entity Context",
        description="Structured entity references resolved from @mentions in the query.",
    )
    exchange_id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="Exchange ID",
        description="The ID of an existing chat exchange to continue.",
    )
    page_id: DecodedDatabaseIdField | None = Field(
        default=None,
        title="Page ID",
        description="Scope this chat exchange to a history-attached page.",
    )
    regenerate: bool | None = Field(
        default=None,
        title="Regenerate",
        description="Force fresh analysis even if a cached response exists (for job-based queries). Defaults to false if not provided.",
    )


class ChatResponse(BaseModel):
    response: str = Field(
        ...,
        title="Response",
        description="The response to the chat query.",
    )
    error_code: int | None = Field(
        ...,
        title="Error Code",
        description="The error code, if any, for the chat query.",
    )
    error_message: str | None = Field(
        ...,
        title="Error Message",
        description="The error message, if any, for the chat query.",
    )
    agent_response: AgentResponse | None = Field(
        default=None,
        title="Agent Response",
        description="Full structured agent response with metadata and suggestions.",
    )
    exchange_id: EncodedDatabaseIdField | None = Field(
        default=None,
        title="Exchange ID",
        description="The ID of the chat exchange for continuing conversations.",
    )
    processing_time: float | None = Field(
        default=None,
        title="Processing Time",
        description="Time taken to process the query in seconds.",
    )


class ChatHistoryItemResponse(BaseModel):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Exchange ID",
        description="The encoded ID of the chat exchange.",
    )
    query: str = Field(
        ...,
        title="Query",
        description="The start of the user's query that started this exchange.",
    )
    response: str = Field(
        ...,
        title="Response",
        description="The start of the assistant's response to the query.",
    )
    agent_type: str = Field(
        ...,
        title="Agent Type",
        description="The type of agent that handled this exchange.",
    )
    agent_response: AgentResponse | None = Field(
        default=None,
        title="Agent Response",
        description="Full structured agent response with metadata and suggestions.",
    )
    timestamp: str | None = Field(
        default=None,
        title="Timestamp",
        description="ISO-format timestamp of the first message in the exchange.",
    )
    feedback: int | None = Field(
        default=None,
        title="Feedback",
        description="User feedback on the exchange (1 = positive, 0 = negative).",
    )
    message_count: int = Field(
        ...,
        title="Message Count",
        description="Total number of messages in this exchange.",
    )


class ChatExchangeBatchDeletePayload(Model):
    ids: list[DecodedDatabaseIdField] = Field(
        ...,
        title="Exchange IDs",
        description="List of chat exchange IDs to delete.",
    )


class ChatExchangeTurn(Model):
    query: str = Field(
        ...,
        title="Query",
        description="The user's question.",
    )
    response: str = Field(
        ...,
        title="Response",
        description="The answer.",
    )


class ChatExchangeSavePayload(Model):
    agent_type: str = Field(
        ...,
        title="Agent Type",
        description="The chat plugin's name.",
        pattern=r"^[A-Za-z0-9_.-]+$",
        max_length=255,
    )
    messages: list[ChatExchangeTurn] = Field(
        ...,
        title="Messages",
        description="One entry per turn.",
        min_length=1,
    )
    document: dict[str, Any] = Field(
        ...,
        title="Document",
        description="The plugin's state, stored as given.",
    )


class ChatExchangeSaveResponse(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Exchange ID",
        description="The encoded ID of the chat exchange.",
    )


class ChatExchangeDocumentResponse(Model):
    id: EncodedDatabaseIdField = Field(
        ...,
        title="Exchange ID",
        description="The encoded ID of the chat exchange.",
    )
    document: dict[str, Any] | None = Field(
        None,
        title="Document",
        description="The plugin's state, or null for a chat it did not save.",
    )


class GenerateTourResponse(Model):
    use_datasets: bool = Field(
        ...,
        title="Use Datasets",
        description="Indicates whether the tour should use (and wait for) datasets.",
    )
    uploaded_hids: list[int] = Field(
        ...,
        title="Uploaded HIDs to wait for",
        description="List of hids for the datasets uploaded for the tour.",
    )
    tour: TourDetails = Field(
        ...,
        title="Tour",
        description="The actual Tour being generated.",
    )


class CreatePagePayload(PageSummaryBase):
    title: str | None = Field(  # type: ignore[assignment]
        default=None,
        title="Title",
        description="The name of the page. Auto-generated from history name if not provided for history-attached pages.",
    )
    content_format: PageContentFormat = ContentFormatField
    content: str | None = ContentField
    annotation: str | None = Field(
        default=None,
        title="Annotation",
        description="Annotation that will be attached to the page.",
        max_length=MAX_ANNOTATION_SIZE,
    )
    invocation_id: DecodedDatabaseIdField | None = Field(
        None,
        title="Workflow invocation ID",
        description="Encoded ID used by workflow generated reports.",
    )
    history_id: DecodedDatabaseIdField | None = Field(
        None,
        title="History ID",
        description="Encoded ID of the history to attach this page to.",
    )
    model_config = ConfigDict(use_enum_values=True, extra="allow")


class UpdatePagePayload(PageSummaryBase):
    title: str | None = Field(  # type: ignore[assignment]
        default=None,
        title="Title",
        description="The name of the page.",
        min_length=1,
    )
    content: str | None = Field(
        default=None,
        title="Content",
        description="New content for the page (creates a new revision).",
    )
    content_format: PageContentFormat | None = Field(
        default=None,
        title="Content format",
    )
    annotation: str | None = Field(
        default=None,
        title="Annotation",
        description="Annotation that will be attached to the page.",
        max_length=MAX_ANNOTATION_SIZE,
    )
    edit_source: str | None = Field(
        default=None,
        title="Edit source",
        description="Source of edit: 'user' or 'agent'.",
    )


class AsyncTaskResultSummary(Model):
    id: str = Field(
        ...,
        title="ID",
        description="Celery AsyncResult ID for this task",
    )
    ignored: bool = Field(
        ...,
        title="Ignored",
        description="Indicated whether the Celery AsyncResult will be available for retrieval",
    )
    name: str | None = Field(
        None,
        title="Name of task being done derived from Celery AsyncResult",
    )
    queue: str | None = Field(
        None,
        title="Queue of task being done derived from Celery AsyncResult",
    )


HistorySummary.model_rebuild()
HistoryDetailed.model_rebuild()
CustomHistoryView.model_rebuild()
ArchivedHistorySummary.model_rebuild()
ArchivedHistoryDetailed.model_rebuild()
CustomArchivedHistoryView.model_rebuild()
HistoryContentBulkOperationResult.model_rebuild()


class DeleteHistoryContentResult(Model):
    purge_tasks: list[AsyncTaskResultSummary] = PurgeTasksField


ToolRequestIdField = Field(title="ID", description="Encoded ID of the role")


class ToolRequestStateMessage(Model):
    err_msg: str
    err_data: dict[str, Any] | None = None


class ToolRequestModel(Model):
    id: EncodedDatabaseIdField = ToolRequestIdField
    request: dict[str, Any]
    # Async-submission lifecycle. NULL on rows captured outside the async
    # API path (e.g. workflow tool steps), where no submission lifecycle
    # applies.
    state: ToolRequestState | None = None
    state_message: ToolRequestStateMessage | None = None


class ToolRequestJobReference(Model):
    src: Literal["job"]
    id: EncodedDatabaseIdField


class ToolRequestImplicitCollectionReference(Model):
    src: Literal["hdca"]
    id: EncodedDatabaseIdField
    output_name: str


class ToolRequestDetailedModel(ToolRequestModel):
    jobs: list[ToolRequestJobReference] = Field(default=[])
    implicit_collections: list[ToolRequestImplicitCollectionReference] = Field(default=[])


class AsyncFile(Model):
    storage_request_id: UUID
    task: AsyncTaskResultSummary


class PageSummary(PageSummaryBase, WithModelClass):
    id: EncodedDatabaseIdField = Field(
        ...,  # Required
        title="ID",
        description="Encoded ID of the Page.",
    )
    model_class: PAGE_MODEL_CLASS = ModelClassField(PAGE_MODEL_CLASS)
    username: str = Field(
        ...,  # Required
        title="Username",
        description="The name of the user owning this Page.",
    )
    email_hash: str = Field(
        ...,  # Required
        title="Encoded email",
        description="The encoded email of the user.",
    )
    author_deleted: bool = Field(
        ...,  # Required
        title="Author deleted",
        description="Whether the author of this Page has been deleted.",
    )
    published: bool = Field(
        ...,  # Required
        title="Published",
        description="Whether this Page has been published.",
    )
    importable: bool = Field(
        ...,  # Required
        title="Importable",
        description="Whether this Page can be imported.",
    )
    deleted: bool = Field(
        ...,  # Required
        title="Deleted",
        description="Whether this Page has been deleted.",
    )
    latest_revision_id: EncodedDatabaseIdField = Field(
        ...,  # Required
        title="Latest revision ID",
        description="The encoded ID of the last revision of this Page.",
    )
    revision_ids: list[EncodedDatabaseIdField] = Field(
        ...,  # Required
        title="List of revisions",
        description="The history with the encoded ID of each revision of the Page.",
    )
    create_time: datetime = CreateTimeField
    update_time: datetime = UpdateTimeField
    tags: TagCollection
    source_invocation_id: EncodedDatabaseIdField | None = Field(
        None,
        title="Source Invocation ID",
        description="The workflow invocation this page was created from, if any.",
    )
    history_id: EncodedDatabaseIdField | None = Field(
        None,
        title="History ID",
        description="The history this page is attached to, if any.",
    )


GenerateVersionField = Field(
    None,
    title="Galaxy Version",
    description="The version of Galaxy this object was generated with.",
)
GenerateTimeField = Field(
    None,
    title="Galaxy Version",
    description="The version of Galaxy this object was generated with.",
)


class OAuth2State(BaseModel):
    route: str
    nonce: str

    def encode(self) -> str:
        return base64.b64encode(self.model_dump_json().encode("utf-8")).decode("utf-8")

    @staticmethod
    def decode(base64_param: str) -> "OAuth2State":
        return OAuth2State.model_validate_json(base64.b64decode(base64_param.encode("utf-8")))


class PageDetails(PageSummary):
    annotation: str | None = AnnotationField
    content_format: PageContentFormat = ContentFormatField
    content: str | None = ContentField
    content_editor: str | None = ContentEditorField
    edit_source: str | None = Field(
        default=None,
        title="Edit source",
        description="Source of the latest revision: 'user', 'agent', or 'restore'.",
    )
    generate_version: str | None = GenerateVersionField
    generate_time: str | None = GenerateTimeField
    model_config = ConfigDict(extra="allow")


class ToolReportForDataset(BaseModel):
    content: str | None = ContentField
    generate_version: str | None = GenerateVersionField
    generate_time: str | None = GenerateTimeField
    model_config = ConfigDict(extra="allow")


class PageSummaryList(RootModel):
    root: list[PageSummary] = Field(
        default=[],
        title="List with summary information of Pages.",
    )


class PageRevisionSummary(Model):
    id: EncodedDatabaseIdField
    page_id: EncodedDatabaseIdField
    edit_source: str | None = None
    create_time: datetime
    update_time: datetime


class PageRevisionDetails(PageRevisionSummary):
    title: str | None = None
    content: str | None = None
    content_editor: str | None = ContentEditorField
    content_format: PageContentFormat | None = None


class PageRevisionList(RootModel):
    root: list[PageRevisionSummary] = Field(default=[])


class LandingRequestState(StrEnum):
    UNCLAIMED = "unclaimed"
    CLAIMED = "claimed"


ToolLandingRequestIdField = Field(title="ID", description="Encoded ID of the tool landing request")
WorkflowLandingRequestIdField = Field(title="ID", description="Encoded ID of the workflow landing request")


class CreateToolLandingRequestPayload(Model):
    tool_id: str
    tool_version: str | None = None
    request_state: dict[str, Any] | None = None
    client_secret: str | None = None
    public: bool = False
    origin: HttpUrl | None = Field(None, description="The origin of the landing request.")


class CreateWorkflowLandingRequestPayload(Model):
    workflow_id: str
    workflow_target_type: Literal["stored_workflow", "workflow", "trs_url", "url"]
    request_state: dict[str, Any] | None = None
    client_secret: str | None = None
    public: bool = Field(
        False,
        description="If workflow landing request is public anyone with the uuid can use the landing request. If not public the request must be claimed before use and additional verification might occur.",
    )
    origin: HttpUrl | None = Field(None, description="The origin of the landing request.")


class ClaimLandingPayload(Model):
    client_secret: str | None = None


class ToolLandingRequest(Model):
    uuid: UuidField
    tool_id: str
    tool_version: str | None = None
    request_state: dict[str, Any] | None = None
    state: LandingRequestState
    origin: HttpUrl | None = None


class WorkflowLandingRequest(Model):
    uuid: UuidField
    workflow_id: str
    workflow_target_type: Literal["stored_workflow", "workflow", "trs_url", "url"]
    request_state: dict[str, Any]
    state: LandingRequestState
    origin: HttpUrl | None = None


class MessageExceptionModel(BaseModel):
    err_msg: str
    err_code: int


class SanitizedString(str):
    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    @classmethod
    def validate(cls, value):
        if isinstance(value, str):
            return cls(sanitize_html(value))
        raise TypeError("string required")

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type, handler):
        return core_schema.no_info_after_validator_function(
            cls.validate,
            core_schema.str_schema(),
            serialization=core_schema.to_string_ser_schema(),
        )
