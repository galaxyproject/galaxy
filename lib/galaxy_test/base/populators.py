"""Abstractions used by the Galaxy testing frameworks for interacting with the Galaxy API.

These abstractions are geared toward testing use cases and populating fixtures.
For a more general framework for working with the Galaxy API checkout `bioblend
<https://github.com/galaxyproject/bioblend>`__.

The populators are broken into different categories of data one might want to populate
and work with (datasets, histories, libraries, and workflows). Within each populator
type abstract classes describe high-level functionality that depend on abstract
HTTP verbs executions (e.g. methods for executing GET, POST, DELETE). The abstract
classes are :class:`galaxy_test.base.populators.BaseDatasetPopulator`,
:class:`galaxy_test.base.populators.BaseWorkflowPopulator`, and
:class:`galaxy_test.base.populators.BaseDatasetCollectionPopulator`.

There are a few different concrete ways to supply these low-level verb executions.
For instance :class:`galaxy_test.base.populators.DatasetPopulator` implements the abstract
:class:`galaxy_test.base.populators.BaseDatasetPopulator` by leveraging a galaxy interactor
:class:`galaxy.tool_util.interactor.GalaxyInteractorApi`. It is non-intuitive
that the Galaxy testing framework uses the tool testing code inside Galaxy's code
base for a lot of heavy lifting. This is due to the API testing framework organically
growing from the tool testing framework that predated it and then the tool testing
framework being extracted for re-use in `Planemo <https://github.com/galaxyproject/planemo>`__, etc..

These other two concrete implementation of the populators are much more
direct and intuitive. :class:`galaxy_test.base.populators.GiDatasetPopulator`, et. al.
are populators built based on Bioblend ``gi`` objects to build URLs and describe
API keys. :class:`galaxy_test.selenium.framework.SeleniumSessionDatasetPopulator`,
et al. are populators built based on Selenium sessions to leverage Galaxy cookies
for auth for instance.

All three of these implementations are now effectively light wrappers around
`requests <https://requests.readthedocs.io/>`__. Not leveraging requests directly
is a bit ugly and this ugliness again stems from these organically growing from a
framework that originally didn't use requests at all.

API tests and Selenium tests routinely use requests directly and that is totally fine,
requests should just be filtered through the verb abstractions if that functionality
is then added to populators to be shared across tests or across testing frameworks.
"""

import base64
import contextlib
import hashlib
import json
import os
import tarfile
import tempfile
import time
import unittest
import urllib.parse
from abc import (
    ABCMeta,
    abstractmethod,
)
from collections.abc import (
    Callable,
    Generator,
)
from functools import wraps
from io import StringIO
from operator import itemgetter
from typing import (
    Any,
    cast,
    Literal,
    NamedTuple,
    Self,
    Union,
)
from uuid import UUID

import cwltest.compare
import requests
import yaml
from bioblend.galaxyclient import GalaxyClient
from gxformat2 import python_to_workflow
from gxformat2.yaml import ordered_load
from pydantic import (
    BaseModel,
    UUID4,
)
from requests import Response
from rocrate.rocrate import ROCrate
from typing_extensions import (
    TypedDict,
)

from galaxy.schema.fetch_data import (
    CreateDataLandingPayload,
    CreateFileLandingPayload,
)
from galaxy.schema.schema import (
    CreateToolLandingRequestPayload,
    CreateWorkflowLandingRequestPayload,
    ToolLandingRequest,
    WorkflowLandingRequest,
)
from galaxy.tool_util.client.staging import (
    InteractorStaging,
    workflow_input_kinds,
    workflow_input_models,
)
from galaxy.tool_util.cwl.util import (
    download_output,
    GalaxyOutput,
    guess_artifact_type,
    invocation_to_output,
    output_to_cwl_json,
    tool_response_to_output,
)
from galaxy.tool_util.verify.test_data import TestDataResolver
from galaxy.tool_util.verify.wait import (
    timeout_type,
    TimeoutAssertionError,
    wait_on as tool_util_wait_on,
)
from galaxy.tool_util_models import UserToolSource
from galaxy.tool_util_models.dynamic_tool_models import DynamicUnprivilegedToolCreatePayload
from galaxy.tool_util_models.parameters import ToolParameterBundle
from galaxy.tool_util_models.sample_sheet import SampleSheetColumnDefinitions
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    galaxy_root_path,
    UNKNOWN,
)
from galaxy.util.path import StrPath
from galaxy.util.resources import resource_string
from galaxy.util.unittest_utils import skip_if_toolshed_down as skip_if_toolshed_down  # noqa: F401 - re-exported
from galaxy.util.unittest_utils.test_http_server import TestHttpServer
from galaxy_test.base.decorators import (
    has_requirement,
    using_requirement,
)
from galaxy_test.base.json_schema_utils import JsonSchemaValidator
from . import api_asserts
from .api import (
    AnonymousGalaxyInteractor,
    ApiTestInteractor,
    HasAnonymousGalaxyInteractor,
)
from .api_util import random_name
from .env import REQUIRE_ALL_NEEDED_TOOLS

FILE_URL = "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
FILE_MD5 = "37b59762b59fff860460522d271bc111"


def local_file_url(test_http_server: TestHttpServer) -> str:
    """Local stand-in for ``FILE_URL``, serving the same test-data/4.bed contents."""
    return test_http_server.get_url(remote_url=FILE_URL, file_path="test-data/4.bed")


CWL_TOOL_DIRECTORY = os.path.join(galaxy_root_path, "test", "functional", "tools", "cwl_tools")

# Simple workflow that takes an input and call cat wrapper on it.
workflow_str = resource_string(__name__, "data/test_workflow_1.ga")
# Simple workflow that takes an input and filters with random lines twice in a
# row - first grabbing 8 lines at random and then 6.
workflow_random_x2_str = resource_string(__name__, "data/test_workflow_2.ga")
# example of user defined tool
TOOL_WITH_SHELL_COMMAND = {
    "id": "basecommand",
    "name": "Base command tool",
    "class": "GalaxyUserTool",
    "container": "busybox",
    "version": "1.0.0",
    "shell_command": "cat '$(inputs.input.path)' > output.fastq",
    "inputs": [
        {
            "type": "data",
            "name": "input",
            "format": "txt",
        }
    ],
    "outputs": [
        {
            "type": "data",
            "from_work_dir": "output.fastq",
            "name": "output",
        }
    ],
}
TOOL_WITH_ELEMENT_IDENTIFIER: dict[str, Any] = {
    **TOOL_WITH_SHELL_COMMAND,
    "shell_command": "echo '$(inputs.input.element_identifier)' > output.fastq",
}

DEFAULT_TIMEOUT = 60  # Secs to wait for state to turn ok

SKIP_FLAKEY_TESTS_ON_ERROR = os.environ.get("GALAXY_TEST_SKIP_FLAKEY_TESTS_ON_ERROR", None)
INPUT_FORMAT_T = Literal["legacy", "21.01", "request"]

PRIVATE_ROLE_TYPE = "private"

HistoryContentsType = Literal["dataset_collections", "datasets"]


def flakey(method):
    @wraps(method)
    def wrapped_method(*args, **kwargs):
        try:
            method(*args, **kwargs)
        except unittest.SkipTest:
            raise
        except Exception:
            if SKIP_FLAKEY_TESTS_ON_ERROR:
                raise unittest.SkipTest("Error encountered during test marked as @flakey.")
            else:
                raise

    return wrapped_method


def get_tool_ids(interactor: AnonymousGalaxyInteractor):
    index = interactor.get("tools", data=dict(in_panel=False))
    api_asserts.assert_status_code_is_ok(index, "Failed to fetch toolbox for target Galaxy.")
    tools = index.json()
    # In panels by default, so flatten out sections...
    tool_ids = [itemgetter("id")(_) for _ in tools]
    return tool_ids


def skip_without_tool(tool_id: str):
    """Decorate an API test method as requiring a specific tool.

    Have test framework skip the test case if the tool is unavailable.
    """

    def method_wrapper(method):

        @wraps(method)
        def wrapped_method(api_test_case, *args, **kwargs):
            check_missing_tool(tool_id not in get_tool_ids(api_test_case.anonymous_galaxy_interactor))
            return method(api_test_case, *args, **kwargs)

        return wrapped_method

    return method_wrapper


def skip_without_agents(method):
    @wraps(method)
    def wrapped_method(api_test_case, *args, **kwd):
        interactor = api_test_case.anonymous_galaxy_interactor
        resp = interactor.get("configuration")
        api_asserts.assert_status_code_is_ok(resp)
        if not resp.json().get("llm_api_configured", False):
            raise unittest.SkipTest("Agents not available")
        return method(api_test_case, *args, **kwd)

    return wrapped_method


def skip_without_asgi(method):
    @wraps(method)
    def wrapped_method(api_test_case: HasAnonymousGalaxyInteractor, *args, **kwd):
        interactor = api_test_case.anonymous_galaxy_interactor
        config_response = interactor.get("configuration")
        api_asserts.assert_status_code_is_ok(config_response, "Failed to fetch configuration for target Galaxy.")
        config = config_response.json()
        asgi_enabled = config.get("asgi_enabled", False)
        if not asgi_enabled:
            raise unittest.SkipTest("ASGI not enabled, skipping test")
        return method(api_test_case, *args, **kwd)

    return wrapped_method


def skip_without_datatype(extension: str):
    """Decorate an API test method as requiring a specific datatype.

    Have test framework skip the test case if the datatype is unavailable.
    """

    def has_datatype(api_test_case: HasAnonymousGalaxyInteractor):
        interactor = api_test_case.anonymous_galaxy_interactor
        index_response = interactor.get("datatypes", anon=True)
        api_asserts.assert_status_code_is_ok(index_response, "Failed to fetch datatypes for target Galaxy.")
        datatypes = index_response.json()
        assert isinstance(datatypes, list)
        return extension in datatypes

    def method_wrapper(method):
        @wraps(method)
        def wrapped_method(api_test_case, *args, **kwargs):
            _raise_skip_if(not has_datatype(api_test_case))
            method(api_test_case, *args, **kwargs)

        return wrapped_method

    return method_wrapper


def skip_without_visualization_plugin(plugin_name: str):
    def has_plugin(api_test_case: HasAnonymousGalaxyInteractor):
        interactor = api_test_case.anonymous_galaxy_interactor
        index_response = interactor.get("plugins", anon=True)
        api_asserts.assert_status_code_is_ok(index_response, "Failed to fetch visualizations for target Galaxy.")
        plugins = index_response.json()
        assert isinstance(plugins, list)
        return plugin_name in [p["name"] for p in plugins]

    def method_wrapper(method):
        @wraps(method)
        def wrapped_method(api_test_case, *args, **kwargs):
            _raise_skip_if(not has_plugin(api_test_case))
            method(api_test_case, *args, **kwargs)

        return wrapped_method

    return method_wrapper


def summarize_instance_history_on_error(method):
    @wraps(method)
    def wrapped_method(api_test_case, *args, **kwds):
        try:
            method(api_test_case, *args, **kwds)
        except Exception:
            api_test_case.dataset_populator._summarize_history(api_test_case.history_id)
            raise

    return wrapped_method


def _raise_skip_if(check, *args):
    if check:
        raise unittest.SkipTest(*args)


def check_missing_tool(check):
    if check:
        if REQUIRE_ALL_NEEDED_TOOLS:
            raise AssertionError("Test requires a missing tool and GALAXY_TEST_REQUIRE_ALL_NEEDED_TOOLS is enabled")
        else:
            raise unittest.SkipTest(
                "Missing tool required to run test, skipping. If this is not intended, ensure GALAXY_TEST_TOOL_CONF if set contains the required tool_conf.xml target and the tool properly parses and loads in Galaxy's test configuration"
            )


def conformance_tests_gen(directory, filename="conformance_tests.yaml"):
    conformance_tests_path = os.path.join(directory, filename)
    with open(conformance_tests_path) as f:
        conformance_tests = yaml.safe_load(f)

    for conformance_test in conformance_tests:
        if "$import" in conformance_test:
            import_dir, import_filename = os.path.split(conformance_test["$import"])
            yield from conformance_tests_gen(os.path.join(directory, import_dir), import_filename)
        else:
            conformance_test["directory"] = directory
            yield conformance_test


class CwlRun:
    def __init__(self, dataset_populator, history_id):
        self.dataset_populator = dataset_populator
        self.history_id = history_id

    @abstractmethod
    def _output_name_to_object(self, output_name) -> GalaxyOutput:
        """
        Convert the name of a run output to a GalaxyOutput object.
        """

    def get_output_as_object(self, output_name, download_folder=None):
        galaxy_output = self._output_name_to_object(output_name)

        def get_metadata(history_content_type, content_id):
            if history_content_type == "raw_value":
                return {}
            elif history_content_type == "dataset":
                return self.dataset_populator.get_history_dataset_details(self.history_id, dataset_id=content_id)
            else:
                assert history_content_type == "dataset_collection"
                # Don't wait - we've already done that, history might be "new"
                return self.dataset_populator.get_history_collection_details(
                    self.history_id, content_id=content_id, wait=False
                )

        def get_dataset(dataset_details, filename=None):
            content = self.dataset_populator.get_history_dataset_content(
                self.history_id, dataset_id=dataset_details["id"], type="content", filename=filename
            )
            if filename is None:
                basename = dataset_details.get("created_from_basename")
                if not basename:
                    basename = dataset_details.get("name")
            else:
                basename = os.path.basename(filename)
            return {"content": content, "basename": basename}

        def get_extra_files(dataset_details):
            return self.dataset_populator.get_history_dataset_extra_files(
                self.history_id, dataset_id=dataset_details["id"]
            )

        output = output_to_cwl_json(
            galaxy_output,
            get_metadata,
            get_dataset,
            get_extra_files,
            pseudo_location=True,
        )
        if download_folder:
            if isinstance(output, dict) and "basename" in output:
                download_path = os.path.join(download_folder, output["basename"])
                download_output(galaxy_output, get_metadata, get_dataset, get_extra_files, download_path)
                output["path"] = download_path
                output["location"] = f"file://{download_path}"
        return output

    @abstractmethod
    def wait(self):
        """
        Wait for the completion of the job(s) generated by this run.
        """


class CwlToolRun(CwlRun):
    def __init__(self, dataset_populator, history_id, run_response):
        super().__init__(dataset_populator, history_id)
        self.run_response = run_response

    @property
    def job_id(self):
        return self.run_response.json()["jobs"][0]["id"]

    def _output_name_to_object(self, output_name):
        return tool_response_to_output(self.run_response.json(), self.history_id, output_name)

    def wait(self):
        self.dataset_populator.wait_for_job(self.job_id, assert_ok=True)


class CwlWorkflowRun(CwlRun):
    def __init__(self, dataset_populator, workflow_populator, history_id, workflow_id, invocation_id):
        super().__init__(dataset_populator, history_id)
        self.workflow_populator = workflow_populator
        self.workflow_id = workflow_id
        self.invocation_id = invocation_id

    def _output_name_to_object(self, output_name):
        invocation_response = self.dataset_populator._get(f"invocations/{self.invocation_id}")
        api_asserts.assert_status_code_is(invocation_response, 200)
        invocation = invocation_response.json()
        return invocation_to_output(invocation, self.history_id, output_name)

    def wait(self):
        self.workflow_populator.wait_for_invocation_and_jobs(self.history_id, self.workflow_id, self.invocation_id)


class BasePopulator(metaclass=ABCMeta):
    galaxy_interactor: ApiTestInteractor

    @abstractmethod
    def _post(
        self, route, data=None, files=None, headers=None, admin=False, json: bool = False, anon: bool = False
    ) -> Response:
        """POST data to target Galaxy instance on specified route."""

    @abstractmethod
    def _put(self, route, data=None, headers=None, admin=False, json: bool = False) -> Response:
        """PUT data to target Galaxy instance on specified route."""

    @abstractmethod
    def _get(self, route, data=None, headers=None, admin=False) -> Response:
        """GET data from target Galaxy instance on specified route."""

    @abstractmethod
    def _delete(self, route, data=None, headers=None, admin=False, json: bool = False) -> Response:
        """DELETE against target Galaxy instance on specified route."""

    def _get_to_tempfile(self, route, suffix=None, **kwd) -> str:
        """Perform a _get and store the result in a tempfile."""
        get_response = self._get(route, **kwd)
        get_response.raise_for_status()
        return self._get_response_to_tempfile(get_response)

    def _get_response_to_tempfile(self, response, suffix=None) -> str:
        temp_file = tempfile.NamedTemporaryFile("wb", delete=False, suffix=suffix)
        temp_file.write(response.content)
        temp_file.flush()
        return temp_file.name

    def get_sharing_status(self, api_name: str, resource_id: str) -> dict[str, Any]:
        """Sharing status of a shareable resource (e.g. ``pages``, ``histories``, ``workflows``)."""
        response = self._get(f"{api_name}/{resource_id}/sharing")
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def wait_for_published(self, api_name: str, resource_id: str) -> dict[str, Any]:
        """Wait for a shareable resource to be published and return its sharing status."""

        def published() -> dict[str, Any] | None:
            sharing_status = self.get_sharing_status(api_name, resource_id)
            return sharing_status if sharing_status["published"] else None

        return wait_on(published, f"{api_name} {resource_id} to be published")


class BaseDatasetPopulator(BasePopulator):
    """Abstract description of API operations optimized for testing
    Galaxy - implementations must implement _get, _post and _delete.
    """

    def new_dataset(
        self,
        history_id: str,
        content=None,
        wait: bool = False,
        fetch_data=True,
        to_posix_lines=True,
        auto_decompress=True,
        **kwds,
    ) -> dict[str, Any]:
        """Create a new history dataset instance (HDA).

        :returns: a dictionary describing the new HDA
        """
        run_response = self.new_dataset_request(
            history_id,
            content=content,
            wait=wait,
            fetch_data=fetch_data,
            to_posix_lines=to_posix_lines,
            auto_decompress=auto_decompress,
            **kwds,
        )
        assert run_response.status_code == 200, f"Failed to create new dataset with response: {run_response.text}"
        if fetch_data and wait:
            return self.get_history_dataset_details_raw(
                history_id=history_id, dataset_id=run_response.json()["outputs"][0]["id"]
            ).json()
        return run_response.json()["outputs"][0]

    def new_dataset_request(
        self, history_id: str, content=None, wait: bool = False, fetch_data=True, **kwds
    ) -> Response:
        """Lower-level dataset creation that returns the upload tool response object."""
        if content is None and "ftp_files" not in kwds:
            content = "TestData123"
        if not fetch_data:
            payload = self.upload_payload(history_id, content=content, **kwds)
            run_response = self.tools_post(payload)
        else:
            payload = self.fetch_payload(history_id, content=content, **kwds)
            fetch_kwds = dict(wait=wait)
            if "assert_ok" in kwds:
                fetch_kwds["assert_ok"] = kwds["assert_ok"]
            run_response = self.fetch(payload, **fetch_kwds)
        if wait:
            self.wait_for_tool_run(history_id, run_response, assert_ok=kwds.get("assert_ok", True))
        return run_response

    def new_bam_dataset(self, history_id: str, test_data_resolver):
        return self.new_dataset_from_test_data(history_id, test_data_resolver, "1.bam", "bam")

    def new_dataset_from_test_data(self, history_id: str, test_data_resolver, filename: str, file_type: str, **kwds):
        with open(test_data_resolver.get_filename(filename), "rb") as content:
            return self.new_dataset(history_id, content=content, file_type=file_type, wait=True, **kwds)

    def new_directory_dataset(
        self, test_data_resolver: TestDataResolver, history_id: str, directory: str, format: str = "directory"
    ):
        directory_path = test_data_resolver.get_filename(directory)
        assert os.path.isdir(directory_path)

        with tempfile.NamedTemporaryFile(delete=False) as tmp, tarfile.open(fileobj=tmp, mode="w:") as tf:
            tf.add(directory_path, ".")

        with open(tmp.name, "rb") as tar_f:
            destination = {"type": "hdas"}
            targets = [
                {
                    "destination": destination,
                    "items": [
                        {
                            "src": "pasted",
                            "paste_content": "",
                            "ext": format,
                            "extra_files": {
                                "items_from": "archive",
                                "src": "files",
                                # Prevent Galaxy from checking for a single file in
                                # a directory and re-interpreting the archive
                                "fuzzy_root": False,
                            },
                        }
                    ],
                }
            ]
            payload = {"history_id": history_id, "targets": targets, "__files": {"files_0|file_data": tar_f}}
            fetch_response = self.fetch(payload)
        assert fetch_response.status_code == 200, fetch_response.content
        outputs = fetch_response.json()["outputs"]
        assert len(outputs) == 1
        return outputs[0]

    def fetch(
        self,
        payload: dict,
        assert_ok: bool = True,
        timeout: timeout_type = DEFAULT_TIMEOUT,
        wait: bool | None = None,
    ):
        tool_response = self._post("tools/fetch", data=payload, json=True)
        if wait is None:
            wait = assert_ok
        if wait:
            job = self.check_run(tool_response)
            self.wait_for_job(job["id"], timeout=timeout)
            if assert_ok:
                job = tool_response.json()["jobs"][0]
                details = self.get_job_details(job["id"]).json()
                assert details["state"] == "ok", details

        return tool_response

    def fetch_hdas(self, history_id: str, items: list[dict[str, Any]], wait: bool = True) -> list[dict[str, Any]]:
        destination = {"type": "hdas"}
        targets = [
            {
                "destination": destination,
                "items": items,
            }
        ]
        payload = {
            "history_id": history_id,
            "targets": targets,
        }
        fetch_response = self.fetch(payload, wait=wait)
        api_asserts.assert_status_code_is(fetch_response, 200)
        outputs = fetch_response.json()["outputs"]
        return outputs

    def fetch_hda(self, history_id: str, item: dict[str, Any], wait: bool = True) -> dict[str, Any]:
        hdas = self.fetch_hdas(history_id, [item], wait=wait)
        assert len(hdas) == 1
        return hdas[0]

    def create_deferred_hda(self, history_id: str, uri: str, ext: str | None = None) -> dict[str, Any]:
        item = {
            "src": "url",
            "url": uri,
            "deferred": True,
        }
        if ext:
            item["ext"] = ext
        output = self.fetch_hda(history_id, item)
        details = self.get_history_dataset_details(history_id, dataset=output)
        return details

    def create_deferred_hda_with_hash(self, history_id: str, content: str) -> dict[str, Any]:
        url = f"base64://{base64.b64encode(content.encode()).decode()}"
        hashes = [{"hash_function": "SHA-1", "hash_value": hashlib.sha1(content.encode()).hexdigest()}]
        item = {
            "ext": "txt",
            "src": "url",
            "url": url,
            "hashes": hashes,
            "deferred": True,
        }
        output = self.fetch_hda(history_id, item)
        details = self.get_history_dataset_details(history_id, dataset=output)
        return details

    def export_dataset_to_remote_file(self, history_id: str, content: str, name: str, target_uri: str):
        dataset = self.new_dataset(history_id, content=content, wait=True, name=name)
        infile = {"src": "hda", "id": dataset["id"]}
        inputs = {
            "d_uri": target_uri,
            "export_type|export_type_selector": "datasets_named",
            "export_type|datasets_0|infile": infile,
            "export_type|datasets_0|name": name,
        }
        response = self.run_tool("export_remote", inputs, history_id)
        self.wait_for_job(response["jobs"][0]["id"], assert_ok=True)
        return f"{target_uri}/{name}"

    def tag_dataset(self, history_id, hda_id, tags, raise_on_error=True):
        url = f"histories/{history_id}/contents/{hda_id}"
        response = self._put(url, {"tags": tags}, json=True)
        if raise_on_error:
            response.raise_for_status()
        return response.json()

    def create_from_store_raw(self, payload: dict[str, Any]) -> Response:
        create_response = self._post("histories/from_store", payload, json=True)
        return create_response

    def create_from_store_raw_async(self, payload: dict[str, Any]) -> Response:
        create_response = self._post("histories/from_store_async", payload, json=True)
        return create_response

    def create_from_store(
        self,
        store_dict: dict[str, Any] | None = None,
        store_path: str | None = None,
        model_store_format: str | None = None,
    ) -> dict[str, Any]:
        payload = _store_payload(store_dict=store_dict, store_path=store_path, model_store_format=model_store_format)
        create_response = self.create_from_store_raw(payload)
        api_asserts.assert_status_code_is_ok(create_response)
        return create_response.json()

    def create_from_store_async(
        self,
        store_dict: dict[str, Any] | None = None,
        store_path: str | None = None,
        model_store_format: str | None = None,
    ) -> dict[str, Any]:
        payload = _store_payload(store_dict=store_dict, store_path=store_path, model_store_format=model_store_format)
        create_response = self.create_from_store_raw_async(payload)
        create_response.raise_for_status()
        return create_response.json()

    def create_contents_from_store_raw(self, history_id: str, payload: dict[str, Any]) -> Response:
        create_response = self._post(f"histories/{history_id}/contents_from_store", payload, json=True)
        return create_response

    def create_contents_from_store(
        self,
        history_id: str,
        store_dict: dict[str, Any] | None = None,
        store_path: str | None = None,
        discarded_data: str | None = None,
    ) -> list[dict[str, Any]]:
        if store_dict is not None:
            assert isinstance(store_dict, dict)
        if store_path is not None:
            assert isinstance(store_path, str)
        payload = _store_payload(store_dict=store_dict, store_path=store_path)
        if discarded_data is not None:
            payload["discarded_data"] = discarded_data
        create_response = self.create_contents_from_store_raw(history_id, payload)
        create_response.raise_for_status()
        return create_response.json()

    def download_contents_to_store(self, history_id: str, history_content: dict[str, Any], extension=".tgz") -> str:
        url = f"histories/{history_id}/contents/{history_content['history_content_type']}s/{history_content['id']}/prepare_store_download"
        download_response = self._post(url, dict(include_files=False, model_store_format=extension), json=True)
        storage_request_id = self.assert_download_request_ok(download_response)
        self.wait_for_download_ready(storage_request_id)
        return self._get_to_tempfile(f"short_term_storage/{storage_request_id}")

    def reupload_contents(self, history_content: dict[str, Any]):
        history_id = history_content["history_id"]
        temp_tar = self.download_contents_to_store(history_id, history_content, "tgz")
        with tarfile.open(name=temp_tar) as tf:
            assert "datasets_attrs.txt" in tf.getnames()
        new_history_id = self.new_history()
        as_list = self.create_contents_from_store(
            new_history_id,
            store_path=temp_tar,
        )
        return new_history_id, as_list

    def wait_for_tool_run(
        self,
        history_id: str,
        run_response: Response,
        timeout: timeout_type = DEFAULT_TIMEOUT,
        assert_ok: bool = True,
    ):
        job = self.check_run(run_response)
        self.wait_for_job(job["id"], timeout=timeout)
        self.wait_for_history(history_id, assert_ok=assert_ok, timeout=timeout)
        return run_response

    def check_run(self, run_response: Response) -> dict:
        run = None
        try:
            run = run_response.json()
            run_response.raise_for_status()
        except Exception:
            if run and run["err_msg"]:
                raise Exception(run["err_msg"])
            raise
        job = run["jobs"][0]
        return job

    def wait_for_history(
        self, history_id: str, assert_ok: bool = False, timeout: timeout_type = DEFAULT_TIMEOUT
    ) -> str:
        try:
            return wait_on_state(
                lambda: self.get_history_raw(history_id), desc="history state", assert_ok=assert_ok, timeout=timeout
            )
        except AssertionError:
            self._summarize_history(history_id)
            raise

    def wait_for_history_jobs(self, history_id: str, assert_ok: bool = False, timeout: timeout_type = DEFAULT_TIMEOUT):
        def has_active_jobs():
            active_jobs = self.active_history_jobs(history_id)
            if len(active_jobs) == 0:
                return True
            else:
                return None

        try:
            wait_on(has_active_jobs, "active jobs", timeout=timeout)
        except TimeoutAssertionError as e:
            jobs = self.history_jobs(history_id)
            message = f"Failed waiting on active jobs to complete, current jobs are [{jobs}]. {e}"
            raise TimeoutAssertionError(message)

        if assert_ok:
            for job in self.history_jobs(history_id=history_id):
                assert job["state"] in ("ok", "skipped"), f"Job {job} not in expected state"

    def wait_for_jobs(
        self,
        jobs: list[dict] | list[str],
        assert_ok: bool = False,
        timeout: timeout_type = DEFAULT_TIMEOUT,
        ok_states=None,
    ):
        for job in jobs:
            if isinstance(job, dict):
                job_id = job["id"]
            else:
                job_id = job
            self.wait_for_job(job_id, assert_ok=assert_ok, timeout=timeout, ok_states=ok_states)

    def wait_for_job(
        self, job_id: str, assert_ok: bool = False, timeout: timeout_type = DEFAULT_TIMEOUT, ok_states=None
    ):
        return wait_on_state(
            lambda: self.get_job_details(job_id, full=True),
            desc="job state",
            assert_ok=assert_ok,
            timeout=timeout,
            ok_states=ok_states,
        )

    def get_job_details(self, job_id: str, full: bool = False) -> Response:
        return self._get(f"jobs/{job_id}", {"full": full})

    def job_outputs(self, job_id: str) -> list[dict[str, Any]]:
        outputs = self._get(f"jobs/{job_id}/outputs")
        outputs.raise_for_status()
        return outputs.json()

    def compute_hash(
        self,
        dataset_id: str,
        hash_function: str | None = "MD5",
        extra_files_path: str | None = None,
        wait: bool = True,
    ) -> Response:
        data: dict[str, Any] = {}
        if hash_function:
            data["hash_function"] = hash_function
        if extra_files_path:
            data["extra_files_path"] = extra_files_path
        put_response = self._put(f"datasets/{dataset_id}/hash", data, json=True)
        api_asserts.assert_status_code_is_ok(put_response)
        if wait:
            self.wait_on_task(put_response)
        return put_response

    def cancel_history_jobs(self, history_id: str, wait=True) -> None:
        active_jobs = self.active_history_jobs(history_id)
        for active_job in active_jobs:
            self.cancel_job(active_job["id"])

    def history_jobs(self, history_id: str) -> list[dict[str, Any]]:
        query_params = {"history_id": history_id, "order_by": "create_time"}
        jobs_response = self._get("jobs", query_params)
        assert jobs_response.status_code == 200
        return jobs_response.json()

    def history_jobs_for_tool(self, history_id: str, tool_id: str) -> list[dict[str, Any]]:
        jobs = self.history_jobs(history_id)
        return [j for j in jobs if j["tool_id"] == tool_id]

    def invocation_jobs(self, invocation_id: str) -> list[dict[str, Any]]:
        query_params = {"invocation_id": invocation_id, "order_by": "create_time"}
        jobs_response = self._get("jobs", query_params)
        assert jobs_response.status_code == 200
        return jobs_response.json()

    def active_history_jobs(self, history_id: str) -> list:
        all_history_jobs = self.history_jobs(history_id)
        active_jobs = [
            j for j in all_history_jobs if j["state"] in ["new", "upload", "waiting", "queued", "running", "deleting"]
        ]
        return active_jobs

    def build_for_rerun(self, job_id: str, **kwd) -> dict[str, Any]:
        response = self._get(f"jobs/{job_id}/build_for_rerun", kwd or None)
        response.raise_for_status()
        return response.json()

    def cancel_job(self, job_id: str) -> Response:
        return self._delete(f"jobs/{job_id}")

    def delete_history(self, history_id: str) -> None:
        delete_response = self._delete(f"histories/{history_id}")
        delete_response.raise_for_status()

    def purge_history(self, history_id: str) -> dict:
        purge_response = self._delete(f"histories/{history_id}", data={"purge": True}, json=True)
        purge_response.raise_for_status()
        result = purge_response.json()
        if purge_task := result.get("purge_task"):
            self.wait_on_task_id(purge_task["id"])
        return result

    def delete_dataset(
        self,
        history_id: str,
        content_id: str,
        purge: bool = False,
        stop_job: bool = False,
        wait_for_purge: bool = False,
        use_query_params: bool = False,
    ) -> Response:
        dataset_url = f"histories/{history_id}/contents/{content_id}"
        if use_query_params:
            delete_response = self._delete(f"{dataset_url}?purge={purge}&stop_job={stop_job}")
        else:
            delete_response = self._delete(dataset_url, {"purge": purge, "stop_job": stop_job}, json=True)
        delete_response.raise_for_status()
        if wait_for_purge and delete_response.status_code == 202:
            # Servers without purge task reporting answer 202 with an empty body.
            self.wait_on_purge_tasks(delete_response.json() if delete_response.content else {})
            return self.wait_for_purge(history_id, content_id)
        return delete_response

    def wait_on_purge_tasks(self, purge_result: dict) -> None:
        """Wait for the purge tasks of a delete or bulk purge response, which finish after the dataset is marked purged."""
        for purge_task in purge_result.get("purge_tasks", []):
            assert self.wait_on_task_id(purge_task["id"]), f"Purge task {purge_task['id']} failed"

    def wait_for_purge(self, history_id, content_id):
        dataset_url = f"histories/{history_id}/contents/{content_id}"

        def _wait_for_purge():
            dataset_response = self._get(dataset_url)
            # Accept 404 as an intermediate state - dataset will return 200 with purged=True later
            if dataset_response.status_code == 404:
                return None
            dataset_response.raise_for_status()
            dataset = dataset_response.json()
            return dataset.get("purged") or None

        wait_on(_wait_for_purge, "dataset to become purged", timeout=2)
        return self._get(dataset_url)

    def rename_dataset(
        self,
        content_id: str,
        new_name: str | None = None,
    ):
        if not new_name:
            new_name = self.get_random_name()
        return self.update_dataset(content_id, {"name": new_name})

    def rename_collection(self, content_id: str, new_name: str | None = None):
        if not new_name:
            new_name = self.get_random_name()
        self.update_dataset_collection(content_id, {"name": new_name})

    def create_tool_landing(self, payload: CreateToolLandingRequestPayload) -> ToolLandingRequest:
        create_response = self.create_landing_raw(payload, "tool")
        api_asserts.assert_status_code_is(create_response, 200)
        create_response.raise_for_status()
        return ToolLandingRequest.model_validate(create_response.json())

    def create_file_landing(self, payload: CreateFileLandingPayload) -> ToolLandingRequest:
        create_response = self.create_landing_raw(payload, "file")
        api_asserts.assert_status_code_is(create_response, 200)
        create_response.raise_for_status()
        return ToolLandingRequest.model_validate(create_response.json())

    def create_data_landing(self, payload: CreateDataLandingPayload) -> ToolLandingRequest:
        create_response = self.create_landing_raw(payload, "data")
        api_asserts.assert_status_code_is(create_response, 200)
        create_response.raise_for_status()
        return ToolLandingRequest.model_validate(create_response.json())

    def create_landing_raw(self, payload: BaseModel, landing_type: Literal["file", "data", "tool"]) -> Response:
        create_url = f"{landing_type}_landings"
        json = payload.model_dump(mode="json", by_alias=True)
        create_response = self._post(create_url, json, json=True, anon=True)
        return create_response

    def create_workflow_landing(self, payload: CreateWorkflowLandingRequestPayload) -> WorkflowLandingRequest:
        create_url = "workflow_landings"
        json = payload.model_dump(mode="json", by_alias=True)
        create_response = self._post(create_url, json, json=True, anon=True)
        api_asserts.assert_status_code_is(create_response, 200)
        assert create_response.headers["access-control-allow-origin"]
        create_response.raise_for_status()
        return WorkflowLandingRequest.model_validate(create_response.json())

    def claim_tool_landing(self, uuid: UUID4) -> ToolLandingRequest:
        url = f"tool_landings/{uuid}/claim"
        claim_response = self._post(url, {"client_secret": "foobar"}, json=True)
        api_asserts.assert_status_code_is(claim_response, 200)
        return ToolLandingRequest.model_validate(claim_response.json())

    def claim_workflow_landing(self, uuid: UUID4) -> WorkflowLandingRequest:
        url = f"workflow_landings/{uuid}/claim"
        claim_response = self._post(url, {"client_secret": "foobar"}, json=True)
        api_asserts.assert_status_code_is(claim_response, 200)
        return WorkflowLandingRequest.model_validate(claim_response.json())

    def use_workflow_landing(self, uuid: UUID4) -> WorkflowLandingRequest:
        url = f"workflow_landings/{uuid}"
        landing_reponse = self._get(url, {"client_secret": "foobar"})
        api_asserts.assert_status_code_is(landing_reponse, 200)
        return WorkflowLandingRequest.model_validate(landing_reponse.json())

    def use_tool_landing(self, uuid: UUID4) -> ToolLandingRequest:
        url = f"tool_landings/{uuid}"
        landing_reponse = self._get(url, {"client_secret": "foobar"})
        api_asserts.assert_status_code_is(landing_reponse, 200)
        return ToolLandingRequest.model_validate(landing_reponse.json())

    def use_workflow_landing_raw(self, uuid: UUID4):
        url = f"workflow_landings/{uuid}"
        landing_reponse = self._get(url, {"client_secret": "foobar"})
        api_asserts.assert_status_code_is(landing_reponse, 200)
        return landing_reponse.json()

    def create_tool_from_path(self, tool_path: str) -> dict[str, Any]:
        tool_directory = os.path.dirname(os.path.abspath(tool_path))
        payload = dict(
            src="from_path",
            path=tool_path,
            tool_directory=tool_directory,
        )
        return self._create_tool_raw(payload)

    def _unprivileged_tool_request(
        self,
        route: str,
        representation: UserToolSource | dict[str, Any],
        active: bool = True,
        hidden: bool = False,
        uuid: str | None = None,
    ) -> Response:
        if isinstance(representation, UserToolSource):
            data = DynamicUnprivilegedToolCreatePayload(
                active=active, hidden=hidden, uuid=uuid, src="representation", representation=representation
            ).model_dump(by_alias=True, exclude_unset=True)
        else:
            data = {"src": "representation", "representation": representation, "active": active, "hidden": hidden}
            if uuid is not None:
                data["uuid"] = uuid
        return self._post(route, data=data, json=True)

    def create_unprivileged_tool(
        self,
        representation: UserToolSource | dict[str, Any],
        active=True,
        hidden=False,
        uuid=None,
        assert_ok=True,
    ):
        response = self.create_unprivileged_tool_raw(representation, active, hidden, uuid)
        if assert_ok:
            assert response.status_code == 200, response.text
        return response.json()

    def create_unprivileged_tool_raw(
        self, representation: UserToolSource | dict[str, Any], active=True, hidden=False, uuid=None
    ) -> Response:
        return self._unprivileged_tool_request("unprivileged_tools", representation, active, hidden, uuid)

    def deactivate_unprivileged_tool(self, uuid: str, assert_ok=True):
        response = self._delete(f"unprivileged_tools/{uuid}", json=True)
        if assert_ok:
            assert response.status_code == 200, response.text
        return response.json()

    def build_unprivileged_tool(
        self,
        representation: UserToolSource | dict[str, Any],
        history_id: str,
        active=True,
        hidden=False,
        uuid=None,
        assert_ok=True,
    ):
        response = self.build_unprivileged_tool_raw(representation, history_id, active, hidden, uuid)
        if assert_ok:
            assert response.status_code == 200, response.text
        return response.json()

    def build_unprivileged_tool_raw(
        self,
        representation: UserToolSource | dict[str, Any],
        history_id: str,
        active=True,
        hidden=False,
        uuid=None,
    ) -> Response:
        return self._unprivileged_tool_request(
            f"unprivileged_tools/build?history_id={history_id}", representation, active, hidden, uuid
        )

    def build_runtime_model_for_tool(
        self,
        representation: UserToolSource | dict[str, Any],
        active=True,
        hidden=False,
        uuid=None,
        assert_ok=True,
    ):
        response = self.build_runtime_model_for_tool_raw(representation, active, hidden, uuid)
        if assert_ok:
            assert response.status_code == 200, response.text
        return response.json()

    def build_runtime_model_for_tool_raw(
        self, representation: UserToolSource | dict[str, Any], active=True, hidden=False, uuid=None
    ) -> Response:
        return self._unprivileged_tool_request("unprivileged_tools/runtime_model", representation, active, hidden, uuid)

    def describe_user_tool(self, source: StrPath | dict[str, Any], history_id: str) -> "DescribeUserTool":
        return DescribeUserTool(self, source, history_id)

    def get_unprivileged_tools(self, active=True, assert_ok=True):
        response = self._get("unprivileged_tools", data={"active": active})
        if assert_ok:
            assert response.status_code == 200
        return response.json()

    def show_unprivileged_tool(self, uuid: str, assert_ok=True):
        response = self._get(f"unprivileged_tools/{uuid}")
        if assert_ok:
            assert response.status_code == 200, response.text
        return response.json()

    def create_tool(self, representation, tool_directory: str | None = None) -> dict[str, Any]:
        payload = dict(
            representation=representation,
            tool_directory=tool_directory,
        )
        return self._create_tool_raw(payload)

    def _create_tool_raw(self, payload) -> dict[str, Any]:
        using_requirement("admin")
        try:
            create_response = self._post("dynamic_tools", data=payload, admin=True, json=True)
        except TypeError:
            create_response = self._post("dynamic_tools", data=payload, json=True)
        assert create_response.status_code == 200, create_response.text
        return create_response.json()

    def list_dynamic_tools(self) -> list:
        using_requirement("admin")
        list_response = self._get("dynamic_tools", admin=True)
        assert list_response.status_code == 200, list_response
        return list_response.json()

    def show_dynamic_tool(self, uuid) -> dict:
        using_requirement("admin")
        show_response = self._get(f"dynamic_tools/{uuid}", admin=True)
        assert show_response.status_code == 200, show_response.text
        return show_response.json()

    def deactivate_dynamic_tool(self, uuid) -> dict:
        using_requirement("admin")
        delete_response = self._delete(f"dynamic_tools/{uuid}", admin=True, json=True)
        assert delete_response.status_code == 200, delete_response.text
        return delete_response.json()

    @abstractmethod
    def _summarize_history(self, history_id: str) -> None:
        """Abstract method for summarizing a target history - override to provide details."""

    def _cleanup_history(self, history_id: str) -> None:
        self.cancel_history_jobs(history_id)

    @contextlib.contextmanager
    def test_history_for(self, method) -> Generator[str, None, None]:
        require_new_history = has_requirement(method, "new_history")
        name = f"API Test History for {method.__name__}"
        with self.test_history(require_new=require_new_history, name=name) as history_id:
            yield history_id

    @contextlib.contextmanager
    def test_history(self, require_new: bool = True, name: str | None = None) -> Generator[str, None, None]:
        with self._test_history(
            require_new=require_new, cleanup_callback=self._cleanup_history, name=name
        ) as history_id:
            yield history_id

    @contextlib.contextmanager
    def _test_history(
        self,
        require_new: bool = True,
        cleanup_callback: Callable[[str], None] | None = None,
        name: str | None = None,
    ) -> Generator[str, None, None]:
        if name is not None:
            kwds = {"name": name}
        else:
            kwds = {}
        history_id = self.new_history(**kwds)
        try:
            yield history_id
        except Exception:
            cleanup_callback and cleanup_callback(history_id)
            raise

    def new_history(self, name="API Test History", **kwds) -> str:
        create_history_response = self._post("histories", data=dict(name=name))
        assert "id" in create_history_response.json(), create_history_response.text
        history_id = create_history_response.json()["id"]
        return history_id

    def copy_history(self, history_id, name="API Test Copied History", **kwds) -> Response:
        return self._post("histories", data={"name": name, "history_id": history_id, **kwds})

    def copy_hda(self, history_id: str, hda_id: str, **kwds) -> dict[str, Any]:
        """Copy an existing HDA into history_id, reusing its underlying Dataset."""
        payload = {"source": "hda", "content": hda_id, **kwds}
        copy_response = self._post(f"histories/{history_id}/contents/datasets", payload, json=True)
        api_asserts.assert_status_code_is_ok(copy_response)
        return copy_response.json()

    def fetch_payload(
        self,
        history_id: str,
        content: str,
        auto_decompress: bool = False,
        file_type: str = "txt",
        dbkey: str = "?",
        name: str = "Test_Dataset",
        **kwds,
    ) -> dict:
        __files = {}
        element = {
            "ext": file_type,
            "dbkey": dbkey,
            "name": name,
            "auto_decompress": auto_decompress,
        }
        for arg in ["to_posix_lines", "space_to_tab"]:
            val = kwds.get(arg)
            if val:
                element[arg] = val
        target = {
            "destination": {"type": "hdas"},
            "elements": [element],
        }
        if "ftp_files" in kwds:
            element["src"] = "ftp_import"
            element["ftp_path"] = kwds["ftp_files"]
        elif hasattr(content, "read"):
            element["src"] = "files"
            __files["files_0|file_data"] = content
        elif content and "://" in content:
            element["src"] = "url"
            element["url"] = content
        else:
            element["src"] = "pasted"
            element["paste_content"] = content
        targets = [target]
        payload = {"history_id": history_id, "targets": targets, "__files": __files}
        return payload

    def upload_payload(self, history_id: str, content: str | None = None, **kwds) -> dict:
        name = kwds.get("name", "Test_Dataset")
        dbkey = kwds.get("dbkey", "?")
        file_type = kwds.get("file_type", "txt")
        upload_params = {
            "files_0|NAME": name,
            "dbkey": dbkey,
            "file_type": file_type,
        }
        if dbkey is None:
            del upload_params["dbkey"]
        if content is None:
            upload_params["files_0|ftp_files"] = kwds.get("ftp_files")
        elif hasattr(content, "read"):
            upload_params["files_0|file_data"] = content
        else:
            upload_params["files_0|url_paste"] = content

        if "to_posix_lines" in kwds:
            upload_params["files_0|to_posix_lines"] = kwds["to_posix_lines"]
        if "space_to_tab" in kwds:
            upload_params["files_0|space_to_tab"] = kwds["space_to_tab"]
        if "auto_decompress" in kwds:
            upload_params["files_0|auto_decompress"] = kwds["auto_decompress"]
        upload_params.update(kwds.get("extra_inputs", {}))
        return self.run_tool_payload(
            tool_id="upload1", inputs=upload_params, history_id=history_id, upload_type="upload_dataset"
        )

    def get_remote_files(self, target: str = "ftp") -> dict:
        response = self._get("remote_files", data={"target": target})
        response.raise_for_status()
        return response.json()

    def download_fetch_workbook(self) -> str:
        url = "tools/fetch/workbook"
        download_response = self._get(url)
        api_asserts.assert_status_code_is_ok(download_response)
        return self._get_response_to_tempfile(download_response)

    def parse_fetch_workbook(self, workbook_content: bytes) -> dict[str, Any]:
        payload = {"content": base64.b64encode(workbook_content).decode("utf-8")}
        parse_response = self._post("tools/fetch/workbook/parse", data=payload, json=True)
        api_asserts.assert_status_code_is_ok(parse_response)
        return parse_response.json()

    def run_tool_payload(self, tool_id: str | None, inputs: dict, history_id: str, **kwds) -> dict:
        # Remove files_%d|file_data parameters from inputs dict and attach
        # as __files dictionary.
        for key, value in list(inputs.items()):
            if key.startswith("files_") and key.endswith("|file_data"):
                if "__files" not in kwds:
                    kwds["__files"] = {}
                kwds["__files"][key] = value
                del inputs[key]

        if "credentials_context" in kwds and not isinstance(kwds["credentials_context"], str):
            kwds["credentials_context"] = json.dumps(kwds["credentials_context"])
        return dict(tool_id=tool_id, inputs=json.dumps(inputs), history_id=history_id, **kwds)

    def build_tool_state(self, tool_id: str, history_id: str, inputs: dict | None = None):
        if inputs is not None:
            payload = {"history_id": history_id, "inputs": inputs}
            response = self._post(f"tools/{tool_id}/build", data=payload, json=True)
        else:
            response = self._post(f"tools/{tool_id}/build?history_id={history_id}")
        response.raise_for_status()
        return response.json()

    def run_tool_raw(self, tool_id: str | None, inputs: dict, history_id: str, **kwds) -> Response:
        payload = self.run_tool_payload(tool_id, inputs, history_id, **kwds)
        return self.tools_post(payload)

    def tool_request_raw(
        self,
        tool_id: str | None,
        inputs: dict[str, Any],
        history_id: str,
        strict: bool = True,
        preferred_object_store_id: str | None = None,
        tool_uuid: str | None = None,
        send_notification: bool = False,
    ) -> Response:
        payload: dict[str, Any] = {
            "history_id": history_id,
            "inputs": inputs,
            "strict": strict,
        }
        if tool_id is not None:
            payload["tool_id"] = tool_id
        if tool_uuid is not None:
            payload["tool_uuid"] = tool_uuid
        if send_notification:
            payload["send_notification"] = True
        if preferred_object_store_id is not None:
            payload["preferred_object_store_id"] = preferred_object_store_id
        response = self._post("jobs", data=payload, json=True)
        return response

    def run_tool(self, tool_id: str, inputs: dict, history_id: str, **kwds):
        tool_response = self.run_tool_raw(tool_id, inputs, history_id, **kwds)
        api_asserts.assert_status_code_is(tool_response, 200)
        return tool_response.json()

    def run_cat1(self, history_id: str, contents: tuple[str, str] = ("1 2 3\n", "4 5 6\n"), **kwds) -> "Cat1Run":
        """Upload two datasets and concatenate them with cat1."""
        d1 = self.new_dataset(history_id, content=contents[0])
        d2 = self.new_dataset(history_id, content=contents[1])
        self.wait_for_history(history_id, assert_ok=True)
        inputs = {"input1": {"src": "hda", "id": d1["id"]}, "queries_0|input2": {"src": "hda", "id": d2["id"]}}
        run = self.run_tool("cat1", inputs, history_id, **kwds)
        self.wait_for_history(history_id, assert_ok=True)
        return Cat1Run((d1, d2), run["jobs"][0]["id"], run["outputs"][0]["id"])

    def copy_dataset(self, history_id: str, hda_id: str) -> dict[str, Any]:
        """Copy an existing dataset into a history."""
        response = self._post(
            f"histories/{history_id}/contents/datasets", {"source": "hda", "content": hda_id}, json=True
        )
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def copy_library_dataset(self, history_id: str, library_dataset_id: str) -> dict[str, Any]:
        """Import a library dataset into a history."""
        response = self._post(
            f"histories/{history_id}/contents",
            {"source": "library", "content": library_dataset_id, "type": "dataset"},
            json=True,
        )
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def tools_post(self, payload: dict, url="tools") -> Response:
        tool_response = self._post(url, data=payload)
        return tool_response

    def describe_tool_execution(
        self, tool_id: str | None = None, *, tool_uuid: str | None = None
    ) -> "DescribeToolExecution":
        return DescribeToolExecution(self, tool_id, tool_uuid=tool_uuid)

    def materialize_dataset_instance(self, history_id: str, id: str, source: str = "hda"):
        payload: dict[str, Any]
        if source == "ldda":
            url = f"histories/{history_id}/materialize"
            payload = {
                "source": "ldda",
                "content": id,
            }
        else:
            url = f"histories/{history_id}/contents/datasets/{id}/materialize"
            payload = {}
        create_response = self._post(url, payload, json=True)
        api_asserts.assert_status_code_is_ok(create_response)
        create_response_json = create_response.json()
        assert "id" in create_response_json
        return create_response_json

    def get_history_dataset_content(
        self, history_id: str, wait=True, filename=None, type="text", to_ext=None, raw=False, **kwds
    ):
        display_response = self.get_history_dataset_content_raw(
            history_id, wait=wait, filename=filename, to_ext=to_ext, raw=raw, **kwds
        )
        assert display_response.status_code == 200, display_response.text
        if type == "text":
            return display_response.text
        else:
            return display_response.content

    def get_history_dataset_content_raw(
        self, history_id: str, wait=True, filename=None, to_ext=None, raw=False, preview: bool | None = None, **kwds
    ) -> Response:
        dataset_id = self.__history_content_id(history_id, wait=wait, **kwds)
        data = {}
        if filename:
            data["filename"] = filename
        if raw:
            data["raw"] = True
        if to_ext is not None:
            data["to_ext"] = to_ext
        if preview is not None:
            data["preview"] = preview
        return self._get_contents_request(history_id, f"/{dataset_id}/display", data=data)

    def display_chunk(self, dataset_id: str, offset: int = 0, ck_size: int | None = None) -> dict[str, Any]:
        # use the dataset display API endpoint with the offset parameter to enable chunking
        # of the target dataset for certain datatypes
        kwds = {
            "offset": offset,
        }
        if ck_size is not None:
            kwds["ck_size"] = ck_size
        display_response = self._get(f"datasets/{dataset_id}/display", kwds)
        api_asserts.assert_status_code_is(display_response, 200)
        print(display_response.content)
        return display_response.json()

    def get_history_dataset_source_transform_actions(self, history_id: str, **kwd) -> set[str]:
        details = self.get_history_dataset_details(history_id, **kwd)
        if "sources" not in details:
            return set()
        sources = details["sources"]
        assert len(sources) <= 1  # We don't handle this use case yet.
        if len(sources) == 0:
            return set()

        source_0 = sources[0]
        assert "transform" in source_0
        transform = source_0["transform"]
        if transform is None:
            return set()
        assert isinstance(transform, list)
        return {t["action"] for t in transform}

    def get_history_dataset_details(self, history_id: str, keys: str | None = None, **kwds) -> dict[str, Any]:
        dataset_id = self.__history_content_id(history_id, **kwds)
        details_response = self.get_history_dataset_details_raw(history_id, dataset_id, keys=keys)
        details_response.raise_for_status()
        return details_response.json()

    def get_history_dataset_details_raw(self, history_id: str, dataset_id: str, keys: str | None = None) -> Response:
        data = None
        if keys:
            data = {"keys": keys}
        details_response = self._get_contents_request(history_id, f"/datasets/{dataset_id}", data=data)
        return details_response

    def get_history_dataset_extra_files(self, history_id: str, **kwds) -> list:
        dataset_id = self.__history_content_id(history_id, **kwds)
        details_response = self._get_contents_request(history_id, f"/{dataset_id}/extra_files")
        assert details_response.status_code == 200, details_response.content
        return details_response.json()

    def get_history_collection_details(self, history_id: str, **kwds) -> dict:
        kwds["history_content_type"] = "dataset_collection"
        hdca_id = self.__history_content_id(history_id, **kwds)
        details_response = self._get_contents_request(history_id, f"/dataset_collections/{hdca_id}")
        assert details_response.status_code == 200, details_response.content
        return details_response.json()

    def get_hdca_implicit_collection_jobs_id(self, history_id: str, hdca_id: str, **kwds) -> str:
        """Encoded ImplicitCollectionJobs id of a map-over output HDCA."""
        details = self.get_history_collection_details(history_id, content_id=hdca_id, **kwds)
        icj_id = details.get("implicit_collection_jobs_id")
        assert icj_id, f"HDCA {hdca_id} has no implicit_collection_jobs_id"
        return icj_id

    def get_collection_element_contents(self, history_id: str, hdca_id: str) -> dict[str, str]:
        """Map each element identifier of a flat dataset collection to its dataset's content."""
        elements = self.get_history_collection_details(history_id, content_id=hdca_id)["elements"]
        return {
            element["element_identifier"]: self.get_history_dataset_content(
                history_id, dataset_id=element["object"]["id"]
            )
            for element in elements
        }

    def run_collection_creates_list(self, history_id: str, hdca_id: str) -> Response:
        inputs = {
            "input1": {"src": "hdca", "id": hdca_id},
        }
        self.wait_for_history(history_id, assert_ok=True)
        return self.run_tool("collection_creates_list", inputs, history_id)

    def new_error_dataset(self, history_id: str) -> str:
        payload = self.run_tool_payload(
            tool_id="test_data_source",
            inputs={
                "URL": f"file://{os.path.join(os.getcwd(), 'README.rst')}",
                "URL_method": "get",
                "data_type": "bed",
            },
            history_id=history_id,
        )
        create_response = self._post("tools", data=payload)
        api_asserts.assert_status_code_is(create_response, 200)
        create_object = create_response.json()
        api_asserts.assert_has_keys(create_object, "outputs")
        assert len(create_object["outputs"]) == 1
        output = create_object["outputs"][0]
        self.wait_for_history(history_id, assert_ok=False)
        # wait=False to allow errors
        output_details = self.get_history_dataset_details(history_id, dataset=output, wait=False)
        assert output_details["state"] == "error", output_details
        return output_details["id"]

    def report_job_error_raw(
        self, job_id: str, dataset_id: str, message: str = "", email: str | None = None
    ) -> Response:
        url = f"jobs/{job_id}/error"
        payload = dict(
            dataset_id=dataset_id,
            message=message,
        )
        if email is not None:
            payload["email"] = email
        report_response = self._post(url, data=payload, json=True)
        return report_response

    def report_job_error(self, job_id: str, dataset_id: str, message: str = "", email: str | None = None) -> Response:
        report_response = self.report_job_error_raw(job_id, dataset_id, message=message, email=email)
        api_asserts.assert_status_code_is_ok(report_response)
        return report_response.json()

    def run_detect_errors(self, history_id: str, exit_code: int, stdout: str = "", stderr: str = "") -> dict:
        inputs = {
            "stdoutmsg": stdout,
            "stderrmsg": stderr,
            "exit_code": exit_code,
        }
        response = self.run_tool("detect_errors", inputs, history_id)
        self.wait_for_history(history_id, assert_ok=False)
        return response

    def run_exit_code_from_file(self, history_id: str, hdca_id: str) -> dict:
        exit_code_inputs = {
            "input": {"batch": True, "values": [{"src": "hdca", "id": hdca_id}]},
        }
        response = self.run_tool("exit_code_from_file", exit_code_inputs, history_id)
        self.wait_for_history(history_id, assert_ok=False)
        return response

    def __history_content_id(self, history_id: str, wait=True, **kwds) -> str:
        if wait:
            assert_ok = kwds.get("assert_ok", True)
            self.wait_for_history(history_id, assert_ok=assert_ok)
        # kwds should contain a 'dataset' object response, a 'dataset_id' or
        # the last dataset in the history will be fetched.
        if "dataset_id" in kwds:
            history_content_id = kwds["dataset_id"]
        elif "content_id" in kwds:
            history_content_id = kwds["content_id"]
        elif "dataset" in kwds:
            history_content_id = kwds["dataset"]["id"]
        else:
            hid = kwds.get("hid", None)  # If not hid, just grab last dataset
            contents_request = self._get_contents_request(history_id)
            contents_request.raise_for_status()
            history_contents = contents_request.json()
            if hid:
                history_content_id = None
                for history_item in history_contents:
                    if history_item["hid"] == hid:
                        history_content_id = history_item["id"]
                if history_content_id is None:
                    raise Exception(f"Could not find content with HID [{hid}] in [{history_contents}]")
            else:
                # No hid specified - just grab most recent element of correct content type
                if kwds.get("history_content_type"):
                    history_contents = [
                        c for c in history_contents if c["history_content_type"] == kwds["history_content_type"]
                    ]
                history_content_id = history_contents[-1]["id"]
        return history_content_id

    def get_history_contents(self, history_id: str, data=None) -> list[dict[str, Any]]:
        contents_response = self._get_contents_request(history_id, data=data)
        contents_response.raise_for_status()
        return contents_response.json()

    def get_history_contents_of_type(self, history_id: str, content_type: str) -> list[dict[str, Any]]:
        contents_response = self._get_contents_request(history_id, f"/{content_type}")
        api_asserts.assert_status_code_is_ok(contents_response)
        return contents_response.json()

    def _get_contents_request(self, history_id: str, suffix: str = "", data=None) -> Response:
        if data is None:
            data = {}
        url = f"histories/{history_id}/contents"
        if suffix:
            url = f"{url}{suffix}"
        return self._get(url, data=data)

    def ds_entry(self, history_content: dict) -> dict:
        src = "hda"
        if (
            "history_content_type" in history_content
            and history_content["history_content_type"] == "dataset_collection"
        ):
            src = "hdca"
        return dict(src=src, id=history_content["id"])

    def dataset_storage_info(self, dataset_id: str) -> dict[str, Any]:
        response = self.dataset_storage_info_raw(dataset_id)
        response.raise_for_status()
        return response.json()

    def dataset_storage_info_raw(self, dataset_id: str) -> Response:
        storage_url = f"datasets/{dataset_id}/storage"
        get_storage_response = self._get(storage_url)
        return get_storage_response

    def bulk_storage_operation_preview_raw(
        self, history_id: str, payload: dict[str, Any], expected_status: int = 200
    ) -> Response:
        response = self._post(
            f"histories/{history_id}/contents/bulk/storage/preview",
            data=payload,
            json=True,
        )
        api_asserts.assert_status_code_is(response, expected_status)
        return response

    def bulk_storage_operation_preview(
        self, history_id: str, payload: dict[str, Any], expected_status: int = 200
    ) -> dict[str, Any]:
        return self.bulk_storage_operation_preview_raw(history_id, payload, expected_status=expected_status).json()

    def bulk_storage_operation_execute_raw(
        self, history_id: str, payload: dict[str, Any], expected_status: int = 200
    ) -> Response:
        response = self._post(
            f"histories/{history_id}/contents/bulk/storage/execute",
            data=payload,
            json=True,
        )
        api_asserts.assert_status_code_is(response, expected_status)
        return response

    def bulk_storage_operation_execute(
        self, history_id: str, payload: dict[str, Any], expected_status: int = 200
    ) -> dict[str, Any]:
        return self.bulk_storage_operation_execute_raw(history_id, payload, expected_status=expected_status).json()

    def bulk_storage_operation_run_status_raw(
        self, history_id: str, run_id: str, expected_status: int = 200
    ) -> Response:
        response = self._get(f"histories/{history_id}/contents/bulk/storage/runs/{run_id}")
        api_asserts.assert_status_code_is(response, expected_status)
        return response

    def bulk_storage_operation_run_status(
        self, history_id: str, run_id: str, expected_status: int = 200
    ) -> dict[str, Any]:
        response = self.bulk_storage_operation_run_status_raw(history_id, run_id, expected_status=expected_status)
        return response.json()

    def bulk_storage_operation_run_items(
        self,
        history_id: str,
        run_id: str,
        expected_status: int = 200,
        offset: int = 0,
        limit: int = 50,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {
            "offset": offset,
            "limit": limit,
        }
        if search is not None:
            query["search"] = search
        response = self._get(f"histories/{history_id}/contents/bulk/storage/runs/{run_id}/items", data=query)
        api_asserts.assert_status_code_is(response, expected_status)
        return response.json()

    def wait_for_bulk_storage_operation_run(
        self,
        history_id: str,
        run_id: str,
        include_items_on_terminal: bool = False,
        search: str | None = None,
        timeout: timeout_type = DEFAULT_TIMEOUT,
    ) -> dict[str, Any]:
        def is_terminal():
            run_data = self.bulk_storage_operation_run_status(history_id, run_id)
            if run_data["run"]["state"] in ("completed", "failed"):
                if include_items_on_terminal:
                    run_data["items"] = self.bulk_storage_operation_run_items(history_id, run_id, search=search)
                return run_data
            return None

        return wait_on(is_terminal, "bulk storage operation run completion", timeout=timeout)

    def get_roles(self) -> list:
        using_requirement("admin")
        roles_response = self._get("roles", admin=True)
        assert roles_response.status_code == 200
        return roles_response.json()

    def get_configuration(self, admin=False) -> dict[str, Any]:
        if admin:
            using_requirement("admin")
        response = self._get("configuration", admin=admin)
        api_asserts.assert_status_code_is_ok(response)
        configuration = response.json()
        return configuration

    def user_email(self) -> str:
        users_response = self._get("users")
        users = users_response.json()
        assert len(users) == 1
        return users[0]["email"]

    def user_id(self) -> str:
        users_response = self._get("users")
        users = users_response.json()
        assert len(users) == 1
        return users[0]["id"]

    def user_private_role_id(self) -> str:
        using_requirement("admin")
        userid = self.user_id()
        response = self._get(f"users/{userid}/roles", admin=True)
        assert response.status_code == 200
        roles = response.json()
        private_roles = [r for r in roles if r["type"] == PRIVATE_ROLE_TYPE]
        assert len(private_roles) == 1, f"Did not find exactly one private role for user {userid} - {private_roles}"
        role = private_roles[0]
        assert "id" in role, role
        return role["id"]

    def get_dataset_permissions(self, dataset_id: str) -> dict[str, list[str]]:
        response = self._get(f"datasets/{dataset_id}")
        api_asserts.assert_status_code_is_ok(response)
        return response.json()["permissions"]

    def assert_history_datasets_permissions(self, history_id: str, expected_count: int, access_private: bool) -> None:
        role_id = self.user_private_role_id()
        datasets = self.get_history_contents_of_type(history_id, "datasets")
        assert len(datasets) == expected_count, [d["name"] for d in datasets]
        expected = {"manage": [role_id], "access": [role_id] if access_private else []}
        permissions = {d["name"]: self.get_dataset_permissions(d["id"]) for d in datasets}
        assert permissions == dict.fromkeys(permissions, expected)

    def get_usage(self) -> list[dict[str, Any]]:
        usage_response = self.galaxy_interactor.get("users/current/usage")
        usage_response.raise_for_status()
        return usage_response.json()

    def get_usage_for(self, label: str | None) -> dict[str, Any]:
        label_as_str = label if label is not None else "__null__"
        usage_response = self.galaxy_interactor.get(f"users/current/usage/{label_as_str}")
        usage_response.raise_for_status()
        return usage_response.json()

    def update_user(self, properties: dict[str, Any]) -> dict[str, Any]:
        update_response = self.update_user_raw(properties)
        api_asserts.assert_status_code_is_ok(update_response)
        return update_response.json()

    def set_user_preferred_object_store_id(self, store_id: str | None) -> None:
        user_properties = self.update_user({"preferred_object_store_id": store_id})
        assert user_properties["preferred_object_store_id"] == store_id

    def update_user_raw(self, properties: dict[str, Any]) -> Response:
        update_response = self.galaxy_interactor.put("users/current", properties, json=True)
        return update_response

    def total_disk_usage(self) -> float:
        response = self._get("users/current")
        response.raise_for_status()
        user_object = response.json()
        assert "total_disk_usage" in user_object
        return user_object["total_disk_usage"]

    def recalculate_disk_usage(self) -> None:
        """Recalculate the current user's disk usage, waiting on the task."""
        recalculate_response = self._put("users/current/recalculate_disk_usage")
        assert self.wait_on_task(recalculate_response)

    def update_object_store_id(self, dataset_id: str, object_store_id: str):
        payload = {"object_store_id": object_store_id}
        url = f"datasets/{dataset_id}/object_store_id"
        update_response = self._put(url, payload, json=True)
        update_response.raise_for_status()
        return update_response

    def create_role(self, user_ids: list, description: str | None = None, role_type="admin") -> dict:
        using_requirement("admin")
        payload = {
            "name": self.get_random_name(prefix="testpop"),
            "description": description or "Test Role",
            "user_ids": user_ids,
            "role_type": role_type,
        }
        role_response = self._post("roles", data=payload, admin=True, json=True)
        assert role_response.status_code == 200
        return role_response.json()

    def create_group(
        self, name: str | None = None, user_ids: list[str] | None = None, role_ids: list[str] | None = None
    ) -> dict:
        using_requirement("admin")
        payload = {
            "name": name or self.get_random_name(prefix="testpop"),
            "user_ids": user_ids or [],
            "role_ids": role_ids or [],
        }
        group_response = self._post("groups", data=payload, admin=True, json=True)
        api_asserts.assert_status_code_is_ok(group_response)
        return group_response.json()[0]

    @contextlib.contextmanager
    def user_tool_execute_permissions(self):
        role = self.create_role([self.user_id()], role_type="user_tool_execute")
        try:
            yield
        finally:
            self._delete(f"roles/{role['id']}", admin=True).raise_for_status()
            self._post(f"roles/{role['id']}/purge", admin=True).raise_for_status()

    @contextlib.contextmanager
    def user_tool_execute_permissions_via_group(self):
        # Grant USER_TOOL_EXECUTE indirectly: role has no direct user, group binds user to role.
        role = self.create_role([], role_type="user_tool_execute")
        group_payload = {
            "name": self.get_random_name(prefix="testpop-utx-group"),
            "user_ids": [self.user_id()],
            "role_ids": [role["id"]],
        }
        group_response = self._post("groups", data=group_payload, admin=True, json=True)
        assert group_response.status_code == 200
        group = group_response.json()[0]
        try:
            yield
        finally:
            self._delete(f"groups/{group['id']}", admin=True).raise_for_status()
            self._post(f"groups/{group['id']}/purge", admin=True).raise_for_status()
            self._delete(f"roles/{role['id']}", admin=True).raise_for_status()
            self._post(f"roles/{role['id']}/purge", admin=True).raise_for_status()

    def create_quota(self, quota_payload: dict) -> dict:
        using_requirement("admin")
        quota_response = self._post("quotas", data=quota_payload, admin=True, json=True)
        api_asserts.assert_status_code_is_ok(quota_response)
        return quota_response.json()

    def get_quotas(self) -> list:
        using_requirement("admin")
        quota_response = self._get("quotas", admin=True)
        api_asserts.assert_status_code_is_ok(quota_response)
        return quota_response.json()

    def make_private(self, history_id: str, dataset_id: str) -> dict:
        using_requirement("admin")
        role_id = self.user_private_role_id()
        # Give manage permission to the user.
        payload = {
            "access": [role_id],
            "manage": [role_id],
        }
        # Act as the owner: for an admin, the owner's private role is not a legitimate access role.
        response = self.update_permissions_raw(history_id, dataset_id, payload, admin=False)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def make_dataset_public_raw(self, history_id: str, dataset_id: str) -> Response:
        role_id = self.user_private_role_id()
        payload = {
            "access": [],
            "manage": [role_id],
        }
        response = self.update_permissions_raw(history_id, dataset_id, payload)
        return response

    def make_dataset_public(self, history_id: str, dataset_id: str) -> None:
        response = self.make_dataset_public_raw(history_id, dataset_id)
        api_asserts.assert_status_code_is_ok(response)

    def update_permissions_raw(self, history_id: str, dataset_id: str, payload: dict, admin: bool = True) -> Response:
        url = f"histories/{history_id}/contents/{dataset_id}/permissions"
        update_response = self._put(url, payload, admin=admin, json=True)
        return update_response

    def make_public(self, history_id: str) -> dict:
        using_requirement("new_published_objects")
        sharing_response = self._put(f"histories/{history_id}/publish")
        api_asserts.assert_status_code_is_ok(sharing_response)
        assert sharing_response.status_code == 200
        return sharing_response.json()

    def validate_dataset(self, history_id: str, dataset_id: str) -> dict[str, Any]:
        url = f"histories/{history_id}/contents/{dataset_id}/validate"
        update_response = self._put(url)
        assert update_response.status_code == 200, update_response.content
        return update_response.json()

    def validate_dataset_and_wait(self, history_id, dataset_id) -> str | None:
        self.validate_dataset(history_id, dataset_id)

        def validated():
            metadata = self.get_history_dataset_details(history_id, dataset_id=dataset_id)
            validated_state = metadata["validated_state"]
            if validated_state == UNKNOWN:
                return
            else:
                return validated_state

        return wait_on(validated, "dataset validation")

    def wait_for_dataset_hashes(self, history_id: str, dataset_id: str):
        def dataset_hashes_present():
            hda = self.get_history_dataset_details(history_id=history_id, dataset_id=dataset_id)
            return hda["hashes"] or None

        return wait_on(dataset_hashes_present, "dataset hash presence")

    def setup_history_for_export_testing(self, history_name):
        using_requirement("new_history")
        history_id = self.new_history(name=history_name)
        hda = self.new_dataset(history_id, content="1 2 3", wait=True)
        tags = ["name:name"]
        response = self.tag_dataset(history_id, hda["id"], tags=tags)
        assert response["tags"] == tags
        deleted_hda = self.new_dataset(history_id, content="1 2 3", wait=True)
        self.delete_dataset(history_id, deleted_hda["id"])
        deleted_details = self.get_history_dataset_details(history_id, id=deleted_hda["id"])
        assert deleted_details["deleted"]
        return history_id

    def prepare_export(self, history_id, data):
        url = f"histories/{history_id}/exports"
        put_response = self._put(url, data, json=True)
        put_response.raise_for_status()

        if put_response.status_code == 202:

            def export_ready_response():
                put_response = self._put(url)
                if put_response.status_code == 202:
                    return None
                return put_response

            put_response = wait_on(export_ready_response, desc="export ready")
            api_asserts.assert_status_code_is(put_response, 200)
            return put_response
        else:
            job_desc = put_response.json()
            assert "job_id" in job_desc
            return self.wait_for_job(job_desc["job_id"])

    def export_url(self, history_id: str, data, check_download: bool = True) -> str:
        put_response = self.prepare_export(history_id, data)
        response = put_response.json()
        api_asserts.assert_has_keys(response, "download_url")
        download_url = urllib.parse.urljoin(self.galaxy_interactor.api_url, response["download_url"].strip("/"))

        if check_download:
            self.get_export_url(download_url)

        return download_url

    def get_export_url(self, export_url) -> Response:
        download_response = self._get(export_url)
        api_asserts.assert_status_code_is(download_response, 200)
        return download_response

    def import_history(self, import_data):
        files = {}
        if archive_file := import_data.pop("archive_file", None):
            files["archive_file"] = archive_file
        import_response = self._post("histories", data=import_data, files=files)
        api_asserts.assert_status_code_is(import_response, 200)
        return import_response.json()["id"]

    def wait_for_history_with_name(self, history_name: str, desc: str) -> dict[str, Any]:
        def has_history_with_name():
            histories = self.history_names()
            return histories.get(history_name, None)

        target_history = wait_on(has_history_with_name, desc=desc)
        return target_history

    def import_history_and_wait_for_name(self, import_data, history_name):
        import_name = f"imported from archive: {history_name}"
        assert import_name not in self.history_names()

        job_id = self.import_history(import_data)
        self.wait_for_job(job_id, assert_ok=True)

        imported_history = self.wait_for_history_with_name(import_name, "import history")
        imported_history_id = imported_history["id"]
        self.wait_for_history(imported_history_id)
        return imported_history_id

    def history_names(self) -> dict[str, dict]:
        return {h["name"]: h for h in self.get_histories()}

    def rename_history(self, history_id: str, new_name: str):
        self.update_history(history_id, {"name": new_name})

    def update_history(self, history_id: str, payload: dict[str, Any]) -> Response:
        update_url = f"histories/{history_id}"
        put_response = self._put(update_url, payload, json=True)
        return put_response

    def get_history_raw(self, history_id: str) -> Response:
        return self._get(f"histories/{history_id}")

    def get_history(self, history_id: str) -> dict[str, Any]:
        get_response = self.get_history_raw(history_id)
        api_asserts.assert_status_code_is_ok(get_response)
        return get_response.json()

    def update_dataset(self, dataset_id: str, update_payload: dict[str, Any]):
        update_url = f"datasets/{dataset_id}"
        put_response = self._put(update_url, update_payload, json=True)
        api_asserts.assert_status_code_is_ok(put_response)
        return put_response.json()

    def hide_dataset(self, dataset_id: str) -> dict[str, Any]:
        return self.update_dataset(dataset_id, {"visible": False})

    def update_dataset_collection(self, dataset_collection_id: str, update_payload: dict[str, Any]):
        update_url = f"dataset_collections/{dataset_collection_id}"
        put_response = self._put(update_url, update_payload, json=True)
        api_asserts.assert_status_code_is_ok(put_response)
        return put_response.json()

    def hide_dataset_collection(self, dataset_collection_id: str) -> dict[str, Any]:
        return self.update_dataset_collection(dataset_collection_id, {"visible": False})

    def get_histories(self):
        history_index_response = self._get("histories")
        api_asserts.assert_status_code_is(history_index_response, 200)
        return history_index_response.json()

    def wait_on_history_length(self, history_id: str, wait_on_history_length: int):
        def history_has_length():
            history_length = self.history_length(history_id)
            return None if history_length != wait_on_history_length else True

        wait_on(history_has_length, desc="import history population")

    def wait_on_download(self, download_request_response: Response) -> Response:
        storage_request_id = self.assert_download_request_ok(download_request_response)
        return self.wait_on_download_request(storage_request_id)

    def assert_download_request_ok(self, download_request_response: Response) -> UUID:
        """Assert response is valid and okay and extract storage request ID."""
        api_asserts.assert_status_code_is(download_request_response, 200)
        download_async = download_request_response.json()
        assert "storage_request_id" in download_async
        storage_request_id = download_async["storage_request_id"]
        return storage_request_id

    def wait_for_download_ready(self, storage_request_id: UUID):
        def is_ready():
            is_ready_response = self._get(f"short_term_storage/{storage_request_id}/ready")
            is_ready_response.raise_for_status()
            is_ready_bool = is_ready_response.json()
            return True if is_ready_bool else None

        wait_on(is_ready, "waiting for download to become ready")
        assert is_ready()

    def wait_on_tool_request(self, tool_request_id: str):
        # should this to defer to interactor's copy of this method?

        def state():
            state_response = self._get(f"tool_requests/{tool_request_id}/state")
            state_response.raise_for_status()
            return state_response.json()

        def is_ready():
            is_complete = state() in ["submitted", "failed"]
            return True if is_complete else None

        wait_on(is_ready, "waiting for tool request to submit")
        return state() == "submitted"

    def get_tool_request(self, tool_request_id: str) -> dict[str, Any]:
        response = self._get(f"tool_requests/{tool_request_id}")
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def get_request_schema(self, tool_id: str) -> dict[str, Any]:
        response = self._get(f"tools/{tool_id}/parameter_request_schema")
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def get_history_tool_requests(self, history_id: str) -> list[dict[str, Any]]:
        response = self._get(f"histories/{history_id}/tool_requests")
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def get_history_graph(self, history_id: str, **params: Any) -> dict[str, Any]:
        response = self.get_history_graph_raw(history_id, **params)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def get_history_graph_raw(self, history_id: str, **params: Any) -> Response:
        return self._get(f"histories/{history_id}/graph", data=params or None)

    def wait_on_task(self, async_task_response: Response):
        response_json = async_task_response.json()
        return self.wait_on_task_object(response_json)

    def wait_on_task_object(self, async_task_json: dict[str, Any]):
        assert "id" in async_task_json, f"Task response {async_task_json} does not contain expected 'id' field."
        task_id = async_task_json["id"]
        return self.wait_on_task_id(task_id)

    def wait_on_task_id(self, task_id: str):
        def state():
            state_response = self._get(f"tasks/{task_id}/state")
            state_response.raise_for_status()
            return state_response.json()

        def is_ready():
            is_complete = state() in ["SUCCESS", "FAILURE"]
            return True if is_complete else None

        wait_on(is_ready, "waiting for task to complete")
        return state() == "SUCCESS"

    def wait_on_download_request(self, storage_request_id: UUID) -> Response:
        self.wait_for_download_ready(storage_request_id)
        download_contents_response = self._get(f"short_term_storage/{storage_request_id}")
        download_contents_response.raise_for_status()
        return download_contents_response

    def base64_url_for_string(self, content: str) -> str:
        return self.base64_url_for_bytes(content.encode("utf-8"))

    def base64_url_for_test_file(self, test_filename: str) -> str:
        test_data_resolver = TestDataResolver()
        file_contents = open(test_data_resolver.get_filename(test_filename), "rb").read()
        return self.base64_url_for_bytes(file_contents)

    def base64_url_for_bytes(self, content: bytes) -> str:
        input_b64 = base64.b64encode(content).decode("utf-8")
        return f"base64://{input_b64}"

    def history_length(self, history_id):
        contents_response = self._get(f"histories/{history_id}/contents")
        api_asserts.assert_status_code_is(contents_response, 200)
        contents = contents_response.json()
        return len(contents)

    def reimport_history(self, history_id, history_name, wait_on_history_length, export_kwds, task_based=False):
        # Make history public so we can import by url
        self.make_public(history_id)
        if not task_based:
            # Export the history.
            full_download_url = self.export_url(history_id, export_kwds, check_download=True)
        else:
            # Give modern endpoint the legacy endpoint defaults for kwds...
            if "include_files" in export_kwds:
                export_kwds["include_files"] = True
            if "include_hidden" not in export_kwds:
                export_kwds["include_hidden"] = True
            if "include_deleted" not in export_kwds:
                export_kwds["include_hidden"] = False
            prepare_download_response = self._post(
                f"histories/{history_id}/prepare_store_download", export_kwds, json=True
            )
            storage_request_id = self.assert_download_request_ok(prepare_download_response)
            self.wait_for_download_ready(storage_request_id)
            api_key = self.galaxy_interactor.api_key
            full_download_url = urllib.parse.urljoin(
                self.galaxy_interactor.api_url, f"api/short_term_storage/{storage_request_id}?key={api_key}"
            )

        import_data = dict(archive_source=full_download_url, archive_type="url")

        imported_history_id = self.import_history_and_wait_for_name(import_data, history_name)

        if wait_on_history_length:
            self.wait_on_history_length(imported_history_id, wait_on_history_length)

        return imported_history_id

    def get_random_name(self, prefix: str | None = None, suffix: str | None = None, len: int = 10) -> str:
        return random_name(prefix=prefix, suffix=suffix, len=len)

    def wait_for_dataset(
        self, history_id: str, dataset_id: str, assert_ok: bool = False, timeout: timeout_type = DEFAULT_TIMEOUT
    ) -> str:
        return wait_on_state(
            lambda: self._get(f"histories/{history_id}/contents/{dataset_id}"),
            desc="dataset state",
            assert_ok=assert_ok,
            timeout=timeout,
        )

    def create_object_store_raw(self, payload: dict[str, Any]) -> Response:
        response = self._post(
            "/api/object_store_instances",
            payload,
            json=True,
        )
        return response

    def create_object_store(self, payload: dict[str, Any]) -> dict[str, Any]:
        response = self.create_object_store_raw(payload)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def upgrade_object_store_raw(self, id: str, payload: dict[str, Any]) -> Response:
        response = self._put(
            f"/api/object_store_instances/{id}",
            payload,
            json=True,
        )
        return response

    def upgrade_object_store(self, id: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self.upgrade_object_store_raw(id, payload)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    # same implementation client side, slightly different types...
    update_object_store_raw = upgrade_object_store_raw
    update_object_store = upgrade_object_store

    def selectable_object_stores(self) -> list[dict[str, Any]]:
        selectable_object_stores_response = self._get("object_stores?selectable=true")
        selectable_object_stores_response.raise_for_status()
        selectable_object_stores = selectable_object_stores_response.json()
        return selectable_object_stores

    def selectable_object_store_ids(self) -> list[str]:
        selectable_object_stores = self.selectable_object_stores()
        selectable_object_store_ids = [s["object_store_id"] for s in selectable_object_stores]
        return selectable_object_store_ids

    def new_page(
        self, slug: str = "mypage", title: str = "MY PAGE", content_format: str = "html", content: str | None = None
    ) -> dict[str, Any]:
        page_response = self.new_page_raw(slug=slug, title=title, content_format=content_format, content=content)
        api_asserts.assert_status_code_is(page_response, 200)
        return page_response.json()

    def new_page_raw(
        self, slug: str = "mypage", title: str = "MY PAGE", content_format: str = "html", content: str | None = None
    ) -> Response:
        page_request = self.new_page_payload(slug=slug, title=title, content_format=content_format, content=content)
        page_response = self._post("pages", page_request, json=True)
        return page_response

    def new_page_payload(
        self, slug: str = "mypage", title: str = "MY PAGE", content_format: str = "html", content: str | None = None
    ) -> dict[str, str]:
        if content is None:
            if content_format == "html":
                content = "<p>Page!</p>"
            else:
                content = "*Page*\n\n"
        request = dict(
            slug=slug,
            title=title,
            content=content,
            content_format=content_format,
        )
        return request

    # --- History Page helpers (pages attached to histories) ---

    def new_history_page_raw(
        self,
        history_id: str,
        title: str | None = None,
        content: str = "",
        content_format: str = "markdown",
    ) -> Response:
        payload: dict[str, Any] = {
            "history_id": history_id,
            "content": content,
            "content_format": content_format,
        }
        if title:
            payload["title"] = title
        return self._post("pages", payload, json=True)

    def new_history_page(
        self,
        history_id: str,
        title: str | None = None,
        content: str = "",
        content_format: str = "markdown",
    ) -> dict[str, Any]:
        response = self.new_history_page_raw(history_id, title=title, content=content, content_format=content_format)
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def new_notebook_referencing(
        self,
        history_id: str,
        output_ids: list[str] | None = None,
        collection_ids: list[str] | None = None,
        job_ids: list[str] | None = None,
        icj_ids: list[str] | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Create a history-attached page (notebook) whose markdown references the
        given dataset outputs (history_dataset_display), dataset collection
        outputs (history_dataset_collection_display), and/or jobs via a job
        directive (job_metrics) by job id or implicit collection jobs id."""
        blocks = [
            f"```galaxy\nhistory_dataset_display(history_dataset_id={output_id})\n```" for output_id in output_ids or []
        ]
        blocks += [
            f"```galaxy\nhistory_dataset_collection_display(history_dataset_collection_id={collection_id})\n```"
            for collection_id in collection_ids or []
        ]
        blocks += [f"```galaxy\njob_metrics(job_id={job_id})\n```" for job_id in job_ids or []]
        blocks += [f"```galaxy\njob_metrics(implicit_collection_jobs_id={icj_id})\n```" for icj_id in icj_ids or []]
        content = "# Analysis\n\n" + "\n".join(blocks) + "\n"
        return self.new_history_page(history_id, title=title, content=content)

    def get_history_page(self, page_id: str) -> dict[str, Any]:
        response = self._get(f"pages/{page_id}")
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def list_history_pages(self, history_id: str) -> list[dict[str, Any]]:
        response = self._get("pages", data={"history_id": history_id, "show_own": True, "show_published": False})
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def update_history_page_raw(
        self,
        page_id: str,
        content: str,
        title: str | None = None,
        edit_source: str | None = None,
    ) -> Response:
        payload: dict[str, Any] = {"content": content, "content_format": "markdown"}
        if title:
            payload["title"] = title
        if edit_source:
            payload["edit_source"] = edit_source
        return self._put(f"pages/{page_id}", payload, json=True)

    def update_history_page(
        self,
        page_id: str,
        content: str,
        title: str | None = None,
        edit_source: str | None = None,
    ) -> dict[str, Any]:
        response = self.update_history_page_raw(page_id, content=content, title=title, edit_source=edit_source)
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def delete_history_page(self, page_id: str) -> None:
        response = self._delete(f"pages/{page_id}")
        api_asserts.assert_status_code_is(response, 204)

    def list_page_revisions(self, page_id: str) -> list[dict[str, Any]]:
        response = self._get(f"pages/{page_id}/revisions")
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def revert_page_revision(self, page_id: str, revision_id: str) -> dict[str, Any]:
        response = self._post(f"pages/{page_id}/revisions/{revision_id}/revert", json=True)
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def send_page_chat_raw(
        self,
        page_id: str,
        query: str,
        agent_type: str = "page_assistant",
        exchange_id: str | None = None,
    ):
        payload: dict[str, Any] = {"query": query, "page_id": page_id}
        if exchange_id is not None:
            payload["exchange_id"] = exchange_id
        return self._post(f"chat?agent_type={agent_type}", payload, json=True)

    def send_page_chat(
        self,
        page_id: str,
        query: str,
        agent_type: str = "page_assistant",
        exchange_id: str | None = None,
    ) -> dict[str, Any]:
        response = self.send_page_chat_raw(page_id, query, agent_type=agent_type, exchange_id=exchange_id)
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def get_page_chat_history_raw(self, page_id: str):
        return self._get(f"chat/page/{page_id}/history")

    def get_page_chat_history(self, page_id: str) -> list[dict[str, Any]]:
        response = self.get_page_chat_history_raw(page_id)
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def export_history_to_uri_async(
        self,
        history_id: str,
        target_uri: str,
        model_store_format: str = "tgz",
        include_files: bool = True,
        ignore_errors: bool | None = None,
    ):
        url = f"histories/{history_id}/write_store"
        payload: dict[str, Any] = dict(
            target_uri=target_uri, include_files=include_files, model_store_format=model_store_format
        )
        if ignore_errors is not None:
            payload["ignore_errors"] = ignore_errors
        download_response = self._post(url, payload, json=True)
        api_asserts.assert_status_code_is_ok(download_response)
        task_ok = self.wait_on_task(download_response)
        assert task_ok, f"Task: Writing history to {target_uri} task failed"

    def import_history_from_uri_async(self, target_uri: str, model_store_format: str):
        import_async_response = self.create_from_store_async(
            store_path=target_uri, model_store_format=model_store_format
        )
        task_id = import_async_response["id"]
        task_ok = self.wait_on_task_id(task_id)
        assert task_ok, f"Task: Import history from {target_uri} failed"

    def download_history_to_store(self, history_id: str, extension: str = "tgz", serve_file: bool = False):
        url = f"histories/{history_id}/prepare_store_download"
        download_response = self._post(url, dict(include_files=False, model_store_format=extension), json=True)
        storage_request_id = self.assert_download_request_ok(download_response)
        self.wait_for_download_ready(storage_request_id)
        if serve_file:
            return self._get_to_tempfile(f"short_term_storage/{storage_request_id}")
        else:
            return storage_request_id

    def get_history_export_tasks(self, history_id: str):
        headers = {"accept": "application/vnd.galaxy.task.export+json"}
        response = self._get(f"histories/{history_id}/exports", headers=headers)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def make_page_public(self, page_id: str) -> dict[str, Any]:
        using_requirement("new_published_objects")
        sharing_response = self._put(f"pages/{page_id}/publish")
        assert sharing_response.status_code == 200
        return sharing_response.json()

    def wait_for_export_task_on_record(self, export_record):
        if export_record["preparing"]:
            assert export_record["task_uuid"]
            self.wait_on_task_id(export_record["task_uuid"])

    def archive_history(
        self, history_id: str, export_record_id: str | None = None, purge_history: bool | None = False
    ) -> Response:
        payload = (
            {
                "archive_export_id": export_record_id,
                "purge_history": purge_history,
            }
            if export_record_id is not None or purge_history is not None
            else None
        )
        archive_response = self._post(f"histories/{history_id}/archive", data=payload, json=True)
        return archive_response

    def restore_archived_history(self, history_id: str, force: bool | None = None) -> Response:
        restore_response = self._put(f"histories/{history_id}/archive/restore{f'?force={force}' if force else ''}")
        return restore_response

    def get_archived_histories(self, query: str | None = None) -> list[dict[str, Any]]:
        if query:
            query = f"?{query}"
        index_response = self._get(f"histories/archived{query if query else ''}")
        index_response.raise_for_status()
        return index_response.json()


class GalaxyInteractorHttpMixin:
    galaxy_interactor: ApiTestInteractor

    @property
    def _api_key(self):
        return self.galaxy_interactor.api_key

    def _post(
        self, route, data=None, files=None, headers=None, admin=False, json: bool = False, anon: bool = False
    ) -> Response:
        return self.galaxy_interactor.post(route, data, files=files, admin=admin, headers=headers, json=json, anon=anon)

    def _put(self, route, data=None, headers=None, admin=False, json: bool = False):
        return self.galaxy_interactor.put(route, data, headers=headers, admin=admin, json=json)

    def _get(self, route, data=None, headers=None, admin=False):
        if data is None:
            data = {}

        return self.galaxy_interactor.get(route, data=data, headers=headers, admin=admin)

    def _delete(self, route, data=None, headers=None, admin=False, json: bool = False):
        if data is None:
            data = {}

        return self.galaxy_interactor.delete(route, data=data, headers=headers, admin=admin, json=json)


class DatasetPopulator(GalaxyInteractorHttpMixin, BaseDatasetPopulator):
    def __init__(self, galaxy_interactor: ApiTestInteractor) -> None:
        self.galaxy_interactor = galaxy_interactor

    def _summarize_history(self, history_id):
        self.galaxy_interactor._summarize_history(history_id)

    @contextlib.contextmanager
    def _test_history(
        self,
        require_new: bool = True,
        cleanup_callback: Callable[[str], None] | None = None,
        name: str | None = None,
    ) -> Generator[str, None, None]:
        with self.galaxy_interactor.test_history(
            require_new=require_new, cleanup_callback=cleanup_callback, name=name
        ) as history_id:
            yield history_id


class BaseCredentialsPopulator(BasePopulator):
    """Abstract base class for credential operations in Galaxy tests."""

    DEFAULT_SOURCE_TYPE = "tool"
    DEFAULT_SOURCE_VERSION = "test"
    DEFAULT_SERVICE_NAME = "service1"
    DEFAULT_SERVICE_VERSION = "v1"

    def build_credentials_payload(
        self,
        tool_id: str,
        variables: list,
        secrets: list,
        source_type: str = DEFAULT_SOURCE_TYPE,
        source_version: str = DEFAULT_SOURCE_VERSION,
        service_name: str = DEFAULT_SERVICE_NAME,
        service_version: str = DEFAULT_SERVICE_VERSION,
        group_name: str | None = None,
    ) -> dict:
        """Build and return a credentials payload dict without posting it."""
        if group_name is None:
            group_name = random_name()
        return {
            "source_type": source_type,
            "source_id": tool_id,
            "source_version": source_version,
            "service_credential": {
                "name": service_name,
                "version": service_version,
                "group": {
                    "name": group_name,
                    "variables": [dict(v) for v in variables],
                    "secrets": [dict(s) for s in secrets],
                },
            },
        }

    def post_credentials(self, payload: dict, expected_status: int = 200, anon: bool = False) -> dict:
        """Post credentials payload, assert expected status, and return the response JSON."""
        response = self._post("/api/users/current/credentials", data=payload, json=True, anon=anon)
        api_asserts.assert_status_code_is(response, expected_status)
        return response.json()

    def create_credentials(
        self,
        tool_id: str,
        variables: list,
        secrets: list,
        expected_status: int = 200,
        anon: bool = False,
        **kwargs,
    ) -> dict:
        """Build and post credentials in one step. Returns response JSON."""
        payload = self.build_credentials_payload(tool_id=tool_id, variables=variables, secrets=secrets, **kwargs)
        return self.post_credentials(payload, expected_status=expected_status, anon=anon)

    def list_credentials(
        self,
        source_type: str | None = None,
        source_id: str | None = None,
        include_definition: bool = False,
        expected_status: int = 200,
    ) -> list:
        """Return credentials for the current user, optionally filtered by source or definition."""
        params = []
        if source_type is not None:
            params.append(f"source_type={source_type}")
        if source_id is not None:
            params.append(f"source_id={source_id}")
        if include_definition:
            params.append("include_definition=true")
        url = "/api/users/current/credentials"
        if params:
            url += "?" + "&".join(params)
        response = self._get(url)
        api_asserts.assert_status_code_is(response, expected_status)
        return response.json()

    def get_credentials(self, source_type: str, source_id: str) -> list:
        """Return credentials list for the given source."""
        return self.list_credentials(source_type=source_type, source_id=source_id)

    def update_credentials_group(
        self, user_credentials_id: str, group_id: str, payload: dict, expected_status: int = 200
    ) -> dict:
        """PUT /api/users/current/credentials/{id}/groups/{gid} and return response JSON."""
        response = self._put(
            f"/api/users/current/credentials/{user_credentials_id}/groups/{group_id}", data=payload, json=True
        )
        api_asserts.assert_status_code_is(response, expected_status)
        return response.json()

    def select_current_group(
        self,
        source_type: str,
        source_id: str,
        source_version: str,
        user_credentials_id: str,
        current_group_id: str | None,
        expected_status: int = 204,
    ) -> None:
        """PUT /api/users/current/credentials to select (or unset) the current group."""
        payload = {
            "source_type": source_type,
            "source_id": source_id,
            "source_version": source_version,
            "service_credentials": [{"user_credentials_id": user_credentials_id, "current_group_id": current_group_id}],
        }
        response = self._put("/api/users/current/credentials", data=payload, json=True)
        api_asserts.assert_status_code_is(response, expected_status)

    def delete_service_credentials(self, user_credentials_id: str, expected_status: int = 204) -> None:
        """DELETE /api/users/current/credentials/{id}."""
        response = self._delete(f"/api/users/current/credentials/{user_credentials_id}")
        api_asserts.assert_status_code_is(response, expected_status)

    def delete_credentials_group(self, user_credentials_id: str, group_id: str, expected_status: int = 204) -> None:
        """DELETE /api/users/current/credentials/{id}/groups/{gid}."""
        response = self._delete(f"/api/users/current/credentials/{user_credentials_id}/groups/{group_id}")
        api_asserts.assert_status_code_is(response, expected_status)

    def setup_credentials_context(
        self,
        tool_id: str,
        variables: list,
        secrets: list,
        service_name: str = DEFAULT_SERVICE_NAME,
        service_version: str = DEFAULT_SERVICE_VERSION,
        group_name: str = "default",
        source_version: str = DEFAULT_SOURCE_VERSION,
    ) -> list:
        """Create credentials and return a ready-to-use credentials_context list for tool execution.

        Idempotent: if the service credentials and group already exist (e.g. from a prior test
        in the same server session), reuses them instead of failing with a 409 conflict.
        Also selects the group as the current group so server-side resolution
        (e.g. during workflow execution) can find it via current_group_id.
        """
        # Check whether credentials already exist for this service.
        existing = self.get_credentials("tool", tool_id)
        user_cred_entry = next(
            (c for c in existing if c.get("name") == service_name and c.get("version") == service_version),
            None,
        )
        if user_cred_entry:
            user_credentials_id = user_cred_entry["id"]
            created_group = next(
                (g for g in user_cred_entry.get("groups", []) if g["name"] == group_name),
                None,
            )
            if created_group is None:
                # User credentials exist but this group doesn't — create only the group.
                created_group = self.create_credentials(
                    tool_id=tool_id,
                    variables=variables,
                    secrets=secrets,
                    service_name=service_name,
                    service_version=service_version,
                    group_name=group_name,
                    source_version=source_version,
                )
        else:
            created_group = self.create_credentials(
                tool_id=tool_id,
                variables=variables,
                secrets=secrets,
                service_name=service_name,
                service_version=service_version,
                group_name=group_name,
                source_version=source_version,
            )
            credentials_list = self.get_credentials("tool", tool_id)
            user_credentials_id = credentials_list[0]["id"]
        self.select_current_group(
            source_type="tool",
            source_id=tool_id,
            source_version=source_version,
            user_credentials_id=user_credentials_id,
            current_group_id=created_group["id"],
        )
        return [
            {
                "user_credentials_id": user_credentials_id,
                "name": service_name,
                "version": service_version,
                "selected_group": {
                    "id": created_group["id"],
                    "name": created_group["name"],
                },
            }
        ]


class CredentialsPopulator(GalaxyInteractorHttpMixin, BaseCredentialsPopulator):
    def __init__(self, galaxy_interactor: ApiTestInteractor) -> None:
        self.galaxy_interactor = galaxy_interactor


# Things gxformat2 knows how to upload as workflows
YamlContentT = StrPath | dict


class BaseWorkflowPopulator(BasePopulator):
    dataset_populator: BaseDatasetPopulator
    dataset_collection_populator: "BaseDatasetCollectionPopulator"

    @abstractmethod
    def import_workflow(self, workflow, **kwds) -> dict[str, Any]: ...

    def load_workflow(self, name: str, content: str = workflow_str, add_pja=False) -> dict:
        workflow = json.loads(content)
        workflow["name"] = name
        if add_pja:
            tool_step = workflow["steps"]["2"]
            tool_step["post_job_actions"]["RenameDatasetActionout_file1"] = dict(
                action_type="RenameDatasetAction",
                output_name="out_file1",
                action_arguments=dict(newname="foo ${replaceme}"),
            )
        return workflow

    def load_random_x2_workflow(self, name: str) -> dict:
        return self.load_workflow(name, content=workflow_random_x2_str)

    def load_workflow_from_resource(self, name: str, filename: str | None = None) -> dict:
        if filename is None:
            filename = f"data/{name}.ga"
        content = resource_string(__name__, filename)
        return self.load_workflow(name, content=content)

    def simple_workflow(self, name: str, **create_kwds) -> str:
        workflow = self.load_workflow(name)
        return self.create_workflow(workflow, **create_kwds)

    def import_workflow_from_path_raw(self, from_path: str, object_id: str | None = None) -> Response:
        data = dict(
            from_path=from_path,
            object_id=object_id,
        )
        import_response = self._post("workflows", data=data)
        return import_response

    def import_workflow_from_path(self, from_path: str, object_id: str | None = None) -> str:
        import_response = self.import_workflow_from_path_raw(from_path, object_id)
        api_asserts.assert_status_code_is(import_response, 200)
        return import_response.json()["id"]

    def create_workflow(self, workflow: dict[str, Any], **create_kwds) -> str:
        upload_response = self.create_workflow_response(workflow, **create_kwds)
        api_asserts.assert_status_code_is(upload_response, 200)
        uploaded_workflow_id = upload_response.json()["id"]
        return uploaded_workflow_id

    def create_workflow_response(self, workflow: dict[str, Any], **create_kwds) -> Response:
        data = dict(workflow=json.dumps(workflow), **create_kwds)
        upload_response = self._post("workflows/upload", data=data)
        return upload_response

    def upload_yaml_workflow(self, yaml_content: YamlContentT, **kwds) -> str:
        round_trip_conversion = kwds.get("round_trip_format_conversion", False)
        client_convert = kwds.pop("client_convert", not round_trip_conversion)
        source_type = kwds.get("source_type", None)
        workflow_directory = None

        if source_type == "path":
            assert isinstance(yaml_content, (str, os.PathLike))
            workflow_directory = os.path.abspath(os.path.dirname(yaml_content))
            with open(yaml_content) as f:
                yaml_content = ordered_load(f)

        if client_convert:
            as_python = ordered_load(yaml_content) if not isinstance(yaml_content, dict) else yaml_content
            workflow = python_to_workflow(as_python, galaxy_interface=None, workflow_directory=workflow_directory)
        else:
            workflow = {"yaml_content": yaml_content} if not isinstance(yaml_content, dict) else yaml_content

        if (name := kwds.get("name")) is not None:
            workflow["name"] = name
        import_kwds = {"fill_defaults": kwds.get("fill_defaults", True)}
        if kwds.get("publish"):
            import_kwds["publish"] = True
        if kwds.get("exact_tools"):
            import_kwds["exact_tools"] = True

        result = self.import_workflow(workflow, **import_kwds)
        workflow_id = result["id"]

        if round_trip_conversion:
            workflow_yaml_wrapped = self.download_workflow(workflow_id, style="format2_wrapped_yaml")
            assert "yaml_content" in workflow_yaml_wrapped, workflow_yaml_wrapped
            round_trip_converted_content = workflow_yaml_wrapped["yaml_content"]
            workflow_id = self.upload_yaml_workflow(
                round_trip_converted_content, client_convert=False, round_trip_conversion=False
            )

        return workflow_id

    def wait_for_invocation(
        self,
        workflow_id: str | None,
        invocation_id: str,
        timeout: timeout_type = DEFAULT_TIMEOUT,
        assert_ok: bool = True,
    ) -> str:
        url = f"invocations/{invocation_id}"

        def workflow_state():
            return self._get(url)

        return wait_on_state(workflow_state, desc="workflow invocation state", timeout=timeout, assert_ok=assert_ok)

    def workflow_invocations(self, workflow_id: str, include_nested_invocations=True) -> list[dict[str, Any]]:
        response = self._get(f"workflows/{workflow_id}/invocations")
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def cancel_invocation(self, invocation_id: str):
        response = self._delete(f"invocations/{invocation_id}")
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def history_invocations(self, history_id: str, include_nested_invocations: bool = True) -> list[dict[str, Any]]:
        history_invocations_response = self._get(
            "invocations", {"history_id": history_id, "include_nested_invocations": include_nested_invocations}
        )
        api_asserts.assert_status_code_is(history_invocations_response, 200)
        return history_invocations_response.json()

    def wait_for_history_workflows(
        self,
        history_id: str,
        assert_ok: bool = True,
        timeout: timeout_type = DEFAULT_TIMEOUT,
        expected_invocation_count: int | None = None,
    ) -> None:
        if expected_invocation_count is not None:

            def invocation_count():
                invocations = self.history_invocations(history_id)
                if len(invocations) == expected_invocation_count:
                    return True
                elif len(invocations) > expected_invocation_count:
                    raise AssertionError("More than the expect number of invocations found in workflow")

            wait_on(invocation_count, f"{expected_invocation_count} history invocations")
        for invocation in self.history_invocations(history_id):
            workflow_id = invocation["workflow_id"]
            invocation_id = invocation["id"]
            self.wait_for_workflow(workflow_id, invocation_id, history_id, timeout=timeout, assert_ok=assert_ok)

    def wait_for_workflow(
        self,
        workflow_id: str | None,
        invocation_id: str,
        history_id: str,
        assert_ok: bool = True,
        timeout: timeout_type = DEFAULT_TIMEOUT,
    ) -> None:
        """Wait for a workflow invocation to completely schedule and then history
        to be complete."""
        self.wait_for_invocation(workflow_id, invocation_id, timeout=timeout, assert_ok=assert_ok)
        for step in self.get_invocation(invocation_id)["steps"]:
            if step["subworkflow_invocation_id"]:
                self.wait_for_invocation(None, step["subworkflow_invocation_id"], timeout=timeout, assert_ok=assert_ok)
        self.dataset_populator.wait_for_history_jobs(history_id, assert_ok=assert_ok, timeout=timeout)

    def get_invocation(self, invocation_id, step_details=False):
        r = self._get(f"invocations/{invocation_id}", data={"step_details": step_details})
        r.raise_for_status()
        return r.json()

    def download_invocation_to_store(self, invocation_id, include_files=False, extension="tgz"):
        url = f"invocations/{invocation_id}/prepare_store_download"
        download_response = self._post(url, dict(include_files=include_files, model_store_format=extension), json=True)
        storage_request_id = self.dataset_populator.assert_download_request_ok(download_response)
        self.dataset_populator.wait_for_download_ready(storage_request_id)
        return self._get_to_tempfile(f"short_term_storage/{storage_request_id}")

    def download_invocation_to_uri(self, invocation_id, target_uri, extension="tgz"):
        url = f"invocations/{invocation_id}/write_store"
        download_response = self._post(
            url, dict(target_uri=target_uri, include_files=False, model_store_format=extension), json=True
        )
        api_asserts.assert_status_code_is_ok(download_response)
        task_ok = self.dataset_populator.wait_on_task(download_response)
        assert task_ok, f"waiting on task to write invocation to {target_uri} that failed"

    def create_invocation_from_store_raw(
        self,
        history_id: str,
        store_dict: dict[str, Any] | None = None,
        store_path: str | None = None,
        model_store_format: str | None = None,
    ) -> Response:
        url = "invocations/from_store"
        payload = _store_payload(store_dict=store_dict, store_path=store_path, model_store_format=model_store_format)
        payload["history_id"] = history_id
        create_response = self._post(url, payload, json=True)
        return create_response

    def create_invocation_from_store(
        self,
        history_id: str,
        store_dict: dict[str, Any] | None = None,
        store_path: str | None = None,
        model_store_format: str | None = None,
    ) -> list[dict[str, Any]]:
        create_response = self.create_invocation_from_store_raw(
            history_id, store_dict=store_dict, store_path=store_path, model_store_format=model_store_format
        )
        api_asserts.assert_status_code_is_ok(create_response)
        return create_response.json()

    def validate_biocompute_object(
        self, bco, expected_schema_version="https://w3id.org/ieee/ieee-2791-schema/2791object.json"
    ):
        JsonSchemaValidator.validate_using_vendored_schema(bco, expected_schema_version)

    def get_ro_crate(self, invocation_id, include_files=False):
        crate_response = self.download_invocation_to_store(
            invocation_id=invocation_id, include_files=include_files, extension="rocrate.zip"
        )
        return ROCrate(crate_response)

    def invoke_workflow_raw(self, workflow_id: str, request: dict, assert_ok: bool = False) -> Response:
        url = f"workflows/{workflow_id}/invocations"
        invocation_response = self._post(url, data=request, json=True)
        if assert_ok:
            api_asserts.assert_status_code_is_ok(invocation_response)
        return invocation_response

    def invoke_workflow(
        self,
        workflow_id: str,
        history_id: str | None = None,
        inputs: dict | None = None,
        request: dict | None = None,
        inputs_by: str = "step_index",
    ) -> Response:
        if inputs is None:
            inputs = {}

        if request is None:
            request = {}

        if history_id:
            request["history"] = f"hist_id={history_id}"
        # else history may be in request...

        if inputs:
            request["inputs"] = json.dumps(inputs)
            request["inputs_by"] = inputs_by
        invocation_response = self.invoke_workflow_raw(workflow_id, request)
        return invocation_response

    def invoke_single_input_workflow_raw(self, history_id: str, src: str, input_id: str) -> Response:
        """Invoke a step-less workflow whose only input, ``input1``, is the referenced dataset or collection."""
        input_type = "collection" if src == "hdca" else "data"
        workflow_id = self.upload_yaml_workflow(f"""
class: GalaxyWorkflow
inputs:
  input1: {input_type}
steps: []
""")
        return self.invoke_workflow(
            workflow_id, history_id=history_id, inputs={"input1": {"src": src, "id": input_id}}, inputs_by="name"
        )

    def invoke_workflow_and_assert_ok(
        self,
        workflow_id: str,
        history_id: str | None = None,
        inputs: dict | None = None,
        request: dict | None = None,
        inputs_by: str = "step_index",
    ) -> str:
        invocation_response = self.invoke_workflow(
            workflow_id, history_id=history_id, inputs=inputs, request=request, inputs_by=inputs_by
        )
        api_asserts.assert_status_code_is(invocation_response, 200)
        invocation_id = invocation_response.json()["id"]
        return invocation_id

    def invoke_workflow_and_wait(
        self,
        workflow_id: str,
        history_id: str | None = None,
        inputs: dict | None = None,
        request: dict | None = None,
        assert_ok: bool = True,
    ) -> Response:
        invoke_return = self.invoke_workflow(workflow_id, history_id=history_id, inputs=inputs, request=request)
        assert invoke_return.status_code < 300, invoke_return.json()
        invoke_return.raise_for_status()
        invocation_id = invoke_return.json()["id"]

        if history_id is None and request:
            history_id = request.get("history_id")
        if history_id is None and request:
            history_id = request["history"]
            history_id = history_id.removeprefix("hist_id=")
        assert history_id
        self.wait_for_workflow(workflow_id, invocation_id, history_id, assert_ok=assert_ok)
        return invoke_return

    def workflow_report_json(self, workflow_id: str, invocation_id: str) -> dict:
        response = self._get(f"workflows/{workflow_id}/invocations/{invocation_id}/report")
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def workflow_report_pdf(self, invocation_id: str) -> Response:
        prepare_response = self._post(f"invocations/{invocation_id}/report/prepare_pdf_download")
        storage_request_id = self.dataset_populator.assert_download_request_ok(prepare_response)
        self.dataset_populator.wait_for_download_ready(storage_request_id)
        response = self._get(f"short_term_storage/{storage_request_id}")
        api_asserts.assert_status_code_is(response, 200)
        return response

    def download_workflow_raw(
        self,
        workflow_id: str,
        style: str | None = None,
        history_id: str | None = None,
        instance: bool | None = None,
        version: int | None = None,
        preserve_external_subworkflow_links: bool | None = None,
    ) -> Response:
        params: dict[str, Any] = {}
        if style is not None:
            params["style"] = style
        if history_id is not None:
            params["history_id"] = history_id
        if instance is not None:
            params["instance"] = instance
        if version is not None:
            params["version"] = version
        if preserve_external_subworkflow_links is not None:
            params["preserve_external_subworkflow_links"] = preserve_external_subworkflow_links
        return self._get(f"workflows/{workflow_id}/download", data=params)

    def download_workflow(
        self,
        workflow_id: str,
        style: str | None = None,
        history_id: str | None = None,
        instance: bool | None = None,
        version: int | None = None,
        preserve_external_subworkflow_links: bool | None = None,
    ) -> dict:
        response = self.download_workflow_raw(
            workflow_id,
            style=style,
            history_id=history_id,
            instance=instance,
            version=version,
            preserve_external_subworkflow_links=preserve_external_subworkflow_links,
        )
        api_asserts.assert_status_code_is(response, 200)
        if style != "format2":
            return response.json()
        else:
            return ordered_load(response.text)

    def invocation_to_request(self, invocation_id: str):
        request_response = self._get(f"invocations/{invocation_id}/request")
        api_asserts.assert_status_code_is_ok(request_response)
        return request_response.json()

    def set_tags(self, workflow_id: str, tags: list[str]) -> None:
        update_payload = {"tags": tags}
        response = self.update_workflow(workflow_id, update_payload)
        response.raise_for_status()

    def update_workflow(self, workflow_id: str, workflow_object: dict) -> Response:
        return self.update_workflow_fields(workflow_id, {"workflow": workflow_object})

    def update_workflow_fields(self, workflow_id: str, fields: dict, admin: bool = False) -> Response:
        """PUT ``fields`` as top-level payload keys, the shape the client sends."""
        return self._put(f"workflows/{workflow_id}", fields, admin=admin, json=True)

    def set_workflow_menu(self, workflow_ids: list[str]) -> Response:
        return self._put("workflows/menu", {"workflow_ids": workflow_ids}, json=True)

    def refactor_workflow(
        self,
        workflow_id: str,
        actions: list,
        dry_run: bool | None = None,
        style: str | None = None,
        version: int | None = None,
    ) -> Response:
        data: dict[str, Any] = dict(
            actions=actions,
        )
        if style is not None:
            data["style"] = style
        if dry_run is not None:
            data["dry_run"] = dry_run
        if version is not None:
            data["version"] = version
        raw_url = f"workflows/{workflow_id}/refactor"
        put_response = self._put(raw_url, data, json=True)
        return put_response

    @contextlib.contextmanager
    def export_for_update(self, workflow_id):
        workflow_object = self.download_workflow(workflow_id)
        yield workflow_object
        put_respose = self.update_workflow(workflow_id, workflow_object)
        put_respose.raise_for_status()

    def run_workflow(
        self,
        has_workflow: YamlContentT,
        test_data: str | dict | None = None,
        history_id: str | None = None,
        wait: bool = True,
        source_type: str | None = None,
        jobs_descriptions=None,
        expected_response: int = 200,
        assert_ok: bool = True,
        client_convert: bool | None = None,
        extra_invocation_kwds: dict[str, Any] | None = None,
        round_trip_format_conversion: bool = False,
        invocations: int = 1,
        use_cached_job: bool = False,
        copy_inputs_to_history: bool = False,
        job_dir: str | None = None,
        test_data_format: Literal["cwl_style"] | None = None,
        timeout: timeout_type = DEFAULT_TIMEOUT,
    ):
        """High-level wrapper around workflow API, etc. to invoke format 2 workflows.

        ``test_data_format="cwl_style"`` opts in to strict CWL-style semantics:
        staging goes through :func:`stage_inputs` unconditionally. It stages the
        values of the workflow's data and collection inputs and sends the values
        of its parameter inputs as given. Legacy ``type: File``/``raw``/
        ``Directory`` dict forms are rejected at this layer so callers migrate
        fixtures to ``class: File`` + ``path``/``location``/``contents``.
        With the default ``None`` a job that has a ``class:`` value or a list is
        staged the same way, and any other job goes through :func:`load_data_dict`.
        """
        workflow_populator = self
        if client_convert is None:
            client_convert = not round_trip_format_conversion

        workflow_id = workflow_populator.upload_yaml_workflow(
            has_workflow,
            source_type=source_type,
            client_convert=client_convert,
            round_trip_format_conversion=round_trip_format_conversion,
        )

        if test_data is None:
            if jobs_descriptions is None:
                assert source_type != "path"
                if isinstance(has_workflow, dict):
                    jobs_descriptions = has_workflow
                else:
                    assert isinstance(has_workflow, str)
                    jobs_descriptions = yaml.safe_load(has_workflow)

            test_data_dict = jobs_descriptions.get("test_data", {})
        elif not isinstance(test_data, dict):
            test_data_dict = yaml.safe_load(test_data)
        else:
            test_data_dict = test_data

        parameters = test_data_dict.pop("step_parameters", {})
        replacement_parameters = test_data_dict.pop("replacement_parameters", {})
        if history_id is None:
            history_id = self.dataset_populator.new_history()
        use_stage_inputs = test_data_format == "cwl_style" or _uses_class_syntax(test_data_dict)
        if use_stage_inputs:
            job_copy = dict(test_data_dict)
            raw_params = {}
            for k, v in list(job_copy.items()):
                if isinstance(v, dict) and v.get("type") == "raw":
                    if test_data_format == "cwl_style":
                        raise ValueError(
                            f"Legacy 'type: raw' form in job input '{k}' is not allowed with "
                            "test_data_format='cwl_style'. Use a bare scalar value."
                        )
                    raw_params[k] = v["value"]
                    del job_copy[k]
                elif test_data_format == "cwl_style" and isinstance(v, dict) and v.get("type") in ("File", "Directory"):
                    raise ValueError(
                        f"Legacy 'type: {v['type']}' form in job input '{k}' is not allowed with "
                        "test_data_format='cwl_style'. Use 'class: File' + path/location/contents."
                    )
            # The workflow declares which inputs take datasets or collections; the values of
            # parameter inputs are sent as given.
            input_models = workflow_input_models(workflow_input_kinds(self.download_workflow(workflow_id)))
            staged_job, datasets = stage_inputs(
                self.dataset_populator.galaxy_interactor,
                history_id,
                job_copy,
                use_path_paste=False,
                job_dir=job_dir,
                input_models=input_models,
            )
            if datasets:
                self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            staged_job.update(raw_params)
            label_map = staged_job
            inputs = staged_job
            has_uploads = bool(datasets)
        else:
            inputs, label_map, has_uploads = load_data_dict(
                history_id, test_data_dict, self.dataset_populator, self.dataset_collection_populator
            )
        workflow_request: dict[str, Any] = dict(
            history=f"hist_id={history_id}",
            workflow_id=workflow_id,
        )
        if use_cached_job:
            workflow_request["use_cached_job"] = True
        if copy_inputs_to_history:
            workflow_request["copy_inputs_to_history"] = True
        workflow_request["inputs"] = json.dumps(label_map)
        workflow_request["inputs_by"] = "name"
        if parameters:
            workflow_request["parameters"] = json.dumps(parameters)
            workflow_request["parameters_normalized"] = True
        if replacement_parameters:
            workflow_request["replacement_params"] = json.dumps(replacement_parameters)
        if extra_invocation_kwds is not None:
            workflow_request.update(extra_invocation_kwds)
        if has_uploads:
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)

        return self._request_to_summary(
            history_id,
            workflow_id,
            workflow_request,
            inputs=inputs,
            wait=wait,
            assert_ok=assert_ok,
            invocations=invocations,
            expected_response=expected_response,
            timeout=timeout,
        )

    def rerun(
        self,
        run_jobs_summary: "RunJobsSummary",
        wait: bool = True,
        assert_ok: bool = True,
        use_cached_job: bool = False,
    ) -> "RunJobsSummary":
        history_id = run_jobs_summary.history_id
        invocation_id = run_jobs_summary.invocation_id
        inputs = run_jobs_summary.inputs
        workflow_request = self.invocation_to_request(invocation_id)
        workflow_id = workflow_request["workflow_id"]
        assert workflow_request["history_id"] == history_id
        assert workflow_request["instance"] is True
        if use_cached_job:
            workflow_request["use_cached_job"] = True
        return self._request_to_summary(
            history_id,
            workflow_id,
            workflow_request,
            inputs=inputs,
            wait=wait,
            assert_ok=assert_ok,
            invocations=1,
            expected_response=200,
        )

    def _request_to_summary(
        self,
        history_id: str,
        workflow_id: str,
        workflow_request: dict[str, Any],
        inputs,
        wait: bool,
        assert_ok: bool,
        invocations: int,
        expected_response: int,
        timeout: timeout_type = DEFAULT_TIMEOUT,
    ):
        workflow_populator = self
        assert invocations > 0

        jobs = []
        for _ in range(invocations):
            invocation_response = workflow_populator.invoke_workflow_raw(workflow_id, workflow_request)
            api_asserts.assert_status_code_is(invocation_response, expected_response)
            invocation = invocation_response.json()
            if expected_response != 200:
                assert not assert_ok
                return invocation
            invocation_id = invocation.get("id")
            if invocation_id:
                # Wait for workflow to become fully scheduled and then for all jobs
                # complete.
                if wait:
                    if assert_ok:
                        workflow_populator.wait_for_invocation_and_completion(invocation_id, timeout=timeout)
                    else:
                        workflow_populator.wait_for_workflow(
                            workflow_id, invocation_id, history_id, assert_ok=assert_ok, timeout=timeout
                        )
                jobs.extend(self.dataset_populator.invocation_jobs(invocation_id))

        return RunJobsSummary(
            history_id=history_id,
            workflow_id=workflow_id,
            invocation_id=invocation_id,
            inputs=inputs,
            jobs=jobs,
            invocation=invocation,
            workflow_request=workflow_request,
        )

    def dump_workflow(self, workflow_id, style=None):
        raw_workflow = self.download_workflow(workflow_id, style=style)
        if style == "format2_wrapped_yaml":
            print(raw_workflow["yaml_content"])
        else:
            print(json.dumps(raw_workflow, sort_keys=True, indent=2))

    def workflow_inputs(self, workflow_id: str) -> dict[str, dict[str, Any]]:
        workflow_show_response = self._get(f"workflows/{workflow_id}")
        api_asserts.assert_status_code_is_ok(workflow_show_response)
        workflow_inputs = workflow_show_response.json()["inputs"]
        return workflow_inputs

    def build_ds_map(self, workflow_id: str, label_map: dict[str, Any]) -> str:
        workflow_inputs = self.workflow_inputs(workflow_id)
        ds_map = {}
        for key, value in workflow_inputs.items():
            label = value["label"]
            if label in label_map:
                ds_map[key] = label_map[label]
        return json.dumps(ds_map)

    def setup_workflow_run(
        self,
        workflow: dict[str, Any] | None = None,
        inputs_by: str = "step_id",
        history_id: str | None = None,
        workflow_id: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        ds_entry = self.dataset_populator.ds_entry
        if not workflow_id:
            assert workflow, "If workflow_id not specified, must specify a workflow dictionary to load"
            workflow_id = self.create_workflow(workflow)
        if not history_id:
            history_id = self.dataset_populator.new_history()
        hda1: dict[str, Any] | None = None
        hda2: dict[str, Any] | None = None
        label_map: dict[str, Any] | None = None
        if inputs_by != "url":
            hda1 = self.dataset_populator.new_dataset(history_id, content="1 2 3", wait=True)
            hda2 = self.dataset_populator.new_dataset(history_id, content="4 5 6", wait=True)
            label_map = {"WorkflowInput1": ds_entry(hda1), "WorkflowInput2": ds_entry(hda2)}
        workflow_request = dict(
            history=f"hist_id={history_id}",
        )
        if inputs_by == "step_id":
            assert label_map
            ds_map = self.build_ds_map(workflow_id, label_map)
            workflow_request["ds_map"] = ds_map
        elif inputs_by == "step_index":
            assert hda1
            assert hda2
            index_map = {"0": ds_entry(hda1), "1": ds_entry(hda2)}
            workflow_request["inputs"] = json.dumps(index_map)
            workflow_request["inputs_by"] = "step_index"
        elif inputs_by == "name":
            assert label_map
            workflow_request["inputs"] = json.dumps(label_map)
            workflow_request["inputs_by"] = "name"
        elif inputs_by in ["step_uuid", "uuid_implicitly"]:
            assert hda1
            assert hda2
            assert workflow, f"Must specify workflow for this inputs_by {inputs_by} parameter value"
            uuid_map = {
                workflow["steps"]["0"]["uuid"]: ds_entry(hda1),
                workflow["steps"]["1"]["uuid"]: ds_entry(hda2),
            }
            workflow_request["inputs"] = json.dumps(uuid_map)
            if inputs_by == "step_uuid":
                workflow_request["inputs_by"] = "step_uuid"
        elif inputs_by in ["url", "deferred_url"]:
            input_b64_1 = self.dataset_populator.base64_url_for_string("1 2 3")
            input_b64_2 = self.dataset_populator.base64_url_for_string("4 5 6")
            deferred = inputs_by == "deferred_url"
            inputs = {
                "WorkflowInput1": {"src": "url", "url": input_b64_1, "ext": "txt", "deferred": deferred},
                "WorkflowInput2": {"src": "url", "url": input_b64_2, "ext": "txt", "deferred": deferred},
            }
            workflow_request["inputs"] = json.dumps(inputs)
            workflow_request["inputs_by"] = "name"

        return workflow_request, history_id, workflow_id

    def get_invocation_jobs(self, invocation_id: str) -> list[dict[str, Any]]:
        jobs_response = self._get("jobs", data={"invocation_id": invocation_id})
        api_asserts.assert_status_code_is(jobs_response, 200)
        jobs = jobs_response.json()
        assert isinstance(jobs, list)
        return jobs

    def wait_for_invocation_and_jobs(
        self, history_id: str, workflow_id: str | None, invocation_id: str, assert_ok: bool = True
    ) -> None:
        """Wait for invocation to be scheduled and all jobs to complete.

        .. deprecated::
            Use :meth:`wait_for_invocation_and_completion` for new tests,
            which waits for the invocation to reach the 'completed' state.
        """
        state = self.wait_for_invocation(workflow_id, invocation_id, assert_ok=assert_ok)
        if assert_ok:
            assert state in ("scheduled", "completed"), state
        time.sleep(0.5)
        self.dataset_populator.wait_for_history_jobs(history_id, assert_ok=assert_ok)
        time.sleep(0.5)

    def get_invocation_completion(self, invocation_id: str) -> dict[str, Any] | None:
        """Get completion record for an invocation.

        Returns the completion record if it exists, or None if the invocation
        has not yet completed.
        """
        response = self._get(f"invocations/{invocation_id}/completion")
        api_asserts.assert_status_code_is(response, 200)
        result = response.json()
        return result if result else None

    def wait_for_invocation_and_completion(
        self,
        invocation_id: str,
        timeout: timeout_type = DEFAULT_TIMEOUT,
        assert_ok: bool = True,
    ) -> dict[str, Any]:
        """Wait for invocation to reach 'completed' state and return invocation details.

        This waits for the workflow completion monitor to process the invocation
        and transition it to the 'completed' state. Use this instead of
        wait_for_invocation_and_jobs for new tests.

        Returns the invocation dict with state='completed'.
        """

        def check_completed():
            invocation = self.get_invocation(invocation_id)
            if invocation["state"] == "completed":
                return invocation
            elif assert_ok and invocation["state"] in ("failed", "cancelled"):
                raise AssertionError(f"Invocation reached terminal state: {invocation['state']}")
            return None

        invocation = wait_on(check_completed, "invocation to reach completed state", timeout=timeout)
        return invocation

    def index(
        self,
        show_shared: bool | None = None,
        show_published: bool | None = None,
        sort_by: str | None = None,
        sort_desc: bool | None = None,
        limit: int | None = None,
        offset: int | None = None,
        search: str | None = None,
        skip_step_counts: bool | None = None,
    ):
        endpoint = "workflows?"
        if show_shared is not None:
            endpoint += f"show_shared={show_shared}&"
        if show_published is not None:
            endpoint += f"show_published={show_published}&"
        if sort_by is not None:
            endpoint += f"sort_by={sort_by}&"
        if sort_desc is not None:
            endpoint += f"sort_desc={sort_desc}&"
        if limit is not None:
            endpoint += f"limit={limit}&"
        if offset is not None:
            endpoint += f"offset={offset}&"
        if search is not None:
            endpoint += f"search={search}&"
        if skip_step_counts is not None:
            endpoint += f"skip_step_counts={skip_step_counts}&"
        response = self._get(endpoint)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def index_ids(
        self,
        show_shared: bool | None = None,
        show_published: bool | None = None,
        sort_by: str | None = None,
        sort_desc: bool | None = None,
        limit: int | None = None,
        offset: int | None = None,
        search: str | None = None,
    ):
        workflows = self.index(
            show_shared=show_shared,
            show_published=show_published,
            sort_by=sort_by,
            sort_desc=sort_desc,
            limit=limit,
            offset=offset,
            search=search,
        )
        return [w["id"] for w in workflows]

    def share_with_user(self, workflow_id: str, user_id_or_email: str):
        data = {"user_ids": [user_id_or_email]}
        response = self._put(f"workflows/{workflow_id}/share_with_users", data, json=True)
        api_asserts.assert_status_code_is_ok(response)


class Cat1Run(NamedTuple):
    inputs: tuple[dict[str, Any], dict[str, Any]]
    job_id: str
    output_id: str


class RunJobsSummary(NamedTuple):
    history_id: str
    workflow_id: str
    invocation_id: str
    inputs: dict
    jobs: list
    invocation: dict
    workflow_request: dict

    def jobs_for_tool(self, tool_id):
        return [j for j in self.jobs if j["tool_id"] == tool_id]


class WorkflowPopulator(GalaxyInteractorHttpMixin, BaseWorkflowPopulator):
    def __init__(self, galaxy_interactor):
        self.galaxy_interactor = galaxy_interactor
        self.dataset_populator = DatasetPopulator(galaxy_interactor)
        self.dataset_collection_populator = DatasetCollectionPopulator(galaxy_interactor)

    def import_workflow(self, workflow, **kwds) -> dict[str, Any]:
        workflow_str = json.dumps(workflow, indent=4)
        data = {
            "workflow": workflow_str,
        }
        data.update(**kwds)
        upload_response = self._post("workflows", data=data)
        assert upload_response.status_code == 200, upload_response.text
        return upload_response.json()

    def build_module(self, step_type: str, content_id: str | None = None, inputs: dict[str, Any] | None = None):
        payload = {"inputs": inputs or {}, "type": step_type, "content_id": content_id}
        response = self._post("workflows/build_module", data=payload, json=True)
        assert response.status_code == 200, response
        return response.json()

    def scaling_workflow_yaml(self, **kwd):
        workflow_dict = self._scale_workflow_dict(**kwd)
        has_workflow = yaml.dump(workflow_dict)
        return has_workflow

    def _scale_workflow_dict(self, workflow_type="simple", **kwd) -> dict[str, Any]:
        if workflow_type == "two_outputs":
            return self._scale_workflow_dict_two_outputs(**kwd)
        elif workflow_type == "wave_simple":
            return self._scale_workflow_dict_wave(**kwd)
        else:
            return self._scale_workflow_dict_simple(**kwd)

    def _scale_workflow_dict_simple(self, **kwd) -> dict[str, Any]:
        collection_size = kwd.get("collection_size", 2)
        workflow_depth = kwd.get("workflow_depth", 3)

        scale_workflow_steps = [
            {"tool_id": "create_input_collection", "state": {"collection_size": collection_size}, "label": "wf_input"},
            {"tool_id": "cat", "state": {"input1": self._link("wf_input", "output")}, "label": "cat_0"},
        ]

        for i in range(workflow_depth):
            link = f"cat_{str(i)}/out_file1"
            scale_workflow_steps.append(
                {"tool_id": "cat", "state": {"input1": self._link(link)}, "label": f"cat_{str(i + 1)}"}
            )

        workflow_dict = {
            "class": "GalaxyWorkflow",
            "inputs": {},
            "steps": scale_workflow_steps,
        }
        return workflow_dict

    def _scale_workflow_dict_two_outputs(self, **kwd) -> dict[str, Any]:
        collection_size = kwd.get("collection_size", 10)
        workflow_depth = kwd.get("workflow_depth", 10)

        scale_workflow_steps = [
            {"tool_id": "create_input_collection", "state": {"collection_size": collection_size}, "label": "wf_input"},
            {
                "tool_id": "cat",
                "state": {"input1": self._link("wf_input"), "input2": self._link("wf_input")},
                "label": "cat_0",
            },
        ]

        for i in range(workflow_depth):
            link1 = f"cat_{str(i)}#out_file1"
            link2 = f"cat_{str(i)}#out_file2"
            scale_workflow_steps.append(
                {"tool_id": "cat", "state": {"input1": self._link(link1), "input2": self._link(link2)}}
            )
        workflow_dict = {
            "class": "GalaxyWorkflow",
            "inputs": {},
            "steps": scale_workflow_steps,
        }
        return workflow_dict

    def _scale_workflow_dict_wave(self, **kwd) -> dict[str, Any]:
        collection_size = kwd.get("collection_size", 10)
        workflow_depth = kwd.get("workflow_depth", 10)

        scale_workflow_steps = [
            {"tool_id": "create_input_collection", "state": {"collection_size": collection_size}, "label": "wf_input"},
            {"tool_id": "cat_list", "state": {"input1": self._link("wf_input", "output")}, "label": "step_1"},
        ]

        for i in range(workflow_depth):
            step = i + 2
            if step % 2 == 1:
                step_dict = {"tool_id": "cat_list", "state": {"input1": self._link(f"step_{step - 1}", "output")}}
            else:
                step_dict = {"tool_id": "split", "state": {"input1": self._link(f"step_{step - 1}", "out_file1")}}
            step_dict["label"] = f"step_{step}"
            scale_workflow_steps.append(step_dict)

        workflow_dict = {
            "class": "GalaxyWorkflow",
            "inputs": {},
            "steps": scale_workflow_steps,
        }
        return workflow_dict

    @staticmethod
    def _link(link: str, output_name: str | None = None) -> dict[str, Any]:
        if output_name is not None:
            link = f"{str(link)}/{output_name}"
        return {"$link": link}

    def make_public(self, workflow_id: str) -> dict:
        using_requirement("new_published_objects")
        sharing_response = self._put(f"workflows/{workflow_id}/publish")
        api_asserts.assert_status_code_is_ok(sharing_response)
        assert sharing_response.status_code == 200
        return sharing_response.json()


class CwlPopulator:
    def __init__(self, dataset_populator: DatasetPopulator, workflow_populator: WorkflowPopulator):
        self.dataset_populator = dataset_populator
        self.workflow_populator = workflow_populator

    def get_conformance_test(self, version: str, doc: str):
        for test in conformance_tests_gen(os.path.join(CWL_TOOL_DIRECTORY, version)):
            if test.get("doc") == doc:
                return test
        raise Exception(f"doc [{doc}] not found")

    def _run_cwl_tool_job(
        self,
        tool_id: str,
        job: dict,
        history_id: str,
        assert_ok: bool = True,
    ) -> CwlToolRun:
        galaxy_tool_id: str | None = tool_id
        tool_uuid = None

        if os.path.exists(tool_id):
            raw_tool_id = os.path.basename(tool_id)
            get_response = self.dataset_populator._get("tools", data=dict(tool_id=raw_tool_id))
            get_response.raise_for_status()
            tool_versions: list[str] = get_response.json()
            if tool_versions:
                galaxy_tool_id = raw_tool_id
            else:
                dynamic_tool = self.dataset_populator.create_tool_from_path(tool_id)
                galaxy_tool_id = None
                tool_uuid = dynamic_tool["uuid"]

        run_response = self.dataset_populator.run_tool_raw(galaxy_tool_id, job, history_id, tool_uuid=tool_uuid)
        if assert_ok:
            run_response.raise_for_status()
        return CwlToolRun(self.dataset_populator, history_id, run_response)

    def _run_cwl_workflow_job(
        self,
        workflow_path: str,
        job: dict,
        history_id: str,
        assert_ok: bool = True,
    ):
        workflow_path, object_id = urllib.parse.urldefrag(workflow_path)
        workflow_id = self.workflow_populator.import_workflow_from_path(workflow_path, object_id)

        request = {
            # TODO: rework tool state corrections so more of these are valid in Galaxy
            # workflows as well, and then make it the default. Or decide they are safe.
            "allow_tool_state_corrections": True,
        }
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs=job, request=request, inputs_by="name"
        )
        return CwlWorkflowRun(self.dataset_populator, self.workflow_populator, history_id, workflow_id, invocation_id)

    def run_cwl_job(
        self,
        artifact: str,
        job_path: str | None = None,
        job: dict | None = None,
        test_data_directory: str | None = None,
        history_id: str | None = None,
        assert_ok: bool = True,
    ) -> CwlRun:
        """
        :param artifact: CWL tool id, or (absolute or relative) path to a CWL
          tool or workflow file
        """
        if history_id is None:
            history_id = self.dataset_populator.new_history()
        artifact_without_id = artifact.split("#", 1)[0]
        if os.path.exists(artifact_without_id):
            tool_or_workflow: Literal["tool", "workflow"] = guess_artifact_type(artifact)
        else:
            # Assume it's a tool id
            tool_or_workflow = "tool"
        if job_path and not os.path.exists(job_path):
            raise ValueError(f"job_path [{job_path}] does not exist")
        if test_data_directory is None and job_path is not None:
            test_data_directory = os.path.dirname(job_path)
        if job_path is not None:
            assert job is None
            with open(job_path) as f:
                job = yaml.safe_load(f)
        elif job is None:
            job = {}
        job, datasets = stage_inputs(
            self.dataset_populator.galaxy_interactor,
            history_id,
            job,
            use_fetch_api=False,
            tool_or_workflow=tool_or_workflow,
            job_dir=test_data_directory,
            by_shape=True,
        )
        if datasets:
            self.dataset_populator.wait_for_history(history_id=history_id, assert_ok=True)
        if tool_or_workflow == "tool":
            run_object = self._run_cwl_tool_job(
                artifact,
                job,
                history_id,
                assert_ok=assert_ok,
            )
        else:
            run_object = self._run_cwl_workflow_job(
                artifact,
                job,
                history_id,
                assert_ok=assert_ok,
            )
        if assert_ok:
            try:
                run_object.wait()
            except Exception:
                self.dataset_populator._summarize_history(history_id)
                raise
        return run_object

    def run_conformance_test(self, version: str, doc: str):
        test = self.get_conformance_test(version, doc)
        directory = test["directory"]
        artifact = os.path.join(directory, test["tool"])
        job_path = test.get("job")
        if job_path is not None:
            job_path = os.path.join(directory, job_path)
        should_fail = test.get("should_fail", False)
        try:
            run = self.run_cwl_job(artifact, job_path=job_path)
        except Exception:
            # Should fail so this is good!
            if should_fail:
                return True
            raise

        if should_fail:
            self.dataset_populator._summarize_history(run.history_id)
            raise Exception("Expected run to fail but it didn't.")

        expected_outputs = test["output"]
        for key, value in expected_outputs.items():
            try:
                actual_output = run.get_output_as_object(key)
                cwltest.compare.compare(value, actual_output)
            except Exception:
                self.dataset_populator._summarize_history(run.history_id)
                raise


class LibraryPopulator:
    def __init__(self, galaxy_interactor):
        self.galaxy_interactor = galaxy_interactor
        self.dataset_populator = DatasetPopulator(galaxy_interactor)

    def get_libraries(self):
        get_response = self.galaxy_interactor.get("libraries")
        return get_response.json()

    def new_private_library(self, name):
        library = self.new_library(name)
        library_id = library["id"]

        role_id = self.user_private_role_id()
        self.set_permissions(library_id, role_id)
        return library

    def create_from_store_raw(self, payload: dict[str, Any]) -> Response:
        using_requirement("admin")
        using_requirement("new_library")
        create_response = self.galaxy_interactor.post("libraries/from_store", payload, json=True, admin=True)
        return create_response

    def create_from_store(
        self, store_dict: dict[str, Any] | None = None, store_path: str | None = None
    ) -> list[dict[str, Any]]:
        payload = _store_payload(store_dict=store_dict, store_path=store_path)
        create_response = self.create_from_store_raw(payload)
        api_asserts.assert_status_code_is_ok(create_response)
        return create_response.json()

    def new_library(self, name):
        using_requirement("new_library")
        using_requirement("admin")
        data = dict(name=name)
        create_response = self.galaxy_interactor.post("libraries", data=data, admin=True, json=True)
        return create_response.json()

    def fetch_single_url_to_folder(self, file_type="auto", assert_ok=True, url: str = FILE_URL):
        history_id, library, destination = self.setup_fetch_to_folder("single_url")
        items = [
            {
                "src": "url",
                "url": url,
                "MD5": FILE_MD5,
                "ext": file_type,
            }
        ]
        targets = [
            {
                "destination": destination,
                "items": items,
            }
        ]
        payload = {
            "history_id": history_id,  # TODO: Shouldn't be needed :(
            "targets": targets,
        }
        return library, self.dataset_populator.fetch(payload, assert_ok=assert_ok)

    def get_permissions(
        self,
        library_id,
        scope: str | None = "current",
        is_library_access: bool | None = False,
        page: int | None = 1,
        page_limit: int | None = 1000,
        q: str | None = None,
        admin: bool | None = True,
    ):
        query = f"&q={q}" if q else ""
        response = self.galaxy_interactor.get(
            f"libraries/{library_id}/permissions?scope={scope}&is_library_access={is_library_access}&page={page}&page_limit={page_limit}{query}",
            admin=admin,
        )
        api_asserts.assert_status_code_is(response, 200)
        return response.json()

    def set_permissions(self, library_id, role_id=None):
        """Old legacy way of setting permissions."""
        perm_list = role_id or []
        permissions = {
            "LIBRARY_ACCESS_in": perm_list,
            "LIBRARY_MODIFY_in": perm_list,
            "LIBRARY_ADD_in": perm_list,
            "LIBRARY_MANAGE_in": perm_list,
        }
        self._set_permissions(library_id, permissions)

    def set_permissions_with_action(self, library_id, role_id=None, action=None):
        perm_list = role_id or []
        action = action or "set_permissions"
        permissions = {
            "action": action,
            "access_ids[]": perm_list,
            "add_ids[]": perm_list,
            "manage_ids[]": perm_list,
            "modify_ids[]": perm_list,
        }
        self._set_permissions(library_id, permissions)

    def set_item_permissions(self, library_id, role_id):
        """Grant add, manage and modify permissions and leave the library accessible to everyone."""
        permissions = {
            "action": "set_permissions",
            "add_ids[]": role_id,
            "manage_ids[]": role_id,
            "modify_ids[]": role_id,
        }
        self._set_permissions(library_id, permissions)

    def new_folder_with_item_permissions(self, library_name: str) -> tuple[dict[str, Any], str]:
        """Create a library the user may add to, manage and modify, and a folder in it as the user."""
        library = self.new_library(library_name)
        self.set_item_permissions(library["id"], self.user_private_role_id())
        create_data = dict(folder_id=library["root_folder_id"], create_type="folder", name="New Folder")
        response = self.galaxy_interactor.post(f"libraries/{library['id']}/contents", data=create_data, json=True)
        api_asserts.assert_status_code_is(response, 200)
        return library, response.json()[0]["id"]

    def get_library_dataset_role_ids(self, library_dataset_id: str) -> dict[str, list[str]]:
        response = self.galaxy_interactor.get(
            f"libraries/datasets/{library_dataset_id}/permissions?scope=current", admin=True
        )
        api_asserts.assert_status_code_is(response, 200)
        return {permission: [role[1] for role in roles] for permission, roles in response.json().items()}

    def set_access_permission(self, library_id, role_id, action=None):
        self._set_single_permission(library_id, role_id, permission="access_ids[]", action=action)

    def set_add_permission(self, library_id, role_id, action=None):
        self._set_single_permission(library_id, role_id, permission="add_ids[]", action=action)

    def set_manage_permission(self, library_id, role_id, action=None):
        self._set_single_permission(library_id, role_id, permission="manage_ids[]", action=action)

    def set_modify_permission(self, library_id, role_id, action=None):
        self._set_single_permission(library_id, role_id, permission="modify_ids[]", action=action)

    def _set_single_permission(self, library_id, role_id, permission, action=None):
        action = action or "set_permissions"
        permissions = {
            "action": action,
            permission: role_id or [],
        }
        self._set_permissions(library_id, permissions)

    def _set_permissions(self, library_id, permissions):
        using_requirement("admin")
        response = self.galaxy_interactor.post(
            f"libraries/{library_id}/permissions", data=permissions, admin=True, json=True
        )
        api_asserts.assert_status_code_is(response, 200)

    def remove_library_dataset_restrictions(self, library_dataset_id: str) -> None:
        using_requirement("admin")
        response = self.galaxy_interactor.post(
            f"libraries/datasets/{library_dataset_id}/permissions",
            {"action": "remove_restrictions"},
            admin=True,
            json=True,
        )
        api_asserts.assert_status_code_is_ok(response)

    def fetch_to_folder(self, folder_id: str, items: list[dict[str, Any]], history_id: str | None = None) -> Response:
        """Fetch ``items`` into the library folder with encoded (``F``-prefixed) id ``folder_id``."""
        destination = {"type": "library_folder", "library_folder_id": folder_id[1:]}
        payload = {
            "history_id": history_id or self.dataset_populator.new_history(),
            "targets": [{"destination": destination, "items": items}],
        }
        return self.dataset_populator.fetch(payload)

    def user_email(self):
        # deprecated - use DatasetPopulator
        return self.dataset_populator.user_email()

    def user_private_role_id(self):
        # deprecated - use DatasetPopulator
        return self.dataset_populator.user_private_role_id()

    def create_dataset_request(self, library, **kwds):
        upload_option = kwds.get("upload_option", "upload_file")
        create_data = {
            "folder_id": kwds.get("folder_id", library["root_folder_id"]),
            "create_type": "file",
            "files_0|NAME": kwds.get("name", "NewFile"),
            "upload_option": upload_option,
            "file_type": kwds.get("file_type", "auto"),
            "db_key": kwds.get("db_key", "?"),
            "tags": kwds.get("tags", []),
        }
        if kwds.get("link_data"):
            create_data["link_data_only"] = "link_to_files"

        if upload_option == "upload_file":
            files = {
                "files_0|file_data": kwds.get("file", StringIO(kwds.get("contents", "TestData"))),
            }
        elif upload_option == "upload_paths":
            create_data["filesystem_paths"] = kwds["paths"]
            files = {}
        elif upload_option == "upload_directory":
            create_data["server_dir"] = kwds["server_dir"]
            files = {}

        return create_data, files

    def new_library_dataset(self, name, **create_dataset_kwds):
        library = self.new_private_library(name)
        payload, files = self.create_dataset_request(library, **create_dataset_kwds)
        dataset = self.raw_library_contents_create(library["id"], payload, files=files).json()[0]
        return self.wait_on_library_dataset(library["id"], dataset["id"])

    def wait_on_library_dataset(self, library_id, dataset_id):
        def show():
            return self.galaxy_interactor.get(f"libraries/{library_id}/contents/{dataset_id}")

        wait_on_state(show, assert_ok=True)
        return show().json()

    def raw_library_contents_create(self, library_id, payload, files=None):
        url_rel = f"libraries/{library_id}/contents"
        if not files:
            return self.galaxy_interactor.post(url_rel, payload, json=True)
        return self.galaxy_interactor.post(url_rel, payload, files=files)

    def show_ld_raw(self, library_id: str, library_dataset_id: str) -> Response:
        response = self.galaxy_interactor.get(f"libraries/{library_id}/contents/{library_dataset_id}")
        return response

    def show_ld(self, library_id: str, library_dataset_id: str) -> dict[str, Any]:
        response = self.show_ld_raw(library_id, library_dataset_id)
        response.raise_for_status()
        return response.json()

    def show_ldda(self, ldda_id):
        response = self.galaxy_interactor.get(f"datasets/{ldda_id}?hda_ldda=ldda")
        response.raise_for_status()
        return response.json()

    def new_library_dataset_in_private_library(self, library_name="private_dataset", wait=True):
        library = self.new_private_library(library_name)
        payload, files = self.create_dataset_request(library, file_type="txt", contents="create_test")
        create_response = self.galaxy_interactor.post(f"libraries/{library['id']}/contents", payload, files=files)
        api_asserts.assert_status_code_is(create_response, 200)
        library_datasets = create_response.json()
        assert len(library_datasets) == 1
        library_dataset = library_datasets[0]
        if wait:
            library_dataset = self.wait_on_library_dataset(library["id"], library_dataset["id"])

        return library, library_dataset

    def get_library_contents(self, library_id: str) -> list[dict[str, Any]]:
        all_contents_response = self.galaxy_interactor.get(f"libraries/{library_id}/contents")
        api_asserts.assert_status_code_is(all_contents_response, 200)
        all_contents = all_contents_response.json()
        return all_contents

    def get_library_contents_with_path(self, library_id: str, path: str) -> dict[str, Any]:
        all_contents = self.get_library_contents(library_id)
        matching = [c for c in all_contents if c["name"] == path]
        if len(matching) == 0:
            raise Exception(f"Failed to find library contents with path [{path}], contents are {all_contents}")
        get_response = self.galaxy_interactor.get(matching[0]["url"])
        api_asserts.assert_status_code_is(get_response, 200)
        return get_response.json()

    def setup_fetch_to_folder(self, test_name):
        history_id = self.dataset_populator.new_history()
        library = self.new_private_library(test_name)
        destination = self.fetch_destination_for_library(library)
        return history_id, library, destination

    def fetch_destination_for_library(self, library: dict[str, Any]) -> dict[str, Any]:
        root_folder_id = library["root_folder_id"]
        # The libraries API prefixes folder ids with "F", fetch destinations take the bare encoded id.
        assert root_folder_id.startswith("F"), root_folder_id
        return {"type": "library_folder", "library_folder_id": root_folder_id[1:]}


class BaseDatasetCollectionPopulator:
    dataset_populator: BaseDatasetPopulator

    def create_list_from_pairs(self, history_id, pairs, name="Dataset Collection from pairs"):
        return self.create_nested_collection(
            history_id=history_id, collection=pairs, collection_type="list:paired", name=name
        )

    def download_workbook(self, collection_type: str, column_definitions: SampleSheetColumnDefinitions) -> str:
        url = "sample_sheet_workbook?filename=workbook.xlsx"
        payload = {
            "collection_type": collection_type,
            "column_definitions": column_definitions,
        }
        download_response = self.dataset_populator._post(url, payload, json=True)
        api_asserts.assert_status_code_is_ok(download_response)
        return self.dataset_populator._get_response_to_tempfile(download_response)

    def download_workbook_for_collection(self, hdca_id: str, column_definitions: SampleSheetColumnDefinitions) -> str:
        url = f"dataset_collections/{hdca_id}/sample_sheet_workbook?filename=workbook.xlsx"
        payload = {
            "column_definitions": column_definitions,
        }
        download_response = self.dataset_populator._post(url, payload, json=True)
        api_asserts.assert_status_code_is_ok(download_response)
        return self.dataset_populator._get_response_to_tempfile(download_response)

    def parse_workbook(
        self, xlsx_content: bytes, collection_type: str, column_definitions: SampleSheetColumnDefinitions
    ):
        url = "sample_sheet_workbook/parse"
        content_base64 = base64.b64encode(xlsx_content).decode("utf-8")
        payload = dict(
            collection_type=collection_type,
            column_definitions=column_definitions,
            content=content_base64,
        )
        parse_response = self.dataset_populator._post(url, data=payload, json=True)
        api_asserts.assert_status_code_is_ok(parse_response)
        return parse_response.json()

    def parse_workflow_for_collection(
        self, hdca_id: str, xlsx_content: bytes, column_definitions: SampleSheetColumnDefinitions
    ):
        url = f"dataset_collections/{hdca_id}/sample_sheet_workbook/parse"
        content_base64 = base64.b64encode(xlsx_content).decode("utf-8")
        payload = dict(
            column_definitions=column_definitions,
            content=content_base64,
        )
        parse_response = self.dataset_populator._post(url, data=payload, json=True)
        api_asserts.assert_status_code_is_ok(parse_response)
        return parse_response.json()

    def nested_collection_identifiers(self, history_id: str, collection_type):
        rank_types = list(reversed(collection_type.split(":")))
        assert len(rank_types) > 0
        rank_type_0 = rank_types[0]
        if rank_type_0 == "list":
            identifiers = self.list_identifiers(history_id)
        else:
            identifiers = self.pair_identifiers(history_id)
        nested_collection_type = rank_type_0

        for i, rank_type in enumerate(reversed(rank_types[1:])):
            name = f"test_level_{i + 1}" if rank_type == "list" else "paired"
            identifiers = [
                dict(
                    src="new_collection",
                    name=name,
                    collection_type=nested_collection_type,
                    element_identifiers=identifiers,
                )
            ]
            nested_collection_type = f"{rank_type}:{nested_collection_type}"
        return identifiers

    def create_nested_collection(
        self, history_id, collection_type, name=None, collection=None, element_identifiers=None
    ):
        """Create a nested collection either from collection or using collection_type)."""
        assert collection_type is not None
        name = name or f"Test {collection_type}"
        if collection is not None:
            assert element_identifiers is None
            element_identifiers = []
            for i, pair in enumerate(collection):
                element_identifiers.append(dict(name=f"test{i}", src="hdca", id=pair))
        if element_identifiers is None:
            element_identifiers = self.nested_collection_identifiers(history_id, collection_type)

        payload = dict(
            instance_type="history",
            history_id=history_id,
            element_identifiers=element_identifiers,
            collection_type=collection_type,
            name=name,
        )
        return self.__create(payload)

    def example_list_of_pairs(self, history_id: str) -> str:
        response = self.upload_collection(
            history_id,
            "list:paired",
            elements=[
                {
                    "name": "test0",
                    "elements": [
                        {"src": "pasted", "paste_content": "123\n", "name": "forward", "ext": "txt"},
                        {"src": "pasted", "paste_content": "456\n", "name": "reverse", "ext": "txt"},
                    ],
                },
                {
                    "name": "test1",
                    "elements": [
                        {"src": "pasted", "paste_content": "789\n", "name": "forward", "ext": "txt"},
                        {"src": "pasted", "paste_content": "0ab\n", "name": "reverse", "ext": "txt"},
                    ],
                },
            ],
            wait=True,
        )
        api_asserts.assert_status_code_is_ok(response)
        hdca_id = response.json()["outputs"][0]["id"]
        return hdca_id

    def create_list_of_pairs_in_history(self, history_id, **kwds):
        upload_kwds = {}
        if "name" in kwds:
            upload_kwds["name"] = kwds.pop("name")

        return self.upload_collection(
            history_id,
            "list:paired",
            elements=[
                {
                    "name": "test0",
                    "elements": [
                        {"src": "pasted", "paste_content": "TestData123", "name": "forward"},
                        {"src": "pasted", "paste_content": "TestData123", "name": "reverse"},
                    ],
                }
            ],
            **upload_kwds,
        )

    def create_list_of_list_in_history(self, history_id: str, **kwds):
        # create_nested_collection will generate nested collection from just datasets,
        # this function uses recursive generation of history hdcas.
        collection_type = kwds.pop("collection_type", "list:list")
        collection_types = collection_type.split(":")
        list = self.create_list_in_history(history_id, **kwds).json()["output_collections"][0]
        current_collection_type = "list"
        for collection_type in collection_types[1:]:
            current_collection_type = f"{current_collection_type}:{collection_type}"
            response = self.create_nested_collection(
                history_id=history_id,
                collection_type=current_collection_type,
                name=current_collection_type,
                collection=[list["id"]],
            )
            list = response.json()
        return response

    def create_unpaired_in_history(self, history_id: str, wait: bool = False, **kwds):
        contents = [("unpaired", "123")]
        payload = self.__create_payload(history_id, contents=contents, collection_type="paired_or_unpaired", **kwds)
        return self.__create(payload, wait=wait)

    def create_paired_or_unpaired_pair_in_history(self, history_id: str, wait: bool = False, **kwds):
        contents = [("forward", "123"), ("reverse", "456")]
        payload = self.__create_payload(history_id, contents=contents, collection_type="paired_or_unpaired", **kwds)
        return self.__create(payload, wait=wait)

    def create_list_of_paired_and_unpaired_in_history(self, history_id: str, wait: bool = False, **kwds):
        contents = [
            {
                "name": "paired_el",
                "elements": [
                    {"src": "pasted", "paste_content": "paired1", "name": "forward"},
                    {"src": "pasted", "paste_content": "paired2", "name": "reverse"},
                ],
            },
            {
                "name": "unpaired_el",
                "elements": [
                    {"src": "pasted", "paste_content": "unpaired", "name": "unpaired"},
                ],
            },
        ]
        payload = self.__create_payload(
            history_id, contents=contents, collection_type="list:paired_or_unpaired", **kwds
        )
        return self.__create(payload, wait=wait)

    def create_pair_in_history(self, history_id: str, wait: bool = False, **kwds):
        payload = self.create_pair_payload(history_id, instance_type="history", **kwds)
        return self.__create(payload, wait=wait)

    def create_list_in_history(self, history_id: str, wait: bool = False, **kwds):
        payload = self.create_list_payload(history_id, instance_type="history", **kwds)
        return self.__create(payload, wait=wait)

    def create_list_of_named_datasets(
        self, history_id: str, contents: list[tuple[str, str]], ext: str = "txt"
    ) -> dict[str, Any]:
        """Create a list from datasets named ``<element identifier>.<ext>``, so names and identifiers differ."""
        element_identifiers = []
        for identifier, content in contents:
            hda = self.dataset_populator.new_dataset(
                history_id, content=content, name=f"{identifier}.{ext}", file_type=ext, wait=True
            )
            element_identifiers.append({"name": identifier, "src": "hda", "id": hda["id"]})
        response = self.create_list_in_history(history_id, direct_upload=False, element_identifiers=element_identifiers)
        api_asserts.assert_status_code_is_ok(response)
        return response.json()

    def copy_collection(self, history_id: str, hdca_id: str, copy_elements: bool = True, wait: bool = False):
        """Copy an existing dataset collection to a history."""
        payload = {
            "source": "hdca",
            "content": hdca_id,
            "type": "dataset_collection",
            "copy_elements": copy_elements,
        }
        copy_response = self.dataset_populator._post(
            f"histories/{history_id}/contents/dataset_collections", payload, json=True
        )
        api_asserts.assert_status_code_is_ok(copy_response)
        return copy_response

    def upload_collection(self, history_id: str, collection_type, elements, wait: bool = False, **kwds):
        payload = self.__create_payload_fetch(history_id, collection_type, contents=elements, **kwds)
        return self.__create(payload, wait=wait)

    def create_list_payload(self, history_id: str, **kwds):
        return self.__create_payload(history_id, identifiers_func=self.list_identifiers, collection_type="list", **kwds)

    def create_pair_payload(self, history_id: str, **kwds):
        return self.__create_payload(
            history_id, identifiers_func=self.pair_identifiers, collection_type="paired", **kwds
        )

    def __create_payload(self, history_id: str, *args, **kwds):
        direct_upload = kwds.pop("direct_upload", True)
        if direct_upload:
            return self.__create_payload_fetch(history_id, *args, **kwds)
        else:
            return self.__create_payload_collection(history_id, *args, **kwds)

    def __create_payload_fetch(self, history_id: str, collection_type, ext="txt", **kwds):
        contents = None
        if "contents" in kwds:
            contents = kwds["contents"]
            del kwds["contents"]

        elements = []
        if contents is None:
            if collection_type == "paired":
                contents = [("forward", "TestData123"), ("reverse", "TestData123")]
            elif collection_type == "list":
                contents = ["TestData123", "TestData123", "TestData123"]
            else:
                raise Exception(f"Unknown collection_type {collection_type}")

        if isinstance(contents, list):
            for i, contents_level in enumerate(contents):
                # If given a full collection definition pass as is.
                if isinstance(contents_level, dict):
                    elements.append(contents_level)
                    continue

                element = {"src": "pasted", "ext": ext}
                # Else older style list of contents or element ID and contents,
                # convert to fetch API.
                if isinstance(contents_level, tuple):
                    # (element_identifier, contents)
                    element_identifier = contents_level[0]
                    dataset_contents = contents_level[1]
                else:
                    dataset_contents = contents_level
                    if collection_type == "list":
                        element_identifier = f"data{i}"
                    elif collection_type == "paired" and i == 0:
                        element_identifier = "forward"
                    else:
                        element_identifier = "reverse"
                element["name"] = element_identifier
                element["paste_content"] = dataset_contents
                element["to_posix_lines"] = kwds.get("to_posix_lines", True)
                elements.append(element)

        name = kwds.get("name", "Test Dataset Collection")

        targets = [
            {
                "destination": {"type": "hdca"},
                "elements": elements,
                "collection_type": collection_type,
                "name": name,
            }
        ]
        payload = dict(
            history_id=history_id,
            targets=targets,
        )
        if "__files" in kwds:
            payload["__files"] = kwds.pop("__files")
        return payload

    def wait_for_fetched_collection(self, fetch_response: dict[str, Any] | Response):
        fetch_response_dict: dict[str, Any]
        if isinstance(fetch_response, Response):
            fetch_response_dict = fetch_response.json()
        else:
            fetch_response_dict = fetch_response
        self.dataset_populator.wait_for_job(fetch_response_dict["jobs"][0]["id"], assert_ok=True)
        initial_dataset_collection = fetch_response_dict["output_collections"][0]
        dataset_collection = self.dataset_populator.get_history_collection_details(
            initial_dataset_collection["history_id"], hid=initial_dataset_collection["hid"]
        )
        return dataset_collection

    def __create_payload_collection(self, history_id: str, identifiers_func, collection_type, **kwds):
        contents = None
        if "contents" in kwds:
            contents = kwds["contents"]
            del kwds["contents"]

        if "element_identifiers" not in kwds:
            kwds["element_identifiers"] = identifiers_func(history_id, contents=contents)

        if "name" not in kwds:
            kwds["name"] = "Test Dataset Collection"

        payload = dict(history_id=history_id, collection_type=collection_type, **kwds)
        return payload

    def pair_identifiers(self, history_id: str, contents=None, wait: bool = False):
        hda1, hda2 = self.__datasets(history_id, count=2, contents=contents, wait=wait)

        element_identifiers = [
            dict(name="forward", src="hda", id=hda1["id"]),
            dict(name="reverse", src="hda", id=hda2["id"]),
        ]
        return element_identifiers

    def list_identifiers(self, history_id: str, contents=None):
        count = 3 if contents is None else len(contents)
        # Contents can be a list of strings (with name auto-assigned here) or a list of
        # 2-tuples of form (name, dataset_content).
        if contents and isinstance(contents[0], tuple):
            hdas = self.__datasets(history_id, count=count, contents=[c[1] for c in contents])

            def hda_to_identifier(i, hda):
                return dict(name=contents[i][0], src="hda", id=hda["id"])

        else:
            hdas = self.__datasets(history_id, count=count, contents=contents)

            def hda_to_identifier(i, hda):
                return dict(name=f"data{i + 1}", src="hda", id=hda["id"])

        element_identifiers = [hda_to_identifier(i, hda) for (i, hda) in enumerate(hdas)]
        return element_identifiers

    def create_sample_sheet(
        self,
        history_id: str,
        contents: list,
        column_definitions: list,
        rows: dict,
        name: str = "test sample sheet",
        collection_type: str = "sample_sheet",
    ):
        """Create a sample_sheet collection with metadata.

        Args:
            history_id: The history ID to create the collection in.
            contents: A list of 2-tuples of form (name, dataset_content) for flat sample sheets,
                      or a list of element identifiers dicts for nested collections.
            column_definitions: List of column definition dicts.
            rows: Dict mapping element identifiers to row values.
            name: Name for the collection.
            collection_type: The collection type (sample_sheet, sample_sheet:paired, etc).

        Returns:
            Response from creating the collection.
        """
        # For flat sample sheets, create element identifiers from contents
        if contents and isinstance(contents[0], tuple):
            element_identifiers = self.list_identifiers(history_id, contents)
        else:
            # Assume contents is already element_identifiers for nested collections
            element_identifiers = contents

        payload = dict(
            name=name,
            instance_type="history",
            history_id=history_id,
            element_identifiers=element_identifiers,
            collection_type=collection_type,
            column_definitions=column_definitions,
            rows=rows,
        )
        return self._create_collection(payload)

    def __create(self, payload, wait=False):
        # Create a collection - either from existing datasets using collection creation API
        # or from direct uploads with the fetch API. Dispatch on "targets" keyword in payload
        # to decide which to use.
        if "targets" not in payload:
            return self._create_collection(payload)
        else:
            return self.dataset_populator.fetch(payload, wait=wait)

    def __datasets(self, history_id: str, count: int, contents=None, wait: bool = False):
        datasets = []
        for i in range(count):
            new_kwds = {
                "wait": wait,
            }
            if contents:
                new_kwds["content"] = contents[i]
            datasets.append(self.dataset_populator.new_dataset(history_id, **new_kwds))
        return datasets

    def wait_for_dataset_collection(
        self, create_payload: dict, assert_ok: bool = False, timeout: timeout_type = DEFAULT_TIMEOUT
    ) -> None:
        for element in create_payload["elements"]:
            if element["element_type"] == "hda":
                self.dataset_populator.wait_for_dataset(
                    history_id=element["object"]["history_id"],
                    dataset_id=element["object"]["id"],
                    assert_ok=assert_ok,
                    timeout=timeout,
                )
            elif element["element_type"] == "dataset_collection":
                self.wait_for_dataset_collection(element["object"], assert_ok=assert_ok, timeout=timeout)

    @abstractmethod
    def _create_collection(self, payload: dict) -> Response:
        """Create collection from specified payload."""


class DatasetCollectionPopulator(BaseDatasetCollectionPopulator):
    def __init__(self, galaxy_interactor: ApiTestInteractor):
        self.galaxy_interactor = galaxy_interactor
        self.dataset_populator = DatasetPopulator(galaxy_interactor)

    def _create_collection(self, payload: dict) -> Response:
        create_response = self.galaxy_interactor.post("dataset_collections", data=payload, json=True)
        return create_response


def _uses_class_syntax(test_data_dict: dict) -> bool:
    """Detect Planemo-style class: Collection/File syntax in test data."""
    for value in test_data_dict.values():
        if isinstance(value, dict) and "class" in value:
            return True
        if isinstance(value, list):  # CWL list shorthand
            return True
    return False


LoadDataDictResponseT = tuple[dict[str, Any], dict[str, Any], bool]


def load_data_dict(
    history_id: str,
    test_data: dict[str, Any],
    dataset_populator: BaseDatasetPopulator,
    dataset_collection_populator: BaseDatasetCollectionPopulator,
) -> LoadDataDictResponseT:
    """Load a dictionary as inputs to a workflow (test data focused)."""

    test_data_resolver = TestDataResolver()

    def open_test_data(test_dict, mode="rb"):
        filename = test_data_resolver.get_filename(test_dict.pop("value"))
        return open(filename, mode)

    def read_test_data(test_dict):
        return open_test_data(test_dict, mode="r").read()

    inputs = {}
    label_map = {}
    has_uploads = False

    for key, value in test_data.items():
        is_dict = isinstance(value, dict)
        if is_dict and ("elements" in value or value.get("collection_type")):
            elements_data = value.get("elements", [])
            elements = []
            new_collection_kwds: dict[str, Any] = {}
            for i, element_data in enumerate(elements_data):
                # Adapt differences between test_data dict and fetch API description.
                if "name" not in element_data:
                    identifier = element_data.pop("identifier")
                    element_data["name"] = identifier
                input_type = element_data.pop("type", "raw")
                content = None
                if input_type == "File":
                    content = open_test_data(element_data)
                    element_data["src"] = "files"
                    if "__files" not in new_collection_kwds:
                        new_collection_kwds["__files"] = {}
                    new_collection_kwds["__files"][f"file_{i}|file_data"] = content
                else:
                    content = element_data.pop("content")
                    if content is not None:
                        element_data["src"] = "pasted"
                        element_data["paste_content"] = content
                elements.append(element_data)
            if "name" in value:
                new_collection_kwds["name"] = value["name"]
            collection_type = value.get("collection_type", "")
            if collection_type == "list:paired":
                fetch_response = dataset_collection_populator.create_list_of_pairs_in_history(
                    history_id, contents=elements, wait=True, **new_collection_kwds
                ).json()
            elif collection_type == "list:paired_or_unpaired":
                fetch_response = dataset_collection_populator.create_list_of_paired_and_unpaired_in_history(
                    history_id, wait=True, **new_collection_kwds
                ).json()
            elif collection_type and ":" in collection_type:
                fetch_response = {
                    "outputs": [
                        dataset_collection_populator.create_nested_collection(
                            history_id, collection_type=collection_type, **new_collection_kwds
                        ).json()
                    ]
                }
            elif collection_type == "list":
                fetch_response = dataset_collection_populator.create_list_in_history(
                    history_id, contents=elements, direct_upload=True, wait=True, **new_collection_kwds
                ).json()
            elif collection_type == "paired_or_unpaired":
                if elements:
                    fetch_response = dataset_collection_populator.upload_collection(
                        history_id, "paired_or_unpaired", elements=elements, wait=True, **new_collection_kwds
                    ).json()
                else:
                    fetch_response = dataset_collection_populator.create_paired_or_unpaired_pair_in_history(
                        history_id, wait=True, **new_collection_kwds
                    ).json()
            else:
                fetch_response = dataset_collection_populator.create_pair_in_history(
                    history_id, contents=elements or None, direct_upload=True, wait=True, **new_collection_kwds
                ).json()
            hdca_output = fetch_response["outputs"][0]
            hdca = dataset_populator.ds_entry(hdca_output)
            label_map[key] = hdca
            inputs[key] = hdca
            has_uploads = True
        elif is_dict and "type" in value:
            input_type = value.pop("type")
            if input_type == "File":
                if "value" in value:
                    content = open_test_data(value)
                elif "content" in value:
                    content = value["content"]
                else:
                    raise ValueError(f"Invalid test_data def {test_data}")
                new_dataset_kwds = {"content": content}
                if "name" in value:
                    new_dataset_kwds["name"] = value["name"]
                if "file_type" in value:
                    new_dataset_kwds["file_type"] = value["file_type"]
                hda = dataset_populator.new_dataset(history_id, wait=True, **new_dataset_kwds)
                label_map[key] = dataset_populator.ds_entry(hda)
                has_uploads = True
            elif input_type == "Directory":
                hda = dataset_populator.new_directory_dataset(
                    test_data_resolver, history_id, directory=value["value"], format=value.get("file_type", "directory")
                )
                label_map[key] = dataset_populator.ds_entry(hda)
                has_uploads = True
            elif input_type == "raw":
                label_map[key] = value["value"]
                inputs[key] = value["value"]
        elif not is_dict:
            has_uploads = True
            hda = dataset_populator.new_dataset(history_id, content=value)
            label_map[key] = dataset_populator.ds_entry(hda)
            inputs[key] = hda

    return inputs, label_map, has_uploads


def stage_inputs(
    galaxy_interactor: ApiTestInteractor,
    history_id: str,
    job: dict[str, Any],
    use_path_paste: bool = True,
    use_fetch_api: bool = True,
    to_posix_lines: bool = True,
    tool_or_workflow: Literal["tool", "workflow"] = "workflow",
    job_dir: str | None = None,
    input_models: ToolParameterBundle | None = None,
    by_shape: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Alternative to load_data_dict that uses production-style workflow inputs.

    With ``input_models`` only the values of data and collection inputs are
    staged. ``by_shape=True`` stages every value by its shape instead, for the
    upload tools, which have no parameter models, and for CWL jobs.
    """
    if (input_models is None) != by_shape:
        raise ValueError("Pass either input_models or by_shape=True to stage_inputs")
    test_data_resolver = TestDataResolver()

    def resolve_data(filename):
        result = galaxy_interactor._find_in_test_data_directories(filename)
        if result and os.path.exists(result):
            return result
        try:
            return test_data_resolver.get_filename(filename)
        except Exception:
            return None

    kwds = {}
    if job_dir is not None:
        kwds["job_dir"] = job_dir
    return InteractorStaging(galaxy_interactor, use_fetch_api=use_fetch_api).stage_inputs(
        history_id,
        job,
        input_models,
        tool_or_workflow=tool_or_workflow,
        use_path_paste=use_path_paste,
        to_posix_lines=to_posix_lines,
        resolve_data=resolve_data,
        **kwds,
    )


def stage_rules_example(
    galaxy_interactor: ApiTestInteractor, history_id: str, example: dict[str, Any]
) -> dict[str, Any]:
    """Wrapper around stage_inputs for staging collections defined by rules spec DSL."""
    input_dict = example["test_data"].copy()
    input_dict["collection_type"] = input_dict.pop("type")
    input_dict["class"] = "Collection"
    inputs, _ = stage_inputs(galaxy_interactor, history_id=history_id, job={"input": input_dict}, by_shape=True)
    return inputs


def wait_on_state(
    state_func: Callable,
    desc: str = "state",
    skip_states=None,
    ok_states=None,
    assert_ok: bool = False,
    timeout: timeout_type = DEFAULT_TIMEOUT,
) -> str:
    def get_state():
        response = state_func()
        assert response.status_code == 200, f"Failed to fetch state update while waiting. [{response.content}]"
        state_response = response.json()
        state = state_response["state"]
        if state in skip_states:
            return None
        else:
            if assert_ok:
                assert state in ok_states, f"Final state - {state} - not okay. Full response: {state_response}"
            return state

    if skip_states is None:
        skip_states = [
            "running",
            "queued",
            "new",
            "ready",
            "requires_materialization",
            "stop",
            "stopped",
            "setting_metadata",
            "finishing",
            "waiting",
            "cancelling",
            "deleting",
        ]
    if ok_states is None:
        ok_states = ["ok", "scheduled", "deferred", "completed"]
    # Remove ok_states from skip_states, so we can wait for a state to becoming running
    skip_states = [s for s in skip_states if s not in ok_states]
    try:
        return wait_on(get_state, desc=desc, timeout=timeout)
    except TimeoutAssertionError as e:
        response = state_func()
        raise TimeoutAssertionError(f"{e} Current response containing state [{response.json()}].")


def _store_payload(
    store_dict: dict[str, Any] | None = None,
    store_path: str | None = None,
    model_store_format: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    # Ensure only one store method set.
    assert store_dict is not None or store_path is not None
    assert store_dict is None or store_path is None
    if store_dict is not None:
        payload["store_dict"] = store_dict
    if store_path is not None and "://" not in store_path:
        payload["store_content_uri"] = "base64://" + base64.b64encode(open(store_path, "rb").read()).decode("utf-8")
    else:
        payload["store_content_uri"] = store_path
    if model_store_format is not None:
        payload["model_store_format"] = model_store_format
    return payload


class DescribeToolExecutionOutput:
    def __init__(self, dataset_populator: BaseDatasetPopulator, history_id: str, hda_id: str):
        self._dataset_populator = dataset_populator
        self._history_id = history_id
        self._hda_id = hda_id

    @property
    def details(self) -> dict[str, Any]:
        dataset_details = self._dataset_populator.get_history_dataset_details(self._history_id, dataset_id=self._hda_id)
        return dataset_details

    @property
    def contents(self) -> str:
        return self._dataset_populator.get_history_dataset_content(history_id=self._history_id, dataset_id=self._hda_id)

    def with_contents(self, expected_contents: str) -> Self:
        if (contents := self.contents) != expected_contents:
            raise AssertionError(f"Output dataset had contents {contents} but expected {expected_contents}")
        return self

    def with_contents_stripped(self, expected_contents: str) -> Self:
        contents = self.contents
        if contents.strip() != expected_contents:
            raise AssertionError(f"Output dataset had contents {contents} but expected {expected_contents}")
        return self

    def containing(self, expected_contents: str) -> Self:
        if expected_contents not in (contents := self.contents):
            raise AssertionError(
                f"Output dataset had contents {contents} which does not contain the expected text {expected_contents}"
            )
        return self

    def with_file_ext(self, expected_ext: str) -> Self:
        if (ext := self.details["file_ext"]) != expected_ext:
            raise AssertionError(f"Output dataset had file extension {ext}, not the expected extension {expected_ext}")
        return self

    @property
    def json(self) -> Any:
        contents = self.contents
        return json.loads(contents)

    def with_json(self, expected_json: Any) -> Self:
        if (json := self.json) != expected_json:
            raise AssertionError(f"Output dataset contianed JSON {json}, not {expected_json} as expected")
        return self

    # aliases that might help make tests more like English in particular cases. Declaring them explicitly
    # instead quick little aliases because of https://github.com/python/mypy/issues/6700
    def assert_contains(self, expected_contents: str) -> Self:
        return self.containing(expected_contents)

    def assert_has_contents(self, expected_contents: str) -> Self:
        return self.with_contents(expected_contents)


class DescribeToolExecutionOutputCollection:
    def __init__(self, dataset_populator: BaseDatasetPopulator, history_id: str, hdca_id: str):
        self._dataset_populator = dataset_populator
        self._history_id = history_id
        self._hdca_id = hdca_id

    @property
    def details(self) -> dict[str, Any]:
        collection_details = self._dataset_populator.get_history_collection_details(
            self._history_id, content_id=self._hdca_id
        )
        return collection_details

    @property
    def elements(self) -> list[dict[str, Any]]:
        return self.details["elements"]

    def with_n_elements(self, n: int) -> Self:
        count = len(self.elements)
        if count != n:
            raise AssertionError("Collection contained {count} elements and not the expected {n} elements")
        return self

    def with_element_dict(self, index: str | int) -> dict[str, Any]:
        elements = self.elements
        if isinstance(index, int):
            element_dict = elements[index]
        else:
            element_dict = [e for e in elements if e["element_identifier"] == index][0]
        return element_dict

    def with_dataset_element(self, index: str | int) -> "DescribeToolExecutionOutput":
        element_dict = self.with_element_dict(index)
        element_object = element_dict["object"]
        return DescribeToolExecutionOutput(self._dataset_populator, self._history_id, element_object["id"])

    def named(self, expected_name: str) -> Self:
        if (name := self.details["name"]) != expected_name:
            raise AssertionError(f"Dataset collection named {name} did not have expected name {expected_name}.")
        return self

    # aliases that might help make tests more like English in particular cases.
    def assert_has_dataset_element(self, index: str | int) -> "DescribeToolExecutionOutput":
        return self.with_dataset_element(index)

    def assert_collection_type_is(self, collection_type: str):
        assert self.details["collection_type"] == collection_type


class DescribeJob:
    def __init__(self, dataset_populator: BaseDatasetPopulator, history_id: str, job_id: str):
        self._dataset_populator = dataset_populator
        self._history_id = history_id
        self._job_id = job_id
        self._final_details: dict[str, Any] | None = None

    def _wait_for(self) -> None:
        if self._final_details is None:
            self._dataset_populator.wait_for_job(self._job_id, assert_ok=False)
            self._final_details = self._dataset_populator.get_job_details(self._job_id, full=True).json()

    @property
    def final_details(self) -> dict[str, Any]:
        self._wait_for()
        final_details = self._final_details
        assert final_details
        return final_details

    @property
    def final_state(self) -> str:
        final_state = self.final_details["state"]
        assert final_state
        return final_state

    def with_final_state(self, expected_state: str) -> Self:
        if (final_state := self.final_state) != expected_state:
            raise AssertionError(
                f"Expected job {self._job_id} to end with state {expected_state} but it ended with state {final_state}"
            )
        return self

    @property
    def with_single_output(self) -> DescribeToolExecutionOutput:
        return self.with_output(0)

    def with_output(self, output: str | int) -> DescribeToolExecutionOutput:
        self.with_final_state("ok")
        outputs = self._dataset_populator.job_outputs(self._job_id)
        by_name = isinstance(output, str)
        dataset_id: str | None = None
        if by_name:
            for output_assoc in outputs:
                if output_assoc["name"] == output:
                    dataset_id = output_assoc["dataset"]["id"]
        else:
            assert isinstance(output, int)
            dataset_id = outputs[output]["dataset"]["id"]
        if dataset_id is None:
            raise AssertionError(f"Could not find job output identified by {output}")
        return DescribeToolExecutionOutput(self._dataset_populator, self._history_id, dataset_id)

    # aliases that might help make tests more like English in particular cases.
    def assert_has_output(self, output: str | int) -> DescribeToolExecutionOutput:
        return self.with_output(output)

    @property
    def assert_has_single_output(self) -> DescribeToolExecutionOutput:
        return self.with_single_output


class DescribeFailure:
    def __init__(self, response: Response, tool_request: dict[str, Any] | None = None):
        self._response = response
        self._tool_request = tool_request

    def __call__(self) -> Self:
        return self

    def with_status_code(self, code: int) -> Self:
        api_asserts.assert_status_code_is(self._response, code)
        return self

    def with_error_containing(self, message: str) -> Self:
        if message not in (actual_text := self._response.text):
            if self._tool_request:
                state_message = self._tool_request["state_message"]
                error_text = (
                    state_message.get("err_msg", str(state_message))
                    if isinstance(state_message, dict)
                    else state_message
                )
                if message not in error_text:
                    raise AssertionError(f"'{message}' not found in '{error_text}'")
            else:
                raise AssertionError(f"'{message}' not found in '{actual_text}'")
        return self


class RequiredTool:

    def __init__(
        self,
        dataset_populator: BaseDatasetPopulator,
        tool_id: str | None = None,
        default_history_id: str | None = None,
        *,
        tool_uuid: str | None = None,
    ):
        assert (tool_id is None) != (tool_uuid is None), "a required tool needs exactly one of tool_id or tool_uuid"
        self._dataset_populator = dataset_populator
        self._tool_id = tool_id
        self._tool_uuid = tool_uuid
        self._default_history_id = default_history_id

    def build(self) -> dict[str, Any]:
        assert self._tool_id and self._default_history_id, "building a tool form requires a tool ID and history"
        return self._dataset_populator.build_tool_state(self._tool_id, self._default_history_id)

    def execute(self, use_cached_job: bool = False) -> "DescribeToolExecution":
        execution = DescribeToolExecution(
            self._dataset_populator, self._tool_id, use_cached_job=use_cached_job, tool_uuid=self._tool_uuid
        )
        if self._default_history_id:
            execution.in_history(self._default_history_id)
        return execution


class DescribeUserTool:
    """Build and execute a user tool through the API without normalizing its source."""

    def __init__(self, dataset_populator: BaseDatasetPopulator, source: StrPath | dict[str, Any], history_id: str):
        if isinstance(source, dict):
            representation = source
        else:
            with open(source) as source_file:
                representation = (
                    json.load(source_file) if os.fspath(source).endswith(".json") else yaml.safe_load(source_file)
                )
        if not isinstance(representation, dict):
            raise TypeError("User tool source must be a mapping")
        self._dataset_populator = dataset_populator
        self._representation = representation
        self._history_id = history_id
        self._required_tool: RequiredTool | None = None

    def build(self) -> dict[str, Any]:
        return self._dataset_populator.build_unprivileged_tool(self._representation, self._history_id)

    def create(self) -> RequiredTool:
        if self._required_tool is None:
            created = self._dataset_populator.create_unprivileged_tool(self._representation)
            tool_uuid = created["uuid"]
            assert tool_uuid, "Dynamic tool UUID not found in response"
            self._required_tool = RequiredTool(
                self._dataset_populator, default_history_id=self._history_id, tool_uuid=tool_uuid
            )
        return self._required_tool

    def execute(self, use_cached_job: bool = False) -> "DescribeToolExecution":
        return self.create().execute(use_cached_job=use_cached_job)


class DescribeToolInputs:
    _input_format: INPUT_FORMAT_T = "legacy"
    _inputs: dict[str, Any] | None

    def __init__(self, input_format: INPUT_FORMAT_T):
        self._input_format = input_format
        self._inputs = None

    def any(self, inputs: dict[str, Any]) -> Self:
        self._inputs = inputs
        return self

    def flat(self, inputs: dict[str, Any]) -> Self:
        if self._input_format == "legacy":
            self._inputs = inputs
        return self

    def nested(self, inputs: dict[str, Any]) -> Self:
        if self._input_format in ["21.01", "request"]:
            self._inputs = inputs
        return self

    def request(self, inputs: dict[str, Any]) -> Self:
        if self._input_format in ["request"]:
            self._inputs = inputs
        return self

    @property
    def is_request(self) -> bool:
        return self._input_format == "request"

    # aliases for self to create silly little English sentense... inputs.when.flat().when.legacy()
    @property
    def when(self) -> Self:
        return self


class DescribeToolExecution:
    _history_id: str | None = None
    _execute_response: Response | None = None
    _input_format: INPUT_FORMAT_T | None = None
    _inputs: dict[str, Any]
    _tool_request_id: str | None = None  # if input_format == "request" request ID
    _job: dict[str, Any] | None = None

    def __init__(
        self,
        dataset_populator: BaseDatasetPopulator,
        tool_id: str | None = None,
        use_cached_job: bool = False,
        *,
        tool_uuid: str | None = None,
    ) -> None:
        self._dataset_populator = dataset_populator
        self._tool_id = tool_id
        self._tool_uuid = tool_uuid
        self.use_cached_job = use_cached_job
        self._inputs = {}

    def in_history(self, has_history_id: Union[str, "TargetHistory"]) -> Self:
        if isinstance(has_history_id, str):
            self._history_id = has_history_id
        else:
            self._history_id = has_history_id._history_id
        return self

    def with_inputs(self, inputs: DescribeToolInputs | dict[str, Any]) -> Self:
        if isinstance(inputs, DescribeToolInputs):
            self._inputs = inputs._inputs or {}
            self._input_format = inputs._input_format
        else:
            self._inputs = inputs
            self._input_format = "legacy"
        return self

    def with_nested_inputs(self, inputs: dict[str, Any]) -> Self:
        self._inputs = inputs
        self._input_format = "21.01"
        return self

    def with_request(self, inputs: dict[str, Any]) -> Self:
        self._inputs = inputs
        self._input_format = "request"
        return self

    def with_job(self, job: dict[str, Any]) -> Self:
        """Submit ``job`` as a tool request after uploading its files and collections.

        ``job`` is nested tool state whose data and collection inputs may be
        ``class: File`` and ``class: Collection`` values; the tool's parameter
        models decide which values those are.
        """
        assert self._tool_id, "staging a job needs the tool's parameter models, which are looked up by tool ID"
        self._job = job
        self._input_format = "request"
        return self

    def _execute(self):
        kwds: dict[str, Any] = {}
        if self.use_cached_job:
            # Form-encoded "False" is truthy to the tools API, so omit the flag unless requested.
            kwds["use_cached_job"] = True
        if self._input_format is not None:
            kwds["input_format"] = self._input_format
        if self._tool_uuid is not None:
            kwds["tool_uuid"] = self._tool_uuid
        history_id = self._ensure_history_id
        if self._job is not None:
            self._inputs = self._stage_job(history_id)
        if self._input_format == "request":
            execute_response = self._dataset_populator.tool_request_raw(
                self._tool_id, self._inputs, history_id, strict=False, tool_uuid=self._tool_uuid
            )
            if execute_response.status_code == 200:
                response_json = execute_response.json()
                tool_request_id = response_json.get("tool_request_id")
                self._dataset_populator.wait_on_tool_request(tool_request_id)
            self._execute_response = execute_response
        else:
            self._execute_response = self._dataset_populator.run_tool_raw(
                self._tool_id, self._inputs, history_id, assert_ok=False, **kwds
            )

    def _stage_job(self, history_id: str) -> dict[str, Any]:
        assert self._job is not None and self._tool_id
        galaxy_interactor = self._dataset_populator.galaxy_interactor
        staged_job, datasets = stage_inputs(
            galaxy_interactor,
            history_id,
            self._job,
            use_path_paste=False,
            tool_or_workflow="tool",
            input_models=galaxy_interactor.get_tool_inputs(self._tool_id),
        )
        if datasets:
            self._dataset_populator.wait_for_history(history_id, assert_ok=True)
        return staged_job

    @property
    def _ensure_history_id(self) -> str:
        history_id = self._history_id
        if history_id is None:
            raise AssertionError("Problem building test execution - no history ID has been specified.")
        return history_id

    def _ensure_executed(self) -> None:
        if self._execute_response is None:
            self._execute()

    def _assert_executed_ok(self) -> dict[str, Any]:
        self._ensure_executed()
        execute_response = self._execute_response
        assert execute_response is not None
        api_asserts.assert_status_code_is_ok(execute_response)
        if self._input_format == "request":
            response_json = execute_response.json()
            tool_request_id = response_json.get("tool_request_id")
            task_result = response_json["task_result"]
            self._dataset_populator.wait_on_task_object(task_result)
            self._tool_request_id = tool_request_id

        return execute_response.json()

    @property
    def _jobs(self) -> list[dict[str, Any]]:
        if self._input_format == "request":
            tool_request_id = self._tool_request_id
            assert tool_request_id, "request not exected"
            jobs = self._dataset_populator.galaxy_interactor.jobs_for_tool_request(tool_request_id)
        else:
            response = self._assert_executed_ok()
            jobs = response["jobs"]
        return jobs

    def assert_has_n_jobs(self, n: int) -> Self:
        self._assert_executed_ok()
        jobs = self._jobs
        if (num_jobs := len(jobs)) != n:
            raise AssertionError(f"Expected tool execution to produce {n} jobs but it produced {num_jobs}")
        return self

    @property
    def _tool_request(self):
        tool_request_id = self._tool_request_id
        assert tool_request_id, "No tool request set - was tool executed as a request"
        return self._dataset_populator.get_tool_request(tool_request_id)

    @property
    def _implicit_collections(self) -> list:
        response = self._assert_executed_ok()
        if self._input_format == "request":
            tool_request = self._tool_request
            collections = tool_request["implicit_collections"]
        else:
            collections = response["implicit_collections"]
        return collections

    def assert_creates_n_implicit_collections(self, n: int) -> Self:
        collections = self._implicit_collections
        if len(collections) != n:
            raise AssertionError(f"Expected tool execution to produce {n} implicit but it produced {len(collections)}")
        return self

    def assert_creates_implicit_collection(self, index: str | int) -> "DescribeToolExecutionOutputCollection":
        collections = self._implicit_collections
        assert isinstance(index, int)  # TODO: implement and then prefer str.
        history_id = self._ensure_history_id
        return DescribeToolExecutionOutputCollection(self._dataset_populator, history_id, collections[index]["id"])

    @property
    def assert_has_single_job(self) -> DescribeJob:
        return self.assert_has_n_jobs(1).assert_has_job(0)

    def assert_has_job(self, job_index: int = 0) -> DescribeJob:
        self._assert_executed_ok()
        job = self._jobs[job_index]
        history_id = self._ensure_history_id
        return DescribeJob(self._dataset_populator, history_id, job["id"])

    @property
    def that_fails(self) -> DescribeFailure:
        self._ensure_executed()
        execute_response = self._execute_response
        assert execute_response is not None
        tool_request = None
        if execute_response.status_code != 200:
            return DescribeFailure(execute_response)
        else:
            self._assert_executed_ok()
            jobs = self._jobs
            for job in jobs:
                final_state = self._dataset_populator.wait_for_job(job["id"])
                assert final_state == "error"
            if self._tool_request_id:
                tool_request = self._tool_request
            return DescribeFailure(execute_response, tool_request)

    # alternative assert_ syntax for cases where it reads better.
    @property
    def assert_fails(self) -> DescribeFailure:
        return self.that_fails


class GiHttpMixin:
    """Mixin for adapting Galaxy testing populators helpers to bioblend."""

    _gi: GalaxyClient

    @property
    def _api_key(self):
        return self._gi.key

    def _api_url(self):
        return self._gi.url

    def _get(self, route, data=None, headers=None, admin=False) -> Response:
        return self._gi.make_get_request(self._url(route), params=data)

    def _post(
        self, route, data=None, files=None, headers=None, admin=False, json: bool = False, anon: bool = False
    ) -> Response:
        if headers is None:
            headers = {}
        headers = headers.copy()
        if not anon:
            headers["x-api-key"] = self._gi.key
        return requests.post(self._url(route), data=data, headers=headers, timeout=DEFAULT_SOCKET_TIMEOUT)

    def _put(self, route, data=None, headers=None, admin=False, json: bool = False):
        if headers is None:
            headers = {}
        headers = headers.copy()
        headers["x-api-key"] = self._gi.key
        return requests.put(self._url(route), data=data, headers=headers, timeout=DEFAULT_SOCKET_TIMEOUT)

    def _delete(self, route, data=None, headers=None, admin=False, json: bool = False):
        if headers is None:
            headers = {}
        headers = headers.copy()
        headers["x-api-key"] = self._gi.key
        return requests.delete(self._url(route), data=data, headers=headers, timeout=DEFAULT_SOCKET_TIMEOUT)

    def _url(self, route):
        route = route.removeprefix("/api/")

        return f"{self._api_url()}/{route}"


class GiDatasetPopulator(GiHttpMixin, BaseDatasetPopulator):
    """Implementation of BaseDatasetPopulator backed by bioblend."""

    def __init__(self, gi):
        """Construct a dataset populator from a bioblend GalaxyInstance."""
        self._gi = gi

    def _summarize_history(self, history_id: str) -> None:
        pass


class GiDatasetCollectionPopulator(GiHttpMixin, BaseDatasetCollectionPopulator):
    """Implementation of BaseDatasetCollectionPopulator backed by bioblend."""

    def __init__(self, gi):
        """Construct a dataset collection populator from a bioblend GalaxyInstance."""
        self._gi = gi
        self.dataset_populator = GiDatasetPopulator(gi)
        self.dataset_collection_populator = GiDatasetCollectionPopulator(gi)

    def _create_collection(self, payload):
        create_response = self._post("dataset_collections", data=payload, json=True)
        return create_response


class GiWorkflowPopulator(GiHttpMixin, BaseWorkflowPopulator):
    """Implementation of BaseWorkflowPopulator backed by bioblend."""

    def __init__(self, gi):
        """Construct a workflow populator from a bioblend GalaxyInstance."""
        self._gi = gi
        self.dataset_populator = GiDatasetPopulator(gi)


ListContentsDescription = list[str] | list[tuple[str, str]]


class TargetHistory:
    def __init__(
        self,
        dataset_populator: DatasetPopulator,
        dataset_collection_populator: DatasetCollectionPopulator,
        history_id: str,
    ):
        self._dataset_populator = dataset_populator
        self._dataset_collection_populator = dataset_collection_populator
        self._history_id = history_id

    @property
    def id(self) -> str:
        return self._history_id

    def with_dataset(
        self,
        content: str,
        named: str | None = None,
    ) -> "HasSrcDict":
        kwd = {}
        if named is not None:
            kwd["name"] = named
        new_dataset = self._dataset_populator.new_dataset(
            history_id=self._history_id,
            content=content,
            assert_ok=True,
            wait=True,
            **kwd,
        )
        return HasSrcDict("hda", new_dataset)

    def with_dataset_for_test_file(
        self,
        filename: str,
        file_type: str,
        named: str | None = None,
    ) -> "HasSrcDict":
        """Upload a real test-data file with an explicit ``file_type`` (ext preserved).

        Unlike ``with_dataset`` (which uploads inline text and lets the server
        sniff/auto-decompress), this stages an actual file - e.g. a compressed
        ``*.fasta.gz`` - and forces ``ext`` to ``file_type`` so it is kept in
        that (possibly compressed) datatype. Useful for exercising job-time
        implicit conversion of compressed inputs.
        """
        test_data_resolver = TestDataResolver()
        kwd: dict[str, Any] = {"file_type": file_type, "wait": True}
        if named is not None:
            kwd["name"] = named
        new_dataset = self._dataset_populator.new_dataset(
            history_id=self._history_id,
            content=open(test_data_resolver.get_filename(filename), "rb"),
            assert_ok=True,
            **kwd,
        )
        return HasSrcDict("hda", new_dataset)

    def with_deferred_dataset(
        self,
        uri: str,
        named: str | None = None,
        ext: str | None = None,
    ) -> "HasSrcDict":
        kwd = {}
        if named is not None:
            kwd["name"] = named
        new_dataset = self._dataset_populator.create_deferred_hda(
            history_id=self._history_id,
            uri=uri,
            ext=ext,
        )
        return HasSrcDict("hda", new_dataset)

    def with_deferred_dataset_for_test_file(
        self,
        filename: str,
        named: str | None = None,
        ext: str | None = None,
    ) -> "HasSrcDict":
        base64_url = self._dataset_populator.base64_url_for_test_file(filename)
        return self.with_deferred_dataset(base64_url, named=named, ext=ext)

    def with_unpaired(self) -> "HasSrcDict":
        return self._fetch_response(
            self._dataset_collection_populator.create_unpaired_in_history(self._history_id, wait=True)
        )

    def with_paired_or_unpaired_pair(self) -> "HasSrcDict":
        return self._fetch_response(
            self._dataset_collection_populator.create_paired_or_unpaired_pair_in_history(self._history_id, wait=True)
        )

    def with_list_of_paired_and_unpaired(self) -> "HasSrcDict":
        return self._fetch_response(
            self._dataset_collection_populator.create_list_of_paired_and_unpaired_in_history(
                self._history_id, wait=True
            )
        )

    def with_pair(self, contents: list[str] | None = None) -> "HasSrcDict":
        return self._fetch_response(
            self._dataset_collection_populator.create_pair_in_history(
                self._history_id, contents=contents, direct_upload=True, wait=True
            )
        )

    def with_list(self, contents: ListContentsDescription | None = None) -> "HasSrcDict":
        return self._fetch_response(
            self._dataset_collection_populator.create_list_in_history(
                self._history_id, contents=contents, direct_upload=True, wait=True
            )
        )

    def with_sample_sheet(self, contents: ListContentsDescription | None = None) -> "HasSrcDict":
        if contents is None:
            contents = [("foo", "text for foo element")]
        create_response = self._dataset_collection_populator.create_sample_sheet(
            self._history_id, contents=contents, column_definitions=[], rows={c[0]: [] for c in contents}
        )
        api_asserts.assert_status_code_is_ok(create_response)
        return HasSrcDict("hdca", create_response.json())

    def with_example_list_of_pairs(self) -> "HasSrcDict":
        return HasSrcDict("hdca", self._dataset_collection_populator.example_list_of_pairs(self._history_id))

    def with_example_list_of_lists(self) -> "HasSrcDict":
        return HasSrcDict(
            "hdca",
            self._dataset_collection_populator.create_list_of_list_in_history(self._history_id, wait=True).json()["id"],
        )

    def with_example_list_of_list_of_pairs(self) -> "HasSrcDict":
        list_of_pairs_id = self._dataset_collection_populator.example_list_of_pairs(self._history_id)
        response = self._dataset_collection_populator.create_nested_collection(
            self._history_id, "list:list:paired", collection=[list_of_pairs_id]
        )
        api_asserts.assert_status_code_is_ok(response)
        return HasSrcDict("hdca", response.json())

    @classmethod
    def _fetch_response(clz, response: Response) -> "HasSrcDict":
        api_asserts.assert_status_code_is_ok(response)
        hdca = response.json()["output_collections"][0]
        return HasSrcDict("hdca", hdca)

    def execute(self, tool_id: str) -> "DescribeToolExecution":
        return self._dataset_populator.describe_tool_execution(tool_id).in_history(self)


class SrcDict(TypedDict):
    src: str
    id: str


class HasSrcDict:
    api_object: str | dict[str, Any]

    def __init__(self, src_type: str, api_object: str | dict[str, Any]):
        self.src_type = src_type
        self.api_object = api_object

    @property
    def id(self) -> str:
        has_id = self.api_object
        return has_id if isinstance(has_id, str) else cast(str, has_id["id"])

    @property
    def src_dict(self) -> SrcDict:
        return SrcDict({"src": self.src_type, "id": self.id})

    @property
    def to_dict(self):
        return self.api_object


def wait_on(function: Callable, desc: str, timeout: timeout_type = DEFAULT_TIMEOUT):
    return tool_util_wait_on(function, desc, timeout)


def wait_on_assertion(function: Callable, desc: str, timeout: timeout_type = DEFAULT_TIMEOUT):
    def inner_func():
        try:
            function()
            return True
        except AssertionError:
            return False

    wait_on(inner_func, desc, timeout)
