"""This module describes the abstract interface for :class:`InstrumentPlugin`.

These are responsible for collecting and formatting a coherent set of metrics.
"""

from abc import (
    ABCMeta,
    abstractmethod,
)


class ErrorPlugin(metaclass=ABCMeta):
    """Describes how to send bug reports to various locations."""

    supports_invocation_reports: bool = False

    @property
    @abstractmethod
    def plugin_type(self):
        """Short string providing labelling this plugin"""

    def can_submit(self) -> bool:
        """Return whether this plugin is sufficiently configured to submit reports."""
        return True

    def can_submit_invocation_report(self) -> bool:
        """Return whether this plugin can submit workflow invocation error reports."""
        return self.supports_invocation_reports and self.can_submit()

    def submit_report(self, dataset, job, tool, **kwargs):
        """Submit the bug report and render a string to be displayed to the user."""
        return None

    def submit_invocation_report(self, invocation, **kwargs):
        """Submit the bug report for an invocation and render a string to be displayed to the user."""
        return None
