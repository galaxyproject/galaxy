import base64
import hashlib
import io
import json
import os
import shutil
import time
from datetime import (
    date,
    timedelta,
)
from json import dumps
from tempfile import mkdtemp
from typing import (
    Any,
    cast,
)
from urllib.parse import urljoin
from uuid import uuid4

import pytest
import yaml
from requests import (
    delete,
    get,
    post,
    Response,
)

from galaxy.exceptions import error_codes
from galaxy.tool_util_models import UserToolSource
from galaxy.util import UNKNOWN
from galaxy.util.unittest_utils import (
    skip_if_dockstore_down,
    skip_if_github_down,
    skip_if_workflowhub_down,
)
from galaxy.util.unittest_utils.test_http_server import ResponseGate
from galaxy_test.base import rules_test_data
from galaxy_test.base.api_asserts import assert_error_message_contains
from galaxy_test.base.api_mixins import (
    ChangeDatatypeTests,
    RunsWorkflowFixtures,
)
from galaxy_test.base.decorators import (
    requires_admin,
    requires_new_library,
)
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    LibraryPopulator,
    RunJobsSummary,
    skip_without_tool,
    TOOL_WITH_ELEMENT_IDENTIFIER,
    TOOL_WITH_SHELL_COMMAND,
    wait_on,
    workflow_str,
    WorkflowPopulator,
)
from galaxy_test.base.workflow_fixtures import (
    DEFAULT_FILE_DATASET_INPUT_LOCATION,
    NESTED_WORKFLOW_WITH_CONDITIONAL_SUBWORKFLOW_AND_DISCONNECTED_MAP_OVER_SOURCE,
    parameter_input_workflow,
    WORKFLOW_FLAT_CROSS_PRODUCT,
    WORKFLOW_INPUTS_AS_OUTPUTS,
    WORKFLOW_KEEP_SUCCESSFUL_DATASETS,
    WORKFLOW_KEEP_SUCCESSFUL_DATASETS_TEST_DATA,
    WORKFLOW_LIST_PAIRED_INPUT_TO_TYPE_SOURCE,
    WORKFLOW_LIST_PAIRED_MAPPED_OVER_PAIRED,
    WORKFLOW_NESTED_REPLACEMENT_PARAMETER,
    WORKFLOW_NESTED_RUNTIME_PARAMETER,
    WORKFLOW_NESTED_SIMPLE,
    WORKFLOW_ONE_STEP_DEFAULT,
    WORKFLOW_OPTIONAL_FALSE_INPUT_COLLECTION,
    WORKFLOW_OPTIONAL_FALSE_INPUT_DATA,
    WORKFLOW_OPTIONAL_INPUT_DELAYED_SCHEDULING,
    WORKFLOW_OPTIONAL_TRUE_INPUT_COLLECTION,
    WORKFLOW_OPTIONAL_TRUE_INPUT_DATA,
    WORKFLOW_PARAMETER_INPUT_INTEGER_DEFAULT,
    WORKFLOW_PARAMETER_INPUT_INTEGER_OPTIONAL,
    WORKFLOW_PARAMETER_INPUT_INTEGER_REQUIRED,
    WORKFLOW_RENAME_ON_INPUT,
    WORKFLOW_RUNTIME_PARAMETER_AFTER_PAUSE,
    WORKFLOW_SIMPLE,
    WORKFLOW_SIMPLE_CAT_TWICE,
    WORKFLOW_WITH_CUSTOM_REPORT_1,
    WORKFLOW_WITH_CUSTOM_REPORT_1_TEST_DATA,
    WORKFLOW_WITH_DEFAULT_FILE_DATASET_INPUT,
    WORKFLOW_WITH_DYNAMIC_OUTPUT_COLLECTION,
    WORKFLOW_WITH_IMAGES_IN_REPORT,
    WORKFLOW_WITH_OLD_TOOL_VERSION,
    WORKFLOW_WITH_OUTPUT_ACTIONS,
    WORKFLOW_WITH_OUTPUT_COLLECTION,
    WORKFLOW_WITH_OUTPUT_COLLECTION_MAPPING,
    WORKFLOW_WITH_RULES_1,
    WORKFLOW_WITH_STEP_DEFAULT_FILE_DATASET_INPUT,
)
from ._framework import ApiTestCase
from .sharable import SharingApiTests


def _default_file_location(test_http_server) -> str:
    return test_http_server.get_url(remote_url=DEFAULT_FILE_DATASET_INPUT_LOCATION, file_path="test-data/1.bed")


REPLACEMENT_SUBWORKFLOW = """
class: GalaxyWorkflow
inputs:
  inner_input: data
outputs:
  workflow_output:
    outputSource: random_lines/out_file1
steps:
  random_lines:
    tool_id: random_lines1
    state:
      num_lines: 3
      input:
        $link: inner_input
      seed_source:
        seed_source_selector: set_seed
        seed: asdf
"""

NESTED_WORKFLOW_AUTO_LABELS_MODERN_SYNTAX = """
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: second_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: outer_input
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        - id: inner_input
      outputs:
        - outputSource: 1/out_file1
      steps:
        random:
          tool_id: random_lines1
          state:
            num_lines: 1
            input:
              $link: inner_input
            seed_source:
              seed_source_selector: set_seed
              seed: asdf
    in:
      inner_input: first_cat/out_file1
  second_cat:
    tool_id: cat1
    in:
      input1: nested_workflow/1:out_file1
      queries_0|input2: nested_workflow/1:out_file1
"""

WORKFLOW_NEGATED_REGEX_TEXT_INPUT = """
class: GalaxyWorkflow
inputs:
  name:
    type: text
    validators:
      - type: regex
        expression: cow
        negate: true
        message: no cows
steps: []
"""

WORKFLOW_MIN_ONLY_INT_INPUT = """
class: GalaxyWorkflow
inputs:
  num:
    type: int
    min: 1
steps: []
"""

WORKFLOW_OUTPUT_FILTER_SELECT_SINGLE_VALUE = """
class: GalaxyWorkflow
steps:
  - tool_id: output_filter_select
    state:
      sel_mult: AA
      sel: CC
"""

# no steps, so an invocation of it is scheduled and completed straight away
WORKFLOW_OPTIONAL_INPUT_NO_STEPS = """
class: GalaxyWorkflow
inputs:
  input:
    type: data
    optional: true
steps: []
"""


IS_BASED_ON = [
    {
        "class": "SoftwareSourceCode",
        "name": "nf-core/demo",
        "url": "https://github.com/nf-core/demo",
        "version": "1.0.2",
        "identifier": "https://doi.org/10.5281/zenodo.12192442",
        "license": "MIT",
        "creator": [
            {"class": "Person", "name": "Christopher Hakkaart"},
            {"class": "Organization", "name": "nf-core", "url": "https://nf-co.re"},
        ],
    }
]


class BaseWorkflowsApiTestCase(ApiTestCase, RunsWorkflowFixtures):
    # TODO: Find a new file for this class.
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(self.galaxy_interactor)

    def _assert_user_has_workflow_with_name(self, name):
        names = self._workflow_names()
        assert name in names, f"No workflows with name {name} in users workflows <{names}>"

    def _workflow_names(self):
        index_response = self._get("workflows")
        self._assert_status_code_is(index_response, 200)
        names = [w["name"] for w in index_response.json()]
        return names

    def import_workflow(self, workflow, **kwds):
        upload_response = self.workflow_populator.import_workflow(workflow, **kwds)
        return upload_response

    def _upload_yaml_workflow(self, has_yaml, **kwds) -> str:
        return self.workflow_populator.upload_yaml_workflow(has_yaml, **kwds)

    def _setup_workflow_run(
        self,
        workflow: dict[str, Any] | None = None,
        inputs_by: str = "step_id",
        history_id: str | None = None,
        workflow_id: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        return self.workflow_populator.setup_workflow_run(workflow, inputs_by, history_id, workflow_id)

    def _ds_entry(self, history_content):
        return self.dataset_populator.ds_entry(history_content)

    def _invocation_details(self, workflow_id: str | None, invocation_id: str, **kwds):
        invocation_details_response = self._get(f"invocations/{invocation_id}", data=kwds)
        self._assert_status_code_is(invocation_details_response, 200)
        invocation_details = invocation_details_response.json()
        return invocation_details

    def _run_jobs(self, has_workflow, history_id: str, **kwds) -> dict[str, Any] | RunJobsSummary:
        return self.workflow_populator.run_workflow(has_workflow, history_id=history_id, **kwds)

    def _run_workflow(self, has_workflow, history_id: str, **kwds) -> RunJobsSummary:
        assert "expected_response" not in kwds
        run_summary = self.workflow_populator.run_workflow(has_workflow, history_id=history_id, **kwds)
        return cast(RunJobsSummary, run_summary)

    def _history_jobs(self, history_id):
        return self._get("jobs", {"history_id": history_id, "order_by": "create_time"}).json()

    def _assert_history_job_count(self, history_id, n):
        jobs = self._history_jobs(history_id)
        assert len(jobs) == n

    def _download_workflow(
        self, workflow_id, style=None, history_id=None, instance=None, preserve_external_subworkflow_links=None
    ):
        return self.workflow_populator.download_workflow(
            workflow_id,
            style=style,
            history_id=history_id,
            instance=instance,
            preserve_external_subworkflow_links=preserve_external_subworkflow_links,
        )

    def _yaml_workflow_run_form(self, workflow_yaml: str) -> dict[str, Any]:
        """Upload a format2 workflow and download its run form against a fresh history."""
        workflow_id = self.workflow_populator.upload_yaml_workflow(workflow_yaml)
        with self.dataset_populator.test_history() as history_id:
            return self._download_workflow(workflow_id, style="run", history_id=history_id)

    def _assert_is_runtime_input(self, tool_state_value):
        if not isinstance(tool_state_value, dict):
            tool_state_value = json.loads(tool_state_value)

        assert isinstance(tool_state_value, dict)
        assert "__class__" in tool_state_value
        assert tool_state_value["__class__"] == "RuntimeValue"

    def _show_workflow(self, workflow_id):
        show_response = self._get(f"workflows/{workflow_id}")
        self._assert_status_code_is(show_response, 200)
        return show_response.json()

    def _latest_instance_id(self, workflow_id: str, history_id: str | None = None) -> str:
        # Get latest version, to get latest instance id and confirm the name has changed
        latest_download = self._download_workflow(workflow_id, style="run", history_id=history_id)
        latest_instance_id = latest_download["workflow_id"]
        return latest_instance_id


class TestWorkflowSharingApi(ApiTestCase, SharingApiTests):
    api_name = "workflows"

    def create(self, name: str) -> str:
        """Creates a shareable resource with the given name and returns it's ID.

        :param name: The name of the shareable resource to create.
        :return: The ID of the resource.
        """
        workflow = self.workflow_populator.load_workflow(name=name)
        data = dict(
            workflow=dumps(workflow),
        )
        route = "workflows"
        upload_response = self._post(route, data=data)

        self._assert_status_code_is(upload_response, 200)
        return upload_response.json()["id"]

    def setUp(self):
        super().setUp()
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)

    def test_unshare_with_me_drops_recipient_bookmark(self):
        recipient_email, other_email = self._setup_recipients(2)
        workflow_id = self._share_bookmarked_workflow([recipient_email, other_email])
        with self._different_user(recipient_email):
            self._assert_status_code_is(self._unshare_with_me(workflow_id), 204)
        self._assert_bookmarks_after_reshare(workflow_id, dropped=recipient_email, kept=other_email)

    def test_owner_unshare_keeps_recipient_bookmark(self):
        recipient_email, other_email = self._setup_recipients(2)
        workflow_id = self._share_bookmarked_workflow([recipient_email, other_email])
        self._share_with(workflow_id, [other_email])
        self._share_with(workflow_id, [recipient_email, other_email])
        for email in (recipient_email, other_email):
            with self._different_user(email):
                assert workflow_id in self._bookmarked_workflow_ids()

    def _share_bookmarked_workflow(self, recipient_emails: list[str]) -> str:
        """Share a new workflow that the owner and every recipient have bookmarked."""
        workflow_id = self.create("workflow-to-bookmark-and-unshare")
        self._share_with(workflow_id, recipient_emails)
        self._bookmark(workflow_id)
        for email in recipient_emails:
            with self._different_user(email):
                self._bookmark(workflow_id)
        return workflow_id

    def _assert_bookmarks_after_reshare(self, workflow_id: str, dropped: str, kept: str):
        self._share_with(workflow_id, [dropped, kept])
        assert workflow_id in self._bookmarked_workflow_ids()
        with self._different_user(dropped):
            assert workflow_id not in self._bookmarked_workflow_ids()
        with self._different_user(kept):
            assert workflow_id in self._bookmarked_workflow_ids()

    def _bookmark(self, workflow_id: str):
        response = self._put(f"workflows/{workflow_id}", data={"show_in_tool_panel": True}, json=True)
        self._assert_status_code_is(response, 200)
        assert workflow_id in self._bookmarked_workflow_ids()

    def _bookmarked_workflow_ids(self) -> list[str]:
        return self.workflow_populator.index_ids(show_shared=True, search="is:bookmarked")


# Workflow API TODO:
# - Allow history_id as param to workflow run action. (hist_id)
# - Allow post to workflows/<workflow_id>/run in addition to posting to
#    /workflows with id in payload.
# - Much more testing obviously, always more testing.
class TestWorkflowsApi(BaseWorkflowsApiTestCase, ChangeDatatypeTests):
    dataset_populator: DatasetPopulator

    def test_show_valid(self):
        workflow_id = self.workflow_populator.simple_workflow("dummy")
        workflow_id = self.workflow_populator.simple_workflow("test_regular")
        show_response = self._get(f"workflows/{workflow_id}", {"style": "instance"})
        workflow = show_response.json()
        self._assert_looks_like_instance_workflow_representation(workflow)
        assert len(workflow["steps"]) == 3
        assert sorted(step["id"] for step in workflow["steps"].values()) == [0, 1, 2]

        show_response = self._get(f"workflows/{workflow_id}", {"legacy": True})
        workflow = show_response.json()
        self._assert_looks_like_instance_workflow_representation(workflow)
        assert len(workflow["steps"]) == 3
        # Can't reay say what the legacy IDs are but must be greater than 3 because dummy
        # workflow was created first in this instance.
        assert sorted(step["id"] for step in workflow["steps"].values()) != [0, 1, 2]

    def test_show_subworkflow(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        workflow = self._get(f"workflows/{workflow_id}", {"style": "instance"}).json()
        assert isinstance(workflow["id"], str)
        subworkflow_step = workflow["steps"]["2"]
        assert subworkflow_step["type"] == "subworkflow"
        assert isinstance(subworkflow_step["workflow_id"], str)
        self._get(f"workflows/{subworkflow_step['workflow_id']}", {"style": "instance"}).json()

    def test_subworkflow_versions(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        subworkflow_id = self._subworkflow_step_workflow_id(workflow_id)
        versions = self._subworkflow_versions(subworkflow_id)
        assert versions["workflow_id"] == subworkflow_id
        assert versions["current_version"] == 0
        assert [v["workflow_id"] for v in versions["versions"]] == [subworkflow_id]
        assert versions["trs_tool_id"] is None
        assert versions["trs_versions"] is None

        rename = [{"action_type": "update_step_label", "step": {"label": "random_lines"}, "label": "renamed"}]
        self.workflow_populator.refactor_workflow(versions["stored_workflow_id"], rename).raise_for_status()
        versions = self._subworkflow_versions(subworkflow_id)
        assert versions["current_version"] == 0
        assert [v["version"] for v in versions["versions"]] == [0, 1]

        upgrade = [{"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "version": 1}]
        self.workflow_populator.refactor_workflow(workflow_id, upgrade).raise_for_status()
        upgraded_id = self._subworkflow_step_workflow_id(workflow_id)
        assert upgraded_id == versions["versions"][1]["workflow_id"]
        assert self._subworkflow_versions(upgraded_id)["current_version"] == 1

        with self._different_user():
            self._assert_status_code_is(
                self._get(f"workflows/{subworkflow_id}/subworkflow_versions?instance=true"), 403
            )

    def test_replace_subworkflow_with_another_users_workflow(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        subworkflow_id = self._subworkflow_step_workflow_id(workflow_id)
        with self._different_user():
            published_id = self.workflow_populator.upload_yaml_workflow(REPLACEMENT_SUBWORKFLOW, publish=True)
            rename = [{"action_type": "update_step_label", "step": {"label": "random_lines"}, "label": "renamed"}]
            self.workflow_populator.refactor_workflow(published_id, rename).raise_for_status()
            private_id = self.workflow_populator.upload_yaml_workflow(REPLACEMENT_SUBWORKFLOW)

        replace = [
            {
                "action_type": "upgrade_subworkflow",
                "step": {"label": "nested_workflow"},
                "stored_workflow_id": published_id,
                "version": 0,
            }
        ]
        hidden_workflows = self._get("workflows", {"show_hidden": True}).json()
        dry_run = self.workflow_populator.refactor_workflow(workflow_id, replace, dry_run=True)
        self._assert_status_code_is(dry_run, 200)
        assert dry_run.json()["changed"]
        assert dry_run.json()["action_executions"][0]["messages"] == []
        assert self._subworkflow_step_workflow_id(workflow_id) == subworkflow_id
        assert self._get("workflows", {"show_hidden": True}).json() == hidden_workflows

        self.workflow_populator.refactor_workflow(workflow_id, replace).raise_for_status()
        copy_id = self._subworkflow_step_workflow_id(workflow_id)
        copy = self._get(f"workflows/{copy_id}", {"instance": True}).json()
        assert copy["owner"] == self._get("users/current").json()["username"]
        assert copy["hidden"]
        downloaded = self.workflow_populator.download_workflow(workflow_id)
        nested_step = next(step for step in downloaded["steps"].values() if step["label"] == "nested_workflow")
        assert nested_step["input_connections"]["inner_input"]
        nested_tool_step = nested_step["subworkflow"]["steps"]["1"]
        assert nested_tool_step["label"] == "random_lines"
        assert json.loads(nested_tool_step["tool_state"])["num_lines"] == "3"
        assert [v["workflow_id"] for v in self._subworkflow_versions(copy_id)["versions"]] == [copy_id]

        replace_private = [{**replace[0], "stored_workflow_id": private_id, "version": None}]
        for dry_run_flag in (True, False):
            response = self.workflow_populator.refactor_workflow(workflow_id, replace_private, dry_run=dry_run_flag)
            self._assert_status_code_is(response, 403)

    def test_replace_subworkflow_from_url(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)

        def base64_url(content: str) -> str:
            return "base64://" + base64.b64encode(content.encode()).decode()

        def replace(url: str, dry_run: bool = False) -> Response:
            action = {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "url": url}
            return self.workflow_populator.refactor_workflow(workflow_id, [action], dry_run=dry_run)

        def workflow_count() -> int:
            return len(self._get("workflows", {"show_hidden": True}).json())

        url = base64_url(REPLACEMENT_SUBWORKFLOW)
        count = workflow_count()
        dry_run = replace(url, dry_run=True)
        self._assert_status_code_is(dry_run, 200)
        assert dry_run.json()["changed"]
        assert workflow_count() == count
        replace(url).raise_for_status()
        assert workflow_count() == count + 1
        imported_id = self._subworkflow_step_workflow_id(workflow_id)
        imported = self._get(f"workflows/{imported_id}", {"instance": True}).json()
        assert imported["hidden"]
        assert imported["source_metadata"]["url"] == url

        downloaded = self.workflow_populator.download_workflow(workflow_id)
        nested_step = next(step for step in downloaded["steps"].values() if step["label"] == "nested_workflow")
        assert nested_step["input_connections"]["inner_input"]

        replace(url).raise_for_status()
        assert self._subworkflow_step_workflow_id(workflow_id) == imported_id
        assert workflow_count() == count + 1

        replace(base64_url(REPLACEMENT_SUBWORKFLOW.replace("num_lines: 3", "num_lines: 4"))).raise_for_status()
        assert self._subworkflow_step_workflow_id(workflow_id) != imported_id
        assert workflow_count() == count + 2

        not_a_workflow = replace(base64_url("<html><body>a page</body></html>"))
        self._assert_status_code_is(not_a_workflow, 400)
        assert "is not a Galaxy workflow" in not_a_workflow.json()["err_msg"]
        invalid_step = {"class": "GalaxyWorkflow", "inputs": {}, "steps": {"bad": {"run": {"class": "GalaxyTool"}}}}
        invalid_workflow = replace(base64_url(yaml.safe_dump(invalid_step)))
        self._assert_status_code_is(invalid_workflow, 400)
        assert "is not a valid Galaxy workflow" in invalid_workflow.json()["err_msg"]
        self._assert_status_code_is(replace("file:///etc/passwd"), 400)
        self._assert_status_code_is(replace("http://169.254.169.254/workflow.ga"), 403)
        self._assert_status_code_is(replace("http://169.254.169.254/ga4gh/trs/v2/tools/a/versions/b"), 403)
        assert workflow_count() == count + 2

    def test_replace_subworkflow_from_url_with_user_tool_saves_tool_only_with_refactor(self):
        replacement = {
            "class": "GalaxyWorkflow",
            "inputs": {"inner_input": {"type": "data"}},
            "outputs": {"workflow_output": {"outputSource": "user_tool/output"}},
            "steps": {"user_tool": {"run": TOOL_WITH_SHELL_COMMAND, "in": {"input": "inner_input"}}},
        }
        url = "base64://" + base64.b64encode(yaml.safe_dump(replacement).encode()).decode()
        replace = {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "url": url}
        missing_version = {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "version": 99}
        with self.dataset_populator.user_tool_execute_permissions():
            workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
            tools_before = len(self.dataset_populator.get_unprivileged_tools())

            dry_run = self.workflow_populator.refactor_workflow(workflow_id, [replace], dry_run=True)
            self._assert_status_code_is(dry_run, 200)
            assert len(self.dataset_populator.get_unprivileged_tools()) == tools_before

            failed = self.workflow_populator.refactor_workflow(workflow_id, [replace, missing_version])
            self._assert_status_code_is(failed, 400)
            assert len(self.dataset_populator.get_unprivileged_tools()) == tools_before

            self.workflow_populator.refactor_workflow(workflow_id, [replace]).raise_for_status()
            assert len(self.dataset_populator.get_unprivileged_tools()) == tools_before + 1

    def test_replace_subworkflow_targets(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            published_id = self.workflow_populator.upload_yaml_workflow(REPLACEMENT_SUBWORKFLOW, publish=True)
            shared_id = self.workflow_populator.upload_yaml_workflow(REPLACEMENT_SUBWORKFLOW)
            self.workflow_populator.share_with_user(shared_id, my_email)
            deleted_id = self.workflow_populator.upload_yaml_workflow(REPLACEMENT_SUBWORKFLOW, publish=True)
            self._delete(f"workflows/{deleted_id}").raise_for_status()
        published = next(w for w in self._get("workflows", {"show_published": True}).json() if w["id"] == published_id)

        def dry_run(target: dict[str, Any]) -> Response:
            action = {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, **target}
            return self.workflow_populator.refactor_workflow(workflow_id, [action], dry_run=True)

        self._assert_status_code_is(dry_run({"content_id": published["latest_workflow_id"]}), 200)
        self._assert_status_code_is(dry_run({"stored_workflow_id": shared_id}), 200)
        self._assert_status_code_is(dry_run({"stored_workflow_id": deleted_id}), 400)
        itself = dry_run({"stored_workflow_id": workflow_id})
        self._assert_status_code_is(itself, 400)
        assert "contains itself" in itself.json()["err_msg"]

    def _subworkflow_step_workflow_id(self, workflow_id: str) -> str:
        workflow = self._get(f"workflows/{workflow_id}", {"style": "instance"}).json()
        (subworkflow_step,) = (step for step in workflow["steps"].values() if step["type"] == "subworkflow")
        return subworkflow_step["workflow_id"]

    def _subworkflow_versions(self, workflow_id: str) -> dict[str, Any]:
        response = self._get(f"workflows/{workflow_id}/subworkflow_versions?instance=true")
        self._assert_status_code_is(response, 200)
        return response.json()

    def test_show_invalid_key_is_400(self):
        show_response = self._get(f"workflows/{self._random_key()}")
        self._assert_status_code_is(show_response, 400)

    def test_cannot_show_private_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_not_importable")
        with self._different_user():
            show_response = self._get(f"workflows/{workflow_id}")
            self._assert_status_code_is(show_response, 403)

            # Try as anonymous user
            workflows_url = self._api_url(f"workflows/{workflow_id}")
            assert get(workflows_url).status_code == 403

    def test_shared_user_can_show_workflow(self):
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            workflow_id = self.workflow_populator.simple_workflow("test_shared_show")
            self.workflow_populator.share_with_user(workflow_id, my_email)
        assert self._show_workflow(workflow_id)["name"] == "test_shared_show"

    def test_anon_can_show_importable_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_importable_show", importable=True)
        with self._different_user(anon=True):
            assert self._show_workflow(workflow_id)["name"] == "test_importable_show"

    def test_admin_can_show_private_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_admin_show")
        show_response = self._get(f"workflows/{workflow_id}", admin=True)
        self._assert_status_code_is(show_response, 200)
        assert show_response.json()["name"] == "test_admin_show"

    def test_cannot_show_workflow_with_unset_importable(self):
        workflow_id = self.workflow_populator.simple_workflow("test_unset_importable")
        self._assert_status_code_is_ok(
            self.workflow_populator.update_workflow_fields(workflow_id, {"importable": None})
        )
        with self._different_user():
            self._assert_status_code_is(self._get(f"workflows/{workflow_id}"), 403)

    def test_cannot_download_private_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_not_downloadable")
        with self._different_user():
            with pytest.raises(AssertionError) as excinfo:
                self._download_workflow(workflow_id)
            assert "403" in str(excinfo.value)
        workflows_url = self._api_url(f"workflows/{workflow_id}/download")
        assert get(workflows_url).status_code == 403

    def test_anon_can_download_importable_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_downloadable", importable=True)
        workflows_url = self._api_url(f"workflows/{workflow_id}/download")
        response = get(workflows_url)
        response.raise_for_status()
        assert response.json()["a_galaxy_workflow"] == "true"

    def test_anon_can_download_public_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_downloadable", publish=True)
        workflows_url = self._api_url(f"workflows/{workflow_id}/download")
        response = get(workflows_url)
        response.raise_for_status()
        assert response.json()["a_galaxy_workflow"] == "true"

    def test_anon_can_see_workflow_preview(self):
        workflow_id = self.workflow_populator.simple_workflow(name="test_preview", importable=True)
        workflows_url = self._api_url(f"workflows/{workflow_id}/download", params={"style": "preview"})
        response = get(workflows_url)
        response.raise_for_status()
        assert response.json()["name"] == "test_preview"
        tool_step = response.json()["steps"][2]
        assert tool_step["tool_id"] == "cat1"
        assert tool_step["inputs"][0] == {
            "label": "Concatenate Dataset",
            "type": "data",
            "value": "Output 'output' from Step 1.",
        }

    @skip_without_tool("export_remote")
    def test_download_workflow_with_missing_file_source(self):
        """Test that workflows referencing non-existent file sources can be downloaded.

        Regression test for https://github.com/galaxyproject/galaxy/issues/21732.
        When a file source referenced in a workflow is removed from the server configuration,
        users should still be able to download the workflow for viewing and editing.
        """
        # Create a workflow with export_remote tool referencing a non-existent file source
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  export:
    tool_id: export_remote
    in:
      export_type|infiles: input1
    state:
      export_type:
        export_type_selector: datasets_auto
      d_uri: "gxfiles://nonexistent_file_source/some/path"
""")

        # Download should succeed even though the file source doesn't exist
        downloaded = self._download_workflow(workflow_id)
        assert downloaded["a_galaxy_workflow"] == "true"
        # Verify the tool state with the non-existent file source is preserved
        export_step = None
        for step in downloaded["steps"].values():
            if step.get("tool_id") == "export_remote":
                export_step = step
                break
        assert export_step is not None, "export_remote step should be in downloaded workflow"
        tool_state = json.loads(export_step["tool_state"])
        assert "gxfiles://nonexistent_file_source" in tool_state.get("d_uri", "")

    def test_delete(self):
        workflow_id = self.workflow_populator.simple_workflow("test_delete")
        workflow_name = "test_delete"
        self._assert_user_has_workflow_with_name(workflow_name)
        workflow_url = self._api_url(f"workflows/{workflow_id}", use_key=True)
        delete_response = delete(workflow_url)
        self._assert_status_code_is_ok(delete_response)
        # Make sure workflow is no longer in index by default.
        assert workflow_name not in self._workflow_names()

    def test_other_cannot_delete(self):
        workflow_id = self.workflow_populator.simple_workflow("test_other_delete")
        with self._different_user():
            workflow_url = self._api_url(f"workflows/{workflow_id}", use_key=True)
            delete_response = delete(workflow_url)
            self._assert_status_code_is(delete_response, 403)

    def test_undelete(self):
        workflow_id = self.workflow_populator.simple_workflow("test_undelete")
        workflow_name = "test_undelete"
        self._assert_user_has_workflow_with_name(workflow_name)
        workflow_delete_url = self._api_url(f"workflows/{workflow_id}", use_key=True)
        delete(workflow_delete_url)
        workflow_undelete_url = self._api_url(f"workflows/{workflow_id}/undelete", use_key=True)
        undelete_response = post(workflow_undelete_url)
        self._assert_status_code_is_ok(undelete_response)
        assert workflow_name in self._workflow_names()

    def test_other_cannot_undelete(self):
        workflow_id = self.workflow_populator.simple_workflow("test_other_undelete")
        workflow_delete_url = self._api_url(f"workflows/{workflow_id}", use_key=True)
        delete(workflow_delete_url)
        with self._different_user():
            workflow_undelete_url = self._api_url(f"workflows/{workflow_id}/undelete", use_key=True)
            undelete_response = post(workflow_undelete_url)
            self._assert_status_code_is(undelete_response, 403)

    def test_update_show_in_tool_panel(self):
        workflow_id = self.workflow_populator.simple_workflow("test_update_show_in_tool_panel")
        self._assert_status_code_is_ok(self._update_workflow(workflow_id, {"show_in_tool_panel": True}))
        assert self._shows_in_tool_panel(workflow_id)
        self._assert_status_code_is_ok(self._update_workflow(workflow_id, {"show_in_tool_panel": False}))
        assert not self._shows_in_tool_panel(workflow_id)

    def test_shared_user_can_update_show_in_tool_panel(self):
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            workflow_id = self.workflow_populator.simple_workflow("test_shared_show_in_tool_panel")
            self.workflow_populator.share_with_user(workflow_id, my_email)
        for key in ("show_in_tool_panel", "menu_entry"):
            self._assert_status_code_is_ok(self._update_workflow(workflow_id, {key: True}))
            assert self._shows_in_tool_panel(workflow_id, show_shared=True)
            self._assert_status_code_is_ok(self._update_workflow(workflow_id, {key: False}))
            assert not self._shows_in_tool_panel(workflow_id, show_shared=True)

    def test_other_can_update_show_in_tool_panel_for_published(self):
        with self._different_user():
            workflow_id = self.workflow_populator.simple_workflow("test_published_show_in_tool_panel", publish=True)
        response = self.workflow_populator.update_workflow_fields(workflow_id, {"show_in_tool_panel": True})
        self._assert_status_code_is_ok(response)
        assert self._shows_in_tool_panel(workflow_id, show_published=True)

    def test_update_show_in_tool_panel_by_uuid(self):
        workflow_id = self.workflow_populator.simple_workflow("test_show_in_tool_panel_by_uuid")
        workflow_uuid = self._show_workflow(workflow_id)["latest_workflow_uuid"]
        update_fields = self.workflow_populator.update_workflow_fields
        self._assert_status_code_is_ok(update_fields(workflow_uuid, {"show_in_tool_panel": True}))
        assert self._shows_in_tool_panel(workflow_id)
        self._assert_status_code_is_ok(update_fields(workflow_uuid, {"show_in_tool_panel": False}))
        assert not self._shows_in_tool_panel(workflow_id)

    def test_other_cannot_update(self):
        workflow_id = self.workflow_populator.simple_workflow("test_other_update")
        with self._different_user():
            for update in ({"name": "other name"}, {"published": True}, {"show_in_tool_panel": True}):
                self._assert_status_code_is(self._update_workflow(workflow_id, update), 403)
        workflow = self._show_workflow(workflow_id)
        assert workflow["name"] == "test_other_update"
        assert workflow["published"] is False

    def test_admin_can_update_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_admin_update")
        response = self.workflow_populator.update_workflow_fields(workflow_id, {"hidden": True}, admin=True)
        self._assert_status_code_is_ok(response)
        assert self._show_workflow(workflow_id)["hidden"] is True

    def test_shared_user_cannot_update_name_with_show_in_tool_panel(self):
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            workflow_id = self.workflow_populator.simple_workflow("test_shared_update_name")
            self.workflow_populator.share_with_user(workflow_id, my_email)
        update = {"show_in_tool_panel": True, "name": "other name"}
        self._assert_status_code_is(self._update_workflow(workflow_id, update), 403)
        assert not self._shows_in_tool_panel(workflow_id, show_shared=True)
        assert self._show_workflow(workflow_id)["name"] == "test_shared_update_name"

    def test_other_cannot_refactor(self):
        workflow_id = self.workflow_populator.simple_workflow("test_other_refactor")
        actions = [{"action_type": "update_name", "name": "other name"}]
        with self._different_user():
            for dry_run in (True, False):
                refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=dry_run)
                self._assert_status_code_is(refactor_response, 403)
        assert self._show_workflow(workflow_id)["name"] == "test_other_refactor"

    def test_shared_user_cannot_refactor_or_update(self):
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            workflow_id = self.workflow_populator.simple_workflow("test_shared_refactor")
            self.workflow_populator.share_with_user(workflow_id, my_email)
        actions = [{"action_type": "update_name", "name": "other name"}]
        for dry_run in (True, False):
            refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=dry_run)
            self._assert_status_code_is(refactor_response, 403)
        for fields in ({"tags": ["other"]}, {"hidden": True}):
            update_response = self.workflow_populator.update_workflow_fields(workflow_id, fields)
            self._assert_status_code_is(update_response, 403)
        workflow = self._show_workflow(workflow_id)
        assert workflow["name"] == "test_shared_refactor"
        assert workflow["tags"] == []
        assert workflow["hidden"] is False

    def test_set_workflow_menu(self):
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            shared_workflow_id = self.workflow_populator.simple_workflow("test_set_menu_shared")
            self.workflow_populator.share_with_user(shared_workflow_id, my_email)
            private_workflow_id = self.workflow_populator.simple_workflow("test_set_menu_private")
        menu_response = self.workflow_populator.set_workflow_menu([shared_workflow_id])
        self._assert_status_code_is_ok(menu_response)
        assert self._shows_in_tool_panel(shared_workflow_id, show_shared=True)
        menu_response = self.workflow_populator.set_workflow_menu([shared_workflow_id, private_workflow_id])
        self._assert_status_code_is(menu_response, 403)
        assert self._shows_in_tool_panel(shared_workflow_id, show_shared=True)

    def test_set_workflow_menu_drops_duplicate_ids(self):
        workflow_id_1 = self.workflow_populator.simple_workflow("test_set_menu_dup_1")
        workflow_id_2 = self.workflow_populator.simple_workflow("test_set_menu_dup_2")
        menu_response = self.workflow_populator.set_workflow_menu([workflow_id_1, workflow_id_2, workflow_id_1])
        self._assert_status_code_is_ok(menu_response)
        menu = self._get("workflows/menu").json()
        assert len(menu["ids_in_menu"]) == 2
        assert self._shows_in_tool_panel(workflow_id_1)
        assert self._shows_in_tool_panel(workflow_id_2)

    def test_index(self):
        index_response = self._get("workflows")
        self._assert_status_code_is(index_response, 200)
        assert isinstance(index_response.json(), list)

    def test_index_deleted(self):
        workflow_id = self.workflow_populator.simple_workflow("test_delete")
        workflow_index = self._get("workflows").json()
        assert [w for w in workflow_index if w["id"] == workflow_id]
        workflow_url = self._api_url(f"workflows/{workflow_id}", use_key=True)
        delete_response = delete(workflow_url)
        self._assert_status_code_is_ok(delete_response)
        workflow_index = self._get("workflows").json()
        assert not [w for w in workflow_index if w["id"] == workflow_id]
        workflow_index = self._get("workflows?show_deleted=true").json()
        assert [w for w in workflow_index if w["id"] == workflow_id]
        workflow_index = self._get("workflows?show_deleted=false").json()
        assert not [w for w in workflow_index if w["id"] == workflow_id]

    def test_index_hidden(self):
        workflow_id = self.workflow_populator.simple_workflow("test_delete")
        workflow_index = self._get("workflows").json()
        workflow = [w for w in workflow_index if w["id"] == workflow_id][0]
        workflow["hidden"] = True
        update_response = self.workflow_populator.update_workflow(workflow_id, workflow)
        self._assert_status_code_is(update_response, 200)
        assert update_response.json()["hidden"]
        workflow_index = self._get("workflows").json()
        assert not [w for w in workflow_index if w["id"] == workflow_id]
        workflow_index = self._get("workflows?show_hidden=true").json()
        assert [w for w in workflow_index if w["id"] == workflow_id]
        workflow_index = self._get("workflows?show_hidden=false").json()
        assert not [w for w in workflow_index if w["id"] == workflow_id]

    def test_index_name_lookups_used_by_invocation_filters(self):
        name = f"lookup_{uuid4().hex}"
        my_email = f"{uuid4()}@test.com"

        def lookup(search, **flags):
            query = {"search": search, "sort_by": "update_time", "sort_desc": True, "limit": 50, **flags}
            response = self._get("workflows", data=query)
            self._assert_status_code_is(response, 200)
            return {workflow["id"] for workflow in response.json()}

        with self._different_user(email=my_email):
            own_id = self.workflow_populator.simple_workflow(name)
            deleted_id = self.workflow_populator.simple_workflow(name)
            self._assert_status_code_is(self._delete(f"workflows/{deleted_id}"), 204)
            hidden_id = self.workflow_populator.simple_workflow(name)
            self.workflow_populator.update_workflow_fields(hidden_id, {"hidden": True}).raise_for_status()
        with self._different_user(email=f"{uuid4()}@test.com"):
            shared_id = self.workflow_populator.simple_workflow(name)
            self.workflow_populator.share_with_user(shared_id, my_email)
            published_id = self.workflow_populator.simple_workflow(name, publish=True)

        with self._different_user(email=my_email):
            assert lookup(f"name:{name}", show_published=False) == {own_id, shared_id}
            assert lookup(f"name:{name}", show_published=True) == {own_id, shared_id, published_id}
            assert lookup(f"name:{name} is:deleted", show_published=False) == {deleted_id}
            assert lookup(f"name:{name}", show_published=False, show_hidden=True) == {hidden_id}

    def test_index_ordering(self):
        # ordered by update_time on the stored workflows with all user's workflows
        # before workflows shared with user.
        my_workflow_id_1 = self.workflow_populator.simple_workflow("mine_1")
        my_workflow_id_2 = self.workflow_populator.simple_workflow("mine_2")
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            their_workflow_id_1 = self.workflow_populator.simple_workflow("theirs_1")
            their_workflow_id_2 = self.workflow_populator.simple_workflow("theirs_2")
            self.workflow_populator.share_with_user(their_workflow_id_1, my_email)
            self.workflow_populator.share_with_user(their_workflow_id_2, my_email)
        index_ids = self.workflow_populator.index_ids()
        assert index_ids.index(my_workflow_id_1) >= 0
        assert index_ids.index(my_workflow_id_2) >= 0
        assert index_ids.index(their_workflow_id_1) >= 0
        assert index_ids.index(their_workflow_id_2) >= 0

        # ordered by update time...
        assert index_ids.index(my_workflow_id_2) < index_ids.index(my_workflow_id_1)
        assert index_ids.index(their_workflow_id_2) < index_ids.index(their_workflow_id_1)

        # my workflows before theirs...
        assert index_ids.index(my_workflow_id_1) < index_ids.index(their_workflow_id_1)
        assert index_ids.index(my_workflow_id_2) < index_ids.index(their_workflow_id_1)
        assert index_ids.index(my_workflow_id_1) < index_ids.index(their_workflow_id_2)
        assert index_ids.index(my_workflow_id_2) < index_ids.index(their_workflow_id_2)

        actions = [
            {"action_type": "update_name", "name": "mine_1(updated)"},
        ]
        refactor_response = self.workflow_populator.refactor_workflow(my_workflow_id_1, actions)
        refactor_response.raise_for_status()
        index_ids = self.workflow_populator.index_ids()

        # after an update to workflow 1, it now comes before workflow 2
        assert index_ids.index(my_workflow_id_1) < index_ids.index(my_workflow_id_2)

    def test_index_sort_by(self):
        my_workflow_id_y = self.workflow_populator.simple_workflow("y_1")
        my_workflow_id_z = self.workflow_populator.simple_workflow("z_2")
        index_ids = self.workflow_populator.index_ids()
        assert index_ids.index(my_workflow_id_z) < index_ids.index(my_workflow_id_y)
        index_ids = self.workflow_populator.index_ids(sort_by="create_time", sort_desc=True)
        assert index_ids.index(my_workflow_id_z) < index_ids.index(my_workflow_id_y)
        index_ids = self.workflow_populator.index_ids(sort_by="create_time", sort_desc=False)
        assert index_ids.index(my_workflow_id_y) < index_ids.index(my_workflow_id_z)
        index_ids = self.workflow_populator.index_ids(sort_by="name")
        assert index_ids.index(my_workflow_id_y) < index_ids.index(my_workflow_id_z)
        index_ids = self.workflow_populator.index_ids(sort_by="name", sort_desc=False)
        assert index_ids.index(my_workflow_id_y) < index_ids.index(my_workflow_id_z)
        index_ids = self.workflow_populator.index_ids(sort_by="name", sort_desc=True)
        assert index_ids.index(my_workflow_id_z) < index_ids.index(my_workflow_id_y)

    def test_index_limit_and_offset(self):
        self.workflow_populator.simple_workflow("y_1")
        self.workflow_populator.simple_workflow("z_2")
        index_ids = self.workflow_populator.index_ids(limit=1)
        assert len(index_ids) == 1
        index_ids_offset = self.workflow_populator.index_ids(limit=1, offset=1)
        assert len(index_ids_offset) == 1
        assert index_ids[0] != index_ids_offset[0]

    def test_index_show_shared(self):
        my_workflow_id_1 = self.workflow_populator.simple_workflow("mine_1")
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            their_workflow_id_1 = self.workflow_populator.simple_workflow("theirs_1")
            self.workflow_populator.share_with_user(their_workflow_id_1, my_email)
        index_ids = self.workflow_populator.index_ids()
        assert my_workflow_id_1 in index_ids
        assert their_workflow_id_1 in index_ids

        index_ids = self.workflow_populator.index_ids(show_shared=False)
        assert my_workflow_id_1 in index_ids
        assert their_workflow_id_1 not in index_ids

        index_ids = self.workflow_populator.index_ids(show_shared=True)
        assert my_workflow_id_1 in index_ids
        assert their_workflow_id_1 in index_ids

    def test_index_skip_step_counts(self):
        self.workflow_populator.simple_workflow("mine_1")
        index = self.workflow_populator.index()
        index_0 = index[0]
        assert "number_of_steps" in index_0
        assert index_0["number_of_steps"]
        index = self.workflow_populator.index(skip_step_counts=True)
        index_0 = index[0]
        assert "number_of_steps" not in index_0

    def test_index_search(self):
        name1, name2 = self.dataset_populator.get_random_name(), self.dataset_populator.get_random_name()
        workflow_id_1 = self.workflow_populator.simple_workflow(name1)
        self.workflow_populator.simple_workflow(name2)
        index_ids = self.workflow_populator.index_ids(search=name1)
        assert len(index_ids) == 1
        assert workflow_id_1 in index_ids

    def test_index_search_name(self):
        name1, name2 = self.dataset_populator.get_random_name(), self.dataset_populator.get_random_name()
        workflow_id_1 = self.workflow_populator.simple_workflow(name1)
        self.workflow_populator.simple_workflow(name2)
        self.workflow_populator.set_tags(workflow_id_1, [name2])
        index_ids = self.workflow_populator.index_ids(search=name2)
        # one found by tag and one found by name...
        assert len(index_ids) == 2
        assert workflow_id_1 in index_ids

        index_ids = self.workflow_populator.index_ids(search=f"name:{name2}")
        assert len(index_ids) == 1
        assert workflow_id_1 not in index_ids

    def test_index_search_name_exact_vs_inexact(self):
        name_prefix = self.dataset_populator.get_random_name()
        workflow_id_1 = self.workflow_populator.simple_workflow(name_prefix)
        longer_name = f"{name_prefix}_some_stuff_on_it"
        workflow_id_2 = self.workflow_populator.simple_workflow(longer_name)
        index_ids = self.workflow_populator.index_ids(search=f"name:{name_prefix}")
        assert len(index_ids) == 2
        assert workflow_id_1 in index_ids
        assert workflow_id_2 in index_ids

        # quoting it will ensure the name matches exactly.
        index_ids = self.workflow_populator.index_ids(search=f"name:'{name_prefix}'")
        assert len(index_ids) == 1
        assert workflow_id_1 in index_ids
        assert workflow_id_2 not in index_ids

    def test_index_search_tags(self):
        name1, name2 = self.dataset_populator.get_random_name(), self.dataset_populator.get_random_name()
        workflow_id_1 = self.workflow_populator.simple_workflow(name1)
        self.workflow_populator.simple_workflow(name2)
        moocowtag = f"moocowatag {uuid4()}"
        index_ids = self.workflow_populator.index_ids(search=moocowtag)
        assert len(index_ids) == 0
        self.workflow_populator.set_tags(workflow_id_1, [moocowtag, f"another{moocowtag}"])
        index_ids = self.workflow_populator.index_ids(search=moocowtag)
        assert workflow_id_1 in index_ids
        index_ids = self.workflow_populator.index_ids(search=f"tag:{moocowtag}")
        assert workflow_id_1 in index_ids

    def test_index_search_tags_multiple(self):
        name1 = self.dataset_populator.get_random_name()
        name2 = self.dataset_populator.get_random_name()
        name3 = self.dataset_populator.get_random_name()
        workflow_id_1 = self.workflow_populator.simple_workflow(name1)
        workflow_id_2 = self.workflow_populator.simple_workflow(name2)
        workflow_id_3 = self.workflow_populator.simple_workflow(name3)
        self.workflow_populator.set_tags(workflow_id_1, ["multipletagfilter1", "multipletagfilter2", "decoy1"])
        self.workflow_populator.set_tags(workflow_id_2, ["multipletagfilter1", "decoy2"])
        self.workflow_populator.set_tags(workflow_id_3, ["multipletagfilter2", "decoy3"])

        for search in ["multipletagfilter1", "tag:ipletagfilter1", "tag:'multipletagfilter1'"]:
            index_ids = self.workflow_populator.index_ids(search=search)
            assert workflow_id_1 in index_ids
            assert workflow_id_2 in index_ids
            assert workflow_id_3 not in index_ids

        for search in ["multipletagfilter2", "tag:ipletagfilter2", "tag:'multipletagfilter2'"]:
            index_ids = self.workflow_populator.index_ids(search=search)
            assert workflow_id_1 in index_ids
            assert workflow_id_2 not in index_ids
            assert workflow_id_3 in index_ids

        for search in [
            "multipletagfilter2 multipletagfilter1",
            "tag:filter2 tag:tagfilter1",
            "tag:'multipletagfilter2' tag:'multipletagfilter1'",
        ]:
            index_ids = self.workflow_populator.index_ids(search=search)
            assert workflow_id_1 in index_ids
            assert workflow_id_2 not in index_ids
            assert workflow_id_3 not in index_ids

    def test_index_search_many_terms(self):
        # Regression: a whitespace-rich search string used to add one outer join
        # on stored_workflow_tag_association and one on galaxy_user per term,
        # producing an unusably expensive query for long searches.
        name = f"Copy of Genomic Assembly and analysis - RDH shared by user {uuid4()}"
        workflow_id = self.workflow_populator.simple_workflow(name)
        self.workflow_populator.set_tags(workflow_id, [f"manyterms-{uuid4()}"])
        search = "Copy of Genomic Assembly and analysis - RDH shared by user"
        index_ids = self.workflow_populator.index_ids(search=search)
        assert workflow_id in index_ids

    def test_search_casing(self):
        name1, name2 = (
            self.dataset_populator.get_random_name().upper(),
            self.dataset_populator.get_random_name().upper(),
        )
        workflow_id_1 = self.workflow_populator.simple_workflow(name1)
        self.workflow_populator.simple_workflow(name2)
        searchcasingtag = f"searchcasingtag{uuid4()}"
        self.workflow_populator.set_tags(workflow_id_1, [searchcasingtag, f"another{searchcasingtag}"])
        index_ids = self.workflow_populator.index_ids(search=name1.lower())
        assert len(index_ids) == 1
        assert workflow_id_1 in index_ids
        index_ids = self.workflow_populator.index_ids(search=searchcasingtag.upper())
        assert len(index_ids) == 1
        assert workflow_id_1 in index_ids

    def test_index_search_tags_exact(self):
        name1, name2 = self.dataset_populator.get_random_name(), self.dataset_populator.get_random_name()
        workflow_id_1 = self.workflow_populator.simple_workflow(name1)
        workflow_id_2 = self.workflow_populator.simple_workflow(name2)
        exact_tag_to_search = f"exacttagtosearch{uuid4()}"
        index_ids = self.workflow_populator.index_ids(search=exact_tag_to_search)
        assert len(index_ids) == 0
        self.workflow_populator.set_tags(workflow_id_1, [exact_tag_to_search])
        self.workflow_populator.set_tags(workflow_id_2, [f"{exact_tag_to_search}longer"])
        index_ids = self.workflow_populator.index_ids(search=exact_tag_to_search)
        assert workflow_id_1 in index_ids
        assert workflow_id_2 in index_ids
        index_ids = self.workflow_populator.index_ids(search=f"tag:{exact_tag_to_search}")
        assert workflow_id_1 in index_ids
        assert workflow_id_2 in index_ids
        index_ids = self.workflow_populator.index_ids(search=f"tag:'{exact_tag_to_search}'")
        assert workflow_id_1 in index_ids
        assert workflow_id_2 not in index_ids

    def test_index_published(self):
        # published workflows are also the default of what is displayed for anonymous API requests
        # this is tested in test_anonymous_published.
        uuid = str(uuid4())
        workflow_name = f"test_pubished_anon_{uuid}"
        with self._different_user():
            workflow_id = self.workflow_populator.simple_workflow(workflow_name, publish=True)

        assert workflow_id not in self.workflow_populator.index_ids()
        assert workflow_id in self.workflow_populator.index_ids(show_published=True)
        assert workflow_id not in self.workflow_populator.index_ids(show_published=False)

    def test_index_search_is_tags(self):
        my_workflow_id_1 = self.workflow_populator.simple_workflow("sitags_m_1")
        my_email = self.dataset_populator.user_email()
        with self._different_user():
            their_workflow_id_1 = self.workflow_populator.simple_workflow("sitags_shwm_1")
            self.workflow_populator.share_with_user(their_workflow_id_1, my_email)
            published_workflow_id_1 = self.workflow_populator.simple_workflow("sitags_p_1", publish=True)

        index_ids = self.workflow_populator.index_ids(search="is:published", show_published=True)
        assert published_workflow_id_1 in index_ids
        assert their_workflow_id_1 not in index_ids
        assert my_workflow_id_1 not in index_ids

        index_ids = self.workflow_populator.index_ids(search="is:shared_with_me")
        assert published_workflow_id_1 not in index_ids
        assert their_workflow_id_1 in index_ids
        assert my_workflow_id_1 not in index_ids

    def test_index_owner(self):
        my_workflow_id_1 = self.workflow_populator.simple_workflow("ownertags_m_1")
        email_1 = f"{uuid4()}@test.com"
        with self._different_user(email=email_1):
            published_workflow_id_1 = self.workflow_populator.simple_workflow("ownertags_p_1", publish=True)
            owner_1 = self._show_workflow(published_workflow_id_1)["owner"]

        email_2 = f"{uuid4()}@test.com"
        with self._different_user(email=email_2):
            published_workflow_id_2 = self.workflow_populator.simple_workflow("ownertags_p_2", publish=True)

        index_ids = self.workflow_populator.index_ids(search="is:published", show_published=True)
        assert published_workflow_id_1 in index_ids
        assert published_workflow_id_2 in index_ids
        assert my_workflow_id_1 not in index_ids

        index_ids = self.workflow_populator.index_ids(search=f"is:published u:{owner_1}", show_published=True)
        assert published_workflow_id_1 in index_ids
        assert published_workflow_id_2 not in index_ids
        assert my_workflow_id_1 not in index_ids

        index_ids = self.workflow_populator.index_ids(search=f"is:published u:'{owner_1}'", show_published=True)
        assert published_workflow_id_1 in index_ids
        assert published_workflow_id_2 not in index_ids
        assert my_workflow_id_1 not in index_ids

        index_ids = self.workflow_populator.index_ids(search=f"is:published {owner_1}", show_published=True)
        assert published_workflow_id_1 in index_ids
        assert published_workflow_id_2 not in index_ids
        assert my_workflow_id_1 not in index_ids

    def test_index_parameter_invalid_combinations(self):
        # these can all be called by themselves and return 200...
        response = self._get("workflows?show_hidden=true")
        self._assert_status_code_is(response, 200)
        response = self._get("workflows?show_deleted=true")
        self._assert_status_code_is(response, 200)
        response = self._get("workflows?show_shared=true")
        self._assert_status_code_is(response, 200)
        # but showing shared workflows along with deleted or hidden results in an error
        response = self._get("workflows?show_hidden=true&show_shared=true")
        self._assert_status_code_is(response, 400)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"])
        response = self._get("workflows?show_deleted=true&show_shared=true")
        self._assert_status_code_is(response, 400)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"])

    def test_index_total_matches(self):
        with self._different_user("isolated.wf.user@test.email"):
            my_workflow_id = self.workflow_populator.simple_workflow("mine_1")
            self.workflow_populator.simple_workflow("mine_2")
            my_email = self.dataset_populator.user_email()
            with self._different_user():
                their_shared_workflow_id = self.workflow_populator.simple_workflow("theirs_1")
                self.workflow_populator.share_with_user(their_shared_workflow_id, my_email)
                their_workflow_to_import_id = self.workflow_populator.simple_workflow("theirs_2", publish=True)
                self.workflow_populator.set_tags(their_workflow_to_import_id, ["theirs_2", "test"])

            import_response = self.__import_workflow(their_workflow_to_import_id)
            self._assert_status_code_is(import_response, 200)
            imported_wf_id = import_response.json()["id"]

            # add tags to my workflows
            self.workflow_populator.set_tags(my_workflow_id, ["mine_1", "test"])
            self.workflow_populator.set_tags(imported_wf_id, ["imported", "test"])

            # We should have 4 workflows now (2 mine, 1 shared with me, 1 imported)
            expected_number_of_workflows = 4
            workflows_response = self._get("workflows")
            self._assert_status_code_is(workflows_response, 200)
            assert workflows_response.headers["Total_matches"] == f"{expected_number_of_workflows}"
            workflows = workflows_response.json()
            assert len(workflows) == expected_number_of_workflows

    def test_upload(self):
        self.__test_upload(use_deprecated_route=False)

    def test_upload_deprecated(self):
        self.__test_upload(use_deprecated_route=True)

    def test_import_tools_requires_admin(self):
        response = self.__test_upload(import_tools=True, assert_ok=False)
        assert response.status_code == 403

    def __test_upload(
        self, use_deprecated_route=False, name="test_import", workflow=None, assert_ok=True, import_tools=False
    ):
        if workflow is None:
            workflow = self.workflow_populator.load_workflow(name=name)
        data = dict(
            workflow=dumps(workflow),
        )
        if import_tools:
            data["import_tools"] = import_tools
        if use_deprecated_route:
            route = "workflows/upload"
        else:
            route = "workflows"
        upload_response = self._post(route, data=data)
        if assert_ok:
            self._assert_status_code_is(upload_response, 200)
            self._assert_user_has_workflow_with_name(name)
        return upload_response

    def test_workflow_download_instance(self):
        original_name = "test_workflow_download_instance"
        workflow_id = self.workflow_populator.simple_workflow(original_name, importable=True)

        with self.dataset_populator.test_history() as history_id:
            # Fetch the workflow to get its first version's instance id
            initial_download = self._download_workflow(workflow_id, style="run", history_id=history_id)
            first_instance_id = initial_download["workflow_id"]

            # Update the workflow by changing the name
            changed_name = "new name"
            update_response = self._update_workflow(workflow_id, {"name": changed_name})
            self._assert_status_code_is(update_response, 200)

            # Get latest version, to get latest instance id and confirm the name has changed
            latest_download = self._download_workflow(workflow_id, style="run", history_id=history_id)
            latest_instance_id = latest_download["workflow_id"]
            assert latest_instance_id != first_instance_id
            assert latest_download["id"] == workflow_id
            assert latest_download["name"] == changed_name

            # Fetch the first version of the workflow via the initial instance id
            initial_instance_download = self._download_workflow(
                first_instance_id, style="run", history_id=history_id, instance=True
            )
            assert initial_instance_download["id"] == workflow_id
            assert initial_instance_download["workflow_id"] == first_instance_id
            assert initial_instance_download["name"] == original_name

    def test_workflow_run_input_extension_restriction_applied(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  tabular_input:
    type: data
    format:
     - tabular
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: tabular_input
""")
        with self.dataset_populator.test_history() as history_id:
            # Upload a txt file that should NOT be available for the tabular input
            self.dataset_populator.new_dataset(history_id, content="hello world", file_type="txt", wait=True)

            # Download workflow in run style to get the form with available datasets
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
            tabular_input_step = run_workflow["steps"][0]
            input_options = tabular_input_step["inputs"][0]
            assert input_options["extensions"] == ["tabular"]
            assert not input_options["options"]["hda"]

    def test_update(self) -> None:
        original_workflow = self.workflow_populator.load_workflow(name="test_import")
        uuids = {}
        labels = {}

        for order_index, step_dict in original_workflow["steps"].items():
            uuid = str(uuid4())
            step_dict["uuid"] = uuid
            uuids[order_index] = uuid
            label = f"label_{order_index}"
            step_dict["label"] = label
            labels[order_index] = label

        def check_label_and_uuid(order_index, step_dict):
            assert order_index in uuids
            assert order_index in labels

            assert uuids[order_index] == step_dict["uuid"]
            assert labels[order_index] == step_dict["label"]

        upload_response = self.__test_upload(workflow=original_workflow)
        workflow_id = upload_response.json()["id"]

        def update(workflow_object: dict) -> Response:
            put_response = self._update_workflow(workflow_id, workflow_object)
            self._assert_status_code_is(put_response, 200)
            return put_response

        workflow_content = self._download_workflow(workflow_id)
        steps = workflow_content["steps"]
        original_positions = {order_index: dict(step_dict["position"]) for order_index, step_dict in steps.items()}
        # Galaxy normalizes step positions so that the minimum left and top
        # are 0, so use new positions that are already normalized.
        new_positions = {
            order_index: {"top": 20 * int(order_index), "left": 10 * int(order_index)} for order_index in steps
        }

        for order_index, step_dict in steps.items():
            check_label_and_uuid(order_index, step_dict)
            assert step_dict["position"] != new_positions[order_index]
            step_dict["position"] = new_positions[order_index]

        update(workflow_content)

        updated_workflow_content = self._download_workflow(workflow_id)
        for order_index, step_dict in updated_workflow_content["steps"].items():
            check_label_and_uuid(order_index, step_dict)
            assert step_dict["position"] == new_positions[order_index]

        # Re-update against original workflow...
        update(original_workflow)

        updated_workflow_content = self._download_workflow(workflow_id)

        # Make sure the original positions have been restored.
        for order_index, step_dict in updated_workflow_content["steps"].items():
            check_label_and_uuid(order_index, step_dict)
            assert step_dict["position"] == original_positions[order_index]

    def _save_from_editor(self, workflow_id, editor_workflow):
        """PUT an editor-style workflow back with the keys and flag the workflow editor sends on save."""
        client_keys = ["steps", "report", "license", "creator", "annotation", "name", "comments", "tags"]
        client_keys += ["readme", "help", "logo_url", "doi"]
        put_response = self.workflow_populator.update_workflow_fields(
            workflow_id,
            {"workflow": {key: editor_workflow.get(key) for key in client_keys}, "from_tool_form": True},
        )
        self._assert_status_code_is(put_response, 200)

    def _change_editor_tool_form(self, editor_step, inputs):
        """Change tool form values the way the workflow editor does: build the module, then update the step."""
        module = self.workflow_populator.build_module("tool", content_id=editor_step["content_id"], inputs=inputs)
        for key in ["inputs", "outputs", "config_form", "tool_state", "errors"]:
            editor_step[key] = module[key]

    @skip_without_tool("random_lines1")
    def test_update_from_editor_keeps_data_step_input_default(self, test_http_server):
        location = test_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed",
            body="chr1\t147962192\t147962580\tCCDS989.1_cds_0_0_chr1_147962193_r\t0\t-\n",
        )
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
steps:
  random_lines:
    tool_id: random_lines1
    in:
      input:
        default:
          class: File
          basename: a file
          format: txt
          location: {location}
      num_lines:
        default: 2
""")
        data_default = self._download_workflow(workflow_id)["steps"]["0"]["in"]["input"]
        editor_workflow = self._download_workflow(workflow_id, style="editor")
        form_inputs = {"num_lines": "3", "input": {"__class__": "RuntimeValue"}}
        self._change_editor_tool_form(editor_workflow["steps"]["0"], form_inputs)
        self._save_from_editor(workflow_id, editor_workflow)

        assert self._download_workflow(workflow_id)["steps"]["0"]["in"] == {"input": data_default}

    @skip_without_tool("gx_text")
    def test_update_from_editor_keeps_numeric_text_step_input_default(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  text_step:
    tool_id: gx_text
    in:
      parameter:
        default: 7
""")
        self._save_from_editor(workflow_id, self._download_workflow(workflow_id, style="editor"))

        assert self._download_workflow(workflow_id)["steps"]["0"].get("in") == {"parameter": {"default": 7}}

    @skip_without_tool("gx_int")
    def test_update_from_editor_keeps_connected_step_input_default(self):
        # Format 2 drops a default next to a source, so connect the input in the native format.
        workflow = self._download_workflow(self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  int_input:
    type: int
    optional: true
steps:
  int_step:
    tool_id: gx_int
    in:
      parameter:
        default: 7
"""))
        int_step = workflow["steps"]["1"]
        int_step["input_connections"] = {"parameter": {"id": 0, "output_name": "output"}}
        int_step["tool_state"] = json.dumps(
            {**json.loads(int_step["tool_state"]), "parameter": {"__class__": "ConnectedValue"}}
        )
        workflow_id = self.workflow_populator.create_workflow(workflow)
        assert self._download_workflow(workflow_id)["steps"]["1"]["in"] == {"parameter": {"default": 7}}
        self._save_from_editor(workflow_id, self._download_workflow(workflow_id, style="editor"))

        saved_step = self._download_workflow(workflow_id)["steps"]["1"]
        assert saved_step["in"] == {"parameter": {"default": 7}}
        assert "parameter" in saved_step["input_connections"]

    @skip_without_tool("gx_int")
    def test_update_from_editor_keeps_subworkflow_step_input_default(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  nested:
    run:
      class: GalaxyWorkflow
      inputs:
        int_input:
          type: int
      steps:
        int_step:
          tool_id: gx_int
          in:
            parameter: int_input
    in:
      int_input:
        default: 7
""")
        assert self._download_workflow(workflow_id)["steps"]["0"]["in"] == {"int_input": {"default": 7}}
        self._save_from_editor(workflow_id, self._download_workflow(workflow_id, style="editor"))

        assert self._download_workflow(workflow_id)["steps"]["0"].get("in") == {"int_input": {"default": 7}}

    def test_update_tags(self):
        workflow_object = self.workflow_populator.load_workflow(name="test_import")
        workflow_id = self.__test_upload(workflow=workflow_object).json()["id"]
        update_payload = {}
        update_payload["tags"] = ["a_tag", "b_tag"]
        update_response = self._update_workflow(workflow_id, update_payload).json()
        assert update_response["tags"] == ["a_tag", "b_tag"]
        del update_payload["tags"]
        update_response = self._update_workflow(workflow_id, update_payload).json()
        assert update_response["tags"] == ["a_tag", "b_tag"]
        update_payload["tags"] = []
        update_response = self._update_workflow(workflow_id, update_payload).json()
        assert update_response["tags"] == []

    def test_update_name(self):
        original_name = "test update name"
        readme = "This is the body of my readme..."
        help = "This is my instruction for the workflow!"
        logo_url = "https://galaxyproject.org/images/galaxy_logo_hub_white.svg"
        doi = ["doi:10.1000/1"]
        workflow_object = self.workflow_populator.load_workflow(name=original_name)
        workflow_object["license"] = "AAL"
        workflow_object["readme"] = readme
        workflow_object["help"] = help
        workflow_object["logo_url"] = logo_url
        workflow_object["doi"] = doi
        upload_response = self.__test_upload(workflow=workflow_object, name=original_name)
        workflow = upload_response.json()
        workflow_id = workflow["id"]
        assert workflow["name"] == original_name
        workflow_dict = self.workflow_populator.download_workflow(workflow_id)
        assert workflow_dict["license"] == "AAL"
        assert workflow_dict["readme"] == readme

        data = {"name": "my cool new name"}
        update_response = self._update_workflow(workflow["id"], data).json()
        assert update_response["name"] == "my cool new name"
        workflow_dict = self.workflow_populator.download_workflow(workflow_id)
        # A rename copies the workflow to a new revision; the copy must not drop metadata.
        assert workflow_dict["license"] == "AAL"
        assert workflow_dict["readme"] == readme
        assert workflow_dict["help"] == help
        assert workflow_dict["logo_url"] == logo_url
        assert workflow_dict["doi"] == doi

    def test_update_name_for_workflow_with_subworkflows(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
label: old name
inputs:
  dataset: data
steps:
  subworkflow:
    in:
      dataset: dataset
    out:
      output:
        outputSource: cat1/out_file1
    run:
      class: GalaxyWorkflow
      inputs:
        dataset:
          type: data
      steps:
        cat1:
          tool_id: cat1
          in:
            input1: dataset
  cat1:
    tool_id: cat1
    in:
      input1: subworkflow/output
""")
        self.workflow_populator.download_workflow(workflow_id)
        new_name = "my cool new name"
        data = {"name": new_name}
        self._update_workflow(workflow_id, data).raise_for_status()
        post_update_workflow = self.workflow_populator.download_workflow(workflow_id)
        assert post_update_workflow["name"] == new_name

    def test_update_with_unchanged_export_of_workflow_with_subworkflow(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  dataset: data
steps:
  subworkflow:
    in:
      dataset: dataset
    run:
      class: GalaxyWorkflow
      inputs:
        dataset:
          type: data
      steps:
        cat1:
          tool_id: cat1
          in:
            input1: dataset
""")
        exported = self.workflow_populator.download_workflow(workflow_id, style="export")
        # The embedded subworkflow was built with the update's options, which lack `publish`: HTTP 500.
        self._update_workflow(workflow_id, exported).raise_for_status()
        updated = self.workflow_populator.download_workflow(workflow_id, style="export")
        subworkflow_steps = [s for s in updated["steps"].values() if s["type"] == "subworkflow"]
        assert len(subworkflow_steps) == 1, updated

    def test_update_name_empty(self):
        # Update doesn't allow empty names.

        # Load a workflow with a given name.
        original_name = "test update name"
        workflow_object = self.workflow_populator.load_workflow(name=original_name)
        upload_response = self.__test_upload(workflow=workflow_object, name=original_name)
        workflow = upload_response.json()
        assert workflow["name"] == original_name

        # Try to update the name to an empty string (also change steps to force an update).
        data = {"name": "", "steps": {}}
        update_response = self._update_workflow(workflow["id"], data)
        assert update_response.json()["err_msg"] == "Workflow must have a valid name"
        self._assert_status_code_is(update_response, 400)
        workflow_dict = self.workflow_populator.download_workflow(workflow["id"])
        assert workflow_dict["name"] == original_name

    @skip_without_tool("select_from_dataset_in_conditional")
    def test_workflow_run_form_with_broken_dataset(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  dataset: data
steps:
  select_from_dataset_in_conditional:
    tool_id: select_from_dataset_in_conditional
    in:
      single: dataset
    state:
      cond:
        cond: single
        select_single: abc
        inner_cond:
          inner_cond: single
          select_single: abc
""")
        with self.dataset_populator.test_history() as history_id:
            self.dataset_populator.new_dataset(history_id, content="a", file_type="tabular", wait=True)
            workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
            assert not workflow["has_upgrade_messages"]
            assert workflow["steps"][1]["inputs"][0]["value"] == {"__class__": "ConnectedValue"}

    def _assert_runs_with_num_lines_default(self, workflow_id: str):
        with self.dataset_populator.test_history() as history_id:
            assert not self._download_workflow(workflow_id, style="run", history_id=history_id)["has_upgrade_messages"]
            hda = self.dataset_populator.new_dataset(history_id, content="a\nb\nc\n", wait=True)
            # runs without allow_tool_state_corrections, which bioblend leaves off
            invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": self._ds_entry(hda)}
            )
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
            # the job used the num_lines default of 1
            assert len(self.dataset_populator.get_history_dataset_content(history_id).splitlines()) == 1

    @skip_without_tool("random_lines1")
    def test_missing_tool_state_values_are_filled_defaults(self):
        # Format 2 may leave out parameters that have defaults; those are filled, not upgrade problems
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  lines:
    tool_id: random_lines1
    in:
      input: input1
""",
            client_convert=False,
            fill_defaults=False,
        )
        editor = self._download_workflow(workflow_id, style="editor")
        assert not any(editor["upgrade_messages"].values())
        assert "num_lines" in editor["filled_defaults"]["1"]
        self._assert_runs_with_num_lines_default(workflow_id)

    @skip_without_tool("random_lines1")
    def test_missing_tool_state_values_in_a_subworkflow_are_filled_defaults(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  nested:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      steps:
        lines:
          tool_id: random_lines1
          in:
            input: inner_input
    in:
      inner_input: input1
""",
            client_convert=False,
            fill_defaults=False,
        )
        editor = self._download_workflow(workflow_id, style="editor")
        assert not any(editor["upgrade_messages"].values())
        assert "num_lines" in editor["filled_defaults"]["1"]["Step 2"]
        self._assert_runs_with_num_lines_default(workflow_id)

    @skip_without_tool("multiple_versions_changes")
    def test_filled_defaults_after_a_tool_version_change_need_corrections(self):
        # 0.05 isn't installed, so 0.2 runs, and its new floattest parameter has no stored value
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs: {}
steps:
  multiple_versions_changes:
    tool_id: multiple_versions_changes
    tool_version: "0.05"
    state:
      inttest: 1
""",
            client_convert=False,
            fill_defaults=False,
        )
        editor = self._download_workflow(workflow_id, style="editor")
        assert "floattest" in editor["upgrade_messages"]["0"]
        assert "0" not in editor["filled_defaults"]
        with self.dataset_populator.test_history() as history_id:
            # 0.05 isn't installed, so without this the invocation is refused before the state check
            request: dict[str, Any] = {"history_id": history_id, "require_exact_tool_versions": False}
            response = self.workflow_populator.invoke_workflow_raw(workflow_id, request)
            self._assert_status_code_is(response, 400)
            assert "upgrade messages" in response.json()["err_msg"]
            request["allow_tool_state_corrections"] = True
            self.workflow_populator.invoke_workflow_raw(workflow_id, request, assert_ok=True)

    @skip_without_tool("random_lines1")
    def test_replaced_tool_state_values_are_upgrade_messages(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  lines:
    tool_id: random_lines1
    in:
      input: input1
    state:
      num_lines: not-a-number
""",
            client_convert=False,
            fill_defaults=False,
        )
        editor = self._download_workflow(workflow_id, style="editor")
        assert "num_lines" in editor["upgrade_messages"]["1"]
        assert "num_lines" not in editor["filled_defaults"].get("1", {})
        with self.dataset_populator.test_history() as history_id:
            assert self._download_workflow(workflow_id, style="run", history_id=history_id)["has_upgrade_messages"]

    @skip_without_tool("gx_conditional_boolean")
    def test_dropped_conditional_values_need_correction(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
steps:
  conditional:
    tool_id: gx_conditional_boolean
    state:
      conditional_parameter:
        integer_parameter: 5
""",
            client_convert=False,
            fill_defaults=False,
        )
        editor = self._download_workflow(workflow_id, style="editor")
        selector = "conditional_parameter|test_parameter"
        message = editor["upgrade_messages"]["0"][selector]
        assert "conditional_parameter|integer_parameter" in message
        with self.dataset_populator.test_history() as history_id:
            assert self._download_workflow(workflow_id, style="run", history_id=history_id)["has_upgrade_messages"]
            request: dict[str, Any] = {"history_id": history_id}
            response = self.workflow_populator.invoke_workflow_raw(workflow_id, request)
            self._assert_status_code_is(response, 400)
            assert "upgrade messages" in response.json()["err_msg"]
            parameters = {
                "conditional_parameter|test_parameter": True,
                "conditional_parameter|integer_parameter": 8,
            }
            invocation = self.workflow_populator.invoke_workflow_raw(
                workflow_id, {**request, "parameters": {"0": parameters}}, assert_ok=True
            ).json()
            self.workflow_populator.wait_for_invocation_and_completion(invocation["id"])
            request["allow_tool_state_corrections"] = True
            invocation = self.workflow_populator.invoke_workflow_raw(workflow_id, request, assert_ok=True).json()
            self.workflow_populator.wait_for_invocation_and_completion(invocation["id"])

            self._change_editor_tool_form(
                editor["steps"]["0"],
                {"conditional_parameter|test_parameter": True, "conditional_parameter|integer_parameter": 5},
            )
            self._save_from_editor(workflow_id, editor)
            corrected = self._download_workflow(workflow_id, style="editor")
            assert not corrected["upgrade_messages"]
            state = json.loads(corrected["steps"]["0"]["tool_state"]["conditional_parameter"])
            assert state["test_parameter"] is True
            assert state["integer_parameter"] == "5"
            assert not self._download_workflow(workflow_id, style="run", history_id=history_id)["has_upgrade_messages"]
            invocation = self.workflow_populator.invoke_workflow_raw(
                workflow_id, {"history_id": history_id}, assert_ok=True
            ).json()
            self.workflow_populator.wait_for_invocation_and_completion(invocation["id"])
            self.dataset_populator.wait_for_history_jobs(history_id, assert_ok=True)

    @skip_without_tool("gx_conditional_boolean")
    def test_saving_editor_accepts_dropped_conditional_values(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
steps:
  conditional:
    tool_id: gx_conditional_boolean
    state:
      conditional_parameter:
        integer_parameter: 5
""",
            client_convert=False,
            fill_defaults=False,
        )
        editor = self._download_workflow(workflow_id, style="editor")
        assert editor["upgrade_messages"]

        self._save_from_editor(workflow_id, editor)

        assert not self._download_workflow(workflow_id, style="editor")["upgrade_messages"]
        with self.dataset_populator.test_history() as history_id:
            assert not self._download_workflow(workflow_id, style="run", history_id=history_id)["has_upgrade_messages"]

    def test_refactor(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: test_input
""")
        actions = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "new_label"},
        ]
        # perform refactoring as dry run
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
        refactor_response.raise_for_status()
        assert refactor_response.json()["workflow"]["steps"]["0"]["label"] == "new_label"

        # perform refactoring as dry run but specify editor style response
        refactor_response = self.workflow_populator.refactor_workflow(
            workflow_id, actions, dry_run=True, style="editor"
        )
        refactor_response.raise_for_status()
        assert refactor_response.json()["workflow"]["steps"]["0"]["label"] == "new_label"

        # download the original workflow and make sure the dry run didn't modify that label
        workflow_dict = self.workflow_populator.download_workflow(workflow_id)
        assert workflow_dict["steps"]["0"]["label"] == "test_input"

        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactor_response.raise_for_status()
        assert refactor_response.json()["workflow"]["steps"]["0"]["label"] == "new_label"

        # this time dry_run was default of False, so the label is indeed changed
        workflow_dict = self.workflow_populator.download_workflow(workflow_id)
        assert workflow_dict["steps"]["0"]["label"] == "new_label"

    def test_refactor_keeps_unlaid_workflow_unplaced(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: test_input
""",
            client_convert=False,
        )
        actions = [
            {"action_type": "add_input", "type": "data", "label": "new_input"},
            {
                "action_type": "update_step_position",
                "step": {"order_index": 1},
                "position_shift": {"left": 50, "top": 0},
            },
        ]
        self.workflow_populator.refactor_workflow(workflow_id, actions).raise_for_status()
        editor = self.workflow_populator.download_workflow(workflow_id, style="editor")
        # one placed step would stop the editor's first layout, stacking the rest at the origin
        assert [step["position"] for step in editor["steps"].values()] == [None] * 3

    def test_refactor_specific_version(self):
        """Test that refactoring can target a specific workflow version."""
        # Create initial workflow (version 0) with label "input1"
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)

        # Download and verify initial state (version 0)
        workflow_v0 = self.workflow_populator.download_workflow(workflow_id, version=0)
        assert workflow_v0["steps"]["0"]["label"] == "input1"

        # Refactor (without version param) to create version 1 with label "v1_label"
        actions_v1 = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "v1_label"},
        ]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions_v1)
        refactor_response.raise_for_status()

        # Verify we now have 2 versions
        versions_response = self._get(f"workflows/{workflow_id}/versions")
        versions_response.raise_for_status()
        versions = versions_response.json()
        assert len(versions) == 2

        # Verify version 0 still has original label
        workflow_v0_check = self.workflow_populator.download_workflow(workflow_id, version=0)
        assert workflow_v0_check["steps"]["0"]["label"] == "input1"

        # Verify version 1 (latest) has the refactored label
        workflow_v1 = self.workflow_populator.download_workflow(workflow_id)
        assert workflow_v1["steps"]["0"]["label"] == "v1_label"

        # Now refactor version 0 specifically (not latest) with a different label
        actions_from_v0 = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "refactored_from_v0"},
        ]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions_from_v0, version=0)
        refactor_response.raise_for_status()

        # The refactor response should show the label applied to v0's original label
        refactor_result = refactor_response.json()
        assert refactor_result["workflow"]["steps"]["0"]["label"] == "refactored_from_v0"

        # We should now have 3 versions
        versions_response = self._get(f"workflows/{workflow_id}/versions")
        versions_response.raise_for_status()
        versions = versions_response.json()
        assert len(versions) == 3

        # The latest version (version 2) should have the label from refactoring v0
        # This proves version=0 was used as the base, not version 1
        workflow_latest = self.workflow_populator.download_workflow(workflow_id)
        assert workflow_latest["steps"]["0"]["label"] == "refactored_from_v0"

        # Version 1 should still have its label unchanged
        workflow_v1_check = self.workflow_populator.download_workflow(workflow_id, version=1)
        assert workflow_v1_check["steps"]["0"]["label"] == "v1_label"

    def test_refactor_upgrade_preserves_previous_version(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs: {}
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: "0.1"
    state:
      inttest: 0
""")
        actions = [{"action_type": "upgrade_all_steps"}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=False)
        refactor_response.raise_for_status()

        previous_version = self.workflow_populator.download_workflow(workflow_id, version=0)
        # the source version keeps its steps
        assert previous_version["steps"]["0"]["tool_version"] == "0.1"
        latest_version = self.workflow_populator.download_workflow(workflow_id, version=1)
        assert latest_version["steps"]["0"]["tool_version"] == "0.2"

    def test_refactor_noop_does_not_create_version(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs: {}
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: "0.2"
    state:
      inttest: 0
""")
        name = self.workflow_populator.download_workflow(workflow_id)["name"]
        for actions in [
            [{"action_type": "upgrade_all_steps"}],
            [{"action_type": "update_name", "name": name}],
        ]:
            dry_run_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
            dry_run_response.raise_for_status()
            assert dry_run_response.json()["changed"] is False

            refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions)
            refactor_response.raise_for_status()
            assert refactor_response.json()["changed"] is False
            assert len(self._workflow_versions(workflow_id)) == 1

    def test_refactor_upgrade_reports_changed(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs: {}
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: "0.1"
    state:
      inttest: 0
""")
        actions = [{"action_type": "upgrade_all_steps"}]
        dry_run_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
        dry_run_response.raise_for_status()
        assert dry_run_response.json()["changed"] is True
        assert len(self._workflow_versions(workflow_id)) == 1

        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactor_response.raise_for_status()
        assert refactor_response.json()["changed"] is True
        assert len(self._workflow_versions(workflow_id)) == 2

    def test_refactor_noop_of_previous_version_creates_version(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)
        name = self.workflow_populator.download_workflow(workflow_id)["name"]
        relabel = [{"action_type": "update_step_label", "step": {"order_index": 0}, "label": "v1_label"}]
        self.workflow_populator.refactor_workflow(workflow_id, relabel).raise_for_status()

        # a no-op refactor of an older version restores it as the latest version
        noop = [{"action_type": "update_name", "name": name}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, noop, version=0)
        refactor_response.raise_for_status()
        assert refactor_response.json()["changed"] is False
        assert len(self._workflow_versions(workflow_id)) == 3
        assert self.workflow_populator.download_workflow(workflow_id)["steps"]["0"]["label"] == "input1"

    def test_refactor_noop_with_connections_and_subworkflow(self):
        for workflow_yaml in [WORKFLOW_SIMPLE_CAT_TWICE, WORKFLOW_NESTED_SIMPLE, WORKFLOW_WITH_OUTPUT_ACTIONS]:
            workflow_id = self.workflow_populator.upload_yaml_workflow(workflow_yaml)
            name = self.workflow_populator.download_workflow(workflow_id)["name"]
            noop = [{"action_type": "update_name", "name": name}]
            upgrade = [{"action_type": "upgrade_all_steps"}]
            # the first upgrade re-injects steps and saves the connected inputs that were
            # stored as runtime values at upload - after that, no-ops don't save
            self.workflow_populator.refactor_workflow(workflow_id, upgrade).raise_for_status()
            num_versions = len(self._workflow_versions(workflow_id))
            for actions in [upgrade, noop]:
                refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions)
                refactor_response.raise_for_status()
                assert refactor_response.json()["changed"] is False, (workflow_yaml, actions)
            assert len(self._workflow_versions(workflow_id)) == num_versions

    def test_refactor_step_position_creates_version(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_SIMPLE_CAT_TWICE)

        def left_offset(workflow_dict):
            return workflow_dict["steps"]["1"]["position"]["left"] - workflow_dict["steps"]["0"]["position"]["left"]

        offset = left_offset(self.workflow_populator.download_workflow(workflow_id))
        actions = [
            {"action_type": "update_step_position", "step": {"order_index": 0}, "position_shift": {"left": 3, "top": 5}}
        ]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactor_response.raise_for_status()
        assert refactor_response.json()["changed"] is True
        assert len(self._workflow_versions(workflow_id)) == 2
        assert left_offset(self.workflow_populator.download_workflow(workflow_id, version=0)) == offset
        assert left_offset(self.workflow_populator.download_workflow(workflow_id)) == offset - 3

    def test_refactor_annotation_reports_changed(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
doc: the annotation
inputs: {}
steps:
  the_step:
    tool_id: multiple_versions
    tool_version: "0.2"
    state:
      inttest: 0
""")
        same_annotation = [{"action_type": "update_annotation", "annotation": "the annotation"}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, same_annotation)
        refactor_response.raise_for_status()
        assert refactor_response.json()["changed"] is False
        assert len(self._workflow_versions(workflow_id)) == 1

        new_annotation = [{"action_type": "update_annotation", "annotation": "a new annotation"}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, new_annotation)
        refactor_response.raise_for_status()
        assert refactor_response.json()["changed"] is True
        assert len(self._workflow_versions(workflow_id)) == 2
        assert self.workflow_populator.download_workflow(workflow_id)["annotation"] == "a new annotation"

    def test_refactor_noop_saves_pending_tool_substitution(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_WITH_OLD_TOOL_VERSION, exact_tools=True)
        name = self.workflow_populator.download_workflow(workflow_id)["name"]
        actions = [{"action_type": "update_name", "name": name}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactor_response.raise_for_status()
        # the stored 0.0.1 isn't installed, so saving picks up the substituted version
        assert refactor_response.json()["changed"] is True
        assert len(self._workflow_versions(workflow_id)) == 2
        assert self.workflow_populator.download_workflow(workflow_id)["steps"]["1"]["tool_version"] == "0.2"

    def _workflow_versions(self, workflow_id):
        versions_response = self._get(f"workflows/{workflow_id}/versions")
        versions_response.raise_for_status()
        return versions_response.json()

    def test_refactor_tool_state_upgrade(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs: {}
steps:
  multiple_versions_changes:
    tool_id: multiple_versions_changes
    tool_version: "0.1"
    state:
      inttest: 1
      cond:
        bool_to_select: false
""")
        actions = [{"action_type": "upgrade_all_steps"}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
        refactor_response.raise_for_status()
        refactor_result = refactor_response.json()
        upgrade_result = refactor_result["action_executions"][0]
        assert upgrade_result["action"]["action_type"] == "upgrade_all_steps"
        message_one, message_two = upgrade_result["messages"]
        assert message_one["message"] == "Default for 'floattest': '1.0'."
        assert message_one["input_name"] == "floattest"
        assert message_two["message"] == "The selected case is unavailable/invalid. Using default: 'b'."
        assert message_two["input_name"] == "cond|bool_to_select"

        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=False)
        refactor_response.raise_for_status()

    def test_refactor_subworkflow_tool_state_upgrade(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs: {}
steps:
  subworkflow:
    run:
      class: GalaxyWorkflow
      inputs: {}
      steps:
        multiple_versions_changes:
          tool_id: multiple_versions_changes
          tool_version: "0.2"
          state:
            cond:
              bool_to_select: false
""",
            fill_defaults=False,
        )
        actions = [{"action_type": "upgrade_all_steps"}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
        assert refactor_response.status_code == 200, refactor_response.text
        refactor_result = refactor_response.json()
        upgrade_result = refactor_result["action_executions"][0]
        assert upgrade_result["action"]["action_type"] == "upgrade_all_steps"
        message_one, message_two, message_three = upgrade_result["messages"]
        assert message_one["input_name"] == "inttest"
        assert message_one["message"] == "Default for 'inttest': '1'."
        assert message_two["message"] == "Default for 'floattest': '1.0'."
        assert message_two["input_name"] == "floattest"
        assert message_three["message"] == "The selected case is unavailable/invalid. Using default: 'b'."
        assert message_three["input_name"] == "cond|bool_to_select"

        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=False)
        refactor_response.raise_for_status()

    @skip_without_tool("boolean_conditional")
    def test_wrong_current_case_ignored_on_execution(self):
        """A wrong __current_case__ in an imported workflow is ignored: output follows the test param."""
        # boolean_conditional tool: boolfalse branch (case 1) outputs "p1notused",
        # booltrue branch (case 0) outputs "p1used". We set test param to boolfalse
        # but __current_case__ to 0 (booltrue) — output must be "p1notused".
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs: {}
outputs:
  out:
    outputSource: step/out_file1
steps:
  step:
    tool_id: boolean_conditional
    state:
      p1:
        p1use: false
        p1val: "p1notused"
""",
        )
        native = self._download_workflow(workflow_id)
        step = list(native["steps"].values())[0]
        tool_state = json.loads(step["tool_state"])
        # p1use=boolfalse selects case 1 — deliberately set to 0 (wrong)
        tool_state["p1"]["__current_case__"] = 0
        step["tool_state"] = json.dumps(tool_state)
        native["name"] = "Wrong __current_case__ test"
        tampered_id = self.workflow_populator.create_workflow(native)
        reimported = self._download_workflow(tampered_id)
        reimported_state = json.loads(list(reimported["steps"].values())[0]["tool_state"])
        assert reimported_state["p1"] == {"p1use": False, "p1val": "p1notused"}
        with self.dataset_populator.test_history() as history_id:
            self.workflow_populator.invoke_workflow_and_wait(tampered_id, history_id=history_id)
            content = self.dataset_populator.get_history_dataset_content(history_id)
            # If Galaxy used __current_case__=0, output would be "p1used".
            # Correct behavior: follow test param (boolfalse) → "p1notused".
            assert content.strip() == "p1notused", f"Expected 'p1notused' but got: {content!r}"
        # Same thing in the other direction to verify tool parameter defaults
        # are not involved in the recomputation.
        # p1use=true (case 0) but __current_case__=1 (wrong) — must output "p1used"
        workflow_id_inv = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs: {}
outputs:
  out:
    outputSource: step/out_file1
steps:
  step:
    tool_id: boolean_conditional
    state:
      p1:
        p1use: true
        p1val: "p1used"
""",
        )
        native_inv = self._download_workflow(workflow_id_inv)
        step_inv = list(native_inv["steps"].values())[0]
        tool_state_inv = json.loads(step_inv["tool_state"])
        tool_state_inv["p1"]["__current_case__"] = 1
        step_inv["tool_state"] = json.dumps(tool_state_inv)
        native_inv["name"] = "Wrong __current_case__ test (inverse)"
        tampered_inv_id = self.workflow_populator.create_workflow(native_inv)
        reimported_inv = self._download_workflow(tampered_inv_id)
        reimported_inv_state = json.loads(list(reimported_inv["steps"].values())[0]["tool_state"])
        assert reimported_inv_state["p1"] == {"p1use": True, "p1val": "p1used"}
        with self.dataset_populator.test_history() as history_id:
            self.workflow_populator.invoke_workflow_and_wait(tampered_inv_id, history_id=history_id)
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert content.strip() == "p1used", f"Expected 'p1used' but got: {content!r}"

    @skip_without_tool("boolean_conditional")
    def test_current_case_not_exported(self):
        """Exported conditional state has no __current_case__; the test param selects the case."""
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs: {}
outputs:
  out:
    outputSource: step/out_file1
steps:
  step:
    tool_id: boolean_conditional
    state:
      p1:
        p1use: true
        p1val: "p1used"
""",
        )
        native = self._download_workflow(workflow_id)
        tool_state = json.loads(list(native["steps"].values())[0]["tool_state"])
        assert tool_state["p1"] == {"p1use": True, "p1val": "p1used"}
        native["name"] = "Reimported conditional test"
        reimported_id = self.workflow_populator.create_workflow(native)
        with self.dataset_populator.test_history() as history_id:
            self.workflow_populator.invoke_workflow_and_wait(reimported_id, history_id=history_id)
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert content.strip() == "p1used", f"Expected 'p1used' but got: {content!r}"

    def test_update_no_tool_id(self):
        workflow_object = self.workflow_populator.load_workflow(name="test_import")
        upload_response = self.__test_upload(workflow=workflow_object)
        workflow_id = upload_response.json()["id"]
        del workflow_object["steps"]["2"]["tool_id"]
        put_response = self._update_workflow(workflow_id, workflow_object)
        self._assert_status_code_is(put_response, 400)

    def test_update_missing_tool(self):
        # Create allows missing tools, update doesn't currently...
        workflow_object = self.workflow_populator.load_workflow(name="test_import")
        upload_response = self.__test_upload(workflow=workflow_object)
        workflow_id = upload_response.json()["id"]
        workflow_object["steps"]["2"]["tool_id"] = "cat-not-found"
        put_response = self._update_workflow(workflow_id, workflow_object)
        self._assert_status_code_is(put_response, 400)
        assert "Requires tool 'cat-not-found'." in put_response.json()["err_msg"]

    def test_update_report_with_unsupported_fence(self):
        # Import keeps accepting existing reports; saving an edited one is rejected.
        workflow_object = self.workflow_populator.load_workflow(name="test_import")
        workflow_object["report"] = {"markdown": "# Report\n\n```python\nprint('hello')\n```\n"}
        upload_response = self.__test_upload(workflow=workflow_object)
        workflow_id = upload_response.json()["id"]
        put_response = self._update_workflow(workflow_id, workflow_object)
        self._assert_status_code_is(put_response, 400)
        assert "Unsupported fenced block type [python]" in put_response.json()["err_msg"]
        workflow_object["report"] = {"markdown": "# Report\n\n~~~python\nprint('hello')\n~~~\n"}
        put_response = self._update_workflow(workflow_id, workflow_object)
        self._assert_status_code_is(put_response, 200)

    def test_require_unique_step_uuids(self):
        workflow_dup_uuids = self.workflow_populator.load_workflow(name="test_import")
        uuid0 = str(uuid4())
        for step_dict in workflow_dup_uuids["steps"].values():
            step_dict["uuid"] = uuid0
        response = self.workflow_populator.create_workflow_response(workflow_dup_uuids)
        self._assert_status_code_is(response, 400)

    def test_require_step_valid_v4_uuids(self):
        workflow_invalid_uuid = self.workflow_populator.load_workflow(name="test_import")
        first_step = next(iter(workflow_invalid_uuid["steps"].values()))
        # Set the first step's uuid to a v1 uuid, which is not valid.
        first_step["uuid"] = "00000000-0000-1000-8000-000000000000"
        response = self.workflow_populator.create_workflow_response(workflow_invalid_uuid)
        self._assert_status_code_is(response, 400)

    def test_require_unique_step_labels(self):
        workflow_dup_label = self.workflow_populator.load_workflow(name="test_import")
        for step_dict in workflow_dup_label["steps"].values():
            step_dict["label"] = "my duplicated label"
        response = self.workflow_populator.create_workflow_response(workflow_dup_label)
        self._assert_status_code_is(response, 400)

    def test_import_deprecated(self):
        workflow_id = self.workflow_populator.simple_workflow("test_import_published_deprecated", publish=True)
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(other_import_response, 200)
            self._assert_user_has_workflow_with_name("imported: test_import_published_deprecated")

    def test_import_annotations(self):
        workflow_id = self.workflow_populator.simple_workflow("test_import_annotations", publish=True)
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(other_import_response, 200)

            # Test annotations preserved during upload and copied over during
            # import.
            other_id = other_import_response.json()["id"]
            imported_workflow = self._show_workflow(other_id)
            assert imported_workflow["annotation"] == "simple workflow"
            step_annotations = {step["annotation"] for step in imported_workflow["steps"].values()}
            assert "input1 description" in step_annotations

    def test_long_annotations_round_trip(self):
        # Multibyte on purpose: the bound counts characters, the dropped indexes counted bytes.
        annotation = "\u00e9" * 30_000
        workflow_id = self._upload_yaml_workflow(WORKFLOW_SIMPLE)
        editable = self._download_workflow(workflow_id, style="editor")
        editable["annotation"] = annotation
        next(iter(editable["steps"].values()))["annotation"] = annotation
        self._assert_status_code_is(self._update_workflow(workflow_id, editable), 200)

        updated = self._download_workflow(workflow_id)
        assert updated["annotation"] == annotation
        assert annotation in {step["annotation"] for step in updated["steps"].values()}

    @pytest.mark.parametrize("target", ["workflow", "step"])
    @pytest.mark.parametrize("operation", ["import", "update"])
    def test_annotation_size_limit(self, target, operation):
        # Exact bound lives in galaxy.model; this covers both legacy write paths returning a 400.
        oversized = "a" * 100_000
        workflow_id = self._upload_yaml_workflow(WORKFLOW_SIMPLE)
        editable = self._download_workflow(workflow_id, style="editor")
        if target == "workflow":
            editable["annotation"] = oversized
        else:
            next(iter(editable["steps"].values()))["annotation"] = oversized
        if operation == "import":
            response = self._post("workflows", data={"workflow": json.dumps(editable)})
        else:
            response = self._update_workflow(workflow_id, editable)
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Annotation too large")

    def test_import_subworkflows(self):
        def get_subworkflow_content_id(workflow_id):
            workflow_contents = self._download_workflow(workflow_id, style="editor")
            steps = workflow_contents["steps"]
            subworkflow_step = next(s for s in steps.values() if s["type"] == "subworkflow")
            return subworkflow_step["content_id"]

        workflow_id = self._upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE, publish=True)
        subworkflow_content_id = get_subworkflow_content_id(workflow_id)
        instance_response = self._get(f"workflows/{subworkflow_content_id}?instance=true")
        self._assert_status_code_is(instance_response, 200)
        subworkflow = instance_response.json()
        assert subworkflow["inputs"]["0"]["label"] == "inner_input"
        assert subworkflow["name"] == "Workflow"
        assert subworkflow["hidden"]
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(other_import_response, 200)
            imported_workflow_id = other_import_response.json()["id"]
            imported_subworkflow_content_id = get_subworkflow_content_id(imported_workflow_id)
            assert subworkflow_content_id != imported_subworkflow_content_id

    def test_subworkflow_inputs_optional_editor(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        - id: inner_input
          optional: true
      outputs:
        - outputSource: inner_input/output
      steps: []
""")
        workflow_contents = self._download_workflow(workflow_id, style="editor")
        assert workflow_contents["steps"]["0"]["inputs"][0]["optional"]

    def test_not_importable_prevents_import(self):
        workflow_id = self.workflow_populator.simple_workflow("test_not_importportable")
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(other_import_response, 403)

    def test_url_import(self, test_http_server):
        url = test_http_server.get_url(
            remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/release_19.09/test/base/data/test_workflow_1.ga",
            file_path="lib/galaxy_test/base/data/test_workflow_1.ga",
            content_type="application/json",
        )
        workflow_id = self._post("workflows", data={"archive_source": url}).json()["id"]
        workflow = self._download_workflow(workflow_id)
        assert "TestWorkflow1" in workflow["name"]
        assert (
            workflow.get("source_metadata").get("url") == url
        )  # disappearance of source_metadata on modification is tested in test_trs_import

    def test_base64_import(self):
        base64_url = "base64://" + base64.b64encode(workflow_str.encode("utf-8")).decode("utf-8")
        response = self._post("workflows", data={"archive_source": base64_url})
        response.raise_for_status()
        workflow_id = response.json()["id"]
        workflow = self._download_workflow(workflow_id)
        assert "TestWorkflow1" in workflow["name"]

    def test_readme_metadata(self):
        base_workflow_json = json.loads(workflow_str)
        readme = "This is the body of my readme..."
        logo_url = "https://galaxyproject.org/images/galaxy_logo_hub_white.svg"
        help = "This is my instruction for the workflow!"
        doi = ["doi:10.1000/1", "doi:10.1000/2"]
        base_workflow_json["readme"] = readme
        base_workflow_json["logo_url"] = logo_url
        base_workflow_json["help"] = help
        base_workflow_json["doi"] = doi
        base_workflow_json["is_based_on"] = IS_BASED_ON
        workflow_with_metadata_str = json.dumps(base_workflow_json)
        base64_url = "base64://" + base64.b64encode(workflow_with_metadata_str.encode("utf-8")).decode("utf-8")
        response = self._post("workflows", data={"archive_source": base64_url})
        response.raise_for_status()
        workflow_id = response.json()["id"]
        workflow = self._download_workflow(workflow_id)
        assert "TestWorkflow1" in workflow["name"]
        assert workflow["readme"] == readme
        assert workflow["help"] == help
        assert workflow["logo_url"] == logo_url
        assert workflow["doi"] == doi
        assert workflow["is_based_on"] == IS_BASED_ON
        assert "creator" not in workflow
        workflow_show = self._get(f"workflows/{workflow_id}").json()
        assert workflow_show["is_based_on"][0]["name"] == "nf-core/demo"
        assert workflow_show["is_based_on"][0]["creator"][0]["name"] == "Christopher Hakkaart"

    def test_is_based_on_invalid(self):
        for invalid_work in (
            {"name": "nf-core/demo", "creator": "not a list"},
            {"url": "https://github.com/nf-core/demo"},
        ):
            base_workflow_json = json.loads(workflow_str)
            base_workflow_json["is_based_on"] = [invalid_work]
            workflow_with_metadata_str = json.dumps(base_workflow_json)
            base64_url = "base64://" + base64.b64encode(workflow_with_metadata_str.encode("utf-8")).decode("utf-8")
            response = self._post("workflows", data={"archive_source": base64_url})
            self._assert_status_code_is(response, 400)
            self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"])

    def test_readme_too_large(self):
        big_but_valid_readme = "READ_" * 3999
        too_big_readme = "READ_" * 4001
        base_workflow_json = json.loads(workflow_str)
        logo_url = "https://galaxyproject.org/images/galaxy_logo_hub_white.svg"
        help = "This is my instruction for the workflow!"
        base_workflow_json["readme"] = too_big_readme
        base_workflow_json["logo_url"] = logo_url
        base_workflow_json["help"] = help
        workflow_with_metadata_str = json.dumps(base_workflow_json)
        base64_url = "base64://" + base64.b64encode(workflow_with_metadata_str.encode("utf-8")).decode("utf-8")
        response = self._post("workflows", data={"archive_source": base64_url})
        self._assert_status_code_is(response, 400)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"])

        base_workflow_json["readme"] = big_but_valid_readme
        workflow_with_metadata_str = json.dumps(base_workflow_json)
        base64_url = "base64://" + base64.b64encode(workflow_with_metadata_str.encode("utf-8")).decode("utf-8")
        response = self._post("workflows", data={"archive_source": base64_url})
        response.raise_for_status()
        workflow_id = response.json()["id"]
        workflow = self._download_workflow(workflow_id)
        assert workflow["readme"] == big_but_valid_readme

    @skip_if_dockstore_down
    def test_trs_import(self):
        trs_payload = {
            "archive_source": "trs_tool",
            "trs_server": "dockstore",
            "trs_tool_id": "#workflow/github.com/jmchilton/galaxy-workflow-dockstore-example-1/mycoolworkflow",
            "trs_version_id": "master",
        }
        response = self._post("workflows", data=trs_payload)
        response.raise_for_status()
        workflow_id = response.json()["id"]
        original_workflow = self._download_workflow(workflow_id)
        assert "Test Workflow" in original_workflow["name"]
        assert original_workflow.get("source_metadata").get("trs_tool_id") == trs_payload["trs_tool_id"]
        assert original_workflow.get("source_metadata").get("trs_version_id") == trs_payload["trs_version_id"]
        assert original_workflow.get("source_metadata").get("trs_server") == "dockstore"

        # refactor workflow and check that the trs id is removed
        actions = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "new_label"},
        ]
        self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactored_workflow = self._download_workflow(workflow_id)
        assert refactored_workflow.get("source_metadata") is None

        # reupload original_workflow and check that the trs id is removed
        reuploaded_workflow_id = self.workflow_populator.create_workflow(original_workflow)
        reuploaded_workflow = self._download_workflow(reuploaded_workflow_id)
        assert reuploaded_workflow.get("source_metadata") is None

    @skip_if_dockstore_down
    def test_trs_import_from_dockstore_trs_url(self):
        trs_payload = {
            "archive_source": "trs_tool",
            "trs_url": "https://dockstore.org/api/ga4gh/trs/v2/tools/"
            "%23workflow%2Fgithub.com%2Fjmchilton%2Fgalaxy-workflow-dockstore-example-1%2Fmycoolworkflow/"
            "versions/master",
        }
        response = self._post("workflows", data=trs_payload)
        response.raise_for_status()
        workflow_id = response.json()["id"]
        original_workflow = self._download_workflow(workflow_id)
        assert "Test Workflow" in original_workflow["name"]
        assert (
            original_workflow.get("source_metadata").get("trs_tool_id")
            == "#workflow/github.com/jmchilton/galaxy-workflow-dockstore-example-1/mycoolworkflow"
        )
        assert original_workflow.get("source_metadata").get("trs_version_id") == "master"
        assert not original_workflow.get("source_metadata").get("trs_server")
        assert original_workflow.get("source_metadata").get("trs_url") == (
            "https://dockstore.org/api/ga4gh/trs/v2/tools/"
            "%23workflow%2Fgithub.com%2Fjmchilton%2Fgalaxy-workflow-dockstore-example-1%2Fmycoolworkflow/"
            "versions/master"
        )

        # refactor workflow and check that the trs id is removed
        actions = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "new_label"},
        ]
        self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactored_workflow = self._download_workflow(workflow_id)
        assert refactored_workflow.get("source_metadata") is None

        # reupload original_workflow and check that the trs id is removed
        reuploaded_workflow_id = self.workflow_populator.create_workflow(original_workflow)
        reuploaded_workflow = self._download_workflow(reuploaded_workflow_id)
        assert reuploaded_workflow.get("source_metadata") is None

    @skip_if_workflowhub_down
    def test_trs_import_from_workflowhub_trs_url(self):
        trs_payload = {
            "archive_source": "trs_tool",
            "trs_url": "https://workflowhub.eu/ga4gh/trs/v2/tools/109/versions/5",
        }
        response = self._post("workflows", data=trs_payload)
        response.raise_for_status()
        workflow_id = response.json()["id"]
        original_workflow = self._download_workflow(workflow_id)
        assert "COVID-19: variation analysis reporting" in original_workflow["name"]
        assert original_workflow.get("source_metadata").get("trs_tool_id") == "109"
        assert original_workflow.get("source_metadata").get("trs_version_id") == "5"
        assert not original_workflow.get("source_metadata").get("trs_server")
        assert (
            original_workflow.get("source_metadata").get("trs_url")
            == "https://workflowhub.eu/ga4gh/trs/v2/tools/109/versions/5"
        )

        # refactor workflow and check that the trs id is removed
        actions = [
            {"action_type": "update_step_label", "step": {"order_index": 0}, "label": "new_label"},
        ]
        self.workflow_populator.refactor_workflow(workflow_id, actions)
        refactored_workflow = self._download_workflow(workflow_id)
        assert refactored_workflow.get("source_metadata") is None

        # reupload original_workflow and check that the trs id is removed
        reuploaded_workflow_id = self.workflow_populator.create_workflow(original_workflow)
        reuploaded_workflow = self._download_workflow(reuploaded_workflow_id)
        assert reuploaded_workflow.get("source_metadata") is None

    @staticmethod
    def _build_outer_ga_workflow(subworkflow_step_props: dict, input_name: str = "WorkflowInput1") -> dict:
        """Build a .ga outer workflow with a data input connected to a subworkflow step."""
        return {
            "a_galaxy_workflow": "true",
            "format-version": "0.1",
            "name": "Outer Workflow",
            "annotation": "",
            "steps": {
                "0": {
                    "type": "data_input",
                    "id": 0,
                    "tool_id": None,
                    "tool_version": None,
                    "tool_state": json.dumps({"name": "outer_input"}),
                    "input_connections": {},
                    "inputs": [{"name": "outer_input", "description": ""}],
                    "outputs": [],
                    "annotation": "",
                },
                "1": {
                    "type": "subworkflow",
                    "id": 1,
                    "input_connections": {input_name: {"id": 0, "output_name": "output"}},
                    "annotation": "",
                    **subworkflow_step_props,
                },
            },
        }

    @staticmethod
    def _get_subworkflow_step(workflow: dict) -> dict:
        """Find and return the subworkflow step dict from a downloaded workflow."""
        for step in workflow["steps"].values():
            if step["type"] == "subworkflow":
                return step
        raise AssertionError("No subworkflow step found in downloaded workflow")

    @staticmethod
    def _get_subworkflow_dict(workflow: dict) -> dict:
        """Find the subworkflow step in a downloaded workflow and return its embedded subworkflow dict."""
        for step in workflow["steps"].values():
            if step["type"] == "subworkflow":
                return step["subworkflow"]
        raise AssertionError("No subworkflow step found in downloaded workflow")

    def test_import_refuses_subworkflow_url_with_other_scheme(self):
        outer_workflow = self._build_outer_ga_workflow(
            {"content_source": "url", "content_id": "gxfiles://posix/inner.ga"}
        )
        response = self.workflow_populator.create_workflow_response(outer_workflow)
        self._assert_status_code_is(response, 400)
        assert "is not an http or https URL" in response.json()["err_msg"]

    def test_import_ga_workflow_with_url_subworkflow(self):
        """Test importing a .ga workflow where a subworkflow is referenced via a base64:// URL."""
        inner_workflow = self.workflow_populator.load_workflow("inner_workflow")
        base64_url = "base64://" + base64.b64encode(json.dumps(inner_workflow).encode()).decode()
        outer_workflow = self._build_outer_ga_workflow({"content_source": "url", "content_id": base64_url})
        workflow_id = self.workflow_populator.create_workflow(outer_workflow)
        workflow = self._download_workflow(workflow_id)
        subworkflow = self._get_subworkflow_dict(workflow)
        assert subworkflow["name"] == "inner_workflow"
        assert subworkflow.get("source_metadata") == {"url": base64_url}

    def test_import_gxformat2_workflow_with_url_subworkflow(self):
        """Test importing a gxformat2 workflow where a subworkflow is referenced via a base64:// URL."""
        base64_url = "base64://" + base64.b64encode(WORKFLOW_SIMPLE.strip().encode()).decode()
        outer_yaml = f"""
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: nested_workflow/wf_output_1
steps:
  nested_workflow:
    run: "{base64_url}"
    in:
      input1: outer_input
"""
        workflow_id = self._upload_yaml_workflow(outer_yaml)
        workflow = self._download_workflow(workflow_id)
        subworkflow = self._get_subworkflow_dict(workflow)
        assert subworkflow.get("source_metadata") == {"url": base64_url}

    @skip_if_dockstore_down
    @skip_if_github_down
    def test_import_ga_workflow_with_trs_url_subworkflow(self):
        """Test importing a .ga workflow where a subworkflow is referenced via a TRS URL."""
        trs_url = (
            "https://dockstore.org/api/ga4gh/trs/v2/tools/"
            "%23workflow%2Fgithub.com%2Fjmchilton%2Fgalaxy-workflow-dockstore-example-1%2Fmycoolworkflow/"
            "versions/master"
        )
        outer_workflow = self._build_outer_ga_workflow(
            {"content_source": "trs_url", "content_id": trs_url},
            input_name="input1",
        )
        workflow_id = self.workflow_populator.create_workflow(outer_workflow)
        workflow = self._download_workflow(workflow_id)
        subworkflow = self._get_subworkflow_dict(workflow)
        assert "Test Workflow" in subworkflow["name"]
        source_metadata = subworkflow.get("source_metadata")
        assert source_metadata is not None
        assert (
            source_metadata["trs_tool_id"]
            == "#workflow/github.com/jmchilton/galaxy-workflow-dockstore-example-1/mycoolworkflow"
        )
        assert source_metadata["trs_version_id"] == "master"
        assert source_metadata["trs_url"] == trs_url

    @skip_if_dockstore_down
    @skip_if_github_down
    def test_import_ga_workflow_with_trs_id_subworkflow(self):
        """Test importing a .ga workflow where a subworkflow is referenced via TRS server + tool ID + version."""
        outer_workflow = self._build_outer_ga_workflow(
            {
                "content_source": "trs_id",
                "trs_server": "dockstore",
                "trs_tool_id": "#workflow/github.com/jmchilton/galaxy-workflow-dockstore-example-1/mycoolworkflow",
                "trs_version_id": "master",
            },
            input_name="input1",
        )
        workflow_id = self.workflow_populator.create_workflow(outer_workflow)
        workflow = self._download_workflow(workflow_id)
        subworkflow = self._get_subworkflow_dict(workflow)
        assert "Test Workflow" in subworkflow["name"]
        source_metadata = subworkflow.get("source_metadata")
        assert source_metadata is not None
        assert (
            source_metadata["trs_tool_id"]
            == "#workflow/github.com/jmchilton/galaxy-workflow-dockstore-example-1/mycoolworkflow"
        )
        assert source_metadata["trs_version_id"] == "master"

    def test_download_preserves_url_subworkflow_link(self):
        """Test that downloading with preserve_external_subworkflow_links emits content_source/content_id."""
        inner_workflow = self.workflow_populator.load_workflow("inner_workflow")
        base64_url = "base64://" + base64.b64encode(json.dumps(inner_workflow).encode()).decode()
        outer_workflow = self._build_outer_ga_workflow({"content_source": "url", "content_id": base64_url})
        workflow_id = self.workflow_populator.create_workflow(outer_workflow)
        # Default download embeds the subworkflow
        default_download = self._download_workflow(workflow_id)
        subworkflow = self._get_subworkflow_dict(default_download)
        assert "subworkflow" not in self._get_subworkflow_step(default_download).get("content_source", "")
        assert subworkflow["name"] == "inner_workflow"
        # Download with preserved links emits content_source/content_id
        preserved = self._download_workflow(workflow_id, preserve_external_subworkflow_links=True)
        step = self._get_subworkflow_step(preserved)
        assert step["content_source"] == "url"
        assert step["content_id"] == base64_url
        assert "subworkflow" not in step

    def test_modified_subworkflow_not_preserved_as_link(self):
        """After updating a subworkflow the external link is lost and content is embedded verbatim."""
        inner_workflow = self.workflow_populator.load_workflow("inner_workflow")
        base64_url = "base64://" + base64.b64encode(json.dumps(inner_workflow).encode()).decode()
        outer_workflow = self._build_outer_ga_workflow({"content_source": "url", "content_id": base64_url})
        workflow_id = self.workflow_populator.create_workflow(outer_workflow)
        # Before modification, preserved links work
        preserved = self._download_workflow(workflow_id, preserve_external_subworkflow_links=True)
        step = self._get_subworkflow_step(preserved)
        assert step["content_source"] == "url"
        # Download full workflow with embedded subworkflow, modify it, re-upload as new workflow.
        # This simulates what happens when a user edits and saves: the subworkflow is rebuilt
        # from the embedded dict and loses its source_metadata.
        full_download = self._download_workflow(workflow_id)
        subworkflow = self._get_subworkflow_dict(full_download)
        subworkflow["name"] = "Modified Inner Workflow"
        modified_id = self.workflow_populator.create_workflow(full_download)
        # After modification, preserved links option still embeds verbatim
        after_update = self._download_workflow(modified_id, preserve_external_subworkflow_links=True)
        step = self._get_subworkflow_step(after_update)
        assert "content_source" not in step
        assert "subworkflow" in step
        assert step["subworkflow"]["name"] == "Modified Inner Workflow"
        assert step["subworkflow"].get("source_metadata") is None

    def test_roundtrip_ga_workflow_with_url_subworkflow(self):
        """Import .ga with URL subworkflow, download with preserved links, re-import, verify."""
        inner_workflow = self.workflow_populator.load_workflow("inner_workflow")
        base64_url = "base64://" + base64.b64encode(json.dumps(inner_workflow).encode()).decode()
        outer_workflow = self._build_outer_ga_workflow({"content_source": "url", "content_id": base64_url})
        workflow_id = self.workflow_populator.create_workflow(outer_workflow)
        # Download with preserved external links
        exported = self._download_workflow(workflow_id, preserve_external_subworkflow_links=True)
        # Re-import the exported workflow
        reimported_id = self.workflow_populator.create_workflow(exported)
        reimported = self._download_workflow(reimported_id)
        subworkflow = self._get_subworkflow_dict(reimported)
        assert subworkflow["name"] == "inner_workflow"
        assert subworkflow.get("source_metadata") == {"url": base64_url}

    def test_roundtrip_format2_workflow_with_url_subworkflow(self):
        """Import gxformat2 with URL subworkflow, download format2 with preserved links, re-import, verify."""
        base64_url = "base64://" + base64.b64encode(WORKFLOW_SIMPLE.strip().encode()).decode()
        outer_yaml = f"""
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: nested_workflow/wf_output_1
steps:
  nested_workflow:
    run: "{base64_url}"
    in:
      input1: outer_input
"""
        workflow_id = self._upload_yaml_workflow(outer_yaml)
        # Download as format2 with preserved links
        exported = self._download_workflow(
            workflow_id,
            style="format2",
            preserve_external_subworkflow_links=True,
        )
        nested_step = exported["steps"]["nested_workflow"]
        assert nested_step["run"] == base64_url
        # Re-import the exported format2 workflow
        reimported_id = self._upload_yaml_workflow(exported)
        reimported = self._download_workflow(reimported_id)
        subworkflow = self._get_subworkflow_dict(reimported)
        assert subworkflow.get("source_metadata") == {"url": base64_url}

    def test_anonymous_published(self):
        def anonymous_published_workflows(explicit_query_parameter):
            if explicit_query_parameter:
                index_url = "workflows?show_published=True"
            else:
                index_url = "workflows"
            workflows_url = self._api_url(index_url)
            response = get(workflows_url)
            response.raise_for_status()
            return response.json()

        workflow_name = f"test published example {uuid4()}"
        names = [w["name"] for w in anonymous_published_workflows(True)]
        assert workflow_name not in names
        workflow_id = self.workflow_populator.simple_workflow(workflow_name, publish=True)

        for explicit_query_parameter in [True, False]:
            workflow_index = anonymous_published_workflows(explicit_query_parameter)
            names = [w["name"] for w in workflow_index]
            assert workflow_name in names
            ids = [w["id"] for w in workflow_index]
            assert workflow_id in ids

    def test_anonymous_search_bookmarked(self):
        with self._different_user(anon=True):
            response = self._get("workflows?show_published=true&search=is:bookmarked")
            self._assert_status_code_is(response, 400)

    def test_anonymous_search_shared_with_me(self):
        with self._different_user(anon=True):
            response = self._get("workflows?show_shared=true&search=is:shared_with_me")
            self._assert_status_code_is(response, 400)

    def test_curated_disabled_by_default(self):
        # The API test suite runs with curated_workflows_source="off", so this smoke-tests
        # route registration without any chance of a catalog download. A 400 here instead of
        # a 403 would mean /api/workflows/{workflow_id} shadowed the route and Galaxy tried
        # to decode the literal "curated" as an encoded id. Behaviour with the feature on is
        # covered by test/integration/test_curated_workflows.py.
        response = self._get("workflows/curated")
        self._assert_status_code_is(response, 403)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["CONFIG_DOES_NOT_ALLOW"])

    def test_curated_rejects_out_of_range_limit(self):
        # Rejected during request validation, before the handler and independently of
        # whether the feature is enabled -- so this pins the route's own parameter contract.
        response = self._get("workflows/curated", data={"limit": 0})
        self._assert_status_code_is(response, 400)
        assert "limit" in response.json()["err_msg"]

    def test_curated_anonymous_reaches_the_endpoint(self):
        # Discovery for logged-out users is the point of the tab, so the route must not be
        # gated on authentication -- it fails on config, not on a missing API key.
        with self._different_user(anon=True):
            response = self._get("workflows/curated")
            self._assert_status_code_is(response, 403)
            self._assert_error_code_is(response, error_codes.error_codes_by_name["CONFIG_DOES_NOT_ALLOW"])

    def test_import_published(self):
        workflow_id = self.workflow_populator.simple_workflow("test_import_published", publish=True)
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id, deprecated_route=True)
            self._assert_status_code_is(other_import_response, 200)
            self._assert_user_has_workflow_with_name("imported: test_import_published")

    def test_import_published_api(self):
        workflow_id = self.workflow_populator.simple_workflow("test_import_published", publish=True)
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id, deprecated_route=False)
            self._assert_status_code_is(other_import_response, 200)
            workflow = self._download_workflow(other_import_response.json()["id"])
            assert workflow["steps"]["2"]["tool_version"] == "1.0.0"

    def test_import_published_preserves_metadata(self):
        name = "test_import_published_preserves_metadata"
        readme = "This is the body of my readme..."
        help = "This is my instruction for the workflow!"
        logo_url = "https://galaxyproject.org/images/galaxy_logo_hub_white.svg"
        doi = ["doi:10.1000/1"]
        workflow_object = self.workflow_populator.load_workflow(name=name)
        workflow_object["license"] = "AAL"
        workflow_object["readme"] = readme
        workflow_object["help"] = help
        workflow_object["logo_url"] = logo_url
        workflow_object["doi"] = doi
        workflow_object["is_based_on"] = IS_BASED_ON
        workflow_id = self.workflow_populator.create_workflow(workflow_object, publish=True)

        with self._different_user():
            import_response = self.__import_workflow(workflow_id, deprecated_route=False)
            self._assert_status_code_is(import_response, 200)
            # Importing a shared workflow copies it; the copy must not drop metadata.
            imported_workflow = self._download_workflow(import_response.json()["id"])
            assert imported_workflow["license"] == "AAL"
            assert imported_workflow["readme"] == readme
            assert imported_workflow["help"] == help
            assert imported_workflow["logo_url"] == logo_url
            assert imported_workflow["doi"] == doi
            assert imported_workflow["is_based_on"] == IS_BASED_ON

    def test_export(self):
        uploaded_workflow_id = self.workflow_populator.simple_workflow("test_for_export")
        downloaded_workflow = self._download_workflow(uploaded_workflow_id)
        assert downloaded_workflow["name"] == "test_for_export"
        steps = downloaded_workflow["steps"]
        assert len(steps) == 3
        assert "0" in steps
        first_step = steps["0"]
        self._assert_has_keys(first_step, "inputs", "outputs")
        inputs = first_step["inputs"]
        assert len(inputs) > 0, first_step
        first_input = inputs[0]
        assert first_input["name"] == "WorkflowInput1"
        assert first_input["description"] == "input1 description"
        self._assert_has_keys(downloaded_workflow, "a_galaxy_workflow", "format-version", "annotation", "uuid", "steps")
        for step in downloaded_workflow["steps"].values():
            self._assert_has_keys(
                step,
                "id",
                "type",
                "tool_id",
                "tool_version",
                "name",
                "tool_state",
                "annotation",
                "inputs",
                "workflow_outputs",
                "outputs",
            )
            if step["type"] == "tool":
                self._assert_has_keys(step, "post_job_actions")

    def test_export_format2(self):
        uploaded_workflow_id = self.workflow_populator.simple_workflow("test_for_export_format2")
        downloaded_workflow = self._download_workflow(uploaded_workflow_id, style="format2")
        assert downloaded_workflow["class"] == "GalaxyWorkflow"
        # The revision index is not part of the format2 schema, which forbids extra keys.
        assert "version" not in downloaded_workflow

    def test_export_format2_comments(self):
        # Build a native workflow with comments
        workflow = self.workflow_populator.load_workflow("test_comments_format2")
        workflow["comments"] = [
            {
                "id": 0,
                "type": "text",
                "position": [100, 200],
                "size": [200, 50],
                "color": "blue",
                "data": {"text": "Check adapters", "size": 2, "bold": True},
            },
            {
                "id": 1,
                "type": "markdown",
                "position": [300, 50],
                "size": [400, 300],
                "color": "none",
                "data": {"text": "# Preprocessing\nQuality filtering."},
            },
            {
                "id": 2,
                "type": "frame",
                "position": [50, 50],
                "size": [700, 500],
                "color": "green",
                "data": {"title": "Main Steps"},
                "child_steps": [0],
                "child_comments": [0, 1],
            },
            {
                "id": 3,
                "type": "freehand",
                "position": [600, 100],
                "size": [50, 50],
                "color": "red",
                "data": {"thickness": 3, "line": [[610, 110], [620, 120], [630, 130]]},
            },
        ]
        uploaded_workflow_id = self.workflow_populator.create_workflow(workflow)

        # Verify native export preserves comments
        native = self._download_workflow(uploaded_workflow_id)
        assert "comments" in native
        assert len(native["comments"]) == 4
        native_text = [c for c in native["comments"] if c["type"] == "text"][0]
        assert native_text["data"]["text"] == "Check adapters"

        # Verify format2 export converts comments
        fmt2 = self._download_workflow(uploaded_workflow_id, style="format2")
        assert "comments" in fmt2
        comments = fmt2["comments"]
        assert isinstance(comments, list)
        assert len(comments) == 4

        # Text comment: data fields should be flattened to top level
        text_c = [c for c in comments if c["type"] == "text"][0]
        assert text_c["text"] == "Check adapters"
        assert text_c["text_size"] == 2
        assert text_c["bold"] is True
        assert "data" not in text_c

        # Markdown comment
        md_c = [c for c in comments if c["type"] == "markdown"][0]
        assert "# Preprocessing" in md_c["text"]

        # Frame: child_steps/child_comments renamed to contains_steps/contains_comments
        frame_c = [c for c in comments if c["type"] == "frame"][0]
        assert frame_c["title"] == "Main Steps"
        assert "contains_steps" in frame_c
        assert "contains_comments" in frame_c
        assert "child_steps" not in frame_c
        assert "child_comments" not in frame_c

        # Freehand
        fh_c = [c for c in comments if c["type"] == "freehand"][0]
        assert fh_c["thickness"] == 3
        assert len(fh_c["line"]) == 3

    def test_export_editor(self):
        uploaded_workflow_id = self.workflow_populator.simple_workflow("test_for_export")
        downloaded_workflow = self._download_workflow(uploaded_workflow_id, style="editor")
        self._assert_has_keys(downloaded_workflow, "name", "steps", "upgrade_messages")
        for step in downloaded_workflow["steps"].values():
            self._assert_has_keys(
                step,
                "id",
                "type",
                "content_id",
                "name",
                "tool_state",
                "tooltip",
                "inputs",
                "outputs",
                "config_form",
                "annotation",
                "post_job_actions",
                "workflow_outputs",
                "uuid",
                "label",
            )

    @skip_without_tool("output_filter_with_input")
    def test_export_editor_filtered_outputs(self):
        template = """
class: GalaxyWorkflow
steps:
  - tool_id: output_filter_with_input
    state:
      produce_out_1: {produce_out_1}
      filter_text_1: {filter_text_1}
      produce_collection: false
      produce_paired_collection: false
"""
        workflow_id = self._upload_yaml_workflow(template.format(produce_out_1="false", filter_text_1="false"))
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        outputs = downloaded_workflow["steps"]["0"]["outputs"]
        assert len(outputs) == 1
        assert outputs[0]["name"] == "out_3"
        workflow_id = self._upload_yaml_workflow(template.format(produce_out_1="true", filter_text_1="false"))
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        outputs = downloaded_workflow["steps"]["0"]["outputs"]
        assert len(outputs) == 2
        assert outputs[0]["name"] == "out_1"
        assert outputs[1]["name"] == "out_3"
        workflow_id = self._upload_yaml_workflow(template.format(produce_out_1="true", filter_text_1="foo"))
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        outputs = downloaded_workflow["steps"]["0"]["outputs"]
        assert len(outputs) == 3
        assert outputs[0]["name"] == "out_1"
        assert outputs[1]["name"] == "out_2"
        assert outputs[2]["name"] == "out_3"

    @skip_without_tool("output_filter_exception_1")
    def test_export_editor_filtered_outputs_exception_handling(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  - tool_id: output_filter_exception_1
""")
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        outputs = downloaded_workflow["steps"]["0"]["outputs"]
        assert len(outputs) == 2
        assert outputs[0]["name"] == "out_1"
        assert outputs[1]["name"] == "out_2"

    @skip_without_tool("output_filter_select")
    def test_export_editor_filtered_outputs_single_value_multiple_select(self):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OUTPUT_FILTER_SELECT_SINGLE_VALUE)
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        outputs = downloaded_workflow["steps"]["0"]["outputs"]
        assert [output["name"] for output in outputs] == ["AA", "CC"]

    @skip_without_tool("output_filter_select")
    def test_run_filtered_outputs_single_value_multiple_select(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(WORKFLOW_OUTPUT_FILTER_SELECT_SINGLE_VALUE, history_id=history_id, assert_ok=True)
            [job] = self._history_jobs(history_id)
            job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
            assert sorted(job_details["outputs"].keys()) == ["AA", "CC"]

    @skip_without_tool("simple_constructs")
    def test_export_editor_unhashable_multiple_select_value(self):
        # a list holding a dict (e.g. a conditional-shaped value) can never match a select option
        workflow = {
            "a_galaxy_workflow": "true",
            "format-version": "0.1",
            "name": "unhashable select value",
            "annotation": "",
            "steps": {
                "0": {
                    "id": 0,
                    "type": "tool",
                    "tool_id": "simple_constructs",
                    "tool_state": json.dumps({"check_select": [{"value": "x"}]}),
                    "input_connections": {},
                }
            },
        }
        workflow_id = self.workflow_populator.create_workflow(workflow)
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        assert "invalid options" in downloaded_workflow["upgrade_messages"]["0"]["check_select"]

    def test_import_parameter_input_without_parameter_type(self):
        workflow = {
            "a_galaxy_workflow": "true",
            "format-version": "0.1",
            "name": "parameter input without parameter_type",
            "annotation": "",
            "steps": {
                "0": {
                    "id": 0,
                    "type": "parameter_input",
                    "label": "skip",
                    "tool_state": json.dumps({"parameter_definition": {"parameter_type": "boolean"}}),
                    "input_connections": {},
                }
            },
        }
        response = self.workflow_populator.create_workflow_response(workflow)
        self._assert_status_code_is(response, 400)
        assert "parameter_type" in response.json()["err_msg"]

    def test_import_without_annotation(self):
        workflow = {"a_galaxy_workflow": "true", "format-version": "0.1", "name": "no annotation", "steps": {}}
        workflow_id = self.workflow_populator.create_workflow(workflow)
        assert self._download_workflow(workflow_id)["annotation"] == ""

    @skip_without_tool("collection_type_source")
    def test_export_editor_collection_type_source(self):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_LIST_PAIRED_INPUT_TO_TYPE_SOURCE)
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        steps = downloaded_workflow["steps"]
        assert len(steps) == 3
        # Non-subworkflow collection_type_source tools will be handled by the client,
        # so collection_type should be None here.
        assert steps["2"]["outputs"][0]["collection_type"] is None

    @skip_without_tool("collection_type_source")
    def test_export_editor_subworkflow_collection_type_source(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  outer_input: data
steps:
  inner_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input:
          type: collection
          collection_type: "list:paired"
      outputs:
        workflow_output:
          outputSource: collection_type_source/list_output
      steps:
        collection_type_source:
          tool_id: collection_type_source
          in:
            input_collect: inner_input
    in:
      inner_input: outer_input
""")
        downloaded_workflow = self._download_workflow(workflow_id, style="editor")
        steps = downloaded_workflow["steps"]
        assert len(steps) == 2
        assert steps["1"]["type"] == "subworkflow"
        assert steps["1"]["outputs"][0]["collection_type"] == "list:paired"

    def test_import_missing_tool(self):
        workflow = self.workflow_populator.load_workflow_from_resource(name="test_workflow_missing_tool")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        workflow_description = self._show_workflow(workflow_id)
        steps = workflow_description["steps"]
        missing_tool_steps = [v for v in steps.values() if v["tool_id"] == "cat_missing_tool"]
        assert len(missing_tool_steps) == 1

        editor_steps = self._download_workflow(workflow_id, style="editor")["steps"]
        missing_tool_steps = [v for v in editor_steps.values() if v["content_id"] == "cat_missing_tool"]
        assert len(missing_tool_steps) == 1
        assert missing_tool_steps[0]["errors"] == "Tool is not installed"
        assert missing_tool_steps[0]["tool_version"] == "1.0.0"

    def test_import_no_tool_id(self):
        # Import works with missing tools, but not with absent content/tool id.
        workflow = self.workflow_populator.load_workflow_from_resource(name="test_workflow_missing_tool")
        del workflow["steps"]["2"]["tool_id"]
        create_response = self.__test_upload(workflow=workflow, assert_ok=False)
        self._assert_status_code_is(create_response, 400)

    def test_import_export_with_runtime_inputs(self):
        workflow = self.workflow_populator.load_workflow_from_resource(name="test_workflow_with_runtime_input")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        downloaded_workflow = self._download_workflow(workflow_id)
        assert len(downloaded_workflow["steps"]) == 2
        runtime_step = downloaded_workflow["steps"]["1"]
        for runtime_input in runtime_step["inputs"]:
            if runtime_input["name"] == "num_lines":
                break

        assert runtime_input["description"].startswith("runtime parameter for tool")

        tool_state = json.loads(runtime_step["tool_state"])
        assert "num_lines" in tool_state
        self._assert_is_runtime_input(tool_state["num_lines"])

    @skip_without_tool("cat1")
    def test_run_workflow_by_index(self):
        self.__run_cat_workflow(inputs_by="step_index")

    @skip_without_tool("cat1")
    def test_run_workflow_by_uuid(self):
        self.__run_cat_workflow(inputs_by="step_uuid")

    @skip_without_tool("cat1")
    def test_run_workflow_by_uuid_implicitly(self):
        self.__run_cat_workflow(inputs_by="uuid_implicitly")

    @skip_without_tool("cat1")
    def test_run_workflow_by_name(self):
        self.__run_cat_workflow(inputs_by="name")

    @skip_without_tool("cat1")
    def test_run_workflow(self):
        self.__run_cat_workflow(inputs_by="step_id")

    @skip_without_tool("cat1")
    def test_run_workflow_by_deferred_url(self):
        with self.dataset_populator.test_history() as history_id:
            self.__run_cat_workflow(inputs_by="deferred_url", history_id=history_id)
            # it did an upload of the inputs anyway - so this is a 3 is a bit of a hack...
            # TODO fix this.
            input_dataset_details = self.dataset_populator.get_history_dataset_details(history_id, hid=3)
            assert input_dataset_details["state"] == "deferred"

    @skip_without_tool("cat1")
    def test_run_workflow_by_url(self):
        with self.dataset_populator.test_history() as history_id:
            self.__run_cat_workflow(inputs_by="url", history_id=history_id)
            input_dataset_details = self.dataset_populator.get_history_dataset_details(
                history_id, hid=3, assert_ok=False
            )
            assert input_dataset_details["state"] == "ok"

    @skip_without_tool("cat1")
    def test_run_workflow_with_valid_url_hashes(self):
        with self.dataset_populator.test_history() as history_id:
            self.run_workflow_with_valid_hashes(history_id=history_id, content_1="1 2 3", content_2="4 5 6")

    @skip_without_tool("cat1")
    def test_run_workflow_with_valid_url_hashes_cached(self):
        with self.dataset_populator.test_history() as history_id:
            content_1 = uuid4().hex
            content_2 = uuid4().hex
            invocation_1 = self.run_workflow_with_valid_hashes(
                history_id=history_id, content_1=content_1, content_2=content_2, use_cached_job=False
            )
            invocation_2 = self.run_workflow_with_valid_hashes(
                history_id=history_id, content_1=content_1, content_2=content_2, use_cached_job=True
            )
            invocation_1_jobs = self.dataset_populator.invocation_jobs(invocation_1)
            for job in invocation_1_jobs:
                job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
                assert job_details["state"] == "ok"
                assert not job_details["copied_from_job_id"]
            invocation_2_jobs = self.dataset_populator.invocation_jobs(invocation_2)
            for job in invocation_2_jobs:
                job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
                assert job_details["state"] == "ok"
                assert job_details["copied_from_job_id"]

    def run_workflow_with_valid_hashes(
        self, history_id: str, content_1: str, content_2: str, use_cached_job: bool = False
    ):
        workflow = self.workflow_populator.load_workflow(name="test_for_run_invalid_url_hashes")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        input_b64_1 = base64.b64encode(content_1.encode()).decode("utf-8")
        input_b64_2 = base64.b64encode(content_2.encode()).decode("utf-8")
        deferred = False
        hashes_1 = [{"hash_function": "MD5", "hash_value": hashlib.md5(content_1.encode()).hexdigest()}]
        hashes_2 = [{"hash_function": "MD5", "hash_value": hashlib.md5(content_2.encode()).hexdigest()}]
        inputs = {
            "WorkflowInput1": {
                "src": "url",
                "url": f"base64://{input_b64_1}",
                "ext": "txt",
                "deferred": deferred,
                "hashes": hashes_1,
            },
            "WorkflowInput2": {
                "src": "url",
                "url": f"base64://{input_b64_2}",
                "ext": "txt",
                "deferred": deferred,
                "hashes": hashes_2,
            },
        }
        workflow_request = dict(
            history=f"hist_id={history_id}",
            use_cached_job=use_cached_job,
        )
        workflow_request["inputs"] = json.dumps(inputs)
        workflow_request["inputs_by"] = "name"
        invocation_id = self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request).json()[
            "id"
        ]
        self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
        invocation_jobs = self.workflow_populator.get_invocation_jobs(invocation_id)
        for job in invocation_jobs:
            assert job["state"] == "ok"
        return invocation_id

    @skip_without_tool("cat1")
    def test_run_workflow_with_invalid_url_hashes(self):
        with self.dataset_populator.test_history() as history_id:
            workflow = self.workflow_populator.load_workflow(name="test_for_run_invalid_url_hashes")
            workflow_id = self.workflow_populator.create_workflow(workflow)
            input_b64_1 = base64.b64encode(b"1 2 3").decode("utf-8")
            input_b64_2 = base64.b64encode(b"4 5 6").decode("utf-8")
            deferred = False
            hashes = [{"hash_function": "MD5", "hash_value": "abadmd5sumhash"}]
            inputs = {
                "WorkflowInput1": {
                    "src": "url",
                    "url": f"base64://{input_b64_1}",
                    "ext": "txt",
                    "deferred": deferred,
                    "hashes": hashes,
                },
                "WorkflowInput2": {
                    "src": "url",
                    "url": f"base64://{input_b64_2}",
                    "ext": "txt",
                    "deferred": deferred,
                    "hashes": hashes,
                },
            }
            workflow_request = dict(
                history=f"hist_id={history_id}",
            )
            workflow_request["inputs"] = json.dumps(inputs)
            workflow_request["inputs_by"] = "name"
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request, assert_ok=False
            ).json()["id"]
            invocation_details = self._invocation_details(workflow_id, invocation_id)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "dataset_failed"

    @skip_without_tool("cat1")
    def test_run_workflow_with_invalid_url(self):
        with self.dataset_populator.test_history() as history_id:
            workflow = self.workflow_populator.load_workflow(name="test_for_run_invalid_url")
            workflow_id = self.workflow_populator.create_workflow(workflow)
            deferred = False
            inputs = {
                "WorkflowInput1": {
                    "src": "url",
                    "url": "gxfiles://thisurl/doesnt/work",
                    "ext": "txt",
                    "deferred": deferred,
                },
                "WorkflowInput2": {
                    "src": "url",
                    "url": "gxfiles://thisurl/doesnt/work",
                    "ext": "txt",
                    "deferred": deferred,
                },
            }
            workflow_request = dict(
                history=f"hist_id={history_id}",
            )
            workflow_request["inputs"] = json.dumps(inputs)
            workflow_request["inputs_by"] = "name"
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request, assert_ok=False
            ).json()["id"]
            invocation_details = self._invocation_details(workflow_id, invocation_id)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "dataset_failed"

    @skip_without_tool("multi_data_optional")
    def test_run_workflow_with_url_collection(self):
        with self.dataset_populator.test_history() as history_id:
            invocation = self._run_multi_data_workflow(history_id)
            assert invocation["state"] == "completed", invocation
            invocation_jobs = self.workflow_populator.get_invocation_jobs(invocation["id"])
            assert len(invocation_jobs) == 1
            job = invocation_jobs[0]
            assert job["state"] == "ok"
            job = self.dataset_populator.get_job_details(job_id=job["id"], full=True).json()
            assert (
                self.dataset_populator.get_history_dataset_content(
                    history_id=history_id, content_id=job["outputs"]["out1"]["id"]
                ).strip()
                == "1 2 3"
            )

    @skip_without_tool("multi_data_optional")
    def test_run_workflow_with_url_invalid_hash_collection(self):
        with self.dataset_populator.test_history() as history_id:
            invocation = self._run_multi_data_workflow(history_id, invalid_hash=True)
            assert invocation["state"] == "failed", invocation
            assert invocation["state"] == "failed"
            assert len(invocation["messages"]) == 1
            message = invocation["messages"][0]
            assert message["reason"] == "dataset_failed"

    def _run_multi_data_workflow(self, history_id, invalid_hash=False):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: "list"
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input
    """)
        input_b64_1 = base64.b64encode(b"1 2 3").decode("utf-8")
        deferred = False
        hashes_1 = [
            {"hash_function": "MD5", "hash_value": "abcdef" if invalid_hash else "5ba48b6e5a7c4d4930fda256f411e55b"}
        ]
        inputs = {
            "input": {
                "class": "Collection",
                "collection_type": "list",
                "elements": [
                    {
                        "class": "File",
                        "identifier": "my cool element",
                        "url": f"base64://{input_b64_1}",
                        "ext": "txt",
                        "deferred": deferred,
                        "hashes": hashes_1,
                    }
                ],
            },
        }
        workflow_request = dict(
            history=f"hist_id={history_id}",
        )
        workflow_request["inputs"] = json.dumps(inputs)
        workflow_request["inputs_by"] = "name"
        invocation_id = self.workflow_populator.invoke_workflow_and_wait(
            workflow_id, request=workflow_request, assert_ok=not invalid_hash
        ).json()["id"]
        if invalid_hash:
            return self._invocation_details(workflow_id, invocation_id)
        return self.workflow_populator.wait_for_invocation_and_completion(invocation_id)

    @skip_without_tool("collection_paired_default")
    def test_run_workflow_with_url_paired_collection(self):
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: "list:paired"
steps:
  collection_paired_default:
    tool_id: collection_paired_default
    in:
      f1: input
    """)
            forward_b64_1 = base64.b64encode(b"1 2 3").decode("utf-8")
            reverse_b64_2 = base64.b64encode(b"4 5 6").decode("utf-8")
            deferred = False
            hashes_1 = [{"hash_function": "MD5", "hash_value": "5ba48b6e5a7c4d4930fda256f411e55b"}]
            hashes_2 = [{"hash_function": "MD5", "hash_value": "ad0f811416f7ed2deb9122007d649fb0"}]
            inputs = {
                "input": {
                    "class": "Collection",
                    "collection_type": "list:paired",
                    "elements": [
                        {
                            "class": "Collection",
                            "identifier": "my cool pair",
                            "collection_type": "paired",
                            "elements": [
                                {
                                    "class": "File",
                                    "identifier": "forward",
                                    "url": f"base64://{forward_b64_1}",
                                    "ext": "txt",
                                    "deferred": deferred,
                                    "hashes": hashes_1,
                                },
                                {
                                    "class": "File",
                                    "identifier": "reverse",
                                    "url": f"base64://{reverse_b64_2}",
                                    "ext": "txt",
                                    "deferred": deferred,
                                    "hashes": hashes_2,
                                },
                            ],
                        }
                    ],
                },
            }
            workflow_request = dict(
                history=f"hist_id={history_id}",
            )
            workflow_request["inputs"] = json.dumps(inputs)
            workflow_request["inputs_by"] = "name"
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request
            ).json()["id"]
            invocation = self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
            assert invocation["inputs"]["0"]["src"] == "hdca"
            input_hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=invocation["inputs"]["0"]["id"]
            )
            assert input_hdca["collection_type"] == "list:paired"
            invocation_jobs = self.workflow_populator.get_invocation_jobs(invocation_id)
            assert len(invocation_jobs) == 1
            job = invocation_jobs[0]
            assert job["state"] == "ok"
            job = self.dataset_populator.get_job_details(job_id=job["id"], full=True).json()
            hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=job["output_collections"]["out1"]["id"]
            )
            assert hdca["collection_type"] == "list"
            assert hdca["elements"][0]["element_identifier"] == "my cool pair"
            concatenated_output = hdca["elements"][0]["object"]
            assert (
                self.dataset_populator.get_history_dataset_content(
                    history_id=history_id, content_id=concatenated_output["id"]
                ).strip()
                == "1 2 34 5 6"
            )

    @skip_without_tool("implicit_conversion_format_input")
    def test_run_workflow_from_url_with_implicit_conversion_on_collection(self):
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_fastq_gz: data
outputs:
  convert_out:
    outputSource: convert_input/output1
steps:
  convert_input:
    tool_id: implicit_conversion_format_input
    in:
      input1: input_fastq_gz
    """)
            base64_url = self.dataset_populator.base64_url_for_test_file("1.fasta.gz")
            deferred = False
            inputs = {
                "input_fastq_gz": {
                    "src": "url",
                    "url": base64_url,
                    "ext": "fastq.gz",
                    "deferred": deferred,
                },
            }
            workflow_request = dict(
                history=f"hist_id={history_id}",
            )
            workflow_request["inputs"] = json.dumps(inputs)
            workflow_request["inputs_by"] = "name"
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request, assert_ok=False
            ).json()["id"]
            invocation_details = self._invocation_details(workflow_id, invocation_id)
            if "convert_out" not in invocation_details["outputs"]:
                raise AssertionError(f"Expected 'convert_out' in outputs, but it was not found. {invocation_details}")
            convert_out_hda = invocation_details["outputs"]["convert_out"]
            dataset_content = self.dataset_populator.get_history_dataset_content(
                history_id=history_id, content_id=convert_out_hda["id"]
            )
            assert (
                "gtttgccatcttttgctgctctagggaatccagcagctgtcaccatgtaaacaagcccaggctagaccaGTTACCCTCATCATCTTAGCTGATAGCC"
                in dataset_content
            )

    @skip_without_tool("implicit_conversion_format_input")
    def test_run_workflow_from_urls_with_implicit_conversion_on_collection(self):
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_fastq_gz: File
outputs:
  convert_out:
    outputSource: convert_input/output1
steps:
  convert_input:
    tool_id: implicit_conversion_format_input
    in:
      input1: input_fastq_gz
    """)
            base64_url = self.dataset_populator.base64_url_for_test_file("1.fasta.gz")
            deferred = False
            inputs = {
                "input_fastq_gz": {
                    "class": "Collection",
                    "collection_type": "paired",
                    "elements": [
                        {
                            "class": "File",
                            "identifier": "forward",
                            "url": base64_url,
                            "ext": "fastq.gz",
                            "deferred": deferred,
                        },
                        {
                            "class": "File",
                            "identifier": "reverse",
                            "url": base64_url,
                            "ext": "fastq.gz",
                            "deferred": deferred,
                        },
                    ],
                },
            }
            workflow_request = dict(
                history=f"hist_id={history_id}",
            )
            workflow_request["inputs"] = json.dumps(inputs)
            workflow_request["inputs_by"] = "name"
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request, assert_ok=False
            ).json()["id"]
            invocation_details = self._invocation_details(workflow_id, invocation_id)
            if "convert_out" not in invocation_details["output_collections"]:
                raise AssertionError(f"Expected 'convert_out' in outputs, but it was not found. {invocation_details}")
            convert_out_hdca = invocation_details["output_collections"]["convert_out"]
            replaced_hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=convert_out_hdca["id"], assert_ok=True
            )
            forward_hda = replaced_hdca["elements"][0]["object"]
            reverse_hda = replaced_hdca["elements"][1]["object"]
            forward_content = self.dataset_populator.get_history_dataset_content(
                history_id=history_id, content_id=forward_hda["id"]
            )
            reverse_content = self.dataset_populator.get_history_dataset_content(
                history_id=history_id, content_id=reverse_hda["id"]
            )
            assert (
                "gtttgccatcttttgctgctctagggaatccagcagctgtcaccatgtaaacaagcccaggctagaccaGTTACCCTCATCATCTTAGCTGATAGCC"
                in forward_content
            )
            assert (
                "gtttgccatcttttgctgctctagggaatccagcagctgtcaccatgtaaacaagcccaggctagaccaGTTACCCTCATCATCTTAGCTGATAGCC"
                in reverse_content
            )

    def __run_cat_workflow(self, inputs_by, history_id: str | None = None):
        workflow = self.workflow_populator.load_workflow(name="test_for_run")
        workflow["steps"]["0"]["uuid"] = str(uuid4())
        workflow["steps"]["1"]["uuid"] = str(uuid4())
        workflow_request, _, workflow_id = self._setup_workflow_run(
            workflow, inputs_by=inputs_by, history_id=history_id
        )
        invocation_id = self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request).json()[
            "id"
        ]
        self.workflow_populator.wait_for_invocation_and_completion(invocation_id)

    @skip_without_tool("collection_creates_pair")
    def test_workflow_run_output_collections(self) -> None:
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(WORKFLOW_WITH_OUTPUT_COLLECTION, history_id=history_id)
            assert "a\nc\nb\nd\n" == self.dataset_populator.get_history_dataset_content(history_id, hid=0)

    @skip_without_tool("job_properties")
    @skip_without_tool("identifier_multiple_in_conditional")
    def test_workflow_resume_from_failed_step(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  identifier:
    tool_id: identifier_multiple_in_conditional
    state:
      outer_cond:
        cond_param_outer: true
        inner_cond:
          cond_param_inner: true
          input1:
            $link: 0/out_file1
    thedata: null
  cat:
    tool_id: cat1
    in:
      input1: identifier/output1
      queries_0|input2: identifier/output1
""")
        with self.dataset_populator.test_history() as history_id:
            invocation_response = self.workflow_populator.invoke_workflow(workflow_id, history_id=history_id)
            invocation_id = invocation_response.json()["id"]
            self.workflow_populator.wait_for_workflow(workflow_id, invocation_id, history_id, assert_ok=False)
            failed_dataset_one = self.dataset_populator.get_history_dataset_details(
                history_id, hid=1, wait=True, assert_ok=False
            )
            assert failed_dataset_one["state"] == "error", failed_dataset_one
            paused_dataset = self.dataset_populator.get_history_dataset_details(
                history_id, hid=5, wait=True, assert_ok=False
            )
            assert paused_dataset["state"] == "paused", paused_dataset
            inputs = {"thebool": "false", "failbool": "false", "rerun_remap_job_id": failed_dataset_one["creating_job"]}
            self.dataset_populator.run_tool(
                tool_id="job_properties",
                inputs=inputs,
                history_id=history_id,
            )
            unpaused_dataset_1 = self.dataset_populator.get_history_dataset_details(
                history_id, hid=5, wait=True, assert_ok=False
            )
            assert unpaused_dataset_1["state"] == "ok"
            self.dataset_populator.wait_for_history(history_id, assert_ok=False)
            unpaused_dataset_2 = self.dataset_populator.get_history_dataset_details(
                history_id, hid=6, wait=True, assert_ok=False
            )
            assert unpaused_dataset_2["state"] == "ok"

    @skip_without_tool("job_properties")
    @skip_without_tool("collection_creates_list")
    def test_workflow_resume_from_failed_step_with_hdca_input(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  list_in_list_out:
    tool_id: collection_creates_list
    in:
      input1: job_props/list_output
  identifier:
    tool_id: identifier_collection
    in:
      input1: list_in_list_out/list_output
""")
        with self.dataset_populator.test_history() as history_id:
            invocation_id = self.__invoke_workflow(workflow_id, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id, workflow_id, invocation_id, assert_ok=False
            )
            failed_dataset_one = self.dataset_populator.get_history_dataset_details(
                history_id, hid=1, wait=True, assert_ok=False
            )
            assert failed_dataset_one["state"] == "error", failed_dataset_one
            paused_colletion = self.dataset_populator.get_history_collection_details(
                history_id, hid=7, wait=True, assert_ok=False
            )
            first_paused_element = paused_colletion["elements"][0]["object"]
            assert first_paused_element["state"] == "paused", first_paused_element
            dependent_dataset = self.dataset_populator.get_history_dataset_details(
                history_id, hid=8, wait=True, assert_ok=False
            )
            assert dependent_dataset["state"] == "paused"
            inputs = {"thebool": "false", "failbool": "false", "rerun_remap_job_id": failed_dataset_one["creating_job"]}
            self.dataset_populator.run_tool(
                tool_id="job_properties",
                inputs=inputs,
                history_id=history_id,
            )
            paused_colletion = self.dataset_populator.get_history_collection_details(
                history_id, hid=7, wait=True, assert_ok=False
            )
            first_paused_element = paused_colletion["elements"][0]["object"]
            assert first_paused_element["state"] == "ok"
            self.dataset_populator.wait_for_history(history_id, assert_ok=False)
            dependent_dataset = self.dataset_populator.get_history_dataset_details(
                history_id, hid=8, wait=True, assert_ok=False
            )
            assert dependent_dataset["name"].startswith("identifier_collection")
            assert dependent_dataset["state"] == "ok"

    @skip_without_tool("fail_identifier")
    @skip_without_tool("identifier_collection")
    def test_workflow_resume_with_mapped_over_input(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input_datasets: collection
steps:
  fail_identifier_1:
    tool_id: fail_identifier
    state:
      failbool: true
    in:
      input1: input_datasets
  identifier:
    tool_id: identifier_collection
    in:
      input1: fail_identifier_1/out_file1
test_data:
  input_datasets:
    collection_type: list
    elements:
      - identifier: fail
        value: 1.fastq
        type: File
      - identifier: success
        value: 1.fastq
        type: File
""",
                history_id=history_id,
                assert_ok=True,
                wait=True,
            )
            history_contents = self.dataset_populator._get_contents_request(history_id=history_id).json()
            input_collection = self.dataset_populator.get_history_collection_details(history_id, hid=1, assert_ok=False)
            first_input = input_collection["elements"][0]
            paused_dataset = history_contents[-1]
            failed_dataset = self.dataset_populator.get_history_dataset_details(history_id, hid=5, assert_ok=False)
            assert paused_dataset["state"] == "paused", paused_dataset
            assert failed_dataset["state"] == "error", failed_dataset
            inputs = {
                "input1": {"values": [{"src": "dce", "id": first_input["id"]}]},
                "failbool": "false",
                "rerun_remap_job_id": failed_dataset["creating_job"],
            }
            run_dict = self.dataset_populator.run_tool(
                tool_id="fail_identifier",
                inputs=inputs,
                history_id=history_id,
            )
            unpaused_dataset = self.dataset_populator.get_history_dataset_details(
                history_id, wait=True, assert_ok=False
            )
            assert unpaused_dataset["state"] == "ok"
            contents = self.dataset_populator.get_history_dataset_content(history_id, hid=7, assert_ok=False)
            assert contents.splitlines() == [
                "identifier fail",
                "safe_identifier fail",
                "identifier success",
                "safe_identifier success",
            ], contents
            replaced_hda_id = run_dict["outputs"][0]["id"]
            replaced_hda = self.dataset_populator.get_history_dataset_details(
                history_id, dataset_id=replaced_hda_id, wait=True, assert_ok=False
            )
            assert not replaced_hda["visible"], replaced_hda

    def test_workflow_resume_with_mapped_over_collection_input(self):
        # Test that replacement and resume also works if the failed job re-run works on a input DCE
        with self.dataset_populator.test_history() as history_id:
            job_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input_collection: collection
steps:
- tool_id: collection_creates_list_of_pairs
  state:
    failbool: true
  in:
    input1:
      source: input_collection
- tool_id: collection_creates_list_of_pairs
  state:
    failbool: false
  in:
    input1:
      source: 1/list_output
test_data:
  input_collection:
    collection_type: "list:list:paired"
""",
                history_id=history_id,
                assert_ok=True,
                wait=True,
            )
            invocation = self.workflow_populator.get_invocation(job_summary.invocation_id, step_details=True)
            failed_step = invocation["steps"][1]
            assert failed_step["jobs"][0]["state"] == "error"
            failed_hdca_id = failed_step["output_collections"]["list_output"]["id"]
            failed_hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=failed_hdca_id, assert_ok=False
            )
            assert (
                failed_hdca["elements"][0]["object"]["elements"][0]["object"]["elements"][0]["object"]["state"]
                == "error"
            )
            paused_step = invocation["steps"][2]
            # job not created, input in error state
            assert paused_step["jobs"][0]["state"] == "paused"
            input_hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=job_summary.inputs["input_collection"]["id"], assert_ok=False
            )
            # now re-run errored job
            inputs = {
                "input1": {"values": [{"src": "dce", "id": input_hdca["elements"][0]["id"]}]},
                "failbool": "false",
                "rerun_remap_job_id": failed_step["jobs"][0]["id"],
            }
            run_response = self.dataset_populator.run_tool(
                tool_id="collection_creates_list_of_pairs",
                inputs=inputs,
                history_id=history_id,
            )
            assert not run_response["output_collections"][0]["visible"]
            self.dataset_populator.wait_for_job(paused_step["jobs"][0]["id"])
            invocation = self.workflow_populator.get_invocation(job_summary.invocation_id, step_details=True)
            rerun_step = invocation["steps"][1]
            assert rerun_step["jobs"][0]["state"] == "ok"
            replaced_hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=failed_hdca_id, assert_ok=False
            )
            assert (
                replaced_hdca["elements"][0]["object"]["elements"][0]["object"]["elements"][0]["object"]["state"]
                == "ok"
            )

    @skip_without_tool("multi_data_optional")
    def test_workflow_list_list_multi_data_map_over(self):
        # Test that a list:list is reduced to list with a multiple="true" data input
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_datasets: collection
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input_datasets
""")
        with self.dataset_populator.test_history() as history_id:
            hdca_id = self.dataset_collection_populator.create_list_of_list_in_history(history_id).json()
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {
                "0": self._ds_entry(hdca_id),
            }
            invocation_id = self.__invoke_workflow(workflow_id, inputs=inputs, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
            output_collection = self.dataset_populator.get_history_collection_details(history_id, hid=6)
            assert output_collection["collection_type"] == "list"
            assert output_collection["job_source_type"] == "ImplicitCollectionJobs"

    @skip_without_tool("cat_list")
    @skip_without_tool("collection_creates_pair")
    def test_workflow_run_output_collection_mapping(self):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_WITH_OUTPUT_COLLECTION_MAPPING)
        with self.dataset_populator.test_history() as history_id:
            fetch_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["a\nb\nc\nd\n", "e\nf\ng\nh\n"]
            ).json()
            hdca1 = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {
                "0": self._ds_entry(hdca1),
            }
            invocation_id = self.__invoke_workflow(workflow_id, inputs=inputs, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
            assert "a\nc\nb\nd\ne\ng\nf\nh\n" == self.dataset_populator.get_history_dataset_content(history_id, hid=0)

    @skip_without_tool("cat_list")
    @skip_without_tool("collection_split_on_column")
    def test_workflow_run_dynamic_output_collections(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(WORKFLOW_WITH_DYNAMIC_OUTPUT_COLLECTION, history_id=history_id, assert_ok=True, wait=True)
            details = self.dataset_populator.get_history_dataset_details(history_id, hid=0)
            last_item_hid = details["hid"]
            assert last_item_hid == 7, f"Expected 7 history items, got {last_item_hid}"
            content = self.dataset_populator.get_history_dataset_content(history_id, hid=0)
            assert "10.0\n30.0\n20.0\n40.0\n" == content

    @skip_without_tool("collection_split_on_column")
    @skip_without_tool("min_repeat")
    def test_workflow_run_dynamic_output_collections_2(self):
        # A more advanced output collection workflow, testing regression of
        # https://github.com/galaxyproject/galaxy/issues/776
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  test_input_1: data
  test_input_2: data
  test_input_3: data
steps:
  split_up:
    tool_id: collection_split_on_column
    in:
      input1: test_input_2
  min_repeat:
    tool_id: min_repeat
    in:
      queries_0|input: test_input_1
      queries2_0|input2: split_up/split_output
""")
            hda1 = self.dataset_populator.new_dataset(history_id, content="samp1\t10.0\nsamp2\t20.0\n")
            hda2 = self.dataset_populator.new_dataset(history_id, content="samp1\t20.0\nsamp2\t40.0\n")
            hda3 = self.dataset_populator.new_dataset(history_id, content="samp1\t30.0\nsamp2\t60.0\n")
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {
                "0": self._ds_entry(hda1),
                "1": self._ds_entry(hda2),
                "2": self._ds_entry(hda3),
            }
            invocation_id = self.__invoke_workflow(workflow_id, inputs=inputs, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
            collection_details = self.dataset_populator.get_history_collection_details(history_id, hid=7)
            assert collection_details["populated_state"] == "ok"
            content = self.dataset_populator.get_history_dataset_content(history_id, hid=11)
            assert content.strip() == "samp1\t10.0\nsamp2\t20.0"

    @skip_without_tool("cat")
    @skip_without_tool("collection_split_on_column")
    def test_workflow_run_dynamic_output_collections_3(self):
        # Test a workflow that create a list:list:list followed by a mapping step.
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  text_input1: data
  text_input2: data
steps:
  cat_inputs:
    tool_id: cat1
    in:
      input1: text_input1
      queries_0|input2: text_input2
  split_up_1:
    tool_id: collection_split_on_column
    in:
      input1: cat_inputs/out_file1
  split_up_2:
    tool_id: collection_split_on_column
    in:
      input1: split_up_1/split_output
  cat_output:
    tool_id: cat
    in:
      input1: split_up_2/split_output
""")
            hda1 = self.dataset_populator.new_dataset(history_id, content="samp1\t10.0\nsamp2\t20.0\n")
            hda2 = self.dataset_populator.new_dataset(history_id, content="samp1\t30.0\nsamp2\t40.0\n")
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            inputs = {
                "0": self._ds_entry(hda1),
                "1": self._ds_entry(hda2),
            }
            invocation_id = self.__invoke_workflow(workflow_id, inputs=inputs, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)

    @skip_without_tool("cat1")
    @skip_without_tool("__FLATTEN__")
    def test_workflow_input_tags(self):
        workflow = self.workflow_populator.load_workflow_from_resource(name="test_workflow_with_input_tags")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        downloaded_workflow = self._download_workflow(workflow_id)
        count = 0
        tag_test = ["tag1", "tag2"]
        for step in downloaded_workflow["steps"]:
            current = json.loads(downloaded_workflow["steps"][step]["tool_state"])
            assert current["tag"] == tag_test[count]
            count += 1

    @skip_without_tool("column_param")
    def test_empty_file_data_column_specified(self):
        # Regression test for https://github.com/galaxyproject/galaxy/pull/10981
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """class: GalaxyWorkflow
steps:
  empty_output:
    tool_id: empty_output
    out:
      out_file1:
        change_datatype: tabular
  column_param:
    tool_id: column_param
    in:
      input1: empty_output/out_file1
    state:
      col: 2
      col_names: 2
""",
                history_id=history_id,
            )

    @skip_without_tool("column_param")
    def test_empty_file_data_column_requires_column_number(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
steps:
  empty_output:
    tool_id: empty_output
    outputs:
      out_file1:
        change_datatype: tabular
  column_param:
    tool_id: column_param
    in:
      input1: empty_output/out_file1
    state:
      col: '2;id'
      col_names: 2
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            column_param_job = next(job for job in summary.jobs if job["tool_id"] == "column_param")
            job = self.dataset_populator.get_job_details(column_param_job["id"], full=True).json()
            assert job["state"] == "error"
            assert job["command_line"] is None

    @skip_without_tool("column_param")
    def test_data_column_label_resolved_to_column_number(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  tabular_input: data
steps:
  cat1:
    tool_id: cat1
    in:
      input1: tabular_input
  column_param:
    tool_id: column_param
    in:
      input1: cat1/out_file1
    state:
      col: 1
      col_names: 'c2: B'
""",
                test_data={"tabular_input": {"type": "File", "file_type": "tabular", "content": "A\tB\n1\t2\n"}},
                history_id=history_id,
            )
            column_param_job = next(job for job in summary.jobs if job["tool_id"] == "column_param")
            job = self.dataset_populator.get_job_details(column_param_job["id"], full=True).json()
            assert 'echo "col_names 2" >>' in job["command_line"]

    @skip_without_tool("column_param_list")
    def test_comma_separated_columns(self):
        # Regression test for https://github.com/galaxyproject/galaxy/pull/10981
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """class: GalaxyWorkflow
steps:
  empty_output:
    tool_id: empty_output
    out:
      out_file1:
        change_datatype: tabular
  column_param_list:
    tool_id: column_param_list
    in:
      input1: empty_output/out_file1
    state:
      col: '2,3'
      col_names: 'c2,c3'
""",
                history_id=history_id,
            )

    @skip_without_tool("column_param_list")
    def test_comma_separated_columns_with_trailing_newline(self):
        # Tests that workflows with weird tool state continue to run.
        # In this case the newline may have been added by the workflow editor
        # text field that is used for data_column parameters
        with self.dataset_populator.test_history() as history_id:
            job_summary = self._run_workflow(
                """class: GalaxyWorkflow
steps:
  empty_output:
    tool_id: empty_output
    out:
      out_file1:
        change_datatype: tabular
  column_param_list:
    tool_id: column_param_list
    in:
      input1: empty_output/out_file1
    state:
      col: '2,3\n'
      col_names: '2\n'
""",
                history_id=history_id,
            )
            job = self.dataset_populator.get_job_details(job_summary.jobs[0]["id"], full=True).json()
            assert "col 2,3" in job["command_line"]
            assert 'echo "col_names 2" >>' in job["command_line"]

    @skip_without_tool("column_param")
    def test_runtime_data_column_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow_with_runtime_data_column_parameter(history_id)

    @skip_without_tool("mapper")
    @skip_without_tool("pileup")
    def test_workflow_metadata_validation_0(self):
        # Testing regression of
        # https://github.com/galaxyproject/galaxy/issues/1514
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input_fastqs: collection
  reference: data
steps:
  map_over_mapper:
    tool_id: mapper
    in:
      input1: input_fastqs
      reference: reference
  pileup:
    tool_id: pileup
    in:
      input1: map_over_mapper/out_file1
      reference: reference
test_data:
  input_fastqs:
    collection_type: list
    elements:
      - identifier: samp1
        value: 1.fastq
        type: File
      - identifier: samp2
        value: 1.fastq
        type: File
  reference:
    value: 1.fasta
    type: File
""",
                history_id=history_id,
            )

    def test_run_workflow_pick_value_bam_pja(self):
        # Makes sure that setting metadata on expression tool data outputs
        # doesn't break result evaluation.
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  some_file:
    type: data
steps:
  pick_value:
    tool_id: pick_value
    in:
      style_cond|type_cond|pick_from_0|value:
        source: some_file
    out:
      data_param:
        change_datatype: bam
    tool_state:
      style_cond:
        pick_style: first_or_error
        type_cond:
          param_type: data
          pick_from:
          - value:
            __class__: RuntimeValue
  consume_index:
    tool_id: metadata_bam
    in:
      input_bam: pick_value/data_param
    tool_state:
      ref_names:
        - chr10_random
        - chr11
        - chrM
        - chrX
        - chr16
outputs:
  pick_out:
    outputSource: pick_value/data_param
""",
                test_data="""
some_file:
  value: 3.bam
  file_type: unsorted.bam
  type: File
""",
                history_id=history_id,
            )
        invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
        # Make sure metadata is actually available
        pick_value_hda = invocation_details["outputs"]["pick_out"]
        dataset_details = self.dataset_populator.get_history_dataset_details(
            history_id=history_id, content_id=pick_value_hda["id"]
        )
        assert dataset_details["metadata_reference_names"]
        assert dataset_details["metadata_bam_index"]
        assert dataset_details["file_ext"] == "bam"

    def test_expression_tool_output_in_format_source(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input:
    type: data
steps:
  skip:
    tool_id: cat_data_and_sleep
    in:
      input1: input
    when: $(false)
  pick_larger:
    tool_id: expression_pick_larger_file
    in:
      input1: skip/out_file1
      input2: input
  format_source:
    tool_id: cat_data_and_sleep
    in:
      input1: pick_larger/larger_file
test_data:
  input:
    value: 1.fastqsanger.gz
    type: File
    file_type: fastqsanger.gz
""",
                history_id=history_id,
            )
            self.dataset_populator.wait_for_history(history_id=history_id, assert_ok=True)

    def test_pick_value_first_non_null(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            output_details = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            assert output_details["state"] == "ok"

    def test_pick_value_first_non_null_error_all_null(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                assert_ok=False,
                wait=True,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation["state"] == "failed"

    @skip_without_tool("expression_parse_int")
    @skip_without_tool("expression_forty_two")
    def test_pick_value_runtime_null(self):
        # parseInt yields NaN, serialized as null - pick must wait for it, then fall back.
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
steps:
  runtime_null:
    tool_id: expression_parse_int
    state:
      input1: not a number
  fallback:
    tool_id: expression_forty_two
    state: {}
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: runtime_null/out1
      input_1: fallback/out1
outputs:
  picked:
    outputSource: pick/output
test_data: {}
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            picked_content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            assert picked_content == "42"

    @skip_without_tool("exit_code_from_file")
    @skip_without_tool("__BUILD_LIST__")
    @skip_without_tool("__FILTER_FAILED_DATASETS__")
    def test_pick_value_input_failed(self):
        # Failed is not null - the failed dataset is picked for downstream filters.
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  exit_code:
    type: data
steps:
  branch:
    tool_id: exit_code_from_file
    in:
      input: exit_code
  pick:
    type: pick_value
    state:
      mode: first_or_skip
    in:
      input_0: branch/out_file1
  list:
    tool_id: __BUILD_LIST__
    in:
      datasets_0|input: pick/output
      datasets_1|input: exit_code
    state:
      datasets:
      - id_cond:
          id_select: id
      - id_cond:
          id_select: id
  filter_failed:
    tool_id: __FILTER_FAILED_DATASETS__
    in:
      input: list/output
outputs:
  picked:
    outputSource: pick/output
  filtered:
    outputSource: filter_failed/output
""",
                test_data="""
exit_code:
  content: "1"
  type: File
""",
                history_id=history_id,
                assert_ok=False,
                wait=True,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation["state"] in ("scheduled", "completed"), invocation
            assert invocation["messages"] == [], invocation
            picked = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["picked"]["id"], assert_ok=False
            )
            assert picked["state"] == "error", picked
            filtered = self.dataset_populator.get_history_collection_details(
                history_id,
                content_id=invocation["output_collections"]["filtered"]["id"],
                assert_ok=False,
            )
            assert len(filtered["elements"]) == 1, filtered
            assert filtered["elements"][0]["object"]["state"] == "ok", filtered

    @skip_without_tool("job_properties")
    @skip_without_tool("cat1")
    def test_pick_value_input_paused(self):
        # A paused input is resumable, so pick waits rather than failing.
        workflow_id = self._upload_yaml_workflow("""class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  branch:
    tool_id: cat1
    in:
      input1: job_props/out_file1
  pick:
    type: pick_value
    state:
      mode: first_or_skip
    in:
      input_0: branch/out_file1
outputs:
  picked:
    outputSource: pick/output
""")
        with self.dataset_populator.test_history() as history_id:
            invocation_id = self.workflow_populator.invoke_workflow(workflow_id, history_id=history_id).json()["id"]

            def step_output_id(step_label):
                invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
                invocation_step = next(
                    (step for step in invocation["steps"] if step["workflow_step_label"] == step_label), None
                )
                if invocation_step and (output := invocation_step["outputs"].get("out_file1")):
                    return output["id"]
                return None

            failed_dataset_id = wait_on(lambda: step_output_id("job_props"), "job_props output to be created")
            failed_state = self.dataset_populator.wait_for_dataset(history_id, failed_dataset_id, assert_ok=False)
            assert failed_state == "error", failed_state
            failed_dataset = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=failed_dataset_id, wait=False
            )
            paused_dataset_id = wait_on(lambda: step_output_id("branch"), "branch output to be created")
            paused_state = self.dataset_populator.wait_for_dataset(history_id, paused_dataset_id, assert_ok=False)
            assert paused_state == "paused", paused_state
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            pick_step = next(step for step in invocation["steps"] if step["workflow_step_label"] == "pick")
            assert pick_step["state"] == "new", pick_step
            assert pick_step["outputs"] == {}, pick_step
            self.dataset_populator.run_tool(
                tool_id="job_properties",
                inputs={
                    "thebool": "false",
                    "failbool": "false",
                    "rerun_remap_job_id": failed_dataset["creating_job"],
                },
                history_id=history_id,
            )
            self.workflow_populator.wait_for_workflow(workflow_id, invocation_id, history_id, assert_ok=False)
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            assert invocation["state"] in ("scheduled", "completed"), invocation
            picked = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["picked"]["id"], assert_ok=False
            )
            assert picked["state"] == "ok", picked

    @skip_without_tool("job_properties")
    @skip_without_tool("cat1")
    @skip_without_tool("expression_forty_two")
    def test_pick_value_first_non_null_ignores_paused_later_input(self):
        # A paused input after the picked one must not block the invocation.
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  branch:
    tool_id: cat1
    in:
      input1: job_props/out_file1
  first:
    tool_id: expression_forty_two
    state: {}
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: first/out1
      input_1: branch/out_file1
outputs:
  picked:
    outputSource: pick/output
  paused:
    outputSource: branch/out_file1
test_data: {}
""",
                history_id=history_id,
                assert_ok=False,
                wait=True,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation["state"] in ("scheduled", "completed"), invocation
            paused = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["paused"]["id"], assert_ok=False
            )
            assert paused["state"] == "paused", paused
            picked_content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["picked"]["id"], wait=False
            )
            assert picked_content == "42"

    def test_pick_value_first_or_skip(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  pick:
    type: pick_value
    state:
      mode: first_or_skip
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            output_details = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            assert output_details["state"] == "ok"

    def test_pick_value_first_or_skip_all_null(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  pick:
    type: pick_value
    state:
      mode: first_or_skip
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            output_details = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            assert output_details["extension"] == "expression.json"
            assert output_details["misc_blurb"] == "skipped"

    def test_pick_value_from_filtered_output(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs: []
steps:
  producer:
    tool_id: output_filter
    state:
      produce_out_1: false
      filter_text_1: foo
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: producer/out_1
      input_1: producer/out_2
outputs:
  picked:
    outputSource: pick/output
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id)
            content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            assert content.strip() == "2"

    def test_optional_multiple_input_from_filtered_output(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs: []
steps:
  producer:
    tool_id: output_filter
    state:
      produce_out_1: false
      filter_text_1: foo
  consumer:
    tool_id: multi_data_optional
    in:
      input1:
        - producer/out_1
        - producer/out_2
outputs:
  consumed:
    outputSource: consumer/out1
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id)
            content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["consumed"]["id"]
            )
            assert content.strip() == "2"

    def test_pick_value_the_only_non_null(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  pick:
    type: pick_value
    state:
      mode: the_only_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            output_details = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            assert output_details["state"] == "ok"

    def test_pick_value_the_only_non_null_error_multiple(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  pick:
    type: pick_value
    state:
      mode: the_only_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                assert_ok=False,
                wait=True,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation["state"] == "failed"

    def test_pick_value_all_non_null(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_data:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  branch_b:
    tool_id: cat1
    in:
      input1: input_data
    when: $(true)
  branch_c:
    tool_id: cat1
    in:
      input1: input_data
    when: $(false)
  pick:
    type: pick_value
    state:
      mode: all_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
      input_2: branch_c/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_data:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            output_collection = self.dataset_populator.get_history_collection_details(
                history_id, content_id=invocation["output_collections"]["picked"]["id"]
            )
            assert output_collection["collection_type"] == "list"
            assert len(output_collection["elements"]) == 2

    def test_pick_value_first_non_null_ordering(self):
        """Verify first_non_null picks input_0 over input_1 when both are non-null."""
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_a:
    type: data
  input_b:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_a
    when: $(true)
  branch_b:
    tool_id: cat1
    in:
      input1: input_b
    when: $(true)
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_a:
  value: 1.bed
  type: File
input_b:
  value: 2.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            picked_content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            input_a_content = open(self.test_data_resolver.get_filename("1.bed")).read()
            assert picked_content == input_a_content

    def test_pick_value_first_non_null_ordering_skipped_first(self):
        """Verify first_non_null skips null input_0 and picks input_1."""
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_a:
    type: data
  input_b:
    type: data
steps:
  branch_a:
    tool_id: cat1
    in:
      input1: input_a
    when: $(false)
  branch_b:
    tool_id: cat1
    in:
      input1: input_b
    when: $(true)
  pick:
    type: pick_value
    state:
      mode: first_non_null
    in:
      input_0: branch_a/out_file1
      input_1: branch_b/out_file1
outputs:
  picked:
    outputSource: pick/output
""",
                test_data="""
input_a:
  value: 1.bed
  type: File
input_b:
  value: 2.bed
  type: File
""",
                history_id=history_id,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            picked_content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["picked"]["id"]
            )
            input_b_content = open(self.test_data_resolver.get_filename("2.bed")).read()
            assert picked_content == input_b_content

    @skip_without_tool("color_param")
    def test_run_workflow_non_color_connected_to_color_param(self):
        self._assert_non_color_connection_fails_job("color_param", "color_default")

    @skip_without_tool("color_param_string_method")
    def test_run_workflow_non_color_connected_to_color_param_string_method(self):
        self._assert_non_color_connection_fails_job("color_param_string_method", "color")

    def _assert_non_color_connection_fails_job(self, tool_id: str, param_name: str):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                f"""class: GalaxyWorkflow
inputs:
  color:
    type: text
steps:
  color_param:
    tool_id: {tool_id}
    in:
      {param_name}: color
""",
                test_data="""
color:
  value: "#fff'; id; '"
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            jobs = [job for step in invocation["steps"] for job in step["jobs"]]
            assert len(jobs) == 1
            job = self.dataset_populator.get_job_details(jobs[0]["id"], full=True).json()
            assert job["state"] == "error"
            assert not job["command_line"]

    def test_run_workflow_simple_conditional_step(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_file:
    type: data
steps:
  cat1:
    tool_id: cat1
    in:
      input1: some_file
      should_run: should_run
    when: $(inputs.should_run)
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
should_run:
  value: false
  type: raw
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            for step in invocation_details["steps"]:
                if step["workflow_step_label"] == "cat1":
                    assert sum(1 for j in step["jobs"] if j["state"] == "skipped") == 1

    def test_run_workflow_simple_conditional_step_with_nested_tool_state(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_file:
    type: data
steps:
  nested_tool_state:
    tool_id: identifier_multiple_in_conditional
    state:
      outer_cond:
        cond_param_outer: true
        inner_cond:
          cond_param_inner: true
          input1:
            $link: some_file
    in:
      should_run: should_run
    when: $(inputs.should_run)
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
should_run:
  value: false
  type: raw
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            for step in invocation_details["steps"]:
                if step["workflow_step_label"] == "identifier_multiple_in_conditional":
                    assert sum(1 for j in step["jobs"] if j["state"] == "skipped") == 1

    @skip_without_tool("template_macro_undeclared_name")
    def test_run_workflow_step_state_keys_not_tool_inputs(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
steps:
  macro_tool:
    tool_id: template_macro_undeclared_name
    state:
      declared: declared value
      undeclared: marker
      macro_text: marker
""",
                history_id=history_id,
            )
            output = self.dataset_populator.get_history_dataset_content(history_id)
            assert output.splitlines() == ["text from the template macro", "declared value"]
            job = summary.jobs_for_tool("template_macro_undeclared_name")[0]
            job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
            assert "undeclared" not in job_details["params"]
            assert "macro_text" not in job_details["params"]

    def test_run_workflow_invalid_when_expression(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_file:
    type: data
steps:
  cat1:
    tool_id: cat1
    in:
      input1: some_file
      should_run: should_run
    when: $(:syntaxError:)
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
should_run:
  value: false
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "expression_evaluation_failed"

    def test_run_workflow_fails_when_expression_not_boolean(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_file:
    type: data
steps:
  cat1:
    tool_id: cat1
    in:
      input1: some_file
      should_run: should_run
    when: $("false")
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
should_run:
  value: false
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "when_not_boolean"
            assert message["details"] == "Type is: str"
            assert message["workflow_step_id"] == 2

    def test_run_workflow_fails_when_input_not_connected(self):
        # What the editor saves after "Conditionally skip step?" is turned on and `when` is left unconnected.
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  some_file:
    type: data
steps:
  cat1:
    tool_id: cat1
    in:
      input1: some_file
    when: $(inputs.when)
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "when_not_boolean"
            assert message["details"] == "Type is: NoneType"

    def test_run_format2_workflow_rejects_out_of_range_int_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            error = self._run_jobs(
                """class: GalaxyWorkflow
inputs:
  num:
    type: int
    min: 1
    max: 10
steps: []
""",
                test_data="""
num:
  value: 11
  type: raw
""",
                history_id=history_id,
                client_convert=False,
                wait=False,
                assert_ok=False,
                expected_response=400,
            )
            assert isinstance(error, dict)
            assert error["err_msg"] == "num: Value ('11') must fulfill (1 <= value <= 10)"

    def test_run_format2_workflow_rejects_regex_mismatch_text_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            error = self._run_jobs(
                """class: GalaxyWorkflow
inputs:
  name:
    type: text
    validators:
      - type: regex
        expression: "^[A-Z]+$"
        message: Upper case letters only
steps: []
""",
                test_data="""
name:
  value: lower
  type: raw
""",
                history_id=history_id,
                client_convert=False,
                wait=False,
                assert_ok=False,
                expected_response=400,
            )
            assert isinstance(error, dict)
            assert error["err_msg"] == "name: Upper case letters only"

    def test_run_format2_workflow_rejects_negated_regex_match_text_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            error = self._run_jobs(
                WORKFLOW_NEGATED_REGEX_TEXT_INPUT,
                test_data="""
name:
  value: cow
  type: raw
""",
                history_id=history_id,
                client_convert=False,
                wait=False,
                assert_ok=False,
                expected_response=400,
            )
            assert isinstance(error, dict)
            assert error["err_msg"] == "name: no cows"

    def test_run_format2_workflow_accepts_negated_regex_mismatch_text_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                WORKFLOW_NEGATED_REGEX_TEXT_INPUT,
                test_data="""
name:
  value: horse
  type: raw
""",
                history_id=history_id,
                client_convert=False,
            )

    def test_run_format2_workflow_accepts_valid_int_and_text_parameters(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  num:
    type: int
    min: 1
    max: 10
  name:
    type: text
    validators:
      - type: regex
        expression: "^[A-Z]+$"
        message: Upper case letters only
steps: []
""",
                test_data="""
num:
  value: 5
  type: raw
name:
  value: UPPER
  type: raw
""",
                history_id=history_id,
                client_convert=False,
            )

    def test_run_format2_workflow_min_only_int_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            error = self._run_jobs(
                WORKFLOW_MIN_ONLY_INT_INPUT,
                test_data="""
num:
  value: -1
  type: raw
""",
                history_id=history_id,
                client_convert=False,
                wait=False,
                assert_ok=False,
                expected_response=400,
            )
            assert isinstance(error, dict)
            assert error["err_msg"] == "num: Value ('-1') must fulfill (1 <= value <= +infinity)"
            self._run_workflow(
                WORKFLOW_MIN_ONLY_INT_INPUT,
                test_data="""
num:
  value: 1000
  type: raw
""",
                history_id=history_id,
                client_convert=False,
            )

    def test_export_format2_parameter_input_validators(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """class: GalaxyWorkflow
inputs:
  num:
    type: int
    min: 1
    max: 10
  low:
    type: int
    min: 1
  name:
    type: text
    validators:
      - type: regex
        expression: cow
        negate: true
        message: no cows
steps: []
""",
            client_convert=False,
        )
        inputs = self._download_workflow(workflow_id, style="format2")["inputs"]
        assert inputs["num"]["min"] == 1
        assert inputs["num"]["max"] == 10
        assert inputs["low"]["min"] == 1
        assert "max" not in inputs["low"]
        assert inputs["name"]["validators"] == [
            {"type": "regex", "expression": "cow", "negate": True, "message": "no cows"}
        ]

    def test_run_workflow_subworkflow_conditional_with_simple_mapping_step(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_collection:
    type: data_collection
steps:
  subworkflow:
    run:
      class: GalaxyWorkflow
      inputs:
        some_collection:
          type: data_collection
        should_run:
          type: boolean
      steps:
        a_tool_step:
          tool_id: cat1
          in:
            input1: some_collection
    in:
      some_collection: some_collection
      should_run: should_run
    out:
      inner_out: a_tool_step/out_file1
    when: $(inputs.should_run)
outputs:
  outer_output:
    outputSource: subworkflow/inner_out
""",
                test_data="""
some_collection:
  collection_type: list
  elements:
    - identifier: true
      content: A
    - identifier: false
      content: B
  type: File
should_run:
  value: false
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            subworkflow_invocation_id = invocation_details["steps"][-1]["subworkflow_invocation_id"]
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id="whatever", invocation_id=subworkflow_invocation_id
            )
            invocation_details = self.workflow_populator.get_invocation(subworkflow_invocation_id, step_details=True)
            for step in invocation_details["steps"]:
                if step["workflow_step_label"] == "a_tool_step":
                    assert sum(1 for j in step["jobs"] if j["state"] == "skipped") == 2

    def test_run_workflow_subworkflow_conditional_step(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_file:
    type: data
steps:
  subworkflow:
    run:
      class: GalaxyWorkflow
      inputs:
        some_file:
          type: data
        should_run:
          type: boolean
      steps:
        a_tool_step:
          tool_id: cat1
          in:
            input1: some_file
    in:
      some_file: some_file
      should_run: should_run
    out:
      inner_out: a_tool_step/out_file1
    when: $(inputs.should_run)
outputs:
  outer_output:
    outputSource: subworkflow/inner_out
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
should_run:
  value: false
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            subworkflow_invocation_id = invocation_details["steps"][-1]["subworkflow_invocation_id"]
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id="whatever", invocation_id=subworkflow_invocation_id
            )
            invocation_details = self.workflow_populator.get_invocation(subworkflow_invocation_id, step_details=True)
            for step in invocation_details["steps"]:
                if step["workflow_step_label"] == "a_tool_step":
                    assert sum(1 for j in step["jobs"] if j["state"] == "skipped") == 1

    def test_run_nested_conditional_workflow_steps(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  dataset:
    type: data
  when:
    type: boolean
outputs:
  output:
    outputSource: outer_subworkflow/output
steps:
- label: outer_subworkflow
  when: $(inputs.when)
  in:
    dataset:
      source: dataset
    when:
      source: when
  run:
    class: GalaxyWorkflow
    label: subworkflow cat1
    inputs:
      dataset:
        type: data
    outputs:
      output:
        outputSource: cat1_workflow/output
    steps:
    - label: cat1_workflow
      in:
        dataset:
          source: dataset
      run:
        class: GalaxyWorkflow
        label: cat1
        inputs:
          dataset:
            type: data
        outputs:
          output:
            outputSource: cat1/out_file1
        steps:
        - tool_id: cat1
          label: cat1
          in:
            input1:
              source: dataset
""",
                test_data="""
dataset:
  value: 1.bed
  type: File
when:
  value: false
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            subworkflow_invocation_id = invocation_details["steps"][-1]["subworkflow_invocation_id"]
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id="whatever", invocation_id=subworkflow_invocation_id
            )
            invocation_details = self.workflow_populator.get_invocation(subworkflow_invocation_id, step_details=True)
            subworkflow_invocation_id = invocation_details["steps"][-1]["subworkflow_invocation_id"]
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id="whatever", invocation_id=subworkflow_invocation_id
            )
            invocation_details = self.workflow_populator.get_invocation(subworkflow_invocation_id, step_details=True)
            for step in invocation_details["steps"]:
                if step["workflow_step_label"] == "cat1":
                    assert sum(1 for j in step["jobs"] if j["state"] == "skipped") == 1

    def test_run_workflow_conditional_subworkflow_step_with_hdca_creation(self):
        # Regression test, ensures scheduling proceeds even if a skipped step creates a collection
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs: []
steps:
  conditional_subworkflow_step:
    when: $(false)
    run:
      class: GalaxyWorkflow
      inputs: []
      steps:
        create_collection:
          tool_id: create_input_collection
        flatten_collection:
          tool_id: cat_list
          in:
            input1: create_collection/output
                           """,
                history_id=history_id,
            )

    def test_run_workflow_conditional_step_map_over_expression_tool(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  boolean_input_files: collection
steps:
- label: param_out
  tool_id: param_value_from_file
  in:
     input1: boolean_input_files
  state:
    param_type: boolean
- label: consume_expression_parameter
  tool_id: cat1
  in:
    input1: boolean_input_files
    should_run: param_out/boolean_param
  out:
    out_file1:
      change_datatype: txt
  when: $(inputs.should_run)
test_data:
  boolean_input_files:
    collection_type: list
    elements:
      - identifier: true
        content: true
      - identifier: false
        content: false
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            for step in invocation_details["steps"]:
                if step["workflow_step_label"] == "consume_expression_parameter":
                    skipped_jobs = [j for j in step["jobs"] if j["state"] == "skipped"]
                    assert len(skipped_jobs) == 1
                    # also assert that change_datatype was ignored for null output
                    job_details = self.dataset_populator.get_job_details(skipped_jobs[0]["id"], full=True).json()
                    skipped_hda_id = job_details["outputs"]["out_file1"]["id"]
                    dataset_details = self.dataset_populator.get_history_dataset_details(
                        history_id=history_id, content_id=skipped_hda_id
                    )
                    assert dataset_details["file_ext"] == "expression.json", dataset_details

    def test_run_workflow_conditional_subworkflow_step_map_over_expression_tool(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  boolean_input_files: collection
steps:
  create_list_of_boolean:
    tool_id: param_value_from_file
    in:
       input1: boolean_input_files
    state:
      param_type: boolean
  subworkflow:
    run:
      class: GalaxyWorkflow
      inputs:
        boolean_input_file: data
        should_run: boolean
      steps:
        consume_expression_parameter:
          tool_id: cat1
          in:
            input1: boolean_input_file
          out:
            out_file1:
              change_datatype: txt
      outputs:
        inner_output:
          outputSource: consume_expression_parameter/out_file1
    in:
      boolean_input_file: boolean_input_files
      should_run: create_list_of_boolean/boolean_param
    when: $(inputs.should_run)
outputs:
  outer_output:
    outputSource: subworkflow/inner_output
test_data:
  boolean_input_files:
    collection_type: list
    elements:
      - identifier: true
        content: true
      - identifier: false
        content: false
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert "outer_output" in invocation_details["output_collections"]
            outer_output = invocation_details["output_collections"]["outer_output"]
            outer_hdca = self.dataset_populator.get_history_collection_details(
                history_id, content_id=outer_output["id"]
            )
            assert outer_hdca["job_state_summary"]["all_jobs"] == 2
            assert outer_hdca["job_state_summary"]["ok"] == 1
            assert outer_hdca["job_state_summary"]["skipped"] == 1

    def test_run_workflow_conditional_subworkflow_step_map_over_expression_tool_with_extra_nesting(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                NESTED_WORKFLOW_WITH_CONDITIONAL_SUBWORKFLOW_AND_DISCONNECTED_MAP_OVER_SOURCE,
                test_data="""boolean_input_files:
  collection_type: list
  elements:
    - identifier: true
      content: true
    - identifier: false
      content: false
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            outer_create_nested_id = invocation_details["output_collections"]["outer_create_nested"]["id"]
            outer_create_nested = self.dataset_populator.get_history_collection_details(
                history_id, content_id=outer_create_nested_id
            )
            assert outer_create_nested["job_state_summary"]["all_jobs"] == 2
            assert outer_create_nested["job_state_summary"]["ok"] == 1
            assert outer_create_nested["job_state_summary"]["skipped"] == 1

            for cat1_output in ["outer_output_1", "outer_output_2"]:
                outer_output = invocation_details["output_collections"][cat1_output]
                outer_hdca = self.dataset_populator.get_history_collection_details(
                    history_id, content_id=outer_output["id"]
                )
                # You might expect 12 total jobs, 6 ok and 6 skipped,
                # but because we're not actually running one branch of collection_creates_dynamic_nested
                # there's no input to consume_expression_parameter.
                # It's unclear if that's a problem or not ... probably not a major one,
                # since we keep producing "empty" outer collections, which seems somewhat correct.
                assert outer_hdca["job_state_summary"]["all_jobs"] == 6
                assert outer_hdca["job_state_summary"]["ok"] == 6
                assert outer_hdca["collection_type"] == "list:list:list"
                elements = outer_hdca["elements"]
                assert elements[0]["element_identifier"] == "True"
                assert elements[0]["object"]["element_count"] == 3
                assert elements[1]["element_identifier"] == "False"
                assert elements[1]["object"]["element_count"] == 0

    def test_run_workflow_conditional_subworkflow_step_map_over_expression_tool_with_extra_nesting_skip_all(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                NESTED_WORKFLOW_WITH_CONDITIONAL_SUBWORKFLOW_AND_DISCONNECTED_MAP_OVER_SOURCE,
                test_data="""boolean_input_files:
  collection_type: list
  elements:
    - identifier: false
      content: false
    - identifier: also_false
      content: false
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            outer_create_nested_id = invocation_details["output_collections"]["outer_create_nested"]["id"]
            outer_create_nested = self.dataset_populator.get_history_collection_details(
                history_id, content_id=outer_create_nested_id
            )
            assert outer_create_nested["job_state_summary"]["all_jobs"] == 2
            assert outer_create_nested["job_state_summary"]["skipped"] == 2

            for cat1_output in ["outer_output_1", "outer_output_2"]:
                outer_output = invocation_details["output_collections"][cat1_output]
                outer_hdca = self.dataset_populator.get_history_collection_details(
                    history_id, content_id=outer_output["id"]
                )
                assert outer_hdca["job_state_summary"]["all_jobs"] == 0
                assert outer_hdca["collection_type"] == "list:list:list"

    def test_run_workflow_conditional_step_map_over_expression_tool_pick_value(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  boolean_input_files_1: collection
  boolean_input_files_2: collection
outputs:
  my_output:
    outputSource: pick_value/data_param
steps:
- label: param_out_1
  tool_id: param_value_from_file
  in:
     input1: boolean_input_files_1
  state:
    param_type: boolean
- label: param_out_2
  tool_id: param_value_from_file
  in:
     input1: boolean_input_files_2
  state:
    param_type: boolean
- label: consume_expression_parameter_1
  tool_id: cat1
  in:
    input1: boolean_input_files_1
    should_run: param_out_1/boolean_param
  when: $(inputs.should_run)
- label: consume_expression_parameter_2
  tool_id: cat1
  in:
    input1: boolean_input_files_2
    should_run: param_out_2/boolean_param
  when: $(inputs.should_run)
- label: pick_value
  tool_id: pick_value
  tool_state:
    style_cond:
      __current_case__: 2
      pick_style: first_or_error
      type_cond:
        __current_case__: 4
        param_type: data
        pick_from:
        - __index__: 0
          value:
            __class__: RuntimeValue
        - __index__: 1
          value:
            __class__: RuntimeValue
  in:
    style_cond|type_cond|pick_from_0|value:
      source: consume_expression_parameter_1/out_file1
    style_cond|type_cond|pick_from_1|value:
      source: consume_expression_parameter_2/out_file1
test_data:
  boolean_input_files_1:
    collection_type: list
    elements:
      - identifier: true
        content: true
      - identifier: false
        content: false
  boolean_input_files_2:
    collection_type: list
    elements:
      - identifier: false
        content: false
      - identifier: true
        content: true
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            output_collection_id = invocation_details["output_collections"]["my_output"]["id"]
            hdca_details = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=output_collection_id
            )
            elements = hdca_details["elements"]
            assert len(elements) == 2
            for element in elements:
                content = self.dataset_populator.get_history_dataset_content(
                    history_id, content_id=element["object"]["id"]
                )
                assert content == "True"
            for step in invocation_details["steps"]:
                if step["workflow_step_label"].startswith("consume_expression_parameter_"):
                    assert sum(1 for j in step["jobs"] if j["state"] == "skipped") == 1

    def test_run_subworkflow_simple(self) -> None:
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                WORKFLOW_NESTED_SIMPLE,
                test_data="""
outer_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation_id = summary.invocation_id

            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert (
                content
                == "chrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\nchrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n"
            )
            steps = self.workflow_populator.get_invocation(invocation_id)["steps"]
            assert sum(1 for step in steps if step["subworkflow_invocation_id"] is None) == 3
            subworkflow_invocation_id = [
                step["subworkflow_invocation_id"] for step in steps if step["subworkflow_invocation_id"]
            ][0]
            subworkflow_invocation = self.workflow_populator.get_invocation(subworkflow_invocation_id)
            assert subworkflow_invocation["steps"][0]["workflow_step_label"] == "inner_input"
            assert subworkflow_invocation["steps"][1]["workflow_step_label"] == "random_lines"

    @skip_without_tool("random_lines1")
    def test_run_subworkflow_runtime_parameters(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                WORKFLOW_NESTED_RUNTIME_PARAMETER,
                test_data="""
step_parameters:
  '1':
    '1|num_lines': 2
outer_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )

            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert len([x for x in content.split("\n") if x]) == 2

    @skip_without_tool("cat")
    def test_run_subworkflow_replacement_parameters(self):
        with self.dataset_populator.test_history() as history_id:
            test_data = """
replacement_parameters:
  replaceme: moocow
outer_input:
  value: 1.bed
  type: File
"""
            self._run_jobs(WORKFLOW_NESTED_REPLACEMENT_PARAMETER, test_data=test_data, history_id=history_id)
            details = self.dataset_populator.get_history_dataset_details(history_id)
            assert details["name"] == "moocow suffix"

    @skip_without_tool("cat")
    def test_run_form_replacement_parameters_from_rename(self):
        run_form = self._yaml_workflow_run_form("""
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        rename: "${a} ${b} suffix"
""")
        assert sorted(run_form["steps"][1]["replacement_parameters"]) == ["a", "b"]

    @skip_without_tool("cat")
    def test_run_form_replacement_parameters_ignore_non_rename_actions(self):
        run_form = self._yaml_workflow_run_form("""
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        rename: "${a} suffix"
        add_tags: ["name:${t}"]
        change_datatype: "${d}"
""")
        assert sorted(run_form["steps"][1]["replacement_parameters"]) == ["a"]

    @skip_without_tool("random_lines1")
    def test_run_runtime_parameters_after_pause(self):
        with self.dataset_populator.test_history() as history_id:
            workflow_run_description = f"""{WORKFLOW_RUNTIME_PARAMETER_AFTER_PAUSE}

test_data:
  step_parameters:
    '2':
      'num_lines': 2
  input1:
    value: 1.bed
    type: File
"""
            job_summary = self._run_workflow(workflow_run_description, history_id=history_id, wait=False)
            uploaded_workflow_id, invocation_id = job_summary.workflow_id, job_summary.invocation_id

            # Wait for at least one scheduling step.
            self._wait_for_invocation_non_new(uploaded_workflow_id, invocation_id)

            # Make sure the history didn't enter a failed state in there.
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            # Assert the workflow hasn't finished scheduling, we can be pretty sure we
            # are at the pause step in this case then.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            # Review the paused steps to allow the workflow to continue.
            self.__review_paused_steps(uploaded_workflow_id, invocation_id, order_index=1, action=True)

            # Wait for the workflow to finish and ensure both the invocation
            # and the history are in valid states.
            self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert len([x for x in content.split("\n") if x]) == 2

    def test_run_subworkflow_auto_labels(self):
        def run_test(workflow_text):
            with self.dataset_populator.test_history() as history_id:
                test_data = """
        outer_input:
          value: 1.bed
          type: File
        """
                summary = self._run_workflow(workflow_text, test_data=test_data, history_id=history_id)
                jobs = summary.jobs
                num_jobs = len(jobs)
                assert num_jobs == 2, f"2 jobs expected, got {num_jobs} jobs"

                content = self.dataset_populator.get_history_dataset_content(history_id)
                assert (
                    content
                    == "chrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\nchrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n"
                )

        run_test(NESTED_WORKFLOW_AUTO_LABELS_MODERN_SYNTAX)

    @skip_without_tool("cat")
    def test_workflow_invocation_report_1(self):
        test_data = """
input_1:
  value: 1.bed
  type: File
"""
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input_1: data
outputs:
  output_1:
    outputSource: first_cat/out_file1
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input_1
""",
                test_data=test_data,
                history_id=history_id,
            )
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            report_json = self.workflow_populator.workflow_report_json(workflow_id, invocation_id)
            assert "markdown" in report_json
            self._assert_has_keys(report_json, "markdown", "render_format")
            assert report_json["render_format"] == "markdown"
            markdown_content = report_json["markdown"]
            assert "## Workflow Outputs" in markdown_content
            assert "## Workflow Inputs" in markdown_content
            assert "## About This Report" not in markdown_content
            with self._different_user():
                exception_raised = False
                try:
                    self.workflow_populator.workflow_report_json(workflow_id, invocation_id)
                except AssertionError as e:
                    if "Request status code (403)" in str(e):
                        exception_raised = True
            assert exception_raised, "Expected workflow report request to fail, but it didn't"
            self.dataset_populator.make_public(history_id)
            self.workflow_populator.make_public(workflow_id)
            with self._different_user():
                self.workflow_populator.workflow_report_json(workflow_id, invocation_id)

    @skip_without_tool("cat")
    def test_workflow_invocation_report_custom(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                WORKFLOW_WITH_CUSTOM_REPORT_1, test_data=WORKFLOW_WITH_CUSTOM_REPORT_1_TEST_DATA, history_id=history_id
            )
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            downloaded_workflow = self._download_workflow(workflow_id)
            assert "report" in downloaded_workflow
            report_config = downloaded_workflow["report"]
            assert "markdown" in report_config
            report_json = self.workflow_populator.workflow_report_json(workflow_id, invocation_id)
            assert "markdown" in report_json, f"markdown not in report json {report_json}"
            self._assert_has_keys(report_json, "markdown", "render_format")
            assert report_json["render_format"] == "markdown"
            markdown_content = report_json["markdown"]
            assert "## Workflow Outputs" in markdown_content
            assert "\n```galaxy\nhistory_dataset_display(invocation_id=" in markdown_content
            assert "## Workflow Inputs" in markdown_content
            assert "## About This Report" in markdown_content

    @skip_without_tool("cat")
    def test_workflow_invocation_report_keeps_inline_output_labels(self):
        test_data = {"image_input": {"value": "454Score.png", "type": "File", "file_type": "png"}}
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(WORKFLOW_WITH_IMAGES_IN_REPORT, test_data=test_data, history_id=history_id)
            report_response = self._get(f"invocations/{summary.invocation_id}/report")
            self._assert_status_code_is(report_response, 200)
            markdown_content = report_response.json()["markdown"]
            assert "| First Image | ${galaxy history_dataset_as_image(" in markdown_content
            assert "output=output_image)} |" in markdown_content

    @skip_without_tool("cat")
    def test_workflow_invocation_report_invalid_hdca_id(self):
        """Test that an invalid HDCA id is reported in errors."""
        workflow_with_unknown_directive = """
class: GalaxyWorkflow
name: Workflow With Unknown Directive
inputs:
  input_1: data
outputs:
  output_1:
    outputSource: first_cat/out_file1
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input_1
report:
  markdown: |
    ## Test Report

    ```galaxy
    history_dataset_collection_display(history_dataset_collection_id=1000000)
    ```
"""
        test_data = """
input_1:
  value: 1.bed
  type: File
"""
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(workflow_with_unknown_directive, test_data=test_data, history_id=history_id)
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            # Fetch the report - errors should be collected in the response
            report_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}/report")
            self._assert_status_code_is(report_response, 200)
            response_json = report_response.json()
            # Check that errors were collected
            assert "errors" in response_json
            assert response_json["errors"] is not None
            assert len(response_json["errors"]) > 0
            # Verify the error message mentions the actual error
            error_entry = response_json["errors"][0]
            assert "error" in error_entry
            assert "History dataset collection association not found" in error_entry["error"]

    @skip_without_tool("cat1")
    def test_export_invocation_ro_crate(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(WORKFLOW_SIMPLE, test_data={"input1": "hello world"}, history_id=history_id)
            invocation_id = summary.invocation_id
            crate = self.workflow_populator.get_ro_crate(invocation_id, include_files=True)
            workflow = crate.mainEntity
            assert workflow

    def _run_nested_workflow_simple(self, history_id: str) -> str:
        """Run WORKFLOW_NESTED_SIMPLE and return the invocation ID."""
        summary = self._run_workflow(
            WORKFLOW_NESTED_SIMPLE, test_data={"outer_input": "1 2 3"}, history_id=history_id, wait=True
        )
        return summary.invocation_id

    def _get_ro_crate(self, invocation_id: str, include_files: bool = False):
        """Get an RO-Crate export and verify it has a main workflow entity."""
        crate = self.workflow_populator.get_ro_crate(invocation_id, include_files=include_files)
        assert crate.mainEntity, "RO-Crate export should have a main workflow entity"
        return crate

    def _get_ro_crate_create_action_file_count(self, invocation_id: str, include_files: bool = False) -> int:
        """Get the count of dataset File entities referenced by the CreateAction in an RO-Crate export."""
        crate = self._get_ro_crate(invocation_id, include_files=include_files)
        create_actions = [e for e in crate.get_entities() if e.type == "CreateAction"]
        assert len(create_actions) == 1, f"Expected 1 CreateAction, found {len(create_actions)}"
        create_action = create_actions[0]
        object_refs = create_action.get("object", [])
        result_refs = create_action.get("result", [])
        return len(object_refs) + len(result_refs)

    def _get_ro_crate_file_count(self, invocation_id: str, include_files: bool = False) -> int:
        """Get the count of all File entities in an RO-Crate export."""
        crate = self._get_ro_crate(invocation_id, include_files=include_files)
        files = [entity for entity in crate.get_entities() if entity.type == "File"]
        return len(files)

    @skip_without_tool("cat1")
    def test_reimport_invocation_with_files(self):
        """Test that reimporting an invocation with include_files=True preserves dataset state and content."""
        with self.dataset_populator.test_history() as history_id:
            # Run a simple workflow
            summary = self._run_workflow(WORKFLOW_SIMPLE, test_data={"input1": "hello world"}, history_id=history_id)
            invocation_id = summary.invocation_id
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=summary.workflow_id, invocation_id=invocation_id
            )

            # Export the invocation with files included
            store_path = self.workflow_populator.download_invocation_to_store(
                invocation_id, include_files=True, extension="tgz"
            )

            # Create a new history and import the invocation
            with self.dataset_populator.test_history() as new_history_id:
                imported_invocations = self.workflow_populator.create_invocation_from_store(
                    history_id=new_history_id, store_path=store_path
                )
                assert len(imported_invocations) == 1
                imported_invocation_id = imported_invocations[0]["id"]

                # Get the full invocation details including outputs
                imported_invocation = self.workflow_populator.get_invocation(imported_invocation_id)

                # Verify the imported invocation has output datasets
                assert "outputs" in imported_invocation
                assert "wf_output_1" in imported_invocation["outputs"]
                output_id = imported_invocation["outputs"]["wf_output_1"]["id"]

                # Get the imported dataset and verify it has state 'ok'
                dataset_details = self.dataset_populator.get_history_dataset_details(
                    new_history_id, dataset_id=output_id
                )
                assert (
                    dataset_details["state"] == "ok"
                ), f"Expected dataset state 'ok', got '{dataset_details['state']}'"

                # Verify the content is correct
                output_content = self.dataset_populator.get_history_dataset_content(
                    new_history_id, dataset_id=output_id
                )
                assert (
                    output_content.strip() == "hello world"
                ), f"Expected content 'hello world', got '{output_content.strip()}'"

    @skip_without_tool("random_lines1")
    def test_export_invocation_ro_crate_with_subworkflow(self):
        """Test that subworkflow invocation datasets are included in export."""
        with self.dataset_populator.test_history() as history_id:
            invocation_id = self._run_nested_workflow_simple(history_id)
            # CreateAction references 4 dataset files: input + 3 outputs (first_cat, random_lines, second_cat)
            file_count = self._get_ro_crate_create_action_file_count(invocation_id, include_files=True)
            assert file_count == 4, f"Expected 4 dataset files in RO-Crate CreateAction, but found {file_count}."

    @skip_without_tool("cat1")
    @skip_without_tool("random_lines1")
    def test_export_reimport_reexport_invocation_with_subworkflow(self):
        """Test that subworkflow invocation data survives a round-trip export/import/export cycle."""
        with self.dataset_populator.test_history() as history_id:
            invocation_id = self._run_nested_workflow_simple(history_id)
            original_request = self.workflow_populator.invocation_to_request(invocation_id)

            # Get original dataset contents for comparison
            original_contents = self.dataset_populator.get_history_contents(history_id)
            original_datasets = {
                d["name"]: self.dataset_populator.get_history_dataset_content(history_id, dataset_id=d["id"])
                for d in original_contents
                if d["history_content_type"] == "dataset"
            }

            # Get first export file count for comparison
            first_export_file_count = self._get_ro_crate_file_count(invocation_id, include_files=True)

            export_path = self.workflow_populator.download_invocation_to_store(
                invocation_id, include_files=True, extension="tgz"
            )

            with self.dataset_populator.test_history() as reimport_history_id:
                import_response = self.workflow_populator.create_invocation_from_store(
                    history_id=reimport_history_id,
                    store_path=export_path,
                    model_store_format="tgz",
                )

                assert (
                    len(import_response) == 2
                ), f"Expected exactly 2 invocations (parent + subworkflow), got {len(import_response)}."

                reimported_invocation_id = import_response[0]["id"]
                self.dataset_populator.wait_on_history_length(reimport_history_id, 4)

                # Verify all reimported datasets are in 'ok' state with correct content
                reimported_contents = self.dataset_populator.get_history_contents(reimport_history_id)
                reimported_datasets = [d for d in reimported_contents if d["history_content_type"] == "dataset"]
                assert len(reimported_datasets) == 4, f"Expected 4 datasets, got {len(reimported_datasets)}"

                for dataset in reimported_datasets:
                    details = self.dataset_populator.get_history_dataset_details(
                        reimport_history_id, dataset_id=dataset["id"]
                    )
                    assert (
                        details["state"] == "ok"
                    ), f"Dataset '{dataset['name']}' has state '{details['state']}', expected 'ok'"
                    content = self.dataset_populator.get_history_dataset_content(
                        reimport_history_id, dataset_id=dataset["id"]
                    )
                    assert dataset["name"] in original_datasets, f"Unknown dataset '{dataset['name']}'"
                    assert content == original_datasets[dataset["name"]], f"Content mismatch for '{dataset['name']}'"

                # Verify re-export has same file count as first export
                second_export_file_count = self._get_ro_crate_file_count(reimported_invocation_id, include_files=True)
                assert second_export_file_count == first_export_file_count, (
                    f"File count mismatch: first export {first_export_file_count}, "
                    f"re-export {second_export_file_count}."
                )

                reimported_request = self.workflow_populator.invocation_to_request(reimported_invocation_id)
                assert "inputs" in reimported_request, "Reimported invocation should have inputs"
                assert len(reimported_request.get("inputs", {})) == len(original_request.get("inputs", {})), (
                    f"Input count mismatch: original {len(original_request.get('inputs', {}))} inputs, "
                    f"reimported {len(reimported_request.get('inputs', {}))}"
                )
                assert "workflow_id" in reimported_request, "Reimported invocation should have workflow_id"
                assert reimported_request.get("instance") is True, "Should reference Workflow instance"

    @skip_without_tool("__MERGE_COLLECTION__")
    def test_merge_collection_scheduling(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  collection:
    type: collection
    collection_type: list
outputs:
  merge_out:
    outputSource: merge/output
steps:
  sleep:
    tool_id: cat_data_and_sleep
    in:
      input1: collection
    state:
      sleep_time: 5
  merge:
    tool_id: __MERGE_COLLECTION__
    in:
      inputs_1|input: sleep/out_file1
      inputs_0|input: sleep/out_file1
test_data:
  collection:
    collection_type: list
    elements:
      - identifier: 1
        content: A
""",
            history_id=history_id,
            wait=True,
            assert_ok=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
        merge_out_id = invocation["output_collections"]["merge_out"]["id"]
        merge_out = self.dataset_populator.get_history_collection_details(history_id, content_id=merge_out_id)
        assert merge_out["element_count"] == 1
        assert merge_out["elements"][0]["object"]["state"] == "ok"

    @skip_without_tool("__MERGE_COLLECTION__")
    @skip_without_tool("cat_collection")
    @skip_without_tool("head")
    def test_export_invocation_ro_crate_adv(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input collection 1:
    type: collection
    collection_type: list
    optional: false
  input collection 2:
    type: collection
    collection_type: list
    optional: false
  num_lines_param:
    type: int
    optional: false
    default: 2
outputs:
  _anonymous_output_1:
    outputSource: num_lines_param
  output_collection:
    outputSource: merge collections tool
  concatenated_collection:
    outputSource: concat collection/out_file1
  output:
    outputSource: select lines/out_file1
steps:
  merge collections tool:
    tool_id: __MERGE_COLLECTION__
    tool_version: 1.0.0
    tool_state:
      advanced:
        conflict:
          __current_case__: 0
          duplicate_options: keep_first
      inputs:
      - __index__: 0
        input:
          __class__: ConnectedValue
      - __index__: 1
        input:
          __class__: ConnectedValue
    in:
      inputs_1|input:
        source: input collection 2
      inputs_0|input:
        source: input collection 1
  concat collection:
    tool_id: cat_collection
    tool_state:
      input1:
        __class__: RuntimeValue
    in:
      input1:
        source: merge collections tool
  select lines:
    tool_id: head
    tool_state:
      input:
        __class__: RuntimeValue
      lineNum:
        __class__: ConnectedValue
    in:
      lineNum:
        source: num_lines_param
      input:
        source: concat collection/out_file1
""",
                test_data="""
num_lines_param:
  type: raw
  value: 2
input collection 1:
  collection_type: list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
    - identifier: el2
      value: 1.fastq
      type: File
input collection 2:
  collection_type: list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
    - identifier: el2
      value: 1.fastq
      type: File
""",
                history_id=history_id,
                wait=True,
            )
            invocation_id = summary.invocation_id
            crate = self.workflow_populator.get_ro_crate(invocation_id, include_files=True)
            workflow = crate.mainEntity
            root = crate.root_dataset
            assert len(root["mentions"]) == 4
            actions = [_ for _ in crate.contextual_entities if "CreateAction" in _.type]
            assert len(actions) == 1
            wf_action = actions[0]
            wf_objects = wf_action["object"]
            assert len(workflow["input"]) == 3
            assert len(workflow["output"]) == 3
            collections = [_ for _ in crate.contextual_entities if "Collection" in _.type]
            assert len(collections) == 3
            collection = collections[0]
            assert (
                collection["additionalType"]
                == "https://training.galaxyproject.org/training-material/faqs/galaxy/collections_build_list.html"
            )
            assert collection.type == "Collection"
            assert len(collection["hasPart"]) == 2
            assert collection in wf_objects

            coll_dataset = collection["hasPart"][0].id
            assert coll_dataset in [_.id for _ in collections[2]["hasPart"]]
            property_values = [_ for _ in crate.contextual_entities if "PropertyValue" in _.type]
            assert len(property_values) == 1
            for pv in property_values:
                assert pv in wf_objects
                assert pv["exampleOfWork"] in workflow["input"]

    @skip_without_tool("__APPLY_RULES__")
    def test_workflow_run_apply_rules(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                WORKFLOW_WITH_RULES_1,
                history_id=history_id,
                wait=True,
                assert_ok=True,
                round_trip_format_conversion=True,
            )
            output_content = self.dataset_populator.get_history_collection_details(history_id, hid=6)
            rules_test_data.check_example_2(output_content, self.dataset_populator)

    def test_filter_failed_mapping(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input_c: collection

steps:
  mixed_collection:
    tool_id: exit_code_from_file
    state:
       input:
         $link: input_c

  filtered_collection:
    tool_id: "__FILTER_FAILED_DATASETS__"
    state:
      input:
        $link: mixed_collection/out_file1

  cat:
    tool_id: cat1
    state:
      input1:
        $link: filtered_collection
""",
                test_data="""
input_c:
  collection_type: list
  elements:
    - identifier: i1
      content: "0"
    - identifier: i2
      content: "1"
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            jobs = summary.jobs

            def filter_jobs_by_tool(tool_id):
                return [j for j in summary.jobs if j["tool_id"] == tool_id]

            assert len(filter_jobs_by_tool("exit_code_from_file")) == 2, jobs
            assert len(filter_jobs_by_tool("__FILTER_FAILED_DATASETS__")) == 1, jobs
            # Follow proves one job was filtered out of the result of cat1
            assert len(filter_jobs_by_tool("cat1")) == 1, jobs

    def test_keep_success_mapping_error(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                WORKFLOW_KEEP_SUCCESSFUL_DATASETS,
                test_data=WORKFLOW_KEEP_SUCCESSFUL_DATASETS_TEST_DATA,
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            jobs = summary.jobs

            def filter_jobs_by_tool(tool_id):
                return [j for j in summary.jobs if j["tool_id"] == tool_id]

            assert len(filter_jobs_by_tool("exit_code_from_file")) == 2, jobs
            assert len(filter_jobs_by_tool("__KEEP_SUCCESS_DATASETS__")) == 1, jobs
            # Follow proves one job was filtered out of the exit_code_from_file
            # And a single one has been sent to cat1
            assert len(filter_jobs_by_tool("cat")) == 1, jobs

    def test_keep_success_mapping_paused(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input_c: collection

steps:
  mixed_collection:
    tool_id: exit_code_from_file
    in:
       input: input_c

  cat:
    tool_id: cat1
    in:
      input1: mixed_collection/out_file1

  filtered_collection:
    tool_id: "__KEEP_SUCCESS_DATASETS__"
    in:
      input: cat/out_file1
""",
                test_data="""
input_c:
  collection_type: list
  elements:
    - identifier: i1
      content: "0"
    - identifier: i2
      content: "1"
    - identifier: i3
      content: "0"
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            jobs = summary.jobs

            def filter_jobs_by_tool(tool_id):
                return [j for j in summary.jobs if j["tool_id"] == tool_id]

            # Get invocation to access output collections
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            # Check there are 3 exit_code_from_file
            assert len(filter_jobs_by_tool("exit_code_from_file")) == 3, jobs
            # Check output collection has 3 elements
            output_mixed_collection_id = invocation["steps"][1]["output_collections"]["out_file1"]["id"]
            mixed_collection = self.dataset_populator.get_history_collection_details(
                history_id, content_id=output_mixed_collection_id, assert_ok=False
            )
            assert mixed_collection["element_count"] == 3, mixed_collection
            # Check 3 jobs cat1 has been "scheduled":
            assert len(filter_jobs_by_tool("cat1")) == 3, jobs
            # Check 2 are 'ok' the other is 'paused'
            output_cat_id = invocation["steps"][2]["output_collections"]["out_file1"]["id"]
            cat_collection = self.dataset_populator.get_history_collection_details(
                history_id, content_id=output_cat_id, assert_ok=False
            )
            assert cat_collection["element_count"] == 3, cat_collection
            cat1_states = [e["object"]["state"] for e in cat_collection["elements"]]
            assert "paused" in cat1_states, jobs
            assert len([s for s in cat1_states if s == "ok"]) == 2, cat_collection
            # Check the KEEP_SUCCESS_DATASETS have been run
            assert len(filter_jobs_by_tool("__KEEP_SUCCESS_DATASETS__")) == 1, jobs
            # Check the output has 2 elements
            output_filtered_id = invocation["steps"][3]["output_collections"]["output"]["id"]
            output_filtered = self.dataset_populator.get_history_collection_details(
                history_id, content_id=output_filtered_id, assert_ok=False
            )
            assert output_filtered["element_count"] == 2, output_filtered

    def _assert_disconnected_subworkflow_input_rejected(
        self, workflow_id: str, history_id: str | None, inputs: dict[str, Any], step_path: str, input_name: str
    ) -> None:
        jobs_before = self._history_jobs(history_id) if history_id else []
        history_name = f"disconnected subworkflow input history {uuid4()}"
        target = {"history_id": history_id} if history_id else {"new_history_name": history_name}
        response = self._post(
            f"workflows/{workflow_id}/invocations",
            data={**target, "inputs_by": "name", "inputs": inputs},
            json=True,
        )
        self._assert_status_code_is(response, 400)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"])
        assert_error_message_contains(
            response, f"{step_path}: Subworkflow has disconnected required input '{input_name}'"
        )
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        if history_id:
            assert self._history_jobs(history_id) == jobs_before
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @pytest.mark.parametrize("new_history", [False, True])
    def test_subworkflow_missing_input_connection_error(self, history_id, new_history):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs: []
steps:
  subworkflow_step:
    run:
      class: GalaxyWorkflow
      inputs:
        my_input:
          type: data
      steps: []
""")
        self._assert_disconnected_subworkflow_input_rejected(
            workflow_id, None if new_history else history_id, {}, "subworkflow_step", "my_input"
        )

    def test_subworkflow_partially_connected_required_input_error(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parent_input:
    type: data
steps:
  subworkflow_step:
    in:
      connected_input: parent_input
    run:
      class: GalaxyWorkflow
      inputs:
        connected_input:
          type: data
        disconnected_input:
          type: data
      steps:
        cat:
          tool_id: cat1
          in:
            input1: connected_input
""")
        hda = self.dataset_populator.new_dataset(history_id, content="1\n2\n", wait=True)
        self._assert_disconnected_subworkflow_input_rejected(
            workflow_id,
            history_id,
            {"parent_input": {"src": "hda", "id": hda["id"]}},
            "subworkflow_step",
            "disconnected_input",
        )

    def test_nested_subworkflow_missing_input_connection_error(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parent_input:
    type: data
steps:
  outer_subworkflow:
    in:
      outer_input: parent_input
    run:
      class: GalaxyWorkflow
      inputs:
        outer_input:
          type: data
      steps:
        cat:
          tool_id: cat1
          in:
            input1: outer_input
        inner_subworkflow:
          run:
            class: GalaxyWorkflow
            inputs:
              inner_input:
                type: data
            steps: []
""")
        hda = self.dataset_populator.new_dataset(history_id, content="1\n2\n", wait=True)
        self._assert_disconnected_subworkflow_input_rejected(
            workflow_id,
            history_id,
            {"parent_input": {"src": "hda", "id": hda["id"]}},
            "outer_subworkflow > inner_subworkflow",
            "inner_input",
        )

    @pytest.mark.parametrize("parameter_type,default", [("boolean", False), ("integer", 0), ("text", "")])
    def test_run_subworkflow_with_falsy_default_unconnected(self, history_id, parameter_type, default):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
steps:
  subworkflow_step:
    run:
      class: GalaxyWorkflow
      inputs:
        parameter:
          type: {parameter_type}
          optional: false
          default: {json.dumps(default)}
      steps: []
""")
        response = self._post(f"workflows/{workflow_id}/invocations", data={"history_id": history_id}, json=True)
        self._assert_status_code_is(response, 200)

    @skip_without_tool("cat1")
    def test_repeat_connection_without_fill_defaults(self):
        # A format2 `in:` connection into a repeat leaves the stored state with no repeat instance.
        # Imported without fill_defaults (the API default), the connection used to be dropped at
        # runtime and the job ran on the first input only.
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  first: data
  second: data
steps:
  cat:
    tool_id: cat1
    in:
      input1: first
      queries_0|input2: second
""",
            fill_defaults=False,
        )
        with self.dataset_populator.test_history() as history_id:
            first = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            second = self.dataset_populator.new_dataset(history_id, content="b\n", wait=True)
            self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": self._ds_entry(first), "1": self._ds_entry(second)}
            )
            content = self.dataset_populator.get_history_dataset_content(history_id, hid=3)
            assert content.split() == ["a", "b"], content

    @skip_without_tool("__BUILD_LIST__")
    def test_repeat_connection_with_conditional_without_fill_defaults(self):
        # __BUILD_LIST__ 1.2.0 has a conditional beside the repeat's data input; the added repeat
        # instance needs its defaults or the invocation reports missing values.
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  first: data
  second: data
steps:
  build:
    tool_id: __BUILD_LIST__
    tool_version: "1.2.0"
    in:
      datasets_0|input: first
      datasets_1|input: second
""",
            fill_defaults=False,
        )
        with self.dataset_populator.test_history() as history_id:
            first = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            second = self.dataset_populator.new_dataset(history_id, content="b\n", wait=True)
            self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": self._ds_entry(first), "1": self._ds_entry(second)}
            )
            details = self.dataset_populator.get_history_collection_details(history_id)
            assert details["element_count"] == 2, details
            # Identifiers come from the id_cond default (idx).
            elements = details["elements"]
            assert [e["element_identifier"] for e in elements] == ["0", "1"], details
            contents = [
                self.dataset_populator.get_history_dataset_content(history_id, dataset_id=e["object"]["id"])
                for e in elements
            ]
            assert [c.strip() for c in contents] == ["a", "b"], contents

    @skip_without_tool("section_name_digit_suffix")
    def test_section_name_digit_suffix_connection_without_fill_defaults(self):
        # `opts_1|input1` targets a section, not instance 1 of a repeat named `opts`.
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  first: data
steps:
  cat:
    tool_id: section_name_digit_suffix
    in:
      opts_1|input1: first
""",
            fill_defaults=False,
        )
        with self.dataset_populator.test_history() as history_id:
            first = self.dataset_populator.new_dataset(history_id, content="a\n", wait=True)
            self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": self._ds_entry(first)}
            )
            content = self.dataset_populator.get_history_dataset_content(history_id, hid=2)
            assert content.split() == ["a"], content

    @skip_without_tool("repeat_in_repeat")
    @pytest.mark.parametrize("fill_defaults", [False, True])
    def test_repeat_in_repeat_connections(self, fill_defaults):
        workflow_id = self.workflow_populator.upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  first: data
  second: data
  third: data
steps:
  nested:
    tool_id: repeat_in_repeat
    in:
      outer_0|inner_0|input1: first
      outer_0|inner_1|input1: second
      outer_1|inner_0|input1: third
""",
            fill_defaults=fill_defaults,
        )
        with self.dataset_populator.test_history() as history_id:
            datasets = [
                self.dataset_populator.new_dataset(history_id, content=f"{c}\n", wait=True) for c in ("a", "b", "c")
            ]
            self.workflow_populator.invoke_workflow_and_wait(
                workflow_id,
                history_id=history_id,
                inputs={str(i): self._ds_entry(d) for i, d in enumerate(datasets)},
            )
            content = self.dataset_populator.get_history_dataset_content(history_id, hid=4)
            assert content.split() == ["a", "b", "c"], content

    def test_run_subworkflow_with_required_input_with_default_unconnected(self):
        """Test subworkflow with required parameter input that has default value but is unconnected.

        This test verifies that a subworkflow can run successfully when:
        1. Parent workflow has a subworkflow step
        2. Subworkflow has a parameter input with:
           - optional: false (required)
           - default: "default_value"
        3. The parameter input is NOT connected from parent workflow
        4. The default value should be used automatically

        Before the fix, this would fail with "Subworkflow has disconnected required input."
        After the fix, the workflow runs successfully using the default value.
        """
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  parent_input:
    type: data
steps:
  subworkflow_step:
    in:
      subworkflow_data_input: parent_input
    run:
      class: GalaxyWorkflow
      inputs:
        subworkflow_data_input:
          type: data
        subworkflow_text_param:
          type: text
          optional: false
          default: "default_value"
      outputs:
        workflow_output:
          outputSource: cat/out_file1
      steps:
        cat:
          tool_id: cat1
          in:
            input1: subworkflow_data_input
test_data:
  parent_input:
    value: 1.bed
    type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )

    def _echo_job_state(self, workflow: str, history_id: str) -> str:
        summary = self._run_workflow(workflow, history_id=history_id, wait=True, assert_ok=True)
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        echoed = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=invocation["outputs"]["echoed"]["id"], assert_ok=False
        )
        return self.dataset_populator.get_job_details(echoed["creating_job"]).json()["state"]

    @skip_without_tool("gx_int")
    @pytest.mark.parametrize("run_it", [True, False])
    def test_run_subworkflow_step_when_on_when_only_default(self, history_id, run_it):
        workflow = f"""
class: GalaxyWorkflow
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      run_it:
        default: {json.dumps(run_it)}
    when: $(inputs.run_it)
    run:
      class: GalaxyWorkflow
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        echo:
          tool_id: gx_int
"""
        assert self._echo_job_state(workflow, history_id) == ("ok" if run_it else "skipped")

    def _run_and_read_echoed_output(self, workflow: str, history_id: str, **kwds) -> str:
        summary = self._run_workflow(workflow, history_id=history_id, wait=True, assert_ok=True, **kwds)
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        return self.dataset_populator.get_history_dataset_content(
            history_id, content_id=invocation["outputs"]["echoed"]["id"]
        ).strip()

    @skip_without_tool("gx_int")
    def test_run_subworkflow_step_input_default_for_required_input(self, history_id):
        workflow = """
class: GalaxyWorkflow
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      inner_int:
        default: 5
    run:
      class: GalaxyWorkflow
      inputs:
        inner_int:
          type: int
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        echo:
          tool_id: gx_int
          in:
            parameter: inner_int
"""
        assert self._run_and_read_echoed_output(workflow, history_id, round_trip_format_conversion=True) == "5"

    @skip_without_tool("gx_int")
    def test_run_subworkflow_step_input_default_overrides_inner_default(self, history_id):
        # Like a tool step's input default overrides the tool parameter's own default.
        workflow = """
class: GalaxyWorkflow
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      inner_int:
        default: 5
    run:
      class: GalaxyWorkflow
      inputs:
        inner_int:
          type: int
          optional: true
          default: 1
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        echo:
          tool_id: gx_int
          in:
            parameter: inner_int
"""
        assert self._run_and_read_echoed_output(workflow, history_id) == "5"

    @skip_without_tool("gx_int")
    def test_run_subworkflow_step_input_connection_overrides_default(self, history_id):
        workflow = """
class: GalaxyWorkflow
inputs:
  outer_int:
    type: int
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      inner_int:
        source: outer_int
        default: 5
    when: $(inputs.inner_int == 7)
    run:
      class: GalaxyWorkflow
      inputs:
        inner_int:
          type: int
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        echo:
          tool_id: gx_int
          in:
            parameter: inner_int
test_data:
  outer_int:
    value: 7
    type: raw
"""
        assert self._run_and_read_echoed_output(workflow, history_id) == "7"

    @skip_without_tool("gx_int")
    def test_run_subworkflow_step_when_on_step_input_default(self, history_id):
        workflow = """
class: GalaxyWorkflow
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      inner_int:
        default: 5
    when: $(inputs.inner_int == 5)
    run:
      class: GalaxyWorkflow
      inputs:
        inner_int:
          type: int
          optional: true
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        echo:
          tool_id: gx_int
"""
        assert self._run_and_read_echoed_output(workflow, history_id) == "1"

    @skip_without_tool("gx_int")
    def test_run_mapped_subworkflow_step_input_default(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_list:
    type: collection
    collection_type: list
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      inner_data: input_list
      inner_int:
        default: 5
    when: $(inputs.inner_int == 5)
    run:
      class: GalaxyWorkflow
      inputs:
        inner_data:
          type: data
        inner_int:
          type: int
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        cat:
          tool_id: cat1
          in:
            input1: inner_data
        echo:
          tool_id: gx_int
          in:
            parameter: inner_int
test_data:
  input_list:
    collection_type: list
    elements:
      - identifier: el1
        content: "a"
      - identifier: el2
        content: "b"
""",
            history_id=history_id,
            wait=True,
            assert_ok=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        echoed = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["output_collections"]["echoed"]["id"]
        )
        assert [element["element_identifier"] for element in echoed["elements"]] == ["el1", "el2"]
        for element in echoed["elements"]:
            content = self.dataset_populator.get_history_dataset_content(history_id, content_id=element["object"]["id"])
            assert content.strip() == "5"

    def test_subworkflow_step_input_default_for_data_input_rejected(self, history_id):
        # Only parameter defaults are passed into a subworkflow: the subworkflow step is
        # scheduled again until its steps are, and a data default would add a dataset each time.
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  subworkflow:
    in:
      inner_data:
        default:
          class: File
          basename: a file
          format: txt
          location: https://example.org/1.bed
    run:
      class: GalaxyWorkflow
      inputs:
        inner_data:
          type: data
      steps: []
""")
        self._assert_disconnected_subworkflow_input_rejected(workflow_id, history_id, {}, "subworkflow", "inner_data")

    @pytest.mark.parametrize("parameter_type,default", [("int", 0), ("boolean", False), ("text", "")])
    def test_run_subworkflow_step_input_falsy_default_for_required_input(self, history_id, parameter_type, default):
        summary = self._run_workflow(
            f"""
class: GalaxyWorkflow
outputs:
  passed:
    outputSource: subworkflow/inner_passed
steps:
  subworkflow:
    in:
      inner_parameter:
        default: {json.dumps(default)}
    run:
      class: GalaxyWorkflow
      inputs:
        inner_parameter:
          type: {parameter_type}
      outputs:
        inner_passed:
          outputSource: inner_parameter
      steps: []
""",
            history_id=history_id,
            wait=True,
            assert_ok=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert invocation["output_values"]["passed"] == default

    def test_subworkflow_step_input_null_default_for_required_input_rejected(self, history_id):
        # gxformat2 drops a null default, so set it in the native format.
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  subworkflow:
    in:
      inner_int:
        default: 5
    run:
      class: GalaxyWorkflow
      inputs:
        inner_int:
          type: int
      steps: []
""")
        workflow = self.workflow_populator.download_workflow(workflow_id)
        subworkflow_step = next(step for step in workflow["steps"].values() if step["type"] == "subworkflow")
        subworkflow_step["in"]["inner_int"]["default"] = None
        workflow_id = self.workflow_populator.create_workflow(workflow)
        self._assert_disconnected_subworkflow_input_rejected(workflow_id, history_id, {}, "subworkflow", "inner_int")

    @skip_without_tool("gx_int")
    def test_run_subworkflow_step_when_sees_no_data_default(self, history_id):
        # The subworkflow doesn't receive a data default, so its `when` doesn't see one either.
        workflow = """
class: GalaxyWorkflow
outputs:
  echoed:
    outputSource: subworkflow/inner_echoed
steps:
  subworkflow:
    in:
      inner_data:
        default:
          class: File
          basename: a file
          format: txt
          location: https://example.org/1.bed
    when: $(inputs.inner_data === null)
    run:
      class: GalaxyWorkflow
      inputs:
        inner_data:
          type: data
          optional: true
      outputs:
        inner_echoed:
          outputSource: echo/output
      steps:
        echo:
          tool_id: gx_int
"""
        assert self._echo_job_state(workflow, history_id) == "ok"

    def test_subworkflow_validation_error_step_path(self):
        """Test that validation errors from subworkflows include the full step path."""
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  some_file:
    type: data
steps:
  subworkflow_step:
    run:
      class: GalaxyWorkflow
      inputs:
        subworkflow_input:
          type: data
      steps:
        first_step:
          tool_id: cat1
          in:
            input1: subworkflow_input
        conditional_step:
          tool_id: cat1
          in:
            input1: subworkflow_input
          when: $("not_a_boolean")
    in:
      subworkflow_input: some_file
""",
                test_data="""
some_file:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "when_not_boolean"
            assert message["details"] == "Type is: str"
            # Validate the complete workflow_step_index_path
            # workflow_step_index_path tracks the path of subworkflow steps from parent to the subworkflow containing the error
            # workflow_step_id is the ID of the actual failing step within that subworkflow
            assert message["workflow_step_index_path"] == [1]
            # Verify workflow_step_id points to the conditional_step (step 2 in the subworkflow)
            assert message["workflow_step_id"] == 2

    def test_subworkflow_parameter_validator_failure(self):
        # The parent input has no validator, so the value is only checked when the subworkflow schedules.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  outer_text: text
steps:
  nested:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_text:
          type: text
          validators:
            - type: regex
              expression: "^moo"
              message: must start with moo
      steps: {}
    in:
      inner_text: outer_text
""")
        with self.dataset_populator.test_history() as history_id:
            invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": "cow"}
            )
            self.workflow_populator.wait_for_invocation(workflow_id, invocation_id, assert_ok=False)
            invocation_details = self.workflow_populator.get_invocation(invocation_id)
            assert invocation_details["state"] == "failed"
            assert len(invocation_details["messages"]) == 1
            message = invocation_details["messages"][0]
            assert message["reason"] == "workflow_parameter_invalid"
            assert message["details"] == "inner_text: must start with moo"
            assert message["workflow_step_index_path"] == [1]
            assert message["workflow_step_id"] == 0

    @skip_without_tool("param_text_option")
    def test_optional_parameter_validators_unset(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  model_coef:
    type: text
    optional: true
    validators:
      - type: regex
        expression: '^\\s*([a-zA-Z.][a-zA-Z0-9_.]*)?\\s*$'
        message: Invalid model coefficient
  bounded_int:
    type: int
    optional: true
    min: 1
    max: 10
steps:
  echo_param:
    tool_id: param_text_option
    in:
      text_param: model_coef
""")
        with self.dataset_populator.test_history() as history_id:
            # Leaving both optional parameters unset schedules cleanly and preserves the tool default ("foo 1")
            unset_invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={}
            )
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, unset_invocation_id)
            assert self.dataset_populator.get_history_dataset_content(history_id).strip() == "foo 1"

        with self.dataset_populator.test_history() as history_id:
            # Valid values schedule cleanly and pass through to the downstream tool
            ok_invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": "coef_1", "1": 5}
            )
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, ok_invocation_id)
            assert self.dataset_populator.get_history_dataset_content(history_id).strip() == "coef_1"

            # Invalid text and out-of-range integer are rejected at invocation creation
            invalid_text = self.workflow_populator.invoke_workflow(
                workflow_id, history_id=history_id, inputs={"0": "1invalid!"}
            )
            self._assert_status_code_is(invalid_text, 400)
            assert "Invalid model coefficient" in invalid_text.json()["err_msg"]

            invalid_int = self.workflow_populator.invoke_workflow(workflow_id, history_id=history_id, inputs={"1": 100})
            self._assert_status_code_is(invalid_int, 400)

    def test_subworkflow_parameter_validator_unset(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  outer_text:
    type: text
    optional: true
steps:
  nested:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_text:
          type: text
          optional: true
          validators:
            - type: regex
              expression: '^\\s*([a-zA-Z.][a-zA-Z0-9_.]*)?\\s*$'
              message: Invalid model coefficient
      steps: {}
    in:
      inner_text: outer_text
""")
        with self.dataset_populator.test_history() as history_id:
            # Unset schedules cleanly
            unset_ok_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={}
            )
            self.workflow_populator.wait_for_invocation(workflow_id, unset_ok_id, assert_ok=False)
            unset_ok = self.workflow_populator.get_invocation(unset_ok_id)
            assert unset_ok["state"] == "scheduled", unset_ok

            # Matching value schedules cleanly
            match_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": "coef_1"}
            )
            self.workflow_populator.wait_for_invocation(workflow_id, match_id)
            assert self.workflow_populator.get_invocation(match_id)["state"] == "scheduled"

            # Non-matching value fails scheduling with workflow_parameter_invalid
            bad_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id, history_id=history_id, inputs={"0": "1invalid!"}
            )
            self.workflow_populator.wait_for_invocation(workflow_id, bad_id, assert_ok=False)
            bad = self.workflow_populator.get_invocation(bad_id)
            assert bad["state"] == "failed", bad
            assert len(bad["messages"]) == 1
            assert bad["messages"][0]["reason"] == "workflow_parameter_invalid"

    def test_workflow_request(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_queue")
        workflow_request, history_id, workflow_id = self._setup_workflow_run(workflow)
        run_workflow_response = self.workflow_populator.invoke_workflow_raw(
            workflow_id, workflow_request, assert_ok=True
        )
        invocation_id = run_workflow_response.json()["id"]
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)

    def test_workflow_request_recover(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_queue")
        workflow_request, history_id, workflow_id = self._setup_workflow_run(workflow)
        run_workflow_response = self.workflow_populator.invoke_workflow_raw(
            workflow_id, workflow_request, assert_ok=True
        )
        invocation_id = run_workflow_response.json()["id"]
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
        request = self.workflow_populator.invocation_to_request(invocation_id)
        assert request["history_id"] == history_id
        assert request["replacement_params"] is None
        assert request["use_cached_job"] is False
        assert request["preferred_object_store_id"] is None
        assert request["preferred_intermediate_object_store_id"] is None
        assert request["preferred_outputs_object_store_id"] is None
        assert request["parameters_normalized"] is True
        assert request["parameters"] is None

        assert request["inputs"]["WorkflowInput1"]["src"] == "hda"
        encoded_id = request["inputs"]["WorkflowInput1"]["id"]
        assert self.dataset_populator.get_history_dataset_content(history_id, dataset_id=encoded_id).strip() == "1 2 3"
        assert request["inputs"]["WorkflowInput2"]["src"] == "hda"
        encoded_id = request["inputs"]["WorkflowInput2"]["id"]
        assert self.dataset_populator.get_history_dataset_content(history_id, dataset_id=encoded_id).strip() == "4 5 6"

    def test_workflow_new_autocreated_history(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_new_autocreated_history")
        workflow_request, history_id, workflow_id = self._setup_workflow_run(workflow)
        del workflow_request[
            "history"
        ]  # Not passing a history param means asking for a new history to be automatically created
        run_workflow_dict = self.workflow_populator.invoke_workflow_raw(
            workflow_id, workflow_request, assert_ok=True
        ).json()
        new_history_id = run_workflow_dict["history_id"]
        assert history_id != new_history_id
        invocation_id = run_workflow_dict["id"]
        self.workflow_populator.wait_for_invocation_and_jobs(new_history_id, workflow_id, invocation_id)

    def test_invocation_job_metrics_simple(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(WORKFLOW_SIMPLE, test_data={"input1": "hello world"}, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=summary.workflow_id, invocation_id=summary.invocation_id
            )
            job_metrics = self._get(f"invocations/{summary.invocation_id}/metrics").json()
            galaxy_slots = [m for m in job_metrics if m["name"] == "galaxy_slots"]
            assert len(galaxy_slots) == 1

    def test_invocation_job_metrics_with_subworkflow(self):
        """Test that subworkflow job metrics are included in parent invocation metrics."""
        with self.dataset_populator.test_history() as history_id:
            # WORKFLOW_NESTED_SIMPLE structure:
            # Step 0: first_cat (cat1)
            # Step 1: nested_workflow -> random_lines (random_lines1)
            # Step 2: second_cat (cat1)
            summary = self._run_workflow(
                WORKFLOW_NESTED_SIMPLE, test_data={"outer_input": "hello world"}, history_id=history_id
            )
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=summary.workflow_id, invocation_id=summary.invocation_id
            )

            job_metrics = self._get(f"invocations/{summary.invocation_id}/metrics").json()

            # Verify we have metrics from all tools including subworkflow
            tool_ids = {m["tool_id"] for m in job_metrics}
            assert "cat1" in tool_ids, "Should have metrics from cat1 tool"
            assert "random_lines1" in tool_ids, "Should have metrics from subworkflow's random_lines1 tool"

            # Verify subworkflow metrics use hierarchical indexing
            # Note: WORKFLOW_NESTED_SIMPLE has input steps, so:
            # Parent: Step 0=outer_input, 1=first_cat, 2=nested_workflow, 3=second_cat
            # Subworkflow: Step 0=inner_input, 1=random_lines
            # Therefore random_lines should be indexed as "2.1"
            subworkflow_metrics = [m for m in job_metrics if m["tool_id"] == "random_lines1"]
            assert len(subworkflow_metrics) > 0, "Should have at least one metric from subworkflow"
            for metric in subworkflow_metrics:
                assert metric["step_index"] == "2.1", "Subworkflow metrics should use hierarchical index '2.1'"

            # Verify all metrics have required fields
            for metric in job_metrics:
                assert "job_id" in metric
                assert "tool_id" in metric
                assert "step_index" in metric
                assert "name" in metric

    def test_invocation_job_metrics_and_summaries_check_access(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(WORKFLOW_SIMPLE, test_data={"input1": "hello world"}, history_id=history_id)
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=summary.workflow_id, invocation_id=summary.invocation_id
            )
            paths = [
                f"invocations/{summary.invocation_id}/metrics",
                f"invocations/{summary.invocation_id}/jobs_summary",
                f"invocations/{summary.invocation_id}/step_jobs_summary",
                f"histories/{history_id}/jobs_summary?ids={summary.invocation_id}&types=WorkflowInvocation",
            ]
            for path in paths:
                self._assert_status_code_is(self._get(path), 200)
            with self._different_user():
                for path in paths:
                    self._assert_status_code_is(self._get(path), 403)
            with self._different_user(anon=True):
                for path in paths:
                    self._assert_status_code_is(self._get(path), 403)
            # Anyone who can view the history can view the invocation.
            self.dataset_populator.make_public(history_id)
            with self._different_user():
                for path in paths:
                    self._assert_status_code_is(self._get(path), 200)

    def test_invocation_job_metrics_map_over(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                WORKFLOW_SIMPLE,
                test_data={
                    "input1": {
                        "collection_type": "list",
                        "name": "the_dataset_list",
                        "elements": [
                            {"identifier": "el1", "value": "1.fastq", "type": "File"},
                            {"identifier": "el2", "value": "1.fastq", "type": "File"},
                        ],
                    }
                },
                history_id=history_id,
            )
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=summary.workflow_id, invocation_id=summary.invocation_id
            )
            job_metrics = self._get(f"invocations/{summary.invocation_id}/metrics").json()
            galaxy_slots = [m for m in job_metrics if m["name"] == "galaxy_slots"]
            assert len(galaxy_slots) == 2

    def test_workflow_output_dataset(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(WORKFLOW_SIMPLE, test_data={"input1": "hello world"}, history_id=history_id)
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 0
            assert len(invocation["outputs"]) == 1
            output_content = self.dataset_populator.get_history_dataset_content(
                history_id, dataset_id=invocation["outputs"]["wf_output_1"]["id"]
            )
            assert "hello world" == output_content.strip()

    @skip_without_tool("cat")
    def test_workflow_output_dataset_collection(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow_with_output_collections(history_id)
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 1
            assert len(invocation["outputs"]) == 0
            output_content = self.dataset_populator.get_history_collection_details(
                history_id, content_id=invocation["output_collections"]["wf_output_1"]["id"]
            )
            self._assert_has_keys(output_content, "id", "elements")
            assert output_content["collection_type"] == "list"
            elements = output_content["elements"]
            assert len(elements) == 1
            elements0 = elements[0]
            assert elements0["element_identifier"] == "el1"

    def test_workflow_input_as_output(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow_with_inputs_as_outputs(history_id)
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 0
            assert len(invocation["outputs"]) == 1
            assert len(invocation["output_values"]) == 1
            assert "wf_output_param" in invocation["output_values"]
            assert invocation["output_values"]["wf_output_param"] == "A text variable", invocation["output_values"]
            output_content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["wf_output_1"]["id"]
            )
            assert output_content == "hello world\n"

    def test_subworkflow_output_as_output(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  wf_output_1:
    outputSource: nested_workflow/inner_output
steps:
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      outputs:
        inner_output:
          outputSource: inner_input
      steps: []
    in:
      inner_input: input1
""",
                test_data={"input1": "hello world"},
                history_id=history_id,
            )
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 0
            assert len(invocation["outputs"]) == 1
            output_content = self.dataset_populator.get_history_dataset_content(
                history_id, content_id=invocation["outputs"]["wf_output_1"]["id"]
            )
            assert output_content == "hello world\n"

    @skip_without_tool("cat")
    def test_workflow_input_mapping(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  wf_output_1:
    outputSource: first_cat/out_file1
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
    - identifier: el2
      value: 1.fastq
      type: File
""",
                history_id=history_id,
            )
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 1
            assert len(invocation["outputs"]) == 0
            output_content = self.dataset_populator.get_history_collection_details(
                history_id, content_id=invocation["output_collections"]["wf_output_1"]["id"]
            )
            self._assert_has_keys(output_content, "id", "elements")
            elements = output_content["elements"]
            assert len(elements) == 2
            elements0 = elements[0]
            assert elements0["element_identifier"] == "el1"

    @skip_without_tool("collection_creates_pair")
    def test_workflow_run_input_mapping_with_output_collections(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  text_input: data
outputs:
  wf_output_1:
    outputSource: split_up/paired_output
steps:
  split_up:
    tool_id: collection_creates_pair
    in:
      input1: text_input
""",
                test_data="""
text_input:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
    - identifier: el2
      value: 1.fastq
      type: File
""",
                history_id=history_id,
            )
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 1
            assert len(invocation["outputs"]) == 0
            output_content = self.dataset_populator.get_history_collection_details(
                history_id, content_id=invocation["output_collections"]["wf_output_1"]["id"]
            )
            self._assert_has_keys(output_content, "id", "elements")
            assert output_content["collection_type"] == "list:paired", output_content
            elements = output_content["elements"]
            assert len(elements) == 2
            elements0 = elements[0]
            assert elements0["element_identifier"] == "el1"

            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)

            jobs_summary_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}/jobs_summary")
            self._assert_status_code_is(jobs_summary_response, 200)
            jobs_summary = jobs_summary_response.json()
            assert "states" in jobs_summary

            invocation_states = jobs_summary["states"]
            assert invocation_states and "ok" in invocation_states, jobs_summary
            assert invocation_states["ok"] == 2, jobs_summary
            assert jobs_summary["model"] == "WorkflowInvocation", jobs_summary

            jobs_summary_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}/step_jobs_summary")
            self._assert_status_code_is(jobs_summary_response, 200)
            jobs_summary = jobs_summary_response.json()
            assert len(jobs_summary) == 1
            collection_summary = jobs_summary[0]
            assert "states" in collection_summary

            collection_states = collection_summary["states"]
            assert collection_states and "ok" in collection_states, collection_states
            assert collection_states["ok"] == 2, collection_summary
            assert collection_summary["model"] == "ImplicitCollectionJobs", collection_summary

    def test_workflow_run_input_mapping_with_subworkflows(self):
        with self.dataset_populator.test_history() as history_id:
            test_data = """
outer_input:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
    - identifier: el2
      value: 1.fastq
      type: File
"""
            summary = self._run_workflow(WORKFLOW_NESTED_SIMPLE, test_data=test_data, history_id=history_id)
            workflow_id = summary.workflow_id
            invocation_id = summary.invocation_id
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation_response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}")
            self._assert_status_code_is(invocation_response, 200)
            invocation = invocation_response.json()
            self._assert_has_keys(invocation, "id", "outputs", "output_collections")
            assert len(invocation["output_collections"]) == 1, invocation
            assert len(invocation["outputs"]) == 0
            output_content = self.dataset_populator.get_history_collection_details(
                history_id, content_id=invocation["output_collections"]["outer_output"]["id"]
            )
            self._assert_has_keys(output_content, "id", "elements")
            assert output_content["collection_type"] == "list", output_content
            elements = output_content["elements"]
            assert len(elements) == 2
            elements0 = elements[0]
            assert elements0["element_identifier"] == "el1"

    @skip_without_tool("cat_list")
    @skip_without_tool("random_lines1")
    @skip_without_tool("split")
    def test_subworkflow_recover_mapping_1(self):
        # This test case tests an outer workflow continues to scheduling and handle
        # collection mapping properly after the last step of a subworkflow requires delayed
        # evaluation. Testing rescheduling and propagating connections within a subworkflow
        # is handled by the next test case.
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: second_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: outer_input
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      outputs:
        workflow_output:
          outputSource: random_lines/out_file1
      steps:
        random_lines:
          tool_id: random_lines1
          state:
            num_lines: 2
            input:
              $link: inner_input
            seed_source:
              seed_source_selector: set_seed
              seed: asdf
    in:
      inner_input: first_cat/out_file1
  split:
    tool_id: split
    in:
      input1: nested_workflow/workflow_output
  second_cat:
    tool_id: cat_list
    in:
      input1: split/output

test_data:
  outer_input:
    value: 1.bed
    type: File
""",
                history_id=history_id,
                wait=True,
                round_trip_format_conversion=True,
            )
            assert (
                self.dataset_populator.get_history_dataset_content(history_id)
                == "chr6\t108722976\t108723115\tCCDS5067.1_cds_0_0_chr6_108722977_f\t0\t+\nchrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n"
            )
            # assert self.dataset_populator.get_history_dataset_content(history_id) == "chr16\t142908\t143003\tCCDS10397.1_cds_0_0_chr16_142909_f\t0\t+\nchrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n"

    @skip_without_tool("cat_list")
    @skip_without_tool("random_lines1")
    @skip_without_tool("split")
    def test_subworkflow_recover_mapping_2(self):
        # Like the above test case, this test case tests an outer workflow continues to
        # schedule and handle collection mapping properly after a subworkflow needs to be
        # delayed, but this also tests recovering and handling scheduling within the subworkflow
        # since the delayed step (split) isn't the last step of the subworkflow.
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: second_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: outer_input
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      outputs:
        workflow_output:
          outputSource: inner_cat/out_file1
      steps:
        random_lines:
          tool_id: random_lines1
          in:
            input: inner_input
            num_lines:
              default: 2
            seed_source|seed_source_selector:
              default: set_seed
            seed_source|seed:
              default: asdf
        split:
          tool_id: split
          in:
            input1: random_lines/out_file1
        inner_cat:
          tool_id: cat1
          in:
            input1: split/output
    in:
      inner_input: first_cat/out_file1
  second_cat:
    tool_id: cat_list
    in:
      input1: nested_workflow/workflow_output
""",
                test_data="""
outer_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                round_trip_format_conversion=True,
            )
            assert (
                self.dataset_populator.get_history_dataset_content(history_id)
                == "chr6\t108722976\t108723115\tCCDS5067.1_cds_0_0_chr6_108722977_f\t0\t+\nchrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n"
            )

    @skip_without_tool("cat_list")
    @skip_without_tool("random_lines1")
    @skip_without_tool("split")
    def test_recover_mapping_in_subworkflow(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  outer_output:
    outputSource: second_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: outer_input
  nested_workflow:
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
      outputs:
        workflow_output:
          outputSource: split/output
      steps:
        random_lines:
          tool_id: random_lines1
          state:
            num_lines: 2
            input:
              $link: inner_input
            seed_source:
              seed_source_selector: set_seed
              seed: asdf
        split:
          tool_id: split
          in:
            input1: random_lines/out_file1
    in:
      inner_input: first_cat/out_file1
  second_cat:
    tool_id: cat_list
    in:
      input1: nested_workflow/workflow_output
""",
                test_data="""
outer_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                round_trip_format_conversion=True,
            )
            assert (
                self.dataset_populator.get_history_dataset_content(history_id)
                == "chr6\t108722976\t108723115\tCCDS5067.1_cds_0_0_chr6_108722977_f\t0\t+\nchrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n"
            )

    @skip_without_tool("empty_list")
    @skip_without_tool("count_list")
    @skip_without_tool("random_lines1")
    def test_empty_list_mapping(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  count_list:
    outputSource: count_list/out_file1
steps:
  empty_list:
    tool_id: empty_list
    in:
      input1: input1
  random_lines:
    tool_id: random_lines1
    state:
      num_lines: 2
      input:
        $link: empty_list/output
      seed_source:
        seed_source_selector: set_seed
        seed: asdf
  count_list:
    tool_id: count_list
    in:
      input1: random_lines/out_file1
""",
                test_data="""
input1:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
            )
            assert "0\n" == self.dataset_populator.get_history_dataset_content(history_id)

    def test_subworkflow_map_over_data_column(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input:
    collection_type: list
outputs:
  reduced:
    outputSource: list:list reduction/out_file1
steps:
  subworkflow:
    in:
      input collection:
        source: input
      input dataset:
        source: input
    run:
      class: GalaxyWorkflow
      inputs:
        input dataset:
          type: data
        input collection:
          collection_type: list
      outputs:
        subworkflow_out:
          outputSource: join out/out_file1
      steps:
        join out:
          tool_id: comp1
          tool_state:
            field1: '1'
            field2: '1'
          in:
            input1:
              source: input dataset
            input2:
              source: input collection
  list:list reduction:
    tool_id: cat_list
    in:
      input1:
        source: subworkflow/subworkflow_out
test_data:
  input:
    collection_type: list
    elements:
      - identifier: 1
        content: A  1
        ext: tabular
      - identifier: 2
        content: B  2
        ext: tabular
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )

    @skip_without_tool("implicit_conversion_format_input")
    def test_run_with_implicit_collection_map_over(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  collection: collection
steps:
  map_over:
    tool_id: implicit_conversion_format_input
    in:
      input1: collection
test_data:
  collection:
    collection_type: list
    elements:
      - identifier: 1
        value: 1.fasta.gz
        type: File
""",
                history_id=history_id,
                assert_ok=True,
            )

    @skip_without_tool("random_lines1")
    def test_change_datatype_collection_map_over(self):
        with self.dataset_populator.test_history() as history_id:
            jobs_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  text_input1: collection
steps:
  map_over:
    tool_id: random_lines1
    in:
      input: text_input1
    out:
        out_file1:
          change_datatype: csv
""",
                test_data="""
text_input1:
  collection_type: "list:paired"
""",
                history_id=history_id,
            )
            hdca = self.dataset_populator.get_history_collection_details(history_id=jobs_summary.history_id, hid=4)
            assert hdca["collection_type"] == "list:paired"
            assert len(hdca["elements"][0]["object"]["elements"]) == 2
            forward, reverse = hdca["elements"][0]["object"]["elements"]
            assert forward["object"]["file_ext"] == "csv"
            assert reverse["object"]["file_ext"] == "csv"

    @skip_without_tool("collection_split_on_column")
    def test_change_datatype_discovered_outputs(self):
        with self.dataset_populator.test_history() as history_id:
            jobs_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input: data
steps:
  split:
    tool_id: collection_split_on_column
    in:
      input1: input
    out:
        split_output:
          change_datatype: csv
outputs:
  output:
    outputSource: split/split_output
test_data:
  input: "1\t2\t3"
""",
                history_id=history_id,
            )
            inv = self.workflow_populator.get_invocation(jobs_summary.invocation_id, step_details=True)
            details = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=inv["output_collections"]["output"]["id"]
            )
            assert details["elements"][0]["object"]["file_ext"] == "csv"

    @skip_without_tool("collection_creates_pair")
    def test_change_datatype_static_collection_output(self):
        # The collection here is structured up front, so its elements already exist when the
        # action runs - the counterpart to test_change_datatype_discovered_outputs, where they
        # do not and the action has to be deferred to discovery instead.
        with self.dataset_populator.test_history() as history_id:
            jobs_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input: data
steps:
  split:
    tool_id: collection_creates_pair
    in:
      input1: input
    out:
        paired_output:
          change_datatype: csv
outputs:
  output:
    outputSource: split/paired_output
test_data:
  input: "1\n2\n3\n4"
""",
                history_id=history_id,
            )
            inv = self.workflow_populator.get_invocation(jobs_summary.invocation_id, step_details=True)
            details = self.dataset_populator.get_history_collection_details(
                history_id=history_id, content_id=inv["output_collections"]["output"]["id"]
            )
            # Both, so that changing only the first element would still fail.
            forward, reverse = details["elements"]
            assert forward["object"]["file_ext"] == "csv"
            assert reverse["object"]["file_ext"] == "csv"

    @skip_without_tool("collection_type_source_map_over")
    def test_mapping_and_subcollection_mapping(self):
        with self.dataset_populator.test_history() as history_id:
            jobs_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  text_input1: collection
steps:
  map_over:
    tool_id: collection_type_source_map_over
    in:
      input_collect: text_input1
""",
                test_data="""
text_input1:
  collection_type: "list:paired"
""",
                history_id=history_id,
            )
            hdca = self.dataset_populator.get_history_collection_details(history_id=jobs_summary.history_id, hid=1)
            assert hdca["collection_type"] == "list:paired"
            assert len(hdca["elements"][0]["object"]["elements"]) == 2

    @skip_without_tool("empty_list")
    @skip_without_tool("count_multi_file")
    @skip_without_tool("random_lines1")
    def test_empty_list_reduction(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  count_multi_file:
    outputSource: count_multi_file/out_file1
steps:
  empty_list:
    tool_id: empty_list
    in:
      input1: input1
  random_lines:
    tool_id: random_lines1
    state:
      num_lines: 2
      input:
        $link: empty_list/output
      seed_source:
        seed_source_selector: set_seed
        seed: asdf
  count_multi_file:
    tool_id: count_multi_file
    in:
      input1: random_lines/out_file1
""",
                test_data="""
input1:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                round_trip_format_conversion=True,
            )
            assert "0\n" == self.dataset_populator.get_history_dataset_content(history_id)

    @skip_without_tool("cat")
    def test_cancel_new_workflow_when_history_deleted(self):
        with self.dataset_populator.test_history() as history_id:
            # Invoke a workflow with a pause step.
            uploaded_workflow_id, invocation_id = self._invoke_paused_workflow(history_id)

            # There is no pause of anything in here, so likely the invocation is
            # is still in a new state. If it isn't that is fine, continue with the
            # test it will just happen to test the same thing as below.

            # Wait for all the datasets to complete, make sure the workflow invocation
            # is not complete.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            self._delete(f"histories/{history_id}")

            invocation_cancelled = self._wait_for_invocation_state(uploaded_workflow_id, invocation_id, "cancelled")
            workflow_details = self._invocation_details(uploaded_workflow_id, invocation_id)
            assert len(workflow_details["messages"]) == 1
            message = workflow_details["messages"][0]
            assert message["history_id"] == history_id
            assert message["reason"] == "history_deleted"

            assert invocation_cancelled, "Workflow state is not cancelled..."

    @skip_without_tool("cat")
    def test_cancel_ready_workflow_when_history_deleted(self):
        # Same as previous test but make sure invocation isn't a new state before
        # cancelling.
        with self.dataset_populator.test_history() as history_id:
            # Invoke a workflow with a pause step.
            uploaded_workflow_id, invocation_id = self._invoke_paused_workflow(history_id)

            # Wait for at least one scheduling step.
            self._wait_for_invocation_non_new(uploaded_workflow_id, invocation_id)

            # Wait for all the datasets to complete, make sure the workflow invocation
            # is not complete.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            self._delete(f"histories/{history_id}")

            invocation_cancelled = self._wait_for_invocation_state(uploaded_workflow_id, invocation_id, "cancelled")
            assert invocation_cancelled, "Workflow state is not cancelled..."
            workflow_details = self._invocation_details(uploaded_workflow_id, invocation_id)
            assert len(workflow_details["messages"]) == 1
            message = workflow_details["messages"][0]
            assert message["history_id"] == history_id
            assert message["reason"] == "history_deleted"

    @skip_without_tool("cat")
    def test_workflow_pause(self):
        with self.dataset_populator.test_history() as history_id:
            # Invoke a workflow with a pause step.
            uploaded_workflow_id, invocation_id = self._invoke_paused_workflow(history_id)

            # Wait for at least one scheduling step.
            self._wait_for_invocation_non_new(uploaded_workflow_id, invocation_id)

            # Make sure the history didn't enter a failed state in there.
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            # Assert the workflow hasn't finished scheduling, we can be pretty sure we
            # are at the pause step in this case then.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            # Review the paused steps to allow the workflow to continue.
            self.__review_paused_steps(uploaded_workflow_id, invocation_id, order_index=2, action=True)

            # Wait for the workflow to finish and ensure both the invocation
            # and the history are in valid states.
            self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

    @skip_without_tool("cat")
    def test_workflow_pause_cancel(self):
        with self.dataset_populator.test_history() as history_id:
            # Invoke a workflow with a pause step.
            uploaded_workflow_id, invocation_id = self._invoke_paused_workflow(history_id)

            # Wait for at least one scheduling step.
            self._wait_for_invocation_non_new(uploaded_workflow_id, invocation_id)

            # Make sure the history didn't enter a failed state in there.
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            # Assert the workflow hasn't finished scheduling, we can be pretty sure we
            # are at the pause step in this case then.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            # Review the paused workflow and cancel it at the paused step.
            self.__review_paused_steps(uploaded_workflow_id, invocation_id, order_index=2, action=False)

            # Ensure the workflow eventually becomes cancelled.
            invocation_cancelled = self._wait_for_invocation_state(uploaded_workflow_id, invocation_id, "cancelled")
            workflow_details = self._invocation_details(uploaded_workflow_id, invocation_id)
            assert len(workflow_details["messages"]) == 1
            message = workflow_details["messages"][0]
            assert "workflow_step_id" in message
            assert message["reason"] == "cancelled_on_review"
            assert invocation_cancelled, "Workflow state is not cancelled..."

    @skip_without_tool("head")
    def test_workflow_map_reduce_pause(self):
        with self.dataset_populator.test_history() as history_id:
            workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_map_reduce_pause")
            uploaded_workflow_id = self.workflow_populator.create_workflow(workflow)
            hda1 = self.dataset_populator.new_dataset(history_id, content="reviewed\nunreviewed")
            fetch_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["1\n2\n3", "4\n5\n6"]
            ).json()
            hdca1 = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
            index_map = {
                "0": self._ds_entry(hda1),
                "1": self._ds_entry(hdca1),
            }
            invocation_id = self.__invoke_workflow(uploaded_workflow_id, inputs=index_map, history_id=history_id)

            # Wait for at least one scheduling step.
            self._wait_for_invocation_non_new(uploaded_workflow_id, invocation_id)

            # Make sure the history didn't enter a failed state in there.
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            # Assert the workflow hasn't finished scheduling, we can be pretty sure we
            # are at the pause step in this case then.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            self.__review_paused_steps(uploaded_workflow_id, invocation_id, order_index=4, action=True)
            self.workflow_populator.wait_for_invocation_and_completion(invocation_id)
            assert "reviewed\n1\nreviewed\n4\n" == self.dataset_populator.get_history_dataset_content(history_id)

    @skip_without_tool("cat")
    def test_cancel_workflow_invocation(self):
        with self.dataset_populator.test_history() as history_id:
            # Invoke a workflow with a pause step.
            uploaded_workflow_id, invocation_id = self._invoke_paused_workflow(history_id)

            # Wait for at least one scheduling step.
            self._wait_for_invocation_non_new(uploaded_workflow_id, invocation_id)

            # Make sure the history didn't enter a failed state in there.
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            # Assert the workflow hasn't finished scheduling, we can be pretty sure we
            # are at the pause step in this case then.
            self._assert_invocation_non_terminal(uploaded_workflow_id, invocation_id)

            invocation_url = self._api_url(f"workflows/{uploaded_workflow_id}/usage/{invocation_id}", use_key=True)
            delete_response = delete(invocation_url)
            self._assert_status_code_is(delete_response, 200)
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id,
                workflow_id=uploaded_workflow_id,
                invocation_id=invocation_id,
                assert_ok=False,
            )
            invocation = self._invocation_details(uploaded_workflow_id, invocation_id)
            assert invocation["state"] == "cancelled"
            message = invocation["messages"][0]
            assert message["reason"] == "user_request"

    @skip_without_tool("collection_creates_dynamic_nested")
    def test_cancel_workflow_invocation_deletes_jobs(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  list_input:
    type: collection
    collection_type: list
steps:
  first_step:
    tool_id: cat_data_and_sleep
    in:
      input1: list_input
    state:
      sleep_time: 60
  subworkflow_step:
    run:
      class: GalaxyWorkflow
      inputs:
        list_input:
          type: collection
          collection_type: list
      steps:
        intermediate_step:
          tool_id: identifier_multiple
          in:
            input1: list_input
      subworkflow:
    in:
      list_input: first_step/out_file1
test_data:
  list_input:
    collection_type: list
    elements:
      - identifier: 1
        content: A
      - identifier: 2
        content: B
""",
                history_id=history_id,
                wait=False,
            )
            # wait_for_invocation just waits until scheduling complete, not jobs or subworkflow invocations
            self.workflow_populator.wait_for_invocation(summary.history_id, summary.invocation_id, assert_ok=True)
            invocation_before_cancellation = self.workflow_populator.get_invocation(summary.invocation_id)
            subworkflow_invocation_id = invocation_before_cancellation["steps"][2]["subworkflow_invocation_id"]
            self.workflow_populator.cancel_invocation(summary.invocation_id)
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id,
                workflow_id=summary.workflow_id,
                invocation_id=summary.invocation_id,
                assert_ok=False,
            )
            invocation_jobs = self.workflow_populator.get_invocation_jobs(summary.invocation_id)
            for job in invocation_jobs:
                assert job["state"] == "deleted"
            subworkflow_invocation_jobs = self.workflow_populator.get_invocation_jobs(subworkflow_invocation_id)
            for job in subworkflow_invocation_jobs:
                assert job["state"] == "deleted"

    def test_workflow_failed_output_not_found(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs: []
steps:
  create_2:
    tool_id: create_2
    state:
      sleep_time: 0
  first_cat1:
    tool_id: cat
    in:
      input1: create_2/does_not_exist
 """,
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert invocation["state"] == "failed"
        assert len(invocation["messages"]) == 1
        message = invocation["messages"][0]
        assert message["reason"] == "output_not_found"
        assert message["workflow_step_id"] == 1
        assert message["dependent_workflow_step_id"] == 0

    def test_workflow_warning_workflow_output_not_found(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs: []
steps:
  create_2:
    tool_id: create_2
    state:
      sleep_time: 0
outputs:
  main_out:
    outputSource: create_2/does_not_exist
 """,
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        invocation = self.workflow_populator.wait_for_invocation_and_completion(summary.invocation_id)
        assert len(invocation["messages"]) == 1
        message = invocation["messages"][0]
        assert message["reason"] == "workflow_output_not_found"
        assert "workflow_step_id" in message
        assert message["output_name"] == "does_not_exist"

    @skip_without_tool("__APPLY_RULES__")
    @skip_without_tool("job_properties")
    def test_workflow_failed_input_not_ok(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  apply:
    tool_id: __APPLY_RULES__
    in:
      input: job_props/list_output
    state:
      rules:
        rules:
          - type: add_column_metadata
            value: identifier0
        mapping:
          - type: list_identifiers
            columns: [0]
        """,
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
        assert invocation_details["state"] == "failed"
        assert len(invocation_details["messages"]) == 1
        message = invocation_details["messages"][0]
        assert message["reason"] == "dataset_failed"
        assert message["workflow_step_id"] == 1

    @skip_without_tool("job_properties")
    @skip_without_tool("gx_text")
    def test_workflow_failed_parameter_input_not_ok(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
steps:
  job_props:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  consume_param:
    tool_id: gx_text
    in:
      parameter: job_props/out_file1
""",
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert invocation["state"] == "failed"
        assert len(invocation["messages"]) == 1
        message = invocation["messages"][0]
        assert message["reason"] == "dataset_failed"
        assert message["workflow_step_id"] == 1
        assert message["dependent_workflow_step_id"] == 0

    @skip_without_tool("__RELABEL_FROM_FILE__")
    def test_workflow_failed_with_message_exception(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list
    type: collection
  relabel_file:
    type: data
steps:
  relabel:
    tool_id: __RELABEL_FROM_FILE__
    in:
      input: input_collection
      how|labels: relabel_file
test_data:
  input_collection:
    collection_type: "list:list"
  relabel_file:
    value: 1.bed
    type: File
        """,
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
        assert invocation_details["state"] == "failed"
        assert len(invocation_details["messages"]) == 1
        message = invocation_details["messages"][0]
        assert message["reason"] == "unexpected_failure"
        assert message["workflow_step_id"] == 2
        assert "Invalid new collection identifier" in message["details"]

    @skip_without_tool("__RELABEL_FROM_FILE__")
    def test_relabel_from_file_rejects_non_utf8_labels(self, history_id):
        # Regression test: a non-UTF-8 labels file (for example UTF-16) should
        # fail with a clear MessageException rather than crash on decode.
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list
    type: collection
  relabel_file:
    type: data
steps:
  relabel:
    tool_id: __RELABEL_FROM_FILE__
    in:
      input: input_collection
      how|labels: relabel_file
test_data:
  input_collection:
    collection_type: list
    elements:
      - identifier: A
        content: "alpha"
      - identifier: B
        content: "beta"
  relabel_file:
    value: random-file
    type: File
        """,
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
        assert invocation_details["state"] == "failed"
        assert len(invocation_details["messages"]) == 1
        message = invocation_details["messages"][0]
        assert "UTF-8" in message["details"]

    @skip_without_tool("__RELABEL_FROM_FILE__")
    @skip_without_tool("job_properties")
    @skip_without_tool("cat1")
    def test_relabel_from_file_with_paused_labels_does_not_crash(self, history_id):
        # Regression test for https://github.com/galaxyproject/galaxy/issues/22520:
        # a PAUSED HDA wired as the labels input to __RELABEL_FROM_FILE__ used to
        # crash produce_outputs with FileNotFoundError.
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_c:
    type: collection
    collection_type: list
steps:
  failing_step:
    tool_id: job_properties
    state:
      thebool: true
      failbool: true
  paused_labels:
    tool_id: cat1
    in:
      input1: failing_step/out_file1
  relabel:
    tool_id: "__RELABEL_FROM_FILE__"
    in:
      input: input_c
      how|labels: paused_labels/out_file1
""",
            test_data="""
input_c:
  collection_type: list
  elements:
    - identifier: i1
      content: "A"
""",
            history_id=history_id,
            wait=False,
            assert_ok=False,
        )
        invocation_id = summary.invocation_id

        def cat1_paused():
            for j in self._history_jobs(history_id):
                if j.get("tool_id") == "cat1" and j.get("state") == "paused":
                    return True
            return None

        try:
            wait_on(cat1_paused, "cat1 job to be paused after upstream failure")
            # Give the scheduler a couple of iterations to attempt the relabel step.
            time.sleep(3)

            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            assert invocation["state"] != "failed", f"Relabel step crashed on paused input; invocation: {invocation}"
            relabel_jobs = [j for j in self._history_jobs(history_id) if j.get("tool_id") == "__RELABEL_FROM_FILE__"]
            for rj in relabel_jobs:
                assert rj["state"] != "error", f"Relabel produced an errored job: {rj}"
        finally:
            self.workflow_populator.cancel_invocation(invocation_id)

    @skip_without_tool("identifier_multiple")
    def test_invocation_map_over(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list
    type: collection
outputs:
  main_out:
    outputSource: subworkflow/sub_out
steps:
  subworkflow:
    in:
      data_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        data_input:
          type: data
      outputs:
        sub_out:
          outputSource: output_step/output1
      steps:
        intermediate_step:
          tool_id: identifier_multiple
          in:
            input1: data_input
        output_step:
          tool_id: identifier_multiple
          in:
            input1: intermediate_step/output1
test_data:
  input_collection:
    collection_type: list
    elements:
      - identifier: 1
        content: A
      - identifier: 2
        content: B
        """,
            history_id=history_id,
            assert_ok=True,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        # For consistency and conditional subworkflow steps this really needs to remain
        # a collection and not get reduced.
        assert "main_out" in invocation["output_collections"], invocation
        hdca_details = self.dataset_populator.get_history_collection_details(history_id)
        assert hdca_details["collection_type"] == "list"
        elements = hdca_details["elements"]
        assert len(elements) == 2
        assert elements[0]["element_identifier"] == "1"
        assert elements[0]["element_type"] == "hda"
        hda_id = elements[0]["object"]["id"]
        hda_content = self.dataset_populator.get_history_dataset_content(history_id, content_id=hda_id)
        assert hda_content.strip() == "1"

    @skip_without_tool("identifier_multiple")
    def test_invocation_double_map_over(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list:list
    type: collection
outputs:
  main_out:
    outputSource: subworkflow/sub_out
steps:
  subworkflow:
    in:
      data_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        data_input:
          type: data
      outputs:
        sub_out:
          outputSource: output_step/output1
      steps:
        intermediate_step:
          tool_id: identifier_single
          in:
            input1: data_input
        output_step:
          tool_id: identifier_single
          in:
            input1: intermediate_step/output1
test_data:
  input_collection:
    collection_type: list:list
        """,
            history_id=history_id,
            assert_ok=True,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        # For consistency and conditional subworkflow steps this really needs to remain
        # a collection and not get reduced.
        assert "main_out" in invocation["output_collections"], invocation
        hdca_details = self.dataset_populator.get_history_collection_details(history_id)
        assert hdca_details["collection_type"] == "list:list"
        elements = hdca_details["elements"]
        assert len(elements) == 1
        assert elements[0]["element_identifier"] == "test_level_1"

    @skip_without_tool("identifier_multiple")
    def test_invocation_map_over_inner_collection(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list:list
    type: collection
outputs:
  main_out:
    outputSource: subworkflow/sub_out
steps:
  subworkflow:
    in:
      list_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        list_input:
          type: collection
          collection_type: list
      outputs:
        sub_out:
          outputSource: output_step/output1
      steps:
        intermediate_step:
          tool_id: identifier_multiple
          in:
            input1: list_input
        output_step:
          tool_id: identifier_multiple
          in:
            input1: intermediate_step/output1
test_data:
  input_collection:
    collection_type: list:list
        """,
            history_id=history_id,
            assert_ok=True,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert "main_out" in invocation["output_collections"], invocation
        input_hdca_details = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["inputs"]["0"]["id"]
        )
        assert input_hdca_details["collection_type"] == "list:list"
        assert len(input_hdca_details["elements"]) == 1
        assert input_hdca_details["elements"][0]["element_identifier"] == "test_level_1"
        hdca_details = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["output_collections"]["main_out"]["id"]
        )
        assert hdca_details["collection_type"] == "list"
        elements = hdca_details["elements"]
        assert len(elements) == 1
        assert elements[0]["element_identifier"] == "test_level_1"
        assert elements[0]["element_type"] == "hda"

    @skip_without_tool("identifier_multiple")
    def test_invocation_map_over_inner_collection_with_tool_collection_input(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list:list
    type: collection
outputs:
  main_out:
    outputSource: subworkflow/sub_out
steps:
  subworkflow:
    in:
      list_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        list_input:
          type: collection
          collection_type: list
      outputs:
        sub_out:
          outputSource: output_step/output1
      steps:
        output_step:
          tool_id: identifier_all_collection_types
          in:
            input1: list_input
test_data:
  input_collection:
    collection_type: list:list
        """,
            history_id=history_id,
            assert_ok=True,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert "main_out" in invocation["output_collections"], invocation
        input_hdca_details = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["inputs"]["0"]["id"]
        )
        assert input_hdca_details["collection_type"] == "list:list"
        assert len(input_hdca_details["elements"]) == 1
        assert input_hdca_details["elements"][0]["element_identifier"] == "test_level_1"
        hdca_details = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["output_collections"]["main_out"]["id"]
        )
        assert hdca_details["collection_type"] == "list"
        elements = hdca_details["elements"]
        assert len(elements) == 1
        assert elements[0]["element_identifier"] == "test_level_1"
        assert elements[0]["element_type"] == "hda"

    @skip_without_tool("identifier_multiple")
    def test_invocation_double_map_over_inner_collection_with_tool_collection_input(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_collection:
    collection_type: list:list:list
    type: collection
outputs:
  main_out:
    outputSource: subworkflow/sub_out
steps:
  subworkflow:
    in:
      list_input: input_collection
    run:
      class: GalaxyWorkflow
      inputs:
        list_input:
          type: collection
          collection_type: list
      outputs:
        sub_out:
          outputSource: output_step/output1
      steps:
        output_step:
          tool_id: identifier_all_collection_types
          in:
            input1: list_input
test_data:
  input_collection:
    collection_type: list:list:list
        """,
            history_id=history_id,
            assert_ok=True,
            wait=True,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert "main_out" in invocation["output_collections"], invocation
        input_hdca_details = self.dataset_populator.get_history_collection_details(
            history_id, content_id=invocation["inputs"]["0"]["id"]
        )
        assert input_hdca_details["collection_type"] == "list:list:list"
        assert len(input_hdca_details["elements"]) == 1
        assert input_hdca_details["elements"][0]["element_identifier"] == "test_level_2"

    @skip_without_tool("cat")
    def test_pause_outputs_with_deleted_inputs(self):
        self._deleted_inputs_workflow(purge=False)

    @skip_without_tool("cat")
    def test_error_outputs_with_purged_inputs(self):
        self._deleted_inputs_workflow(purge=True)

    def _deleted_inputs_workflow(self, purge):
        # We run a workflow on a collection with a deleted element.
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
  second_cat:
    tool_id: cat
    in:
      input1: first_cat/out_file1
""")
            DELETED = 0
            PAUSED_1 = 1
            PAUSED_2 = 2
            fetch_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=[("sample1-1", "1 2 3")], wait=True
            ).json()
            hdca1 = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
            deleted_id = hdca1["elements"][DELETED]["object"]["id"]
            self.dataset_populator.delete_dataset(
                history_id=history_id, content_id=deleted_id, purge=purge, wait_for_purge=True
            )
            label_map = {"input1": self._ds_entry(hdca1)}
            workflow_request = dict(
                history=f"hist_id={history_id}",
                ds_map=self.workflow_populator.build_ds_map(workflow_id, label_map),
            )
            r = self.workflow_populator.invoke_workflow_raw(workflow_id, workflow_request)
            self._assert_status_code_is(r, 200)
            invocation_id = r.json()["id"]
            # If this starts failing we may have prevented running workflows on collections with deleted members,
            # in which case we can disable this test.
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=workflow_id, invocation_id=invocation_id, assert_ok=False
            )
            contents = self.__history_contents(history_id)
            datasets = [content for content in contents if content["history_content_type"] == "dataset"]
            assert datasets[DELETED]["deleted"]
            state = "error" if purge else "paused"
            assert datasets[PAUSED_1]["state"] == state
            assert datasets[PAUSED_2]["state"] == "paused"

    @skip_without_tool("cat")
    def test_workflow_with_deleted_dataset_step_parameter(self):
        """Verify workflow fails gracefully when a step parameter references a deleted dataset.

        The pause ensures deletion happens after the initial parameter validation.
        """
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: data
steps:
  the_pause:
    type: pause
    in:
      input: input1
  first_cat:
    tool_id: cat
    in:
      input1: the_pause
""")
            valid_hda = self.dataset_populator.new_dataset(history_id, wait=True)
            to_delete_hda = self.dataset_populator.new_dataset(history_id, wait=True)
            to_delete_id = to_delete_hda["id"]
            # Pass the to-be-deleted dataset as a step parameter override for the cat step
            # (step order_index 2). This passes initial validation because the dataset
            # is still valid at invocation time.
            invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                workflow_id,
                history_id=history_id,
                inputs={"input1": {"src": "hda", "id": valid_hda["id"]}},
                request={
                    "parameters": dumps({"2": {"input1": {"src": "hda", "id": to_delete_id}}}),
                    "parameters_normalized": True,
                },
                inputs_by="name",
            )
            # Ensure the parameter override is initially valid before deleting its dataset.
            assert self._wait_for_invocation_state(workflow_id, invocation_id, "ready")
            # The scheduler revalidates the override while the invocation is paused.
            self.dataset_populator.delete_dataset(history_id=history_id, content_id=to_delete_id, purge=False)
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id,
                workflow_id=workflow_id,
                invocation_id=invocation_id,
                assert_ok=False,
            )
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            assert invocation["state"] == "failed", invocation
            assert len(invocation["messages"]) == 1
            message = invocation["messages"][0]
            assert message["reason"] == "step_input_deleted"
            assert message["hda_id"] == to_delete_id
            assert "the previously selected dataset has been deleted" in message["details"]

    def test_run_with_implicit_connection(self):
        with self.dataset_populator.test_history() as history_id:
            run_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: test_input
  the_pause:
    type: pause
    in:
      input: first_cat/out_file1
  second_cat:
    tool_id: cat1
    in:
      input1: the_pause
  third_cat:
    tool_id: random_lines1
    in:
      $step: second_cat
    state:
      num_lines: 1
      input:
        $link: test_input
      seed_source:
        seed_source_selector: set_seed
        seed: asdf
""",
                test_data={"test_input": "hello world"},
                history_id=history_id,
                wait=False,
                round_trip_format_conversion=True,
            )
            history_id = run_summary.history_id
            workflow_id = run_summary.workflow_id
            invocation_id = run_summary.invocation_id
            # Wait for first two jobs to be scheduled - upload and first cat.
            wait_on(lambda: len(self._history_jobs(history_id)) >= 2 or None, "history jobs")
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            invocation = self._invocation_details(workflow_id, invocation_id)
            assert invocation["state"] not in ("scheduled", "completed"), invocation
            # Expect two jobs - the upload and first cat. randomlines shouldn't run
            # it is implicitly dependent on second cat.
            self._assert_history_job_count(history_id, 2)

            self.__review_paused_steps(workflow_id, invocation_id, order_index=2, action=True)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
            self._assert_history_job_count(history_id, 4)

    @pytest.mark.parametrize(
        "field",
        ["preferred_object_store_id", "preferred_outputs_object_store_id", "preferred_intermediate_object_store_id"],
    )
    def test_run_with_unselectable_object_store_creates_no_history(self, field):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        history_name = f"invalid object store history {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, field: "not_an_object_store"},
        )
        self._assert_status_code_is(response, 400)
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @pytest.mark.parametrize(
        "storage_options,error",
        [
            ({"effective_outputs": [{"output_name": "out"}]}, "Cannot declare effective outputs"),
            (
                {"preferred_object_store_id": "general", "preferred_outputs_object_store_id": "outputs"},
                "May specify either 'preferred_object_store_id'",
            ),
            (
                {"preferred_object_store_id": "general", "preferred_intermediate_object_store_id": "intermediate"},
                "May specify either 'preferred_object_store_id'",
            ),
        ],
    )
    def test_run_with_invalid_storage_routing_creates_no_history(self, storage_options, error):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        history_name = f"invalid storage routing history {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, **storage_options},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, error)
        assert not self.workflow_populator.workflow_invocations(workflow_id)
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_run_with_unknown_on_complete_action_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        history_name = f"unknown completion action history {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, "on_complete": [{"not_an_action": {}}]},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Unknown on_complete action 'not_an_action'")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @pytest.mark.parametrize(
        "parameter_type,value",
        [
            ("text", 5),
            ("text", 5.5),
            ("text", True),
            ("integer", "abc"),
            ("integer", 5.5),
            ("integer", True),
            ("[integer]", [5, 5.5]),
            ("float", "abc"),
            ("float", False),
            ("boolean", "maybe"),
            ("boolean", 1),
            ("color", "#12345"),
        ],
    )
    def test_run_with_parameter_input_of_wrong_type(self, history_id, parameter_type, value):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  parameter:
    type: {parameter_type}
steps: []
""")
        response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"parameter": value}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        required = {
            "text": "a string",
            "integer": "an integer",
            "float": "a float",
            "boolean": "a boolean",
            "color": "a color in the format #RRGGBB or a color name",
        }
        assert_error_message_contains(response, f"parameter: {required[parameter_type.strip('[]')]} is required")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []

    @pytest.mark.parametrize(
        "parameter_type,value", [("integer", "5"), ("integer", 5.0), ("float", "0.5"), ("boolean", "true")]
    )
    def test_run_with_convertible_parameter_input(self, history_id, parameter_type, value):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  parameter: {parameter_type}
steps: []
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"parameter": value}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == value

    @pytest.mark.parametrize(
        "parameter_type,invalid_value,valid_value,message",
        [
            ("text", "c", "a", "parameter: an invalid option ('c') was selected"),
            ("[text]", ["a", "c"], ["a", "b"], "parameter: invalid options ('c') were selected"),
        ],
    )
    def test_run_with_parameter_input_not_in_restrictions(
        self, history_id, parameter_type, invalid_value, valid_value, message
    ):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  parameter:
    type: {parameter_type}
    restrictions: ["a", "b"]
steps: []
""")
        response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"parameter": invalid_value}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, message)
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"parameter": valid_value}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == valid_value

    def test_run_with_parameter_input_restriction_label(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parameter:
    type: text
    restrictions:
      - value: a
        label: Option A
steps: []
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"parameter": "Option A"}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == "a"

    def test_run_with_parameter_input_not_in_suggestions(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parameter:
    type: text
    suggestions: ["a", "b"]
steps: []
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"parameter": "c"}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == "c"

    def test_run_with_optional_parameter_input_empty(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parameter:
    type: integer
    optional: true
steps: []
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"parameter": ""}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == ""

    def test_run_with_multiple_text_parameter_input_validated_per_value(self, history_id):
        workflow_id = self._upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  parameter:
    type: [text]
    validators:
      - type: regex
        expression: "^a.*$"
        message: must start with a
steps: []
""",
            client_convert=False,
        )
        response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"parameter": ["a1", "b2"]}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "parameter: must start with a")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"parameter": ["a1", "a2"]}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == ["a1", "a2"]

    def test_run_with_dataset_for_collection_input(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps: []
""")
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"input1": {"src": "hda", "id": hda["id"]}}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "input1: a dataset collection is required")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []

    def test_run_with_dataset_url_for_collection_input_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps: []
""")
        history_name = f"dataset url for collection history {uuid4()}"
        input_request = {"src": "url", "url": "base64://MSAyIDM=", "ext": "txt"}
        response = self.workflow_populator.invoke_workflow(
            workflow_id, inputs={"input1": input_request}, request={"new_history_name": history_name}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "input1: a dataset collection is required")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_run_with_invalid_sample_sheet_uri_input_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps: []
""")
        history_name = f"invalid sample sheet history {uuid4()}"
        input_request = {
            "class": "Collection",
            "collection_type": "list",
            "rows": {"el1": ["a"]},
            "elements": [{"class": "File", "identifier": "el1", "url": "base64://MSAyIDM=", "ext": "txt"}],
        }
        response = self.workflow_populator.invoke_workflow(
            workflow_id, inputs={"input1": input_request}, request={"new_history_name": history_name}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Sample sheet metadata (column_definitions, rows) can only be used")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_run_with_mappable_collection_type(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps: []
""")
        hdca = self.dataset_collection_populator.create_list_of_list_in_history(history_id, wait=True).json()
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"input1": {"src": "hdca", "id": hdca["id"]}}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["inputs"]["0"]["id"] == hdca["id"]

    @pytest.mark.parametrize("declared_type,supplied_type", [("paired", "list"), ("list", "paired")])
    def test_run_with_incompatible_collection_type(self, history_id, declared_type, supplied_type):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: {declared_type}
steps: []
""")
        if supplied_type == "list":
            fetch_response = self.dataset_collection_populator.create_list_in_history(history_id, wait=True).json()
        else:
            fetch_response = self.dataset_collection_populator.create_pair_in_history(history_id, wait=True).json()
        hdca = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
        response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"input1": {"src": "hdca", "id": hdca["id"]}}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(
            response, f"input1: collection type '{supplied_type}' cannot be used for an input of collection type"
        )
        assert self.workflow_populator.workflow_invocations(workflow_id) == []

    def test_run_with_incompatible_collection_urls_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps: []
""")
        history_name = f"incompatible collection urls history {uuid4()}"
        input_request = {
            "class": "Collection",
            "collection_type": "paired",
            "elements": [
                {"class": "File", "identifier": identifier, "url": "base64://MSAyIDM=", "ext": "txt"}
                for identifier in ("forward", "reverse")
            ],
        }
        response = self.workflow_populator.invoke_workflow(
            workflow_id, inputs={"input1": input_request}, request={"new_history_name": history_name}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "input1: collection type 'paired' cannot be used for an input of")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_run_with_untyped_collection_input_accepts_any_collection_type(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: collection
steps: []
""")
        fetch_response = self.dataset_collection_populator.create_pair_in_history(history_id, wait=True).json()
        hdca = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"input1": {"src": "hdca", "id": hdca["id"]}}, inputs_by="name"
        )
        invocation = self.workflow_populator.get_invocation(invocation_id)
        assert invocation["inputs"]["0"]["id"] == hdca["id"]

    def test_run_with_deleted_inputs(self, history_id):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: data
  input2:
    type: collection
    collection_type: list
steps: []
""")
        hda = self.dataset_populator.new_dataset(history_id, wait=True)
        deleted_hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.delete_dataset(history_id, deleted_hda["id"])
        purged_hda = self.dataset_populator.new_dataset(history_id, wait=True)
        self.dataset_populator.delete_dataset(history_id, purged_hda["id"], purge=True, wait_for_purge=True)
        fetch_response = self.dataset_collection_populator.create_list_in_history(history_id, wait=True).json()
        hdca = self.dataset_collection_populator.wait_for_fetched_collection(fetch_response)
        deleted_fetch_response = self.dataset_collection_populator.create_list_in_history(history_id, wait=True).json()
        deleted_hdca = self.dataset_collection_populator.wait_for_fetched_collection(deleted_fetch_response)
        self._delete(f"histories/{history_id}/contents/dataset_collections/{deleted_hdca['id']}").raise_for_status()

        for inputs, message in [
            (
                {"input1": {"src": "hda", "id": deleted_hda["id"]}, "input2": {"src": "hdca", "id": hdca["id"]}},
                "input1: the selected dataset has been deleted",
            ),
            (
                {"input1": {"src": "hda", "id": hda["id"]}, "input2": {"src": "hdca", "id": deleted_hdca["id"]}},
                "input2: the selected dataset collection has been deleted",
            ),
            (
                {"input1": {"src": "hda", "id": purged_hda["id"]}, "input2": {"src": "hdca", "id": hdca["id"]}},
                "input1: the selected dataset has been deleted",
            ),
        ]:
            response = self.workflow_populator.invoke_workflow(
                workflow_id, history_id=history_id, inputs=inputs, inputs_by="name"
            )
            self._assert_status_code_is(response, 400)
            assert_error_message_contains(response, message)
        assert self.workflow_populator.workflow_invocations(workflow_id) == []

    def test_invalid_run_request_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parameter: integer
steps: []
""")
        history_name = f"invalid request history {uuid4()}"
        response = self.workflow_populator.invoke_workflow(
            workflow_id, inputs={"parameter": "abc"}, request={"new_history_name": history_name}, inputs_by="name"
        )
        self._assert_status_code_is(response, 400)
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_invalid_batch_entry_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  parameter:
    type: text
    validators:
      - type: regex
        expression: "^[A-Z]+$"
        message: Upper case letters only
steps: []
""",
            client_convert=False,
        )
        history_name = f"invalid batch entry history {uuid4()}"
        response = self.workflow_populator.invoke_workflow(
            workflow_id,
            inputs={"parameter": {"batch": True, "values": ["UPPER", "lower"]}},
            request={"new_history_name": history_name, "batch": True},
            inputs_by="name",
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "parameter: Upper case letters only")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_batch_values_without_batch_flag_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parameter: text
steps: []
""")
        history_name = f"batch values without batch history {uuid4()}"
        response = self.workflow_populator.invoke_workflow(
            workflow_id,
            inputs={"parameter": {"batch": True, "values": ["a", "b"]}},
            request={"new_history_name": history_name},
            inputs_by="name",
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Must specify 'batch' to use batch parameters.")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @skip_without_tool("validation_repeat")
    def test_invalid_step_parameter_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  validation:
    tool_id: validation_repeat
    state:
      r2:
        - text: "abd"
""")
        history_name = f"invalid step parameter history {uuid4()}"
        workflow_request = dict(
            new_history_name=history_name, parameters=dumps(dict(validation_repeat={"r2_0|text": ""}))
        )
        response = self.workflow_populator.invoke_workflow_raw(workflow_id, workflow_request)
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Error computing workflow step runtime state")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @skip_without_tool("test_data_source")
    @pytest.mark.parametrize("new_history", [False, True])
    @pytest.mark.parametrize("nested", [False, True])
    def test_run_with_workflow_incompatible_tool(self, history_id, new_history, nested):
        workflow = """
class: GalaxyWorkflow
steps:
  data_source:
    tool_id: test_data_source
"""
        if nested:
            workflow += """
  child:
    run:
      class: GalaxyWorkflow
      steps:
        data_source:
          tool_id: test_data_source
"""
        workflow_id = self._upload_yaml_workflow(workflow)
        history_name = f"incompatible workflow tool history {uuid4()}"
        target = {"new_history_name": history_name} if new_history else {"history_id": history_id}
        response = self.workflow_populator.invoke_workflow_raw(workflow_id, target)
        self._assert_status_code_is(response, 400)
        assert response.json()["err_msg"] == (
            "Workflow was not invoked; the following tools are not workflow-compatible: "
            "test_data_source (version 1.0.0)"
        )
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert self._history_jobs(history_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @skip_without_tool("test_data_source")
    @pytest.mark.parametrize("exact", [False, True])
    @pytest.mark.parametrize("nested", [False, True])
    def test_run_with_missing_and_incompatible_tools(self, exact, nested):
        workflow = """
class: GalaxyWorkflow
steps:
  data_source:
    tool_id: test_data_source
  missing:
    tool_id: nonexistent_tool
    tool_version: "0.1"
"""
        if nested:
            workflow += """
  child:
    run:
      class: GalaxyWorkflow
      steps:
        missing:
          tool_id: nonexistent_tool
          tool_version: "0.1"
        data_source:
          tool_id: test_data_source
"""
        workflow_id = self._upload_yaml_workflow(workflow)
        workflow = self._download_workflow(workflow_id)
        assert workflow["steps"]["1"]["tool_id"] == "nonexistent_tool"
        assert workflow["steps"]["1"]["tool_version"] == "0.1"
        history_name = f"missing workflow tool history {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, "require_exact_tool_versions": exact},
        )
        self._assert_status_code_is(response, 400)
        expected_tool = "nonexistent_tool (version 0.1)" if exact else "nonexistent_tool"
        assert response.json()["err_msg"] == (
            "Workflow was not invoked; the following required tools are not installed: " + expected_tool
        )
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @pytest.mark.parametrize("exact", [False, True])
    def test_run_with_nested_missing_tool_versions(self, exact):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  missing:
    tool_id: nonexistent_tool
    tool_version: "0.1"
  child:
    run:
      class: GalaxyWorkflow
      steps:
        repeated:
          tool_id: nonexistent_tool
          tool_version: "0.1"
        other_version:
          tool_id: nonexistent_tool
          tool_version: "0.2"
""")
        workflow = self._download_workflow(workflow_id)
        assert workflow["steps"]["0"]["tool_version"] == "0.1"
        child_steps = workflow["steps"]["1"]["subworkflow"]["steps"]
        assert child_steps["0"]["tool_version"] == "0.1"
        assert child_steps["1"]["tool_version"] == "0.2"
        history_name = f"nested missing workflow tool versions {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, "require_exact_tool_versions": exact},
        )
        self._assert_status_code_is(response, 400)
        expected_tools = (
            "nonexistent_tool (version 0.1), nonexistent_tool (version 0.2)" if exact else "nonexistent_tool"
        )
        assert response.json()["err_msg"] == (
            "Workflow was not invoked; the following required tools are not installed: " + expected_tools
        )
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @pytest.mark.parametrize(
        "config",
        [None, [], "invalid", {}, {"target_uri": None}, {"target_uri": ""}, {"target_uri": "   "}, {"target_uri": 42}],
    )
    def test_run_with_invalid_export_completion_config_creates_no_history(self, config):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        history_name = f"invalid completion export history {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, "on_complete": [{"export_to_file_source": config}]},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "export_to_file_source")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    def test_run_with_repeated_on_complete_action_creates_no_history(self):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        history_name = f"repeated completion action history {uuid4()}"
        response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"new_history_name": history_name, "on_complete": [{"send_notification": {}}, {"send_notification": {}}]},
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "on_complete action 'send_notification' is requested more than once")
        assert self.workflow_populator.workflow_invocations(workflow_id) == []
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @pytest.mark.parametrize("config", [None, {}])
    def test_run_with_notification_completion_config(self, config):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        with self.dataset_populator.test_history() as history_id:
            response = self.workflow_populator.invoke_workflow_raw(
                workflow_id,
                {"history_id": history_id, "on_complete": [{"send_notification": config}]},
            )
            self._assert_status_code_is(response, 200)
            assert response.json()["history_id"] == history_id

    def test_run_with_optional_data_specified_to_multi_data(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                WORKFLOW_OPTIONAL_TRUE_INPUT_DATA,
                test_data="""
input1:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert "CCDS989.1_cds_0_0_chr1_147962193_r" in content

    def test_run_with_optional_data_unspecified_to_multi_data(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                WORKFLOW_OPTIONAL_TRUE_INPUT_DATA, test_data={}, history_id=history_id, wait=True, assert_ok=True
            )
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert "No input selected" in content

    def test_run_with_optional_data_unspecified_survives_delayed_step(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                WORKFLOW_OPTIONAL_INPUT_DELAYED_SCHEDULING,
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )

    def test_run_subworkflow_with_optional_data_unspecified(self):
        with self.dataset_populator.test_history() as history_id:
            subworkflow = yaml.safe_load("""
class: GalaxyWorkflow
inputs:
  required: data
steps:
  nested_workflow:
    in:
      required: required
test_data:
  required:
    value: 1.bed
    type: File
""")
            subworkflow["steps"]["nested_workflow"]["run"] = yaml.safe_load(WORKFLOW_OPTIONAL_INPUT_DELAYED_SCHEDULING)
            self._run_workflow(
                subworkflow,
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )

    def test_run_subworkflow_with_optional_parent_input_connected_but_not_provided(self):
        """Test subworkflow when parent's optional input is connected but not provided.

        This test verifies the fix for a bug where:
        1. Parent workflow has an OPTIONAL input
        2. That optional input IS CONNECTED to the subworkflow's input
        3. But NO DATA is provided for the parent's optional input
        4. Subworkflow has DELAYED SCHEDULING (via $link)

        After the fix, the parent's optional input outputs are pre-populated with NO_REPLACEMENT
        before the subworkflow executes, allowing it to properly handle the missing value.

        This is different from the case where subworkflow inputs are completely
        unconnected, which was fixed in 2022.
        """
        with self.dataset_populator.test_history() as history_id:
            # Workflow with OPTIONAL input that IS CONNECTED to subworkflow
            # input data is not provided
            workflow = """
class: GalaxyWorkflow
inputs:
  parent_required:
    type: data
  parent_optional:
    type: data
    optional: true
steps:
  nested_workflow:
    in:
      required_input: parent_required
      optional_input: parent_optional
    run:
      class: GalaxyWorkflow
      inputs:
        required_input: data
        optional_input:
          type: data
          optional: true
      steps:
        expression:
          tool_id: expression_parse_int
          state:
            input1: 1
        head:
          tool_id: head
          in:
            input: required_input
          state:
            lineNum:
              $link: expression/out1
        count_multi_file:
          tool_id: count_multi_file
          in:
            input1:
            - optional_input
            - head/out_file1
test_data:
  parent_required:
    value: 1.bed
    type: File
"""

            # After the fix, this should now succeed
            summary = self._run_workflow(
                workflow,
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )

            # Check parent invocation
            parent_invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)

            # Get the subworkflow invocation
            subworkflow_step = None
            for step in parent_invocation["steps"]:
                if step.get("subworkflow_invocation_id"):
                    subworkflow_step = step
                    break

            assert subworkflow_step is not None, "No subworkflow step found"

            subworkflow_invocation_id = subworkflow_step["subworkflow_invocation_id"]
            subworkflow_invocation = self.workflow_populator.get_invocation(subworkflow_invocation_id)
            # Should not have error messages
            messages = subworkflow_invocation.get("messages", [])
            assert len(messages) == 0, f"Expected no error messages, got: {messages}"

    def test_run_subworkflow_with_boolean_parameter_in_when_condition(self):
        """Test boolean false parameter passed to subworkflow with when condition.

        This test verifies that boolean parameters (especially false) are properly
        passed from parent to subworkflow when the subworkflow has:
        1. Delayed scheduling (via $link)
        2. A when condition that uses the boolean parameter

        Previously, false values were converted to None in the when expression evaluation,
        causing "when_not_boolean" errors.
        """
        with self.dataset_populator.test_history() as history_id:
            workflow = """
class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  some_file:
    type: data
steps:
  nested_workflow:
    in:
      subworkflow_should_run: should_run
      subworkflow_file: some_file
    run:
      class: GalaxyWorkflow
      inputs:
        subworkflow_should_run: boolean
        subworkflow_file: data
      steps:
        expression:
          tool_id: expression_forty_two
          state: {}
        conditional_step:
          tool_id: cheetah_casting
          in:
            subworkflow_should_run: subworkflow_should_run
          state:
            floattest: 3.14
            inttest:
              $link: expression/out1
          when: $(inputs.subworkflow_should_run)
test_data:
  some_file:
    value: 1.bed
    type: File
  should_run:
    value: false
    type: raw
"""
            summary = self._run_workflow(workflow, history_id=history_id, wait=True, assert_ok=True)

            # Verify parent workflow executed successfully
            self.workflow_populator.wait_for_invocation_and_completion(summary.invocation_id)
            parent_invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)

            # Find the subworkflow step and get its invocation
            subworkflow_step = None
            for step in parent_invocation["steps"]:
                if step.get("subworkflow_invocation_id"):
                    subworkflow_step = step
                    break

            assert subworkflow_step is not None, "No subworkflow step found"
            subworkflow_invocation_id = subworkflow_step["subworkflow_invocation_id"]
            subworkflow_invocation = self.workflow_populator.get_invocation(
                subworkflow_invocation_id, step_details=True
            )

            # The subworkflow should have succeeded
            assert (
                subworkflow_invocation["state"] == "completed"
            ), f"Expected subworkflow to succeed, got state: {subworkflow_invocation['state']}"

            # Should not have error messages (previously failed with "when_not_boolean")
            messages = subworkflow_invocation.get("messages", [])
            assert len(messages) == 0, f"Expected no error messages, got: {messages}"

            # Find the conditional step in the subworkflow and verify it was skipped
            # (when condition was false, so step should not execute)
            conditional_step = None
            for step in subworkflow_invocation["steps"]:
                if step.get("workflow_step_label") == "conditional_step":
                    conditional_step = step
                    break

            assert conditional_step is not None, "Conditional step not found in subworkflow"
            # The step should have been skipped because should_run=false
            assert len(conditional_step["jobs"]) == 0 or all(
                j["state"] == "skipped" for j in conditional_step["jobs"]
            ), "Expected conditional step to be skipped when should_run=false"

    def test_run_with_non_optional_data_unspecified_fails_invocation(self):
        with self.dataset_populator.test_history() as history_id:
            error = self._run_jobs(
                WORKFLOW_OPTIONAL_FALSE_INPUT_DATA,
                test_data={},
                history_id=history_id,
                wait=False,
                assert_ok=False,
                expected_response=400,
            )
            self._assert_failed_on_non_optional_input(error, "input1")

    def test_run_with_optional_collection_specified(self):
        with self.dataset_populator.test_history() as history_id:
            result = self._run_workflow(
                WORKFLOW_OPTIONAL_TRUE_INPUT_COLLECTION,
                test_data="""
input1:
  collection_type: paired
  name: the_dataset_pair
  elements:
    - identifier: forward
      value: 1.fastq
      type: File
    - identifier: reverse
      value: 1.fastq
      type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert "GAATTGATCAGGACATAGGACAACTGTAGGCACCAT" in content

            invocation_id = result.invocation_id
            request = self.workflow_populator.invocation_to_request(invocation_id)
            assert request["history_id"] == history_id
            assert request["inputs"]["input1"]["src"] == "hdca"
            assert request["inputs"]["input1"]["id"]

    def test_run_with_optional_collection_unspecified(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                WORKFLOW_OPTIONAL_TRUE_INPUT_COLLECTION, test_data={}, history_id=history_id, wait=True, assert_ok=True
            )
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert "No input specified." in content

    def test_run_with_non_optional_collection_unspecified_fails_invocation(self):
        with self.dataset_populator.test_history() as history_id:
            error = self._run_jobs(
                WORKFLOW_OPTIONAL_FALSE_INPUT_COLLECTION,
                test_data={},
                history_id=history_id,
                wait=False,
                assert_ok=False,
                expected_response=400,
            )
            self._assert_failed_on_non_optional_input(error, "input1")

    def _assert_failed_on_non_optional_input(self, error, input_name):
        assert "err_msg" in error
        err_msg = error["err_msg"]
        assert input_name in err_msg
        assert "is not optional and no input" in err_msg

    def test_run_with_validated_parameter_connection_optional(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  text_input: text
steps:
  validation:
    tool_id: validation_repeat
    state:
      r2:
      - text:
          $link: text_input
""",
                test_data="""
text_input:
  value: "abd"
  type: raw
""",
                history_id=history_id,
                wait=True,
                round_trip_format_conversion=True,
            )
            jobs = self._history_jobs(history_id)
            assert len(jobs) == 1

    def test_run_with_int_parameter(self):
        with self.dataset_populator.test_history() as history_id:
            failed = False
            try:
                self._run_jobs(
                    WORKFLOW_PARAMETER_INPUT_INTEGER_REQUIRED,
                    test_data="""
data_input:
  value: 1.bed
  type: File
""",
                    history_id=history_id,
                    wait=True,
                    assert_ok=True,
                )
            except AssertionError as e:
                assert "(int_input) is not optional" in str(e)
                failed = True
            assert failed
            run_response = self._run_workflow(
                WORKFLOW_PARAMETER_INPUT_INTEGER_REQUIRED,
                test_data="""
data_input:
  value: 1.bed
  type: File
int_input:
  value: 1
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            # self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert len(content.splitlines()) == 1, content
            invocation_id = run_response.invocation_id
            invocation = self.workflow_populator.get_invocation(invocation_id)
            assert invocation["input_step_parameters"]["int_input"]["parameter_value"] == 1

            request = self.workflow_populator.invocation_to_request(invocation_id)
            assert request["history_id"] == history_id
            assert request["inputs"]["int_input"] == 1

            run_response = self._run_workflow(
                WORKFLOW_PARAMETER_INPUT_INTEGER_OPTIONAL,
                test_data="""
data_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation = self.workflow_populator.get_invocation(run_response.invocation_id)
            # Optional step parameter without default value will not be recorded.
            assert "int_input" not in invocation["input_step_parameters"]

    @skip_without_tool("column_param_list")
    def test_run_with_multiple_int_parameter(self):
        workflow = """
class: GalaxyWorkflow
inputs:
  input: data
  columns:
    type: [integer]
outputs:
  output:
    outputSource: column_param_list/output2
steps:
  column_param_list:
    tool_id: column_param_list
    in:
      input1: input
      col: columns
      col_names: columns
"""
        test_data = """
input:
  value: 2.tabular
  type: File
  file_type: tabular
columns:
  value: {columns}
  type: raw
"""
        with self.dataset_populator.test_history() as history_id:
            run_response = self._run_workflow(
                workflow,
                test_data=test_data.format(columns="[1, 2]"),
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation = self.workflow_populator.get_invocation(run_response.invocation_id)
            assert invocation["input_step_parameters"]["columns"]["parameter_value"] == [1, 2]
            content = self.dataset_populator.get_history_dataset_content(
                history_id, dataset_id=invocation["outputs"]["output"]["id"]
            )
            assert "col 1,2" in content, content

            response = self.workflow_populator.run_workflow(
                workflow,
                test_data=test_data.format(columns="[1, two]"),
                history_id=history_id,
                expected_response=400,
                assert_ok=False,
            )
            assert "columns: an integer is required" in response["err_msg"]

    def test_run_with_multiple_text_parameter(self):
        workflow = """
class: GalaxyWorkflow
inputs:
  options:
    type: [string]
outputs:
  output:
    outputSource: multi_select/output
steps:
  multi_select:
    tool_id: multi_select
    in:
      select_ex: options
"""
        # A bare string is stored as a one-value list.
        test_data = """
options:
  value: ex2
  type: raw
"""
        with self.dataset_populator.test_history() as history_id:
            run_response = self._run_workflow(
                workflow,
                test_data=test_data,
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation = self.workflow_populator.get_invocation(run_response.invocation_id)
            assert invocation["input_step_parameters"]["options"]["parameter_value"] == ["ex2"]
            content = self.dataset_populator.get_history_dataset_content(
                history_id, dataset_id=invocation["outputs"]["output"]["id"]
            )
            assert content.strip() == "ex2", content

    @pytest.mark.parametrize(
        "parameter_type,value", [("integer", 100), ("float", 0.1), ("boolean", False), ("text", "ND")]
    )
    def test_run_with_wrapped_parameter_input(self, history_id, parameter_type, value):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  parameter: {parameter_type}
steps: []
""")
        url = f"workflows/{workflow_id}/invocations"
        response = self._post(
            url,
            data={"history_id": history_id, "inputs_by": "step_index", "inputs": {"0": {"parameter_value": value}}},
            json=True,
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "parameter")
        assert_error_message_contains(response, "Pass the parameter value directly")
        assert self._history_jobs(history_id) == []

        response = self._post(
            url,
            data={"history_id": history_id, "inputs_by": "step_index", "inputs": {"0": value}},
            json=True,
        )
        self._assert_status_code_is(response, 200)
        invocation = self.workflow_populator.get_invocation(response.json()["id"])
        actual_value = invocation["input_step_parameters"]["parameter"]["parameter_value"]
        assert actual_value == value
        assert type(actual_value) is type(value)

    @pytest.mark.parametrize(
        "parameter_type,values",
        [("integer", [100, 2500]), ("float", [0.1, 0.2]), ("boolean", [False, True]), ("text", ["ND", "MT"])],
    )
    def test_run_with_batched_parameter_input(self, history_id, parameter_type, values):
        workflow_id = self._upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  parameter: {parameter_type}
steps: []
""")
        response = self._post(
            f"workflows/{workflow_id}/invocations",
            data={
                "history_id": history_id,
                "inputs_by": "name",
                "batch": True,
                "inputs": {"parameter": {"batch": True, "values": values}},
            },
            json=True,
        )
        self._assert_status_code_is(response, 200)
        invocations = response.json()
        assert len(invocations) == 2
        for invocation, value in zip(invocations, values):
            invocation = self.workflow_populator.get_invocation(invocation["id"])
            assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == value

    @pytest.mark.parametrize("parameters_normalized", [False, True])
    def test_run_with_invalid_legacy_parameter_input(self, history_id, parameters_normalized):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  parameter:
    type: integer
    optional: true
steps: []
""")
        response = self._post(
            f"workflows/{workflow_id}/invocations",
            data={
                "history_id": history_id,
                "parameters_normalized": parameters_normalized,
                "parameters": {"0": {"parameter_value": 100}},
            },
            json=True,
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "parameter")
        assert_error_message_contains(response, "must specify an 'input' value")

        response = self._post(
            f"workflows/{workflow_id}/invocations",
            data={
                "history_id": history_id,
                "parameters_normalized": parameters_normalized,
                "parameters": {"0": {"input": 100}},
            },
            json=True,
        )
        self._assert_status_code_is(response, 200)
        invocation = self.workflow_populator.get_invocation(response.json()["id"])
        assert invocation["input_step_parameters"]["parameter"]["parameter_value"] == 100

    def test_run_with_multiple_float_parameter(self, history_id):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  values:
    type: [float]
    default: [0.5, 1.0]
steps: {}
""")
        run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        (runtime_input,) = run_workflow["steps"][0]["inputs"]
        assert runtime_input["type"] == "float"
        assert runtime_input["multiple"] is True
        assert runtime_input["value"] == [0.5, 1.0]
        response = self._post(
            f"workflows/{workflow_id}/invocations",
            data={"history_id": history_id, "inputs_by": "name", "inputs": {"values": ["0.5", 1]}},
            json=True,
        )
        self._assert_status_code_is(response, 200)
        invocation = self.workflow_populator.get_invocation(response.json()["id"])
        values = invocation["input_step_parameters"]["values"]["parameter_value"]
        assert values == [0.5, 1.0]
        assert all(isinstance(value, float) for value in values)
        response = self._post(
            f"workflows/{workflow_id}/invocations",
            data={"history_id": history_id, "inputs_by": "name", "inputs": {"values": [0.5, "half"]}},
            json=True,
        )
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "values: a float is required")

    def test_run_form_multiple_integer_list_default(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  columns:
    type: [integer]
    default: [1, 2]
steps: {}
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        (default_input,) = run_workflow["steps"][0]["inputs"]
        assert default_input["multiple"] is True
        assert default_input["value"] == [1, 2]

    def test_run_form_invalid_default_on_single_integer_parameter(self):
        for default in ["[1, 2]", "x"]:
            workflow_id = self.workflow_populator.upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  columns:
    type: int
    default: {default}
steps: {{}}
""")
            with self.dataset_populator.test_history() as history_id:
                response = self._get(
                    f"workflows/{workflow_id}/download", data={"style": "run", "history_id": history_id}
                )
            self._assert_status_code_is(response, 400)
            assert_error_message_contains(response, "Workflow step 'columns' cannot be run")
            assert_error_message_contains(response, "the attribute 'value' must be an integer")

    @skip_without_tool("column_param_list")
    def test_run_multiple_integer_list_default_through_subworkflow(self):
        workflow = """
class: GalaxyWorkflow
inputs:
  input: data
  columns:
    type: [integer]
    default: [1, 2]
outputs:
  output:
    outputSource: nested/output
steps:
  nested:
    in:
      input: input
      columns: columns
    run:
      class: GalaxyWorkflow
      inputs:
        input: data
        columns:
          type: [integer]
      outputs:
        output:
          outputSource: column_param_list/output2
      steps:
        column_param_list:
          tool_id: column_param_list
          in:
            input1: input
            col: columns
            col_names: columns
"""
        test_data = """
input:
  value: 2.tabular
  type: File
  file_type: tabular
"""
        with self.dataset_populator.test_history() as history_id:
            run_response = self._run_workflow(
                workflow, test_data=test_data, history_id=history_id, wait=True, assert_ok=True
            )
            invocation = self.workflow_populator.get_invocation(run_response.invocation_id)
            content = self.dataset_populator.get_history_dataset_content(
                history_id, dataset_id=invocation["outputs"]["output"]["id"]
            )
            assert "col 1,2" in content, content

    @requires_admin
    @pytest.mark.parametrize("src", ["hda", "ldda", "ld", "hdca"])
    def test_run_with_nonexistent_input(self, history_id, src):
        nonexistent_id = self._get("configuration/encode/999999999", admin=True).json()["encoded_id"]
        response = self.workflow_populator.invoke_single_input_workflow_raw(history_id, src, nonexistent_id)
        self._assert_status_code_is(response, 404)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_OBJECT_NOT_FOUND"])
        assert_error_message_contains(response, f"input1: workflow input '{nonexistent_id}' ({src}) not found")

    @requires_new_library
    @pytest.mark.parametrize("src", ["ldda", "ld"])
    def test_run_with_library_input(self, history_id, src):
        library_dataset = LibraryPopulator(self.galaxy_interactor).new_library_dataset(f"workflow_input_{src}")
        input_id = library_dataset["ldda_id"] if src == "ldda" else library_dataset["id"]
        response = self.workflow_populator.invoke_single_input_workflow_raw(history_id, src, input_id)
        self._assert_status_code_is(response, 200)
        invocation = self.workflow_populator.get_invocation(response.json()["id"])
        hda = self.dataset_populator.get_history_dataset_details(history_id, dataset_id=invocation["inputs"]["0"]["id"])
        assert hda["copied_from_ldda_id"] == library_dataset["ldda_id"]
        assert hda["history_id"] == history_id

    @pytest.mark.parametrize("src", ["hda", "hdca"])
    def test_run_with_inaccessible_input(self, history_id, src):
        if src == "hda":
            input_id = self.dataset_populator.new_dataset(history_id, wait=True)["id"]
            self.dataset_populator.make_private(history_id, input_id)
        else:
            input_id = self.dataset_collection_populator.create_list_in_history(history_id, wait=True).json()[
                "output_collections"
            ][0]["id"]
        with self._different_user_history() as other_history_id:
            response = self.workflow_populator.invoke_single_input_workflow_raw(other_history_id, src, input_id)
            self._assert_status_code_is(response, 403)

    @pytest.mark.parametrize("no_add_to_history", ["omitted", None, False, True])
    def test_run_no_add_to_history(self, no_add_to_history):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: data
steps: []
""")
        with self.dataset_populator.test_history() as source_history_id:
            hda = self.dataset_populator.new_dataset(source_history_id, wait=True)
            with self.dataset_populator.test_history() as target_history_id:
                workflow_request = {
                    "history_id": target_history_id,
                    "inputs_by": "name",
                    "inputs": {"input1": {"src": "hda", "id": hda["id"]}},
                }
                if no_add_to_history != "omitted":
                    workflow_request["no_add_to_history"] = no_add_to_history
                response = self._post(f"workflows/{workflow_id}/invocations", data=workflow_request, json=True)
                self._assert_status_code_is(response, 200)
                target_contents = self.dataset_populator.get_history_contents(target_history_id)
                expected_count = 0 if no_add_to_history is True else 1
                assert len(target_contents) == expected_count, target_contents

    @pytest.mark.parametrize(
        "ds_map", ["omitted", None, {}, "non_empty"], ids=["omitted", "null", "empty", "non_empty"]
    )
    def test_run_inputs_with_ds_map(self, ds_map):
        workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: data
steps: []
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, wait=True)
            workflow_request = {
                "history_id": history_id,
                "inputs_by": "name",
                "inputs": {"input1": {"src": "hda", "id": hda["id"]}},
            }
            if ds_map == "non_empty":
                workflow_request["ds_map"] = {"0": {"src": "hda", "id": hda["id"]}}
            elif ds_map != "omitted":
                workflow_request["ds_map"] = ds_map
            response = self._post(f"workflows/{workflow_id}/invocations", data=workflow_request, json=True)
            if ds_map == "non_empty":
                self._assert_status_code_is(response, 400)
                assert_error_message_contains(response, "Cannot specify both legacy ds_map and input attributes")
            else:
                self._assert_status_code_is(response, 200)
                invocation = self.workflow_populator.get_invocation(response.json()["id"])
                assert invocation["inputs"]["0"]["id"] == hda["id"]

    def test_run_with_int_parameter_nested(self):
        with self.dataset_populator.test_history() as history_id:
            workflow = self.workflow_populator.load_workflow_from_resource("test_subworkflow_with_integer_input")
            workflow_id = self.workflow_populator.create_workflow(workflow)
            hda: dict = self.dataset_populator.new_dataset(history_id, content="1 2 3")
            workflow_request = {
                "history_id": history_id,
                "inputs_by": "name",
                "inputs": json.dumps(
                    {
                        "input_dataset": {"src": "hda", "id": hda["id"]},
                        "int_parameter": 1,
                    }
                ),
            }
            self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)

    def test_run_with_validated_parameter_connection_default_values(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                WORKFLOW_PARAMETER_INPUT_INTEGER_DEFAULT,
                test_data="""
data_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert len(content.splitlines()) == 3, content

    def test_run_with_default_file_dataset_input(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            run_response = self._run_workflow(
                WORKFLOW_WITH_DEFAULT_FILE_DATASET_INPUT.format(location=_default_file_location(test_http_server)),
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation_details = self.workflow_populator.get_invocation(run_response.invocation_id, step_details=True)
            assert invocation_details["steps"][0]["outputs"]["output"]["src"] == "hda"
            dataset_details = self.dataset_populator.get_history_dataset_details(
                history_id, dataset_id=invocation_details["steps"][1]["outputs"]["out_file1"]["id"]
            )
            assert dataset_details["file_ext"] == "txt"
            assert "chr1" in dataset_details["peek"]

    def _editor_data_input_step(self, workflow_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        editor = self._download_workflow(workflow_id, style="editor")
        return editor, next(step for step in editor["steps"].values() if step["type"] == "data_input")

    def test_default_file_location_editor_round_trip(self, test_http_server):
        location = _default_file_location(test_http_server)
        workflow_id = self._upload_yaml_workflow(WORKFLOW_WITH_DEFAULT_FILE_DATASET_INPUT.format(location=location))
        editor, input_step = self._editor_data_input_step(workflow_id)
        original_default = {"class": "File", "basename": "a file", "format": "txt", "location": location}
        assert input_step["in"]["input"]["default"] == original_default
        # Saving the editor dict unchanged must keep the whole default, metadata included.
        self._assert_status_code_is(self._update_workflow(workflow_id, editor), 200)
        reopened, reopened_input = self._editor_data_input_step(workflow_id)
        assert reopened_input["in"]["input"]["default"] == original_default

        del reopened_input["in"]["input"]
        self._assert_status_code_is(self._update_workflow(workflow_id, reopened), 200)
        _, cleared_input = self._editor_data_input_step(workflow_id)
        assert not cleared_input.get("in")

    def test_optional_data_input_with_default_file_location_runs(self, test_http_server):
        location = _default_file_location(test_http_server)
        workflow_id = self._upload_yaml_workflow(WORKFLOW_WITH_DEFAULT_FILE_DATASET_INPUT.format(location=location))
        editor, input_step = self._editor_data_input_step(workflow_id)
        # A data parameter cannot be both optional and have a default; the run form must still build.
        input_step["tool_state"]["optional"] = "true"
        self._assert_status_code_is(self._update_workflow(workflow_id, editor), 200)
        with self.dataset_populator.test_history() as history_id:
            self.dataset_populator.new_dataset(history_id, content="alternative input", file_type="txt", wait=True)
            run_model = self._download_workflow(workflow_id, style="run", history_id=history_id)
            run_input = next(step for step in run_model["steps"] if step["step_type"] == "data_input")["inputs"][0]
            assert run_input["value"] is None
            assert run_input["default_location"] == location
            self.workflow_populator.invoke_workflow_and_wait(workflow_id, history_id=history_id, inputs={})
            assert "chr1" in self.dataset_populator.get_history_dataset_content(history_id)

    def test_tool_step_default_file_survives_editor_round_trip(self, test_http_server):
        location = _default_file_location(test_http_server)
        workflow_id = self._upload_yaml_workflow(
            WORKFLOW_WITH_STEP_DEFAULT_FILE_DATASET_INPUT.format(location=location)
        )
        editor = self._download_workflow(workflow_id, style="editor")
        original_in = next(step for step in editor["steps"].values() if step["type"] == "tool")["in"]
        assert original_in["input1"]["default"]["location"] == location
        self._assert_status_code_is(self._update_workflow(workflow_id, editor), 200)
        reopened = self._download_workflow(workflow_id, style="editor")
        assert next(step for step in reopened["steps"].values() if step["type"] == "tool")["in"] == original_in

    def test_run_with_default_file_dataset_input_and_explicit_input(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            run_response = self._run_workflow(
                WORKFLOW_WITH_DEFAULT_FILE_DATASET_INPUT.format(location=_default_file_location(test_http_server)),
                test_data="""
default_file_input:
  value: 1.fasta
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation_details = self.workflow_populator.get_invocation(run_response.invocation_id, step_details=True)
            assert invocation_details["steps"][0]["outputs"]["output"]["src"] == "hda"
            dataset_details = self.dataset_populator.get_history_dataset_details(
                history_id, dataset_id=invocation_details["steps"][1]["outputs"]["out_file1"]["id"]
            )
            assert dataset_details["file_ext"] == "txt"
            assert (
                "gtttgccatcttttgctgctctagggaatccagcagctgtcaccatgtaaacaagcccaggctagaccaGTTACCCTCATCATCTTAGCTGATAGCCAGCCAGCCACCACAGGCA"
                in dataset_details["peek"]
            )

    def test_run_with_default_file_in_step_inline(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                WORKFLOW_WITH_STEP_DEFAULT_FILE_DATASET_INPUT.format(location=_default_file_location(test_http_server)),
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert "chr1" in content

    def _history_contents_named(self, history_id: str, name: str) -> list[dict]:
        contents = self.dataset_populator.get_history_contents(history_id)
        return [c for c in contents if c["name"] == name]

    def test_run_subworkflow_step_with_default_file_over_several_passes(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                f"""
class: GalaxyWorkflow
inputs:
  outer_input: data
outputs:
  out:
    outputSource: subworkflow/out
steps:
  subworkflow:
    in:
      inner_input: outer_input
      inner_data:
        default:
          class: File
          basename: a file
          format: txt
          location: {_default_file_location(test_http_server)}
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input: data
        inner_data:
          type: data
          optional: true
      outputs:
        out:
          outputSource: cat_list/out_file1
      steps:
        split:
          tool_id: split
          in:
            input1: inner_input
        cat_list:
          tool_id: cat_list
          in:
            input1: split/output
test_data:
  outer_input:
    value: 1.bed
    type: File
    file_type: txt
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            default_datasets = self._history_contents_named(history_id, "a file")
            assert not default_datasets, default_datasets

    def test_run_delayed_tool_step_with_default_file(self, test_http_server):
        # create_10 is delayed until the split job has populated its output collection, whatever the
        # number of elements. Two input lines keep it mapped over, with 2 jobs and 20 output datasets.
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                f"""
class: GalaxyWorkflow
inputs:
  outer_input: data
steps:
  split:
    tool_id: split
    in:
      input1: outer_input
  create_10:
    tool_id: create_10
    in:
      input1: split/output
      input2:
        default:
          class: File
          basename: a file
          format: txt
          location: {_default_file_location(test_http_server)}
test_data:
  outer_input:
    type: File
    file_type: txt
    content: |
      a
      b
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            default_datasets = self._history_contents_named(history_id, "a file")
            assert len(default_datasets) == 1, default_datasets

    @skip_without_tool("collection_paired_test")
    def test_delayed_mapped_over_step_creates_output_collection_once(self, test_http_server):
        # The mapped-over step is delayed until the slow uploads resolve their 'auto' datatype.
        # Each scheduling attempt precreates the output collection, and a delayed attempt must
        # not leave that collection, or the hid it took, in the history.
        with self.dataset_populator.test_history() as history_id:
            slow_hdas = self._fetch_slow_auto_hdas(history_id, test_http_server)
            contents, tool_step = self._run_list_paired_mapped_over_paired(history_id, [slow_hdas])
            self._assert_single_output_collection(contents, tool_step)

    @skip_without_tool("collection_paired_test")
    def test_partially_delayed_mapped_over_step_runs_every_element(self, test_http_server):
        # The first pair is ready, so its job is built before the slow second pair delays the step.
        with self.dataset_populator.test_history() as history_id:
            ready_hdas = self.dataset_populator.fetch_hdas(
                history_id, [{"src": "pasted", "paste_content": "chr1\t1\t2\n", "ext": "bed"} for _ in range(2)]
            )
            slow_hdas = self._fetch_slow_auto_hdas(history_id, test_http_server)
            contents, tool_step = self._run_list_paired_mapped_over_paired(history_id, [ready_hdas, slow_hdas])
            self._assert_single_output_collection(contents, tool_step)
            assert [job["state"] for job in tool_step["jobs"]] == ["ok", "ok"], tool_step

    def _fetch_slow_auto_hdas(
        self,
        history_id: str,
        test_http_server,
        body: str = "chr1\t147962192\t147962580\n",
        gate: ResponseGate | None = None,
    ) -> list[dict[str, Any]]:
        # Without a gate, the uploads take a few seconds.
        urls = [
            test_http_server.get_url(
                remote_url="https://raw.githubusercontent.com/galaxyproject/galaxy/release_26.0/test-data/1.bed",
                body=body,
                sleep_ms=3000 if gate is None else 0,
                gate=gate,
            )
            for _ in range(2)
        ]
        return self.dataset_populator.fetch_hdas(
            history_id, [{"src": "url", "url": url, "ext": "auto"} for url in urls], wait=False
        )

    def _run_list_paired_mapped_over_paired(
        self, history_id: str, pairs: list[list[dict[str, Any]]]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        create_response = self._post(
            "dataset_collections",
            {
                "history_id": history_id,
                "instance_type": "history",
                "collection_type": "list:paired",
                "copy_elements": True,
                "element_identifiers": [
                    {
                        "name": f"pair{i}",
                        "src": "new_collection",
                        "collection_type": "paired",
                        "element_identifiers": [
                            {"name": "forward", "src": "hda", "id": hdas[0]["id"]},
                            {"name": "reverse", "src": "hda", "id": hdas[1]["id"]},
                        ],
                    }
                    for i, hdas in enumerate(pairs)
                ],
            },
            json=True,
        )
        self._assert_status_code_is(create_response, 200)
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_LIST_PAIRED_MAPPED_OVER_PAIRED)
        invocation_response = self.workflow_populator.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": create_response.json()["id"]}}
        )
        self._assert_status_code_is(invocation_response, 200)
        invocation_id = invocation_response.json()["id"]
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
        contents = self._get(f"histories/{history_id}/contents").json()
        invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
        tool_step = next(step for step in invocation["steps"] if step["order_index"] == 1)
        return contents, tool_step

    def _assert_single_output_collection(self, contents: list[dict[str, Any]], tool_step: dict[str, Any]) -> None:
        output_collections = [
            item
            for item in contents
            if item["history_content_type"] == "dataset_collection"
            and (item["name"] or "").startswith("collection_paired_test")
        ]
        assert len(output_collections) == 1, output_collections
        assert output_collections[0]["populated_state"] == "ok", output_collections
        hids = sorted(item["hid"] for item in contents)
        assert hids == list(range(1, len(hids) + 1)), hids
        assert [output["id"] for output in tool_step["output_collections"].values()] == [
            output_collections[0]["id"]
        ], tool_step

    def test_run_tool_step_with_default_file_and_pending_parameter_connection(self, test_http_server):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                f"""
class: GalaxyWorkflow
steps:
  forty_two:
    tool_id: expression_forty_two
  cat:
    tool_id: cat_data_and_sleep
    in:
      sleep_time: forty_two/out1
      input1:
        default:
          class: File
          basename: a file
          format: txt
          location: {_default_file_location(test_http_server)}
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            default_datasets = self._history_contents_named(history_id, "a file")
            assert len(default_datasets) == 1, default_datasets

    def test_conditional_skip_on_database_operation_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input_collection: collection
steps:
  filter:
    tool_id: __FILTER_FAILED_DATASETS__
    in:
      input: input_collection
    when: $(false)
""",
                test_data="""
input_collection:
  collection_type: list
  elements:
    - identifier: el1
      content: "test content 1"
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)

            input_hdca_details = self.dataset_populator.get_history_collection_details(
                history_id, content_id=invocation["inputs"]["0"]["id"]
            )
            input_hda = input_hdca_details["elements"][0]["object"]
            filter_content = self.dataset_populator.get_history_dataset_content(
                history_id=history_id, content_id=input_hda["id"]
            )
            assert "test content 1" in filter_content, f"Expected 'test content 1' in input, got: {filter_content}"

            # Get the filter step output
            filter_step = [s for s in invocation["steps"] if s["workflow_step_label"] == "filter"][0]
            filter_output_id = filter_step["output_collections"]["output"]["id"]
            hdca = self.dataset_populator.get_history_collection_details(history_id, content_id=filter_output_id)
            hda = hdca["elements"][0]["object"]

            # Assert that the filter output dataset contains the string 'null'
            filter_content = self.dataset_populator.get_history_dataset_content(
                history_id=history_id, content_id=hda["id"]
            )
            assert "null" in filter_content, f"Expected 'null' in filter output, got: {filter_content}"

    def test_conditional_skip_on_database_operation_nested_collection_output(self):
        # Nested collection outputs share the input's datasets, skipping must not overwrite them.
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_of_pairs_in_history(history_id).json()["outputs"][0]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list:paired
steps:
  filter:
    tool_id: __FILTER_FAILED_DATASETS__
    in:
      input: input_collection
    when: $(false)
""")
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": hdca["id"]}}
            ).json()["id"]
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)

            input_hdca_details = self.dataset_populator.get_history_collection_details(
                history_id, content_id=hdca["id"]
            )
            input_pair = input_hdca_details["elements"][0]["object"]["elements"]
            filter_step = [s for s in invocation["steps"] if s["workflow_step_label"] == "filter"][0]
            filter_output_id = filter_step["output_collections"]["output"]["id"]
            output_hdca_details = self.dataset_populator.get_history_collection_details(
                history_id, content_id=filter_output_id
            )
            output_pair = output_hdca_details["elements"][0]["object"]["elements"]
            assert len(input_pair) == len(output_pair) == 2

            for input_element, output_element in zip(input_pair, output_pair):
                input_hda = self.dataset_populator.get_history_dataset_details(
                    history_id, content_id=input_element["object"]["id"]
                )
                assert input_hda["file_ext"] != "expression.json", input_hda
                input_content = self.dataset_populator.get_history_dataset_content(
                    history_id=history_id, content_id=input_element["object"]["id"]
                )
                assert "TestData123" in input_content, f"Expected input to be unchanged, got: {input_content}"
                assert output_element["object"]["id"] != input_element["object"]["id"]
                output_content = self.dataset_populator.get_history_dataset_content(
                    history_id=history_id, content_id=output_element["object"]["id"]
                )
                assert "null" in output_content, f"Expected 'null' in filter output, got: {output_content}"

    def test_conditional_skip_on_mapped_over_database_operation(self):
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.upload_collection(
                history_id,
                "list:list:paired",
                elements=[
                    {
                        "name": "outer",
                        "elements": [
                            {
                                "name": "test0",
                                "elements": [
                                    {"src": "pasted", "paste_content": "forward content", "name": "forward"},
                                    {"src": "pasted", "paste_content": "reverse content", "name": "reverse"},
                                ],
                            }
                        ],
                    }
                ],
            ).json()["outputs"][0]
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_collection:
    type: collection
    collection_type: list:list:paired
steps:
  filter:
    tool_id: __FILTER_FAILED_DATASETS__
    in:
      input: input_collection
    when: $(false)
""")
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": hdca["id"]}}
            ).json()["id"]
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)

            input_hdca_details = self.dataset_populator.get_history_collection_details(
                history_id, content_id=hdca["id"]
            )
            input_pair = input_hdca_details["elements"][0]["object"]["elements"][0]["object"]["elements"]
            filter_step = [s for s in invocation["steps"] if s["workflow_step_label"] == "filter"][0]
            filter_output_id = filter_step["output_collections"]["output"]["id"]
            output_hdca_details = self.dataset_populator.get_history_collection_details(
                history_id, content_id=filter_output_id
            )
            output_pair = output_hdca_details["elements"][0]["object"]["elements"][0]["object"]["elements"]
            assert len(input_pair) == len(output_pair) == 2

            for input_element, output_element, expected_content in zip(
                input_pair, output_pair, ["forward content", "reverse content"]
            ):
                input_content = self.dataset_populator.get_history_dataset_content(
                    history_id=history_id, content_id=input_element["object"]["id"]
                )
                assert expected_content in input_content, f"Expected input to be unchanged, got: {input_content}"
                assert output_element["object"]["id"] != input_element["object"]["id"]
                output_content = self.dataset_populator.get_history_dataset_content(
                    history_id=history_id, content_id=output_element["object"]["id"]
                )
                assert "null" in output_content, f"Expected 'null' in filter output, got: {output_content}"

    def test_conditional_flat_crossproduct_subworkflow(self):
        parent = yaml.safe_load("""
class: GalaxyWorkflow
inputs:
  collection_a: collection
  collection_b: collection
  collection_c: collection
steps:
  subworkflow_step:
    run: null
    in:
      collection_a: collection_a
      collection_b: collection_b
    when: $(false)
  pick_value:
    tool_id: pick_value
    in:
      style_cond|type_cond|pick_from_0|value:
        source: subworkflow_step/output_a
      style_cond|type_cond|pick_from_1|value:
        # we need a collection of same length as fallback,
        # which makes this less intuitive than it could be.
        source: collection_c
    tool_state:
      style_cond:
        pick_style: first
        type_cond:
          param_type: data
          pick_from:
          - value:
            __class__: RuntimeValue
          - value:
            __class__: RuntimeValue
outputs:
  the_output:
    outputSource: pick_value/data_param
test_data:
  collection_a:
    collection_type: list
    elements:
      - identifier: A
        content: A
      - identifier: B
        content: B
  collection_b:
    collection_type: list
    elements:
      - identifier: C
        content: C
      - identifier: D
        content: D
  collection_c:
    collection_type: list
    elements:
      - identifier: fallbackA
        content: fallbackA
      - identifier: fallbackBB
        content: fallbackB
      - identifier: fallbackC
        content: fallbackC
      - identifier: fallbackD
        content: fallbackD
""")
        parent["steps"]["subworkflow_step"]["run"] = yaml.safe_load(WORKFLOW_FLAT_CROSS_PRODUCT)
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                parent,
                history_id=history_id,
                wait=True,
                assert_ok=True,
            )
            invocation = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            hdca_id = invocation["output_collections"]["the_output"]["id"]
            hdca = self.dataset_populator.get_history_collection_details(
                history_id=history_id,
                content_id=hdca_id,
            )
            # Following assert is what user would expect, but heuristic currently picks first input element as identifier source
            # assert hdca["elements"][0]["element_identifier"] == "fallbackA"
            assert "fallbackA" in hdca["elements"][0]["object"]["peek"]

    def test_run_with_validated_parameter_connection_invalid(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  text_input: text
steps:
  validation:
    tool_id: validation_repeat
    state:
      r2:
      - text:
          $link: text_input
""",
                test_data="""
text_input:
  value: ""
  type: raw
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )

    def test_imported_negated_parameter_validator_is_kept(self):
        negated = {"type": "regex", "expression": "^bad", "message": "no bad", "negate": True}
        workflow_id = self.workflow_populator.create_workflow(parameter_input_workflow("text_input", "text", [negated]))
        downloaded = self.workflow_populator.download_workflow(workflow_id)
        assert json.loads(downloaded["steps"]["0"]["tool_state"])["validators"] == [negated]
        with self.dataset_populator.test_history() as history_id:
            rejected = self.workflow_populator.invoke_workflow(
                workflow_id, history_id=history_id, inputs={"text_input": "bad1"}, inputs_by="name"
            )
            self._assert_status_code_is(rejected, 400)
            assert rejected.json()["err_msg"] == "text_input: no bad"
            accepted = self.workflow_populator.invoke_workflow(
                workflow_id, history_id=history_id, inputs={"text_input": "good"}, inputs_by="name"
            )
            self._assert_status_code_is(accepted, 200)

    def test_import_rejects_negated_parameter_range_with_min_greater_than_max(self):
        inverted = {"type": "in_range", "min": 5, "max": 1, "negate": True}
        response = self.workflow_populator.create_workflow_response(
            parameter_input_workflow("int_input", "integer", [inverted])
        )
        self._assert_status_code_is(response, 400)
        assert (
            response.json()["err_msg"]
            == "Invalid validator on workflow parameter input 'int_input': min must be less than or equal to max"
        )

    def test_run_with_text_input_connection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  data_input: data
  text_input: text
steps:
  randomlines:
    tool_id: random_lines1
    state:
      num_lines: 1
      input:
        $link: data_input
      seed_source:
        seed_source_selector: set_seed
        seed:
          $link: text_input
""",
                test_data="""
data_input:
  value: 1.bed
  type: File
text_input:
  value: asdf
  type: raw
""",
                history_id=history_id,
            )

            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            content = self.dataset_populator.get_history_dataset_content(history_id)
            assert "chrX\t152691446\t152691471\tCCDS14735.1_cds_0_0_chrX_152691447_f\t0\t+\n" == content

    def test_run_with_numeric_input_connection(self, history_id):
        self._run_jobs(
            """
class: GalaxyWorkflow
steps:
- label: forty_two
  tool_id: expression_forty_two
  state: {}
- label: consume_expression_parameter
  tool_id: cheetah_casting
  state:
    floattest: 3.14
    inttest:
      $link: forty_two/out1
test_data: {}
""",
            history_id=history_id,
        )

        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        content = self.dataset_populator.get_history_dataset_content(history_id)
        lines = content.split("\n")
        assert len(lines) == 4
        str_43 = lines[0]
        str_4point14 = lines[2]
        assert lines[3] == ""
        assert int(str_43) == 43
        assert abs(float(str_4point14) - 4.14) < 0.0001

    @skip_without_tool("create_input_collection")
    def test_workflow_optional_input_text_parameter_reevaluation(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  text_input:
    type: text
    optional: true
    default: ''
steps:
  create_collection:
    tool_id: create_input_collection
  nested_workflow:
    in:
      inner_input: create_collection/output
      inner_text_input: text_input
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input:
          type: data_collection_input
        inner_text_input:
          type: text
          optional: true
          default: ''
      steps:
        apply:
          tool_id: __APPLY_RULES__
          in:
            input: inner_input
          state:
            rules:
              rules:
                - type: add_column_metadata
                  value: identifier0
              mapping:
                - type: list_identifiers
                  columns: [0]
      echo:
        cat1:
          in:
            input1: apply/output
          out:
            out_file1:
              rename: "#{inner_text_input} suffix"
        """,
                history_id=history_id,
            )

    @skip_without_tool("identifier_single")
    def test_workflow_rerun_mapped_identifier_step_with_use_cached_job(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_list:
    type: collection
    collection_type: list
steps:
  cat:
    tool_id: cat1
    in:
      input1: input_list
  identifier:
    tool_id: identifier_single
    in:
      input1: cat/out_file1
""")
        with (
            self.dataset_populator.test_history() as history_id_one,
            self.dataset_populator.test_history() as history_id_two,
        ):
            hdca = self.dataset_collection_populator.create_list_in_history(
                history_id_one, contents=[("sample_a", "a\n")], direct_upload=False, wait=True
            ).json()
            first_invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id_one, inputs={"0": {"src": "hdca", "id": hdca["id"]}}
            ).json()["id"]
            copy = self.dataset_collection_populator.copy_collection(history_id_two, hdca["id"]).json()
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id,
                history_id=history_id_two,
                inputs={"0": {"src": "hdca", "id": copy["id"]}},
                request={"use_cached_job": True},
            ).json()["id"]
            first_job_id = self._tool_job_id(first_invocation_id, "identifier_single")
            job = self.dataset_populator.get_job_details(
                self._tool_job_id(invocation_id, "identifier_single"), full=True
            ).json()
            assert job["copied_from_job_id"] == first_job_id

    @skip_without_tool("cat1")
    def test_workflow_step_reusing_plain_job_runs_post_job_actions(self, history_id):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  cat:
    tool_id: cat1
    in:
      input1: input1
    out:
      out_file1:
        hide: true
        set_columns: {nameCol: 4}
""")
        hda = self.dataset_populator.new_dataset(
            history_id, content="chr1\t10\t20\tx\n", file_type="interval", wait=True
        )
        plain = self.dataset_populator.run_tool("cat1", {"input1": {"src": "hda", "id": hda["id"]}}, history_id)
        self.dataset_populator.wait_for_job(plain["jobs"][0]["id"], assert_ok=True)
        self.dataset_populator.rename_dataset(hda["id"])
        invocation_id = self.workflow_populator.invoke_workflow_and_wait(
            workflow_id,
            history_id=history_id,
            inputs={"0": {"src": "hda", "id": hda["id"]}},
            request={"use_cached_job": True},
        ).json()["id"]
        job = self.dataset_populator.get_job_details(self._tool_job_id(invocation_id, "cat1"), full=True).json()
        assert job["copied_from_job_id"] == plain["jobs"][0]["id"]
        output = self.dataset_populator.get_history_dataset_details(
            history_id, dataset_id=job["outputs"]["out_file1"]["id"]
        )
        assert not output["visible"]
        assert output.get("metadata_nameCol") == 4

    def _tool_job_id(self, invocation_id, tool_id):
        jobs = self.workflow_populator.get_invocation_jobs(invocation_id)
        tool_jobs = [j for j in jobs if j["tool_id"] == tool_id]
        assert len(tool_jobs) == 1
        return tool_jobs[0]["id"]

    @skip_without_tool("cat1")
    def test_workflow_rerun_with_use_cached_job(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_run")
        # We launch a workflow
        with (
            self.dataset_populator.test_history() as history_id_one,
            self.dataset_populator.test_history() as history_id_two,
        ):
            workflow_request, _, workflow_id = self._setup_workflow_run(workflow, history_id=history_id_one)
            invocation_id = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request
            ).json()["id"]
            invocation_1 = self.workflow_populator.get_invocation(invocation_id)
            # We copy the workflow inputs to a new history
            new_workflow_request = workflow_request.copy()
            new_ds_map = json.loads(new_workflow_request["ds_map"])
            for key, input_values in invocation_1["inputs"].items():
                copy_payload = {"content": input_values["id"], "source": "hda", "type": "dataset"}
                copy_response = self._post(f"histories/{history_id_two}/contents", data=copy_payload, json=True).json()
                new_ds_map[key]["id"] = copy_response["id"]
            new_workflow_request["ds_map"] = json.dumps(new_ds_map, sort_keys=True)
            new_workflow_request["history"] = f"hist_id={history_id_two}"
            new_workflow_request["use_cached_job"] = True
            # We run the workflow again, it should not produce any new outputs
            new_workflow_response = self.workflow_populator.invoke_workflow_raw(
                workflow_id, new_workflow_request, assert_ok=True
            ).json()
            invocation_id = new_workflow_response["id"]

            request = self.workflow_populator.invocation_to_request(invocation_id)
            assert request["use_cached_job"] is True

            self.workflow_populator.wait_for_invocation_and_jobs(history_id_two, workflow_id, invocation_id)

            # get_history_dataset_details defaults to last item in history, so since we've done
            # wait_for_invocation_and_jobs - this will be the output of the cat1 job for both histories
            # (the only job in the loaded workflow).
            first_wf_output_hda = self.dataset_populator.get_history_dataset_details(history_id=history_id_one)
            second_wf_output_hda = self.dataset_populator.get_history_dataset_details(history_id=history_id_two)

            first_wf_output = self._get(f"datasets/{first_wf_output_hda['id']}").json()
            second_wf_output = self._get(f"datasets/{second_wf_output_hda['id']}").json()
            assert (
                first_wf_output["file_name"] == second_wf_output["file_name"]
            ), f"first output:\n{first_wf_output}\nsecond output:\n{second_wf_output}"

    @skip_without_tool("cat1")
    def test_workflow_rerun_with_use_cached_job_hides_output(self, history_id: str):
        run_summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input1
    out:
      out_file1:
        hide: true
""",
            test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
            history_id=history_id,
        )
        first_output = self.dataset_populator.get_history_dataset_details(history_id=history_id, hid=2)
        assert not first_output["visible"], f"Expected output to be hidden on first run: {first_output}"

        # Unhide the output so we can verify the cached rerun hides it again
        # (rather than just preserving already-hidden state)
        self.dataset_populator.update_dataset(first_output["id"], {"visible": True})
        first_output = self.dataset_populator.get_history_dataset_details(history_id=history_id, hid=2)
        assert first_output["visible"]

        rerun_summary = self.workflow_populator.rerun(run_summary, use_cached_job=True)
        # Verify job was actually cached
        for job in rerun_summary.jobs:
            job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
            assert job_details["copied_from_job_id"], f"Expected job to be cached: {job_details}"

        cached_output = self.dataset_populator.get_history_dataset_details(history_id=history_id, hid=3)
        assert not cached_output["visible"], f"Expected output to be hidden with cached job: {cached_output}"

    @skip_without_tool("cat1")
    @skip_without_tool("identifier_multiple")
    def test_workflow_rerun_with_cached_job_consumes_implicit_hdca(self, history_id: str):
        workflow = """
class: GalaxyWorkflow
inputs:
  collection_input:
    type: data_collection_input
steps:
  map_over:
    tool_id: cat1
    in:
      input1: collection_input
  consume_hdca:
    tool_id: identifier_multiple
    in:
      input1: map_over/out_file1
"""
        workflow_id = self.workflow_populator.upload_yaml_workflow(name="Consume HDCA", yaml_content=workflow)
        hdca1 = self.dataset_collection_populator.create_list_in_history(
            history_id, contents=[("sample1-1", "1 2 3"), ("sample2-1", "7 8 9")]
        ).json()
        hdca1 = self.dataset_collection_populator.wait_for_fetched_collection(hdca1)
        workflow_request = {
            "inputs": json.dumps({"collection_input": self._ds_entry(hdca1)}),
            "history": f"hist_id={history_id}",
            "use_cached_job": True,
            "inputs_by": "name",
        }
        first_invocation_summary = self.workflow_populator.invoke_workflow_and_wait(
            workflow_id, request=workflow_request
        ).json()
        first_invocation = self.workflow_populator.get_invocation(first_invocation_summary["id"], step_details=True)
        final_job_id_first_invocation = first_invocation["steps"][2]["jobs"][0]["id"]
        second_invocation_summary = self.workflow_populator.invoke_workflow_and_wait(
            workflow_id, request=workflow_request
        ).json()
        second_invocation = self.workflow_populator.get_invocation(second_invocation_summary["id"], step_details=True)
        final_job_id_second_invocation = second_invocation["steps"][2]["jobs"][0]["id"]
        final_job = self.dataset_populator.get_job_details(final_job_id_second_invocation, full=True).json()
        assert final_job["copied_from_job_id"] == final_job_id_first_invocation

    @skip_without_tool("cat1")
    def test_nested_workflow_rerun_with_use_cached_job(self):
        with (
            self.dataset_populator.test_history() as history_id_one,
            self.dataset_populator.test_history() as history_id_two,
        ):
            test_data = """
outer_input:
  value: 1.bed
  type: File
"""
            run_jobs_summary = self._run_workflow(
                WORKFLOW_NESTED_SIMPLE, test_data=test_data, history_id=history_id_one
            )
            workflow_id = run_jobs_summary.workflow_id
            workflow_request = run_jobs_summary.workflow_request
            # We copy the inputs to a new history and re-run the workflow
            inputs = json.loads(workflow_request["inputs"])
            dataset_type = inputs["outer_input"]["src"]
            dataset_id = inputs["outer_input"]["id"]
            copy_payload = {"content": dataset_id, "source": dataset_type, "type": "dataset"}
            copy_response = self._post(f"histories/{history_id_two}/contents", data=copy_payload, json=True)
            self._assert_status_code_is(copy_response, 200)
            new_dataset_id = copy_response.json()["id"]
            inputs["outer_input"]["id"] = new_dataset_id
            workflow_request["use_cached_job"] = True
            workflow_request["history"] = f"hist_id={history_id_two}"
            workflow_request["inputs"] = json.dumps(inputs)
            self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=run_jobs_summary.workflow_request)
            # Now make sure that the HDAs in each history point to the same dataset instances
            history_one_contents = self.__history_contents(history_id_one)
            history_two_contents = self.__history_contents(history_id_two)
            assert len(history_one_contents) == len(history_two_contents)
            for i, (item_one, item_two) in enumerate(zip(history_one_contents, history_two_contents)):
                assert (
                    item_one["dataset_id"] == item_two["dataset_id"]
                ), 'Dataset ids should match, but "{}" and "{}" are not the same for History item {}.'.format(
                    item_one["dataset_id"], item_two["dataset_id"], i + 1
                )

    def test_cannot_run_inaccessible_workflow(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_run_cannot_access")
        workflow_request, _, workflow_id = self._setup_workflow_run(workflow)
        with self._different_user():
            run_workflow_response = self._post(f"workflows/{workflow_id}/invocations", data=workflow_request, json=True)
            self._assert_status_code_is(run_workflow_response, 403)

    def test_400_on_invalid_workflow_id(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_run_does_not_exist")
        workflow_request, _, _ = self._setup_workflow_run(workflow)
        run_workflow_response = self._post(f"workflows/{self._random_key()}/invocations", data=workflow_request)
        self._assert_status_code_is(run_workflow_response, 400)

    def test_cannot_run_against_other_users_history(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_run_does_not_exist")
        workflow_request, history_id, workflow_id = self._setup_workflow_run(workflow)
        with self._different_user():
            other_history_id = self.dataset_populator.new_history()
        workflow_request["history"] = f"hist_id={other_history_id}"
        run_workflow_response = self._post(f"workflows/{workflow_id}/invocations", data=workflow_request, json=True)
        self._assert_status_code_is(run_workflow_response, 403)

    def test_cannot_run_workflow_as_anon(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_run_anon_user")
        workflow_request, _, workflow_id = self._setup_workflow_run(workflow)
        with self._different_user(anon=True):
            run_workflow_response = self._post(f"workflows/{workflow_id}/invocations", data=workflow_request, json=True)
            self._assert_status_code_is(run_workflow_response, 403)
            self._assert_error_code_is(run_workflow_response, error_codes.error_codes_by_name["USER_NO_API_KEY"])

    def test_cannot_run_bootstrap_admin_workflow(self):
        workflow = self.workflow_populator.load_workflow(name="test_bootstrap_admin_cannot_run")
        workflow_request, *_ = self._setup_workflow_run(workflow)
        run_workflow_response = self._post("workflows", data=workflow_request, key=self.master_api_key, json=True)
        self._assert_status_code_is(run_workflow_response, 400)

    @skip_without_tool("cat")
    @skip_without_tool("cat_list")
    def test_workflow_run_with_matching_lists(self):
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_matching_lists")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        with self.dataset_populator.test_history() as history_id:
            hdca1 = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=[("sample1-1", "1 2 3"), ("sample2-1", "7 8 9")]
            ).json()
            hdca2 = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=[("sample1-2", "4 5 6"), ("sample2-2", "0 a b")]
            ).json()
            hdca1 = self.dataset_collection_populator.wait_for_fetched_collection(hdca1)
            hdca2 = self.dataset_collection_populator.wait_for_fetched_collection(hdca2)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            label_map = {"list1": self._ds_entry(hdca1), "list2": self._ds_entry(hdca2)}
            workflow_request = dict(
                ds_map=self.workflow_populator.build_ds_map(workflow_id, label_map),
            )
            self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, history_id=history_id, request=workflow_request
            )
            assert "1 2 3\n4 5 6\n7 8 9\n0 a b\n" == self.dataset_populator.get_history_dataset_content(history_id)

    def test_workflow_stability(self):
        # Run this index stability test with following command:
        #   ./run_tests.sh test/api/test_workflows.py:TestWorkflowsApi.test_workflow_stability
        num_tests = 1
        for workflow_file in ["test_workflow_topoambigouity", "test_workflow_topoambigouity_auto_laidout"]:
            workflow = self.workflow_populator.load_workflow_from_resource(workflow_file)
            last_step_map = self._step_map(workflow)
            for _ in range(num_tests):
                uploaded_workflow_id = self.workflow_populator.create_workflow(workflow)
                downloaded_workflow = self._download_workflow(uploaded_workflow_id)
                step_map = self._step_map(downloaded_workflow)
                assert step_map == last_step_map
                last_step_map = step_map

    def _step_map(self, workflow):
        # Build dict mapping 'tep index to input name.
        step_map = {}
        for step_index, step in workflow["steps"].items():
            if step["type"] == "data_input":
                step_map[step_index] = step["inputs"][0]["name"]
        return step_map

    def test_empty_create(self):
        response = self._post("workflows")
        self._assert_status_code_is(response, 400)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_MISSING_PARAMETER"])

    def test_invalid_create_multiple_types(self):
        data = {"shared_workflow_id": "1234567890abcdef", "from_history_id": "1234567890abcdef"}
        response = self._post("workflows", data)
        self._assert_status_code_is(response, 400)
        self._assert_error_code_is(response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"])

    @skip_without_tool("cat1")
    def test_run_with_pja(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_pja_run", add_pja=True)
        workflow_request, history_id, workflow_id = self._setup_workflow_run(workflow, inputs_by="step_index")
        workflow_request["replacement_params"] = dumps(dict(replaceme="was replaced"))
        run_workflow_response = self.workflow_populator.invoke_workflow_raw(
            workflow_id, workflow_request, assert_ok=True
        )
        invocation_id = run_workflow_response.json()["id"]
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id, assert_ok=True)
        content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
        assert content["name"] == "foo was replaced"

        request = self.workflow_populator.invocation_to_request(invocation_id)
        assert request["replacement_params"]["replaceme"] == "was replaced"

    @skip_without_tool("cat1")
    def test_run_with_non_string_replacement_params(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_pja_run", add_pja=True)
        workflow_request, _, workflow_id = self._setup_workflow_run(workflow, inputs_by="step_index")
        del workflow_request["history"]
        history_name = f"non-string replacement history {uuid4()}"
        workflow_request["new_history_name"] = history_name
        workflow_request["replacement_params"] = dumps(dict(replaceme={"nested_key": "was replaced"}))
        run_workflow_response = self.workflow_populator.invoke_workflow_raw(
            workflow_id, workflow_request, assert_ok=False
        )
        self._assert_status_code_is(run_workflow_response, 400)
        self._assert_error_code_is(
            run_workflow_response, error_codes.error_codes_by_name["USER_REQUEST_INVALID_PARAMETER"]
        )
        assert run_workflow_response.json()["err_msg"] == "Replacement parameter 'replaceme' must be a string, got dict"
        assert not [h for h in self.dataset_populator.get_histories() if h["name"].startswith(history_name)]

    @skip_without_tool("hidden_param")
    def test_hidden_param_in_workflow(self):
        with self.dataset_populator.test_history() as history_id:
            run_object = self._run_workflow(
                """
class: GalaxyWorkflow
steps:
  step1:
    tool_id: hidden_param
""",
                test_data={},
                history_id=history_id,
                wait=False,
            )
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id, run_object.workflow_id, run_object.invocation_id
            )
            contents = self.__history_contents(history_id)
            assert len(contents) == 1
            okay_dataset = contents[0]
            assert okay_dataset["state"] == "ok"
            content = self.dataset_populator.get_history_dataset_content(history_id, hid=1)
            assert content == "1\n"

    @skip_without_tool("gx_hidden_data")
    @skip_without_tool("hidden_param")
    def test_runtime_value_for_hidden_params_in_workflow(self):
        def tool_step(order_index: int, tool_id: str, tool_version: str, parameter: str) -> dict[str, Any]:
            return {
                "id": order_index,
                "type": "tool",
                "tool_id": tool_id,
                "tool_version": tool_version,
                "tool_state": dumps({parameter: {"__class__": "RuntimeValue"}}),
                "input_connections": {},
                "position": {"left": 0, "top": 0},
            }

        workflow_id = self.workflow_populator.create_workflow(
            {
                "a_galaxy_workflow": "true",
                "format-version": "0.1",
                "name": "runtime values for hidden parameters",
                "steps": {
                    "0": tool_step(0, "gx_hidden_data", "1.0.0", "parameter"),
                    "1": tool_step(1, "hidden_param", "0.1.0", "hidden_param"),
                },
            }
        )
        for step in self._download_workflow(workflow_id)["steps"].values():
            assert "RuntimeValue" not in step["tool_state"]
        with self.dataset_populator.test_history() as history_id:
            self.workflow_populator.invoke_workflow_and_wait(workflow_id, history_id=history_id)
            assert self.dataset_populator.get_history_dataset_content(history_id, hid=1) == "NO_DATA\n"
            assert self.dataset_populator.get_history_dataset_content(history_id, hid=2) == "1\n"

    @skip_without_tool("output_filter")
    def test_optional_workflow_output(self):
        with self.dataset_populator.test_history() as history_id:
            run_object = self._run_workflow(
                """
class: GalaxyWorkflow
inputs: []
outputs:
  wf_output_1:
    outputSource: output_filter/out_1
steps:
  output_filter:
    tool_id: output_filter
    state:
      produce_out_1: False
      filter_text_1: 'foo'
      produce_collection: False
""",
                test_data={},
                history_id=history_id,
                wait=False,
            )
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id, run_object.workflow_id, run_object.invocation_id
            )
            contents = self.__history_contents(history_id)
            assert len(contents) == 1
            okay_dataset = contents[0]
            assert okay_dataset["state"] == "ok"

    @skip_without_tool("output_filter_with_input_optional")
    def test_workflow_optional_input_filtering(self):
        with self.dataset_populator.test_history() as history_id:
            test_data = """
input1:
  collection_type: list
  elements:
    - identifier: A
      content: A
"""
            run_object = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
outputs:
  wf_output_1:
    outputSource: output_filter/out_1
steps:
  output_filter:
    tool_id: output_filter_with_input_optional
    in:
      input_1: input1
""",
                test_data=test_data,
                history_id=history_id,
                wait=False,
            )
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id, run_object.workflow_id, run_object.invocation_id
            )
            contents = self.__history_contents(history_id)
            assert len(contents) == 4
            for content in contents:
                if content["history_content_type"] == "dataset":
                    assert content["state"] == "ok"
                else:
                    print(content)
                    assert content["populated_state"] == "ok"

    def _run_output_filter_on_input_ext(
        self,
        history_id: str,
        second_ext: str,
        consumed_output: str,
        first_ext: str = "txt",
        tool_id: str = "output_filter_on_input_ext",
    ):
        """Map ``tool_id`` over a list and feed ``consumed_output`` into a mapped-over cat."""
        summary = self._run_workflow(
            f"""
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps:
  output_filter:
    tool_id: {tool_id}
    in:
      input_1: input1
  consumer:
    tool_id: cat
    in:
      input1: output_filter/{consumed_output}
test_data:
  input1:
    collection_type: list
    elements:
      - identifier: A
        content: ">A\\nACGT"
        ext: {first_ext}
      - identifier: B
        content: ">B\\nACGT"
        ext: {second_ext}
""",
            history_id=history_id,
            assert_ok=False,
            wait=True,
        )
        return self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)

    def _assert_failed_on_output_not_found(self, invocation: dict, output_name: str):
        assert invocation["state"] == "failed"
        assert len(invocation["messages"]) == 1
        message = invocation["messages"][0]
        assert message["reason"] == "output_not_found"
        assert message["output_name"] == output_name
        assert message["workflow_step_id"] == 2
        assert message["dependent_workflow_step_id"] == 1

    @skip_without_tool("output_filter_on_input_ext")
    def test_map_over_output_filtered_on_input_ext(self, history_id):
        # Every job filters out_tabular out, so the step must not create a collection for it.
        invocation = self._run_output_filter_on_input_ext(history_id, second_ext="txt", consumed_output="out_tabular")
        assert set(invocation["steps"][1]["output_collections"]) == {"out_txt"}
        self._assert_failed_on_output_not_found(invocation, "out_tabular")

    @skip_without_tool("output_filter_on_input_ext")
    def test_map_over_output_filtered_for_some_elements(self, history_id):
        # The job of element B filters out_txt out, which leaves that element of the collection empty.
        invocation = self._run_output_filter_on_input_ext(history_id, second_ext="tabular", consumed_output="out_txt")
        self._assert_failed_on_output_not_found(invocation, "out_txt")
        assert not invocation["steps"][2]["jobs"]

    @skip_without_tool("output_filter_on_converted_input_ext")
    def test_map_over_output_filtered_on_converted_input_ext(self, history_id):
        # The jobs get the tabular conversion of the fasta inputs, so they create out_tabular and not out_txt.
        invocation = self._run_output_filter_on_input_ext(
            history_id,
            first_ext="fasta",
            second_ext="fasta",
            consumed_output="out_tabular",
            tool_id="output_filter_on_converted_input_ext",
        )
        assert set(invocation["steps"][1]["output_collections"]) == {"out_tabular"}
        # The invocation completes once its jobs are done, which can be before it is read here.
        assert invocation["state"] in ("scheduled", "completed")
        assert not invocation["messages"]
        assert len(invocation["steps"][2]["jobs"]) == 2
        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        # Each input is converted once, by a job that belongs to the invocation like the jobs of the step.
        converter_jobs = self.dataset_populator.history_jobs_for_tool(history_id, "CONVERTER_fasta_to_tabular")
        assert len(converter_jobs) == 2
        for converter_job in converter_jobs:
            job_details = self.dataset_populator.get_job_details(converter_job["id"], full=True).json()
            assert "__workflow_invocation_uuid__" in job_details["params"]

    @skip_without_tool("output_filter_on_input_ext")
    def test_delayed_map_over_keeps_output_filtered_on_unresolved_input_ext(self, test_http_server):
        # The step creates its output collections and is then delayed, because the datatypes of
        # the collection input are not resolved yet. Its jobs are created once they are, and get
        # tabular inputs. The collection of out_tabular must not be filtered out on 'auto'.
        gate = ResponseGate()
        with self.dataset_populator.test_history() as history_id:
            try:
                slow_hdas = self._fetch_slow_auto_hdas(history_id, test_http_server, body="a\tb\nc\td\n", gate=gate)
                # Copy the uploads while their job downloads them, so after the job is set up.
                assert gate.requested.wait(60), "The upload job did not request its source"
                create_response = self._post(
                    "dataset_collections",
                    {
                        "history_id": history_id,
                        "instance_type": "history",
                        "collection_type": "list",
                        "copy_elements": True,
                        "element_identifiers": [
                            {"name": f"element{i}", "src": "hda", "id": hda["id"]} for i, hda in enumerate(slow_hdas)
                        ],
                    },
                    json=True,
                )
                self._assert_status_code_is(create_response, 200)
                input_hdca = create_response.json()
                assert [element["object"]["file_ext"] for element in input_hdca["elements"]] == ["auto", "auto"]
                workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input_list:
    type: collection
    collection_type: list
steps:
  output_filter:
    tool_id: output_filter_on_input_ext
    in:
      input_1: input_list
      input_2: input_list
""")
                invocation_response = self.workflow_populator.invoke_workflow(
                    workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": input_hdca["id"]}}
                )
                self._assert_status_code_is(invocation_response, 200)
                invocation_id = invocation_response.json()["id"]

                def tool_step_with_outputs():
                    invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
                    for step in invocation["steps"]:
                        if step["order_index"] == 1 and step["output_collections"]:
                            return step
                    return None

                # The step is scheduled while its inputs are still 'auto', creates its output
                # collections and is delayed until they are resolved.
                tool_step = wait_on(tool_step_with_outputs, "the tool step to create its output collections")
                assert tool_step["jobs"] == [], tool_step
                assert sorted(tool_step["output_collections"]) == ["out_tabular", "out_txt"], tool_step
            finally:
                gate.released.set()
            self.workflow_populator.wait_for_invocation(workflow_id, invocation_id)
            invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
            tool_step = next(step for step in invocation["steps"] if step["order_index"] == 1)
            assert len(tool_step["jobs"]) == 2, tool_step
            assert "out_tabular" in tool_step["output_collections"], tool_step
            out_tabular_id = tool_step["output_collections"]["out_tabular"]["id"]
            # Both jobs end in error: the step also keeps the collection of out_txt, which the jobs
            # filter out, and metadata setup fails on its empty elements. So the history is not ok.
            out_tabular = self.dataset_populator.get_history_collection_details(
                history_id, content_id=out_tabular_id, assert_ok=False
            )
            assert all(element["object"] for element in out_tabular["elements"]), out_tabular
            # The copies made while the upload ran get the datatype it found.
            input_hdca = self._get(f"histories/{history_id}/contents/dataset_collections/{input_hdca['id']}").json()
            input_exts = [element["object"]["file_ext"] for element in input_hdca["elements"]]
            assert input_exts == ["tabular", "tabular"], input_hdca

    @skip_without_tool("cat")
    def test_run_rename_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        rename: "my new name"
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_dataset_details(history_id, hid=4, wait=True, assert_ok=True)
            name = content["name"]
            assert name == "my new name", name
            assert content["history_content_type"] == "dataset"
            content = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            name = content["name"]
            assert content["history_content_type"] == "dataset_collection", content
            assert name == "my new name", name

    @skip_without_tool("cat")
    def test_run_rename_based_on_inputs_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        rename: "#{input1} suffix"
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            name = content["name"]
            assert content["history_content_type"] == "dataset_collection", content
            assert name == "the_dataset_list suffix", name

    @skip_without_tool("cat")
    def test_run_rename_based_on_repeat_input_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
  input2: data
steps:
  first_cat:
    tool_id: cat
    state:
      input1:
        $link: input1
      queries:
        - input2:
            $link: input2
    out:
      out_file1:
        rename: "#{input2} and #{queries_0.input2 | basename} suffix"
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
input2:
  value: 1.fasta
  type: File
  name: fasta2.fasta
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_collection_details(
                history_id, hid=4, wait=True, assert_ok=True
            )
            assert content["history_content_type"] == "dataset_collection", content
            assert content["name"] == "fasta2.fasta and fasta2 suffix", content["name"]

    @skip_without_tool("mapper2")
    def test_run_rename_based_on_conditional_and_unmapped_inputs_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  fasta_input: data
  fastq_input:
    type: collection
    collection_type: list
steps:
  mapping:
    tool_id: mapper2
    state:
      fastq_input:
        fastq_input_selector: single
        fastq_input1:
          $link: fastq_input
      reference:
        $link: fasta_input
    out:
      out_file1:
        rename: "#{fastq_input.fastq_input1} and #{reference} suffix"
""",
                test_data="""
fasta_input:
  value: 1.fasta
  type: File
  name: fasta1
  file_type: fasta
fastq_input:
  collection_type: list
  name: the_fastq_list
  elements:
    - identifier: el1
      value: 1.fastqsanger
      type: File
      ext: fastqsanger
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_collection_details(
                history_id, hid=4, wait=True, assert_ok=True
            )
            assert content["history_content_type"] == "dataset_collection", content
            assert content["name"] == "the_fastq_list and fasta1 suffix", content["name"]

    @skip_without_tool("validation_empty_dataset")
    def test_run_rename_based_on_multiple_input_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
  bed1: data
  bed2: data
steps:
  validate:
    tool_id: validation_empty_dataset
    in:
      input1: input1
      input_mult:
        - bed1
        - bed2
    out:
      out_file1:
        rename: "#{input_mult}, #{input_mult1} and #{input_mult2} suffix"
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.bed
      type: File
      ext: txt
bed1:
  value: 1.bed
  type: File
  name: first.bed
  file_type: txt
bed2:
  value: 2.bed
  type: File
  name: second.bed
  file_type: txt
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_collection_details(
                history_id, hid=5, wait=True, assert_ok=True
            )
            assert content["history_content_type"] == "dataset_collection", content
            assert content["name"] == "first.bed, first.bed and second.bed suffix", content["name"]

    @skip_without_tool("collection_creates_pair")
    def test_run_rename_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  - tool_id: collection_creates_pair
    in:
      input1: input1
    out:
      paired_output:
        rename: "my new name"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=4, wait=True, assert_ok=True
            )
            assert details1["elements"][0]["object"]["visible"] is False
            assert details1["name"] == "my new name", details1
            assert details1["history_content_type"] == "dataset_collection"

    @skip_without_tool("__BUILD_LIST__")
    def test_run_build_list_hide_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  - tool_id: __BUILD_LIST__
    in:
      datasets_0|input: input1
    state:
      datasets:
      - id_cond:
          id_select: id
    out:
      output:
        hide: true
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            assert details1["elements"][0]["object"]["visible"] is False
            assert details1["name"] == "dataset 1 (as list)", details1
            assert details1["visible"] is False

    @skip_without_tool("__BUILD_LIST__")
    def test_run_build_list_delete_intermediate_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  - tool_id: __BUILD_LIST__
    in:
      datasets_0|input: input1
    state:
      datasets:
      - id_cond:
          id_select: id
    out:
      output:
        delete_intermediate_datasets: true
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            assert details1["elements"][0]["object"]["visible"] is False
            assert details1["name"] == "dataset 1 (as list)", details1
            # FIXME: this doesn't work because the workflow is still being scheduled
            # TODO: Implement a way to run PJAs that couldn't be run during/after the job
            # after the workflow has run to completion
            assert details1["deleted"] is False

    @skip_without_tool("__BUILD_LIST__")
    def test_run_build_list_change_datatype_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  - tool_id: __BUILD_LIST__
    in:
      datasets_0|input: input1
    state:
      datasets:
      - id_cond:
          id_select: idx
    out:
      output:
        change_datatype: txt
  - tool_id: __BUILD_LIST__
    in:
      datasets_0|input: input1
    state:
      datasets:
      - id_cond:
          id_select: idx
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  file_type: fasta
  name: fasta1
""",
                history_id=history_id,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            assert details1["name"] == "dataset 1 (as list)", details1
            assert details1["elements"][0]["object"]["visible"] is False
            assert details1["elements"][0]["object"]["file_ext"] == "txt"
            details2 = self.dataset_populator.get_history_collection_details(
                history_id, hid=5, wait=True, assert_ok=True
            )
            # Also check that we don't overwrite the original HDA's datatype
            assert details2["elements"][0]["object"]["file_ext"] == "fasta"

    @skip_without_tool("__EXTRACT_DATASET__")
    def test_run_build_list_change_datatype_new_metadata_file_parameter(self):
        # Regression test for changing datatype to a datatype with a MetadataFileParameter
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  build_list:
    tool_id: __BUILD_LIST__
    in:
      datasets_0|input: input1
  extract_dataset:
    tool_id: __EXTRACT_DATASET__
    in:
      input: build_list/output
    out:
      output:
        change_datatype: vcf_bgzip
""",
                test_data="""
input1:
  value: test.vcf.gz
  type: File
  file_type: vcf_bgzip
""",
                history_id=history_id,
                assert_ok=True,
                wait=True,
            )

    @skip_without_tool("__BUILD_LIST__")
    def test_run_build_list_rename_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  - tool_id: __BUILD_LIST__
    in:
      datasets_0|input: input1
    state:
      datasets:
      - id_cond:
          id_select: idx
    out:
      output:
        rename: "my new name"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            assert details1["elements"][0]["object"]["visible"] is False
            assert details1["name"] == "my new name", details1
            assert details1["history_content_type"] == "dataset_collection"

    @skip_without_tool("create_2")
    def test_run_rename_multiple_outputs(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs: []
steps:
  create_2:
    tool_id: create_2
    state:
      sleep_time: 0
    out:
      out_file1:
        rename: "my new name"
      out_file2:
        rename: "my other new name"
""",
                test_data={},
                history_id=history_id,
            )
        details1 = self.dataset_populator.get_history_dataset_details(history_id, hid=1, wait=True, assert_ok=True)
        details2 = self.dataset_populator.get_history_dataset_details(history_id, hid=2)

        assert details1["name"] == "my new name"
        assert details2["name"] == "my other new name"

    @skip_without_tool("cat")
    def test_run_rename_based_on_input(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(WORKFLOW_RENAME_ON_INPUT, history_id=history_id)
            content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
            name = content["name"]
            assert name == "fasta1 suffix", name

    @skip_without_tool("fail_identifier")
    @skip_without_tool("cat")
    def test_run_rename_when_resuming_jobs(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_fail:
    tool_id: fail_identifier
    state:
      failbool: true
      input1:
        $link: input1
  cat:
    tool_id: cat
    in:
      input1: first_fail/out_file1
    out:
      out_file1:
        rename: "#{input1} suffix"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fail
""",
                history_id=history_id,
                wait=True,
                assert_ok=False,
            )
            content = self.dataset_populator.get_history_dataset_details(history_id, hid=2, wait=True, assert_ok=False)
            name = content["name"]
            assert content["state"] == "error", content
            input1 = self.dataset_populator.get_history_dataset_details(history_id, hid=1, wait=True, assert_ok=False)
            job_id = content["creating_job"]
            inputs = {
                "input1": {"values": [{"src": "hda", "id": input1["id"]}]},
                "failbool": "false",
                "rerun_remap_job_id": job_id,
            }
            self.dataset_populator.run_tool(
                tool_id="fail_identifier",
                inputs=inputs,
                history_id=history_id,
            )
            unpaused_dataset = self.dataset_populator.get_history_dataset_details(
                history_id, wait=True, assert_ok=False
            )
            assert unpaused_dataset["state"] == "ok"
            assert unpaused_dataset["name"] == f"{name} suffix"

    @skip_without_tool("cat")
    def test_run_rename_based_on_input_recursive(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        rename: "#{input1} #{input1 | upper} suffix"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: '#{input1}'
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
            name = content["name"]
            assert name == "#{input1} #{INPUT1} suffix", name

    @skip_without_tool("cat")
    def test_run_rename_based_on_input_repeat(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
  input2: data
steps:
  first_cat:
    tool_id: cat
    state:
      input1:
        $link: input1
      queries:
        - input2:
            $link: input2
    out:
      out_file1:
        rename: "#{queries_0.input2| basename} suffix"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
input2:
  value: 1.fasta
  type: File
  name: fasta2
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
            name = content["name"]
            assert name == "fasta2 suffix", name

    @skip_without_tool("mapper2")
    def test_run_rename_based_on_input_conditional(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  fasta_input: data
  fastq_input: data
steps:
  mapping:
    tool_id: mapper2
    state:
      fastq_input:
        fastq_input_selector: single
        fastq_input1:
          $link: fastq_input
      reference:
        $link: fasta_input
    out:
      out_file1:
        rename: "#{fastq_input.fastq_input1 | basename} suffix"
""",
                test_data="""
fasta_input:
  value: 1.fasta
  type: File
  name: fasta1
  file_type: fasta
fastq_input:
  value: 1.fastqsanger
  type: File
  name: fastq1
  file_type: fastqsanger
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
            name = content["name"]
            assert name == "fastq1 suffix", name

    @skip_without_tool("mapper2")
    def test_run_rename_based_on_input_conditional_legacy_pja_reference(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  fasta_input: data
  fastq_input: data
steps:
  mapping:
    tool_id: mapper2
    state:
      fastq_input:
        fastq_input_selector: single
        fastq_input1:
          $link: fastq_input
      reference:
        $link: fasta_input
    out:
      out_file1:
        # The fully prefixed variant test in "test_run_rename_based_on_input_conditional" should be preferred,
        # but we don't want to break old workflow renaming actions
        rename: "#{fastq_input1 | basename} suffix"
""",
                test_data="""
fasta_input:
  value: 1.fasta
  type: File
  name: fasta1
  file_type: fasta
fastq_input:
  value: 1.fastqsanger
  type: File
  name: fastq1
  file_type: fastqsanger
""",
                history_id=history_id,
            )
            content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
            name = content["name"]
            assert name == "fastq1 suffix", name

    @skip_without_tool("mapper2")
    def test_run_rename_ignores_partial_input_segments(self):
        self._run_rename_ignores_partial_input_segments(mapped=False)

    @skip_without_tool("mapper2")
    def test_run_rename_ignores_partial_input_segments_on_mapped_collection(self):
        self._run_rename_ignores_partial_input_segments(mapped=True)

    def _run_rename_ignores_partial_input_segments(self, mapped):
        workflow = yaml.safe_load("""
class: GalaxyWorkflow
inputs:
  fasta_input: data
  fastq_input: data
steps:
  mapping:
    tool_id: mapper2
    in:
      fastq_input|fastq_input1: fastq_input
      reference: fasta_input
    state:
      fastq_input:
        fastq_input_selector: single
    out:
      out_file1:
        rename: "#{input1}#{fastq_input1 | basename} suffix"
""")
        fastq_input: dict[str, Any] = {
            "value": "1.fastqsanger",
            "type": "File",
            "name": "fastq1.fastq",
            "file_type": "fastqsanger",
        }
        if mapped:
            workflow["inputs"]["fastq_input"] = {"type": "collection", "collection_type": "list"}
            fastq_input = {
                "collection_type": "list",
                "name": "fastq1.fastq",
                "elements": [{"value": "1.fastqsanger", "type": "File", "name": "reads.fastq", "ext": "fastqsanger"}],
            }
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                workflow,
                test_data={
                    "fasta_input": {"value": "1.fasta", "type": "File", "name": "fasta1", "file_type": "fasta"},
                    "fastq_input": fastq_input,
                },
                history_id=history_id,
            )
            if mapped:
                content = self.dataset_populator.get_history_collection_details(history_id, wait=True, assert_ok=True)
                assert content["elements"][0]["object"]["name"] == "reads suffix", content
            else:
                content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
            assert content["name"] == "fastq1 suffix", content

    @skip_without_tool("collection_creates_pair")
    def test_run_hide_on_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  create_pair:
    tool_id: collection_creates_pair
    state:
      input1:
        $link: input1
    out:
      paired_output:
        hide: true
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=4, wait=True, assert_ok=True
            )

            assert details1["history_content_type"] == "dataset_collection"
            assert not details1["visible"], details1

    @skip_without_tool("cat")
    def test_run_hide_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  - id: input1
    type: data_collection_input
    collection_type: list
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        hide: true
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
""",
                history_id=history_id,
            )

            content = self.dataset_populator.get_history_dataset_details(history_id, hid=4, wait=True, assert_ok=True)
            assert content["history_content_type"] == "dataset"
            assert not content["visible"]

            content = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )
            assert content["history_content_type"] == "dataset_collection", content
            assert not content["visible"]

    @skip_without_tool("cat")
    def test_tag_auto_propagation(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        add_tags:
            - "name:treated1fb"
            - "group:condition:treated"
            - "group:type:single-read"
            - "machine:illumina"
  second_cat:
    tool_id: cat
    in:
      input1: first_cat/out_file1
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
                round_trip_format_conversion=True,
            )

            details0 = self.dataset_populator.get_history_dataset_details(history_id, hid=2, wait=True, assert_ok=True)
            tags = details0["tags"]
            assert len(tags) == 4, details0
            assert "name:treated1fb" in tags, tags
            assert "group:condition:treated" in tags, tags
            assert "group:type:single-read" in tags, tags
            assert "machine:illumina" in tags, tags

            details1 = self.dataset_populator.get_history_dataset_details(history_id, hid=3, wait=True, assert_ok=True)
            tags = details1["tags"]
            assert len(tags) == 1, details1
            assert "name:treated1fb" in tags, tags

    @skip_without_tool("collection_creates_pair")
    def test_run_add_tag_on_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  create_pair:
    tool_id: collection_creates_pair
    in:
      input1: input1
    out:
      paired_output:
        add_tags:
            - "name:foo"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
                round_trip_format_conversion=True,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=4, wait=True, assert_ok=True
            )

            assert details1["history_content_type"] == "dataset_collection"
            assert details1["tags"][0] == "name:foo", details1

    @skip_without_tool("cat")
    def test_run_add_tag_on_mapped_over_collection(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1:
    type: collection
    collection_type: list
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        add_tags:
            - "name:foo"
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
""",
                history_id=history_id,
                round_trip_format_conversion=True,
            )
            details1 = self.dataset_populator.get_history_collection_details(
                history_id, hid=3, wait=True, assert_ok=True
            )

            assert details1["history_content_type"] == "dataset_collection"
            assert details1["tags"][0] == "name:foo", details1

    @skip_without_tool("collection_creates_pair")
    @skip_without_tool("cat")
    def test_run_remove_tag_on_collection_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
steps:
  first_cat:
    tool_id: cat
    in:
      input1: input1
    out:
      out_file1:
        add_tags:
          - "name:foo"
  create_pair:
    tool_id: collection_creates_pair
    in:
      input1: first_cat/out_file1
    out:
      paired_output:
        remove_tags:
          - "name:foo"
""",
                test_data="""
input1:
  value: 1.fasta
  type: File
  name: fasta1
""",
                history_id=history_id,
                round_trip_format_conversion=True,
            )
            details_dataset_with_tag = self.dataset_populator.get_history_dataset_details(
                history_id, hid=2, wait=True, assert_ok=True
            )

            assert details_dataset_with_tag["history_content_type"] == "dataset", details_dataset_with_tag
            assert details_dataset_with_tag["tags"][0] == "name:foo", details_dataset_with_tag

            details_collection_without_tag = self.dataset_populator.get_history_collection_details(
                history_id, hid=5, wait=True, assert_ok=True
            )
            assert (
                details_collection_without_tag["history_content_type"] == "dataset_collection"
            ), details_collection_without_tag
            assert len(details_collection_without_tag["tags"]) == 0, details_collection_without_tag

    @skip_without_tool("collection_creates_pair")
    @skip_without_tool("cat")
    def test_run_add_tag_on_database_operation_output(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data_collection
steps:
  extrat:
    tool_id: __EXTRACT_DATASET__
    in:
      input: input1
    out:
      output:
        add_tags:
          - "name:foo"
""",
                test_data="""
input1:
  collection_type: list
  name: the_dataset_list
  elements:
    - identifier: el1
      value: 1.fastq
      type: File
""",
                history_id=history_id,
                round_trip_format_conversion=True,
            )
            details_dataset_with_tag = self.dataset_populator.get_history_dataset_details(
                history_id, hid=3, wait=True, assert_ok=True
            )

            assert details_dataset_with_tag["history_content_type"] == "dataset", details_dataset_with_tag
            assert details_dataset_with_tag["tags"][0] == "name:foo", details_dataset_with_tag

    @skip_without_tool("cat1")
    def test_run_with_runtime_pja(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_pja_runtime")
        uuid0, uuid1, uuid2 = str(uuid4()), str(uuid4()), str(uuid4())
        workflow["steps"]["0"]["uuid"] = uuid0
        workflow["steps"]["1"]["uuid"] = uuid1
        workflow["steps"]["2"]["uuid"] = uuid2
        workflow_request, history_id, workflow_id = self._setup_workflow_run(workflow, inputs_by="step_index")
        workflow_request["replacement_params"] = dumps(dict(replaceme="was replaced"))
        pja_map = {
            "RenameDatasetActionout_file1": dict(
                action_type="RenameDatasetAction",
                output_name="out_file1",
                action_arguments=dict(newname="foo ${replaceme}"),
            )
        }
        workflow_request["parameters"] = dumps({uuid2: {"__POST_JOB_ACTIONS__": pja_map}})

        self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)
        content = self.dataset_populator.get_history_dataset_details(history_id, wait=True, assert_ok=True)
        assert content["name"] == "foo was replaced", content["name"]

        # Test for regression of previous behavior where runtime post job actions
        # would be added to the original workflow post job actions.
        downloaded_workflow = self._download_workflow(workflow_id)
        pjas = list(downloaded_workflow["steps"]["2"]["post_job_actions"].values())
        assert len(pjas) == 0, len(pjas)

    @skip_without_tool("cat1")
    def test_run_with_delayed_runtime_pja(self):
        workflow_id = self._upload_yaml_workflow(
            """
class: GalaxyWorkflow
inputs:
  test_input: data
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: test_input
  the_pause:
    type: pause
    in:
      input: first_cat/out_file1
  second_cat:
    tool_id: cat1
    in:
      input1: the_pause
""",
            round_trip_format_conversion=True,
        )
        downloaded_workflow = self._download_workflow(workflow_id)
        uuid_dict = {int(index): step["uuid"] for index, step in downloaded_workflow["steps"].items()}
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, content="1 2 3")
            self.dataset_populator.wait_for_history(history_id)
            inputs = {
                "0": self._ds_entry(hda),
            }
            uuid2 = uuid_dict[3]
            workflow_request = {}
            workflow_request["replacement_params"] = dumps(dict(replaceme="was replaced"))
            pja_map = {
                "RenameDatasetActionout_file1": dict(
                    action_type="RenameDatasetAction",
                    output_name="out_file1",
                    action_arguments=dict(newname="foo ${replaceme}"),
                )
            }
            workflow_request["parameters"] = dumps({uuid2: {"__POST_JOB_ACTIONS__": pja_map}})
            invocation_id = self.__invoke_workflow(
                workflow_id, inputs=inputs, request=workflow_request, history_id=history_id
            )

            time.sleep(2)
            self.dataset_populator.wait_for_history(history_id)
            self.__review_paused_steps(workflow_id, invocation_id, order_index=2, action=True)

            self.workflow_populator.wait_for_workflow(workflow_id, invocation_id, history_id)
            time.sleep(1)
            content = self.dataset_populator.get_history_dataset_details(history_id)
            assert content["name"] == "foo was replaced", content["name"]

    @skip_without_tool("cat1")
    def test_delete_intermediate_datasets_pja_1(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  wf_output_1:
    outputSource: third_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input1
  second_cat:
    tool_id: cat1
    in:
      input1: first_cat/out_file1
  third_cat:
    tool_id: cat1
    in:
      input1: second_cat/out_file1
    out:
      out_file1:
        delete_intermediate_datasets: true
""",
                test_data={"input1": "hello world"},
                history_id=history_id,
            )
            hda1 = self.dataset_populator.get_history_dataset_details(history_id, hid=1)
            hda2 = self.dataset_populator.get_history_dataset_details(history_id, hid=2)
            hda3 = self.dataset_populator.get_history_dataset_details(history_id, hid=3)
            hda4 = self.dataset_populator.get_history_dataset_details(history_id, hid=4)
            assert not hda1["deleted"]
            assert hda2["deleted"]
            # I think hda3 should be deleted, but the inputs to
            # steps with workflow outputs are not deleted.
            # assert hda3["deleted"]
            print(hda3["deleted"])
            assert not hda4["deleted"]

    @skip_without_tool("cat1")
    def test_validated_post_job_action_validated(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  wf_output_1:
    outputSource: first_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input1
    post_job_actions:
      ValidateOutputsAction:
        action_type: ValidateOutputsAction
""",
                test_data={"input1": {"type": "File", "file_type": "fastqsanger", "value": "1.fastqsanger"}},
                history_id=history_id,
            )
            hda2 = self.dataset_populator.get_history_dataset_details(history_id, hid=2)
            assert hda2["validated_state"] == "ok"

    @skip_without_tool("cat1")
    def test_validated_post_job_action_unvalidated_default(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                WORKFLOW_SIMPLE,
                test_data={"input1": {"type": "File", "file_type": "fastqsanger", "value": "1.fastqsanger"}},
                history_id=history_id,
            )
            hda2 = self.dataset_populator.get_history_dataset_details(history_id, hid=2)
            assert hda2["validated_state"] == UNKNOWN

    @skip_without_tool("cat1")
    def test_validated_post_job_action_invalid(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input1: data
outputs:
  wf_output_1:
    outputSource: first_cat/out_file1
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input1
    post_job_actions:
      ValidateOutputsAction:
        action_type: ValidateOutputsAction
""",
                test_data={"input1": {"type": "File", "file_type": "fastqcssanger", "value": "1.fastqsanger"}},
                history_id=history_id,
            )
            hda2 = self.dataset_populator.get_history_dataset_details(history_id, hid=2)
            assert hda2["validated_state"] == "invalid"

    @skip_without_tool("dbkey_filter_input")
    def test_value_restriction_with_data_meta_filter(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  select_text:
     type: text
     restrictOnConnections: true
steps:
  select:
    tool_id: dbkey_filter_input
    in:
      index: select_text
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        options = run_workflow["steps"][0]["inputs"][0]["options"]
        assert len(options) >= 1

    @skip_without_tool("filter_param_value")
    def test_value_restriction_with_filter_param_value(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  select_text:
     type: text
     restrictOnConnections: true
steps:
  select:
    tool_id: filter_param_value
    tool_state:
      select1: "hg19_value"
    in:
      select3: select_text
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        options = run_workflow["steps"][0]["inputs"][0]["options"]
        assert len(options) == 1
        assert options[0] == ["hg19", "hg19_value", False]

    @skip_without_tool("select_from_duplicate_value_table")
    def test_value_restriction_collapses_duplicate_table_values(self):
        expected = [["Human old", "hg38", False], ["Mouse", "mm10", False]]
        with self.dataset_populator.test_history() as history_id:
            tool_state = self.dataset_populator.build_tool_state("select_from_duplicate_value_table", history_id)
            assert tool_state["inputs"][0]["options"] == expected
            workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  select_text:
     type: text
     restrictOnConnections: true
steps:
  select:
    tool_id: select_from_duplicate_value_table
    in:
      ref: select_text
""")
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        assert run_workflow["steps"][0]["inputs"][0]["options"] == expected

    def test_value_restriction_with_select_and_text_param(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  select_text:
     type: text
     restrictOnConnections: true
steps:
  select:
    tool_id: multi_select
    in:
      select_ex: select_text
  tool_with_text_input:
    tool_id: param_text_option
    in:
      text_param: select_text
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        options = run_workflow["steps"][0]["inputs"][0]["options"]
        assert len(options) == 5
        assert options[0] == ["Ex1", "--ex1", False]

    def test_required_restricted_text_without_default_has_no_preselected_value(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  select_text:
     type: text
     restrictOnConnections: true
  strandedness:
     type: text
     restrictions: ["stranded - forward", "stranded - reverse", "unstranded"]
steps:
  select:
    tool_id: multi_select
    in:
      select_ex: select_text
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        for step in run_workflow["steps"][:2]:
            run_input = step["inputs"][0]
            assert run_input["type"] == "select"
            assert run_input["optional"] is False
            assert run_input["options"]
            assert not any(selected for _, _, selected in run_input["options"])
            assert run_input["value"] is None
            assert run_input["default_to_first_option"] is False

    def test_value_restriction_selects_multiple_text_list_default(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  select_text:
     type: [string]
     restrictOnConnections: true
     default: [ex2, --ex3]
steps:
  select:
    tool_id: multi_select
    in:
      select_ex: select_text
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        options = run_workflow["steps"][0]["inputs"][0]["options"]
        assert [value for _, value, selected in options if selected] == ["ex2", "--ex3"]

    @skip_without_tool("multi_select_numeric")
    def test_value_restriction_rejects_multiple_numeric_text_list_default(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  values:
     type: [string]
     restrictOnConnections: true
     default: [1, 2]
steps:
  select:
    tool_id: multi_select_numeric
    in:
      select_numeric: values
""")
        with self.dataset_populator.test_history() as history_id:
            response = self._get(f"workflows/{workflow_id}/download", data={"style": "run", "history_id": history_id})
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Workflow step 'values' cannot be run")
        assert_error_message_contains(response, "the attribute 'value' must be text")

    def test_numeric_multiple_text_default_rejected_on_invocation_and_preview(self, history_id):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  values:
    type: [string]
    default: [1, 2]
steps: {}
""")
        for inputs in ({}, {"values": ["a"]}):
            response = self._post(
                f"workflows/{workflow_id}/invocations",
                data={"history_id": history_id, "inputs_by": "name", "inputs": inputs},
                json=True,
            )
            self._assert_status_code_is(response, 400)
            assert_error_message_contains(response, "Workflow step 'values' cannot be run")
            assert_error_message_contains(response, "the attribute 'value' must be text")
        response = self._get(f"workflows/{workflow_id}/download", data={"style": "preview"})
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Workflow step 'values' cannot be run")

    def test_value_restriction_with_select_from_subworkflow_input(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  Outer input parameter:
    optional: false
    restrictOnConnections: true
    type: string
steps:
- in:
    inner input parameter:
      source: Outer input parameter
  run:
    class: GalaxyWorkflow
    label: Restriction from subworkflow param
    inputs:
      inner input parameter:
        optional: false
        restrictOnConnections: true
        type: string
    steps:
    - tool_id: multi_select
      in:
        select_ex:
          source: inner input parameter
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        options = run_workflow["steps"][0]["inputs"][0]["options"]
        assert len(options) == 5
        assert options[0] == ["Ex1", "--ex1", False]

    def test_value_restriction_with_select_from_multiple_subworkflow_inputs(self):
        # Regression test for https://github.com/galaxyproject/galaxy/issues/21602
        # When a workflow input with restrictOnConnections connects to multiple subworkflows,
        # the options should be the intersection of all connected subworkflow options.
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  Outer input parameter:
    optional: false
    restrictOnConnections: true
    type: string
steps:
- in:
    inner input parameter:
      source: Outer input parameter
  run:
    class: GalaxyWorkflow
    label: First subworkflow
    inputs:
      inner input parameter:
        optional: false
        restrictOnConnections: true
        type: string
    steps:
    - tool_id: multi_select
      in:
        select_ex:
          source: inner input parameter
- in:
    inner input parameter:
      source: Outer input parameter
  run:
    class: GalaxyWorkflow
    label: Second subworkflow
    inputs:
      inner input parameter:
        optional: false
        restrictOnConnections: true
        type: string
    steps:
    - tool_id: multi_select
      in:
        select_ex:
          source: inner input parameter
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        options = run_workflow["steps"][0]["inputs"][0]["options"]
        # Both subworkflows use multi_select with same options, so intersection should have all 5 options
        assert len(options) == 5
        # Options are sorted by label when there are multiple connections
        option_values = {opt[1] for opt in options}
        assert option_values == {"--ex1", "ex2", "--ex3", "--ex4", "ex5"}

    def test_run_form_input_steps_list_items_of_requested_history(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  data_input:
    type: data
    format: txt
  collection_input:
    type: collection
    collection_type: list
""")
        with self.dataset_populator.test_history() as history_id:
            hda = self.dataset_populator.new_dataset(history_id, wait=True)
            hdca = self.dataset_collection_populator.create_list_in_history(history_id, wait=True).json()[
                "output_collections"
            ][0]
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        data_options = run_workflow["steps"][0]["inputs"][0]["options"]
        collection_options = run_workflow["steps"][1]["inputs"][0]["options"]
        assert hda["id"] in {option["id"] for option in data_options["hda"]}
        assert hdca["id"] in {option["id"] for option in collection_options["hdca"]}

    def test_numeric_input_bounds_reach_run_form(self):
        workflow_id = self._upload_bounded_integer_workflow(1, 5)
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        count_input = run_workflow["steps"][0]["inputs"][0]
        assert (count_input["min"], count_input["max"]) == (1, 5)

    def test_numeric_input_inverted_bounds_rejected_on_run_form(self):
        workflow_id = self._upload_bounded_integer_workflow(5, 1)
        with self.dataset_populator.test_history() as history_id:
            response = self.workflow_populator.download_workflow_raw(workflow_id, style="run", history_id=history_id)
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Workflow input 'count' has a minimum (5) greater than its maximum (1)")

    def test_numeric_input_inverted_bounds_flagged_in_editor_and_export(self):
        workflow_id = self._upload_bounded_integer_workflow(5, 1)
        message = "Workflow input 'count' has a minimum (5) greater than its maximum (1)."
        editor_steps = self._download_workflow(workflow_id, style="editor")["steps"]
        assert editor_steps["0"]["errors"] == message
        export_steps = self._download_workflow(workflow_id)["steps"]
        assert export_steps["0"]["errors"] == message

    def test_numeric_input_invalid_default_flagged_on_import_edit_and_run(self):
        response = self._post(
            "workflows",
            files={"archive_file": io.StringIO(self._bounded_integer_workflow_yaml(1, 5, default=9))},
        )
        self._assert_status_code_is(response, 200)
        import_response = response.json()
        message = "Workflow input 'count' has an invalid default value (9): Value ('9') must fulfill (1 <= value <= 5)."
        assert import_response["status"] == "error"
        assert import_response["message"].endswith(message)
        workflow_id = import_response["id"]
        editor_steps = self._download_workflow(workflow_id, style="editor")["steps"]
        assert editor_steps["0"]["errors"] == message
        export_steps = self._download_workflow(workflow_id)["steps"]
        assert export_steps["0"]["errors"] == message
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        count_input = run_workflow["steps"][0]["inputs"][0]
        assert count_input["value"] == "9"
        assert count_input["min"] == 1 and count_input["max"] == 5
        assert "warning" not in count_input

    def test_integer_input_fractional_default_kept_and_flagged(self):
        response = self._post(
            "workflows",
            files={"archive_file": io.StringIO(self._bounded_integer_workflow_yaml(1, 5, default=2.7))},
        )
        self._assert_status_code_is(response, 200)
        workflow_id = response.json()["id"]
        message = "Workflow input 'count' has an invalid default value (2.7): an integer is required."
        export_step = self._download_workflow(workflow_id)["steps"]["0"]
        assert json.loads(export_step["tool_state"])["default"] == 2.7
        assert export_step["errors"] == message
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        assert run_workflow["steps"][0]["inputs"][0]["warning"] == message

    def _bounded_integer_workflow_yaml(self, minimum: int, maximum: int, default: float | None = None) -> str:
        default_line = f"    default: {default}\n" if default is not None else ""
        return f"""
class: GalaxyWorkflow
inputs:
  count:
    type: int
    min: {minimum}
    max: {maximum}
{default_line}steps: []
"""

    def _upload_bounded_integer_workflow(self, minimum: int, maximum: int) -> str:
        return self.workflow_populator.upload_yaml_workflow(self._bounded_integer_workflow_yaml(minimum, maximum))

    def test_value_restriction_static_default_selected(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  single_text:
    type: text
    restrictions: [a, b, c]
    default: b
  multiple_text:
    type: [text]
    restrictions: [a, b, c]
    default: [b, c]
  labeled_text:
    type: text
    restrictions:
      - {value: a, label: A}
      - {value: b, label: B}
    default: b
  empty_text:
    type: text
    restrictions:
      - {value: a, label: A}
      - {value: "", label: Empty}
    default: ""
steps: {}
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        single_input, multiple_input, labeled_input, empty_input = (step["inputs"][0] for step in run_workflow["steps"])
        assert single_input["value"] == "b"
        assert single_input["options"] == [["a", "a", False], ["b", "b", True], ["c", "c", False]]
        assert multiple_input["value"] == ["b", "c"]
        assert multiple_input["options"] == [["a", "a", False], ["b", "b", True], ["c", "c", True]]
        assert labeled_input["value"] == "b"
        assert labeled_input["options"] == [["A", "a", False], ["B", "b", True]]
        assert empty_input["value"] == ""
        assert empty_input["options"] == [["A", "a", False], ["Empty", "", True]]

    @skip_without_tool("collection_creates_pair_format")
    def test_value_restriction_connected_empty_default_selected(self):
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  input1: data
  out_format:
    type: text
    restrictOnConnections: true
    default: ""
steps:
  split:
    tool_id: collection_creates_pair_format
    in:
      input1: input1
      out_format: out_format
""")
        with self.dataset_populator.test_history() as history_id:
            run_workflow = self._download_workflow(workflow_id, style="run", history_id=history_id)
        runtime_input = run_workflow["steps"][1]["inputs"][0]
        assert runtime_input["value"] == ""
        assert runtime_input["options"] == [["do not change", "", True], ["interval", "interval", False]]

    @skip_without_tool("random_lines1")
    def test_run_replace_params_by_tool(self):
        workflow_request, history_id, workflow_id = self._setup_random_x2_workflow("test_for_replace_tool_params")
        workflow_request["parameters"] = dumps(dict(random_lines1=dict(num_lines=5)))
        self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)
        # Would be 8 and 6 without modification
        self.__assert_lines_hid_line_count_is(history_id, 2, 5)
        self.__assert_lines_hid_line_count_is(history_id, 3, 5)

    @skip_without_tool("random_lines1")
    def test_run_replace_params_by_tool_rejects_scalar_values(self):
        workflow_request, history_id, workflow_id = self._setup_random_x2_workflow("test_for_reject_scalar_params")
        workflow_request["parameters"] = dumps(dict(random_lines1=5))
        response = self.workflow_populator.invoke_workflow_raw(workflow_id, workflow_request)
        self._assert_status_code_is(response, 400)
        assert_error_message_contains(response, "Input should be a valid dictionary")

    @skip_without_tool("random_lines1")
    def test_run_replace_params_by_uuid(self):
        workflow_request, history_id, workflow_id = self._setup_random_x2_workflow("test_for_replace_")
        workflow_request["parameters"] = dumps(
            {
                "58dffcc9-bcb7-4117-a0e1-61513524b3b1": dict(num_lines=4),
                "58dffcc9-bcb7-4117-a0e1-61513524b3b2": dict(num_lines=3),
            }
        )
        self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)
        # Would be 8 and 6 without modification
        self.__assert_lines_hid_line_count_is(history_id, 2, 4)
        self.__assert_lines_hid_line_count_is(history_id, 3, 3)

    @pytest.mark.parametrize("scheduler", [None, "", "default", "not_a_scheduler"])
    def test_run_with_scheduler(self, history_id, scheduler):
        workflow_id = self._upload_yaml_workflow(WORKFLOW_OPTIONAL_TRUE_INPUT_DATA)
        workflow_request = {"history_id": history_id}
        if scheduler is not None:
            workflow_request["scheduler"] = scheduler
        response = self._post(f"workflows/{workflow_id}/invocations", data=workflow_request, json=True)
        if scheduler == "not_a_scheduler":
            self._assert_status_code_is(response, 400)
            assert_error_message_contains(response, "Unknown workflow scheduler 'not_a_scheduler'")
        else:
            self._assert_status_code_is(response, 200)

    @skip_without_tool("cat1")
    @skip_without_tool("addValue")
    def test_run_batch(self):
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_batch")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        with self.dataset_populator.test_history() as history_id:
            hda1 = self.dataset_populator.new_dataset(history_id, content="1 2 3", wait=True)
            hda2 = self.dataset_populator.new_dataset(history_id, content="4 5 6", wait=True)
            hda3 = self.dataset_populator.new_dataset(history_id, content="7 8 9", wait=True)
            hda4 = self.dataset_populator.new_dataset(history_id, content="10 11 12", wait=True)
            parameters = {
                "0": {
                    "input": {
                        "batch": True,
                        "values": [
                            {"id": hda1.get("id"), "hid": hda1.get("hid"), "src": "hda"},
                            {"id": hda2.get("id"), "hid": hda2.get("hid"), "src": "hda"},
                            {"id": hda3.get("id"), "hid": hda2.get("hid"), "src": "hda"},
                            {"id": hda4.get("id"), "hid": hda2.get("hid"), "src": "hda"},
                        ],
                    }
                },
                "1": {
                    "input": {"batch": False, "values": [{"id": hda1.get("id"), "hid": hda1.get("hid"), "src": "hda"}]},
                    "exp": "2",
                },
            }
            workflow_request = {
                "history_id": history_id,
                "batch": True,
                "parameters_normalized": True,
                "parameters": dumps(parameters),
            }
            invocation_response = self._post(f"workflows/{workflow_id}/usage", data=workflow_request, json=True)
            self._assert_status_code_is(invocation_response, 200)
            time.sleep(5)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            r1 = "1 2 3\t1\n1 2 3\t2\n"
            r2 = "4 5 6\t1\n1 2 3\t2\n"
            r3 = "7 8 9\t1\n1 2 3\t2\n"
            r4 = "10 11 12\t1\n1 2 3\t2\n"
            t1 = self.dataset_populator.get_history_dataset_content(history_id, hid=7)
            t2 = self.dataset_populator.get_history_dataset_content(history_id, hid=10)
            t3 = self.dataset_populator.get_history_dataset_content(history_id, hid=13)
            t4 = self.dataset_populator.get_history_dataset_content(history_id, hid=16)
            assert r1 == t1
            assert r2 == t2
            assert r3 == t3
            assert r4 == t4

    @skip_without_tool("cat1")
    @skip_without_tool("addValue")
    def test_run_batch_inputs(self):
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_batch")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        with self.dataset_populator.test_history() as history_id:
            hda1 = self.dataset_populator.new_dataset(history_id, content="1 2 3")
            hda2 = self.dataset_populator.new_dataset(history_id, content="4 5 6")
            hda3 = self.dataset_populator.new_dataset(history_id, content="7 8 9")
            hda4 = self.dataset_populator.new_dataset(history_id, content="10 11 12")
            inputs = {
                "coolinput": {
                    "batch": True,
                    "values": [
                        {"id": hda1.get("id"), "src": "hda"},
                        {"id": hda2.get("id"), "src": "hda"},
                        {"id": hda3.get("id"), "src": "hda"},
                        {"id": hda4.get("id"), "src": "hda"},
                    ],
                }
            }
            parameters = {
                "1": {
                    "input": {"batch": False, "values": [{"id": hda1.get("id"), "src": "hda"}]},
                    "exp": "2",
                }
            }
            workflow_request = {
                "history_id": history_id,
                "batch": True,
                "inputs": dumps(inputs),
                "inputs_by": "name",
                "parameters_normalized": True,
                "parameters": dumps(parameters),
            }
            invocation_response = self._post(f"workflows/{workflow_id}/usage", data=workflow_request, json=True)
            self._assert_status_code_is(invocation_response, 200)
            time.sleep(5)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            r1 = "1 2 3\t1\n1 2 3\t2\n"
            r2 = "4 5 6\t1\n1 2 3\t2\n"
            r3 = "7 8 9\t1\n1 2 3\t2\n"
            r4 = "10 11 12\t1\n1 2 3\t2\n"
            t1 = self.dataset_populator.get_history_dataset_content(history_id, hid=7)
            t2 = self.dataset_populator.get_history_dataset_content(history_id, hid=10)
            t3 = self.dataset_populator.get_history_dataset_content(history_id, hid=13)
            t4 = self.dataset_populator.get_history_dataset_content(history_id, hid=16)
            assert r1 == t1
            assert r2 == t2
            assert r3 == t3
            assert r4 == t4

    @skip_without_tool("validation_default")
    def test_parameter_substitution_sanitization(self):
        substitions = dict(input1='" ; echo "moo')
        run_workflow_response, history_id = self._run_validation_workflow_with_substitions(substitions)

        self.dataset_populator.wait_for_history(history_id, assert_ok=True)
        assert "__dq__ X echo __dq__moo\n" == self.dataset_populator.get_history_dataset_content(history_id, hid=1)

    @skip_without_tool("validation_repeat")
    def test_parameter_substitution_validation_value_errors_0(self):
        with self.dataset_populator.test_history() as history_id:
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  validation:
    tool_id: validation_repeat
    state:
      r2:
        - text: "abd"
""")
            workflow_request = dict(
                history=f"hist_id={history_id}", parameters=dumps(dict(validation_repeat={"r2_0|text": ""}))
            )
            url = f"workflows/{workflow_id}/invocations"
            invocation_response = self._post(url, data=workflow_request, json=True)
            # Take a valid stat and make it invalid, assert workflow won't run.
            self._assert_status_code_is(invocation_response, 400)

    @skip_without_tool("collection_paired_test")
    def test_run_map_over_with_step_parameter_dict(self):
        # Tests what the legacy run form submits
        with self.dataset_populator.test_history() as history_id:
            hdca = self.dataset_collection_populator.create_list_of_pairs_in_history(history_id).json()["outputs"][0]
            workflow_id = self._upload_yaml_workflow("""
class: GalaxyWorkflow
steps:
  "0":
    tool_id: collection_paired_conditional_structured_like
    state:
      cond:
        input1:
          __class__: RuntimeValue
""")
            workflow_request = {
                "history": f"hist_id={history_id}",
                "parameters": dumps({"0": {"cond|input1": {"values": [{"id": hdca["id"], "src": "hdca"}]}}}),
                "parameters_normalized": True,
            }
            url = f"workflows/{workflow_id}/invocations"
            invocation_response = self._post(url, data=workflow_request, json=True)
            invocation_response.raise_for_status()
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=history_id, workflow_id=workflow_id, invocation_id=invocation_response.json()["id"]
            )

    @skip_without_tool("validation_default")
    def test_parameter_substitution_validation_value_errors_1(self):
        substitions = dict(select_param='" ; echo "moo')
        run_workflow_response, history_id = self._run_validation_workflow_with_substitions(substitions)

        self._assert_status_code_is(run_workflow_response, 400)

    @skip_without_tool("validation_repeat")
    def test_workflow_import_state_validation_1(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_jobs(
                """
class: GalaxyWorkflow
steps:
  validation:
    tool_id: validation_repeat
    state:
      r2:
      - text: ""
""",
                history_id=history_id,
                wait=False,
                expected_response=400,
                assert_ok=False,
            )

    def _run_validation_workflow_with_substitions(self, substitions):
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_validation_1")
        uploaded_workflow_id = self.workflow_populator.create_workflow(workflow)
        history_id = self.dataset_populator.new_history()
        workflow_request = dict(
            history=f"hist_id={history_id}",
            workflow_id=uploaded_workflow_id,
            parameters=dumps(dict(validation_default=substitions)),
        )
        run_workflow_response = self.workflow_populator.invoke_workflow_raw(uploaded_workflow_id, workflow_request)
        return run_workflow_response, history_id

    def test_subworkflow_import_order_maintained(self, history_id):
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  outer_input_1:
    type: int
    default: 1
    optional: true
    position:
      left: 0
      top: 0
  outer_input_2:
    type: int
    default: 2
    optional: true
    position:
      left: 100
      top: 0
steps:
  nested_workflow:
    in:
      inner_input_1: outer_input_1
      inner_input_2: outer_input_2
    run:
      class: GalaxyWorkflow
      inputs:
        inner_input_1:
          type: int
          position:
            left: 100
            top: 0
        inner_input_2:
          type: int
          position:
            left: 0
            top: 0
      steps: []
      outputs:
        - label: nested_out_1
          outputSource: inner_input_1/output
        - label: nested_out_2
          outputSource: inner_input_2/output
outputs:
  - label: out_1
    outputSource: nested_workflow/nested_out_1
  - label: out_2
    outputSource: nested_workflow/nested_out_2
""",
            history_id=history_id,
            assert_ok=False,
            wait=False,
        )
        self.workflow_populator.wait_for_invocation(summary.workflow_id, summary.invocation_id)
        self.workflow_populator.wait_for_history_workflows(
            summary.history_id, assert_ok=False, expected_invocation_count=2
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        output_values = invocation["output_values"]
        assert output_values["out_1"] == 1
        assert output_values["out_2"] == 2

    @skip_without_tool("random_lines1")
    def test_run_replace_params_by_steps(self):
        workflow_request, history_id, workflow_id, steps = self._setup_random_x2_workflow_steps(
            "test_for_replace_step_params"
        )
        params = dumps({str(steps[1]["id"]): dict(num_lines=5)})
        workflow_request["parameters"] = params
        self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)
        # Would be 8 and 6 without modification
        self.__assert_lines_hid_line_count_is(history_id, 2, 8)
        self.__assert_lines_hid_line_count_is(history_id, 3, 5)

    @skip_without_tool("random_lines1")
    def test_run_replace_params_nested(self):
        workflow_request, history_id, workflow_id, steps = self._setup_random_x2_workflow_steps(
            "test_for_replace_step_params_nested"
        )
        seed_source = dict(
            seed_source_selector="set_seed",
            seed="moo",
        )
        params = dumps(
            {
                str(steps[0]["id"]): dict(num_lines=1, seed_source=seed_source),
                str(steps[1]["id"]): dict(num_lines=1, seed_source=seed_source),
            }
        )
        workflow_request["parameters"] = params
        self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)
        assert "2\n" == self.dataset_populator.get_history_dataset_content(history_id)

    @skip_without_tool("random_lines1")
    def test_run_replace_params_nested_normalized(self):
        workflow_request, history_id, workflow_id, steps = self._setup_random_x2_workflow_steps(
            "test_for_replace_step_normalized_params_nested"
        )
        parameters = {
            "num_lines": 1,
            "seed_source|seed_source_selector": "set_seed",
            "seed_source|seed": "moo",
        }
        params = dumps({str(steps[0]["id"]): parameters, str(steps[1]["id"]): parameters})
        workflow_request["parameters"] = params
        workflow_request["parameters_normalized"] = False
        self.workflow_populator.invoke_workflow_and_wait(workflow_id, request=workflow_request)
        assert "2\n" == self.dataset_populator.get_history_dataset_content(history_id)

    @skip_without_tool("random_lines1")
    def test_run_replace_params_over_default(self):
        with self.dataset_populator.test_history() as history_id:
            wf_run = self._run_workflow(
                WORKFLOW_ONE_STEP_DEFAULT,
                test_data="""
step_parameters:
  '1':
    num_lines: 4
input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=True,
                assert_ok=True,
                round_trip_format_conversion=True,
            )
            result = self.dataset_populator.get_history_dataset_content(history_id)
            assert result.count("\n") == 4

            request = self.workflow_populator.invocation_to_request(wf_run.invocation_id)
            assert request["parameters"]["1"]["num_lines"] == 4

            self.workflow_populator.rerun(wf_run)
            result = self.dataset_populator.get_history_dataset_content(history_id)
            assert result.count("\n") == 4

    @skip_without_tool("multi_data_optional")
    def test_invalid_collection_input_rejected(self):
        valid_collection_type = """
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: "list"
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input
"""
        r = self._post("workflows", files={"archive_file": io.StringIO(valid_collection_type)})
        assert r.status_code == 200
        invalid_collection_type = """
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: "listx"
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input
"""
        r = self._post("workflows", files={"archive_file": io.StringIO(invalid_collection_type)})
        assert r.status_code == 400
        assert "Invalid collection type:" in r.json()["err_msg"]

    @skip_without_tool("__SAMPLE_SHEET_TO_TABULAR__")
    def test_run_workflow_with_sample_sheet_still_being_fetched(self, history_id, test_http_server):
        if test_http_server.is_remote:
            pytest.skip("needs the local test HTTP server to hold the fetch open")
        wf = """class: GalaxyWorkflow
inputs:
  sample_sheet_input:
    type: collection
    collection_type: sample_sheet
steps:
  sample_sheet_to_tabular:
    tool_id: __SAMPLE_SHEET_TO_TABULAR__
    in:
      input: sample_sheet_input
"""
        workflow_id = self.workflow_populator.upload_yaml_workflow(wf)
        elements = [
            {
                "src": "url",
                "url": test_http_server.get_url(
                    remote_url=f"https://example.org/{identifier}.txt",
                    body=f"{identifier} content\n",
                    sleep_ms=10000,
                ),
                "name": identifier,
                "ext": "txt",
            }
            for identifier in ("sample1", "sample2")
        ]
        payload = {
            "history_id": history_id,
            "targets": [
                {
                    "destination": {"type": "hdca"},
                    "collection_type": "sample_sheet",
                    "name": "fetched sample sheet",
                    "column_definitions": [{"type": "int", "name": "replicate", "optional": False}],
                    "rows": {"sample1": [1], "sample2": [2]},
                    "elements": elements,
                }
            ],
        }
        fetch_response = self.dataset_populator.fetch(payload, wait=False)
        self._assert_status_code_is(fetch_response, 200)
        hdca_id = fetch_response.json()["output_collections"][0]["id"]
        hdca = self.dataset_populator.get_history_collection_details(history_id, content_id=hdca_id)
        assert hdca["populated_state"] == "new"

        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id,
            history_id=history_id,
            inputs={"sample_sheet_input": {"src": "hdca", "id": hdca_id}},
            inputs_by="name",
        )
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
        invocation = self.workflow_populator.get_invocation(invocation_id, step_details=True)
        tabular_output = invocation["steps"][1]["outputs"]["output"]
        content = self.dataset_populator.get_history_dataset_content(history_id, dataset_id=tabular_output["id"])
        assert content == "sample1\t1\nsample2\t2\n"

    @skip_without_tool("multi_data_optional")
    def test_invalid_sample_sheet_definitions_rejected(self):
        valid_collection_type = """
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: sample_sheet
    column_definitions:
    - type: string
      name: condition
      default_value: treatment
      optional: false
      restrictions: ["treatment", "control"]
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input
"""
        r = self._post("workflows", files={"archive_file": io.StringIO(valid_collection_type)})
        assert r.status_code == 200

        invalid_collection_type = """
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: sample_sheet
    column_definitions:
    - type: stringx
      name: condition
      default_value: treatment
      optional: false
      restrictions: ["treatment", "control"]
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input
"""
        r = self._post("workflows", files={"archive_file": io.StringIO(invalid_collection_type)})
        assert r.status_code == 400

        invalid_collection_type = """
class: GalaxyWorkflow
inputs:
  input:
    type: collection
    collection_type: sample_sheet
    column_definitions:
    - type: string
      name: condition
      default_value: treatment
      optional: false
      restrictions: ["treatment", "control"]
      extra_key: not_allowed
steps:
  multi_data_optional:
    tool_id: multi_data_optional
    in:
      input1: input
"""
        r = self._post("workflows", files={"archive_file": io.StringIO(invalid_collection_type)})
        assert r.status_code == 400

    @skip_without_tool("random_lines1")
    def test_run_replace_params_over_default_delayed(self):
        with self.dataset_populator.test_history() as history_id:
            run_summary = self._run_workflow(
                """
class: GalaxyWorkflow
inputs:
  input: data
steps:
  first_cat:
    tool_id: cat1
    in:
      input1: input
  the_pause:
    type: pause
    in:
      input: first_cat/out_file1
  randomlines:
    tool_id: random_lines1
    in:
      input: the_pause
      num_lines:
        default: 6
""",
                test_data="""
step_parameters:
  '3':
    num_lines: 4
input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
                wait=False,
            )
            wait_on(lambda: len(self._history_jobs(history_id)) >= 2 or None, "history jobs")
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

            workflow_id = run_summary.workflow_id
            invocation_id = run_summary.invocation_id

            self.__review_paused_steps(workflow_id, invocation_id, order_index=2, action=True)
            self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)

            result = self.dataset_populator.get_history_dataset_content(history_id)
            assert result.count("\n") == 4

    def test_pja_import_export(self):
        workflow = self.workflow_populator.load_workflow(name="test_for_pja_import", add_pja=True)
        uploaded_workflow_id = self.workflow_populator.create_workflow(workflow)
        downloaded_workflow = self._download_workflow(uploaded_workflow_id)
        self._assert_has_keys(downloaded_workflow["steps"], "0", "1", "2")
        pjas = list(downloaded_workflow["steps"]["2"]["post_job_actions"].values())
        assert len(pjas) == 1, len(pjas)
        pja = pjas[0]
        self._assert_has_keys(pja, "action_type", "output_name", "action_arguments")

    def test_invocation_filtering(self):
        with self._different_user_history(email=f"{uuid4()}@test.com") as history_id:
            # new user, start with no invocations
            assert not self._assert_invocation_for_url_is("invocations")
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input:
    type: data
    optional: true
steps: []
""",
                history_id=history_id,
                wait=False,
            )
            first_invocation = self._assert_invocation_for_url_is("invocations")
            new_history_id = self.dataset_populator.new_history()
            # new history has no invocations
            assert not self._assert_invocation_for_url_is(f"invocations?history_id={new_history_id}")
            self._run_jobs(
                """
class: GalaxyWorkflow
inputs:
  input:
    type: data
    optional: true
steps: []
""",
                history_id=new_history_id,
                wait=False,
            )
            # new history has one invocation now
            new_invocation = self._assert_invocation_for_url_is(f"invocations?history_id={new_history_id}")
            # filter invocation by workflow instance id
            self._assert_invocation_for_url_is(
                f"invocations?workflow_id={first_invocation['workflow_id']}&instance=true", first_invocation
            )
            # limit to 1, newest invocation first by default
            self._assert_invocation_for_url_is("invocations?limit=1", target_invocation=new_invocation)
            # limit to 1, descending sort on date
            self._assert_invocation_for_url_is(
                "invocations?limit=1&sort_by=create_time&sort_desc=true", target_invocation=new_invocation
            )
            # limit to 1, ascending sort on date
            self._assert_invocation_for_url_is(
                "invocations?limit=1&sort_by=create_time&sort_desc=false", target_invocation=first_invocation
            )
            # limit to 1, ascending sort on date, offset 1
            self._assert_invocation_for_url_is(
                "invocations?limit=1&sort_by=create_time&sort_desc=false&offset=1", target_invocation=new_invocation
            )

    def test_invocation_filtering_by_several_workflows_and_histories(self):
        workflow = """
class: GalaxyWorkflow
inputs:
  input:
    type: data
    optional: true
steps: []
"""
        with self._different_user_history(email=f"{uuid4()}@test.com") as first_history_id:
            second_history_id = self.dataset_populator.new_history()
            third_history_id = self.dataset_populator.new_history()
            first = self._run_workflow(workflow, history_id=first_history_id, wait=False)
            second = self._run_workflow(workflow, history_id=second_history_id, wait=False)
            third = self._run_workflow(workflow, history_id=third_history_id, wait=False)

            def invocation_ids(search):
                response = self._get("invocations", data={"search": search})
                self._assert_status_code_is(response, 200)
                return {invocation["id"] for invocation in response.json()}

            first_or_second_workflow = f"workflow_id:{first.workflow_id} workflow_id:{second.workflow_id}"
            assert invocation_ids(first_or_second_workflow) == {first.invocation_id, second.invocation_id}
            assert invocation_ids(f"workflow_id:{third.workflow_id}") == {third.invocation_id}
            assert invocation_ids(f"history_id:{second_history_id} history_id:{third_history_id}") == {
                second.invocation_id,
                third.invocation_id,
            }
            assert invocation_ids(f"{first_or_second_workflow} history_id:{second_history_id}") == {
                second.invocation_id
            }

    def test_invocation_search_only_returns_own_invocations_for_ids(self):
        workflow = """
class: GalaxyWorkflow
inputs:
  input:
    type: data
    optional: true
steps: []
"""
        unknown_id = self._get("configuration/encode/999999999", admin=True).json()["encoded_id"]
        with self._different_user_history(email=f"{uuid4()}@test.com") as private_history_id:
            private = self._run_workflow(workflow, history_id=private_history_id, wait=False)
        with self._different_user_history(email=f"{uuid4()}@test.com") as history_id:
            first = self._run_workflow(workflow, history_id=history_id, wait=False)
            second = self._run_workflow(workflow, history_id=history_id, wait=False)
            first_workflow_id = first.workflow_id

            def invocation_ids(search):
                response = self._get("invocations", data={"search": search})
                self._assert_status_code_is(response, 200)
                return {invocation["id"] for invocation in response.json()}

            assert invocation_ids(f"workflow_id:{first_workflow_id} workflow_id:{first_workflow_id}") == {
                first.invocation_id
            }
            assert invocation_ids(f"workflow_id:{first_workflow_id} workflow_id:{unknown_id}") == {first.invocation_id}
            assert invocation_ids(f"history_id:{history_id} history_id:{unknown_id}") == {
                first.invocation_id,
                second.invocation_id,
            }
            assert invocation_ids(f"workflow_id:{private.workflow_id}") == set()
            assert invocation_ids(f"history_id:{private_history_id}") == set()

            only_unknown_ids_are_used = " ".join(
                [f"workflow_id:{unknown_id}"] * 10 + [f"workflow_id:{first_workflow_id}"]
            )
            assert invocation_ids(only_unknown_ids_are_used) == set()

            response = self._get("invocations", data={"search": "workflow_id:not-an-id"})
            self._assert_status_code_is(response, 400)

            response = self._get(
                "invocations",
                data={"search": f"workflow_id:{first_workflow_id} workflow_id:{second.workflow_id}", "limit": 1},
            )
            self._assert_status_code_is(response, 200)
            assert len(response.json()) == 1
            assert response.headers["total_matches"] == "2"

    def test_invocation_filtering_by_name_search(self):
        def workflow(name):
            return f"""
class: GalaxyWorkflow
name: {name}
inputs:
  input:
    type: data
    optional: true
steps: []
"""

        tag = uuid4().hex
        rna_name = f"RNA-seq {tag}"
        with self._different_user_history(email=f"{uuid4()}@test.com"):
            batch_history_id = self.dataset_populator.new_history(name=f"batch {tag}")
            other_history_id = self.dataset_populator.new_history(name=f"other {tag}")
            rna = self._run_workflow(workflow(rna_name), history_id=batch_history_id, wait=False)
            copy = self._run_workflow(workflow(f"{rna_name} copy"), history_id=other_history_id, wait=False)
            variant = self._run_workflow(workflow(f"Variant {tag}"), history_id=batch_history_id, wait=False)

            def invocation_ids(search, **query):
                response = self._get("invocations", data={"search": search, **query})
                self._assert_status_code_is(response, 200)
                matches = {invocation["id"] for invocation in response.json()}
                assert response.headers["total_matches"] == str(len(matches))
                return matches

            assert invocation_ids("workflow:rna-seq") == {rna.invocation_id, copy.invocation_id}
            assert invocation_ids("workflow:rna-seq workflow:copy") == {copy.invocation_id}
            assert invocation_ids(f"workflow:'{rna_name}'") == {rna.invocation_id}
            assert invocation_ids("variant") == {variant.invocation_id}
            assert invocation_ids(f"history:'batch {tag}'") == {rna.invocation_id, variant.invocation_id}
            assert invocation_ids("workflow:rna-seq history:batch") == {rna.invocation_id}
            assert invocation_ids("workflow:rna-seq", workflow_id=variant.workflow_id) == set()
            assert invocation_ids("workflow:rna-seq", history_id=other_history_id) == {copy.invocation_id}
            assert invocation_ids(f"workflow:rna-seq workflow_id:{variant.workflow_id}") == set()
            assert invocation_ids(f"workflow:rna-seq history_id:{other_history_id}") == {copy.invocation_id}
            assert invocation_ids("workflow:no-such-workflow") == set()

            self._delete(f"workflows/{copy.workflow_id}").raise_for_status()
            self.dataset_populator.purge_history(other_history_id)
            assert invocation_ids("workflow:copy") == {copy.invocation_id}
            assert invocation_ids(f"history:'other {tag}'") == {copy.invocation_id}

        response = self._get("invocations", data={"search": f"workflow:'{rna_name}'"})
        self._assert_status_code_is(response, 200)
        assert response.json() == []

    def test_invocation_filtering_by_create_time_range(self):
        with self._different_user_history(email=f"{uuid4()}@test.com"):
            history_id = self.dataset_populator.new_history()
            first = self._run_workflow(WORKFLOW_OPTIONAL_INPUT_NO_STEPS, history_id=history_id, wait=False)
            second = self._run_workflow(WORKFLOW_OPTIONAL_INPUT_NO_STEPS, history_id=history_id, wait=False)

            def created(invocation_id):
                response = self._get(f"invocations/{invocation_id}")
                self._assert_status_code_is(response, 200)
                return response.json()["create_time"]

            first_created, second_created = created(first.invocation_id), created(second.invocation_id)
            assert first_created < second_created
            # create times are UTC, so compare against the UTC day they were created on
            created_day = date.fromisoformat(first_created[:10])

            both = {first.invocation_id, second.invocation_id}
            assert self._listed_invocation_ids(date_range_min=first_created) == both
            assert self._listed_invocation_ids(date_range_min=second_created) == {second.invocation_id}
            assert self._listed_invocation_ids(date_range_max=first_created) == {first.invocation_id}
            assert self._listed_invocation_ids(date_range_min=first_created, date_range_max=first_created) == {
                first.invocation_id
            }
            # a date without a time compares as that day's midnight
            assert self._listed_invocation_ids(date_range_min=str(created_day)) == both
            assert self._listed_invocation_ids(date_range_min=str(created_day + timedelta(days=2))) == set()
            assert self._listed_invocation_ids(date_range_max=str(created_day)) == set()
            # the workflow's own invocations route takes the same range
            workflow_route = f"workflows/{second.workflow_id}/invocations"
            assert self._listed_invocation_ids(workflow_route, date_range_min=second_created) == {second.invocation_id}
            assert self._listed_invocation_ids(workflow_route, date_range_max=first_created) == set()

            response = self._get("invocations", data={"date_range_min": "not-a-date"})
            self._assert_status_code_is(response, 400)

    @skip_without_tool("cat1")
    def test_invocation_filtering_by_state(self):
        # cat1 waits on the unreviewed pause step, so the invocation stays ready until it's cancelled.
        # A trailing pause step does not hold the invocation: it is scheduled and completed at once.
        paused_workflow = """
class: GalaxyWorkflow
inputs:
  input: data
steps:
  the_pause:
    type: pause
    in:
      input: input
  cat:
    tool_id: cat1
    in:
      input1: the_pause
"""
        with self._different_user_history(email=f"{uuid4()}@test.com"):
            history_id = self.dataset_populator.new_history()
            scheduled = self._run_workflow(WORKFLOW_OPTIONAL_INPUT_NO_STEPS, history_id=history_id, wait=True)
            cancelled = self._run_workflow(
                paused_workflow, test_data={"input": "1 2 3"}, history_id=history_id, wait=False
            )
            self.workflow_populator.cancel_invocation(cancelled.invocation_id)
            assert self._wait_for_invocation_state(cancelled.workflow_id, cancelled.invocation_id, "cancelled")

            # the completion monitor may still move the scheduled invocation on, so match both of its states
            done_states = ["scheduled", "completed"]
            cancel_states = ["cancelled"]
            both = {scheduled.invocation_id, cancelled.invocation_id}
            assert self._listed_invocation_ids() == both
            assert self._listed_invocation_ids(state=done_states) == {scheduled.invocation_id}
            assert self._listed_invocation_ids(state=cancel_states) == {cancelled.invocation_id}
            assert self._listed_invocation_ids(state=done_states + cancel_states) == both
            assert self._listed_invocation_ids(state=["failed"]) == set()
            # the workflow's own invocations route takes the same filter
            workflow_route = f"workflows/{cancelled.workflow_id}/invocations"
            assert self._listed_invocation_ids(workflow_route, state=cancel_states) == {cancelled.invocation_id}

            response = self._get("invocations", data={"state": "not-a-state"})
            self._assert_status_code_is(response, 400)

    def test_invocation_filtering_by_histories_in_any_state(self):
        with self._different_user_history(email=f"{uuid4()}@test.com") as active_id:
            archived_id = self.dataset_populator.new_history()
            deleted_id = self.dataset_populator.new_history()
            purged_id = self.dataset_populator.new_history()
            history_ids = [active_id, archived_id, deleted_id, purged_id]
            invocation_ids = {
                self._run_workflow(WORKFLOW_OPTIONAL_INPUT_NO_STEPS, history_id=history_id, wait=False).invocation_id
                for history_id in history_ids
            }
            self.dataset_populator.archive_history(archived_id).raise_for_status()
            self.dataset_populator.delete_history(deleted_id)
            self.dataset_populator.purge_history(purged_id)

            search = " ".join(f"history_id:{history_id}" for history_id in history_ids)
            response = self._get("invocations", data={"search": search})
            self._assert_status_code_is(response, 200)
            assert {invocation["id"] for invocation in response.json()} == invocation_ids

    def _listed_invocation_ids(self, route="invocations", **query) -> set[str]:
        """The ids of the invocations an index route lists for the query, checking its `total_matches` header"""
        response = self._get(route, data=query)
        self._assert_status_code_is(response, 200)
        matches = {invocation["id"] for invocation in response.json()}
        assert response.headers["total_matches"] == str(len(matches))
        return matches

    def _assert_invocation_for_url_is(self, route, target_invocation=None):
        response = self._get(route)
        self._assert_status_code_is(response, 200)
        invocations = response.json()
        if target_invocation:
            assert len(invocations) == 1
            assert invocations[0]["id"] == target_invocation["id"]
        if invocations:
            assert len(invocations) == 1
            return invocations[0]

    @skip_without_tool("cat1")
    def test_only_own_invocations_indexed_and_accessible(self):
        workflow_id, usage = self._run_workflow_once_get_invocation("test_usage_accessiblity")
        with self._different_user():
            usage_details_response = self._get(f"workflows/{workflow_id}/usage/{usage['id']}")
            self._assert_status_code_is(usage_details_response, 403)
            index_response = self._get(f"workflows/{workflow_id}/invocations")
            self._assert_status_code_is(index_response, 200)
            assert len(index_response.json()) == 0

        invocation_ids = self._all_user_invocation_ids()
        assert usage["id"] in invocation_ids

        with self._different_user():
            invocation_ids = self._all_user_invocation_ids()
            assert usage["id"] not in invocation_ids

    @skip_without_tool("cat1")
    def test_invocation_usage(self):
        workflow_id, usage = self._run_workflow_once_get_invocation("test_usage")
        invocation_id = usage["id"]
        usage_details = self._invocation_details(workflow_id, invocation_id)
        # Assert some high-level things about the structure of data returned.
        self._assert_has_keys(usage_details, "inputs", "steps", "workflow_id", "history_id")

        # Check invocations for this workflow invocation by history and regardless of history.
        history_invocations_response = self._get("invocations", {"history_id": usage_details["history_id"]})
        self._assert_status_code_is(history_invocations_response, 200)
        assert len(history_invocations_response.json()) == 1
        assert history_invocations_response.json()[0]["id"] == invocation_id

        # Check history invocations for this workflow invocation.
        invocation_ids = self._all_user_invocation_ids()
        assert invocation_id in invocation_ids

        # Wait for the invocation to be fully scheduled, so we have details on all steps.
        self._wait_for_invocation_state(workflow_id, invocation_id, "scheduled")
        usage_details = self._invocation_details(workflow_id, invocation_id)

        invocation_steps = usage_details["steps"]
        invocation_input_step, invocation_tool_step = {}, {}
        for invocation_step in invocation_steps:
            self._assert_has_keys(invocation_step, "workflow_step_id", "order_index", "id")
            order_index = invocation_step["order_index"]
            assert order_index in [0, 1, 2], order_index
            if order_index == 0:
                invocation_input_step = invocation_step
            elif order_index == 2:
                invocation_tool_step = invocation_step

        # Tool steps have non-null job_ids (deprecated though they may be)
        assert invocation_input_step.get("job_id", None) is None
        job_id = invocation_tool_step.get("job_id", None)
        assert job_id is not None

        invocation_tool_step_id = invocation_tool_step["id"]
        invocation_tool_step_response = self._get(
            f"workflows/{workflow_id}/invocations/{invocation_id}/steps/{invocation_tool_step_id}"
        )
        self._assert_status_code_is(invocation_tool_step_response, 200)
        self._assert_has_keys(invocation_tool_step_response.json(), "id", "order_index", "job_id")

        assert invocation_tool_step_response.json()["job_id"] == job_id

    def test_invocation_with_collection_mapping(self):
        workflow_id, invocation_id = self._run_mapping_workflow()

        usage_details = self._invocation_details(workflow_id, invocation_id)
        # Assert some high-level things about the structure of data returned.
        self._assert_has_keys(usage_details, "inputs", "steps", "workflow_id")

        invocation_steps = usage_details["steps"]
        for step_index, invocation_step in enumerate(invocation_steps):
            self._assert_has_keys(invocation_step, "workflow_step_id", "order_index", "id")
            assert step_index == invocation_step["order_index"]
        invocation_input_step = invocation_steps[0]
        invocation_tool_step = invocation_steps[1]

        # Tool steps have non-null job_ids (deprecated though they may be)
        assert invocation_input_step.get("job_id") is None
        assert invocation_tool_step.get("job_id") is None
        assert invocation_tool_step["state"] == "scheduled"

        usage_details = self._invocation_details(workflow_id, invocation_id, legacy_job_state="true")
        # Assert some high-level things about the structure of data returned.
        self._assert_has_keys(usage_details, "inputs", "steps", "workflow_id")

        invocation_steps = usage_details["steps"]
        assert len(invocation_steps) == 3
        for invocation_step in invocation_steps:
            self._assert_has_keys(invocation_step, "workflow_step_id", "order_index", "id")

        assert invocation_steps[1]["state"] == "ok"

    def test_data_input_recovery_on_delayed_input(self):
        self.workflow_populator.run_workflow("""
class: GalaxyWorkflow
inputs: {}
outputs:
  the_output:
    outputSource: child/output
steps:
  running_output:
    tool_id: job_properties
    tool_state:
      failbool: false
      sleepsecs: 3
      thebool: false
  child:
    in:
      input_dataset:
        source: running_output/out_file1
    run:
      class: GalaxyWorkflow
      inputs:
        input_dataset: data
        run_step:
          default: false
          optional: true
          type: boolean
      outputs:
        output:
          outputSource: conditional_cat/out_file1
      steps:
        conditional_cat:
          tool_id: cat
          when: $(inputs.when)
          in:
            input1: input_dataset
            when:
              source: run_step""")

    def test_subworkflow_output_not_found_fails(self):
        # This test might start failing if we ever validate connections before attempting to schedule
        summary = self.workflow_populator.run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input: data
outputs:
  the_output:
    outputSource: child/output
steps:
  child:
    in:
      input_dataset:
        source: input
    run:
      class: GalaxyWorkflow
      inputs:
        input_dataset: data
      outputs:
        output:
          outputSource: cat/out_file_that_doesnt_exist
      steps:
        cat:
          tool_id: cat
          in:
            input1: input_dataset
test_data:
  input:
    value: 1.fasta
    type: File
            """,
            assert_ok=False,
        )
        invocation = self.workflow_populator.get_invocation(summary.invocation_id)
        assert invocation["state"] == "failed"
        assert invocation["messages"][0]["reason"] == "output_not_found"

    def _run_mapping_workflow(self):
        history_id = self.dataset_populator.new_history()
        summary = self._run_workflow(
            """
class: GalaxyWorkflow
inputs:
  input_c: collection
steps:
  cat1:
    tool_id: cat1
    in:
       input1: input_c
""",
            test_data="""
input_c:
  collection_type: list
  elements:
    - identifier: i1
      content: "0"
    - identifier: i2
      content: "1"
""",
            history_id=history_id,
            wait=True,
            assert_ok=True,
        )
        workflow_id = summary.workflow_id
        invocation_id = summary.invocation_id
        return workflow_id, invocation_id

    @skip_without_tool("cat1")
    def test_invocations_accessible_imported_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_usage", publish=True)
        with self._different_user():
            other_import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(other_import_response, 200)
            other_id = other_import_response.json()["id"]
            workflow_request, history_id, _ = self._setup_workflow_run(workflow_id=other_id)
            response = self._get(f"workflows/{other_id}/usage")
            self._assert_status_code_is(response, 200)
            assert len(response.json()) == 0
            run_workflow_response = self.workflow_populator.invoke_workflow_raw(
                workflow_id, workflow_request, assert_ok=True
            )
            run_workflow_dict = run_workflow_response.json()
            invocation_id = run_workflow_dict["id"]
            usage_details_response = self._get(f"workflows/{other_id}/usage/{invocation_id}")
            self._assert_status_code_is(usage_details_response, 200)

    @skip_without_tool("cat1")
    def test_invocations_accessible_published_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_usage", publish=True)
        with self._different_user():
            workflow_request, history_id, _ = self._setup_workflow_run(workflow_id=workflow_id)
            response = self._get(f"workflows/{workflow_id}/usage")
            self._assert_status_code_is(response, 200)
            assert len(response.json()) == 0
            run_workflow_response = self.workflow_populator.invoke_workflow_raw(
                workflow_id, workflow_request, assert_ok=True
            )
            run_workflow_dict = run_workflow_response.json()
            invocation_id = run_workflow_dict["id"]
            usage_details_response = self._get(f"workflows/{workflow_id}/usage/{invocation_id}")
            self._assert_status_code_is(usage_details_response, 200)

    @skip_without_tool("cat1")
    def test_invocations_not_accessible_by_different_user_for_published_workflow(self):
        workflow_id = self.workflow_populator.simple_workflow("test_usage", publish=True)
        workflow_request, history_id, _ = self._setup_workflow_run(workflow_id=workflow_id)
        response = self._get(f"workflows/{workflow_id}/usage")
        self._assert_status_code_is(response, 200)
        assert len(response.json()) == 0
        run_workflow_response = self.workflow_populator.invoke_workflow_raw(
            workflow_id, workflow_request, assert_ok=True
        )
        run_workflow_dict = run_workflow_response.json()
        invocation_id = run_workflow_dict["id"]
        with self._different_user():
            usage_details_response = self._get(f"workflows/{workflow_id}/usage/{invocation_id}")
            self._assert_status_code_is(usage_details_response, 403)

    def test_invocation_filtering_exclude_subworkflow(self):
        with self.dataset_populator.test_history() as history_id:
            self._run_workflow(
                WORKFLOW_NESTED_SIMPLE,
                test_data="""
outer_input:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            assert len(self.workflow_populator.history_invocations(history_id)) == 2
            assert len(self.workflow_populator.history_invocations(history_id, include_nested_invocations=False)) == 1

    def test_workflow_publishing(self):
        workflow_id = self.workflow_populator.simple_workflow("dummy")
        response = self._show_workflow(workflow_id)
        assert not response["published"]
        assert not response["importable"]
        published_worklow = self.workflow_populator.update_workflow_fields(workflow_id, {"published": True}).json()
        assert published_worklow["published"]
        importable_worklow = self.workflow_populator.update_workflow_fields(workflow_id, {"importable": True}).json()
        assert importable_worklow["importable"]
        unpublished_worklow = self.workflow_populator.update_workflow_fields(workflow_id, {"published": False}).json()
        assert not unpublished_worklow["published"]
        unimportable_worklow = self.workflow_populator.update_workflow_fields(workflow_id, {"importable": False}).json()
        assert not unimportable_worklow["importable"]

    def test_workflow_from_path_requires_admin(self):
        # There are two ways to import workflows from paths, just verify both require an admin.
        workflow_directory = mkdtemp()
        try:
            workflow_path = os.path.join(workflow_directory, "workflow.yml")
            with open(workflow_path, "w") as f:
                f.write(WORKFLOW_NESTED_REPLACEMENT_PARAMETER)
            import_response = self.workflow_populator.import_workflow_from_path_raw(workflow_path)
            self._assert_status_code_is(import_response, 403)
            self._assert_error_code_is(import_response, error_codes.error_codes_by_name["ADMIN_REQUIRED"])

            path_as_uri = f"file://{workflow_path}"
            import_data = dict(archive_source=path_as_uri)
            import_response = self._post("workflows", data=import_data)
            self._assert_status_code_is(import_response, 403)
            self._assert_error_code_is(import_response, error_codes.error_codes_by_name["ADMIN_REQUIRED"])
        finally:
            shutil.rmtree(workflow_directory)

    def test_cannot_run_workflow_on_immutable_history(self) -> None:
        with self.dataset_populator.test_history() as history_id:
            # once we purge the history, it becomes immutable
            self.dataset_populator.purge_history(history_id)

            with self.assertRaisesRegex(AssertionError, "History is immutable"):
                self.workflow_populator.run_workflow(
                    WORKFLOW_INPUTS_AS_OUTPUTS,
                    test_data={"input1": "hello world", "text_input": {"value": "A text variable", "type": "raw"}},
                    history_id=history_id,
                )

    def test_user_defined_workflow_update(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id, update_response = self._update_user_defined_workflow_step(unprivileged_tool, "basecommand")
            assert update_response.status_code == 200, update_response.text
            workflow = self.workflow_populator.download_workflow(workflow_id)
            assert workflow["steps"]["0"]["tool_representation"]["class"] == "GalaxyUserTool"

    def test_user_defined_tool_step_survives_workflow_rename(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_pause")
            workflow_id = self.workflow_populator.create_workflow(workflow)
            update_response = self._update_workflow(
                workflow_id,
                {
                    "steps": {
                        "0": {
                            "content_id": "basecommand",
                            "id": 1,
                            "input_connections": {},
                            "name": "Base command tool",
                            "tool_uuid": unprivileged_tool["uuid"],
                            "type": "tool",
                        }
                    },
                },
            )
            assert update_response.status_code == 200, update_response.text
            rename_response = self._update_workflow(workflow_id, {"name": "renamed"})
            assert rename_response.status_code == 200, rename_response.text
            workflow = self.workflow_populator.download_workflow(workflow_id, style="instance")
            assert workflow["name"] == "renamed"
            assert workflow["steps"]["0"]["tool_uuid"] == unprivileged_tool["uuid"]

    def test_user_defined_workflow_update_rejects_mismatched_tool_id(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            _, update_response = self._update_user_defined_workflow_step(unprivileged_tool, "cat_user_defined")
            self._assert_status_code_is(update_response, 400)
            assert (
                f"tool_id 'cat_user_defined' does not match user-defined tool {unprivileged_tool['uuid']} "
                "(id 'basecommand'); omit tool_id or pass 'basecommand' when referencing a tool by tool_uuid"
            ) in update_response.json()["err_msg"]

    def _update_user_defined_workflow_step(
        self, unprivileged_tool: dict[str, Any], content_id: str
    ) -> tuple[str, Response]:
        # Workflow doesn't matter, we're replacing it in the update
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_pause")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        return workflow_id, self._update_workflow(
            workflow_id,
            {
                "steps": {
                    "0": {
                        "content_id": content_id,
                        "id": 1,
                        "input_connections": {"datasets": []},
                        "name": "Concatenate Files",
                        "tool_uuid": unprivileged_tool["uuid"],
                        "type": "tool",
                    }
                },
            },
        )

    def test_create_workflow_rejects_user_defined_tool_uuid_as_tool_id(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            tool_uuid = unprivileged_tool["uuid"]
            wf = self._build_user_defined_workflow_dict(content_id=tool_uuid, tool_uuid=tool_uuid)
            response = self._post("workflows", data={"workflow": json.dumps(wf)})
            self._assert_status_code_is(response, 400)
            assert (
                f"tool_id '{tool_uuid}' does not match user-defined tool {tool_uuid} (id 'basecommand')"
                in response.json()["err_msg"]
            )

    def test_create_workflow_with_user_defined_tool_uuid_and_matching_tool_id(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            wf = self._build_user_defined_workflow_dict(content_id="basecommand", tool_uuid=unprivileged_tool["uuid"])
            response = self._post("workflows", data={"workflow": json.dumps(wf)})
            assert response.status_code == 200, response.text
            downloaded = self.workflow_populator.download_workflow(response.json()["id"])
            step_dict = downloaded["steps"]["0"]
            assert step_dict["tool_id"] == "basecommand"
            assert step_dict["tool_uuid"] is None
            assert step_dict["tool_representation"]["class"] == "GalaxyUserTool"

            reimport_response = self._post("workflows", data={"workflow": json.dumps(downloaded)})
            assert reimport_response.status_code == 200, reimport_response.text

    def test_create_workflow_with_user_defined_tool_uuid_only(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            wf = self._build_user_defined_workflow_dict(tool_uuid=unprivileged_tool["uuid"])
            response = self._post("workflows", data={"workflow": json.dumps(wf)})
            assert response.status_code == 200, response.text
            downloaded = self.workflow_populator.download_workflow(response.json()["id"], style="instance")
            assert downloaded["steps"]["0"]["tool_uuid"] == unprivileged_tool["uuid"]

    def test_import_exported_workflow_with_mismatched_user_defined_tool_id(self):
        # Exports write the stored tool_id verbatim next to the embedded representation,
        # so a step saved with a mismatched tool_id must still import.
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            wf = self._build_user_defined_workflow_dict(
                content_id="cat_user_defined",
                tool_id="cat_user_defined",
                tool_uuid=unprivileged_tool["uuid"],
                tool_representation=TOOL_WITH_SHELL_COMMAND,
            )
            response = self._post("workflows", data={"workflow": json.dumps(wf)})
            assert response.status_code == 200, response.text

    def test_build_module_rejects_mismatched_user_defined_tool_id(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            tool_uuid = unprivileged_tool["uuid"]
            response = self._post(
                "workflows/build_module",
                data={"type": "tool", "tool_id": tool_uuid, "tool_uuid": tool_uuid, "inputs": {}},
                json=True,
            )
            self._assert_status_code_is(response, 400)
            assert "omit tool_id or pass 'basecommand'" in response.json()["err_msg"]

    def _build_user_defined_workflow_dict(self, **tool_reference) -> dict[str, Any]:
        return {
            "a_galaxy_workflow": "true",
            "name": "wf with embedded UDT",
            "annotation": "",
            "format-version": "0.1",
            "steps": {
                "0": {
                    "id": 0,
                    "type": "tool",
                    "name": "Embedded user tool",
                    "input_connections": {},
                    "inputs": [],
                    "outputs": [],
                    "workflow_outputs": [],
                    "post_job_actions": {},
                    "tool_state": "{}",
                    "label": None,
                    "uuid": str(uuid4()),
                    **(tool_reference or {"tool_representation": TOOL_WITH_SHELL_COMMAND}),
                },
            },
        }

    def test_import_workflow_with_user_defined_tool_representation_requires_role(self):
        # Non-admin without USER_TOOL_EXECUTE must not be able to import a
        # workflow that embeds a GalaxyUserTool representation.
        wf = self._build_user_defined_workflow_dict()
        response = self._post("workflows", data={"workflow": json.dumps(wf)})
        assert response.status_code == 403, response.text
        assert "not allowed to run unprivileged tools" in response.text

    def test_import_workflow_with_user_defined_tool_representation(self):
        # Non-admin with USER_TOOL_EXECUTE can import a workflow that embeds a
        # GalaxyUserTool representation; a private UDT is created in their account.
        with self.dataset_populator.user_tool_execute_permissions():
            wf = self._build_user_defined_workflow_dict()
            response = self._post("workflows", data={"workflow": json.dumps(wf)})
            assert response.status_code == 200, response.text
            workflow_id = response.json()["id"]
            downloaded = self.workflow_populator.download_workflow(workflow_id)
            step_dict = downloaded["steps"]["0"]
            assert step_dict["tool_representation"]["class"] == "GalaxyUserTool"

            # The importer now owns a private UDT matching the embedded representation.
            owned = self.dataset_populator.get_unprivileged_tools()
            assert any(
                t["representation"]["name"] == TOOL_WITH_SHELL_COMMAND["name"] for t in owned
            ), f"Expected an owned UDT after workflow import: {owned}"

    @pytest.mark.parametrize(
        "metadata,stock_first,nested",
        [
            ("last_output", False, False),
            ("annotation", False, False),
            ("output", False, False),
            ("output", False, True),
            ("rename", False, False),
            ("rename", False, True),
            ("output", True, False),
            ("output", True, True),
        ],
    )
    def test_import_embedded_user_tools_after_step_metadata(self, metadata, stock_first, nested):
        first_output = "out_file1" if stock_first else "output"
        workflow: dict[str, Any] = {
            "class": "GalaxyWorkflow",
            "inputs": {"input": {"type": "data"}},
            "outputs": {"result": {"outputSource": "b/output"}},
            "steps": {
                "a": {"run": TOOL_WITH_SHELL_COMMAND, "in": {"input": "input"}},
                "b": {"run": TOOL_WITH_SHELL_COMMAND, "in": {"input": f"a/{first_output}"}},
            },
        }
        if stock_first:
            workflow["steps"]["a"] = {"tool_id": "cat1", "in": {"input1": "input"}}
        if metadata == "annotation":
            workflow["steps"]["a"]["doc"] = "An annotated earlier step"
        elif metadata == "output":
            workflow["outputs"]["earlier"] = {"outputSource": f"a/{first_output}"}
        elif metadata == "rename":
            workflow["steps"]["a"]["out"] = {first_output: {"rename": "renamed earlier output"}}
        if nested:
            workflow = {
                "class": "GalaxyWorkflow",
                "inputs": {"input": {"type": "data"}},
                "outputs": {"result": {"outputSource": "nested/result"}},
                "steps": {"nested": {"run": workflow, "in": {"input": "input"}}},
            }
        with self.dataset_populator.user_tool_execute_permissions():
            tools_before = len(self.dataset_populator.get_unprivileged_tools())
            workflow_id = self.workflow_populator.upload_yaml_workflow(yaml.safe_dump(workflow))
            # One persisted tool per embedded user-tool step.
            assert len(self.dataset_populator.get_unprivileged_tools()) == tools_before + (1 if stock_first else 2)
            downloaded = self.workflow_populator.download_workflow(workflow_id)
            if nested:
                downloaded = next(s["subworkflow"] for s in downloaded["steps"].values() if s["type"] == "subworkflow")
            tools = [s for s in downloaded["steps"].values() if s["type"] == "tool"]
            assert len(tools) == 2
            if stock_first:
                assert tools[0]["tool_id"] == "cat1"
            else:
                assert tools[0]["tool_representation"]["class"] == "GalaxyUserTool"
            assert tools[1]["tool_representation"]["class"] == "GalaxyUserTool"
            assert tools[1]["workflow_outputs"][0]["label"] == "result"
            if metadata == "annotation":
                assert tools[0]["annotation"] == "An annotated earlier step"
            elif metadata == "output":
                assert tools[0]["workflow_outputs"][0]["label"] == "earlier"
            elif metadata == "rename":
                action = tools[0]["post_job_actions"][f"RenameDatasetAction{first_output}"]
                assert action["action_arguments"]["newname"] == "renamed earlier output"
            assert tools[1]["input_connections"]["input"] == {"id": tools[0]["id"], "output_name": first_output}

    def _build_user_defined_tool_run_workflow_dict(
        self,
        content_id: str | None,
        tool_uuid: str,
        tool_representation: dict[str, Any] = TOOL_WITH_SHELL_COMMAND,
        collection_type: str | None = None,
    ) -> dict[str, Any]:
        input_state = {"name": "input", **({"collection_type": collection_type} if collection_type else {})}
        return {
            "a_galaxy_workflow": "true",
            "name": "wf running a UDT",
            "annotation": "",
            "format-version": "0.1",
            "steps": {
                "0": {
                    "id": 0,
                    "type": "data_collection_input" if collection_type else "data_input",
                    "label": "input",
                    "tool_state": json.dumps(input_state),
                    "inputs": [{"name": "input", "description": ""}],
                    "input_connections": {},
                    "workflow_outputs": [],
                    "uuid": str(uuid4()),
                },
                "1": {
                    "id": 1,
                    "type": "tool",
                    "content_id": content_id,
                    "tool_uuid": tool_uuid,
                    # Export shape: the representation lets a mismatched stored content_id import.
                    "tool_representation": tool_representation,
                    "tool_state": "{}",
                    "input_connections": {"input": {"id": 0, "output_name": "output"}},
                    "workflow_outputs": [{"output_name": "output", "label": "udt_output"}],
                    "post_job_actions": {},
                    "uuid": str(uuid4()),
                },
            },
        }

    def _run_user_defined_tool_workflow(self, workflow_id: str, history_id: str) -> str:
        hda = self.dataset_populator.new_dataset(history_id, content="abc", wait=True)
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"0": self._ds_entry(hda)}
        )
        self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
        invocation = self.workflow_populator.get_invocation(invocation_id)
        output = self.dataset_populator.get_history_dataset_details(
            history_id, dataset_id=invocation["outputs"]["udt_output"]["id"]
        )
        assert output["state"] == "ok", output
        content = self.dataset_populator.get_history_dataset_content(history_id, dataset_id=output["id"])
        assert content == "abc\n"
        return invocation_id

    def _assert_user_defined_tool_step_resolves(self, workflow_id: str, unprivileged_tool: dict[str, Any]) -> None:
        tool_id = unprivileged_tool["tool_id"]
        tool_uuid = unprivileged_tool["uuid"]
        instance_step = self.workflow_populator.download_workflow(workflow_id, style="instance")["steps"]["1"]
        assert instance_step["tool_id"] == tool_id
        assert instance_step["tool_uuid"] == tool_uuid
        editor_step = self.workflow_populator.download_workflow(workflow_id, style="editor")["steps"]["1"]
        assert editor_step["content_id"] == tool_id
        assert editor_step["tool_uuid"] == tool_uuid
        assert not editor_step["errors"]
        preview_step = self.workflow_populator.download_workflow(workflow_id, style="preview")["steps"][1]
        assert preview_step["tool_id"] == tool_id
        with self.dataset_populator.test_history() as history_id:
            run_form = self.workflow_populator.download_workflow(workflow_id, style="run", history_id=history_id)
        assert run_form["step_version_changes"] == []
        assert run_form["steps"][1]["id"] == tool_id
        export_step = self.workflow_populator.download_workflow(workflow_id, style="ga")["steps"]["1"]
        assert export_step["content_id"] == tool_id
        assert export_step["tool_id"] == tool_id
        assert export_step["tool_uuid"] is None
        assert export_step["tool_representation"]["class"] == "GalaxyUserTool"

    def test_user_defined_tool_step_tool_id_derived_from_dynamic_tool(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            for content_id in ("cat_user_defined", unprivileged_tool["uuid"], None):
                workflow_id = self.workflow_populator.create_workflow(
                    self._build_user_defined_tool_run_workflow_dict(content_id, unprivileged_tool["uuid"])
                )
                self._assert_user_defined_tool_step_resolves(workflow_id, unprivileged_tool)

    def test_user_defined_tool_step_referenced_by_uuid_runs(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict(unprivileged_tool["uuid"], unprivileged_tool["uuid"])
            )
            with self.dataset_populator.test_history() as history_id:
                invocation_id = self._run_user_defined_tool_workflow(workflow_id, history_id)
                bco_path = self.workflow_populator.download_invocation_to_store(invocation_id, extension="bco.json")
                with open(bco_path) as f:
                    bco = json.load(f)
                software_names = [p["name"] for p in bco["execution_domain"]["software_prerequisites"]]
                assert "basecommand" in software_names
                assert unprivileged_tool["uuid"] not in software_names
                crate = self.workflow_populator.get_ro_crate(invocation_id)
                step_names = [e["name"] for e in crate.get_entities() if e.type == "HowToStep"]
                assert "basecommand" in step_names

    def test_user_defined_tool_step_mapped_over_writes_element_identifier(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_ELEMENT_IDENTIFIER)
            )
            workflow = self._build_user_defined_tool_run_workflow_dict(
                "basecommand", unprivileged_tool["uuid"], TOOL_WITH_ELEMENT_IDENTIFIER, collection_type="list"
            )
            workflow_id = self.workflow_populator.create_workflow(workflow)
            with self.dataset_populator.test_history() as history_id:
                hdca = self.dataset_collection_populator.create_list_of_named_datasets(
                    history_id, [("sample_a", "a"), ("sample_b", "b")]
                )
                invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
                    workflow_id, history_id=history_id, inputs={"0": {"src": "hdca", "id": hdca["id"]}}
                )
                self.workflow_populator.wait_for_invocation_and_jobs(history_id, workflow_id, invocation_id)
                invocation = self.workflow_populator.get_invocation(invocation_id)
                output_hdca_id = invocation["output_collections"]["udt_output"]["id"]
                contents = self.dataset_populator.get_collection_element_contents(history_id, output_hdca_id)
        assert contents == {"sample_a": "sample_a\n", "sample_b": "sample_b\n"}

    def test_user_defined_tool_workflow_export_round_trip(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict(unprivileged_tool["uuid"], unprivileged_tool["uuid"])
            )
            native = self.workflow_populator.download_workflow(workflow_id, style="ga")
            native_reimported_id = self.workflow_populator.import_workflow(native)["id"]

            format2 = self.workflow_populator.download_workflow(workflow_id, style="format2")
            format2_runs = [step["run"] for step in format2["steps"].values() if "run" in step]
            assert [run["class"] for run in format2_runs] == ["GalaxyUserTool"], format2
            format2_reimported_id = self.workflow_populator.upload_yaml_workflow(format2)

            # Both exports carry only the definition, which is imported as a new UDT owned by the user.
            for reimported_id in (native_reimported_id, format2_reimported_id):
                reimported_step = self.workflow_populator.download_workflow(reimported_id, style="instance")["steps"][
                    "1"
                ]
                assert reimported_step["tool_id"] == "basecommand"
                assert reimported_step["tool_uuid"] not in (None, unprivileged_tool["uuid"])
                with self.dataset_populator.test_history() as history_id:
                    self._run_user_defined_tool_workflow(reimported_id, history_id)

    def test_user_defined_tool_workflow_export_imported_by_another_user(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"])
            )
            native = self.workflow_populator.download_workflow(workflow_id, style="ga")
        with self._different_user(), self.dataset_populator.user_tool_execute_permissions():
            imported_id = self.workflow_populator.import_workflow(native)["id"]
            self._assert_user_defined_tool_step_copied(imported_id, unprivileged_tool)

    def test_user_defined_tool_workflow_shared_import_by_another_user(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"]),
                publish=True,
            )
        with self._different_user(), self.dataset_populator.user_tool_execute_permissions():
            import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(import_response, 200)
            self._assert_user_defined_tool_step_copied(import_response.json()["id"], unprivileged_tool)

    def test_user_defined_tool_workflow_shared_import_requires_role(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"]),
                publish=True,
            )
        with self._different_user():
            import_response = self.__import_workflow(workflow_id)
            self._assert_status_code_is(import_response, 403)

    def test_user_defined_tool_published_workflow_viewable_by_other_users(self):
        with self.dataset_populator.user_tool_execute_permissions():
            workflow_id, unprivileged_tool = self._publish_user_defined_tool_workflow()
            owner_views = self._user_defined_tool_step_views(workflow_id, step="1")
        assert owner_views["editor"]["errors"] is None
        assert [i["name"] for i in owner_views["editor"]["inputs"]] == ["input"]
        assert [o["name"] for o in owner_views["editor"]["outputs"]] == ["output"]
        assert owner_views["export"]["tool_representation"]["shell_command"] == TOOL_WITH_SHELL_COMMAND["shell_command"]
        assert owner_views["preview"]["label"] == "Base command tool"
        with self._different_user(), self.dataset_populator.user_tool_execute_permissions():
            assert self._user_defined_tool_step_views(workflow_id, step="1") == owner_views
        with self._different_user("udt_viewer_without_role@bx.psu.edu"):
            assert self._user_defined_tool_step_views(workflow_id, step="1") == owner_views
        with self._different_user(anon=True):
            assert self._user_defined_tool_step_views(workflow_id, step="1") == owner_views
        # These pages are served outside the API, to browser sessions.
        workflow = self._get(f"workflows/{workflow_id}").json()
        with self._browser_session("udt_browser_viewer@bx.psu.edu") as session:
            display_response = session.get(urljoin(self.url, f"u/{workflow['owner']}/w/{workflow['slug']}"))
            self._assert_status_code_is(display_response, 200)
            image_response = session.get(urljoin(self.url, f"workflow/gen_image?id={workflow_id}"))
            self._assert_status_code_is(image_response, 200)
            assert "Base command tool" in image_response.text

    def test_user_defined_tool_in_published_subworkflow_viewable_by_other_users(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            subworkflow = self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"])
            workflow = self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"])
            workflow["steps"]["1"] = {
                "id": 1,
                "type": "subworkflow",
                "subworkflow": subworkflow,
                "input_connections": {"input": {"id": 0, "output_name": "output", "input_subworkflow_step_id": 0}},
                "workflow_outputs": [{"output_name": "udt_output", "label": "outer_output"}],
                "uuid": str(uuid4()),
            }
            workflow_id = self.workflow_populator.create_workflow(workflow, publish=True)
            owner_views = self._user_defined_tool_step_views(workflow_id, step="1")
        assert owner_views["editor"]["errors"] is None
        assert [o["name"] for o in owner_views["editor"]["outputs"]] == ["udt_output"]
        assert owner_views["export"]["subworkflow"]["steps"]["1"]["tool_representation"]["id"] == "basecommand"
        assert owner_views["preview"]["inputs"][1]["label"] == "Base command tool"
        with self._different_user(), self.dataset_populator.user_tool_execute_permissions():
            assert self._user_defined_tool_step_views(workflow_id, step="1") == owner_views
            with self.dataset_populator.test_history() as history_id:
                self._assert_user_defined_tool_workflow_not_invocable(workflow_id, history_id)

    def test_user_defined_tool_published_workflow_not_runnable_by_other_users(self):
        with self.dataset_populator.user_tool_execute_permissions():
            workflow_id, unprivileged_tool = self._publish_user_defined_tool_workflow()
        tool_uuid = unprivileged_tool["uuid"]
        # The role is not enough: every way to run the tool requires owning it.
        with self._different_user(), self.dataset_populator.user_tool_execute_permissions():
            # Viewing the workflow first must not make its tool usable.
            self._user_defined_tool_step_views(workflow_id, step="1")
            with self.dataset_populator.test_history() as history_id:
                hda = self._assert_user_defined_tool_workflow_not_invocable(workflow_id, history_id)
                run_form_response = self.workflow_populator.download_workflow_raw(
                    workflow_id, style="run", history_id=history_id
                )
                self._assert_status_code_is(run_form_response, 403)
                assert "Import the workflow to run it" in run_form_response.json()["err_msg"]
                run_response = self.dataset_populator.run_tool_raw(
                    None, {"input": {"src": "hda", "id": hda["id"]}}, history_id, tool_uuid=tool_uuid
                )
                self._assert_status_code_is(run_response, 404)
                request_response = self.dataset_populator.tool_request_raw(
                    None, {"input": {"src": "hda", "id": hda["id"]}}, history_id, tool_uuid=tool_uuid
                )
                self._assert_status_code_is(request_response, 404)
                create_response = self._post(
                    "workflows",
                    data={"workflow": json.dumps(self._build_user_defined_workflow_dict(tool_uuid=tool_uuid))},
                )
                self._assert_status_code_is(create_response, 404)
                assert self.dataset_populator.history_jobs_for_tool(history_id, "basecommand") == []

    def _assert_user_defined_tool_workflow_not_invocable(self, workflow_id: str, history_id: str) -> dict[str, Any]:
        hda = self.dataset_populator.new_dataset(history_id, content="abc", wait=True)
        invocation_response = self.workflow_populator.invoke_workflow_raw(
            workflow_id,
            {"history_id": history_id, "inputs": {"0": self._ds_entry(hda)}, "inputs_by": "step_index"},
        )
        self._assert_status_code_is(invocation_response, 403)
        assert "user-defined tools owned by another user (basecommand)" in invocation_response.json()["err_msg"]
        assert self._get("invocations", data={"history_id": history_id}).json() == []
        assert self.dataset_populator.history_jobs_for_tool(history_id, "basecommand") == []
        return hda

    def _publish_user_defined_tool_workflow(self) -> tuple[str, dict[str, Any]]:
        unprivileged_tool = self.dataset_populator.create_unprivileged_tool(UserToolSource(**TOOL_WITH_SHELL_COMMAND))
        workflow_id = self.workflow_populator.create_workflow(
            self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"]),
            publish=True,
        )
        return workflow_id, unprivileged_tool

    def _user_defined_tool_step_views(self, workflow_id: str, step: str) -> dict[str, Any]:
        """The step as the workflow editor, the published page and the download show it."""
        editor_step = self.workflow_populator.download_workflow(workflow_id, style="editor")["steps"][step]
        export_step = self.workflow_populator.download_workflow(workflow_id, style="export")["steps"][step]
        preview_step = self.workflow_populator.download_workflow(workflow_id, style="preview")["steps"][int(step)]
        return {"editor": editor_step, "export": export_step, "preview": preview_step}

    def test_refactor_upgrade_all_steps_keeps_user_defined_tool_step(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"])
            )
            actions = [{"action_type": "upgrade_all_steps"}]
            dry_run_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
            self._assert_status_code_is(dry_run_response, 200)
            refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=False)
            self._assert_status_code_is(refactor_response, 200)
            step = self.workflow_populator.download_workflow(workflow_id, style="instance")["steps"]["1"]
            assert step["tool_id"] == "basecommand"
            assert step["tool_uuid"] == unprivileged_tool["uuid"]

    def test_refactor_upgrade_user_defined_tool_step_rejected(self):
        with self.dataset_populator.user_tool_execute_permissions():
            unprivileged_tool = self.dataset_populator.create_unprivileged_tool(
                UserToolSource(**TOOL_WITH_SHELL_COMMAND)
            )
            workflow_id = self.workflow_populator.create_workflow(
                self._build_user_defined_tool_run_workflow_dict("basecommand", unprivileged_tool["uuid"])
            )
            actions = [{"action_type": "upgrade_tool", "step": {"order_index": 1}}]
            refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
            self._assert_status_code_is(refactor_response, 400)
            assert "user-defined tool" in refactor_response.json()["err_msg"]

    def test_refactor_upgrade_admin_dynamic_tool_step(self):
        tool_id = f"admin_basecommand_{uuid4().hex[:8]}"
        dynamic_tool = self.dataset_populator.create_tool(
            dict(TOOL_WITH_SHELL_COMMAND, **{"class": "GalaxyTool", "id": tool_id})
        )
        workflow_dict = self._build_user_defined_tool_run_workflow_dict(tool_id, dynamic_tool["uuid"])
        del workflow_dict["steps"]["1"]["tool_representation"]
        workflow_id = self.workflow_populator.create_workflow(workflow_dict)
        actions = [{"action_type": "upgrade_tool", "step": {"order_index": 1}}]
        refactor_response = self.workflow_populator.refactor_workflow(workflow_id, actions, dry_run=True)
        self._assert_status_code_is(refactor_response, 200)

    def _assert_user_defined_tool_step_copied(self, workflow_id: str, unprivileged_tool: dict[str, Any]) -> None:
        step = self.workflow_populator.download_workflow(workflow_id, style="instance")["steps"]["1"]
        assert step["tool_id"] == unprivileged_tool["tool_id"]
        assert step["tool_uuid"] not in (None, unprivileged_tool["uuid"])
        owned_uuids = [tool["uuid"] for tool in self.dataset_populator.get_unprivileged_tools()]
        assert step["tool_uuid"] in owned_uuids
        with self.dataset_populator.test_history() as history_id:
            self._run_user_defined_tool_workflow(workflow_id, history_id)

    def _invoke_paused_workflow(self, history_id):
        workflow = self.workflow_populator.load_workflow_from_resource("test_workflow_pause")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        hda1 = self.dataset_populator.new_dataset(history_id, content="1 2 3")
        index_map = {
            "0": self._ds_entry(hda1),
        }
        invocation_id = self.__invoke_workflow(
            workflow_id,
            history_id=history_id,
            inputs=index_map,
        )
        return workflow_id, invocation_id

    def _wait_for_invocation_non_new(self, workflow_id, invocation_id):
        target_state_reached = False
        for _ in range(50):
            invocation = self._invocation_details(workflow_id, invocation_id)
            if invocation["state"] != "new":
                target_state_reached = True
                break

            time.sleep(0.25)

        return target_state_reached

    def _assert_invocation_non_terminal(self, workflow_id, invocation_id):
        invocation = self._invocation_details(workflow_id, invocation_id)
        assert invocation["state"] in ["ready", "new"], invocation

    def _wait_for_invocation_state(self, workflow_id, invocation_id, target_state):
        target_states = (target_state,) if isinstance(target_state, str) else target_state
        target_state_reached = False
        for _ in range(25):
            invocation = self._invocation_details(workflow_id, invocation_id)
            if invocation["state"] in target_states:
                target_state_reached = True
                break

            time.sleep(0.5)

        return target_state_reached

    def _update_workflow(self, workflow_id: str, workflow_object: dict) -> Response:
        return self.workflow_populator.update_workflow(workflow_id, workflow_object)

    def _invocation_step_details(self, workflow_id, invocation_id, step_id):
        invocation_step_response = self._get(f"workflows/{workflow_id}/usage/{invocation_id}/steps/{step_id}")
        self._assert_status_code_is(invocation_step_response, 200)
        invocation_step_details = invocation_step_response.json()
        return invocation_step_details

    def _execute_invocation_step_action(self, workflow_id: str, invocation_id: str, step_id: str, action: bool):
        raw_url = f"workflows/{workflow_id}/usage/{invocation_id}/steps/{step_id}"
        url = self._api_url(raw_url, use_key=True)
        payload = {"action": action}
        action_response = self._put(url, data=payload, json=True)
        self._assert_status_code_is(action_response, 200)
        invocation_step_details = action_response.json()
        return invocation_step_details

    def _setup_random_x2_workflow_steps(self, name: str):
        workflow_request, history_id, workflow_id = self._setup_random_x2_workflow(name)
        random_line_steps = self._random_lines_steps(workflow_request, workflow_id)
        return workflow_request, history_id, workflow_id, random_line_steps

    def _random_lines_steps(self, workflow_request: dict, workflow_id: str):
        workflow_summary_response = self._get(f"workflows/{workflow_id}")
        self._assert_status_code_is(workflow_summary_response, 200)
        steps = workflow_summary_response.json()["steps"]
        return sorted(
            (step for step in steps.values() if step["tool_id"] == "random_lines1"), key=lambda step: step["id"]
        )

    def _setup_random_x2_workflow(self, name: str):
        workflow = self.workflow_populator.load_random_x2_workflow(name)
        uploaded_workflow_id = self.workflow_populator.create_workflow(workflow)
        workflow_inputs = self.workflow_populator.workflow_inputs(uploaded_workflow_id)
        key = next(iter(workflow_inputs.keys()))
        history_id = self.dataset_populator.new_history()
        ten_lines = "\n".join(str(_) for _ in range(10))
        hda1 = self.dataset_populator.new_dataset(history_id, content=ten_lines)
        workflow_request = dict(
            history=f"hist_id={history_id}",
            ds_map=dumps(
                {
                    key: self._ds_entry(hda1),
                }
            ),
        )
        return workflow_request, history_id, uploaded_workflow_id

    def __review_paused_steps(
        self, uploaded_workflow_id: str, invocation_id: str, order_index: int, action: bool = True
    ) -> None:
        invocation = self._invocation_details(uploaded_workflow_id, invocation_id)
        invocation_steps = invocation["steps"]
        pause_steps = [s for s in invocation_steps if s["order_index"] == order_index]
        for pause_step in pause_steps:
            pause_step_id = pause_step["id"]

            self._execute_invocation_step_action(uploaded_workflow_id, invocation_id, pause_step_id, action=action)

    def __assert_lines_hid_line_count_is(self, history, hid, lines):
        contents_url = f"histories/{history}/contents"
        history_contents = self.__history_contents(history)
        hda_summary = next(hc for hc in history_contents if hc["hid"] == hid)
        hda_info_response = self._get(f"{contents_url}/{hda_summary['id']}")
        self._assert_status_code_is(hda_info_response, 200)
        assert hda_info_response.json()["metadata_data_lines"] == lines

    def __history_contents(self, history_id):
        contents_url = f"histories/{history_id}/contents"
        history_contents_response = self._get(contents_url)
        self._assert_status_code_is(history_contents_response, 200)
        return history_contents_response.json()

    def __invoke_workflow(self, *args, **kwds) -> str:
        return self.workflow_populator.invoke_workflow_and_assert_ok(*args, **kwds)

    def __import_workflow(self, workflow_id, deprecated_route=False):
        if deprecated_route:
            route = "workflows/import"
            import_data = dict(
                workflow_id=workflow_id,
            )
        else:
            route = "workflows"
            import_data = dict(
                shared_workflow_id=workflow_id,
            )
        return self._post(route, import_data)

    def _shows_in_tool_panel(self, workflow_id, show_shared=None, show_published=None):
        workflows = self.workflow_populator.index(show_shared=show_shared, show_published=show_published)
        matches = [w["show_in_tool_panel"] for w in workflows if w["id"] == workflow_id]
        assert len(matches) == 1, f"expected workflow {workflow_id} once in index, found {len(matches)}"
        return matches[0]

    def _assert_looks_like_instance_workflow_representation(self, workflow):
        self._assert_has_keys(workflow, "url", "owner", "inputs", "annotation", "steps")
        for step in workflow["steps"].values():
            self._assert_has_keys(
                step,
                "id",
                "type",
                "tool_id",
                "tool_version",
                "annotation",
                "tool_inputs",
                "input_steps",
            )

    def _all_user_invocation_ids(self):
        all_invocations_for_user = self._get("invocations")
        self._assert_status_code_is(all_invocations_for_user, 200)
        invocation_ids = [i["id"] for i in all_invocations_for_user.json()]
        return invocation_ids

    def test_subworkflow_tags(self):
        workflow = self.workflow_populator.load_workflow_from_resource("test_subworkflow_with_tags")
        workflow_id = self.workflow_populator.create_workflow(workflow)
        downloaded_workflow = self._download_workflow(workflow_id)
        subworkflow = downloaded_workflow["steps"]["1"]["subworkflow"]
        assert subworkflow["tags"] == []

    def test_upload_malformated_yaml(self):
        malformated_yaml = "class: GalaxyWorkflow:\n    a-1:()"
        r = self._post("workflows", files={"archive_file": io.StringIO(malformated_yaml)})
        assert r.status_code == 400

    @pytest.mark.parametrize(
        "workflow,message",
        [
            ("class: GalaxyWorkflow\ninputs: [a\nsteps: {", "while parsing a flow sequence"),
            (
                "class: GalaxyWorkflow\ninputs: {}\nsteps: {cat: {tool_id: cat1, in: {input1: missing}}}",
                "missing",
            ),
            ("class: GalaxyWorkflow\ninputs: {}\nsteps: foo", "steps"),
        ],
        ids=["yaml_syntax", "unknown_source", "invalid_steps"],
    )
    def test_import_unconvertible_format2(self, workflow, message):
        response = self._post("workflows", data={"workflow": json.dumps({"yaml_content": workflow})})
        self._assert_status_code_is(response, 400)
        assert message in response.json()["err_msg"]

    @skip_without_tool("cat1")
    def test_copy_inputs_to_history_with_tags(self):
        """Test that tags are copied when workflow inputs are copied to a new history."""
        workflow = """
class: GalaxyWorkflow
inputs:
  input_dataset: data
  input_collection: collection
steps:
  cat_dataset:
    tool_id: cat1
    in:
      input1: input_dataset
  cat_collection:
    tool_id: cat1
    in:
      input1: input_collection
"""
        with self.dataset_populator.test_history() as history_id:
            # Create a tagged dataset
            hda = self.dataset_populator.new_dataset(history_id, content="dataset content\n", wait=True)
            dataset_tags = ["tag1", "tag2", "input:dataset"]
            self.dataset_populator.update_dataset(hda["id"], {"tags": dataset_tags})

            # Create a tagged dataset collection
            hdca_response = self.dataset_collection_populator.create_list_in_history(
                history_id, contents=["collection item 1\n", "collection item 2\n"], wait=True
            )
            hdca_data = hdca_response.json()
            # The response has the collection info in 'outputs' array for fetch API
            hdca_id = hdca_data["outputs"][0]["id"] if "outputs" in hdca_data else hdca_data["id"]
            collection_tags = ["tag3", "tag4", "input:collection"]
            # Tag the collection using the dataset_populator abstraction
            self.dataset_populator.update_dataset_collection(hdca_id, {"tags": collection_tags})

            # Run workflow in new history
            new_history_name = self.dataset_populator.get_random_name()
            inputs = {
                "input_dataset": {"src": "hda", "id": hda["id"]},
                "input_collection": {"src": "hdca", "id": hdca_id},
            }
            workflow_request = {
                "new_history_name": new_history_name,
                "inputs": json.dumps(inputs),
                "inputs_by": "name",
            }

            workflow_id = self.workflow_populator.upload_yaml_workflow(workflow)
            invocation_response = self.workflow_populator.invoke_workflow(workflow_id, request=workflow_request)
            if invocation_response.status_code != 200:
                error_msg = (
                    f"Workflow invocation failed with {invocation_response.status_code}: {invocation_response.text}"
                )
                raise AssertionError(error_msg)
            response_data = invocation_response.json()
            invocation_id = response_data["id"]
            new_history_id = response_data["history_id"]

            # Wait for workflow to complete
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=new_history_id,
                workflow_id=workflow_id,
                invocation_id=invocation_id,
                assert_ok=True,
            )

            # Get all contents from the new history to find the copied inputs (with tags)
            history_contents_response = self._get(f"histories/{new_history_id}/contents?v=dev&view=detailed&keys=tags")
            history_contents_response.raise_for_status()
            history_contents = history_contents_response.json()

            all_datasets = [item for item in history_contents if item["history_content_type"] == "dataset"]
            datasets_info = [(item["name"], item.get("tags", [])) for item in all_datasets]

            # Find copied dataset (should have the same content but be in new history with tags)
            copied_datasets_with_tags = [
                item
                for item in history_contents
                if item["history_content_type"] == "dataset"
                and item.get("tags")
                and set(item["tags"]) == set(dataset_tags)
            ]
            assert (
                len(copied_datasets_with_tags) > 0
            ), f"Should find copied dataset with tags {dataset_tags} in new history. Found datasets: {datasets_info}"

            # Find copied collection (should have the same content but be in new history with tags)
            copied_collections_with_tags = [
                item
                for item in history_contents
                if item["history_content_type"] == "dataset_collection"
                and item.get("tags")
                and set(item["tags"]) == set(collection_tags)
            ]
            assert (
                len(copied_collections_with_tags) > 0
            ), f"Should find copied collection with tags {collection_tags} in new history"

    def test_pick_value_output_visible_with_hidden_inputs(self):
        """Test that pick_value output doesn't inherit hidden state from inputs."""
        with self.dataset_populator.test_history() as history_id:
            summary = self._run_workflow(
                """class: GalaxyWorkflow
inputs:
  input_dataset:
    type: data
outputs:
  pick_out:
    outputSource: pick_value/data_param
steps:
  cat_skipped:
    tool_id: cat1
    in:
      input1: input_dataset
    when: $(false)
  pick_value:
    tool_id: pick_value
    tool_state:
      style_cond:
        pick_style: first
        type_cond:
          param_type: data
          pick_from:
          - __index__: 0
            value:
              __class__: RuntimeValue
          - __index__: 1
            value:
              __class__: RuntimeValue
    in:
      style_cond|type_cond|pick_from_0|value:
        source: cat_skipped/out_file1
      style_cond|type_cond|pick_from_1|value:
        source: input_dataset
""",
                test_data="""input_dataset:
  value: 1.bed
  type: File
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            pick_value_hda = invocation_details["outputs"]["pick_out"]
            dataset_details = self.dataset_populator.get_history_dataset_details(
                history_id=history_id, content_id=pick_value_hda["id"]
            )
            assert dataset_details["visible"], "pick_value output should be visible even when inputs are hidden"


class TestAdminWorkflowsApi(BaseWorkflowsApiTestCase):
    require_admin_user = True

    def test_replace_subworkflow_with_admin_tool_loads_tool_only_with_refactor(self):
        tool_id = f"embedded_admin_tool_{uuid4().hex[:8]}"
        replacement = {
            "a_galaxy_workflow": "true",
            "format-version": "0.1",
            "name": "Embedded admin tool",
            "annotation": "",
            "steps": {
                "0": {
                    "id": 0,
                    "type": "data_input",
                    "label": "inner_input",
                    "tool_state": json.dumps({"optional": False}),
                    "inputs": [{"name": "inner_input", "description": ""}],
                },
                "1": {
                    "id": 1,
                    "type": "tool",
                    "tool_representation": dict(TOOL_WITH_SHELL_COMMAND, **{"class": "GalaxyTool", "id": tool_id}),
                    "tool_state": "{}",
                    "input_connections": {"input": {"id": 0, "output_name": "output"}},
                    "workflow_outputs": [{"output_name": "output", "label": "workflow_output"}],
                },
            },
        }
        url = "base64://" + base64.b64encode(json.dumps(replacement).encode()).decode()
        replace = {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "url": url}
        missing_version = {"action_type": "upgrade_subworkflow", "step": {"label": "nested_workflow"}, "version": 99}
        workflow_id = self.workflow_populator.upload_yaml_workflow(WORKFLOW_NESTED_SIMPLE)

        self._assert_status_code_is(
            self.workflow_populator.refactor_workflow(workflow_id, [replace], dry_run=True), 200
        )
        self._assert_status_code_is(self._get(f"tools/{tool_id}"), 404)

        failed = self.workflow_populator.refactor_workflow(workflow_id, [replace, missing_version])
        self._assert_status_code_is(failed, 400)
        self._assert_status_code_is(self._get(f"tools/{tool_id}"), 404)

        self.workflow_populator.refactor_workflow(workflow_id, [replace]).raise_for_status()
        self._assert_status_code_is(self._get(f"tools/{tool_id}"), 200)

    @pytest.mark.parametrize("metadata", ["output", "rename"])
    def test_import_embedded_admin_tool_after_step_metadata(self, metadata):
        workflow: dict[str, Any] = {
            "a_galaxy_workflow": "true",
            "name": "Embedded admin tool after step metadata",
            "annotation": "",
            "format-version": "0.1",
            "steps": {
                "0": {"id": 0, "type": "tool", "tool_id": "cat1", "tool_state": "{}"},
                "1": {
                    "id": 1,
                    "type": "tool",
                    "tool_representation": dict(TOOL_WITH_SHELL_COMMAND, **{"class": "GalaxyTool"}),
                    "tool_state": "{}",
                    "input_connections": {"input": {"id": 0, "output_name": "out_file1"}},
                    "workflow_outputs": [{"output_name": "output", "label": "result"}],
                },
            },
        }
        if metadata == "output":
            workflow["steps"]["0"]["workflow_outputs"] = [{"output_name": "out_file1", "label": "earlier"}]
        else:
            workflow["steps"]["0"]["post_job_actions"] = {
                "RenameDatasetActionout_file1": {
                    "action_type": "RenameDatasetAction",
                    "output_name": "out_file1",
                    "action_arguments": {"newname": "renamed earlier output"},
                }
            }
        workflow_id = self.workflow_populator.create_workflow(workflow)
        downloaded = self.workflow_populator.download_workflow(workflow_id)
        assert downloaded["steps"]["1"]["tool_representation"]["class"] == "GalaxyTool"
        assert downloaded["steps"]["1"]["workflow_outputs"][0]["label"] == "result"
        assert downloaded["steps"]["1"]["input_connections"]["input"] == {"id": 0, "output_name": "out_file1"}
        first_step = downloaded["steps"]["0"]
        if metadata == "output":
            assert first_step["workflow_outputs"][0]["label"] == "earlier"
        else:
            action = first_step["post_job_actions"]["RenameDatasetActionout_file1"]
            assert action["action_arguments"]["newname"] == "renamed earlier output"


class TestCachedWorkflowsApi(BaseWorkflowsApiTestCase, ChangeDatatypeTests):
    dataset_populator: DatasetPopulator

    def test_run_workflow_use_cached_job_simple_conditional_step(self):
        wf = """class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
steps:
  cat1:
    tool_id: create_2
    in:
      should_run: should_run
    when: $(inputs.should_run)
"""
        with self.dataset_populator.test_history() as history_id:
            # Run once without cache
            summary = self._run_workflow(
                wf,
                test_data="""
should_run:
  value: True
  type: raw
""",
                history_id=history_id,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            job = invocation_details["steps"][1]["jobs"][0]
            job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
            assert job_details["state"] == "ok"
            assert not job_details["copied_from_job_id"]
            # Run with cache but skip, job state is skipped but copied_from_job_id should be None
            summary = self._run_workflow(
                wf,
                test_data="""
should_run:
  value: False
  type: raw
""",
                history_id=history_id,
                use_cached_job=True,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            job = invocation_details["steps"][1]["jobs"][0]
            job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
            assert job_details["state"] == "skipped"
            assert not job_details["copied_from_job_id"]
            # Run again with cache and expect copied job
            summary = self._run_workflow(
                wf,
                test_data="""
should_run:
  value: False
  type: raw
""",
                history_id=history_id,
                use_cached_job=True,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            job = invocation_details["steps"][1]["jobs"][0]
            job_details = self.dataset_populator.get_job_details(job["id"], full=True).json()
            assert job_details["state"] == "skipped"
            assert job_details["copied_from_job_id"]

    def test_run_workflow_use_cached_job_format_source_pick_param(self):
        wf = """class: GalaxyWorkflow
inputs: []
steps:
  create_2:
    tool_id: create_2
  cat_data_and_sleep:
    # cat_data_and_sleep has format_source
    tool_id: cat_data_and_sleep
    in:
      input1: create_2/out_file1
    when: $(false)
  pick_value:
    tool_id: pick_value
    tool_state:
      style_cond:
        pick_style: first
        type_cond:
          param_type: data
          pick_from:
          - __index__: 0
            value:
              __class__: RuntimeValue
          - __index__: 1
            value:
              __class__: RuntimeValue
    in:
      style_cond|type_cond|pick_from_0|value:
        source: cat_data_and_sleep/out_file1
      style_cond|type_cond|pick_from_1|value:
        source: create_2/out_file2
  """
        with self.dataset_populator.test_history() as history_id:
            # Run once without cache
            summary = self._run_workflow(wf, history_id=history_id, copy_inputs_to_history=True, wait=True)
            # Run again, now with cache
            summary = self._run_workflow(
                wf,
                history_id=history_id,
                use_cached_job=True,
                copy_inputs_to_history=True,
            )
            invocation_details = self.workflow_populator.get_invocation(summary.invocation_id, step_details=True)
            conditional_step = invocation_details["steps"][1]
            job_details = self.dataset_populator.get_job_details(conditional_step["jobs"][0]["id"], full=True).json()
            assert job_details["state"] == "skipped"
            assert job_details["copied_from_job_id"]
            hda_id = job_details["outputs"]["out_file1"]["id"]
            hda = self.dataset_populator.get_history_dataset_details(
                history_id=job_details["history_id"], content_id=hda_id
            )
            assert hda["extension"] == "expression.json"
            pick_value_step = invocation_details["steps"][2]
            pick_value_details = self.dataset_populator.get_job_details(
                pick_value_step["jobs"][0]["id"], full=True
            ).json()
            assert pick_value_details["state"] == "ok"
            pick_value_hda_id = pick_value_details["outputs"]["data_param"]["id"]
            pick_value_hda = self.dataset_populator.get_history_dataset_details(
                history_id=job_details["history_id"], content_id=pick_value_hda_id
            )
            assert pick_value_hda["extension"] == "txt"
            assert (
                self.dataset_populator.get_history_dataset_content(
                    history_id=summary.history_id, content_id=pick_value_hda_id
                ).strip()
                == "2"
            )

    def test_run_workflow_use_cached_job_implicit_conversion_send_to_new_history(self):
        wf = """class: GalaxyWorkflow
inputs:
  fastq_input:
    type: data
steps:
  grep:
    # Grep1 requires fastqsanger, so fastqsanger.gz will be implicitly converted
    tool_id: Grep1
    in:
      input: fastq_input
"""
        with self.dataset_populator.test_history() as history_id:
            # Create a fastqsanger.gz dataset
            compressed_path = self.test_data_resolver.get_filename("1.fastqsanger.gz")
            with open(compressed_path, "rb") as fh:
                dataset = self.dataset_populator.new_dataset(
                    history_id, content=fh, file_type="fastqsanger.gz", wait=True
                )

            # Upload workflow
            workflow_id = self.workflow_populator.upload_yaml_workflow(wf)

            # Run workflow first time
            workflow_request: dict[str, Any] = {
                "inputs": json.dumps({"fastq_input": self._ds_entry(dataset)}),
                "history": f"hist_id={history_id}",
                "inputs_by": "name",
            }
            first_invocation_summary = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request
            ).json()
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=first_invocation_summary["history_id"],
                workflow_id=workflow_id,
                invocation_id=first_invocation_summary["id"],
                assert_ok=True,
            )
            first_invocation = self.workflow_populator.get_invocation(first_invocation_summary["id"], step_details=True)
            first_job_id = first_invocation["steps"][1]["jobs"][0]["id"]
            first_job_details = self.dataset_populator.get_job_details(first_job_id, full=True).json()
            assert first_job_details["state"] == "ok"
            assert not first_job_details["copied_from_job_id"]

            # Verify implicit conversion happened (input to Grep1 should be fastqsanger, not fastqsanger.gz)
            grep_input_id = first_job_details["inputs"]["input"]["id"]
            grep_input = self.dataset_populator.get_history_dataset_details(
                history_id=first_job_details["history_id"], content_id=grep_input_id
            )
            assert grep_input["extension"] == "fastqsanger", "Expected implicit conversion to fastqsanger"
            assert grep_input_id != dataset["id"], "Input should be implicitly converted dataset"

            # Run workflow second time with use_cached_job and new_history_name
            # Remove history parameter since we're specifying new_history_name
            workflow_request.pop("history", None)
            workflow_request["use_cached_job"] = True
            workflow_request["new_history_name"] = self.dataset_populator.get_random_name()
            second_invocation_response = self.workflow_populator.invoke_workflow(workflow_id, request=workflow_request)
            second_invocation_summary = second_invocation_response.json()
            second_history_id = second_invocation_summary["history_id"]
            # Wait for the workflow to complete
            self.workflow_populator.wait_for_invocation_and_jobs(
                history_id=second_history_id,
                workflow_id=workflow_id,
                invocation_id=second_invocation_summary["id"],
                assert_ok=True,
            )
            second_invocation = self.workflow_populator.get_invocation(
                second_invocation_summary["id"], step_details=True
            )
            second_job_id = second_invocation["steps"][1]["jobs"][0]["id"]
            second_job_details = self.dataset_populator.get_job_details(second_job_id, full=True).json()

            # Verify job was cached
            assert second_job_details["state"] == "ok"
            assert second_job_details["copied_from_job_id"] == first_job_id, "Second job should be cached from first"

            # Verify the second invocation is in a different history
            assert (
                second_job_details["history_id"] != first_job_details["history_id"]
            ), "Second invocation should be in a new history"

            # Verify implicit conversion dataset was copied to the new history
            cached_grep_input_id = second_job_details["inputs"]["input"]["id"]
            cached_grep_input = self.dataset_populator.get_history_dataset_details(
                history_id=second_job_details["history_id"], content_id=cached_grep_input_id
            )
            assert cached_grep_input["extension"] == "fastqsanger"
            # The implicitly converted dataset should have a different HDA ID but same underlying dataset
            assert (
                cached_grep_input_id != grep_input_id
            ), "Cached run should have copied the implicitly converted dataset to the new history"

    @skip_without_tool("__SAMPLE_SHEET_TO_TABULAR__")
    def test_run_workflow_use_cached_job_with_sample_sheet(self):
        """Test that use_cached_job works correctly with sample sheet collections.

        Uses sample_sheet_to_tabular tool which actually consumes the sample sheet
        collection and its metadata, rather than just mapping over it.
        """
        wf = """class: GalaxyWorkflow
inputs:
  sample_sheet_input:
    type: collection
    collection_type: sample_sheet
steps:
  sample_sheet_to_tabular:
    tool_id: __SAMPLE_SHEET_TO_TABULAR__
    in:
      input: sample_sheet_input
"""
        with self.dataset_populator.test_history() as history_id:
            # Create a sample sheet collection
            contents = [
                ("sample1", "1 2 3"),
                ("sample2", "4 5 6"),
            ]
            sample_sheet_identifiers = self.dataset_collection_populator.list_identifiers(history_id, contents)
            payload = dict(
                name="test sample sheet",
                instance_type="history",
                history_id=history_id,
                element_identifiers=sample_sheet_identifiers,
                collection_type="sample_sheet",
                column_definitions=[
                    {"type": "int", "name": "replicate", "default_value": 0, "optional": False},
                    {"type": "string", "name": "treatment", "default_value": "control", "optional": False},
                ],
                rows={"sample1": [1, "treatment"], "sample2": [2, "control"]},
            )
            create_response = self._post("dataset_collections", payload, json=True)
            self._assert_status_code_is(create_response, 200)
            sample_sheet_hdca = create_response.json()

            # Upload workflow
            workflow_id = self.workflow_populator.upload_yaml_workflow(
                name="Sample Sheet Cached Job Test", yaml_content=wf
            )

            # First invocation - run without cache
            workflow_request: dict[str, Any] = {
                "inputs": json.dumps({"sample_sheet_input": {"src": "hdca", "id": sample_sheet_hdca["id"]}}),
                "history": f"hist_id={history_id}",
                "inputs_by": "name",
            }
            first_invocation_summary = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request
            ).json()
            first_invocation = self.workflow_populator.get_invocation(first_invocation_summary["id"], step_details=True)
            first_job_id = first_invocation["steps"][1]["jobs"][0]["id"]

            # Verify first invocation job completed successfully
            first_job_details = self.dataset_populator.get_job_details(first_job_id, full=True).json()
            assert first_job_details["state"] == "ok"
            assert not first_job_details["copied_from_job_id"]

            # Second invocation - run with cached jobs
            workflow_request["use_cached_job"] = True
            second_invocation_summary = self.workflow_populator.invoke_workflow_and_wait(
                workflow_id, request=workflow_request
            ).json()
            second_invocation = self.workflow_populator.get_invocation(
                second_invocation_summary["id"], step_details=True
            )
            second_job_id = second_invocation["steps"][1]["jobs"][0]["id"]

            # Verify second invocation used cached job
            second_job_details = self.dataset_populator.get_job_details(second_job_id, full=True).json()
            assert second_job_details["state"] == "ok"
            assert (
                second_job_details["copied_from_job_id"] == first_job_id
            ), "Job should be cached from first invocation"
