"""The module describes the ``core`` job metrics plugin."""

import datetime
import json
import logging
import math
import zoneinfo
from typing import (
    Any,
)

from galaxy.util import asbool
from . import (
    InstrumentPlugin,
    ProvidesJobMetricsContext,
)
from ..formatting import (
    FormattedMetric,
    JobMetricFormatter,
    seconds_to_str,
)
from ..safety import Safety

log = logging.getLogger(__name__)

GALAXY_SLOTS_KEY = "galaxy_slots"
GALAXY_MEMORY_MB_KEY = "galaxy_memory_mb"
GALAXY_REQUESTED_GPUS_KEY = "galaxy_requested_gpus"
START_EPOCH_KEY = "start_epoch"
END_EPOCH_KEY = "end_epoch"
RUNTIME_SECONDS_KEY = "runtime_seconds"
CONTAINER_ID = "container_id"
CONTAINER_TYPE = "container_type"
RESUBMISSION_COUNT_KEY = "resubmission_count"


class CorePluginFormatter(JobMetricFormatter):
    def __init__(self, timezone: str | None, show_zero_resubmissions: bool = False):
        self.tz: zoneinfo.ZoneInfo | None = None
        self.strftime_format = "%Y-%m-%d %H:%M:%S"
        self.show_zero_resubmissions = show_zero_resubmissions
        self.__init_tz(timezone)

    def __init_tz(self, timezone: str | None):
        if timezone:
            self.tz = zoneinfo.ZoneInfo(timezone)
            self.strftime_format = "%Y-%m-%d %H:%M:%S %Z (%z)"

    def format(self, key: str, value: Any) -> FormattedMetric | None:
        if key == CONTAINER_ID:
            return FormattedMetric("Container ID", value)
        if key == CONTAINER_TYPE:
            return FormattedMetric("Container Type", value)
        if key == GALAXY_REQUESTED_GPUS_KEY:
            if not value:
                # Routing may record zero on every CPU job; like a zero resubmission count, it is not worth a row.
                return None
            # A request may be a share of a GPU, so this is the one numeric core metric that is not a whole number.
            return FormattedMetric("GPUs Requested", f"{float(value):g}")
        value = int(value)
        if key == RESUBMISSION_COUNT_KEY:
            if not value and not self.show_zero_resubmissions:
                # Recorded on every job so the metric means the same thing everywhere, but a
                # count of zero describes almost every job and is not worth a row in the UI.
                return None
            return FormattedMetric("Resubmission Count", f"{value}")
        if key == GALAXY_SLOTS_KEY:
            return FormattedMetric("Cores Allocated", f"{value}")
        elif key == GALAXY_MEMORY_MB_KEY:
            return FormattedMetric("Memory Allocated (MB)", f"{value}")
        elif key == RUNTIME_SECONDS_KEY:
            return FormattedMetric("Job Runtime (Wall Clock)", seconds_to_str(value))
        else:
            title = "Job Start Time" if key == START_EPOCH_KEY else "Job End Time"
            dt = datetime.datetime.fromtimestamp(value, tz=self.tz)
            return FormattedMetric(title, dt.strftime(self.strftime_format))


class CorePlugin(InstrumentPlugin):
    """Simple plugin that collects data without external dependencies. In
    particular it currently collects value set for Galaxy slots.
    """

    plugin_type = "core"
    # Class-level fallback, for formatting metrics recorded by a plugin that is no longer in
    # the metrics configuration and so has no instance to ask. Deliberately left unconfigured
    # rather than borrowed from an instance: which instance is built first is an accident of
    # destination ordering, and should not decide how those metrics render.
    formatter = CorePluginFormatter(None)
    default_safety = Safety.SAFE

    def __init__(self, **kwargs):
        self.formatter = CorePluginFormatter(
            kwargs.get("timezone"),
            show_zero_resubmissions=asbool(kwargs.get("show_zero_resubmissions", False)),
        )

    def pre_execute_instrument(self, job_directory: str) -> list[str]:
        commands = []
        commands.append(self.__record_galaxy_slots_command(job_directory))
        commands.append(self.__record_galaxy_memory_mb_command(job_directory))
        commands.append(self.__record_galaxy_requested_gpus_command(job_directory))
        commands.append(self.__record_seconds_since_epoch_to_file(job_directory, "start"))
        return commands

    def post_execute_instrument(self, job_directory: str) -> list[str]:
        commands = []
        commands.append(self.__record_seconds_since_epoch_to_file(job_directory, "end"))
        return commands

    def job_properties(self, job_id, job_directory: str) -> dict[str, Any]:
        galaxy_slots_file = self.__galaxy_slots_file(job_directory)
        galaxy_memory_mb_file = self.__galaxy_memory_mb_file(job_directory)

        properties = {}
        properties[GALAXY_SLOTS_KEY] = self.__read_integer(galaxy_slots_file)
        properties[GALAXY_MEMORY_MB_KEY] = self.__read_integer(galaxy_memory_mb_file)
        requested_gpus = self.__read_requested_gpus(self.__galaxy_requested_gpus_file(job_directory))
        if requested_gpus is not None:
            properties[GALAXY_REQUESTED_GPUS_KEY] = requested_gpus
        start = self.__read_seconds_since_epoch(job_directory, "start")
        end = self.__read_seconds_since_epoch(job_directory, "end")
        properties.update(self.__read_container_details(job_directory))
        if start is not None and end is not None:
            properties[START_EPOCH_KEY] = start
            properties[END_EPOCH_KEY] = end
            properties[RUNTIME_SECONDS_KEY] = end - start
        return properties

    def collect(self, job: ProvidesJobMetricsContext, job_directory: str) -> dict[str, Any]:
        properties = self.job_properties(job.id, job_directory)
        properties[RESUBMISSION_COUNT_KEY] = job.resubmission_count
        return properties

    def get_container_file_path(self, job_directory):
        return self._instrument_file_path(job_directory, "container")

    def __read_container_details(self, job_directory) -> dict[str, str]:
        try:
            with open(self.get_container_file_path(job_directory)) as fh:
                return json.load(fh)
        except FileNotFoundError:
            return {}

    def __record_galaxy_slots_command(self, job_directory):
        galaxy_slots_file = self.__galaxy_slots_file(job_directory)
        return f"""echo "$GALAXY_SLOTS" > '{galaxy_slots_file}' """

    def __record_galaxy_memory_mb_command(self, job_directory):
        galaxy_memory_mb_file = self.__galaxy_memory_mb_file(job_directory)
        return f"""echo "$GALAXY_MEMORY_MB" > '{galaxy_memory_mb_file}' """

    def __record_galaxy_requested_gpus_command(self, job_directory: str) -> str:
        galaxy_requested_gpus_file = self.__galaxy_requested_gpus_file(job_directory)
        return f"""echo "$GALAXY_REQUESTED_GPUS" > '{galaxy_requested_gpus_file}' """

    def __record_seconds_since_epoch_to_file(self, job_directory, name):
        path = self._instrument_file_path(job_directory, f"epoch_{name}")
        return f'date +"%s" > {path}'

    def __read_seconds_since_epoch(self, job_directory, name):
        path = self._instrument_file_path(job_directory, f"epoch_{name}")
        return self.__read_integer(path)

    def __galaxy_slots_file(self, job_directory):
        return self._instrument_file_path(job_directory, "galaxy_slots")

    def __galaxy_memory_mb_file(self, job_directory):
        return self._instrument_file_path(job_directory, "galaxy_memory_mb")

    def __galaxy_requested_gpus_file(self, job_directory: str) -> str:
        return self._instrument_file_path(job_directory, "galaxy_requested_gpus")

    def __read_requested_gpus(self, path: str) -> float | None:
        try:
            with open(path) as fh:
                value = float(fh.read())
        except (OSError, ValueError):
            return None
        if not math.isfinite(value) or value < 0:
            return None
        return value

    def __read_integer(self, path):
        value = None
        try:
            value = int(open(path).read())
        except Exception:
            pass
        return value


__all__ = ("CorePlugin",)
