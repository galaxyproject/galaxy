from galaxy.jobs.job_destination import JobDestination

DEFAULT_INITIAL_ENVIRONMENT = "fail_first_try"


def initial_target_environment(resource_params):
    return resource_params.get("initial_target_environment", None) or DEFAULT_INITIAL_ENVIRONMENT


def generated_fail_twice(resource_params) -> JobDestination:
    """Build an environment that is missing from the job config, like a TPV destination, and is retried once."""
    return JobDestination(
        id="generated_fail_twice",
        runner="failure_runner",
        resubmit=[
            # The second attempt only has the resubmit rules stored with the job.
            dict(condition="attempt < 2"),
            dict(
                condition="any_failure",
                environment="retry_test_generic",
            ),
        ],
    )


def dynamic_resubmit_once(resource_params) -> JobDestination:
    """Build environment that always fails first time and always re-routes to passing environment."""
    return JobDestination(
        # Always fail on the first attempt.
        runner="failure_runner",
        # Resubmit to a valid environment.
        resubmit=[
            dict(
                condition="any_failure",
                environment="local",
            )
        ],
    )


def fail_first_destination_key() -> JobDestination:
    """Fail once, then resubmit to a target named with ``destination``, the key TPV uses."""
    return JobDestination(
        id="generated_destination_key",
        runner="failure_runner",
        resubmit=[
            dict(
                condition="attempt < 2",
                destination="retry_destination_key",
            )
        ],
    )
