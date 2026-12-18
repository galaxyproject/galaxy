"""Entry point run on the compute host to stage and clean up protected job inputs.

``galaxy-protected-stage stage-in <plan>`` runs before the tool, outside of any tool
container, and moves the plan out of the tool's reach once the inputs are decrypted.
``cleanup-inputs`` runs right after the tool, and ``cleanup`` once the outputs have been
collected, both with the moved plan.
"""

import argparse
import logging
import os
import sys

from galaxy.job_execution.protection import (
    plan_job_directory,
    ProtectionError,
    ProtectionPlan,
    read_plan,
    user_message,
    user_traceback,
)
from galaxy.job_execution.protection.crypt4gh import Crypt4GHJobRuntime

log = logging.getLogger(__name__)

COMMANDS = ("stage-in", "cleanup-inputs", "cleanup")
# Read by Galaxy when the tool of a protected job never ran. Kept in outputs_populated, the only
# directory Pulsar with remote extended metadata stages back.
PROTECTION_SETUP_FAILURE_FILE = os.path.join("metadata", "outputs_populated", "protection_setup_failed")
# Read by Galaxy when finishing a protected job.
CLEANUP_FAILURE_FILE = os.path.join("metadata", "outputs_populated", "protection_cleanup_failed")


def _report(job_directory: str, relative_path: str, message: str) -> None:
    path = os.path.join(job_directory, relative_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(f"{message}\n")


def run(command: str, plan_path: str) -> int:
    # Failures are reported even when the plan can't be read.
    job_directory = plan_job_directory(plan_path)
    plan: ProtectionPlan | None = None
    try:
        plan = ProtectionPlan.read(plan_path) if command == "stage-in" else read_plan(plan_path)
        job_directory = plan.job_directory
        runtime = Crypt4GHJobRuntime(plan)
        if command == "stage-in":
            runtime.stage_inputs(plan_path)
        elif command == "cleanup-inputs":
            runtime.cleanup_inputs()
        else:
            runtime.cleanup()
    except Exception as e:
        message = user_message(e)
        if command == "stage-in":
            message = f"Could not decrypt the protected inputs of this job: {message}"
            _report(job_directory, PROTECTION_SETUP_FAILURE_FILE, message)
        else:
            message = f"Could not remove the decrypted data of this job: {message}"
            _report(job_directory, CLEANUP_FAILURE_FILE, message)
        print(message, file=sys.stderr)
        if not isinstance(e, ProtectionError):
            # Only unexpected errors, i.e. bugs, need their traceback.
            print(user_traceback(e, bool(plan and plan.recryptor.verbose_errors)), file=sys.stderr, end="")
        return 1
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("plan_path")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    sys.exit(run(args.command, args.plan_path))


if __name__ == "__main__":
    main()
