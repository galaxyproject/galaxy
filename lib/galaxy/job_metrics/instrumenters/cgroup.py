"""The module describes the ``cgroup`` job metrics plugin."""

import logging
from collections.abc import Callable
from typing import (
    Any,
    NamedTuple,
    TypeAlias,
)

from galaxy.util import (
    asbool,
    nice_size,
)
from . import InstrumentPlugin
from .. import formatting

log = logging.getLogger(__name__)

VALID_VERSIONS = ("auto", "1", "2")
DEFAULT_PARAMS = (
    # cgroupsv1 - this is probably more params than are useful to collect, but don't remove any for legacy reasons
    "memory.memsw.max_usage_in_bytes",
    "memory.max_usage_in_bytes",
    "memory.limit_in_bytes",
    "memory.memsw.limit_in_bytes",
    "memory.soft_limit_in_bytes",
    "memory.failcnt",
    "memory.oom_control.oom_kill_disable",
    "memory.oom_control.under_oom",
    "cpuacct.usage",
    # cgroupsv2
    "memory.events.oom_kill",
    "memory.peak",
    "cpu.stat.system_usec",
    "cpu.stat.usage_usec",
    "cpu.stat.user_usec",
)
TITLES = {
    # cgroupsv1
    "memory.memsw.max_usage_in_bytes": "Max memory usage (MEM+SWP)",
    "memory.max_usage_in_bytes": "Max memory usage (MEM)",
    "memory.limit_in_bytes": "Memory limit on cgroup (MEM)",
    "memory.memsw.limit_in_bytes": "Memory limit on cgroup (MEM+SWP)",
    "memory.soft_limit_in_bytes": "Memory softlimit on cgroup",
    "memory.failcnt": "Failed to allocate memory count",
    "memory.oom_control.oom_kill_disable": "OOM Control enabled",
    "memory.oom_control.oom_kill": "Number of processes belonging to this cgroup killed by any kind of OOM killer",
    "memory.oom_control.under_oom": "Was OOM Killer active?",
    "cpuacct.usage": "CPU Time",
    # cgroupsv2
    "memory.events.low": "Number of times the cgroup was reclaimed due to high memory pressure even though its usage is under the low "
    "boundary",
    "memory.events.high": "Number of times processes of the cgroup were throttled and routed to perform direct memory reclaim because "
    "the high memory boundary was exceeded",
    "memory.events.max": "Number of times the cgroup's memory usage was about to go over the max boundary",
    "memory.events.oom": "Number of time the cgroup's memory usage reached the limit and allocation was about to fail",
    "memory.events.oom_kill": "Number of processes belonging to this cgroup killed by any kind of OOM killer",
    "memory.events.oom_group_kill": "Number of times a group OOM has occurred",
    "memory.high": "Memory usage throttle limit",
    "memory.low": "Best-effort memory protection",
    "memory.max": "Memory usage hard limit",
    "memory.min": "Hard memory protection",
    "memory.peak": "Max memory usage recorded",
    "memory.peak_no_file_cache": "Max memory usage excluding file cache (sampled)",
    "cpu.stat.system_usec": "CPU system time",
    "cpu.stat.usage_usec": "CPU usage time",
    "cpu.stat.user_usec": "CPU user time",
}
CONVERSION: dict[str, Callable[[Any], str]] = {
    "memory.oom_control.oom_kill_disable": lambda x: "No" if x == 1 else "Yes",
    "memory.oom_control.under_oom": lambda x: "Yes" if x == 1 else "No",
    "memory.peak": lambda x: nice_size(x, binary=True),
    "memory.peak_no_file_cache": lambda x: nice_size(x, binary=True),
    "cpuacct.usage": lambda x: formatting.seconds_to_str(x / 10**9),  # convert nanoseconds
    "cpu.stat.system_usec": lambda x: formatting.seconds_to_str(x / 10**6),  # convert microseconds
    "cpu.stat.usage_usec": lambda x: formatting.seconds_to_str(x / 10**6),  # convert microseconds
    "cpu.stat.user_usec": lambda x: formatting.seconds_to_str(x / 10**6),  # convert microseconds
}
CGROUPSV1_TEMPLATE = r"""
if [ -e "/proc/$$/cgroup" -a -d "{cgroup_mount}" -a ! -f "{cgroup_mount}/cgroup.controllers" ]; then
    cgroup_path=$(cat "/proc/$$/cgroup" | awk -F':' '($2=="cpuacct,cpu") || ($2=="cpu,cpuacct") {{print $3}}');
    if [ ! -e "{cgroup_mount}/cpu$cgroup_path/cpuacct.usage" ]; then
        cgroup_path="";
    fi;
    for f in {cgroup_mount}/{{cpu\,cpuacct,cpuacct\,cpu}}$cgroup_path/{{cpu,cpuacct}}.*; do
        if [ -f "$f" ]; then
            echo "__$(basename $f)__" >> {metrics}; cat "$f" >> {metrics} 2>/dev/null;
        fi;
    done;
    cgroup_path=$(cat "/proc/$$/cgroup" | awk -F':' '$2=="memory"{{print $3}}');
    if [ ! -e "{cgroup_mount}/memory$cgroup_path/memory.max_usage_in_bytes" ]; then
        cgroup_path="";
    fi;
    for f in {cgroup_mount}/memory$cgroup_path/memory.*; do
        echo "__$(basename $f)__" >> {metrics}; cat "$f" >> {metrics} 2>/dev/null;
    done;
fi
""".replace("\n", " ").strip()
CGROUPSV2_TEMPLATE = r"""
if [ -e "/proc/$$/cgroup" -a -f "{cgroup_mount}/cgroup.controllers" ]; then
    cgroup_path=$(cat "/proc/$$/cgroup" | awk -F':' '($1=="0") {{print $3}}');
    for f in {cgroup_mount}/${{cgroup_path}}/{{cpu,memory}}.*; do
        echo "__$(basename $f)__" >> {metrics}; cat "$f" >> {metrics} 2>/dev/null;
    done;
fi
""".replace("\n", " ").strip()


# memory.peak includes the page cache, so for jobs that read or write large files it sits at the
# memory limit no matter how little memory the tool itself needs. Like Slurm's
# JobAcctGatherParams=no_file_cache, sample memory.current minus the file LRU lists while the tool
# runs and keep the maximum. Each sample replaces the peak file via rename, so killing the sampler
# mid-write cannot leave a truncated value behind.
CGROUPSV2_SAMPLER_START_TEMPLATE = r"""
if [ -e "/proc/$$/cgroup" -a -f "{cgroup_mount}/cgroup.controllers" ]; then
    _galaxy_cgroup_dir="{cgroup_mount}$(awk -F':' '($1=="0") {{print $3}}' "/proc/$$/cgroup")";
    if [ -f "$_galaxy_cgroup_dir/memory.current" -a -f "$_galaxy_cgroup_dir/memory.stat" ]; then
        (
            _galaxy_peak=0;
            while true; do
                _galaxy_peak=$(awk -v peak="$_galaxy_peak" 'FNR == NR {{ current = $1; next }} $1 == "active_file" || $1 == "inactive_file" {{ file += $2 }} END {{ value = current - file; if (value < peak) value = peak; printf "%.0f\n", value }}' "$_galaxy_cgroup_dir/memory.current" "$_galaxy_cgroup_dir/memory.stat") || break;
                echo "$_galaxy_peak" > '{peak_file}.tmp' && mv -f '{peak_file}.tmp' '{peak_file}';
                sleep {interval};
            done;
        ) > /dev/null 2>&1 < /dev/null &
        _galaxy_cgroup_sampler_pid=$!;
    fi;
fi
""".replace("\n", " ").strip()
CGROUPSV2_SAMPLER_STOP_TEMPLATE = r"""
if [ -n "${_galaxy_cgroup_sampler_pid:-}" ]; then
    kill "$_galaxy_cgroup_sampler_pid" 2> /dev/null;
    wait "$_galaxy_cgroup_sampler_pid" 2> /dev/null;
fi
""".replace("\n", " ").strip()


MetricValue: TypeAlias = int | float | str


class Metric(NamedTuple):
    key: str
    subkey: str
    value: MetricValue


class CgroupPluginFormatter(formatting.JobMetricFormatter):
    def format(self, key: str, value: Any) -> formatting.FormattedMetric:
        title = TITLES.get(key, key)
        if key in CONVERSION:
            return formatting.FormattedMetric(title, CONVERSION[key](value))
        elif key.endswith("_bytes"):
            try:
                return formatting.FormattedMetric(title, nice_size(value, binary=True))
            except ValueError:
                pass
        else:
            try:
                int_value = int(value)
                if value == int_value:
                    value = int_value
            except TypeError:
                pass
        return formatting.FormattedMetric(title, str(value))


class CgroupPlugin(InstrumentPlugin):
    """Plugin that collects memory and cpu utilization from within a cgroup."""

    plugin_type = "cgroup"
    formatter = CgroupPluginFormatter()

    def __init__(self, **kwargs: Any) -> None:
        self.verbose = asbool(kwargs.get("verbose", False))
        self.cgroup_mount = kwargs.get("cgroup_mount", "/sys/fs/cgroup")
        self.version = str(kwargs.get("version", "auto"))
        assert self.version in VALID_VERSIONS, f"cgroup metric version option must be one of {VALID_VERSIONS}"
        params_str = kwargs.get("params", None)
        if isinstance(params_str, list):
            params = params_str
        elif params_str:
            params = [v.strip() for v in params_str.split(",")]
        else:
            params = list(DEFAULT_PARAMS)
        self.params = params
        self.sample_interval = float(kwargs.get("sample_interval", 0))
        assert self.sample_interval >= 0, "cgroup metric sample_interval option must not be negative"

    def __samples_memory(self) -> bool:
        return self.sample_interval > 0 and self.version in ("auto", "2")

    def pre_execute_instrument(self, job_directory: str) -> list[str] | None:
        if not self.__samples_memory():
            return None
        return [
            CGROUPSV2_SAMPLER_START_TEMPLATE.format(
                cgroup_mount=self.cgroup_mount,
                peak_file=self.__peak_no_file_cache_file(job_directory),
                interval=f"{self.sample_interval:g}",
            )
        ]

    def post_execute_instrument(self, job_directory: str) -> list[str]:
        commands: list[str] = []
        if self.__samples_memory():
            commands.append(CGROUPSV2_SAMPLER_STOP_TEMPLATE)
        if self.version in ("auto", "1"):
            commands.append(self.__record_cgroup_v1_usage(job_directory))
        if self.version in ("auto", "2"):
            commands.append(self.__record_cgroup_v2_usage(job_directory))
        return commands

    def job_properties(self, job_id: int, job_directory: str) -> dict[str, MetricValue]:
        metrics = self.__read_metrics(self.__cgroup_metrics_file(job_directory))
        peak_no_file_cache = self.__read_peak_no_file_cache(job_directory)
        if peak_no_file_cache is not None:
            metrics["memory.peak_no_file_cache"] = peak_no_file_cache
        return metrics

    def __record_cgroup_v1_usage(self, job_directory: str) -> str:
        return CGROUPSV1_TEMPLATE.format(
            metrics=self.__cgroup_metrics_file(job_directory), cgroup_mount=self.cgroup_mount
        )

    def __record_cgroup_v2_usage(self, job_directory: str) -> str:
        return CGROUPSV2_TEMPLATE.format(
            metrics=self.__cgroup_metrics_file(job_directory), cgroup_mount=self.cgroup_mount
        )

    def __cgroup_metrics_file(self, job_directory: str) -> str:
        return self._instrument_file_path(job_directory, "_metrics")

    def __peak_no_file_cache_file(self, job_directory: str) -> str:
        return self._instrument_file_path(job_directory, "_peak_no_file_cache")

    def __read_peak_no_file_cache(self, job_directory: str) -> int | None:
        try:
            with open(self.__peak_no_file_cache_file(job_directory)) as fh:
                return int(fh.read())
        except FileNotFoundError:
            return None
        except ValueError:
            log.warning("Could not parse sampled cgroup memory peak in %s", job_directory)
            return None

    def __read_metrics(self, path: str) -> dict[str, MetricValue]:
        metrics: dict[str, MetricValue] = {}
        key: str | None = None
        hierarchical_memory_limit: int | None = None
        hierarchical_memsw_limit: int | None = None
        with open(path) as infile:
            for line in infile:
                try:
                    metric, key = self.__read_key_value(line.strip(), key)
                except Exception:
                    log.exception("Caught exception attempting to read metric from cgroup line: %s", line)
                    metric = None
                if not metric:
                    continue
                if metric.subkey == "memory.stat.hierarchical_memory_limit" and isinstance(metric.value, int):
                    hierarchical_memory_limit = metric.value
                elif metric.subkey == "memory.stat.hierarchical_memsw_limit" and isinstance(metric.value, int):
                    hierarchical_memsw_limit = metric.value
                self.__add_metric(metrics, metric)
        if hierarchical_memory_limit is not None:
            for mem_key in ("memory.limit_in_bytes", "memory.soft_limit_in_bytes"):
                if isinstance(metrics.get(mem_key), int):
                    metrics[mem_key] = min(metrics[mem_key], hierarchical_memory_limit)
        if hierarchical_memsw_limit is not None and isinstance(metrics.get("memory.memsw.limit_in_bytes"), int):
            metrics["memory.memsw.limit_in_bytes"] = min(
                metrics["memory.memsw.limit_in_bytes"], hierarchical_memsw_limit
            )
        return metrics

    def __add_metric(self, metrics: dict[str, MetricValue], metric: Metric) -> None:
        if metric.subkey in self.params or self.verbose:
            metrics[metric.subkey] = metric.value

    def __read_key_value(self, line: str, key: str | None) -> tuple[Metric | None, str]:
        if line.startswith("__") and line.endswith("__"):
            # line is the beginning of a new param
            key = line[2:][:-2]
            return (None, key)
        if key is None:
            raise ValueError("Metric value found before any metric key")
        if line.count(" ") == 1:
            # line has a subkey
            subkey, value = line.split(" ", 1)
            subkey = ".".join((key, subkey))
        else:
            # line does not have a subkey
            subkey = key
            value = line
        typed_value = self.__type_value(value)
        return (Metric(key, subkey, typed_value), key)

    def __type_value(self, value: str) -> MetricValue:
        try:
            try:
                return int(value)
            except ValueError:
                return float(value)
        except ValueError:
            return value


__all__ = ("CgroupPlugin",)
