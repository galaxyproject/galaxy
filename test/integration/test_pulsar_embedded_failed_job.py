"""Integration tests for jobs of an embedded Pulsar that fail in or under its batch system."""

import os
import shutil
import stat
import tempfile

from galaxy.jobs.runners.pulsar import MISSING_EXIT_CODE_REMOTE_ERROR
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
EMBEDDED_PULSAR_FAILED_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "embedded_pulsar_failed_job_conf.yml")
EMBEDDED_PULSAR_FAILED_JOB_RESUBMIT_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "embedded_pulsar_failed_job_resubmit_conf.yml"
)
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


class EmbeddedPulsarFakeSlurmTestCase(integration_util.IntegrationTestCase):
    framework_tool_and_types = True
    job_config_file: str
    dataset_populator: DatasetPopulator
    fake_slurm_directory: str
    original_path: str

    def setUp(self) -> None:
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def setUpClass(cls):
        cls.fake_slurm_directory = tempfile.mkdtemp()
        for name, contents in (("sbatch", FAKE_SBATCH), ("squeue", FAKE_SQUEUE), ("scancel", FAKE_SCANCEL)):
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
