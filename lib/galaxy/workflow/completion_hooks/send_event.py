"""
Event target workflow completion hook.

This hook sends an event to one of the invoking user's event targets when a
workflow invocation completes, fails or is cancelled, so whatever listens
there, a webhook receiver or a GitHub Actions workflow for example, can react
without polling Galaxy.
"""

import json
import logging
from typing import (
    Any,
    TYPE_CHECKING,
)

from galaxy.event_targets.delivery import (
    deliver,
    Event,
    EventDeliveryError,
    GITHUB_PAYLOAD_KEY,
    MAX_GITHUB_PAYLOAD_PROPERTIES,
)
from galaxy.exceptions import RequestParameterInvalidException
from galaxy.managers.event_target_instances import EventTargetInstancesManager
from galaxy.workflow.completion_hooks.base import (
    WorkflowCompletionHook,
    WorkflowCompletionHookError,
)

if TYPE_CHECKING:
    from galaxy.model import (
        User,
        WorkflowInvocation,
        WorkflowInvocationCompletion,
    )

__all__ = ("SendEventHook",)

log = logging.getLogger(__name__)

EVENT_TYPE = "workflow_invocation.completed"
MAX_PAYLOAD_LENGTH = 4096
CONFIG_KEYS = {"target", "payload"}


class SendEventHook(WorkflowCompletionHook):
    """
    Send an event to one of the invoking user's event targets when an invocation completes.

    Configuration is provided in the on_complete action object:

    - target: (required) the UUID of one of the user's event targets.
    - payload: (optional) object of string, number or boolean values, sent
      along with what Galaxy reports about the invocation.

    The target holds any URL, token or signing secret, in the user's vault,
    because the action is returned with the invocation, which may be shared.

    Example on_complete action:
    {
        "send_event": {
            "target": "6f2c...",
            "payload": {"request": "data-managers/x/1.yaml"}
        }
    }
    """

    plugin_type = "send_event"

    @property
    def _manager(self) -> EventTargetInstancesManager:
        return self.app[EventTargetInstancesManager]

    def validate_config(self, config: Any, user: "User | None") -> None:
        if not isinstance(config, dict):
            raise RequestParameterInvalidException("send_event configuration must be an object")
        if unknown := set(config) - CONFIG_KEYS:
            raise RequestParameterInvalidException(f"Unknown send_event options: {', '.join(sorted(unknown))}")
        target_uuid = config.get("target")
        if not isinstance(target_uuid, str) or not target_uuid:
            raise RequestParameterInvalidException("send_event requires the UUID of one of your event targets")
        if user is None:
            raise RequestParameterInvalidException("send_event needs a registered user's event target")
        target = self._manager.get_usable_target(user, target_uuid)
        payload = config.get("payload", {})
        if not isinstance(payload, dict):
            raise RequestParameterInvalidException("send_event payload must be an object")
        if not all(isinstance(value, str | int | float | bool) for value in payload.values()):
            raise RequestParameterInvalidException("send_event payload values must be strings, numbers or booleans")
        if len(json.dumps(payload)) > MAX_PAYLOAD_LENGTH:
            raise RequestParameterInvalidException(
                f"send_event payload must be at most {MAX_PAYLOAD_LENGTH} characters as JSON"
            )
        if target.template.type == "github_dispatch":
            user_keys = [key for key in payload if key != GITHUB_PAYLOAD_KEY]
            if len(user_keys) > MAX_GITHUB_PAYLOAD_PROPERTIES:
                raise RequestParameterInvalidException(
                    f"GitHub accepts at most {MAX_GITHUB_PAYLOAD_PROPERTIES} send_event payload values"
                )

    def is_applicable(self, completion: "WorkflowInvocationCompletion") -> bool:
        return _get_config(completion.workflow_invocation) is not None

    def execute(self, completion: "WorkflowInvocationCompletion") -> None:
        invocation = completion.workflow_invocation
        config = _get_config(invocation)
        assert config is not None  # checked by is_applicable
        user = invocation.history and invocation.history.user
        if not user:
            raise WorkflowCompletionHookError("The invocation has no user to send events for", permanent=True)
        manager = self._manager
        try:
            target = manager.get_usable_target(user, config["target"])
        except RequestParameterInvalidException as e:
            # The target was deleted or deactivated since the invocation was created.
            raise WorkflowCompletionHookError(e.err_msg, permanent=True) from e
        try:
            configuration = manager.configuration_for(target)
        except Exception as e:
            log.exception("Could not configure event target %s for invocation %d", target.uuid, invocation.id)
            raise WorkflowCompletionHookError(f"Could not configure the event target '{target.name}'") from e
        try:
            deliver(configuration, self._event(completion, config.get("payload") or {}), manager.ip_allowlist)
        except EventDeliveryError as e:
            raise WorkflowCompletionHookError(str(e), permanent=e.permanent) from e

    def _event(self, completion: "WorkflowInvocationCompletion", payload: dict[str, Any]) -> Event:
        invocation = completion.workflow_invocation
        encode_id = self.app.security.encode_id
        invocation_id = encode_id(invocation.id)
        return Event(
            id=f"workflow-invocation-{invocation_id}-completed",
            type=EVENT_TYPE,
            data={
                "invocation_id": invocation_id,
                "invocation_state": invocation.state,
                "job_state_summary": completion.job_state_summary or {},
                "history_id": encode_id(invocation.history_id) if invocation.history_id else None,
                "workflow_id": encode_id(invocation.workflow_id),
                "galaxy_url": self.app.config.galaxy_infrastructure_url,
            },
            payload=payload,
        )


def _get_config(invocation: "WorkflowInvocation") -> dict[str, Any] | None:
    for action in invocation.on_complete or []:
        if isinstance(action, dict) and "send_event" in action:
            config: dict[str, Any] = action["send_event"]
            return config
    return None
