"""Integration tests for the job resubmission."""

import os
from decimal import Decimal

import yaml

from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util
from .resubmission_rules.rules import UNMAPPABLE_RESUBMISSION_MESSAGE

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
JOB_RESUBMISSION_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "resubmission_job_conf.yml")
JOB_RESUBMISSION_DEFAULT_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "resubmission_default_job_conf.yml")
JOB_RESUBMISSION_DYNAMIC_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "resubmission_dynamic_job_conf.xml")
JOB_RESUBMISSION_DYNAMIC_MULTIPLE_JOB_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "resubmission_dynamic_multiple_job_conf.yml"
)
JOB_RESUBMISSION_SMALL_MEMORY_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "resubmission_small_memory_job_conf.xml")
JOB_RESUBMISSION_SMALL_MEMORY_RESUBMISSION_TO_LARGE_JOB_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "resubmission_small_memory_resubmission_to_large_job_conf.xml"
)
JOB_RESUBMISSION_TOOL_DETECTED_ALWAYS_ERROR_JOB_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "resubmission_tool_detected_always_error_job_conf.xml"
)
JOB_RESUBMISSION_TOOL_DETECTED_RESUBMIT_JOB_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "resubmission_tool_detected_resubmit_job_conf.xml"
)
JOB_RESUBMISSION_JOB_RESOURCES_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "resubmission_job_resource_parameters_conf.xml"
)
JOB_RESUBMISSION_PULSAR_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "resubmission_pulsar_job_conf.xml")
JOB_RESUBMISSION_EMBEDDED_PULSAR_JOB_CONFIG_FILE = os.path.join(
    SCRIPT_DIRECTORY, "resubmission_embedded_pulsar_job_conf.yml"
)
JOB_RESUBMISSION_UNMAPPABLE_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "resubmission_unmappable_job_conf.yml")


class _BaseResubmissionIntegrationTestCase(integration_util.IntegrationTestCase):
    framework_tool_and_types = True
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def _job_metrics(self, history_id):
        jobs = self.dataset_populator.history_jobs(history_id=history_id)
        assert len(jobs) == 1
        job_metrics = self.dataset_populator._get(f"/api/jobs/{jobs[0]['id']}/metrics").json()
        assert job_metrics
        return job_metrics

    def _assert_resubmission_count(self, history_id, expected_count):
        job_metrics = self._job_metrics(history_id)
        resubmission_metric = next(metric for metric in job_metrics if metric["name"] == "resubmission_count")
        assert resubmission_metric["plugin"] == "core"
        assert resubmission_metric["title"] == "Resubmission Count"
        assert resubmission_metric["value"] == str(expected_count)
        # raw_value is the metric's numeric column rendered as a string, so its shape follows
        # the database: PostgreSQL yields "1.0000000" for a count of one. Compare numerically.
        assert Decimal(resubmission_metric["raw_value"]) == expected_count

    def _assert_job_passes(self, tool_id="exit_code_oom", resource_parameters=None, history_id=None):
        resource_parameters = resource_parameters or {}
        self._run_tool_test(tool_id, resource_parameters=resource_parameters, test_history=history_id)

    def _assert_job_fails(self, tool_id="exit_code_oom", resource_parameters=None, history_id=None):
        resource_parameters = resource_parameters or {}
        exception_thrown = False
        try:
            self._run_tool_test(tool_id, resource_parameters=resource_parameters, test_history=history_id)
        except Exception:
            exception_thrown = True

        assert exception_thrown


class TestJobResubmissionIntegration(_BaseResubmissionIntegrationTestCase):
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_JOB_CONFIG_FILE
        config["job_resource_params_file"] = JOB_RESUBMISSION_JOB_RESOURCES_CONFIG_FILE
        config["job_runner_monitor_sleep"] = 1
        config["job_handler_monitor_sleep"] = 1
        # Deliberately just the default: resubmission_count rides along with core.
        config["job_metrics"] = [{"type": "core"}]
        # Can't set job_metrics_config_file to None as default location will be used otherwise
        config["job_metrics_config_file"] = "xxx.xml"

    def _assert_resubmission_metric_not_displayed(self, history_id):
        """A count of zero is recorded, but the formatter keeps it out of what the API returns."""
        job_metrics = self._job_metrics(history_id)
        assert not [metric for metric in job_metrics if metric["name"] == "resubmission_count"]

    def test_retry_tools_have_resource_params(self):
        tool_show = self._get("tools/simple_constructs", data=dict(io_details=True)).json()
        tool_inputs = tool_show["inputs"]
        input_names = (x["name"] for x in tool_inputs)
        assert "__job_resource" in input_names

    def test_job_resources(self):
        """Test initial environment dynamic rule used by remaining re-submission test case works."""
        self._assert_job_passes(
            resource_parameters={"test_name": "test_job_resources", "initial_target_environment": "local"}
        )

    def test_failure_runner(self):
        """Test FailsJobRunner used by remaining re-submission test cases."""
        self._assert_job_fails(
            resource_parameters={
                "test_name": "test_failure_runner",
                "initial_target_environment": "fails_without_resubmission",
            }
        )

    def test_failure_runner_job_metrics_collected(self):
        with self.dataset_populator.test_history() as history_id:
            self._assert_job_fails(
                resource_parameters={
                    "test_name": "test_failure_runner",
                    "initial_target_environment": "fails_without_resubmission",
                },
                history_id=history_id,
            )
            self._assert_resubmission_metric_not_displayed(history_id)

    def test_walltime_resubmission(self):
        with self.dataset_populator.test_history() as history_id:
            self._assert_job_passes(
                resource_parameters={"test_name": "test_walltime_resubmission", "failure_state": "walltime_reached"},
                history_id=history_id,
            )
            self._assert_resubmission_count(history_id, 1)
            output = self.dataset_populator.get_history_dataset_details(history_id)
            # The tool's stdout follows the resubmission message.
            assert output["misc_info"] == (
                "This job was resubmitted to the queue because it reached the walltime on its compute resource.\n20"
            )

    def test_memory_resubmission(self):
        self._assert_job_passes(
            resource_parameters={"test_name": "test_memory_resubmission", "failure_state": "memory_limit_reached"}
        )

    def test_unknown_error(self):
        self._assert_job_passes(
            resource_parameters={"test_name": "test_unknown_error", "failure_state": "unknown_error"}
        )

    def test_condition_expressions(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_condition_expressions_0",
                "initial_target_environment": "fail_first_if_memory_or_walltime",
                "failure_state": "memory_limit_reached",
            }
        )
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_condition_expressions_1",
                "initial_target_environment": "fail_first_if_memory_or_walltime",
                "failure_state": "walltime_reached",
            }
        )
        self._assert_job_fails(
            resource_parameters={
                "test_name": "test_condition_expressions_2",
                "initial_target_environment": "fail_first_if_memory_or_walltime",
                "failure_state": "unknown_error",
            }
        )

    def test_condition_any_failure(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_condition_any_failure",
                "initial_target_environment": "fail_first_any_failure",
                "failure_state": "unknown_error",
            }
        )

    def test_node_failure_and_preemption_resubmission(self):
        for failure_state in ("node_failure", "preempted"):
            self._assert_job_passes(
                resource_parameters={
                    "test_name": f"test_{failure_state}_resubmission",
                    "initial_target_environment": "fail_first_node_failure_or_preempted",
                    "failure_state": failure_state,
                }
            )

    def test_cancelled_is_never_resubmitted(self):
        self._assert_job_fails(
            resource_parameters={
                "test_name": "test_cancelled_is_never_resubmitted",
                "initial_target_environment": "fail_first_any_failure",
                "failure_state": "cancelled",
            }
        )

    def test_unknown_error_does_not_match_classified_reasons(self):
        self._assert_job_fails(
            resource_parameters={
                "test_name": "test_unknown_error_does_not_match_node_failure",
                "initial_target_environment": "fail_first_unknown_error_only",
                "failure_state": "node_failure",
            }
        )
        # A reason Galaxy has no definition for, e.g. from a newer Pulsar, still counts as unknown.
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_unknown_error_matches_undefined_reason",
                "initial_target_environment": "fail_first_unknown_error_only",
                "failure_state": "from_the_future",
            }
        )

    def test_undefined_reason_matched_by_runner_state(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_undefined_reason_matched_by_runner_state",
                "initial_target_environment": "fail_first_runner_state_by_name",
                "failure_state": "from_the_future",
            }
        )

    def test_resubmit_target_named_destination(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_resubmit_target_named_destination",
                "initial_target_environment": "fail_first_destination_key",
                "failure_state": "unknown_error",
            }
        )

    def test_condition_attempt(self):
        self._assert_job_fails(
            resource_parameters={
                "test_name": "test_condition_attempt",
                "initial_target_environment": "fail_two_attempts",
                "failure_state": "unknown_error",
            }
        )
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_condition_attempt",
                "initial_target_environment": "fail_two_attempts",
                "failure_state": "walltime_reached",
            }
        )

    def test_multiple_resubmissions_are_counted_after_working_directory_reset(self):
        with self.dataset_populator.test_history() as history_id:
            self._assert_job_fails(
                resource_parameters={
                    "test_name": "test_condition_attempt",
                    "initial_target_environment": "fail_two_attempts",
                    "failure_state": "unknown_error",
                },
                history_id=history_id,
            )
            self._assert_resubmission_count(history_id, 2)

    def test_generated_environment_keeps_resubmit_rules(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_generated_environment_keeps_resubmit_rules",
                "initial_target_environment": "generate_fail_twice",
                "failure_state": "memory_limit_reached",
            }
        )

    def test_condition_seconds_running(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_condition_seconds_running",
                "initial_target_environment": "resubmit_if_short",
                "failure_state": "walltime_reached",
                "run_for": "1",
            }
        )
        self._assert_job_fails(
            resource_parameters={
                "test_name": "test_condition_seconds_running",
                "initial_target_environment": "resubmit_if_short",
                "failure_state": "walltime_reached",
                "run_for": "15",
            }
        )

    def test_resubmission_after_delay(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_resubmission_after_delay",
                "initial_target_environment": "resubmit_after_delay",
                "failure_state": "unknown_error",
            }
        )

    def test_resubmission_after_delay_expression(self):
        self._assert_job_passes(
            resource_parameters={
                "test_name": "test_resubmission_after_delay_expression",
                "initial_target_environment": "resubmit_after_two_delays",
                "failure_state": "unknown_error",
            }
        )


class TestJobResubmissionDefaultIntegration(_BaseResubmissionIntegrationTestCase):
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["default_job_resubmission_condition"] = "attempt < 2"
        config["job_config_file"] = JOB_RESUBMISSION_DEFAULT_JOB_CONFIG_FILE
        config["job_resource_params_file"] = JOB_RESUBMISSION_JOB_RESOURCES_CONFIG_FILE

    def test_default_resubmission(self):
        self._assert_job_passes(resource_parameters={"test_name": "test_default_resubmission"})


class TestJobResubmissionDynamicIntegration(_BaseResubmissionIntegrationTestCase):
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_DYNAMIC_JOB_CONFIG_FILE

    def test_dynamic_resubmission(self):
        self._assert_job_passes()


class TestJobResubmissionDynamicMultipleIntegration(_BaseResubmissionIntegrationTestCase):
    """Verify resubmission through chained dynamic destinations more than once.

    Three dynamic destinations form a chain: initial -> secondary -> tertiary.
    Each link uses ``failure_runner`` and resubmits to the next link via its
    ``resubmit.environment``; the last link routes to ``local`` (which passes).

    Each rule also reads ``job.destination_params["chain_attempt"]`` set by
    the prior link and asserts on its value, so the test simultaneously
    verifies that:

    1. Every resubmit re-walks the chain from the persisted dynamic intent
       rather than reusing the cached resolved destination of the previous
       attempt (chain re-walk).
    2. Prior attempt's ``destination_params`` survive the resubmit handler
       and are visible to the rule on the next pickup (params carry-forward).

    A regression in either property surfaces as a ``JobMappingException``
    raised inside the rule rather than a silently-wrong destination, so the
    job fails the test instead of passing with the wrong behaviour.
    """

    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_DYNAMIC_MULTIPLE_JOB_CONFIG_FILE

    def test_chained_dynamic_resubmission_with_params_carry_forward(self):
        self._assert_job_passes()


# Verify the test tool fails if only a small amount of memory is allocated.
class TestJobResubmissionSmallMemoryIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_SMALL_MEMORY_JOB_CONFIG_FILE

    def test_dynamic_resubmission(self):
        self._assert_job_fails()


# Verify the test tool will resubmit on failure tested above and will then pass with
# proper resubmission condition.
class TestJobResubmissionSmallMemoryResubmitsToLargeIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_SMALL_MEMORY_RESUBMISSION_TO_LARGE_JOB_CONFIG_FILE

    def test_dynamic_resubmission(self):
        self._assert_job_passes()


# Verify the test tool fails with an exit code issue.
class TestJobResubmissionToolDetectedErrorIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_TOOL_DETECTED_ALWAYS_ERROR_JOB_CONFIG_FILE

    def test_dynamic_resubmission(self):
        # the tool test assumes that the test fails (expect_failure="true")
        # _assert_job_passes checks if this test is successful, i.e. the tool is failing
        # which it should if it is not resubmitted
        self._assert_job_passes(tool_id="exit_code_from_env")


# Verify the test tool will resubmit on failure tested above and will then pass in
# an environment without a tool indicated error.
class TestJobResubmissionToolDetectedErrorResubmitsIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_TOOL_DETECTED_RESUBMIT_JOB_CONFIG_FILE

    def test_dynamic_resubmission(self):
        # the tool test assumes that the test fails (expect_failure="true")
        # _assert_job_fails checks if this test fails, i.e. the tool is running
        # successfully after the resubmit
        self._assert_job_fails("exit_code_from_env")


# Verify that a failure to connect to pulsar can trigger a resubmit
class TestJobResubmissionPulsarIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_PULSAR_JOB_CONFIG_FILE

    def test_resubmit_on_invalid_pulsar_url(self):
        self._assert_job_passes()


# Verify a tool error detected on a job run by Pulsar can resubmit it to the same Pulsar.
class TestJobResubmissionEmbeddedPulsarToolDetectedErrorIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_EMBEDDED_PULSAR_JOB_CONFIG_FILE
        config["job_metrics"] = [{"type": "core"}]
        config["job_metrics_config_file"] = "xxx.xml"

    def test_resubmit_on_tool_detected_error(self):
        with self.dataset_populator.test_history() as history_id:
            run = self.dataset_populator.run_tool("exit_code_from_env", {"input": 5}, history_id)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            job = self.dataset_populator.get_job_details(run["jobs"][0]["id"]).json()
            assert job["state"] == "ok"
            assert job["exit_code"] == 0
            self._assert_resubmission_count(history_id, 1)

    def test_resubmit_on_oom_exit_code(self):
        with self.dataset_populator.test_history() as history_id:
            self._assert_job_passes("exit_code_oom", history_id=history_id)
            self._assert_resubmission_count(history_id, 1)


class TestJobResubmissionEmbeddedPulsarUnmatchedToolErrorIntegration(_BaseResubmissionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        with open(JOB_RESUBMISSION_EMBEDDED_PULSAR_JOB_CONFIG_FILE) as fh:
            job_config = yaml.safe_load(fh)
        job_config["execution"]["default"] = "pulsar_unmatched_tool_error"
        config["job_config"] = job_config

    def test_tool_error_without_matching_resubmit_condition_fails(self):
        with self.dataset_populator.test_history() as history_id:
            run = self.dataset_populator.run_tool("exit_code_from_env", {"input": 5}, history_id)
            self.dataset_populator.wait_for_history(history_id, assert_ok=False)
            job = self.dataset_populator.get_job_details(run["jobs"][0]["id"], full=True).json()
            assert job["state"] == "error"
            assert job["exit_code"] == 4
            assert [message["exit_code"] for message in job["job_messages"]] == [4]


class TestJobResubmissionUnmappableIntegration(_BaseResubmissionIntegrationTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config_file"] = JOB_RESUBMISSION_UNMAPPABLE_JOB_CONFIG_FILE

    def test_unmappable_resubmission_fails_without_stopping_dispatch(self):
        with self.dataset_populator.test_history() as history_id:
            run = self.dataset_populator.run_tool("exit_code_oom", {"input": 5}, history_id)
            # Wait on the output: job waits stop at the non-terminal "resubmitted" state.
            output_id = run["outputs"][0]["id"]
            self.dataset_populator.wait_for_dataset(history_id, output_id)
            output = self.dataset_populator.get_history_dataset_details(
                history_id, dataset_id=output_id, assert_ok=False
            )
            assert output["state"] == "error"
            assert output["misc_info"] == UNMAPPABLE_RESUBMISSION_MESSAGE
            job = self.dataset_populator.get_job_details(run["jobs"][0]["id"]).json()
            assert job["state"] == "error"
            run = self.dataset_populator.run_tool("create_2", {}, history_id)
            self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)
