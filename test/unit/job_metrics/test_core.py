import subprocess
from decimal import Decimal

import pytest

from galaxy.job_metrics.instrumenters.core import (
    CorePlugin,
    GALAXY_MEMORY_MB_KEY,
    GALAXY_REQUESTED_GPUS_KEY,
    GALAXY_SLOTS_KEY,
)
from galaxy.util import listify


def test_core_instrumentation(tmpdir):
    core_plugin = CorePlugin()
    env = {"GALAXY_SLOTS": "4", "GALAXY_MEMORY_MB": "1024"}
    _run_plugin(core_plugin, tmpdir, env)
    properties = core_plugin.job_properties(1, tmpdir)
    assert properties[GALAXY_SLOTS_KEY] == 4
    assert properties[GALAXY_MEMORY_MB_KEY] == 1024


@pytest.mark.parametrize(
    "env_value, recorded", [("0.25", 0.25), ("1", 1.0), ("0", 0.0)], ids=["fraction", "whole", "zero"]
)
def test_requested_gpus_recorded(tmpdir, env_value, recorded):
    core_plugin = CorePlugin()
    _run_plugin(core_plugin, tmpdir, {"GALAXY_REQUESTED_GPUS": env_value})
    properties = core_plugin.job_properties(1, tmpdir)
    assert properties[GALAXY_REQUESTED_GPUS_KEY] == recorded


@pytest.mark.parametrize("env_value", [None, "", "  ", "lots", "-1", "inf", "-inf", "nan"])
def test_requested_gpus_unknown_when_unset_or_invalid(tmpdir, env_value):
    core_plugin = CorePlugin()
    env = {} if env_value is None else {"GALAXY_REQUESTED_GPUS": env_value}
    _run_plugin(core_plugin, tmpdir, env)
    properties = core_plugin.job_properties(1, tmpdir)
    assert GALAXY_REQUESTED_GPUS_KEY not in properties


def test_requested_gpus_unknown_when_job_script_did_not_record_it(tmpdir):
    # A Pulsar with an older galaxy-job-metrics instruments the script without this metric.
    properties = CorePlugin().job_properties(1, tmpdir)
    assert GALAXY_REQUESTED_GPUS_KEY not in properties


@pytest.mark.parametrize("stored, shown", [(Decimal("0.2500000"), "0.25"), (Decimal("2.0000000"), "2")])
def test_requested_gpus_displayed_without_truncation(stored, shown):
    formatter = CorePlugin().formatter
    assert formatter is not None
    formatted = formatter.format(GALAXY_REQUESTED_GPUS_KEY, stored)
    assert formatted is not None
    assert formatted.title == "GPUs Requested"
    assert formatted.value == shown


def test_zero_requested_gpus_recorded_but_not_displayed():
    formatter = CorePlugin().formatter
    assert formatter is not None
    assert formatter.format(GALAXY_REQUESTED_GPUS_KEY, Decimal("0.0000000")) is None


def _run_plugin(plugin, work_dir, env=None):
    setup_commands = plugin.pre_execute_instrument(work_dir)
    teardown_commands = plugin.post_execute_instrument(work_dir)
    if setup_commands is not None:
        _run(setup_commands, work_dir, env)
    if teardown_commands is not None:
        _run(teardown_commands, work_dir, env)


def _run(commands, work_dir, env):
    command_str = "\n".join(listify(commands))
    return subprocess.run(command_str, shell=True, cwd=work_dir, env=env)
