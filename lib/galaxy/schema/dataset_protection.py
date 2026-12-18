from datetime import (
    datetime,
    timedelta,
)
from typing import (
    Annotated,
    Literal,
)

from pydantic import (
    AwareDatetime,
    Field,
    NonNegativeInt,
)
from pydantic.functional_validators import AfterValidator

from galaxy.schema.schema import Model
from galaxy.schema.types import strip_tzinfo
from galaxy.util.crypt4gh import MAX_CRYPT4GH_HEADER_SIZE

# Dates of the key service must include a timezone, Galaxy stores them as naive UTC.
KeyExpirationDate = Annotated[AwareDatetime, AfterValidator(strip_tzinfo)]
# The key service issues keypairs valid for 7 days, anything far beyond is not a real expiration.
MAX_GRANT_LIFETIME = timedelta(days=31)


class Crypt4GHGrantPayload(Model):
    scheme: Annotated[
        Literal["crypt4gh"],
        Field(description="The protection scheme of the dataset."),
    ]
    crypt4gh_compute_header: Annotated[
        str,
        Field(
            min_length=1,
            max_length=4 * MAX_CRYPT4GH_HEADER_SIZE // 3,
            description=(
                "Base64-encoded Crypt4GH header of the dataset, re-encrypted by the user-side recryptor "
                "service to the compute keypair."
            ),
        ),
    ]
    crypt4gh_compute_keypair_id: Annotated[
        str,
        Field(
            min_length=1,
            max_length=255,
            pattern=r"^[A-Za-z0-9:._-]+$",
            description="Identifier of the compute keypair the header was re-encrypted to.",
        ),
    ]
    crypt4gh_compute_keypair_expiration_date: Annotated[
        KeyExpirationDate,
        Field(description="Expiration date of the compute keypair, including the timezone."),
    ]
    crypt4gh_compute_keypair_min_remaining_secs: Annotated[
        NonNegativeInt | None,
        Field(
            le=int(MAX_GRANT_LIFETIME.total_seconds()),
            description=(
                "How long before its expiration the compute service stops starting jobs with the compute keypair, "
                "as the user-side recryptor service reports it. Unknown with services that don't report it."
            ),
        ),
    ] = None


class DatasetProtectionStatus(Model):
    protected: Annotated[
        bool,
        Field(description="Whether the dataset is encrypted with a supported protection scheme."),
    ]
    scheme: Annotated[
        str | None,
        Field(description="The protection scheme of the dataset, if protected."),
    ] = None
    ready: Annotated[
        bool,
        Field(description="Whether the current user holds a valid grant to compute on this dataset."),
    ] = False
    expires_at: Annotated[
        datetime | None,
        Field(description="Until when (UTC) the current user's grant can be used by new jobs, if any."),
    ] = None
