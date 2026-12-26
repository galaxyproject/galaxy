"""Unit tests for Google Cloud Batch job runner utility methods."""

import json
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

import pytest
from google.cloud import batch_v1

from galaxy.jobs.runners import RunnerParams
from galaxy.jobs.runners.gcp_batch import (
    GoogleCloudBatchJobRunner,
    RUNNER_PARAM_SPECS,
)
from galaxy.jobs.runners.util.gcp_batch import (
    compute_gpu_machine_type,
    convert_cpu_to_milli,
    convert_duration_to_seconds,
    convert_memory_to_mib,
    DEFAULT_MAX_RUN_DURATION,
    gpu_count_for_machine_type,
    parse_docker_volumes_param,
    parse_volume_spec,
    parse_volumes_param,
    resolve_gpu_count,
    resolve_gpu_type,
    resolve_max_run_duration,
    resolve_provisioning_model,
    sanitize_label_value,
)
from galaxy.managers.admin_settings import AdminSettingsStore

ProvisioningModel = batch_v1.AllocationPolicy.ProvisioningModel


class TestSanitizeLabelValue:
    """Tests for sanitize_label_value helper function."""

    @pytest.mark.parametrize(
        "input_value,expected",
        [
            ("HelloWorld", "helloworld"),  # lowercase conversion
            ("tool@1.0", "tool-1-0"),  # invalid chars replaced
            ("a--b---c", "a-b-c"),  # consecutive dashes collapsed
            ("--value--", "value"),  # leading/trailing dashes stripped
            ("", "unknown"),  # empty string
            (None, "unknown"),  # None value
            ("@#$%", "unknown"),  # all invalid chars
            ("valid-label_123", "valid-label-123"),  # underscores replaced with dashes
            ("a" * 100, "a" * 63),  # truncation at max_length
            ("a" * 62 + "-x", "a" * 62),  # a truncated identified does not end with a dash
        ],
    )
    def test_sanitize_label_value(self, input_value, expected):
        result = sanitize_label_value(input_value)
        assert result == expected


class TestConvertCpuToMilli:
    """Tests for convert_cpu_to_milli helper function."""

    @pytest.mark.parametrize(
        "input_value,expected",
        [
            ("2", 2000),  # integer string
            ("1.5", 1500),  # decimal string
            ("500m", 500),  # milli format
            ("0.25", 250),  # fractional cpu
            ("", 1000),  # empty string -> default
            (None, 1000),  # None -> default
            ("abcm", 1000),  # invalid milli format -> default
            ("invalid", 1000),  # invalid format -> default
            ("1", 1000),  # single cpu
            ("4", 4000),  # four cpus
            ("100m", 100),  # small milli value
            ("2500m", 2500),  # larger milli value
        ],
    )
    def test_convert_cpu_to_milli(self, input_value, expected):
        result = convert_cpu_to_milli(input_value)
        assert result == expected


class TestConvertMemoryToMib:
    """Tests for convert_memory_to_mib helper function."""

    @pytest.mark.parametrize(
        "input_value,expected",
        [
            ("2048", 2048),  # plain number
            ("512Mi", 512),  # MiB suffix
            ("512MiB", 512),  # MiB suffix (full)
            ("2Gi", 2048),  # GiB suffix
            ("1gib", 1024),  # GiB lowercase
            ("1024", 1024),  # plain number
            ("", 2048),  # empty -> default
            (None, 2048),  # None -> default
            ("invalid-format", 2048),  # invalid -> default
            ("1.5Gi", 1536),  # decimal GiB
            ("256Mi", 256),  # small MiB value
            ("4Gi", 4096),  # larger GiB value
            # Decimal units (KB/MB/GB use powers of 1000, converted to MiB)
            ("1gb", 953),  # 1 GB -> MiB (10^9 / 1024^2)
            ("4gb", 3814),  # larger GB value
            ("2g", 1907),  # GB short form
            ("1000mb", 953),  # 1000 MB == 1 GB == 953 MiB (consistency check)
            ("1024mb", 976),  # MB -> MiB
            ("1000m", 953),  # MB short form
            ("1048576kb", 1000),  # KB -> MiB
            # Binary KiB
            ("1024kib", 1),  # KiB -> MiB (value / 1024)
            ("2048ki", 2),  # KiB short form
            # Unknown unit falls back to treating the value as MiB
            ("5xyz", 5),
        ],
    )
    def test_convert_memory_to_mib(self, input_value, expected):
        result = convert_memory_to_mib(input_value)
        assert result == expected


class TestParseVolumeSpec:
    """Tests for parse_volume_spec helper function."""

    def test_basic_nfs_volume(self):
        result = parse_volume_spec("10.0.0.1:/galaxy:/mnt/nfs")
        assert result == {
            "server": "10.0.0.1",
            "remote_path": "/galaxy",
            "mount_path": "/mnt/nfs",
            "read_only": False,
        }

    def test_read_only_volume(self):
        result = parse_volume_spec("nfs-server:/exports:/data:ro")
        assert result == {
            "server": "nfs-server",
            "remote_path": "/exports",
            "mount_path": "/data",
            "read_only": True,
        }

    def test_read_only_with_r(self):
        result = parse_volume_spec("server:/path:/mount:r")
        assert result is not None
        assert result["read_only"] is True

    def test_read_only_with_readonly(self):
        result = parse_volume_spec("server:/path:/mount:readonly")
        assert result is not None
        assert result["read_only"] is True

    def test_invalid_too_few_parts(self):
        result = parse_volume_spec("server:/path")
        assert result is None

    def test_empty_string(self):
        result = parse_volume_spec("")
        assert result is None

    def test_none_input(self):
        result = parse_volume_spec(None)
        assert result is None

    def test_whitespace_handling(self):
        result = parse_volume_spec(" server : /path : /mount ")
        assert result == {
            "server": "server",
            "remote_path": "/path",
            "mount_path": "/mount",
            "read_only": False,
        }


class TestParseVolumesParam:
    """Tests for parse_volumes_param helper function."""

    def test_single_volume(self):
        result = parse_volumes_param("10.0.0.1:/galaxy:/mnt/nfs")
        assert len(result) == 1
        assert result[0]["server"] == "10.0.0.1"

    def test_multiple_volumes(self):
        result = parse_volumes_param("10.0.0.1:/galaxy:/mnt/nfs,cvmfs:/cvmfs:/cvmfs:ro")
        assert len(result) == 2
        assert result[0]["server"] == "10.0.0.1"
        assert result[0]["read_only"] is False
        assert result[1]["server"] == "cvmfs"
        assert result[1]["read_only"] is True

    def test_empty_string(self):
        result = parse_volumes_param("")
        assert result == []

    def test_none_input(self):
        result = parse_volumes_param(None)
        assert result == []

    def test_whitespace_between_volumes(self):
        result = parse_volumes_param("server1:/p1:/m1 , server2:/p2:/m2")
        assert len(result) == 2

    def test_invalid_volumes_skipped(self):
        result = parse_volumes_param("valid:/path:/mount,invalid,another:/p:/m")
        assert len(result) == 2


class TestParseDockerVolumesParam:
    """Tests for parse_docker_volumes_param helper function."""

    def test_single_volume(self):
        result = parse_docker_volumes_param("/host/path:/container/path")
        assert result == '-v "/host/path:/container/path"'

    def test_multiple_volumes(self):
        result = parse_docker_volumes_param("/path1:/mount1,/path2:/mount2:ro")
        assert result == '-v "/path1:/mount1" -v "/path2:/mount2:ro"'

    def test_empty_string(self):
        result = parse_docker_volumes_param("")
        assert result == ""

    def test_none_input(self):
        result = parse_docker_volumes_param(None)
        assert result == ""

    def test_cvmfs_example(self):
        result = parse_docker_volumes_param("/cvmfs/data.galaxyproject.org:/cvmfs/data.galaxyproject.org:ro")
        assert result == '-v "/cvmfs/data.galaxyproject.org:/cvmfs/data.galaxyproject.org:ro"'


class TestConvertDurationToSeconds:
    """Tests for convert_duration_to_seconds helper function."""

    @pytest.mark.parametrize(
        "input_value,expected",
        [
            ("3600s", "3600s"),  # seconds suffix
            ("86400s", "86400s"),  # larger seconds value
            ("0s", "0s"),  # zero seconds
            ("30m", "1800s"),  # minutes to seconds
            ("90m", "5400s"),  # larger minutes
            ("2h", "7200s"),  # hours to seconds
            ("24h", "86400s"),  # 24 hours
            ("1d", "86400s"),  # days to seconds
            ("7d", "604800s"),  # 7 days
            ("3600", "3600s"),  # plain integer string (seconds assumed)
            ("86400", "86400s"),  # plain integer string
            (3600, "3600s"),  # numeric int
            (7200, "7200s"),  # numeric int
            (7200.0, "7200s"),  # numeric float
            ("1.5h", "5400s"),  # fractional hours
            ("2.5d", "216000s"),  # fractional days
            ("0.5h", "1800s"),  # half hour
            ("", DEFAULT_MAX_RUN_DURATION),  # empty string -> default
            (None, DEFAULT_MAX_RUN_DURATION),  # None -> default
            ("invalid", DEFAULT_MAX_RUN_DURATION),  # garbage -> default
            ("abcs", DEFAULT_MAX_RUN_DURATION),  # invalid with s suffix -> default
            ("xxh", DEFAULT_MAX_RUN_DURATION),  # invalid with h suffix -> default
            ("zzm", DEFAULT_MAX_RUN_DURATION),  # invalid with m suffix -> default
            ("qqd", DEFAULT_MAX_RUN_DURATION),  # invalid with d suffix -> default
        ],
    )
    def test_convert_duration_to_seconds(self, input_value, expected):
        result = convert_duration_to_seconds(input_value)
        assert result == expected


class TestResolveMaxRunDuration:
    """Tests for resolve_max_run_duration priority resolution."""

    def test_resource_param_walltime_highest_priority(self):
        """User-specified walltime wins over everything."""
        result = resolve_max_run_duration(
            destination_params={"max_run_duration": "2h"},
            runner_params={"max_run_duration": "1h"},
            resource_params={"walltime": "3600"},
        )
        assert result == "3600s"

    def test_destination_max_run_duration_over_dest_walltime(self):
        """Destination 'max_run_duration' beats destination 'walltime'."""
        result = resolve_max_run_duration(
            destination_params={"max_run_duration": "2h", "walltime": "1h"},
            runner_params={"max_run_duration": "86400s"},
            resource_params={},
        )
        assert result == "7200s"

    def test_destination_walltime_over_runner_default(self):
        """Destination 'walltime' beats the runner-level default."""
        result = resolve_max_run_duration(
            destination_params={"walltime": "4h"},
            runner_params={"max_run_duration": "86400s"},
            resource_params={},
        )
        assert result == "14400s"

    def test_runner_default_fallback(self):
        """Falls back to runner-level max_run_duration when nothing else set."""
        result = resolve_max_run_duration(
            destination_params={},
            runner_params={"max_run_duration": "3600s"},
            resource_params={},
        )
        assert result == "3600s"

    def test_global_default_when_nothing_set(self):
        """Falls back to DEFAULT_MAX_RUN_DURATION when params dict has no key."""
        result = resolve_max_run_duration(
            destination_params={},
            runner_params={},
            resource_params={},
        )
        assert result == DEFAULT_MAX_RUN_DURATION

    def test_resource_walltime_over_destination_max_run_duration(self):
        """User walltime overrides destination max_run_duration."""
        result = resolve_max_run_duration(
            destination_params={"max_run_duration": "1h"},
            runner_params={"max_run_duration": "86400s"},
            resource_params={"walltime": "2d"},
        )
        assert result == "172800s"

    def test_destination_max_run_duration_normalizes_format(self):
        """Duration values are normalized through convert_duration_to_seconds."""
        result = resolve_max_run_duration(
            destination_params={"max_run_duration": "48h"},
            runner_params={},
            resource_params={},
        )
        assert result == "172800s"

    def test_empty_walltime_ignored(self):
        """Empty walltime in resource params is skipped."""
        result = resolve_max_run_duration(
            destination_params={},
            runner_params={"max_run_duration": "7200s"},
            resource_params={"walltime": ""},
        )
        assert result == "7200s"


def _sleep_runner(runner_params, job_runner_monitor_sleep=1.0):
    """A runner instance with __init__ skipped, for exercising monitor_sleep_time."""
    runner = object.__new__(GoogleCloudBatchJobRunner)
    runner.runner_params = runner_params
    config = SimpleNamespace(job_runner_monitor_sleep=job_runner_monitor_sleep)
    runner.app = cast(Any, SimpleNamespace(config=config))
    return runner


class TestMonitorSleepTime:
    """The runner throttles its monitor loop to the configured polling_interval so
    the base loop does not poll the GCP Batch API more often than necessary."""

    def test_uses_polling_interval_over_default_monitor_sleep(self):
        runner = _sleep_runner({"polling_interval": 30}, job_runner_monitor_sleep=1.0)
        assert runner.monitor_sleep_time == 30

    def test_respects_larger_monitor_sleep(self):
        # max(global, polling_interval): a larger global sleep wins.
        runner = _sleep_runner({"polling_interval": 30}, job_runner_monitor_sleep=60)
        assert runner.monitor_sleep_time == 60

    def test_interval_default_resolves_via_spec(self):
        # polling_interval unset -> must fall back to the spec default (30) through
        # ParamsWithSpecs.__missing__; .get() would yield None and raise in max().
        runner = _sleep_runner(RunnerParams(specs={"polling_interval": dict(map=int, default=30)}, params={}))
        assert runner.monitor_sleep_time == 30


def _make_runner(runner_params=None):
    """Build a GoogleCloudBatchJobRunner without running __init__ (no GCP client).

    Only self.runner_params is set; tests add any other attribute they need, such as
    batch_client.
    """
    runner = object.__new__(GoogleCloudBatchJobRunner)
    runner.runner_params = RunnerParams(specs=RUNNER_PARAM_SPECS, params=runner_params or {})
    return runner


# Keys that _get_job_params copies from the destination / runner config. Derived
# dynamically (rather than hard-coded) so the parametrized tests below automatically
# cover any parameter added to _get_job_params in the future.
JOB_PARAM_KEYS = sorted(_make_runner()._get_job_params(SimpleNamespace(params={})).keys())


class TestGetJobParams:
    """Tests for GoogleCloudBatchJobRunner._get_job_params default resolution."""

    @pytest.mark.parametrize("key", JOB_PARAM_KEYS)
    def test_unset_param_falls_back_to_spec_default(self, key):
        """Every copied parameter resolves to its spec default when nothing overrides it.

        This is the regression guard: .get() on the RunnerParams defaultdict would
        bypass __missing__ and yield None instead of the configured default.
        """
        runner = _make_runner()
        destination = SimpleNamespace(params={})

        params = runner._get_job_params(destination)

        assert params[key] == RUNNER_PARAM_SPECS[key]["default"]

    @pytest.mark.parametrize("key", JOB_PARAM_KEYS)
    def test_destination_overrides_every_param(self, key):
        """A value on the job destination takes precedence over the spec default for every param.

        Destination params are not passed through the RunnerParams spec mapping, so a
        plain string sentinel is a valid override for every key.
        """
        runner = _make_runner()
        sentinel = "destination-sentinel-value"
        destination = SimpleNamespace(params={key: sentinel})

        params = runner._get_job_params(destination)

        assert params[key] == sentinel

    def test_runner_config_overrides_default(self):
        """A value set in the runner (plugin) config is used when the destination is silent."""
        runner = _make_runner({"job_id_prefix": "from-config"})
        destination = SimpleNamespace(params={})

        params = runner._get_job_params(destination)

        assert params["job_id_prefix"] == "from-config"

    def test_destination_overrides_runner_config(self):
        """Destination params win over runner config, which wins over the spec default."""
        runner = _make_runner({"job_id_prefix": "from-config"})
        destination = SimpleNamespace(params={"job_id_prefix": "from-destination"})

        params = runner._get_job_params(destination)

        assert params["job_id_prefix"] == "from-destination"


class TestComputeGpuMachineType:
    """GPU jobs select the smallest shape of the GPU type satisfying gpus/cores/mem."""

    @pytest.mark.parametrize(
        "gpu_count,cpu_milli,memory_mib,expected",
        [
            (1, 32000, 116 * 1024, "g2-standard-32"),  # the image_learner example
            (1, 1000, 1024, "g2-standard-4"),  # smallest single-GPU shape
            (1, 8000, 30 * 1024, "g2-standard-8"),
            (1, 12000, 40 * 1024, "g2-standard-12"),
            (1, 16000, 64 * 1024, "g2-standard-16"),  # exact fit
            (1, 1000, 100 * 1024, "g2-standard-32"),  # memory-driven, not cpu-driven
            (2, 24000, 96 * 1024, "g2-standard-24"),
            (4, 48000, 192 * 1024, "g2-standard-48"),
            (8, 96000, 384 * 1024, "g2-standard-96"),
        ],
    )
    def test_selects_expected_l4_machine_type(self, gpu_count, cpu_milli, memory_mib, expected):
        assert compute_gpu_machine_type("l4", gpu_count, cpu_milli, memory_mib).machine_type == expected

    @pytest.mark.parametrize(
        "gpu_type,gpu_count,cpu_milli,memory_mib,expected",
        [
            ("t4", 1, 1000, 1024, "n1-standard-2"),
            ("t4", 1, 4000, 15 * 1024, "n1-standard-4"),  # exact fit
            ("t4", 1, 4000, 16 * 1024, "n1-highmem-4"),  # more than 3.75 GB per vCPU
            ("t4", 2, 32000, 200 * 1024, "n1-highmem-32"),
            ("t4", 4, 64000, 100 * 1024, "n1-standard-64"),  # 4 T4s lift the 48 vCPU limit
            ("a100", 1, 4000, 16 * 1024, "a2-highgpu-1g"),
            ("a100", 2, 4000, 16 * 1024, "a2-highgpu-2g"),
            ("a100", 8, 96000, 680 * 1024, "a2-highgpu-8g"),
            ("a100", 16, 4000, 16 * 1024, "a2-megagpu-16g"),
        ],
    )
    def test_selects_expected_t4_and_a100_machine_type(self, gpu_type, gpu_count, cpu_milli, memory_mib, expected):
        assert compute_gpu_machine_type(gpu_type, gpu_count, cpu_milli, memory_mib).machine_type == expected

    @pytest.mark.parametrize(
        "gpu_type,gpu_count", [("l4", 3), ("l4", 5), ("l4", 6), ("l4", 7), ("l4", 16), ("t4", 8), ("a100", 3)]
    )
    def test_unsupported_gpu_count_raises(self, gpu_type, gpu_count):
        with pytest.raises(ValueError, match="not supported"):
            compute_gpu_machine_type(gpu_type, gpu_count, 4000, 16 * 1024)

    @pytest.mark.parametrize(
        "gpu_type,gpu_count,cpu_milli,expected",
        [
            ("l4", 1, 64000, "g2-standard-32"),
            ("l4", 2, 32000, "g2-standard-24"),
            ("t4", 1, 64000, "n1-standard-32"),
            ("a100", 1, 32000, "a2-highgpu-1g"),
        ],
    )
    def test_oversize_cpu_request_selects_the_largest_shape(self, gpu_type, gpu_count, cpu_milli, expected):
        """Fewer cores only slow the job down; more GPUs to get the cores would cost far more."""
        shape = compute_gpu_machine_type(gpu_type, gpu_count, cpu_milli, 16 * 1024)
        assert shape.machine_type == expected
        assert shape.vcpus * 1000 < cpu_milli

    @pytest.mark.parametrize(
        "gpu_type,gpu_count,memory_gib",
        [("l4", 1, 200), ("l4", 2, 97), ("t4", 1, 209), ("a100", 1, 116)],
    )
    def test_oversize_memory_request_raises(self, gpu_type, gpu_count, memory_gib):
        with pytest.raises(ValueError, match="satisfies the requested"):
            compute_gpu_machine_type(gpu_type, gpu_count, 1000, memory_gib * 1024)


class TestResolveGpuType:
    @pytest.mark.parametrize(
        "value,expected", [("t4", "t4"), ("L4", "l4"), (" A100 ", "a100"), (None, "l4"), ("", "l4")]
    )
    def test_normalizes(self, value, expected):
        assert resolve_gpu_type(value) == expected

    def test_invalid_type_raises_naming_the_choices(self):
        with pytest.raises(ValueError, match="expected one of t4, l4, a100"):
            resolve_gpu_type("h100")

    def test_invalid_runner_config_is_rejected(self):
        with pytest.raises(Exception, match="gpu_type"):
            _make_runner({"gpu_type": "h100"})


class TestResolveGpuCount:
    """gpus is a TPV scheduling quantity: a string, possibly fractional, that has to
    become a whole number of physical L4 devices."""

    @pytest.mark.parametrize(
        "value,expected",
        [
            (None, 0),  # unset
            ("", 0),  # empty destination interpolation
            (0, 0),
            ("0", 0),  # every non-GPU job arrives here once the destination forwards gpus
            ("0.0", 0),
            (1, 1),
            ("1", 1),  # the common case: forwarded as a string
            ("2", 2),
            ("8", 8),
            (0.25, 1),  # a share of a GPU still needs a whole card (upstream libcarna_render)
            ("0.25", 1),
            ("0.5", 1),
            ("1.5", 2),  # rounds up, never down
            (1.0, 1),
            ("1.0", 1),
        ],
    )
    def test_resolves_to_whole_gpus(self, value, expected):
        assert resolve_gpu_count(value) == expected

    @pytest.mark.parametrize("value", ["abc", "1x", "{gpus}", object(), "nan", "inf"])
    def test_non_numeric_raises_with_a_useful_message(self, value):
        with pytest.raises(ValueError, match="Invalid GPU request"):
            resolve_gpu_count(value)

    @pytest.mark.parametrize("value,expected", [("1", 1), ("0.25", 1), (0, 0)])
    def test_runner_config_values_go_through_the_param_spec_map(self, value, expected):
        """A fractional gpus in the plugin config must not break runner construction."""
        runner = _make_runner({"gpus": value})
        assert runner.runner_params["gpus"] == expected


class TestGpuCountForMachineType:
    """G2 and A2 shapes bundle their GPUs with the machine type, so the count has to be
    derivable from the type alone when a destination configures one explicitly."""

    @pytest.mark.parametrize(
        "machine_type,expected",
        [
            ("g2-standard-4", 1),
            ("g2-standard-32", 1),
            ("g2-standard-24", 2),
            ("g2-standard-48", 4),
            ("g2-standard-96", 8),
            ("a2-highgpu-1g", 1),
            ("a2-megagpu-16g", 16),
        ],
    )
    def test_known_shapes(self, machine_type, expected):
        assert gpu_count_for_machine_type(machine_type) == expected

    def test_unknown_g2_shape_still_carries_a_gpu(self):
        assert gpu_count_for_machine_type("g2-future-16") == 1

    @pytest.mark.parametrize("machine_type", [None, "", "n2-standard-4", "n1-standard-4"])
    def test_other_machine_types_have_none(self, machine_type):
        assert gpu_count_for_machine_type(machine_type) == 0


class TestGetGpus:
    """GoogleCloudBatchJobRunner._get_gpus resolution."""

    def test_resource_param_wins(self):
        runner = _make_runner()
        assert runner._get_gpus({"gpus": 1}, {"gpus": 2}) == 2

    def test_params_used_when_no_resource_param(self):
        runner = _make_runner()
        assert runner._get_gpus({"gpus": 1}, {}) == 1

    def test_defaults_to_zero(self):
        runner = _make_runner()
        assert runner._get_gpus({}, {}) == 0

    def test_zero_is_not_overridden_by_falsy_resource_param(self):
        runner = _make_runner()
        assert runner._get_gpus({"gpus": 0}, {"gpus": 0}) == 0

    @pytest.mark.parametrize("value", [0, "0", "0.0"])
    def test_explicit_zero_resource_param_overrides_destination(self, value):
        """A user asking for no GPUs must not be handed a GPU VM because the destination
        defaults to one; precedence is decided by presence, not truthiness."""
        runner = _make_runner()
        assert runner._get_gpus({"gpus": 2}, {"gpus": value}) == 0

    @pytest.mark.parametrize("value", [None, ""])
    def test_blank_resource_param_falls_back_to_destination(self, value):
        """An unset or blank form field is not a request for zero GPUs."""
        runner = _make_runner()
        assert runner._get_gpus({"gpus": 2}, {"gpus": value}) == 2

    @pytest.mark.parametrize(
        "value,expected",
        [("0", 0), ("1", 1), ("0.25", 1), ("0.5", 1), ("2", 2)],
    )
    def test_string_and_fractional_destination_values(self, value, expected):
        """TPV forwards gpus through param interpolation, so params holds strings."""
        runner = _make_runner()
        assert runner._get_gpus({"gpus": value}, {}) == expected

    @pytest.mark.parametrize(
        "value,expected",
        [("0", 0), ("1", 1), ("0.25", 1), ("2", 2)],
    )
    def test_string_and_fractional_resource_values(self, value, expected):
        runner = _make_runner()
        assert runner._get_gpus({}, {"gpus": value}) == expected

    def test_fractional_resource_param_wins_over_destination(self):
        """A fractional request is truthy after rounding, so it must still take precedence."""
        runner = _make_runner()
        assert runner._get_gpus({"gpus": "2"}, {"gpus": "0.25"}) == 1


TEST_JOB_FILE = "/mnt/nfs/jobs_directory/000/42/galaxy_42.sh"


def _fake_job_wrapper(destination_params=None, resource_params=None, tool_id="image_learner"):
    """A stand-in for the JobWrapper attributes the spec/script builders touch."""
    destination_params = destination_params if destination_params is not None else {}
    resource_params = resource_params if resource_params is not None else {}
    return cast(
        Any,
        SimpleNamespace(
            job_id=42,
            tool=SimpleNamespace(id=tool_id, version="1.0"),
            job_destination=SimpleNamespace(id="gcp_batch", tags=None, params=destination_params),
            get_id_tag=lambda: "42",
            get_resource_parameters=lambda: resource_params,
        ),
    )


def _fake_ajs(job_wrapper):
    return cast(Any, SimpleNamespace(job_file=TEST_JOB_FILE, job_wrapper=job_wrapper))


class TestContainerScriptGpuFlag:
    """The container must be started with --gpus, the analog of Singularity's --nv;
    without it a GPU job runs blind to the device on a correctly provisioned G2 VM."""

    def _render(self, gpus=None):
        runner = _make_runner()
        job_wrapper = _fake_job_wrapper()
        args: tuple[Any, ...] = (job_wrapper, _fake_ajs(job_wrapper), {}, "quay.io/example/tool:1.0", 4000, 8192)
        if gpus is None:
            # Exercise the default argument as well as the explicit one.
            return runner._create_container_execution_script(*args)
        return runner._create_container_execution_script(*args, gpus)

    @pytest.mark.parametrize("gpus", [1, 2, 4, 8])
    def test_gpu_flag_rendered_when_gpus_requested(self, gpus):
        assert "--gpus all" in self._render(gpus)

    def test_no_gpu_flag_for_cpu_jobs(self):
        """Guards every existing CPU job against a regression in the GPU branch."""
        assert "--gpus" not in self._render(0)

    def test_no_gpu_flag_by_default(self):
        assert "--gpus" not in self._render()

    def test_script_still_renders_the_docker_run(self):
        """string.Template raises KeyError on an unmapped placeholder, so a missing
        template_params entry would break script generation entirely."""
        script = self._render(1)
        assert "docker run --rm  --gpus all" in script
        assert "quay.io/example/tool:1.0" in script
        assert TEST_JOB_FILE in script


def _spec_runner(runner_params=None):
    """A runner able to build a batch job spec: no GCP client, no container finder."""
    runner = _make_runner(runner_params)
    runner.app = cast(Any, SimpleNamespace(config=SimpleNamespace(server_name="handler0")))
    runner._get_container_image = lambda job_wrapper: "quay.io/example/tool:1.0"
    return runner


def _build_spec(destination_params, runner_params=None, resource_params=None):
    runner = _spec_runner(runner_params)
    job_wrapper = _fake_job_wrapper(destination_params=destination_params, resource_params=resource_params)
    params = runner._get_job_params(job_wrapper.job_destination)
    return runner._create_batch_job_spec(job_wrapper, _fake_ajs(job_wrapper), params)


# A GPU tool as TPV forwards it: every value arrives as an interpolated string.
GPU_DESTINATION_PARAMS = {"gpus": "1", "cores": "32", "mem": "116"}


class TestCreateBatchJobSpecGpu:
    """End to end through _create_batch_job_spec: a TPV GPU request has to reach both
    the machine type and the docker run inside the generated script."""

    def test_gpu_request_selects_g2_machine_type_and_gpu_flag(self):
        job = _build_spec(GPU_DESTINATION_PARAMS)

        instance = job.allocation_policy.instances[0]
        assert instance.policy.machine_type == "g2-standard-32"
        assert "--gpus all" in job.task_groups[0].task_spec.runnables[0].script.text

    def test_cpu_job_gets_neither(self):
        job = _build_spec({"cores": "2", "mem": "4"})

        instance = job.allocation_policy.instances[0]
        assert not instance.policy.machine_type.startswith("g2-")
        assert not instance.install_gpu_drivers
        assert "--gpus" not in job.task_groups[0].task_spec.runnables[0].script.text

    def test_fractional_gpu_request_selects_a_whole_gpu_shape(self):
        """gpus: 0.25 means a share of a GPU; GCP Batch can only attach a whole L4."""
        job = _build_spec({"gpus": "0.25", "cores": "4", "mem": "16"})

        assert job.allocation_policy.instances[0].policy.machine_type == "g2-standard-4"

    def test_unsupported_gpu_count_raises_naming_the_supported_set(self):
        """queue_job turns this into the job's failure message, so it has to be legible."""
        with pytest.raises(ValueError, match=r"3 L4 GPU\(s\) is not supported"):
            _build_spec({"gpus": "3", "cores": "4", "mem": "16"})

    def test_explicit_g2_machine_type_exposes_gpus_without_a_gpus_param(self):
        """A destination that pins machine_type: g2-standard-4 gets the L4 with the VM;
        the container must still be started with --gpus or the tool runs blind to it."""
        job = _build_spec({"machine_type": "g2-standard-4", "cores": "4", "mem": "16"})

        instance = job.allocation_policy.instances[0]
        assert instance.policy.machine_type == "g2-standard-4"
        assert instance.install_gpu_drivers is True
        assert "--gpus all" in job.task_groups[0].task_spec.runnables[0].script.text

    def test_explicit_g2_machine_type_is_honored_over_the_computed_shape(self):
        """gpus: 1 with cores/mem that would select g2-standard-4 still uses the pinned type."""
        job = _build_spec({**GPU_DESTINATION_PARAMS, "machine_type": "g2-standard-8", "cores": "4", "mem": "16"})

        instance = job.allocation_policy.instances[0]
        assert instance.policy.machine_type == "g2-standard-8"
        assert "--gpus all" in job.task_groups[0].task_spec.runnables[0].script.text

    def test_zero_resource_param_overrides_the_destination_gpu(self):
        """A user explicitly requesting 0 GPUs on a GPU destination gets a CPU VM."""
        job = _build_spec({"gpus": "1", "cores": "4", "mem": "16"}, resource_params={"gpus": "0"})

        instance = job.allocation_policy.instances[0]
        assert not instance.policy.machine_type.startswith("g2-")
        assert not instance.install_gpu_drivers
        assert "--gpus" not in job.task_groups[0].task_spec.runnables[0].script.text


class TestCreateBatchJobSpecGpuType:
    """gpu_type decides which GPU a job that requested one gets."""

    REQUEST = {"gpus": "1", "cores": "4", "mem": "15"}

    @staticmethod
    def _instance(job):
        return job.allocation_policy.instances[0]

    @staticmethod
    def _script(job):
        return job.task_groups[0].task_spec.runnables[0].script.text

    @pytest.mark.parametrize(
        "gpu_type,machine_type,accelerators",
        [
            ("t4", "n1-standard-4", [("nvidia-tesla-t4", 1)]),
            ("l4", "g2-standard-4", []),
            ("a100", "a2-highgpu-1g", []),
        ],
    )
    def test_runner_gpu_type_selects_the_vm(self, gpu_type, machine_type, accelerators):
        """Only T4s are attached to the VM; the others come with the machine type."""
        job = _build_spec(self.REQUEST, runner_params={"gpu_type": gpu_type})

        instance = self._instance(job)
        assert instance.policy.machine_type == machine_type
        assert [(a.type_, a.count) for a in instance.policy.accelerators] == accelerators
        assert instance.install_gpu_drivers is True
        assert "--gpus all" in self._script(job)

    def test_destination_overrides_the_runner(self):
        job = _build_spec({**self.REQUEST, "gpu_type": "A100"}, runner_params={"gpu_type": "t4"})
        assert self._instance(job).policy.machine_type == "a2-highgpu-1g"

    def test_blank_destination_value_falls_back_to_the_runner(self):
        job = _build_spec({**self.REQUEST, "gpu_type": ""}, runner_params={"gpu_type": "t4"})
        assert self._instance(job).policy.machine_type == "n1-standard-4"

    def test_invalid_destination_value_raises(self):
        with pytest.raises(ValueError, match="Invalid GPU type 'h100'"):
            _build_spec({**self.REQUEST, "gpu_type": "h100"})

    def test_gpu_type_does_not_give_cpu_jobs_a_gpu(self):
        job = _build_spec({"cores": "2", "mem": "4", "gpu_type": "t4"})

        assert self._instance(job).policy.machine_type.startswith("n2-")
        assert not self._instance(job).policy.accelerators
        assert "--gpus" not in self._script(job)

    def test_reduced_cores_reach_the_batch_request_and_galaxy_slots(self):
        """A tool sized for g2-standard-32 runs on the 12 vCPUs that come with one A100."""
        job = _build_spec({"gpus": "1", "cores": "32", "mem": "80", "gpu_type": "a100"})

        assert self._instance(job).policy.machine_type == "a2-highgpu-1g"
        assert job.task_groups[0].task_spec.compute_resource.cpu_milli == 12000
        assert "export GALAXY_SLOTS=12\n" in self._script(job)

    def test_pinned_a2_machine_type_wins_over_gpu_type(self):
        job = _build_spec({"machine_type": "a2-highgpu-2g", "cores": "4", "mem": "16", "gpu_type": "t4"})

        assert self._instance(job).policy.machine_type == "a2-highgpu-2g"
        assert not self._instance(job).policy.accelerators
        assert "--gpus all" in self._script(job)

    def test_pinned_n1_machine_type_gets_the_t4(self):
        job = _build_spec({**self.REQUEST, "gpus": "2", "machine_type": "n1-custom-8-16384", "gpu_type": "t4"})

        policy = self._instance(job).policy
        assert policy.machine_type == "n1-custom-8-16384"
        assert [(a.type_, a.count) for a in policy.accelerators] == [("nvidia-tesla-t4", 2)]

    def test_pinned_n1_machine_type_still_checks_the_gpu_count(self):
        with pytest.raises(ValueError, match=r"3 T4 GPU\(s\) is not supported"):
            _build_spec({**self.REQUEST, "gpus": "3", "machine_type": "n1-standard-8", "gpu_type": "t4"})

    @pytest.mark.parametrize(
        "gpu_type,machine_type,gpus",
        [
            ("a100", "a2-highgpu-1g", "2"),
            ("l4", "g2-standard-4", "2"),
            # N1 machines with more than 48 vCPUs need 4 T4s.
            ("t4", "n1-standard-64", "1"),
        ],
    )
    def test_pinned_machine_type_rejects_a_gpu_count_it_cannot_have(self, gpu_type, machine_type, gpus):
        with pytest.raises(ValueError, match=f"{machine_type} cannot provide {gpus} {gpu_type.upper()}"):
            _build_spec({**self.REQUEST, "gpus": gpus, "machine_type": machine_type, "gpu_type": gpu_type})

    def test_pinned_machine_type_can_have_more_gpus_than_requested(self):
        job = _build_spec({**self.REQUEST, "gpus": "1", "machine_type": "a2-highgpu-2g", "gpu_type": "a100"})
        assert self._instance(job).policy.machine_type == "a2-highgpu-2g"

    @pytest.mark.parametrize(
        "gpu_type,machine_type,mem,vcpus",
        [
            ("a100", "a2-highgpu-1g", "80", 12),
            ("l4", "g2-standard-8", "32", 8),
            ("t4", "n1-standard-4", "15", 4),
        ],
    )
    def test_pinned_machine_type_reduces_the_cores(self, gpu_type, machine_type, mem, vcpus):
        job = _build_spec({"gpus": "1", "cores": "32", "mem": mem, "machine_type": machine_type, "gpu_type": gpu_type})

        assert self._instance(job).policy.machine_type == machine_type
        assert job.task_groups[0].task_spec.compute_resource.cpu_milli == vcpus * 1000
        assert f"export GALAXY_SLOTS={vcpus}\n" in self._script(job)

    @pytest.mark.parametrize(
        "gpu_type,machine_type,mem",
        [("a100", "a2-highgpu-1g", "100"), ("l4", "g2-standard-8", "33"), ("t4", "n1-standard-4", "16")],
    )
    def test_pinned_machine_type_rejects_too_much_memory(self, gpu_type, machine_type, mem):
        with pytest.raises(ValueError, match=f"{machine_type} has .* less than the requested"):
            _build_spec({**self.REQUEST, "mem": mem, "machine_type": machine_type, "gpu_type": gpu_type})

    def test_unknown_pinned_machine_type_is_used_unchecked(self):
        job = _build_spec({"gpus": "1", "cores": "32", "mem": "200", "machine_type": "a2-ultragpu-1g"})

        assert self._instance(job).policy.machine_type == "a2-ultragpu-1g"
        assert job.task_groups[0].task_spec.compute_resource.cpu_milli == 32000


class TestProvisioningModel:
    """provisioning_model decides how Compute Engine provides the VM."""

    GPU_REQUEST = {"gpus": "1", "cores": "4", "mem": "15"}
    CPU_REQUEST = {"cores": "2", "mem": "4"}

    @staticmethod
    def _policy(job):
        return job.allocation_policy.instances[0].policy

    @pytest.mark.parametrize(
        "value,expected",
        [("spot", "spot"), ("FLEX_START", "flex_start"), (" flex-start ", "flex_start"), (None, "standard")],
    )
    def test_normalizes(self, value, expected):
        assert resolve_provisioning_model(value) == expected

    def test_invalid_runner_config_is_rejected(self):
        with pytest.raises(Exception, match="provisioning_model"):
            _make_runner({"provisioning_model": "reserved"})

    def test_invalid_destination_value_raises(self):
        with pytest.raises(ValueError, match="expected one of standard, spot, flex_start"):
            _build_spec({**self.GPU_REQUEST, "provisioning_model": "reserved"})

    def test_unset_leaves_the_request_unchanged(self):
        policy = self._policy(_build_spec(self.GPU_REQUEST))
        assert policy.provisioning_model == ProvisioningModel.PROVISIONING_MODEL_UNSPECIFIED
        assert policy.reservation == ""

    @pytest.mark.parametrize("gpu_type,machine_type", [("l4", "g2-standard-4"), ("t4", "n1-standard-4")])
    def test_flex_start_gpu_job(self, gpu_type, machine_type):
        job = _build_spec(self.GPU_REQUEST, {"gpu_type": gpu_type, "provisioning_model": "flex_start"})

        policy = self._policy(job)
        assert policy.machine_type == machine_type
        assert policy.provisioning_model == ProvisioningModel.FLEX_START
        assert policy.reservation == "NO_RESERVATION"

    def test_flex_start_applies_to_a_pinned_gpu_machine_type(self):
        job = _build_spec({**self.CPU_REQUEST, "machine_type": "g2-standard-4", "provisioning_model": "flex_start"})
        assert self._policy(job).provisioning_model == ProvisioningModel.FLEX_START

    def test_cpu_job_on_a_flex_start_runner_gets_a_standard_vm(self):
        policy = self._policy(_build_spec(self.CPU_REQUEST, {"provisioning_model": "flex_start"}))
        assert policy.provisioning_model == ProvisioningModel.PROVISIONING_MODEL_UNSPECIFIED
        assert policy.reservation == ""

    @pytest.mark.parametrize("request_params", [GPU_REQUEST, CPU_REQUEST])
    def test_spot_applies_to_every_job(self, request_params):
        policy = self._policy(_build_spec(request_params, {"provisioning_model": "spot"}))
        assert policy.provisioning_model == ProvisioningModel.SPOT
        assert policy.reservation == ""

    @pytest.mark.parametrize("value,expected", [("spot", ProvisioningModel.SPOT), ("", ProvisioningModel.FLEX_START)])
    def test_destination_overrides_the_runner_unless_blank(self, value, expected):
        job = _build_spec({**self.GPU_REQUEST, "provisioning_model": value}, {"provisioning_model": "flex_start"})
        assert self._policy(job).provisioning_model == expected

    def test_flex_start_rejects_jobs_over_seven_days(self):
        params = {**self.GPU_REQUEST, "provisioning_model": "flex_start"}
        _build_spec({**params, "max_run_duration": "7d"})
        with pytest.raises(ValueError, match="too long for provisioning_model flex_start"):
            _build_spec({**params, "max_run_duration": "8d"})

    def test_long_cpu_job_on_a_flex_start_runner_is_accepted(self):
        _build_spec({**self.CPU_REQUEST, "max_run_duration": "8d"}, {"provisioning_model": "flex_start"})

    def test_debug_request_file_records_the_model(self, tmp_path):
        runner = _spec_runner({"provisioning_model": "flex_start"})
        job_wrapper = _fake_job_wrapper(destination_params=self.GPU_REQUEST)
        job_wrapper.working_directory = str(tmp_path)
        job_wrapper.job_destination.tags = None
        ajs = _fake_ajs(job_wrapper)
        params = runner._get_job_params(job_wrapper.job_destination)
        request = batch_v1.CreateJobRequest(job=runner._create_batch_job_spec(job_wrapper, ajs, params))

        runner._write_debug_files(job_wrapper, ajs, params, request, "galaxy-job-1")

        data = json.loads((tmp_path / "gcp_batch_job_request.json").read_text())
        policy = data["job"]["allocation_policy"]["instances"][0]["policy"]
        assert policy["provisioning_model"] == "FLEX_START"
        assert policy["reservation"] == "NO_RESERVATION"


class TestInstallGpuDrivers:
    """A custom VM image can have the L4 drivers baked in, in which case Batch must be
    told to skip the boot-time driver install."""

    def test_defaults_to_installing_drivers(self):
        job = _build_spec(GPU_DESTINATION_PARAMS)
        assert job.allocation_policy.instances[0].install_gpu_drivers is True

    @pytest.mark.parametrize("value", [False, "false", "False", "no", "0"])
    def test_destination_can_disable_the_driver_install(self, value):
        """Destination params bypass the runner param spec mapping and arrive as strings,
        so bool() would read "false" as True and install the drivers anyway."""
        job = _build_spec({**GPU_DESTINATION_PARAMS, "install_gpu_drivers": value})
        assert job.allocation_policy.instances[0].install_gpu_drivers is False

    @pytest.mark.parametrize("value", [True, "true", "True", "yes", "1"])
    def test_destination_can_enable_the_driver_install(self, value):
        job = _build_spec({**GPU_DESTINATION_PARAMS, "install_gpu_drivers": value})
        assert job.allocation_policy.instances[0].install_gpu_drivers is True

    @pytest.mark.parametrize("value,expected", [("false", False), ("true", True)])
    def test_runner_config_can_disable_the_driver_install(self, value, expected):
        """Runner config values go through the param spec map, which must also parse
        the string rather than applying bool()."""
        job = _build_spec(GPU_DESTINATION_PARAMS, runner_params={"install_gpu_drivers": value})
        assert job.allocation_policy.instances[0].install_gpu_drivers is expected


BATCH_JOB_NAME = "galaxy-gpu-7"
RUNNER_LOCATION = {"project_id": "runner-project", "region": "us-east4"}

# (destination params, where the job must be looked up)
JOB_LOCATIONS = [
    ({}, f"projects/runner-project/locations/us-east4/jobs/{BATCH_JOB_NAME}"),
    ({"region": "europe-west4"}, f"projects/runner-project/locations/europe-west4/jobs/{BATCH_JOB_NAME}"),
    (
        {"project_id": "gpu-project", "region": "europe-west4"},
        f"projects/gpu-project/locations/europe-west4/jobs/{BATCH_JOB_NAME}",
    ),
]


class _RecordingBatchClient:
    """Records the job names the runner looks up or deletes. Every job it returns is
    still running."""

    def __init__(self):
        self.looked_up = []
        self.deleted = []

    def get_job(self, name):
        self.looked_up.append(name)
        return SimpleNamespace(status=SimpleNamespace(state=batch_v1.JobStatus.State.STATE_UNSPECIFIED))

    def delete_job(self, name):
        self.deleted.append(name)


def _lookup_runner(**runner_params):
    runner = _make_runner({**RUNNER_LOCATION, **runner_params})
    runner.batch_client = _RecordingBatchClient()
    return runner


def _stop_job_wrapper(destination_params):
    job = SimpleNamespace(
        id=7,
        get_job_runner_external_id=lambda: BATCH_JOB_NAME,
        destination_params=destination_params,
    )
    return cast(Any, SimpleNamespace(get_job=lambda: job))


class TestBatchJobLocation:
    """A destination can submit to another project or region than the runner's, and the
    job must be watched and stopped where it was submitted."""

    @pytest.mark.parametrize(("destination_params", "job_path"), JOB_LOCATIONS)
    def test_check_watched_item(self, destination_params, job_path):
        runner = _lookup_runner()
        job_state = cast(
            Any,
            SimpleNamespace(job_id=BATCH_JOB_NAME, job_destination=SimpleNamespace(params=destination_params)),
        )

        assert runner.check_watched_item(job_state) is job_state
        assert runner.batch_client.looked_up == [job_path]

    @pytest.mark.parametrize(("destination_params", "job_path"), JOB_LOCATIONS)
    def test_stop_job(self, destination_params, job_path):
        runner = _lookup_runner()

        runner.stop_job(_stop_job_wrapper(destination_params))

        assert runner.batch_client.deleted == [job_path]

    def test_stop_job_without_destination_params(self):
        runner = _lookup_runner()

        runner.stop_job(_stop_job_wrapper(None))

        assert runner.batch_client.deleted == [JOB_LOCATIONS[0][1]]

    @pytest.mark.parametrize(("destination_params", "job_path"), JOB_LOCATIONS)
    def test_stop_job_checks_status_before_delete(self, destination_params, job_path):
        runner = _lookup_runner(delete_completed_jobs=False)

        runner.stop_job(_stop_job_wrapper(destination_params))

        assert runner.batch_client.looked_up == [job_path]
        assert runner.batch_client.deleted == [job_path]


class TestAdminPanelGpuType:
    """An Admin panel override ranks above the destination and the runner configuration."""

    @staticmethod
    def _runner(tmp_path, override, runner_params=None):
        store = AdminSettingsStore(cast(Any, SimpleNamespace(admin_settings_file=str(tmp_path / "admin_settings.yml"))))
        if override is not None:
            store.update("gcp_batch", {"gpu_type": override})
        runner = _make_runner(runner_params)
        runner._admin_settings = store
        return runner

    def test_runner_configuration_applies_without_override(self, tmp_path):
        runner = self._runner(tmp_path, None, {"gpu_type": "t4"})

        assert runner._get_job_params(SimpleNamespace(params={}))["gpu_type"] == "t4"

    def test_override_wins_over_runner_configuration(self, tmp_path):
        runner = self._runner(tmp_path, "a100", {"gpu_type": "t4"})

        assert runner._get_job_params(SimpleNamespace(params={}))["gpu_type"] == "a100"

    def test_override_wins_over_destination(self, tmp_path):
        runner = self._runner(tmp_path, "a100", {"gpu_type": "t4"})

        assert runner._get_job_params(SimpleNamespace(params={"gpu_type": "l4"}))["gpu_type"] == "a100"

    def test_destination_wins_over_runner_configuration_without_override(self, tmp_path):
        runner = self._runner(tmp_path, None, {"gpu_type": "t4"})

        assert runner._get_job_params(SimpleNamespace(params={"gpu_type": "l4"}))["gpu_type"] == "l4"

    def test_override_that_is_not_a_gpu_type_does_not_replace_the_destination(self, tmp_path):
        runner = self._runner(tmp_path, "k80")

        assert runner._get_job_params(SimpleNamespace(params={"gpu_type": "a100"}))["gpu_type"] == "a100"

    def test_override_does_not_replace_other_destination_params(self, tmp_path):
        runner = self._runner(tmp_path, "a100")

        params = runner._get_job_params(SimpleNamespace(params={"gpu_type": "l4", "gpus": 2, "region": "us-east1"}))

        assert (params["gpus"], params["region"]) == (2, "us-east1")

    def test_override_that_is_not_a_gpu_type_is_ignored(self, tmp_path):
        runner = self._runner(tmp_path, "k80", {"gpu_type": "t4"})

        assert runner._get_job_params(SimpleNamespace(params={}))["gpu_type"] == "t4"

    def test_settings_file_that_cannot_be_parsed_leaves_the_runner_configuration(self, tmp_path):
        runner = self._runner(tmp_path, None, {"gpu_type": "t4"})
        (tmp_path / "admin_settings.yml").write_text("gcp_batch: {gpu_type: 2026-02-30}\n")

        assert runner._get_job_params(SimpleNamespace(params={}))["gpu_type"] == "t4"

    def test_override_takes_effect_for_the_next_job_without_a_restart(self, tmp_path):
        runner = self._runner(tmp_path, None)
        assert runner._get_job_params(SimpleNamespace(params={}))["gpu_type"] == "l4"

        self._runner(tmp_path, "t4")

        assert runner._get_job_params(SimpleNamespace(params={}))["gpu_type"] == "t4"
