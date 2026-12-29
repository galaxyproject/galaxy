import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import zipfile
from collections.abc import (
    Callable,
    Generator,
)
from http.cookiejar import DefaultCookiePolicy
from json import dumps
from logging import getLogger
from typing import (
    Any,
    cast,
    Literal,
    NamedTuple,
    NotRequired,
)

from packaging.version import Version
from requests import Response
from requests.cookies import RequestsCookieJar
from typing_extensions import (
    Protocol,
    TypedDict,
)

from galaxy import util
from galaxy.exceptions import RequestParameterInvalidException
from galaxy.tool_util.client.staging import StagingInterface
from galaxy.tool_util.parameters import (
    DataRequestUri,
    input_models_from_json,
    job_from_test_case_state,
    RequestToolState,
    TestCaseToolState,
    ToolParameterBundle,
)
from galaxy.tool_util.parser.interface import (
    resolve_element_tests,
    TestCollectionDef,
    TestCollectionOutputDef,
    TestSourceTestOutputColllection,
    ToolSourceTestOutputs,
    XmlTestCollectionDefDict,
)
from galaxy.tool_util.parser.util import FLOAT_OUTPUT_ATTRIBUTES
from galaxy.tool_util.verify.test_data import TestDataResolver
from galaxy.tool_util_models.testing_types import (
    AssertionList,
    DirectCredential,
)
from galaxy.tool_util_models.tool_source import (
    JsonTestCollectionDefCollectionElementDict,
    JsonTestCollectionDefDatasetElementDict,
    JsonTestCollectionDefDict,
    JsonTestCollectionDefElementDict,
    JsonTestDatasetDefDict,
)
from galaxy.util import requests
from galaxy.util.bunch import Bunch
from galaxy.util.checkers import ZIP_LEADING_SIGNATURES
from galaxy.util.compression_utils import CompressedFile
from galaxy.util.hash_util import (
    memory_bound_hexdigest,
    parse_checksum_hash,
)
from galaxy.util.json import restore_inf_nan
from . import (
    verify,
    verify_job_metadata,
)
from ._types import (
    ExpandedToolInputs,
    ExpandedToolInputsJsonified,
    RawTestToolRequest,
    RequiredDataTablesT,
    RequiredFilesT,
    RequiredLocFileT,
    ToolTestDescriptionDict,
    ValueStateRepresentationT,
)
from .wait import (
    DEFAULT_POLLING_BACKOFF,
    DEFAULT_POLLING_DELTA,
    TimeoutAssertionError,
    wait_on,
)

log = getLogger(__name__)

UseLegacyApiT = Literal["always", "never"]
DEFAULT_USE_LEGACY_API: UseLegacyApiT = "always"

# Off by default because it can pound the database pretty heavily
# and result in sqlite errors on larger tests or larger numbers of
# tests.
VERBOSE_ERRORS = util.asbool(os.environ.get("GALAXY_TEST_VERBOSE_ERRORS", False))
UPLOAD_ASYNC = util.asbool(os.environ.get("GALAXY_TEST_UPLOAD_ASYNC", True))
ERROR_MESSAGE_DATASET_SEP = "--------------------------------------"


def _new_session() -> requests.Session:
    # RetrySession because requests mounts its adapters with max_retries=0,
    # so a connection the server closed while pooled is surfaced rather than
    # retried. urllib3's default allowed_methods excludes POST, so no retry
    # can resubmit work.
    session = requests.RetrySession(total=3, connect=3, read=3, status=0)
    # Cookie storage is blocked so behaviour matches the module-level
    # helpers, which discard their session - callers pass cookies explicitly.
    session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
    return session


DEFAULT_TOOL_TEST_WAIT: int = int(os.environ.get("GALAXY_TEST_DEFAULT_WAIT", 86400))
# Split, because a single scalar would apply the read budget to the connect
# too - a connect nothing answers would cost the full read timeout.
CONNECT_TIMEOUT: float = float(os.environ.get("GALAXY_TEST_CONNECT_TIMEOUT", 30))
DEFAULT_TIMEOUT: tuple[float, float] = (CONNECT_TIMEOUT, util.DEFAULT_SOCKET_TIMEOUT)
POLLING_DELTA: float = float(os.environ.get("GALAXY_TEST_POLLING_DELTA", DEFAULT_POLLING_DELTA))
POLLING_BACKOFF: float = float(os.environ.get("GALAXY_TEST_POLLING_BACKOFF", DEFAULT_POLLING_BACKOFF))
CLEANUP_TEST_HISTORIES = "GALAXY_TEST_NO_CLEANUP" not in os.environ
DEFAULT_TARGET_HISTORY = os.environ.get("GALAXY_TEST_HISTORY_ID", None)

DEFAULT_FTYPE = "auto"
# This following default dbkey was traditionally hg17 before Galaxy 18.05,
# restore this behavior by setting GALAXY_TEST_DEFAULT_DBKEY to hg17.
DEFAULT_DBKEY = os.environ.get("GALAXY_TEST_DEFAULT_DBKEY", "?")


class OutputsDict(dict):
    """Ordered dict that can also be accessed by index.

    >>> out = OutputsDict()
    >>> out['item1'] = 1
    >>> out['item2'] = 2
    >>> out[1] == 2 == out['item2']
    True
    """

    def __getitem__(self, item):
        if isinstance(item, int):
            return self[list(self.keys())[item]]
        else:
            return super().__getitem__(item)


JobDataT = dict[str, Any]
JobDataCallbackT = Callable[[JobDataT], None]


class ValidToolTestDict(TypedDict):
    inputs: ExpandedToolInputs
    request: NotRequired[RawTestToolRequest | None]
    request_schema: NotRequired[dict[str, Any] | None]
    request_unavailable_reason: NotRequired[str | None]
    outputs: ToolSourceTestOutputs
    output_collections: list[TestSourceTestOutputColllection]
    stdout: NotRequired[AssertionList]
    stderr: NotRequired[AssertionList]
    expect_exit_code: NotRequired[str | int | None]
    expect_failure: NotRequired[bool]
    expect_test_failure: NotRequired[bool]
    maxseconds: NotRequired[int | None]
    num_outputs: NotRequired[str | int | None]
    command_line: NotRequired[AssertionList]
    command_version: NotRequired[AssertionList]
    required_files: NotRequired[RequiredFilesT]
    required_data_tables: NotRequired[RequiredDataTablesT]
    required_loc_files: NotRequired[RequiredLocFileT]
    credentials: NotRequired[list[DirectCredential] | None]
    error: Literal[False]
    tool_id: str
    tool_version: str
    profile: NotRequired[str | None]
    test_index: int
    value_state_representation: NotRequired[ValueStateRepresentationT]


class InvalidToolTestDict(TypedDict):
    error: Literal[True]
    tool_id: str
    tool_version: str
    profile: NotRequired[str | None]
    test_index: int
    inputs: Any
    exception: str
    request_unavailable_reason: NotRequired[str | None]
    maxseconds: int | None
    value_state_representation: NotRequired[ValueStateRepresentationT]


ToolTestDict = ValidToolTestDict | InvalidToolTestDict
ToolTestDictsT = list[ToolTestDict]


class PathOrLocation(NamedTuple):
    name: str
    path: str | None
    location: str | None


def stage_data_in_history(
    galaxy_interactor: "GalaxyInteractorApi",
    tool_id: str,
    all_test_data,
    history: str,
    force_path_paste=False,
    maxseconds=DEFAULT_TOOL_TEST_WAIT,
    tool_version=None,
    test_data_resolver: TestDataResolver | None = None,
):
    assert tool_id, "Tool id not set"

    staging_interface = InteractorStagingInterface(galaxy_interactor, maxseconds=maxseconds, upload_async=UPLOAD_ASYNC)
    job = {}
    for test_data in all_test_data:
        test_dict = galaxy_interactor.remote_to_input(
            test_data=test_data, tool_id=tool_id, force_path_paste=force_path_paste, tool_version=tool_version
        )
        job[test_data["fname"]] = test_dict
    resolve_data = test_data_resolver.get_filename if test_data_resolver else None
    staging_interface.stage(
        "tool",
        history_id=history,
        job=job,
        use_path_paste=force_path_paste,
        resolve_data=resolve_data,
    )
    staging_interface.handle_jobs()
    galaxy_interactor.uploads = job
    return


def stage_request_in_history(
    galaxy_interactor: "GalaxyInteractorApi",
    testdef: "ToolTestDescription",
    history: str,
    force_path_paste: bool = False,
    maxseconds: int | None = DEFAULT_TOOL_TEST_WAIT,
    test_data_resolver: TestDataResolver | None = None,
) -> dict[str, Any]:
    """Stage the datasets and collections of a test's request by the tool's parameter models.

    Returns the request with dataset and collection references in place of
    the test's dataset and collection definitions, not yet validated.
    """
    request = testdef.request
    request_schema = testdef.request_schema
    assert request is not None, "Request not set"
    assert request_schema is not None, "Request schema not set"
    input_models = input_models_from_json(request_schema["parameters"])
    required_files = {test_data["fname"]: test_data for test_data in testdef.test_data()}
    fnames_by_name: dict[str, set[str]] = {}

    def staging_value(fname: str) -> dict[str, Any]:
        value = galaxy_interactor.remote_to_input(
            required_files[fname],
            tool_id=testdef.tool_id,
            force_path_paste=force_path_paste,
            tool_version=testdef.tool_version,
        )
        if name := value.get("name"):
            fnames_by_name.setdefault(name, set()).add(fname)
        return value

    def adapt_dataset(test_input: JsonTestDatasetDefDict) -> dict[str, Any]:
        # if path is not set it might be a composite file with a path,
        # e.g. composite_shapefile
        test_input_path = test_input.get("path", "")
        if test_input_path not in required_files and (location := test_input.get("location")):
            return DataRequestUri(url=location, ext=test_input.get("filetype") or "auto").model_dump()
        return staging_value(cast(str, test_input_path))

    def adapt_element(element: JsonTestCollectionDefElementDict) -> dict[str, Any]:
        if element.get("class") == "Collection":
            collection_element = cast(JsonTestCollectionDefCollectionElementDict, element)
            return {
                "class": "Collection",
                "identifier": collection_element["identifier"],
                "collection_type": collection_element["collection_type"],
                "elements": [adapt_element(e) for e in collection_element.get("elements") or []],
            }
        dataset_element = cast(JsonTestCollectionDefDatasetElementDict, element)
        value = {**staging_value(cast(str, dataset_element["path"])), "identifier": dataset_element["identifier"]}
        if tags := dataset_element.get("tags"):
            value["tags"] = tags
        return value

    def adapt_collection(test_collection: JsonTestCollectionDefDict) -> dict[str, Any]:
        return {
            "class": "Collection",
            "collection_type": test_collection["collection_type"],
            "name": test_collection.get("name") or "Unnamed Collection",
            "fields": test_collection.get("fields"),
            "elements": [adapt_element(e) for e in test_collection.get("elements") or []],
        }

    job = job_from_test_case_state(
        TestCaseToolState(input_state=request), input_models, adapt_dataset, adapt_collection
    )
    staging_interface = InteractorStagingInterface(galaxy_interactor, maxseconds=maxseconds, upload_async=UPLOAD_ASYNC)
    staged_request, datasets = staging_interface.stage_inputs(
        history,
        job,
        input_models,
        tool_or_workflow="tool",
        use_path_paste=force_path_paste,
        resolve_data=test_data_resolver.get_filename if test_data_resolver else None,
    )
    staging_interface.handle_jobs()
    galaxy_interactor.uploads = _uploads_by_fname(datasets, fnames_by_name)
    return staged_request


def _uploads_by_fname(datasets: list[dict[str, Any]], fnames_by_name: dict[str, set[str]]) -> dict[str, dict[str, str]]:
    """Key staged datasets by the test file they came from, like ``stage_data_in_history`` does.

    A dataset is named after the basename of its path or location, so a name
    shared by several test files keys their datasets by name and id instead.
    """
    uploads: dict[str, dict[str, str]] = {}
    for dataset in datasets:
        name = dataset.get("name") or dataset["id"]
        fnames = fnames_by_name.get(name, set())
        if len(fnames) == 1:
            name = next(iter(fnames))
        if name in uploads:
            name = f"{name} ({dataset['id']})"
        uploads[name] = {"src": "hda", "id": dataset["id"]}
    return uploads


def _submit_with_legacy_api(testdef: "ToolTestDescription", use_legacy_api: "UseLegacyApiT") -> bool:
    if testdef.credentials:
        # Force legacy API for credential-bearing tests since /api/tools already supports credentials_context.
        return True
    if testdef.value_state_representation == "test_case_json":
        # Don't submit user / YAML tools to the old endpoint.
        return False
    return use_legacy_api == "always"


class RunToolResponse(NamedTuple):
    inputs: dict[str, Any]
    outputs: OutputsDict
    output_collections: dict[str, Any]
    jobs: list[dict[str, Any]]


class ToolSubmissionResponse(NamedTuple):
    inputs: dict[str, Any]
    tool_request_id: str | None  # None for legacy submissions
    submit_response_object: dict[str, Any]  # raw validated response
    is_legacy: bool
    cleanup: Callable[[], None] | None = None


class InteractorStagingInterface(StagingInterface):
    def __init__(self, galaxy_interactor: "GalaxyInteractorApi", maxseconds: int | None, upload_async: bool) -> None:
        super().__init__()
        self.galaxy_interactor = galaxy_interactor
        self.maxseconds = maxseconds or DEFAULT_TOOL_TEST_WAIT
        self.upload_async = upload_async
        self.job_responses: list[dict[str, Any]] = []

    def _post(self, api_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self.galaxy_interactor._post(api_path, payload, json=True)
        assert response.status_code == 200, f"Staging failed: {response.text}"
        return response.json()

    def _handle_job(self, job_response: dict[str, Any]):
        if not self.upload_async:
            return self.galaxy_interactor.wait_for_job(
                job_response["id"], job_response["history_id"], maxseconds=self.maxseconds
            )
        else:
            self.job_responses.append(job_response)
        return

    def handle_jobs(self):
        for job_response in self.job_responses:
            self.galaxy_interactor.wait_for_job(job_response["id"], job_response["history_id"], self.maxseconds)

    @property
    def use_fetch_api(self):
        return True


def raise_for_status(response: Response) -> None:
    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as e:
        try:
            body = response.json()
        except Exception:
            body = response.text
        raise requests.exceptions.HTTPError(f"{e} - Response body: {body}", response=response) from e


DISCOVERED_OUTPUT_PREFIX = "__new_primary_file_"


def discovered_output_name(name: str, designation: str) -> str:
    """Job output association name of a dataset discovered for output ``name``."""
    return f"{DISCOVERED_OUTPUT_PREFIX}{name}|{designation}__"


def is_discovered_output(output_name: str, name: str | None = None) -> bool:
    """Whether ``output_name`` is a discovered dataset, optionally of output ``name``."""
    prefix = DISCOVERED_OUTPUT_PREFIX if name is None else f"{DISCOVERED_OUTPUT_PREFIX}{name}|"
    return output_name.startswith(prefix)


def split_declared_job_outputs(job_outputs: list[dict[str, Any]]) -> tuple[OutputsDict, dict[str, Any]]:
    """Split job outputs into declared datasets and collections."""
    outputs = OutputsDict()
    output_collections: dict[str, Any] = {}
    for job_output in job_outputs:
        # Discovered datasets appear once the job finishes; legacy submit responses never list them.
        if is_discovered_output(job_output["name"]):
            continue
        if "dataset" in job_output:
            outputs[job_output["name"]] = job_output["dataset"]
        else:
            output_collections[job_output["name"]] = job_output["dataset_collection_instance"]
    return outputs, output_collections


def _test_data_params(filename: str, tool_version: str | None) -> dict[str, str]:
    # Passed as request params, not formatted into the URL: a literal "+" in a
    # version such as "0.39+galaxy4" decodes to a space server-side, and the
    # toolbox then silently resolves the newest version's test data instead.
    params = {"filename": filename}
    if tool_version:
        params["tool_version"] = tool_version
    return params


class GalaxyInteractorApi:
    # api_key and cookies can also be manually set by UsesApiTestCaseMixin._different_user()
    api_key: str | None
    cookies: RequestsCookieJar | None
    keep_outputs_dir: str | None

    def __init__(self, **kwds):
        self.api_url = f"{kwds['galaxy_url'].rstrip('/')}/api"
        self.cookies = None
        self.master_api_key = kwds["master_api_key"]
        self._session_factory = kwds.get("session_factory", _new_session)
        self._sessions = threading.local()
        self.api_key = self._get_user_key(
            kwds.get("api_key"), kwds.get("master_api_key"), test_user=kwds.get("test_user")
        )
        if kwds.get("user_api_key_is_admin_key", False):
            self.master_api_key = self.api_key
        self.keep_outputs_dir = kwds.get("keep_outputs_dir", None)
        self.download_attempts = kwds.get("download_attempts", 1)
        self.download_sleep = kwds.get("download_sleep", 1)
        self.polling_delta = kwds.get("polling_delta", POLLING_DELTA)
        self.polling_backoff = kwds.get("polling_backoff", POLLING_BACKOFF)
        # Local test data directories.
        self.test_data_directories = kwds.get("test_data") or []

        self._target_galaxy_version = None

        # Per thread: test cases run concurrently on one interactor (``--parallel-tests``),
        # and a shared mapping let one case submit with another case's staged inputs.
        self._uploads = threading.local()

    @property
    def uploads(self) -> dict:
        """Test input filenames mapped to the datasets staged for them by the current thread."""
        if not hasattr(self._uploads, "value"):
            self._uploads.value = {}
        return self._uploads.value

    @uploads.setter
    def uploads(self, value: dict) -> None:
        self._uploads.value = value

    @property
    def target_galaxy_version(self):
        if self._target_galaxy_version is None:
            self._target_galaxy_version = Version(self._get("version").json()["version_major"])
        return self._target_galaxy_version

    @property
    def supports_test_data_download(self):
        return self.target_galaxy_version >= Version("19.01")

    def _get_user_key(self, user_key: str | None, admin_key: str | None, test_user: str | None = None) -> str | None:
        if not test_user:
            test_user = "test@bx.psu.edu"
        if user_key:
            return user_key
        test_user_response = self.ensure_user_with_email(test_user)
        if not admin_key:
            raise Exception("Must specify either a user key or admin key to interact with the Galaxy API")
        return self._post(f"users/{test_user_response['id']}/api_key", key=admin_key).json()

    def get_tests_summary(self):
        response = self._get("tools/tests_summary")
        assert response.status_code == 200, f"Non 200 response from tool tests available API. [{response.content}]"
        return response.json()

    def get_tool_inputs(self, tool_id: str, tool_version: str | None = None) -> ToolParameterBundle:
        url = f"tools/{tool_id}/inputs"
        params = {"tool_version": tool_version} if tool_version else None
        response = self._get(url, data=params)
        assert response.status_code == 200, f"Non 200 response from tool inputs API. [{response.content}]"
        raw_inputs_array = response.json()
        tool_parameter_bundle = input_models_from_json(raw_inputs_array)
        return tool_parameter_bundle

    def get_tool_tests(self, tool_id: str, tool_version: str | None = None) -> list[ToolTestDescriptionDict]:
        url = f"tools/{tool_id}/test_data"
        params = {"tool_version": tool_version} if tool_version else None
        response = self._get(url, data=params)
        assert response.status_code == 200, f"Non 200 response from tool test API. [{response.content}]"
        tool_tests = cast(list[ToolTestDescriptionDict], response.json())
        for tool_test in tool_tests:
            for output in tool_test["outputs"]:
                attributes = output["attributes"]
                for attribute_name in FLOAT_OUTPUT_ATTRIBUTES:
                    if attribute_name in attributes:
                        attributes[attribute_name] = restore_inf_nan(attributes[attribute_name])
        return tool_tests

    def verify_output_collection(
        self,
        output_collection_def,
        output_collection_id,
        history,
        tool_id,
        tool_version=None,
        profile: str | None = None,
    ):
        data_collection = self._get(
            f"dataset_collections/{output_collection_id}", data={"instance_type": "history"}
        ).json()

        def verify_dataset(element, element_attrib, element_outfile):
            hda = element["object"]
            try:
                self.verify_output_dataset(
                    history,
                    hda_id=hda["id"],
                    outfile=element_outfile,
                    attributes=element_attrib,
                    tool_id=tool_id,
                    tool_version=tool_version,
                    profile=profile,
                )
            except AssertionError as e:
                raise AssertionError(
                    f"Collection element {element.get('element_identifier', '')} of collection {output_collection_def.name}: {e}"
                )

        verify_collection(output_collection_def, data_collection, verify_dataset)

    def verify_output(
        self,
        history_id,
        jobs,
        output_data,
        output_testdef,
        tool_id,
        maxseconds,
        tool_version=None,
        profile: str | None = None,
    ):
        outfile = output_testdef.outfile
        attributes = output_testdef.attributes
        name = output_testdef.name
        expected_count = attributes.get("count")
        min_count = attributes.get("min")
        max_count = attributes.get("max")
        hid = self.__output_id(output_data)
        # TODO: verify the dataset is in the 'ok' state in here.
        try:
            self.verify_output_dataset(
                history_id=history_id,
                hda_id=hid,
                outfile=outfile,
                attributes=attributes,
                tool_id=tool_id,
                tool_version=tool_version,
                profile=profile,
            )
        except AssertionError as e:
            raise AssertionError(f"Output {name}: {str(e)}")

        primary_datasets = attributes.get("primary_datasets", {})
        job_id = self._dataset_provenance(history_id, hid)["job_id"]
        outputs_response = self._get(f"jobs/{job_id}/outputs")
        outputs_response.raise_for_status()
        outputs = outputs_response.json()
        found_datasets = 0
        for output in outputs:
            if output["name"] == name or is_discovered_output(output["name"], name):
                found_datasets += 1
        if expected_count is not None and expected_count != found_datasets:
            raise AssertionError(
                f"Output '{name}': expected to have '{expected_count}' datasets, but it had '{found_datasets}'"
            )
        if min_count is not None and min_count > found_datasets:
            raise AssertionError(
                f"Output '{name}': expected to have at least '{min_count}' datasets, but it had '{found_datasets}'"
            )
        if max_count is not None and max_count < found_datasets:
            raise AssertionError(
                f"Output '{name}': expected to have at most '{max_count}' datasets, but it had '{found_datasets}'"
            )
        for designation, (primary_outfile, primary_attributes) in primary_datasets.items():
            primary_output = None
            for output in outputs:
                if output["name"] == discovered_output_name(name, designation):
                    primary_output = output
                    break

            if not primary_output:
                raise Exception(
                    f"Failed to find primary dataset with designation [{designation}] for output with name [{name}]"
                )

            primary_hda_id = primary_output["dataset"]["id"]
            try:
                self.verify_output_dataset(
                    history_id,
                    primary_hda_id,
                    primary_outfile,
                    primary_attributes,
                    tool_id=tool_id,
                    tool_version=tool_version,
                    profile=profile,
                )
            except AssertionError as e:
                raise AssertionError(f"Primary output {name}: {str(e)}")

    def wait_for_jobs(self, history_id, jobs, maxseconds):
        for job in jobs:
            self.wait_for_job(job["id"], history_id, maxseconds)

    def verify_output_dataset(
        self, history_id, hda_id, outfile, attributes, tool_id, tool_version=None, profile: str | None = None
    ):
        fetcher = self.__dataset_fetcher(history_id)
        test_data_downloader = self.__test_data_downloader(tool_id, tool_version, attributes)
        verify_hid(
            outfile,
            hda_id=hda_id,
            attributes=attributes,
            dataset_fetcher=fetcher,
            test_data_downloader=test_data_downloader,
            keep_outputs_dir=self.keep_outputs_dir,
            profile=profile,
            get_delimiter=lambda: self._dataset_delimiter(history_id, hda_id),
        )
        self._verify_metadata(history_id, hda_id, attributes)

    def _dataset_delimiter(self, history_id, hid):
        """Delimiter the datatype recorded for this dataset, if it declares one.

        Tabular datatypes publish their column separator as ``delimiter`` metadata,
        which is what csv outputs need assertions to split on.
        """
        response = self._get(f"histories/{history_id}/contents/{hid}")
        if response.status_code != 200:
            return None
        return response.json().get("metadata_delimiter")

    def _verify_metadata(self, history_id, hid, attributes):
        """Check dataset metadata.

        ftype on output maps to `file_ext` on the hda's API description, `name`, `info`,
        `dbkey`, `tags` and `visible` all map to the API description directly. Other metadata
        attributes are assumed to be datatype-specific and mapped with a prefix of `metadata_`.
        """

        if metadata := get_metadata_to_test(attributes):

            def wait_for_content():
                response = self._get(f"histories/{history_id}/contents/{hid}")
                try:
                    response.raise_for_status()
                    return response.json()
                except requests.exceptions.HTTPError:
                    return None

            dataset = wait_on(wait_for_content, desc="dataset metadata", timeout=10)
            compare_expected_metadata_to_api_response(metadata, dataset)

    def wait_for_job(self, job_id: str, history_id: str | None = None, maxseconds=DEFAULT_TOOL_TEST_WAIT) -> None:
        try:
            self.wait_for(lambda: self.__job_ready(job_id, history_id), maxseconds=maxseconds)
        except TimeoutAssertionError:
            # Nobody will wait for this job anymore, stop it so it doesn't keep
            # occupying a job runner slot needed by subsequent tests.
            self._cancel_job(job_id)
            raise

    def _cancel_job(self, job_id: str) -> None:
        try:
            response = self._delete(f"jobs/{job_id}")
            response.raise_for_status()
        except Exception as e:
            log.warning("Failed to cancel job %s after timeout: %s", job_id, e)

    def wait_on_tool_request(self, tool_request_id: str):
        def state():
            state_response = self._get(f"tool_requests/{tool_request_id}/state")
            state_response.raise_for_status()
            return state_response.json()

        def is_ready():
            is_complete = state() in ["submitted", "failed"]
            return True if is_complete else None

        self.wait_for(is_ready, "waiting for tool request to submit")
        return state() == "submitted"

    def get_tool_request(self, tool_request_id: str):
        response_raw = self._get(f"tool_requests/{tool_request_id}")
        response_raw.raise_for_status()
        return response_raw.json()

    def wait_for(self, func: Callable, what: str = "tool test run", **kwd) -> None:
        walltime_exceeded = int(kwd.get("maxseconds", DEFAULT_TOOL_TEST_WAIT))
        return wait_on(func, what, walltime_exceeded, delta=self.polling_delta, polling_backoff=self.polling_backoff)

    def get_job_stdio(self, job_id: str) -> dict[str, Any]:
        return self.__get_job_stdio(job_id).json()

    def __get_job(self, job_id: str) -> Response:
        return self._get(f"jobs/{job_id}")

    def __get_job_stdio(self, job_id: str) -> Response:
        return self._get(f"jobs/{job_id}?full=true")

    def get_history(self, history_name: str = "test_history") -> dict[str, Any] | None:
        # Return the most recent non-deleted history matching the provided name
        filters = urllib.parse.urlencode({"q": "name", "qv": history_name, "order": "update_time", "show_own": "true"})
        response = self._get(f"histories?{filters}")
        try:
            return response.json()[-1]
        except IndexError:
            return None

    @contextlib.contextmanager
    def test_history(
        self,
        require_new: bool = True,
        cleanup_callback: Callable[[str], None] | None = None,
        name: str | None = None,
    ) -> Generator[str, None, None]:
        history_id = None
        if not require_new:
            history_id = DEFAULT_TARGET_HISTORY

        cleanup = CLEANUP_TEST_HISTORIES
        history_id = history_id or self.new_history(name)
        try:
            yield history_id
        except Exception:
            self._summarize_history(history_id)
            raise
        finally:
            if cleanup and cleanup_callback is not None:
                cleanup_callback(history_id)

    def new_history(self, history_name: str | None = None, publish_history: bool = False) -> str:
        history_name = history_name or "test_history"
        create_response = self._post("histories", {"name": history_name})
        try:
            create_response.raise_for_status()
        except Exception as e:
            raise Exception(f"Error occurred while creating history with name '{history_name}': {e}")
        history_id = create_response.json()["id"]
        if publish_history:
            self.publish_history(history_id)
        return history_id

    def publish_history(self, history_id: str) -> None:
        response = self._put(f"histories/{history_id}", json.dumps({"published": True}))
        response.raise_for_status()

    def test_data_path(self, tool_id, filename, tool_version=None) -> str | None:
        """Path the server can read this test file from, or None if it has none."""
        response = self._get(
            f"tools/{tool_id}/test_data_path", data=_test_data_params(filename, tool_version), admin=True
        )
        result = response.json()
        if response.status_code == 200:
            return result
        if response.status_code == 404:
            # Callers already expect None here - see test_data_download, which
            # checks `local_path is None` - and fall back to downloading the
            # file or looking in the local test-data directories.
            return None
        raise Exception(result["err_msg"])

    def test_data_download(self, tool_id, filename, mode="file", is_output=True, tool_version=None, path_only=False):
        result: str | bytes | None = None
        local_path: str | None = None

        if self.supports_test_data_download:
            response = self._get(f"tools/{tool_id}/test_data_download", data=_test_data_params(filename, tool_version))
            if response.status_code == 200:
                if mode == "file":
                    if path_only:
                        pardir = tempfile.mkdtemp()
                        path = os.path.join(pardir, os.path.basename(filename))
                        with open(path, "wb") as out:
                            out.write(response.content)
                        return out.name
                    else:
                        return response.content
                elif mode == "directory":
                    prefix = os.path.basename(filename)
                    path = tempfile.mkdtemp(prefix=prefix)
                    fileobj = io.BytesIO(response.content)
                    if response.content[:4] in ZIP_LEADING_SIGNATURES and zipfile.is_zipfile(fileobj):
                        with zipfile.ZipFile(fileobj) as contents:
                            contents.extractall(path=path)
                    else:
                        # Galaxy < 21.01
                        with CompressedFile.open_tar(fileobj) as tar_contents:
                            tar_contents.extractall(path=path)
                    result = path
                    if path_only:
                        return result
        else:
            # We can only use local data
            local_path = self.test_data_path(tool_id, filename, tool_version=tool_version)

        if result is None and (local_path is None or not os.path.exists(local_path)):
            local_path = self._find_in_test_data_directories(filename)

        if result is None and local_path is not None and os.path.exists(local_path):
            if mode == "file":
                if path_only:
                    return local_path
                with open(local_path, mode="rb") as f:
                    result = f.read()
            elif mode == "directory":
                # Make a copy, since we are going to clean up the returned path.
                # Keep the root directory, matching the downloaded archive layout.
                path = tempfile.mkdtemp()
                shutil.copytree(local_path, os.path.join(path, os.path.basename(filename)))
                result = path

        if result is None:
            if is_output:
                raise AssertionError(
                    f"Test output file ({filename}) is missing. If you are using planemo, try adding --update_test_data to generate it."
                )
            else:
                raise AssertionError(f"Test input file ({filename}) cannot be found.")

        return result

    def _find_in_test_data_directories(self, filename: str) -> str | None:
        local_path = None
        for test_data_directory in self.test_data_directories:
            local_path = os.path.join(test_data_directory, filename)
            if os.path.exists(local_path):
                break
        return local_path

    def __output_id(self, output_data):
        # Allow data structure coming out of tools API - {id: <id>, output_name: <name>, etc...}
        # or simple id as comes out of workflow API.
        try:
            output_id = output_data.get("id")
        except AttributeError:
            output_id = output_data
        return output_id

    def remote_to_input(self, test_data, tool_id: str, force_path_paste: bool = False, tool_version: str | None = None):
        fname = test_data["fname"]
        tags = test_data.get("tags")
        tool_input = {
            "format": test_data["ftype"],
            "dbkey": test_data["dbkey"],
            "class": test_data.get("class", "File"),
            # Match legacy test behavior
            "decompress": util.string_as_bool(test_data.get("decompress", True)),
        }
        if tags:
            if isinstance(tags, str):
                tags = tags.split(",")
            tool_input["tags"] = tags

        metadata = test_data.get("metadata", {})
        if not hasattr(metadata, "items"):
            raise Exception(f"Invalid metadata description found for input [{fname}] - [{metadata}]")
        tool_input["metadata"] = metadata

        if composite_data := test_data["composite_data"]:
            tool_input["composite_data"] = [
                self._get_path_or_location(
                    fname=fname_,
                    test_data={},
                    tool_id=tool_id,
                    tool_version=tool_version,
                    force_path_paste=force_path_paste,
                ).path
                for fname_ in composite_data
            ]
        else:
            assert fname, "File path is required and cannot be empty string"
            path_or_location = self._get_path_or_location(
                fname,
                test_data,
                tool_id,
                tool_version=tool_version,
                force_path_paste=force_path_paste,
                mode="file" if tool_input["class"].lower() == "file" else "directory",
            )
            if path_or_location.path:
                # The client fetched this file itself, so it lives only here -
                # the server cannot be asked to open it by path.
                tool_input["path"] = path_or_location.path
                tool_input["client_local"] = True
            if path_or_location.location:
                tool_input["location"] = path_or_location.location
            tool_input["name"] = os.path.basename(path_or_location.name)
        return tool_input

    def _get_path_or_location(
        self,
        fname: str,
        test_data: dict[str, Any],
        tool_id: str,
        tool_version: str | None = None,
        force_path_paste: bool = False,
        mode: Literal["file", "directory"] = "file",
    ) -> PathOrLocation:
        file_name = None
        file_name_exists = False
        location = self._ensure_valid_location_in(test_data)
        # Directories are archived client-side, so they must be downloaded
        # rather than path-pasted.
        if fname and force_path_paste and mode == "file":
            file_name = self.test_data_path(tool_id, fname, tool_version=tool_version)
            file_name_exists = file_name is not None and os.path.exists(file_name)
        if not file_name_exists and location is not None:
            return PathOrLocation(name=location, location=location, path=None)
        if file_name is not None:
            return PathOrLocation(name=fname, location=f"file://{file_name}", path=None)
        # Either path paste was not requested, or the server has no path for
        # this file - fetch it instead of pointing the server at nothing.
        path = self.test_data_download(
            tool_id, fname, is_output=False, tool_version=tool_version, mode=mode, path_only=True
        )
        assert isinstance(path, str)
        # Downloaded directories contain their root directory, named after its basename
        if path and mode == "directory":
            path = os.path.join(path, os.path.basename(fname))
        return PathOrLocation(name=fname, location=None, path=path)

    def _ensure_valid_location_in(self, test_data: dict) -> str | None:
        location: str | None = test_data.get("location")
        if location and not util.is_url(location):
            raise ValueError(f"Invalid `location` URL: `{location}`")
        return location

    def _credential_api_call(self, method: str, path: str, data: dict[str, Any] | None = None) -> Any:
        """Low-level helper: call a credential API endpoint, raise on error, return JSON."""
        if method == "post":
            response = self._post(path, data=data or {}, json=True)
        elif method == "get":
            response = self._get(path)
        elif method == "delete":
            response = self._delete(path)
        else:
            raise ValueError(f"Unsupported method: {method}")
        raise_for_status(response)
        return response.json()

    def _create_test_credentials(
        self, testdef: "ToolTestDescription"
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
        """Create vault credentials for a test and return (created_credentials, credentials_context)."""
        if not testdef.credentials:
            return [], None

        user_id = self._credential_api_call("get", "whoami")["id"]
        created_credentials = []
        credentials_context_list = []

        for cred in testdef.credentials:
            credential_payload = {
                "source_type": "tool",
                "source_id": testdef.tool_id,
                "source_version": testdef.tool_version or "1.0.0",
                "service_credential": {
                    "name": cred["name"],
                    "version": cred.get("version", "1.0"),
                    "group": {
                        "name": f"test_group_{cred['name']}",
                        "variables": cred.get("variables", []),
                        "secrets": cred.get("secrets", []),
                    },
                },
            }
            created_cred = self._credential_api_call("post", f"users/{user_id}/credentials", data=credential_payload)
            all_credentials = self._credential_api_call("get", f"users/{user_id}/credentials")

            # Find user_credentials_id by matching the newly-created group id.
            user_credentials_id = None
            for user_cred in all_credentials:
                if (
                    user_cred["source_type"] == "tool"
                    and user_cred["source_id"] == testdef.tool_id
                    and user_cred.get("source_version") == (testdef.tool_version or "1.0.0")
                ):
                    for group in user_cred["groups"]:
                        if group["id"] == created_cred["id"]:
                            user_credentials_id = user_cred["id"]
                            break
                    if user_credentials_id:
                        break

            if not user_credentials_id:
                raise RuntimeError(
                    f"Failed to find user_credentials_id for created credential group {created_cred['id']}"
                )

            created_credentials.append({"user_credentials_id": user_credentials_id, "user_id": user_id})
            credentials_context_list.append(
                {
                    "user_credentials_id": user_credentials_id,
                    "name": cred["name"],
                    "version": cred.get("version", "1.0"),
                    "selected_group": {"id": created_cred["id"], "name": created_cred["name"]},
                }
            )

        return created_credentials, credentials_context_list

    def run_tool(
        self,
        testdef: "ToolTestDescription",
        history_id: str,
        resource_parameters: dict[str, Any] | None = None,
        use_legacy_api: UseLegacyApiT = DEFAULT_USE_LEGACY_API,
        request_inputs: dict[str, Any] | None = None,
    ) -> "ToolSubmissionResponse":
        """Submit a test's tool request.

        ``request_inputs`` is the request :func:`stage_request_in_history` staged;
        without it the request is staged here.
        """
        # We need to handle the case where we've uploaded a valid compressed file since the upload
        # tool will have uncompressed it on the fly.
        resource_parameters = resource_parameters or {}
        request = testdef.request
        submit_with_legacy_api = _submit_with_legacy_api(testdef, use_legacy_api)
        if submit_with_legacy_api:
            inputs_tree = testdef.inputs.copy()
            for key, values in inputs_tree.items():
                values = [values] if not isinstance(values, list) else values
                new_values = []
                for value in values:
                    if isinstance(value, TestCollectionDef):
                        hdca_id = self._create_collection(history_id, value)
                        new_values = [dict(src="hdca", id=hdca_id)]
                    elif value in self.uploads:
                        new_values.append(self.uploads[value])
                    else:
                        new_values.append(value)
                inputs_tree[key] = new_values

            # HACK: Flatten single-value lists. Required when using expand_grouping
            for key, value in inputs_tree.items():
                if isinstance(value, list) and len(value) == 1:
                    inputs_tree[key] = value[0]
        else:
            if request is None:
                reasons = []
                if testdef.error:
                    reasons.append("test has error flag set")
                if testdef.exception:
                    reasons.append(f"exception: {testdef.exception}")
                if testdef.request_unavailable_reason:
                    reasons.append(testdef.request_unavailable_reason)
                if not reasons:
                    reasons.append("unknown reason - possibly a bug in test parsing")
                error_msg = f"Request not available for tool {testdef.tool_id} test {testdef.test_index}. Reasons: {'; '.join(reasons)}"
                raise AssertionError(error_msg)
            assert testdef.request_schema is not None, "Request schema not set"
            if request_inputs is None:
                request_inputs = stage_request_in_history(self, testdef, history_id)
            request_state = RequestToolState(request_inputs)
            request_state.validate(input_models_from_json(testdef.request_schema["parameters"]))
            inputs_tree = request_state.input_state

        if resource_parameters:
            inputs_tree["__job_resource|__job_resource__select"] = "yes"
            for key, value in resource_parameters.items():
                inputs_tree[f"__job_resource|{key}"] = value

        submit_response = None

        extra_data: dict[str, Any] = {}
        created_credentials, credentials_context = self._create_test_credentials(testdef)
        if credentials_context is not None:
            extra_data["credentials_context"] = dumps(credentials_context)

        for _ in range(DEFAULT_TOOL_TEST_WAIT):
            submit_response = self.__submit_tool(
                history_id,
                tool_id=testdef.tool_id,
                tool_input=inputs_tree,
                tool_version=testdef.tool_version,
                use_legacy_api=submit_with_legacy_api,
                extra_data=extra_data,
            )
            if _are_tool_inputs_not_ready(submit_response):
                print("Tool inputs not ready yet")
                time.sleep(1)
                continue
            else:
                break
        submit_response_object = ensure_tool_run_response_okay(submit_response, "execute tool", inputs_tree)
        tool_request_id = None if submit_with_legacy_api else submit_response_object.get("tool_request_id")

        cleanup: Callable[[], None] | None = None
        if created_credentials:

            def _cleanup_credentials():
                for cred_info in created_credentials:
                    try:
                        self._credential_api_call(
                            "delete", f"users/{cred_info['user_id']}/credentials/{cred_info['user_credentials_id']}"
                        )
                    except Exception as e:
                        print(f"Warning: Failed to delete test credentials: {e}")

            cleanup = _cleanup_credentials

        return ToolSubmissionResponse(
            inputs=inputs_tree,
            tool_request_id=tool_request_id,
            submit_response_object=submit_response_object,
            is_legacy=submit_with_legacy_api,
            cleanup=cleanup,
        )

    def resolve_tool_submission(self, submission: "ToolSubmissionResponse") -> RunToolResponse:
        inputs_tree = submission.inputs
        submit_response_object = submission.submit_response_object
        if not submission.is_legacy:
            tool_request_id = submission.tool_request_id
            assert tool_request_id is not None
            successful = self.wait_on_tool_request(tool_request_id)
            if not successful:
                request = self.get_tool_request(tool_request_id) or {}
                raise RunToolException(
                    f"Tool request failure - state {request.get('state')}, message: {request.get('state_message')}",
                    inputs_tree,
                )
            job_refs = self.jobs_for_tool_request(tool_request_id)
            if len(job_refs) != 1:
                raise Exception(
                    f"Found incorrect number of jobs for tool request - was expecting a single job {job_refs}"
                )
            job_id = job_refs[0]["id"]
            jobs = [self.__get_job(job_id).json()]
            outputs, output_collections = split_declared_job_outputs(self.job_outputs(job_id))
        else:
            outputs = self.__dictify_outputs(submit_response_object)
            output_collections = self.__dictify_output_collections(submit_response_object)
            jobs = submit_response_object["jobs"]
        try:
            return RunToolResponse(
                inputs=inputs_tree,
                outputs=outputs,
                output_collections=output_collections,
                jobs=jobs,
            )
        except KeyError:
            message = (
                f"Error creating a job for these tool inputs - {submit_response_object.get('err_msg', 'unknown error')}"
            )
            raise RunToolException(message, inputs_tree)

    def _create_collection(self, history_id, collection_def):
        create_payload = dict(
            name=collection_def.name,
            element_identifiers=self._element_identifiers(collection_def),
            collection_type=collection_def.collection_type,
            history_id=history_id,
        )
        if collection_def.fields:
            create_payload["fields"] = collection_def.fields
        create_response = self._post("dataset_collections", data=create_payload, json=True)
        create_response.raise_for_status()
        return create_response.json()["id"]

    def _element_identifiers(self, collection_def):
        element_identifiers = []
        for element_dict in collection_def.elements:
            element_identifier = element_dict["element_identifier"]
            element_def = element_dict["element_definition"]
            if isinstance(element_def, TestCollectionDef):
                subelement_identifiers = self._element_identifiers(element_def)
                element = dict(
                    name=element_identifier,
                    src="new_collection",
                    collection_type=element_def.collection_type,
                    element_identifiers=subelement_identifiers,
                )
            else:
                element = self.uploads[element_def["value"]].copy()
                element["name"] = element_identifier
                tags = element_def.get("attributes").get("tags")
                if tags:
                    if isinstance(tags, str):
                        element["tags"] = tags.split(",")
            element_identifiers.append(element)
        return element_identifiers

    def __dictify_output_collections(self, submit_response) -> dict[str, Any]:
        output_collections_dict = {}
        for output_collection in submit_response["output_collections"]:
            output_collections_dict[output_collection["output_name"]] = output_collection
        return output_collections_dict

    def __dictify_outputs(self, datasets_object) -> OutputsDict:
        # Convert outputs list to a dictionary that can be accessed by
        # output_name so can be more flexible about ordering of outputs
        # but also allows fallback to legacy access as list mode.
        outputs_dict = OutputsDict()

        for output in datasets_object["outputs"]:
            outputs_dict[output.get("output_name")] = output
        return outputs_dict

    def output_hid(self, output_data):
        return output_data["id"]

    def delete_history(self, history: str) -> None:
        self._delete(f"histories/{history}")

    def __job_ready(self, job_id: str, history_id: str | None = None):
        if job_id is None:
            raise ValueError("__job_ready passed empty job_id")
        try:
            return self._state_ready(job_id, error_msg="Job in error state.")
        except Exception:
            if VERBOSE_ERRORS and history_id is not None:
                self._summarize_history(history_id)
            raise

    def _summarize_history(self, history_id: str):
        if history_id is None:
            raise ValueError("_summarize_history passed empty history_id")
        print(f"Problem in history with id {history_id} - summary of history's datasets and jobs below.")
        try:
            history_contents = self.__contents(history_id)
        except Exception:
            print("*TEST FRAMEWORK FAILED TO FETCH HISTORY DETAILS*")
            return

        for history_content in history_contents:
            dataset = history_content

            print(ERROR_MESSAGE_DATASET_SEP)
            dataset_id: str | None = dataset.get("id")
            if dataset_id is None:
                print("| *TEST FRAMEWORK ERROR - NO DATASET ID*")
                continue

            print(f"| {dataset['hid']} - {dataset['name']} (HID - NAME) ")
            if history_content["history_content_type"] == "dataset_collection":
                history_contents_json = self._get(
                    f"histories/{history_id}/contents/dataset_collections/{history_content['id']}"
                ).json()
                print(f"| Dataset Collection: {history_contents_json}")
                print("|")
                continue

            try:
                dataset_info = self._dataset_info(history_id, dataset_id)
                print("| Dataset State:")
                print(self.format_for_summary(dataset_info.get("state"), "Dataset state is unknown."))
                print("| Dataset Blurb:")
                print(self.format_for_summary(dataset_info.get("misc_blurb", ""), "Dataset blurb was empty."))
                print("| Dataset Info:")
                print(self.format_for_summary(dataset_info.get("misc_info", ""), "Dataset info is empty."))
                print("| Peek:")
                print(self.format_for_summary(dataset_info.get("peek", ""), "Peek unavailable."))
            except Exception:
                print("| *TEST FRAMEWORK ERROR FETCHING DATASET DETAILS*")
            try:
                provenance_info = self._dataset_provenance(history_id, dataset_id)
                print("| Dataset Job Standard Output:")
                print(self.format_for_summary(provenance_info.get("stdout", ""), "Standard output was empty."))
                print("| Dataset Job Standard Error:")
                print(self.format_for_summary(provenance_info.get("stderr", ""), "Standard error was empty."))
            except Exception:
                print("| *TEST FRAMEWORK ERROR FETCHING JOB DETAILS*")
            print("|")
        try:
            jobs_json = self._get(f"jobs?history_id={history_id}").json()
            for job_json in jobs_json:
                print(ERROR_MESSAGE_DATASET_SEP)
                print(f"| Job {job_json['id']}")
                print("| State: ")
                print(self.format_for_summary(job_json.get("state", ""), "Job state is unknown."))
                print("| Update Time:")
                print(self.format_for_summary(job_json.get("update_time", ""), "Job update time is unknown."))
                print("| Create Time:")
                print(self.format_for_summary(job_json.get("create_time", ""), "Job create time is unknown."))
                print("|")
            print(ERROR_MESSAGE_DATASET_SEP)
        except Exception:
            print(ERROR_MESSAGE_DATASET_SEP)
            print("*TEST FRAMEWORK FAILED TO FETCH HISTORY JOBS*")
            print(ERROR_MESSAGE_DATASET_SEP)

    def format_for_summary(self, blob, empty_message, prefix="|  "):
        contents = "\n".join(f"{prefix}{line.strip()}" for line in io.StringIO(blob).readlines() if line.rstrip("\n\r"))
        return contents or f"{prefix}*{empty_message}*"

    def _dataset_provenance(self, history_id: str, id: str) -> dict[str, Any]:
        provenance = self._get(f"histories/{history_id}/contents/{id}/provenance").json()
        return provenance

    def _dataset_info(self, history_id: str, id: str) -> dict[str, Any]:
        dataset_json = self._get(f"histories/{history_id}/contents/{id}").json()
        return dataset_json

    def raise_for_failed_staged_inputs(self, history_id: str, error: Exception) -> None:
        """Explain failed input uploads without masking an error if diagnostics are unavailable."""
        problems = []
        for name, reference in self.uploads.items():
            try:
                response = self._get(f"histories/{history_id}/contents/{reference['id']}")
                response.raise_for_status()
                dataset = response.json()
                if dataset["state"] == "error":
                    info = dataset.get("misc_info") or "No dataset error details available."
                    problems.append(
                        f"Staged input '{name}': dataset '{dataset['name']}' (id: {reference['id']}) "
                        f"is in the error state:\n{info}"
                    )
            except Exception:
                log.warning("Could not retrieve staging diagnostics for input %s", name, exc_info=True)
        if problems:
            raise InputStagingError("\n".join(problems)) from error

    def jobs_for_tool_request(self, tool_request_id: str) -> list[dict[str, Any]]:
        job_list_response = self._get(f"tool_requests/{tool_request_id}")
        job_list_response.raise_for_status()
        return job_list_response.json()["jobs"]

    def job_outputs(self, job_id: str) -> list[dict[str, Any]]:
        outputs = self._get(f"jobs/{job_id}/outputs")
        outputs.raise_for_status()
        return outputs.json()

    def __contents(self, history_id: str) -> list[dict[str, Any]]:
        history_contents_response = self._get(f"histories/{history_id}/contents")
        history_contents_response.raise_for_status()
        return history_contents_response.json()

    def _state_ready(self, job_id: str, error_msg: str):
        job_response = self.__get_job(job_id)
        job_response.raise_for_status()
        state_str = job_response.json()["state"]
        if state_str == "ok":
            return True
        elif state_str == "error":
            job_json = self.get_job_stdio(job_id)
            raise Exception(
                f"{error_msg}. tool_id: {job_json['tool_id']}, exit_code: {job_json['exit_code']}, stderr: {job_json['stderr']}."
            )
        return None

    def __submit_tool(
        self,
        history_id: str,
        tool_id: str,
        tool_input: dict | None,
        extra_data: dict | None = None,
        files: dict | None = None,
        tool_version: str | None = None,
        use_legacy_api: bool = True,
    ):
        extra_data = extra_data or {}
        if use_legacy_api:
            data = dict(
                history_id=history_id,
                tool_id=tool_id,
                inputs=dumps(tool_input),
                tool_version=tool_version,
                **extra_data,
            )
            return self._post("tools", files=files, data=data)
        else:
            assert files is None
            data = dict(
                history_id=history_id, tool_id=tool_id, inputs=tool_input, tool_version=tool_version, **extra_data
            )
            submit_tool_request_response = self._post("jobs", data=data, json=True)
            return submit_tool_request_response

    def ensure_user_with_email(self, email, password=None):
        admin_key = self.master_api_key
        all_users_response = self._get("users", key=admin_key)
        try:
            all_users_response.raise_for_status()
        except requests.exceptions.HTTPError as e:
            raise Exception(
                f"Failed to verify user with email [{email}] exists - perhaps you're targetting the wrong Galaxy server or using an incorrect admin API key. HTTP error: {e}"
            )
        all_users = all_users_response.json()
        try:
            test_user = [user for user in all_users if user["email"] == email][0]
        except IndexError:
            username = re.sub(r"[^a-z-\d]", "--", email.lower())
            password = password or "testpass"
            # If remote user middleware is enabled - this endpoint consumes
            # ``remote_user_email`` otherwise it requires ``email``, ``password``
            # and ``username``.
            data = dict(
                remote_user_email=email,
                email=email,
                password=password,
                username=username,
            )
            test_user = self._post("users", data, key=admin_key, json=True).json()
        return test_user

    def __test_data_downloader(self, tool_id, tool_version=None, attributes: dict | None = None):
        location = None
        checksum = attributes.get("checksum") if attributes else None

        def test_data_download_from_galaxy(filename, mode="file"):
            return self.test_data_download(tool_id, filename, mode=mode, tool_version=tool_version)

        def test_data_download_from_location(filename: str):
            # try to find the file in the test data directories first
            local_path = self._find_in_test_data_directories(filename)
            if local_path and os.path.exists(local_path):
                with open(local_path, mode="rb") as f:
                    return f.read()
            # if not found, try to download it from the location to the test data directory
            # to be reused in subsequent tests
            if local_path:
                util.download_to_file(location, local_path)
                self._verify_checksum(local_path, checksum)
                with open(local_path, mode="rb") as f:
                    return f.read()
            # otherwise, download it to a temporary file
            with tempfile.NamedTemporaryFile() as file_handle:
                util.download_to_file(location, file_handle.name)
                self._verify_checksum(file_handle.name, checksum)
                return file_handle.file.read()

        if attributes:
            location = self._ensure_valid_location_in(attributes)
            if location:
                return test_data_download_from_location
        return test_data_download_from_galaxy

    def _verify_checksum(self, file_path: str, checksum: str | None = None):
        if checksum is None:
            return
        hash_function, expected_hash_value = parse_checksum_hash(checksum)
        calculated_hash_value = memory_bound_hexdigest(hash_func_name=hash_function, path=file_path)
        if calculated_hash_value != expected_hash_value:
            raise AssertionError(
                f"Failed to verify checksum with [{hash_function}] - expected [{expected_hash_value}] got [{calculated_hash_value}]"
            )

    def __dataset_fetcher(self, history_id):
        def fetcher(hda_id, base_name=None):
            url = f"histories/{history_id}/contents/{hda_id}/display"
            params = {"raw": "true"}
            if base_name:
                params["filename"] = base_name
            response = None
            for _ in range(self.download_attempts):
                response = self._get(url, data=params)
                if response.status_code in (409, 500):
                    print(f"Retrying failed download with status code {response.status_code}")
                    time.sleep(self.download_sleep)
                    continue
                else:
                    break

            assert response is not None, f"Failed to fetch url '{url}'"
            response.raise_for_status()
            return response.content

        return fetcher

    def api_key_header(
        self, key: str | None, admin: bool, anon: bool, headers: dict[str, str | None] | None
    ) -> dict[str, str | None]:
        header = headers or {}
        if not anon:
            if not key:
                key = self.api_key if not admin else self.master_api_key
            header["x-api-key"] = key
        return header

    def _session(self) -> requests.Session:
        """One Session per thread, reused across requests.

        A connection per request turns job-status polling into tens of
        thousands of connects. requests.Session is not thread-safe and
        script.py shares one interactor across its worker pool, so the
        session is per thread rather than per instance or per call.
        """
        session = getattr(self._sessions, "session", None)
        if session is None:
            session = self._sessions.session = self._session_factory()
        return session

    def _post(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        key: str | None = None,
        headers: dict[str, str | None] | None = None,
        admin: bool = False,
        anon: bool = False,
        json: bool = False,
    ) -> Response:
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwd = self._prepare_request_params(data=data, files=files, as_json=json, headers=headers)
        kwd["timeout"] = kwd.pop("timeout", DEFAULT_TIMEOUT)
        return self._session().post(url, **kwd)

    def _options(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        key: str | None = None,
        headers: dict[str, str | None] | None = None,
        admin: bool = False,
        anon: bool = False,
        json: bool = False,
    ) -> Response:
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwd = self._prepare_request_params(data=data, as_json=json, headers=headers)
        kwd["timeout"] = kwd.pop("timeout", DEFAULT_TIMEOUT)
        return self._session().options(url, **kwd)

    def _delete(self, path, data=None, key=None, headers=None, admin=False, anon=False, json=False, params=None):
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwd = self._prepare_request_params(data=data, as_json=json, params=params, headers=headers)
        kwd["timeout"] = kwd.pop("timeout", DEFAULT_TIMEOUT)
        return self._session().delete(url, **kwd)

    def _patch(self, path, data=None, key=None, headers=None, admin=False, anon=False, json=False):
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwd = self._prepare_request_params(data=data, as_json=json, headers=headers)
        kwd["timeout"] = kwd.pop("timeout", DEFAULT_TIMEOUT)
        return self._session().patch(url, **kwd)

    def _put(self, path, data=None, key=None, headers=None, admin=False, anon=False, json=False):
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwd = self._prepare_request_params(data=data, as_json=json, headers=headers)
        kwd["timeout"] = kwd.pop("timeout", DEFAULT_TIMEOUT)
        return self._session().put(url, **kwd)

    def _get(self, path, data=None, key=None, headers=None, admin=False, anon=False, allow_redirects=True):
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwargs: dict[str, Any] = {}
        if self.cookies:
            kwargs["cookies"] = self.cookies
        # no data for GET
        return self._session().get(
            url,
            params=data,
            headers=headers,
            timeout=DEFAULT_TIMEOUT,
            allow_redirects=allow_redirects,
            **kwargs,
        )

    def _head(self, path, data=None, key=None, headers=None, admin=False, anon=False):
        headers = self.api_key_header(key=key, admin=admin, anon=anon, headers=headers)
        url = self.get_api_url(path)
        kwargs: dict[str, Any] = {}
        if self.cookies:
            kwargs["cookies"] = self.cookies
        # no data for HEAD
        return self._session().head(url, params=data, headers=headers, timeout=DEFAULT_TIMEOUT, **kwargs)

    def get_api_url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        elif path.startswith("/api/"):
            path = path[len("/api/") :]
        return urllib.parse.urljoin(f"{self.api_url}/", path)

    def _prepare_request_params(
        self,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        as_json: bool = False,
        params: dict[str, Any] | None = None,
        headers: dict[str, str | None] | None = None,
    ) -> dict[str, Any]:
        """Handle some Galaxy conventions and work around requests issues.

        This is admittedly kind of hacky, so the interface may change frequently - be
        careful on reuse.

        If ``as_json`` is True, use post payload using request's json parameter instead
        of the data parameter (i.e. assume the contents is a json-ified blob instead of
        form parameters with individual parameters json-ified if needed). requests doesn't
        allow files to be specified with the json parameter - so rewrite the parameters
        to handle that if as_json is True with specified files.
        """
        return prepare_request_params(
            data=data, files=files, as_json=as_json, params=params, headers=headers, cookies=self.cookies
        )


def prepare_request_params(
    data: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
    as_json: bool = False,
    params: dict[str, Any] | None = None,
    headers: dict[str, str | None] | None = None,
    cookies: RequestsCookieJar | None = None,
) -> dict[str, Any]:
    params = params or {}
    data = data or {}

    # handle encoded files
    if files is None:
        # if not explicitly passed, check __files... convention used in tool testing
        # and API testing code
        files = data.get("__files")
        if files is not None:
            del data["__files"]

    # files doesn't really work with json, so dump the parameters
    # and do a normal POST with request's data parameter.
    if files and as_json:
        as_json = False
        new_items = {}
        for key, val in data.items():
            if isinstance(val, dict) or isinstance(val, list):
                new_items[key] = dumps(val)
        data.update(new_items)

    kwd: dict[str, Any] = {
        "files": files,
    }
    if headers:
        kwd["headers"] = headers
    if as_json:
        kwd["json"] = data or None
        kwd["params"] = params
    else:
        data.update(params)
        kwd["data"] = data
    if cookies:
        kwd["cookies"] = cookies

    return kwd


def ensure_tool_run_response_okay(submit_response_object, request_desc, inputs=None):
    if submit_response_object.status_code != 200:
        message = None
        dynamic_param_error = False
        try:
            err_response = submit_response_object.json()
            if "param_errors" in err_response:
                param_errors = err_response["param_errors"]
                if "dbkey" in param_errors:
                    dbkey_err_obj = param_errors["dbkey"]
                    dbkey_val = dbkey_err_obj.get("parameter_value")
                    message = f"Invalid dbkey specified [{dbkey_val}]"
                for value in param_errors.values():
                    if isinstance(value, dict) and value.get("is_dynamic"):
                        dynamic_param_error = True
            if message is None:
                message = err_response.get("err_msg") or None
        except Exception:
            # invalid JSON content.
            pass
        if message is None:
            message = f"Request to {request_desc} failed - invalid JSON content returned from Galaxy server [{submit_response_object.text}]"
        raise RunToolException(message, inputs, dynamic_param_error=dynamic_param_error)
    submit_response = submit_response_object.json()
    return submit_response


def _are_tool_inputs_not_ready(submit_response):
    if submit_response.status_code != 400:
        return False
    try:
        submit_json = submit_response.json()
        return submit_json.get("err_code") == 400015
    except Exception:
        return False


class RunToolException(Exception):
    def __init__(self, message, inputs=None, dynamic_param_error=False):
        super().__init__(message)
        self.inputs = inputs
        self.dynamic_param_error = dynamic_param_error


class InputStagingError(Exception):
    """A tool test failed with one or more errored input uploads."""


# Galaxy specific methods - rest of this can be used with arbitrary files and such.
def verify_hid(
    filename: str | None,
    hda_id: str,
    attributes: dict[str, Any],
    test_data_downloader,
    dataset_fetcher=None,
    keep_outputs_dir: str | None = None,
    profile: str | None = None,
    get_delimiter: Callable[[], Any] | None = None,
):
    assert dataset_fetcher is not None

    def verify_extra_files(extra_files):
        _verify_extra_files_content(
            extra_files,
            hda_id,
            dataset_fetcher=dataset_fetcher,
            test_data_downloader=test_data_downloader,
            keep_outputs_dir=keep_outputs_dir,
        )

    data = dataset_fetcher(hda_id)
    item_label = ""
    verify(
        item_label,
        data,
        attributes=attributes,
        filename=filename,
        get_filecontent=test_data_downloader,
        keep_outputs_dir=keep_outputs_dir,
        verify_extra_files=verify_extra_files,
        profile=profile,
        get_delimiter=get_delimiter,
    )


def verify_collection_population(collection, collection_name):
    # A failed dynamic collection can be empty even though its job succeeded.
    # Only the top-level collection carries populated_state; nested collection
    # objects carry the recursive populated flag instead.
    populated_state = collection.get("populated_state")
    if populated_state is not None and populated_state != "ok":
        message = f"Output collection '{collection_name}': populated state is '{populated_state}', expected 'ok'."
        if populated_state_message := collection.get("populated_state_message"):
            message += f" {populated_state_message}"
        raise AssertionError(message)
    for element in collection["elements"]:
        if element["element_type"] == "dataset_collection":
            verify_collection_population(element["object"], f"{collection_name}/{element['element_identifier']}")
    # Checked after the children so the deepest unpopulated collection is reported.
    if collection.get("populated") is False:
        raise AssertionError(f"Output collection '{collection_name}': collection is not populated.")


def verify_collection(output_collection_def, data_collection, verify_dataset):
    name = output_collection_def.name

    if "elements" not in data_collection:
        message = (
            f"Output collection '{name}': expected a collection, but the output was a single dataset — "
            "use 'asserts' instead of 'element_tests'."
        )
        raise AssertionError(message)

    verify_collection_population(data_collection, name)

    if expected_collection_type := output_collection_def.collection_type:
        collection_type = data_collection["collection_type"]
        if expected_collection_type != collection_type:
            message = f"Output collection '{name}': expected to be of type [{expected_collection_type}], was of type [{collection_type}]."
            raise AssertionError(message)

    actual_element_count = len(data_collection["elements"])
    if output_collection_def.count is not None and output_collection_def.count != actual_element_count:
        message = f"Output collection '{name}': expected to have {output_collection_def.count} elements, but it had {actual_element_count}."
        raise AssertionError(message)
    if output_collection_def.min is not None and output_collection_def.min > actual_element_count:
        message = f"Output collection '{name}': expected to have at least {output_collection_def.min} elements, but it had {actual_element_count}."
        raise AssertionError(message)
    if output_collection_def.max is not None and output_collection_def.max < actual_element_count:
        message = f"Output collection '{name}': expected to have at most {output_collection_def.max} elements, but it had {actual_element_count}."
        raise AssertionError(message)
    expected_name = output_collection_def.metadata.get("name")
    if expected_name is not None and expected_name != data_collection.get("name"):
        message = f"Output collection '{name}': expected to have name [{expected_name}], but it had name [{data_collection.get('name')}]."
        raise AssertionError(message)

    def get_element(elements, id):
        for element in elements:
            if element["element_identifier"] == id:
                return element
        return False

    def verify_elements(element_objects, element_tests):
        expected_sort_order = {}
        eo_ids = [_["element_identifier"] for _ in element_objects]
        for element_identifier, element_test in element_tests.items():
            if isinstance(element_test, dict):
                element_outfile, element_attrib = None, element_test
            else:
                element_outfile, element_attrib = element_test
            if "expected_sort_order" in element_attrib:
                expected_sort_order[element_attrib["expected_sort_order"]] = element_identifier

            element = get_element(element_objects, element_identifier)
            if not element:
                message = f"Output collection '{name}': failed to find identifier '{element_identifier}' in the tool generated elements {eo_ids}"
                raise AssertionError(message)

            element_type = element["element_type"]
            if element_type != "dataset_collection":
                element_count = 1
                verify_dataset(element, element_attrib, element_outfile)
            else:
                elements = element["object"]["elements"]
                element_count = len(elements)
                verify_elements(elements, resolve_element_tests(element_attrib))
            expected_count = element_attrib.get("count")
            if expected_count is not None and expected_count != element_count:
                raise AssertionError(
                    f"Element '{element_identifier}': expected to have {expected_count} elements, but it had {element_count}"
                )
            max = element_attrib.get("max")
            if max is not None and max < element_count:
                raise AssertionError(
                    f"Element '{element_identifier}': expected to have at most {max} elements, but it had {element_count}"
                )
            min = element_attrib.get("min")
            if min is not None and min > element_count:
                raise AssertionError(
                    f"Element '{element_identifier}': expected to have at least {min} elements, but it had {element_count}"
                )

        if len(expected_sort_order) > 0:
            generated_sort_order = [_["element_identifier"] for _ in element_objects]
            i = 0
            for element_index in sorted(expected_sort_order.keys()):
                identifier = expected_sort_order[element_index]
                try:
                    i = generated_sort_order[i:].index(identifier) + 1
                except ValueError:
                    message = f"Output collection '{name}': identifier '{identifier}' found out of order, expected order of {expected_sort_order} for the tool generated collection elements {eo_ids}"
                    raise AssertionError(message)

    if output_collection_def.element_tests:
        verify_elements(data_collection["elements"], output_collection_def.element_tests)


def _verify_composite_datatype_file_content(
    file_name,
    hda_id,
    base_name=None,
    attributes=None,
    dataset_fetcher=None,
    test_data_downloader=None,
    keep_outputs_dir: str | None = None,
    mode="file",
):
    assert dataset_fetcher is not None

    data = dataset_fetcher(hda_id, base_name)
    item_label = f"History item {hda_id}"
    try:
        verify(
            item_label,
            data,
            attributes=attributes,
            filename=file_name,
            get_filecontent=test_data_downloader,
            keep_outputs_dir=keep_outputs_dir,
            mode=mode,
        )
    except AssertionError as err:
        errmsg = f"Composite file ({base_name}) of {item_label} different than expected, difference:\n"
        errmsg += util.unicodify(err)
        raise AssertionError(errmsg)


def _verify_extra_files_content(
    extra_files: list[dict[str, Any]], hda_id: str, dataset_fetcher, test_data_downloader, keep_outputs_dir
):
    files_list = []
    cleanup_directories = []
    for extra_file_dict in extra_files:
        extra_file_type = extra_file_dict["type"]
        extra_file_name = extra_file_dict["name"]
        extra_file_attributes = extra_file_dict["attributes"]
        extra_file_value = extra_file_dict["value"]

        if extra_file_type == "file":
            files_list.append((extra_file_name, extra_file_value, extra_file_attributes, extra_file_type))
        elif extra_file_type == "directory":
            extracted_path = test_data_downloader(extra_file_value, mode="directory")
            cleanup_directories.append(extracted_path)
            for root, _directories, files in util.path.safe_walk(extracted_path):
                for filename in files:
                    filename = os.path.join(root, filename)
                    filename = os.path.relpath(filename, extracted_path)
                    files_list.append(
                        (filename, os.path.join(extracted_path, filename), extra_file_attributes, extra_file_type)
                    )
        else:
            raise ValueError(f"unknown extra_files type: {extra_file_type}")
    try:
        for filename, filepath, attributes, extra_file_type in files_list:
            _verify_composite_datatype_file_content(
                filepath,
                hda_id,
                base_name=filename,
                attributes=attributes,
                dataset_fetcher=dataset_fetcher,
                test_data_downloader=test_data_downloader,
                keep_outputs_dir=keep_outputs_dir,
                mode=extra_file_type,
            )
    finally:
        for path in cleanup_directories:
            shutil.rmtree(path)


class TestConfig(Protocol):
    def get_test_config(self, job_data: dict[str, Any]) -> dict[str, Any] | None: ...


class NullClientTestConfig(TestConfig):
    def get_test_config(self, job_data):
        return None


class DictClientTestConfig(TestConfig):
    def __init__(self, tools):
        self._tools = tools or {}

    def get_test_config(self, job_data):
        # TODO: allow short ids, allow versions below outer id instead of key concatenation.
        tool_id = job_data.get("tool_id")
        tool_version = job_data.get("tool_version")
        tool_test_config = None
        tool_version_test_config = None
        is_default = False
        if tool_id in self._tools:
            tool_test_config = self._tools[tool_id]
        if tool_test_config is None:
            tool_id = f"{tool_id}/{tool_version}"
            if tool_id in self._tools:
                tool_version_test_config = self._tools[tool_id]
        else:
            if tool_version in tool_test_config:
                tool_version_test_config = tool_test_config[tool_version]
            elif "default" in tool_test_config:
                tool_version_test_config = tool_test_config["default"]
                is_default = True

        if tool_version_test_config:
            test_index = job_data.get("test_index")
            if test_index in tool_version_test_config:
                return tool_version_test_config[test_index]
            elif str(test_index) in tool_version_test_config:
                return tool_version_test_config[str(test_index)]
            if "default" in tool_version_test_config:
                return tool_version_test_config["default"]
            elif is_default:
                return tool_version_test_config
        return None


def verify_tool(
    tool_id: str,
    galaxy_interactor: "GalaxyInteractorApi",
    resource_parameters: dict[str, Any] | None = None,
    register_job_data: JobDataCallbackT | None = None,
    test_index: int = 0,
    tool_version: str | None = None,
    use_legacy_api: UseLegacyApiT = DEFAULT_USE_LEGACY_API,
    quiet: bool = False,
    test_history: str | None = None,
    no_history_cleanup: bool = False,
    publish_history: bool = False,
    force_path_paste: bool = False,
    maxseconds: int = DEFAULT_TOOL_TEST_WAIT,
    client_test_config: TestConfig | None = None,
    skip_with_reference_data: bool = False,
    skip_on_dynamic_param_errors: bool = False,
    _tool_test_dicts: list[ToolTestDescriptionDict] | None = None,  # extension point only for tests
    test_data_resolver: TestDataResolver | None = None,
):
    if resource_parameters is None:
        resource_parameters = {}
    if client_test_config is None:
        client_test_config = NullClientTestConfig()
    tool_test_dicts = _tool_test_dicts or galaxy_interactor.get_tool_tests(tool_id, tool_version=tool_version)
    tool_test_dict: ToolTestDescriptionDict = tool_test_dicts[test_index]
    if tool_version is None and "tool_version" in tool_test_dict:
        tool_version = tool_test_dict.get("tool_version")

    job_data: JobDataT = {
        "tool_id": tool_id,
        "tool_version": tool_version,
        "test_index": test_index,
    }
    skip_message = None
    if (client_config := client_test_config.get_test_config(job_data)) is not None:
        job_data.update(client_config)
        skip_message = job_data.get("skip")

    if not skip_message and skip_with_reference_data:
        required_data_tables = tool_test_dict.get("required_data_tables")
        required_loc_files = tool_test_dict.get("required_loc_files")
        # TODO: actually hit the API and see if these tables are available.
        if required_data_tables:
            skip_message = f"Skipping test because of required data tables ({required_data_tables})"
        if required_loc_files:
            skip_message = f"Skipping test because of required loc files ({required_loc_files})"

    if skip_message and register_job_data:
        job_data["status"] = "skip"
        register_job_data(job_data)
        return

    tool_test_dict.setdefault("maxseconds", maxseconds)
    testdef = ToolTestDescription(tool_test_dict)
    _handle_def_errors(testdef)

    created_history = False
    if test_history is None:
        created_history = True
        history_name = f"Tool Test History for {tool_id}/{tool_version}-{test_index}"
        test_history = galaxy_interactor.new_history(history_name=history_name, publish_history=publish_history)

    # Upload data to test_history, run the tool and check the outputs - record
    # API input, job info, tool run exception, as well as exceptions related to
    # job output checking and register they with the test plugin so it can
    # record structured information.
    tool_inputs = None
    job_stdio = None
    job_output_exceptions = None
    tool_execution_exception: Exception | None = None
    input_staging_exc_info = None
    expected_failure_occurred = False
    credential_cleanup: Callable[[], None] | None = None
    begin_time = time.time()
    try:
        request_inputs = None
        try:
            if _submit_with_legacy_api(testdef, use_legacy_api) or testdef.request is None:
                stage_data_in_history(
                    galaxy_interactor,
                    tool_id,
                    testdef.test_data(),
                    history=test_history,
                    force_path_paste=force_path_paste,
                    maxseconds=maxseconds,
                    tool_version=tool_version,
                    test_data_resolver=test_data_resolver,
                )
            else:
                request_inputs = stage_request_in_history(
                    galaxy_interactor,
                    testdef,
                    history=test_history,
                    force_path_paste=force_path_paste,
                    maxseconds=maxseconds,
                    test_data_resolver=test_data_resolver,
                )
        except Exception:
            input_staging_exc_info = sys.exc_info()
            raise
        try:
            submission = galaxy_interactor.run_tool(
                testdef,
                test_history,
                resource_parameters=resource_parameters,
                use_legacy_api=use_legacy_api,
                request_inputs=request_inputs,
            )
            tool_inputs = submission.inputs
            credential_cleanup = submission.cleanup
            tool_response = galaxy_interactor.resolve_tool_submission(submission)
            data_list, jobs = tool_response.outputs, tool_response.jobs
            data_collection_list = tool_response.output_collections
        except Exception as e:
            tool_inputs = getattr(e, "inputs", tool_inputs)
            tool_execution_exception = e
            galaxy_interactor.raise_for_failed_staged_inputs(test_history, e)
            if isinstance(e, (RunToolException, RequestParameterInvalidException)) and testdef.expect_failure:
                expected_failure_occurred = True
            else:
                raise

        if not expected_failure_occurred:
            try:
                job_stdio = _verify_outputs(
                    testdef, test_history, jobs, data_list, data_collection_list, galaxy_interactor, quiet=quiet
                )
            except JobOutputsError as e:
                job_stdio = e.job_stdio
                job_output_exceptions = e.output_exceptions
                raise e
            except Exception as e:
                job_output_exceptions = [e]
                raise e
    except InputStagingError:
        input_staging_exc_info = sys.exc_info()
        raise
    finally:
        if credential_cleanup:
            credential_cleanup()
        if register_job_data is not None:
            end_time = time.time()
            job_data["time_seconds"] = end_time - begin_time
            if tool_inputs is not None:
                job_data["inputs"] = tool_inputs
            if job_stdio is not None:
                job_data["job"] = job_stdio
            status = "success"
            if job_output_exceptions:
                job_data["output_problems"] = [util.unicodify(_) for _ in job_output_exceptions]
                status = "failure"
            if tool_execution_exception:
                job_data["execution_problem"] = util.unicodify(tool_execution_exception)
                dynamic_param_error = getattr(tool_execution_exception, "dynamic_param_error", False)
                job_data["dynamic_param_error"] = dynamic_param_error
                if not expected_failure_occurred:
                    if skip_on_dynamic_param_errors and dynamic_param_error:
                        status = "skip"
                    else:
                        status = "error"
            if input_staging_exc_info:
                job_data["execution_problem"] = (
                    f"Input staging problem: {''.join(traceback.format_exception(*input_staging_exc_info))}"
                )
                status = "error"
            job_data["status"] = status
            register_job_data(job_data)

    if created_history and not no_history_cleanup:
        galaxy_interactor.delete_history(test_history)


def _handle_def_errors(testdef):
    # If the test generation had an error, raise
    if testdef.error:
        if testdef.exception:
            if isinstance(testdef.exception, Exception):
                raise testdef.exception
            else:
                raise Exception(testdef.exception)
        else:
            raise Exception("Test parse failure")


def _verify_outputs(testdef, history, jobs, data_list, data_collection_list, galaxy_interactor, quiet=False):
    assert len(jobs) == 1, "Test framework logic error, somehow tool test resulted in more than one job."
    job = jobs[0]
    found_exceptions: list[Exception] = []

    def register_exception(e: Exception):
        if not found_exceptions and not quiet:
            # Only print this stuff out once.
            for stream in ["stdout", "stderr"]:
                if stream in job_stdio:
                    print(_format_stream(job_stdio[stream], stream=stream, format=True), file=sys.stderr)
        found_exceptions.append(e)

    if testdef.expect_failure:
        if testdef.outputs:
            raise Exception("Cannot specify outputs in a test expecting failure.")

    maxseconds = testdef.maxseconds
    # Wait for the job to complete and register expections if the final
    # status was not what test was expecting.
    job_failed = False
    try:
        galaxy_interactor.wait_for_job(job["id"], history, maxseconds)
    except Exception as e:
        job_failed = True
        galaxy_interactor.raise_for_failed_staged_inputs(history, e)
        if not testdef.expect_failure:
            found_exceptions.append(e)

    job_stdio = galaxy_interactor.get_job_stdio(job["id"])

    if testdef.num_outputs is not None:
        expected = testdef.num_outputs
        actual = len(data_list) + len(data_collection_list)
        if expected != actual:
            message = f"Incorrect number of outputs - expected {expected}, found {actual} (dataset(s): {','.join(data_list.keys())} collection(s): {' '.join(data_collection_list.keys())})"
            error = AssertionError(message)
            register_exception(error)

    if not job_failed and testdef.expect_failure:
        error = AssertionError("Expected job to fail but Galaxy indicated the job successfully completed.")
        register_exception(error)

    if (expect_exit_code := testdef.expect_exit_code) is not None:
        exit_code = job_stdio["exit_code"]
        if str(expect_exit_code) != str(exit_code):
            error = AssertionError(f"Expected job to complete with exit code {expect_exit_code}, found {exit_code}")
            register_exception(error)

    for output_index, output_dict in enumerate(testdef.outputs):
        # Get the correct hid
        name = output_dict["name"]
        outfile = output_dict["value"]
        attributes = output_dict["attributes"]
        output_testdef = Bunch(name=name, outfile=outfile, attributes=attributes)
        output_data = None
        try:
            output_data = data_list[name]
        except (TypeError, KeyError):
            # Legacy - fall back on ordered data list access if data_list is
            # just a list (e.g. if output changes its name).
            try:
                if hasattr(data_list, "values"):
                    output_data = list(data_list.values())[output_index]
                else:
                    output_data = data_list[len(data_list) - len(testdef.outputs) + output_index]
            except IndexError:
                error = AssertionError(
                    f"Tool did not produce an output with name '{name}' (or at index {output_index})"
                )
                register_exception(error)
        if output_data:
            try:
                galaxy_interactor.verify_output(
                    history,
                    jobs,
                    output_data,
                    output_testdef=output_testdef,
                    tool_id=job["tool_id"],
                    maxseconds=maxseconds,
                    tool_version=testdef.tool_version,
                    profile=testdef.profile,
                )
            except Exception as e:
                register_exception(e)

    try:
        verify_job_metadata(
            job_stdio,
            stdout_assertions=testdef.stdout,
            stderr_assertions=testdef.stderr,
            command_assertions=testdef.command_line,
            command_version_assertions=testdef.command_version,
        )
    except AssertionError as err:
        register_exception(err)

    for output_collection_def in testdef.output_collections:
        try:
            name = output_collection_def.name
            # TODO: data_collection_list is clearly a bad name for dictionary.
            if name not in data_collection_list:
                message = (
                    f"Failed to find output [{name}], tool outputs include [{','.join(data_collection_list.keys())}]"
                )
                raise AssertionError(message)

            # Data collection returned from submission, elements may have been populated after
            # the job completed so re-hit the API for more information.
            data_collection_id = data_collection_list[name]["id"]
            galaxy_interactor.verify_output_collection(
                output_collection_def,
                data_collection_id,
                history,
                job["tool_id"],
                profile=testdef.profile,
            )
        except Exception as e:
            register_exception(e)

    if found_exceptions and not testdef.expect_test_failure:
        raise JobOutputsError(found_exceptions, job_stdio)
    elif not found_exceptions and testdef.expect_test_failure:
        register_exception(AssertionError("Expected job to miss at least one test assumption but all were met."))
        raise JobOutputsError(found_exceptions, job_stdio)
    else:
        return job_stdio


def _format_stream(output, stream, format):
    output = output or ""
    if format:
        msg = f"---------------------- >> begin tool {stream} << -----------------------\n"
        msg += f"{output}\n"
        msg += f"----------------------- >> end tool {stream} << ------------------------\n"
    else:
        msg = output
    return msg


class JobOutputsError(AssertionError):
    def __init__(self, output_exceptions, job_stdio):
        big_message = "\n".join(map(util.unicodify, output_exceptions))
        super().__init__(big_message)
        self.job_stdio = job_stdio
        self.output_exceptions = output_exceptions


DEFAULT_NUM_OUTPUTS: int | None = None
DEFAULT_OUTPUT_COLLECTIONS: list[TestSourceTestOutputColllection] = []
DEFAULT_REQUIRED_FILES: RequiredFilesT = []
DEFAULT_REQUIRED_DATA_TABLES: RequiredDataTablesT = []
DEFAULT_REQUIRED_LOC_FILES: RequiredLocFileT = []
DEFAULT_COMMAND_LINE: AssertionList | None = []
DEFAULT_COMMAND_VERSION: AssertionList | None = []
DEFAULT_STDOUT: AssertionList | None = []
DEFAULT_STDERR: AssertionList | None = []
DEFAULT_OUTPUTS: ToolSourceTestOutputs = []
DEFAULT_EXPECT_EXIT_CODE: int | None = None
DEFAULT_EXPECT_FAILURE: bool = False
DEFAULT_EXPECT_TEST_FAILURE: bool = False
DEFAULT_EXCEPTION: str | None = None


def adapt_tool_source_dict(processed_dict: ToolTestDict) -> ToolTestDescriptionDict:
    """Convert the dictionaries parsed from tool sources (ToolTestDict) to a ToolTestDescriptionDict.

    ToolTestDescription is used inside and outside of Galaxy, so convert the dictionaries to the format
    produced by ToolTestDescription.to_dict() and then construct a ToolTestDescription from that.
    """
    test_index: int = _get_test_index(processed_dict)
    name = _get_test_name(processed_dict, test_index)
    error_in_test_definition = processed_dict["error"]

    exception: str | None = DEFAULT_EXCEPTION
    output_collections: list[TestSourceTestOutputColllection] = []
    num_outputs: int | None = DEFAULT_NUM_OUTPUTS
    required_files: RequiredFilesT = DEFAULT_REQUIRED_FILES
    required_data_tables: RequiredDataTablesT = DEFAULT_REQUIRED_DATA_TABLES
    required_loc_files: RequiredLocFileT = DEFAULT_REQUIRED_LOC_FILES
    command_line: AssertionList | None = DEFAULT_COMMAND_LINE
    command_version: AssertionList | None = DEFAULT_COMMAND_VERSION
    stdout: AssertionList | None = DEFAULT_STDERR
    stderr: AssertionList | None = DEFAULT_STDERR
    outputs: ToolSourceTestOutputs = DEFAULT_OUTPUTS
    expect_exit_code: int | None = DEFAULT_EXPECT_EXIT_CODE
    expect_failure: bool = DEFAULT_EXPECT_FAILURE
    expect_test_failure: bool = DEFAULT_EXPECT_TEST_FAILURE
    inputs: ExpandedToolInputsJsonified = {}
    maxseconds: int | None = None
    request: dict[str, Any] | None = None
    request_schema: dict[str, Any] | None = None
    request_unavailable_reason: str | None = None
    credentials: list[DirectCredential] | None = None

    if not error_in_test_definition:
        processed_test_dict = cast(ValidToolTestDict, processed_dict)
        maxseconds = processed_test_dict.get("maxseconds")
        output_collections = processed_test_dict.get("output_collections", [])
        if "num_outputs" in processed_test_dict and processed_test_dict["num_outputs"]:
            num_outputs = int(processed_test_dict["num_outputs"])

        required_files = processed_test_dict.get("required_files", DEFAULT_REQUIRED_FILES)
        required_data_tables = processed_test_dict.get("required_data_tables", DEFAULT_REQUIRED_DATA_TABLES)
        required_loc_files = processed_test_dict.get("required_loc_files", DEFAULT_REQUIRED_LOC_FILES)
        command_line = processed_test_dict.get("command_line", DEFAULT_COMMAND_LINE)
        command_version = processed_test_dict.get("command_version", DEFAULT_COMMAND_VERSION)
        stdout = processed_test_dict.get("stdout", DEFAULT_STDOUT)
        stderr = processed_test_dict.get("stderr", DEFAULT_STDERR)
        outputs = processed_test_dict.get("outputs", DEFAULT_OUTPUTS)
        raw_expect_exit_code: str | int | None = processed_test_dict.get("expect_exit_code", DEFAULT_EXPECT_EXIT_CODE)
        if raw_expect_exit_code is not None:
            expect_exit_code = int(raw_expect_exit_code)

        expect_failure = processed_test_dict.get("expect_failure", DEFAULT_EXPECT_FAILURE)
        expect_test_failure = processed_test_dict.get("expect_test_failure", DEFAULT_EXPECT_TEST_FAILURE)
        inputs = processed_test_dict.get("inputs", {})
        request = processed_test_dict.get("request", None)
        request_schema = processed_test_dict.get("request_schema", None)
        request_unavailable_reason = processed_test_dict.get("request_unavailable_reason", None)
        credentials = processed_test_dict.get("credentials", None)
    else:
        invalid_test_dict = cast(InvalidToolTestDict, processed_dict)
        maxseconds = DEFAULT_TOOL_TEST_WAIT
        exception = invalid_test_dict.get("exception", DEFAULT_EXCEPTION)
        request_unavailable_reason = invalid_test_dict.get("request_unavailable_reason", None)
    value_state_representation = processed_dict.get("value_state_representation", "test_case_xml")

    return ToolTestDescriptionDict(
        test_index=test_index,
        name=name,
        error=error_in_test_definition,
        maxseconds=maxseconds,
        tool_id=processed_dict["tool_id"],
        tool_version=processed_dict.get("tool_version"),
        profile=processed_dict.get("profile"),
        exception=exception,
        num_outputs=num_outputs,
        required_files=required_files,
        required_data_tables=required_data_tables,
        required_loc_files=required_loc_files,
        command_line=command_line,
        command_version=command_version,
        stdout=stdout,
        stderr=stderr,
        outputs=outputs,
        output_collections=output_collections,
        expect_exit_code=expect_exit_code,
        expect_failure=expect_failure,
        expect_test_failure=expect_test_failure,
        inputs=inputs,
        request=request,
        request_schema=request_schema,
        request_unavailable_reason=request_unavailable_reason,
        value_state_representation=value_state_representation,
        credentials=credentials,
    )


def _get_test_index(test_dict: ToolTestDict | ToolTestDescriptionDict) -> int:
    assert "test_index" in test_dict, "Invalid processed test description, must have a 'test_index' for naming, etc.."
    return test_dict["test_index"]


def _get_test_name(test_dict: ToolTestDict | ToolTestDescriptionDict, test_index: int) -> str:
    name = cast(str, test_dict.get("name", f"Test-{test_index + 1}"))
    return name


def expanded_inputs_from_json(expanded_inputs_json: ExpandedToolInputsJsonified) -> ExpandedToolInputs:
    loaded_inputs: ExpandedToolInputs = {}
    for key, value in expanded_inputs_json.items():
        if isinstance(value, dict) and value.get("model_class"):
            loaded_inputs[key] = TestCollectionDef.from_dict(cast(XmlTestCollectionDefDict, value))
        elif isinstance(value, dict) and value.get("class") == "Collection":
            loaded_inputs[key] = TestCollectionDef.from_dict(cast(JsonTestCollectionDefDict, value))
        else:
            loaded_inputs[key] = value
    return loaded_inputs


def expanded_inputs_to_json(expanded_inputs: ExpandedToolInputs) -> ExpandedToolInputsJsonified:
    inputs_dict: ExpandedToolInputsJsonified = {}
    for key, value in expanded_inputs.items():
        if hasattr(value, "to_dict"):
            inputs_dict[key] = value.to_dict()
        else:
            inputs_dict[key] = value
    return inputs_dict


class ToolTestDescription:
    """
    Encapsulates information about a tool test, and allows creation of a
    dynamic TestCase class (the unittest framework is very class oriented,
    doing dynamic tests in this way allows better integration)
    """

    name: str
    tool_id: str
    tool_version: str | None
    profile: str | None
    test_index: int
    num_outputs: int | None
    stdout: AssertionList | None
    stderr: AssertionList | None
    command_line: AssertionList | None
    command_version: AssertionList | None
    required_files: RequiredFilesT
    required_data_tables: RequiredDataTablesT
    required_loc_files: RequiredLocFileT
    expect_exit_code: int | None
    expect_failure: bool
    expect_test_failure: bool
    exception: str | None
    request_unavailable_reason: str | None
    inputs: ExpandedToolInputs
    request: dict[str, Any] | None
    request_schema: dict[str, Any] | None
    outputs: ToolSourceTestOutputs
    output_collections: list[TestCollectionOutputDef]
    maxseconds: int | None
    value_state_representation: ValueStateRepresentationT
    credentials: list[DirectCredential] | None

    @staticmethod
    def from_tool_source_dict(processed_test_dict: ToolTestDict) -> "ToolTestDescription":
        return ToolTestDescription(adapt_tool_source_dict(processed_test_dict))

    def __init__(self, json_dict: ToolTestDescriptionDict):
        self.test_index = _get_test_index(json_dict)
        self.name = _get_test_name(json_dict, self.test_index)
        self.error = json_dict["error"]
        self.exception = json_dict.get("exception", DEFAULT_EXCEPTION)
        self.request_unavailable_reason = json_dict.get("request_unavailable_reason", None)
        output_collections = json_dict.get("output_collections", DEFAULT_OUTPUT_COLLECTIONS)
        self.output_collections = [TestCollectionOutputDef.from_dict(d) for d in output_collections]
        self.num_outputs = json_dict.get("num_outputs", DEFAULT_NUM_OUTPUTS)
        self.required_files = json_dict.get("required_files", DEFAULT_REQUIRED_FILES)
        self.required_data_tables = json_dict.get("required_data_tables", DEFAULT_REQUIRED_DATA_TABLES)
        self.required_loc_files = json_dict.get("required_loc_files", DEFAULT_REQUIRED_LOC_FILES)
        self.command_line = json_dict.get("command_line", DEFAULT_COMMAND_LINE)
        self.command_version = json_dict.get("command_version", DEFAULT_COMMAND_VERSION)
        self.stdout = json_dict.get("stdout", DEFAULT_STDOUT)
        self.stderr = json_dict.get("stderr", DEFAULT_STDERR)
        self.outputs = json_dict.get("outputs", DEFAULT_OUTPUTS)
        self.expect_exit_code = json_dict.get("expect_exit_code", DEFAULT_EXPECT_EXIT_CODE)
        self.expect_failure = json_dict.get("expect_failure", DEFAULT_EXPECT_FAILURE)
        self.expect_test_failure = json_dict.get("expect_test_failure", DEFAULT_EXPECT_TEST_FAILURE)
        self.inputs = expanded_inputs_from_json(json_dict.get("inputs", {}))
        self.request = json_dict.get("request", None)
        self.request_schema = json_dict.get("request_schema", None)
        self.tool_id = json_dict["tool_id"]
        self.tool_version = json_dict.get("tool_version")
        self.profile = json_dict.get("profile")
        self.maxseconds = json_dict.get("maxseconds")
        self.value_state_representation = json_dict.get("value_state_representation", "test_case_xml")
        self.credentials = json_dict.get("credentials")

    def test_data(self):
        """
        Iterator over metadata representing the required files for upload.
        """
        return test_data_iter(self.required_files)

    def to_dict(self) -> ToolTestDescriptionDict:
        inputs = expanded_inputs_to_json(self.inputs)
        test_description_def: ToolTestDescriptionDict = {
            "inputs": inputs,
            "outputs": self.outputs,
            "output_collections": [_.to_dict() for _ in self.output_collections],
            "num_outputs": self.num_outputs,
            "command_line": self.command_line,
            "command_version": self.command_version,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "expect_exit_code": self.expect_exit_code,
            "expect_failure": self.expect_failure,
            "expect_test_failure": self.expect_test_failure,
            "name": self.name,
            "test_index": self.test_index,
            "tool_id": self.tool_id,
            "tool_version": self.tool_version,
            "profile": self.profile,
            "required_files": self.required_files,
            "required_data_tables": self.required_data_tables,
            "required_loc_files": self.required_loc_files,
            "request": self.request,
            "request_schema": self.request_schema,
            "request_unavailable_reason": self.request_unavailable_reason,
            "error": self.error,
            "exception": self.exception,
            "value_state_representation": self.value_state_representation,
        }
        if self.maxseconds is not None:
            test_description_def["maxseconds"] = self.maxseconds
        if self.credentials is not None:
            test_description_def["credentials"] = self.credentials
        return ToolTestDescriptionDict(**test_description_def)


def test_data_iter(required_files):
    for fname, extra in required_files:
        default_ftype = DEFAULT_FTYPE if extra.get("class", "File").lower() != "directory" else "directory"
        data_dict = {
            "fname": fname,
            "class": extra.get("class", "File"),
            "metadata": extra.get("metadata", {}),
            "composite_data": extra.get("composite_data", []),
            "ftype": extra.get("ftype", default_ftype),
            "dbkey": extra.get("dbkey", DEFAULT_DBKEY),
            "location": extra.get("location", None),
            "tags": extra.get("tags", []),
        }
        edit_attributes = extra.get("edit_attributes", [])

        # currently only renaming is supported
        for edit_att in edit_attributes:
            if edit_att.get("type", None) == "name":
                new_name = edit_att.get("value", None)
                assert new_name, "You must supply the new dataset name as the value tag of the edit_attributes tag"
                data_dict["name"] = new_name
            else:
                raise Exception(f"edit_attributes type ({edit_att.get('type', None)}) is unimplemented")

        yield data_dict


def compare_expected_metadata_to_api_response(metadata: dict, dataset: dict) -> None:
    for key, value in metadata.items():
        try:
            dataset_value = dataset.get(key, None)

            def compare(val, expected):
                if str(val) != str(expected):
                    raise Exception(
                        f"Dataset metadata verification for [{key}] failed, expected [{value}] but found [{dataset_value}]. Dataset API value was [{dataset}]."  # noqa: B023
                    )

            if isinstance(dataset_value, list):
                value = str(value).split(",")
                if len(value) != len(dataset_value):
                    raise Exception(
                        f"Dataset metadata verification for [{key}] failed, expected [{value}] but found [{dataset_value}], lists differ in length. Dataset API value was [{dataset}]."
                    )
                for val, expected in zip(dataset_value, value):
                    compare(val, expected)
            else:
                compare(dataset_value, value)
        except KeyError:
            raise Exception(f"Failed to verify dataset metadata, metadata key [{key}] was not found.")


def get_metadata_to_test(test_properties: dict) -> dict:
    """Fetch out metadata to test from test property dict and adapt it to keys the API produces."""
    metadata = test_properties.get("metadata", {}).copy()
    for key in metadata.copy().keys():
        if key not in ["name", "info", "tags", "created_from_basename"]:
            new_key = f"metadata_{key}"
            metadata[new_key] = metadata[key]
            del metadata[key]
        elif key == "info":
            metadata["misc_info"] = metadata["info"]
            del metadata["info"]
    if expected_file_type := test_properties.get("ftype", None):
        metadata["file_ext"] = expected_file_type
    if (expected_visible := test_properties.get("visible", None)) is not None:
        metadata["visible"] = expected_visible
    return metadata
