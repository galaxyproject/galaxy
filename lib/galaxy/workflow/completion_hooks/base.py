"""
Base class for workflow completion hooks.

This module provides the abstract base class for workflow completion hooks.
Separate from __init__.py to avoid circular import issues.
"""

from abc import (
    ABC,
    abstractmethod,
)
from typing import (
    Any,
    TYPE_CHECKING,
)

from galaxy.structured_app import MinimalManagerApp

if TYPE_CHECKING:
    from galaxy.model import (
        User,
        WorkflowInvocationCompletion,
    )


class WorkflowCompletionHookError(Exception):
    """A hook did not run. The message is shown with the invocation's completion, so it must suit its users.

    Permanent errors are not retried.
    """

    def __init__(self, message: str, *, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


class WorkflowCompletionHook(ABC):
    """
    Base class for workflow completion hooks.

    Hooks are executed asynchronously via Celery tasks when a workflow
    invocation completes (all jobs reach terminal states).

    To implement a hook:
    1. Extend this class
    2. Set a unique `plugin_type` attribute
    3. Implement the `execute()` method
    4. Optionally override `is_applicable()` to add conditions

    Hooks should be idempotent - they may be called multiple times
    for the same completion (e.g., after a Celery task retry).
    """

    # Plugin type identifier for automatic discovery - must be set by subclasses
    plugin_type: str

    def __init__(self, app: MinimalManagerApp):
        """
        Initialize the hook.

        Args:
            app: The Galaxy application instance.
        """
        self.app = app

    def validate_config(self, config: Any, user: "User | None") -> None:
        """Validate submitted configuration before creating an invocation for ``user``.

        Hooks may raise RequestParameterInvalidException for invalid configuration.
        The default accepts any configuration for compatibility with existing hooks.
        Validation must not perform the completion action or resolve its destination.
        """
        return None

    @abstractmethod
    def execute(self, completion: "WorkflowInvocationCompletion") -> None:
        """
        Execute the hook for a completed workflow invocation.

        This runs inside a Celery task, so it can perform long-running
        operations without blocking the main application.

        Should be idempotent - may be called multiple times for the
        same completion. Raise WorkflowCompletionHookError to report why the
        hook did not run, and whether trying again could help.

        Args:
            completion: The completion record with invocation details.
        """
        pass

    def is_applicable(self, completion: "WorkflowInvocationCompletion") -> bool:
        """
        Check if this hook should run for the given completion.

        Override to add conditions (e.g., only run on success,
        only run if certain parameters are present).

        Args:
            completion: The completion record to check.

        Returns:
            True if the hook should execute, False otherwise.
        """
        return True
