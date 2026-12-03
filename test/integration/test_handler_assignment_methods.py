"""Integration tests for configurable job handler assignment methods."""

import os
from unittest import mock

from sqlalchemy import select

from galaxy.exceptions import ToolExecutionError
from galaxy.model import Job
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
)
from galaxy_test.driver import integration_util

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
HANDLER_TEMPLATE_JOB_CONFIG_FILE = os.path.join(SCRIPT_DIRECTORY, "handler_template_job_conf.xml")


class WritesConfig:
    def _with_handlers_config(self, assign_with=None, default=None, handlers=None):
        handlers = handlers or []
        template = {
            "assign_with": f' assign_with="{assign_with}"' if assign_with is not None else "",
            "default": f' default="{default}"' if default is not None else "",
            "handlers": "\n".join(
                '<handler id="{id}"{tags}/>'.format(
                    id=x["id"], tags=' tags="{}"'.format(x["tags"]) if "tags" in x else ""
                )
                for x in handlers
            ),
        }
        self.__write_config_from(HANDLER_TEMPLATE_JOB_CONFIG_FILE, template=template)

    def __write_config_from(self, path, template=None):
        template = template or {}
        self.__write_config(open(path).read().format(**template))

    def __write_config(self, contents):
        with open(self._app.config.job_config_file, "w") as f:
            f.write(contents)


class BaseHandlerAssignmentMethodIntegrationTestCase(integration_util.IntegrationTestCase, WritesConfig):
    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls.jobs_directory = cls._test_driver.mkdtemp()
        config["jobs_directory"] = cls.jobs_directory
        config["job_config_file"] = os.path.join(cls.jobs_directory, "job_conf.xml")
        # Disable tool dependency resolution.
        config["tool_dependency_dir"] = "none"

    def _assert_failed_enqueue_leaves_no_job_without_handler(self):
        dataset_populator = DatasetPopulator(self.galaxy_interactor)
        history_id = dataset_populator.new_history()
        hdca = DatasetCollectionPopulator(self.galaxy_interactor).create_list_in_history(
            history_id, contents=["a", "b", "c"], wait=True
        )
        inputs = {"input1": {"batch": True, "values": [{"src": "hdca", "id": hdca.json()["outputs"][0]["id"]}]}}
        job_manager = self._app.job_manager
        enqueue = job_manager.enqueue
        enqueued = []

        def fail_second_job(job, tool=None, flush=True):
            enqueued.append(job)
            if len(enqueued) == 2:
                raise ToolExecutionError("Job handler assignment failed.", job=job)
            return enqueue(job, tool=tool, flush=flush)

        with mock.patch.object(job_manager, "enqueue", side_effect=fail_second_job):
            response = dataset_populator.run_tool_raw("cat1", inputs, history_id)
        assert response.status_code != 200
        assert len(enqueued) == 2
        session = self._app.model.session
        session.expire_all()
        jobs = session.scalars(
            select(Job).where(Job.history_id == self._decode_id(history_id), Job.tool_id == "cat1")
        ).all()
        assert [job for job in jobs if job.state == Job.states.NEW and job.handler is None] == []


class TestDBPreassignHandlerAssignmentMethodIntegration(BaseHandlerAssignmentMethodIntegrationTestCase):
    def setUp(self):
        self._with_handlers_config(assign_with="db-preassign", handlers=[{"id": "main"}])
        super().setUp()

    def test_handler_assignment(self):
        tool_id = "config_vars"
        self._run_tool_test(tool_id)

    def test_failed_enqueue_leaves_no_job_without_handler(self):
        self._assert_failed_enqueue_leaves_no_job_without_handler()


class TestDBTransactionIsolationHandlerAssignmentMethodIntegration(BaseHandlerAssignmentMethodIntegrationTestCase):
    def setUp(self):
        self._with_handlers_config(assign_with="db-transaction-isolation", handlers=[{"id": "main"}])
        super().setUp()

    def test_handler_assignment(self):
        self._skip_unless_postgres()
        tool_id = "config_vars"
        self._run_tool_test(tool_id)


class TestDBSkipLockedHandlerAssignmentMethodIntegration(BaseHandlerAssignmentMethodIntegrationTestCase):
    def setUp(self):
        self._with_handlers_config(assign_with="db-skip-locked", handlers=[{"id": "main"}])
        super().setUp()

    def test_handler_assignment(self):
        self._skip_unless_postgres()
        tool_id = "config_vars"
        self._run_tool_test(tool_id)

    def test_failed_enqueue_leaves_no_job_without_handler(self):
        self._skip_unless_postgres()
        self._assert_failed_enqueue_leaves_no_job_without_handler()
