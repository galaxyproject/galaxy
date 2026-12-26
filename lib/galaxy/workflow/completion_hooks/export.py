"""
Export workflow completion hook.

This hook exports completed workflow invocations to a configured
file source (e.g., remote storage).
"""

import logging

__all__ = ("ExportToFileSourceHook",)

from typing import (
    Any,
    TYPE_CHECKING,
)

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.managers.export_tracker import StoreExportTracker
from galaxy.managers.notification import public_galaxy_url
from galaxy.schema.schema import (
    ExportObjectType,
    ModelStoreFormat,
)
from galaxy.schema.states import InvocationState
from galaxy.schema.tasks import (
    RequestUser,
    WriteInvocationTo,
)
from galaxy.workflow.completion_hooks.base import WorkflowCompletionHook

if TYPE_CHECKING:
    from galaxy.model import WorkflowInvocationCompletion

log = logging.getLogger(__name__)

# Invocations in these states have partial results, which are not exported.
PARTIAL_INVOCATION_STATES = (InvocationState.FAILED, InvocationState.CANCELLING, InvocationState.CANCELLED)


class ExportToFileSourceHook(WorkflowCompletionHook):
    """
    Hook that exports completed workflow invocations to a configured file source.

    Configuration is provided in the on_complete action object. The configuration
    should include:

    - target_uri: (required) Galaxy Files URI to export to
    - format: (optional) Model store format, defaults to "rocrate.zip"
    - include_files: (optional) Include files in export, defaults to True
    - include_hidden: (optional) Include hidden datasets, defaults to False
    - include_deleted: (optional) Include deleted datasets, defaults to False

    Example on_complete action:
    {
        "export_to_file_source": {
            "target_uri": "gxfiles://my_storage/exports/",
            "format": "rocrate.zip",
            "include_files": true
        }
    }
    """

    plugin_type = "export_to_file_source"

    def validate_config(self, config: Any) -> None:
        if not isinstance(config, dict):
            raise RequestParameterInvalidException("export_to_file_source configuration must be an object")
        target_uri = config.get("target_uri")
        if not isinstance(target_uri, str) or not target_uri.strip():
            raise RequestParameterInvalidException("export_to_file_source requires a nonempty string target_uri")

    def execute(self, completion: "WorkflowInvocationCompletion") -> None:
        """
        Export the completed invocation to the configured file source.

        Args:
            completion: The completion record.
        """
        invocation = completion.workflow_invocation
        export_config = self._get_export_config(invocation)

        if not export_config:
            log.debug(
                "No export configuration found for invocation %d",
                invocation.id,
            )
            return

        # Build the export request
        target_uri = export_config.get("target_uri")
        if not target_uri:
            log.warning(
                "Export configuration missing target_uri for invocation %d",
                invocation.id,
            )
            return

        # Parse format, default to rocrate.zip
        format_str = export_config.get("format", "rocrate.zip")
        try:
            model_store_format = ModelStoreFormat(format_str)
        except ValueError:
            log.warning(
                "Invalid export format '%s' for invocation %d, using rocrate.zip",
                format_str,
                invocation.id,
            )
            model_store_format = ModelStoreFormat.ROCRATE_ZIP

        # Build user context - user is on the history, not the invocation
        history = invocation.history
        if not history:
            log.warning(
                "No history associated with invocation %d, cannot export",
                invocation.id,
            )
            return

        user = history.user
        if not user:
            log.warning(
                "No user associated with invocation %d, cannot export",
                invocation.id,
            )
            return

        # BCO exports append API paths to this URL, so it needs the trailing slash.
        galaxy_url = f"{public_galaxy_url(self.app.config) or ''}/"

        # Create export association for tracking in "Recent Exports"
        export_tracker = StoreExportTracker(self.app)
        export_association = export_tracker.create_export_association(
            object_id=invocation.id,
            object_type=ExportObjectType.INVOCATION,
        )

        request = WriteInvocationTo(
            invocation_id=invocation.id,
            target_uri=target_uri,
            model_store_format=model_store_format,
            include_files=export_config.get("include_files", True),
            include_hidden=export_config.get("include_hidden", False),
            include_deleted=export_config.get("include_deleted", False),
            user=RequestUser(user_id=user.id),
            galaxy_url=galaxy_url,
            export_association_id=export_association.id,
        )

        log.info(
            "Queuing export of invocation %d to %s (format: %s, export_association_id: %d)",
            invocation.id,
            target_uri,
            model_store_format,
            export_association.id,
        )

        # Import here to avoid circular import (celery.tasks imports completion_hooks)
        from galaxy.celery.tasks import write_invocation_to

        # Queue the export via Celery task
        # The task handles dependency injection for ModelStoreManager
        result = write_invocation_to.delay(request=request, task_user_id=user.id)

        # Store the task UUID for tracking
        export_association.task_uuid = result.id
        self.app.model.context.commit()

    def _get_export_config(self, invocation) -> "dict[str, Any] | None":
        """
        Extract export configuration from invocation on_complete actions.

        Args:
            invocation: The workflow invocation.

        Returns:
            The export configuration dict if found, None otherwise.
        """
        on_complete = invocation.on_complete or []
        for action in on_complete:
            if isinstance(action, dict) and "export_to_file_source" in action:
                return action["export_to_file_source"]
        return None

    def is_applicable(self, completion: "WorkflowInvocationCompletion") -> bool:
        """
        Only export if requested in on_complete and configuration is present,
        and the invocation was not failed or cancelled, which would export
        partial results.

        Args:
            completion: The completion record.

        Returns:
            True if export was requested and configuration is present.
        """
        invocation = completion.workflow_invocation
        if invocation.state in PARTIAL_INVOCATION_STATES:
            log.info("Not exporting invocation %d, it is %s", invocation.id, invocation.state)
            return False
        # Configuration is embedded in the on_complete action object
        return self._get_export_config(invocation) is not None
