"""Integration tests for jobs of an embedded Pulsar that fail in or under its batch system."""

import os
import shutil
import stat
import tempfile

from sqlalchemy import create_engine

from galaxy.jobs.runners import INTERACTIVE_TOOL_WALLTIME_MESSAGE
from galaxy.jobs.runners.pulsar import MISSING_EXIT_CODE_REMOTE_ERROR
from galaxy.jobs.runners.runner_state_definitions import RUNNER_STATE_DEFINITIONS
from galaxy.jobs.runners.util import runner_states
from galaxy.managers.interactivetool import gxitproxy
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
EMBEDDED_PULSAR_FAILED_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "embedded_pulsar_failed_job_conf.yml")
EMBEDDED_PULSAR_FAILED_JOB_RESUBMIT_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "embedded_pulsar_failed_job_resubmit_conf.yml"
)
FAKE_SLURM_CLI_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "fake_slurm_cli_job_conf.yml")
OOM_KILL_MESSAGE = "slurmstepd: error: Detected 1 oom-kill event(s)"

# Runs the batch script in the background and, like Slurm's cgroup OOM killer, reports a job that
# exited non-zero as failed (state F) with a slurmstepd line in the job's stderr.
# A job whose script left no return code leaves the queue as completed, as Slurm reports a
# script whose last step succeeded.
FAKE_SBATCH = f"""#!/bin/sh
script="$1"
out=$(sed -n 's/^#SBATCH -o //p' "$script")
err=$(sed -n 's/^#SBATCH -e //p' "$script")
state="$(dirname "$0")/jobs/$$"
mkdir -p "$state"
(
    sh "$script" > "$out" 2> "$err"
    return_code=$(cat "$(dirname "$script")/return_code" 2> /dev/null || echo 0)
    if [ "$return_code" != 0 ]; then
        echo "{OOM_KILL_MESSAGE} in StepId=$$.batch." >> "$err"
    fi
    echo "$return_code" > "$state/return_code.tmp"
    mv "$state/return_code.tmp" "$state/return_code"
) < /dev/null > /dev/null 2>&1 &
echo "Submitted batch job $$"
"""
FAKE_SQUEUE = """#!/bin/sh
for job_id; do :; done
state="$(dirname "$0")/jobs/$job_id"
echo "JOBID ST"
if [ ! -f "$state/return_code" ]; then
    echo "$job_id R"
elif [ "$(cat "$state/return_code")" != 0 ]; then
    echo "$job_id F"
else
    echo "$job_id CD"
fi
"""
FAKE_SCANCEL = "#!/bin/sh\n"

FAKE_WALLTIME_SECONDS = 10
WALLTIME_KILL_MESSAGE = "DUE TO TIME LIMIT"
# Like Slurm at a job's time limit, kills the batch script's whole process group once it ran for
# FAKE_WALLTIME_SECONDS, writes slurmstepd's line to the job's stderr, and reports the job as
# timed out (state TO, JobState=TIMEOUT in scontrol).
FAKE_WALLTIME_SBATCH = f"""#!/bin/sh
script="$1"
out=$(sed -n 's/^#SBATCH -o //p' "$script")
err=$(sed -n 's/^#SBATCH -e //p' "$script")
state="$(dirname "$0")/jobs/$$"
mkdir -p "$state"
(
    # In its own process group, so the walltime kill reaches everything the script started.
    setsid sh -c 'sh "$1"; touch "$2"' sh "$script" "$state/exited" > "$out" 2> "$err" < /dev/null &
    job=$!
    seconds=0
    while [ ! -f "$state/exited" ] && [ $seconds -lt {FAKE_WALLTIME_SECONDS} ]; do
        sleep 1
        seconds=$((seconds + 1))
    done
    if [ ! -f "$state/exited" ]; then
        kill -KILL -$job
        echo "slurmstepd: error: *** JOB $$ ON localhost CANCELLED AT $(date +%FT%T) {WALLTIME_KILL_MESSAGE} ***" >> "$err"
        echo TO > "$state/state.tmp"
    else
        echo CD > "$state/state.tmp"
    fi
    mv "$state/state.tmp" "$state/state"
) < /dev/null > /dev/null 2>&1 &
echo "Submitted batch job $$"
"""
# Galaxy's CLI runner asks for all jobs, Pulsar for one with -j.
FAKE_WALLTIME_SQUEUE = """#!/bin/sh
for job_id; do :; done
jobs="$(dirname "$0")/jobs"
[ -d "$jobs/$job_id" ] || job_id=$(ls "$jobs")
echo "JOBID ST"
for id in $job_id; do
    if [ -f "$jobs/$id/state" ]; then
        echo "$id $(cat "$jobs/$id/state")"
    else
        echo "$id R"
    fi
done
"""
# Pulsar asks scontrol why a job failed.
FAKE_WALLTIME_SCONTROL = """#!/bin/sh
for job_id; do :; done
if [ "$(cat "$(dirname "$0")/jobs/$job_id/state")" = TO ]; then
    echo "JobId=$job_id JobState=TIMEOUT"
fi
"""


class EmbeddedPulsarFakeSlurmTestCase(integration_util.IntegrationTestCase):
    framework_tool_and_types = True
    job_config_file: str
    fake_slurm_commands = {"sbatch": FAKE_SBATCH, "squeue": FAKE_SQUEUE, "scancel": FAKE_SCANCEL}
    dataset_populator: DatasetPopulator
    fake_slurm_directory: str
    original_path: str

    def setUp(self) -> None:
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def setUpClass(cls):
        cls.fake_slurm_directory = tempfile.mkdtemp()
        for name, contents in cls.fake_slurm_commands.items():
            path = os.path.join(cls.fake_slurm_directory, name)
            with open(path, "w") as script:
                script.write(contents)
            os.chmod(path, stat.S_IRWXU)
        # Embedded Pulsar runs the batch commands in this process' environment.
        cls.original_path = os.environ["PATH"]
        os.environ["PATH"] = f"{cls.fake_slurm_directory}{os.pathsep}{cls.original_path}"
        try:
            super().setUpClass()
        except BaseException:
            cls._remove_fake_slurm()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()
        finally:
            cls._remove_fake_slurm()

    @classmethod
    def _remove_fake_slurm(cls):
        os.environ["PATH"] = cls.original_path
        shutil.rmtree(cls.fake_slurm_directory, ignore_errors=True)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = cls.job_config_file
        config["job_metrics"] = [{"type": "core"}]


class TestEmbeddedPulsarFailedJobIntegration(EmbeddedPulsarFakeSlurmTestCase):
    job_config_file = EMBEDDED_PULSAR_FAILED_JOB_CONFIG_FILE

    def test_failed_job_keeps_streams_and_metrics(self):
        with self.dataset_populator.test_history() as history_id:
            result = self.dataset_populator.run_tool("job_properties", {"thebool": False}, history_id)
            job_id = result["jobs"][0]["id"]
            self.dataset_populator.wait_for_job(job_id, assert_ok=False)
            job = self.dataset_populator.get_job_details(job_id, full=True).json()
            assert job["state"] == "error"
            assert job["exit_code"] == 2
            assert "The bool is not true" in job["tool_stdout"]
            assert "The bool is very not true" in job["tool_stderr"]
            assert OOM_KILL_MESSAGE in job["job_stderr"]
            metrics = self._get(f"jobs/{job_id}/metrics", admin=True).json()
            assert "runtime_seconds" in {metric["name"] for metric in metrics}

    def test_job_without_exit_code_is_failed(self):
        with self.dataset_populator.test_history() as history_id:
            result = self.dataset_populator.run_tool("kill_job_script", {"input": 5}, history_id)
            job_id = result["jobs"][0]["id"]
            self.dataset_populator.wait_for_job(job_id, assert_ok=False)
            job = self.dataset_populator.get_job_details(job_id, full=True).json()
            assert job["state"] == "error"
            assert job["exit_code"] is None
            assert "Killing the job script" in job["tool_stderr"]
            output = self.dataset_populator.get_history_dataset_details(history_id, assert_ok=False)
            assert MISSING_EXIT_CODE_REMOTE_ERROR in output["misc_info"]


class TestEmbeddedPulsarFailedJobResubmitIntegration(EmbeddedPulsarFakeSlurmTestCase):
    job_config_file = EMBEDDED_PULSAR_FAILED_JOB_RESUBMIT_CONFIG_FILE

    def test_job_without_exit_code_is_resubmitted_on_unknown_error(self):
        with self.dataset_populator.test_history() as history_id:
            result = self.dataset_populator.run_tool("kill_job_script", {"input": 5}, history_id)
            job_id = result["jobs"][0]["id"]
            # Wait on the output: job waits stop at the non-terminal "resubmitted" state.
            self.dataset_populator.wait_for_dataset(history_id, result["outputs"][0]["id"])
            destination = self._get(f"jobs/{job_id}/destination_params", admin=True).json()
            assert destination["Runner"] == "local"


class EmbeddedPulsarFakeSlurmWalltimeTestCase(EmbeddedPulsarFakeSlurmTestCase):
    fake_slurm_commands = {
        "sbatch": FAKE_WALLTIME_SBATCH,
        "squeue": FAKE_WALLTIME_SQUEUE,
        "scontrol": FAKE_WALLTIME_SCONTROL,
        "scancel": FAKE_SCANCEL,
    }

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        interactivetools_map = os.path.join(cls._test_driver.mkdtemp(), "interactivetools_map.sqlite")
        # A proxy map that a session registered with has this table, but these sessions never start a server.
        gxitproxy.create(create_engine(f"sqlite:///{interactivetools_map}"))
        config["interactivetools_enable"] = True
        config["interactivetools_map"] = interactivetools_map

    def _run_interactive_tool_to_walltime(self, history_id: str) -> str:
        result = self.dataset_populator.run_tool("interactivetool_output_and_sleep", {"sleep_time": 600}, history_id)
        job_id = result["jobs"][0]["id"]
        self.dataset_populator.wait_for_job(job_id, assert_ok=True)
        return job_id


class TestEmbeddedPulsarWalltimeIntegration(EmbeddedPulsarFakeSlurmWalltimeTestCase):
    job_config_file = EMBEDDED_PULSAR_FAILED_JOB_CONFIG_FILE

    def test_interactive_tool_at_walltime_is_stopped(self):
        with self.dataset_populator.test_history() as history_id:
            job_id = self._run_interactive_tool_to_walltime(history_id)
            job = self.dataset_populator.get_job_details(job_id, full=True).json()
            assert WALLTIME_KILL_MESSAGE in job["job_stderr"]
            # The killed job script never recorded the tool's exit code, as when a user stops a session.
            assert job["exit_code"] == 0
            # What the session wrote before it was ended is kept, with its metadata set by Galaxy.
            output = self.dataset_populator.get_history_dataset_details(history_id)
            assert output["state"] == "ok"
            assert output["misc_info"] == INTERACTIVE_TOOL_WALLTIME_MESSAGE
            assert output["metadata_data_lines"] == 1
            content = self.dataset_populator.get_history_dataset_content(history_id, dataset_id=output["id"])
            assert content == "session notes\n"

    def test_other_job_at_walltime_is_failed(self):
        with self.dataset_populator.test_history() as history_id:
            input_dataset = self.dataset_populator.new_dataset(history_id, content="1 2 3", wait=True)
            inputs = {"input1": {"src": "hda", "id": input_dataset["id"]}, "sleep_time": 600}
            result = self.dataset_populator.run_tool("cat_data_and_sleep", inputs, history_id)
            job_id = result["jobs"][0]["id"]
            self.dataset_populator.wait_for_job(job_id, assert_ok=False)
            job = self.dataset_populator.get_job_details(job_id, full=True).json()
            assert job["state"] == "error"
            assert WALLTIME_KILL_MESSAGE in job["job_stderr"]
            output = self.dataset_populator.get_history_dataset_details(
                history_id, dataset_id=result["outputs"][0]["id"], assert_ok=False
            )
            assert RUNNER_STATE_DEFINITIONS[runner_states.WALLTIME_REACHED].fail_message in output["misc_info"]


class TestEmbeddedPulsarWalltimeResubmitIntegration(EmbeddedPulsarFakeSlurmWalltimeTestCase):
    # Resubmits jobs that reach their walltime to the local runner.
    job_config_file = EMBEDDED_PULSAR_FAILED_JOB_RESUBMIT_CONFIG_FILE

    def test_interactive_tool_at_walltime_is_not_resubmitted(self):
        with self.dataset_populator.test_history() as history_id:
            job_id = self._run_interactive_tool_to_walltime(history_id)
            destination = self._get(f"jobs/{job_id}/destination_params", admin=True).json()
            assert destination["Runner"] != "local"


class TestFakeSlurmCliWalltimeIntegration(EmbeddedPulsarFakeSlurmWalltimeTestCase):
    # Galaxy's own CLI runner with the same Slurm plugin, without Pulsar.
    job_config_file = FAKE_SLURM_CLI_JOB_CONFIG_FILE

    def test_interactive_tool_at_walltime_is_stopped(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_interactive_tool_to_walltime(history_id)
            output = self.dataset_populator.get_history_dataset_details(history_id)
            assert output["misc_info"].startswith(INTERACTIVE_TOOL_WALLTIME_MESSAGE)
