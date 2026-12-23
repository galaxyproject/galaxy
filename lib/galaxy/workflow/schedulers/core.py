"""The class defines the stock Galaxy workflow scheduling plugin - currently
it simply schedules the whole workflow up front when offered.
"""

import logging
from typing import TYPE_CHECKING

from galaxy.tools.expressions import ExpressionWorkers
from galaxy.work import context
from galaxy.workflow import (
    run,
    run_request,
)
from . import ActiveWorkflowSchedulingPlugin

if TYPE_CHECKING:
    from galaxy.model import WorkflowInvocation
    from galaxy.workflow.scheduling_dependencies import SchedulingDependencies


log = logging.getLogger(__name__)


class CoreWorkflowSchedulingPlugin(ActiveWorkflowSchedulingPlugin):
    plugin_type = "core"

    def __init__(self, **kwds):
        self.expression_workers = ExpressionWorkers()

    def startup(self, app):
        self.app = app

    def after_scheduling(self) -> None:
        self.expression_workers.discard_idle()

    def shutdown(self):
        self.expression_workers.close()

    def schedule(self, workflow_invocation: "WorkflowInvocation") -> "SchedulingDependencies":
        workflow = workflow_invocation.workflow
        history = workflow_invocation.history
        request_context = context.WorkRequestContext(
            app=self.app, history=history, user=history.user
        )  # trans-like object not tied to a web-thread.
        workflow_run_config = run_request.workflow_request_to_run_config(workflow_invocation)
        try:
            return run.schedule(
                trans=request_context,
                workflow=workflow,
                workflow_run_config=workflow_run_config,
                workflow_invocation=workflow_invocation,
                expression_workers=self.expression_workers,
            )
        finally:
            if not workflow_invocation.active:
                self.expression_workers.discard(workflow_invocation.id)


__all__ = ("CoreWorkflowSchedulingPlugin",)
