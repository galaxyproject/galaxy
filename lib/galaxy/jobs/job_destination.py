from dataclasses import (
    dataclass,
    field,
    InitVar,
)
from typing import (
    Any,
    TYPE_CHECKING,
    Union,
)

if TYPE_CHECKING:
    from galaxy.jobs import ResubmitConfigDict
    from galaxy.model import Job

#: Key of a job's ``destination_params`` that stores the resubmit rules of a
#: destination the job config cannot supply them for, such as one made by a
#: dynamic rule.
PERSISTED_RESUBMIT_KEY = "__resubmit"


@dataclass(kw_only=True, eq=False)
class JobDestination:
    """
    Provides details about where a job runs
    """

    id: Union[str, None] = None
    url: Union[str, None] = None
    tags: Union[list[str], None] = None
    runner: Union[str, None] = None
    legacy: bool = False
    converted: bool = False
    shell: Union[str, None] = None
    env: list[dict[str, Any]] = field(default_factory=list)
    resubmit: list["ResubmitConfigDict"] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    from_job: InitVar[Union["Job", None]] = None
    generated: bool = False
    """Whether the destination was built by a dynamic rule rather than read from
    the job config.

    A generated destination can be missing from the job config, or can share its
    id with a configured destination that is not the one the job ran on, so its
    resubmit rules are kept with the job's destination params instead."""

    def __post_init__(self, from_job: Union["Job", None] = None) -> None:
        # Use the values persisted in an existing job
        if from_job is not None:
            if from_job.destination_id is not None:
                self.id = from_job.destination_id
            params = from_job.destination_params or {}
            if PERSISTED_RESUBMIT_KEY in params:
                # Runners must not see the key: some pass every param on to the DRM.
                params = dict(params)
                self.resubmit = params.pop(PERSISTED_RESUBMIT_KEY)
                # Keep the rules with the job if it is resubmitted again.
                self.generated = True
            self.params = params
