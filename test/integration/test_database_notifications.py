"""PostgreSQL notifications start the job handler and workflow scheduler before their next poll."""

import os
import time

from galaxy.tool_util.unittest_utils import functional_test_tool_directory
from galaxy.util import galaxy_directory
from galaxy_test.base.populators import (
    DatasetPopulator,
    WorkflowPopulator,
)
from galaxy_test.driver import integration_util

# Without notifications the second step of a chain waits for the next poll.
MONITOR_SLEEP = 30
CHAIN = 2

TOOL_CONF = f"""<toolbox tool_path="{functional_test_tool_directory()}">
  <tool file="upload.xml"/>
  <tool file="{os.path.join(galaxy_directory(), 'tools', 'filters', 'catWrapper.xml')}"/>
  <tool file="expression_null_handling_integer.xml"/>
</toolbox>
"""


def _data_chain(length: int) -> str:
    steps = []
    previous = "input1"
    for i in range(length):
        steps.append(f"  cat_{i}:\n    tool_id: cat1\n    in:\n      input1: {previous}\n")
        previous = f"cat_{i}/out_file1"
    return "class: GalaxyWorkflow\ninputs:\n  input1:\n    type: data\nsteps:\n" + "".join(steps)


def _parameter_chain(length: int) -> str:
    steps = []
    previous = "start"
    for i in range(length):
        steps.append(
            f"  expr_{i}:\n    tool_id: expression_null_handling_integer\n    in:\n      int_input: {previous}\n"
        )
        previous = f"expr_{i}/int_out"
    return "class: GalaxyWorkflow\ninputs:\n  start:\n    type: int\nsteps:\n" + "".join(steps)


@integration_util.skip_unless_postgres()
class TestDatabaseNotificationsWakeMonitors(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        tool_conf = os.path.join(config["data_dir"], "database_notifications_tool_conf.xml")
        with open(tool_conf, "w") as fh:
            fh.write(TOOL_CONF)
        config["tool_config_file"] = tool_conf
        config["job_handler_monitor_sleep"] = MONITOR_SLEEP
        config["workflow_monitor_sleep"] = MONITOR_SLEEP

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def test_data_chain(self):
        # The handler dispatches each job when the job before it updates its output.
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="1\n", wait=True)
            self._assert_runs_before_next_poll(
                _data_chain(CHAIN), history_id, {"input1": {"src": "hda", "id": hda["id"]}}
            )

    def test_parameter_chain(self):
        # The scheduler creates each job when the job before it ends, and the handler dispatches it once created.
        with self.dataset_populator.test_history() as history_id:
            self._assert_runs_before_next_poll(_parameter_chain(CHAIN), history_id, {"start": 1})

    def _assert_runs_before_next_poll(self, workflow_yaml, history_id, inputs):
        workflow_id = self.workflow_populator.upload_yaml_workflow(workflow_yaml)
        start = time.monotonic()
        response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs=inputs, inputs_by="name"
        )
        assert response.status_code == 200, response.text
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, response.json()["id"])
        assert time.monotonic() - start < MONITOR_SLEEP
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
