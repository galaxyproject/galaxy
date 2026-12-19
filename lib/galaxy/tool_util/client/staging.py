"""Client for staging inputs for Galaxy Tools and Workflows.

Implement as a connector to serve a bridge between galactic_job_json
utility and a Galaxy API library.

``StagingInterface.stage`` picks how to stage each value from its shape, which
is what CWL job objects need. ``StagingInterface.stage_inputs`` stages the
values that parameter models declare as data or collection inputs and leaves
all other values as given.
"""

import abc
import json
import logging
import os
from collections.abc import (
    Callable,
    Mapping,
)
from typing import (
    Any,
    BinaryIO,
    get_args,
    Literal,
    TYPE_CHECKING,
)

import yaml

from galaxy.tool_util.cwl.util import (
    DirectoryUploadTarget,
    FileLiteralTarget,
    FileUploadTarget,
    galactic_job_json,
    JobStager,
    ObjectUploadTarget,
    path_or_uri_to_uri,
    UploadTarget,
)
from galaxy.tool_util.parameters.state import RequestToolState
from galaxy.tool_util.parameters.visitor import (
    visit_input_values,
    VISITOR_NO_REPLACEMENT,
)
from galaxy.tool_util_models.parameters import (
    CwlParameterT,
    DataCollectionParameterModel,
    DataParameterModel,
    simple_input_models,
    TextParameterModel,
    ToolParameterBundle,
    ToolParameterBundleModel,
    ToolParameterT,
)

if TYPE_CHECKING:
    from galaxy_test.base.api import ApiTestInteractor

log = logging.getLogger(__name__)

UPLOAD_TOOL_ID = "upload1"
LOAD_TOOLS_FROM_PATH = True
DEFAULT_USE_FETCH_API = True
DEFAULT_FILE_TYPE = "auto"
DEFAULT_DBKEY = "?"
DEFAULT_DECOMPRESS = False

WorkflowInputKind = Literal["data", "collection", "parameter"]
WORKFLOW_STEP_TYPE_TO_INPUT_KIND: dict[str, WorkflowInputKind] = {
    "data_input": "data",
    "data_collection_input": "collection",
    "parameter_input": "parameter",
}
STAGED_VALUE_CLASSES = ("File", "Directory", "Collection")
CWL_PARAMETER_MODELS = get_args(CwlParameterT)

UploadFunc = Callable[[UploadTarget], dict[str, Any]]
CreateCollectionFunc = Callable[..., dict[str, Any]]


class StagingInterface(metaclass=abc.ABCMeta):
    """Client that parses a job input and populates files into the Galaxy API.

    Abstract class that must override _post (and optionally other things such
    _attach_file, _log, etc..) to adapt to bioblend (for Planemo) or using the
    tool test interactor infrastructure.
    """

    @abc.abstractmethod
    def _post(self, api_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Make a post to the Galaxy API along supplied path."""

    def _attach_file(self, path: str) -> BinaryIO:
        return open(path, "rb")

    def _tools_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        tool_response = self._post("tools", payload)
        for job in tool_response.get("jobs", []):
            self._handle_job(job)
        return tool_response

    def _fetch_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        tool_response = self._post("tools/fetch", payload)
        for job in tool_response.get("jobs", []):
            self._handle_job(job)
        return tool_response

    @abc.abstractmethod
    def _handle_job(self, job_response: dict[str, Any]):
        """Implementer can decide if to wait for job(s) individually or not here."""

    def stage(
        self,
        tool_or_workflow: Literal["tool", "workflow"],
        history_id: str,
        job: dict[str, Any] | None = None,
        job_path: str | None = None,
        use_path_paste: bool = LOAD_TOOLS_FROM_PATH,
        to_posix_lines: bool = True,
        job_dir: str = ".",
        resolve_data: Callable[[str], str | None] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Stage every value of a job by its shape, as CWL job objects need.

        A list becomes a list collection, a dictionary without ``class`` a
        record collection and, for workflows, a scalar an uploaded dataset.
        """
        if job_path is not None:
            assert job is None
            with open(job_path) as f:
                job = yaml.safe_load(f)
            job_dir = os.path.dirname(os.path.abspath(job_path))
        else:
            assert job is not None

        return self._stage_by_shape(
            tool_or_workflow, history_id, job, job_dir, use_path_paste, to_posix_lines, resolve_data
        )

    def _stage_by_shape(
        self,
        tool_or_workflow: Literal["tool", "workflow"],
        history_id: str,
        job: dict[str, Any],
        job_dir: str,
        use_path_paste: bool,
        to_posix_lines: bool,
        resolve_data: Callable[[str], str | None] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        upload, create_collection_func = self._staging_funcs(history_id, use_path_paste, to_posix_lines)
        return galactic_job_json(
            job,
            job_dir,
            upload,
            create_collection_func,
            tool_or_workflow,
            resolve_data=resolve_data,
        )

    def stage_inputs(
        self,
        history_id: str,
        job: dict[str, Any],
        input_models: ToolParameterBundle | None,
        job_dir: str = ".",
        tool_or_workflow: Literal["tool", "workflow"] = "workflow",
        use_path_paste: bool = LOAD_TOOLS_FROM_PATH,
        to_posix_lines: bool = True,
        resolve_data: Callable[[str], str | None] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Stage the values of a job that ``input_models`` declare as data or collections.

        ``job`` is nested tool state, or the inputs of a workflow keyed by label
        with the models from :func:`workflow_input_models`. The values of all
        other parameters are returned as given, whatever their shape. ``job``
        itself is left unchanged. Raises before anything is uploaded if ``job``
        has a key without a model or gives a ``class: File``, ``Directory`` or
        ``Collection`` value to a parameter that is neither data nor collection.

        Without models (``None``), or with models of a CWL tool, the job is
        staged by shape as :meth:`stage` does.
        """
        if input_models is None or _has_cwl_models(input_models):
            return self._stage_by_shape(
                tool_or_workflow, history_id, dict(job), job_dir, use_path_paste, to_posix_lines, resolve_data
            )

        tool_state = RequestToolState(job)
        visit_input_values(input_models, tool_state, _validate_value_for_parameter, allow_unknown_keys=False)

        upload, create_collection_func = self._staging_funcs(history_id, use_path_paste, to_posix_lines)
        stager = JobStager(job_dir, upload, create_collection_func, tool_or_workflow, resolve_data=resolve_data)

        def stage_callback(parameter: ToolParameterT, value: Any):
            if not isinstance(parameter, (DataParameterModel, DataCollectionParameterModel)):
                return VISITOR_NO_REPLACEMENT
            if isinstance(parameter, DataParameterModel) and parameter.multiple and isinstance(value, list):
                return [_stage_value(stager, item) for item in value]
            return _stage_value(stager, value)

        return visit_input_values(input_models, tool_state, stage_callback), stager.datasets

    def _staging_funcs(
        self, history_id: str, use_path_paste: bool, to_posix_lines: bool
    ) -> tuple[UploadFunc, CreateCollectionFunc]:
        def upload_func_fetch(upload_target: UploadTarget) -> dict[str, Any]:
            def _attach_file(upload_payload: dict[str, Any], uri: str, index: int = 0) -> dict[str, str | bool]:
                uri = path_or_uri_to_uri(uri)
                is_path = uri.startswith("file://")
                client_local = getattr(upload_target, "client_local", False)
                if not is_path or (use_path_paste and not client_local):
                    return {"src": "url", "url": uri}
                else:
                    path = uri[len("file://") :]
                    upload_payload["__files"][f"files_{index}|file_data"] = self._attach_file(path)
                    return {"src": "files"}

            fetch_payload = None
            if isinstance(upload_target, FileUploadTarget):
                file_path = upload_target.path
                file_type = upload_target.properties.get("filetype", None) or DEFAULT_FILE_TYPE
                dbkey = upload_target.properties.get("dbkey", None) or DEFAULT_DBKEY
                fetch_payload = _fetch_payload(
                    history_id,
                    file_type=file_type,
                    dbkey=dbkey,
                    to_posix_lines=to_posix_lines,
                    decompress=upload_target.properties.get("decompress") or DEFAULT_DECOMPRESS,
                    hashes=upload_target.properties.get("hashes"),
                )
                name = upload_target.properties.get("name") or _file_path_to_name(file_path)
                if file_path is not None:
                    src = _attach_file(fetch_payload, file_path)
                    fetch_payload["targets"][0]["elements"][0].update(src)

                if upload_target.composite_data:
                    composite_items = []
                    for i, composite_data in enumerate(upload_target.composite_data):
                        composite_item_src = _attach_file(fetch_payload, composite_data, index=i)
                        composite_items.append(composite_item_src)
                    if "metadata" in upload_target.properties:
                        fetch_payload["targets"][0]["elements"][0]["metadata"] = upload_target.properties["metadata"]
                    fetch_payload["targets"][0]["elements"][0]["src"] = "composite"
                    fetch_payload["targets"][0]["elements"][0]["composite"] = {
                        "items": composite_items,
                    }

                tags = upload_target.properties.get("tags")
                if tags:
                    fetch_payload["targets"][0]["elements"][0]["tags"] = tags
                fetch_payload["targets"][0]["elements"][0]["name"] = name
            elif isinstance(upload_target, FileLiteralTarget):
                file_type = upload_target.properties.get("filetype", None) or DEFAULT_FILE_TYPE
                dbkey = upload_target.properties.get("dbkey", None) or DEFAULT_DBKEY
                fetch_payload = _fetch_payload(history_id, file_type=file_type, dbkey=dbkey)
                # For file literals - take them as is - never convert line endings.
                fetch_payload["targets"][0]["elements"][0].update(
                    {
                        "src": "pasted",
                        "paste_content": upload_target.contents,
                        "to_posix_lines": False,
                    }
                )
                tags = upload_target.properties.get("tags")
                if tags:
                    fetch_payload["targets"][0]["elements"][0]["tags"] = tags
                name = upload_target.properties.get("name")
                if name:
                    fetch_payload["targets"][0]["elements"][0]["name"] = name
            elif isinstance(upload_target, DirectoryUploadTarget):
                fetch_payload = _fetch_payload(history_id, file_type=upload_target.file_type)
                element = fetch_payload["targets"][0]["elements"][0]
                element["name"] = upload_target.name
                tar_path = upload_target.tar_path
                extra_files = _attach_file(fetch_payload, tar_path)
                extra_files["fuzzy_root"] = False
                extra_files["items_from"] = "archive"
                # {"src": "pasted", "paste_content": ""} because
                # we need some primary file even if we don't have one
                element["src"] = "pasted"
                element["paste_content"] = ""
                element["extra_files"] = extra_files
            elif isinstance(upload_target, ObjectUploadTarget):
                content = json.dumps(upload_target.object)
                fetch_payload = _fetch_payload(history_id, file_type="expression.json")
                fetch_payload["targets"][0]["elements"][0].update(
                    {
                        "src": "pasted",
                        "paste_content": content,
                    }
                )
                tags = upload_target.properties.get("tags")
                if tags:
                    fetch_payload["targets"][0]["elements"][0]["tags"] = tags
            else:
                raise ValueError(f"Unsupported type for upload_target: {type(upload_target)}")
            return self._fetch_post(fetch_payload)

        # Save legacy upload_func to target older Galaxy servers
        def upload_func(upload_target: UploadTarget) -> dict[str, Any]:
            def _attach_file(upload_payload: dict[str, Any], uri: str, index: int = 0) -> None:
                uri = path_or_uri_to_uri(uri)
                client_local = getattr(upload_target, "client_local", False)
                is_path = uri.startswith("file://")
                if not is_path or (use_path_paste and not client_local):
                    upload_payload["inputs"][f"files_{index}|url_paste"] = uri
                else:
                    path = uri[len("file://") :]
                    upload_payload["__files"][f"files_{index}|file_data"] = self._attach_file(path)

            if isinstance(upload_target, FileUploadTarget):
                file_path = upload_target.path
                file_type = upload_target.properties.get("filetype", None) or DEFAULT_FILE_TYPE
                dbkey = upload_target.properties.get("dbkey", None) or DEFAULT_DBKEY
                upload_payload = _upload_payload(history_id, file_type=file_type, to_posix_lines=dbkey)
                name = upload_target.properties.get("name") or _file_path_to_name(file_path)
                upload_payload["inputs"]["files_0|auto_decompress"] = False
                upload_payload["inputs"]["auto_decompress"] = False
                if file_path is not None:
                    _attach_file(upload_payload, file_path)
                upload_payload["inputs"]["files_0|NAME"] = name
                if upload_target.secondary_files:
                    _attach_file(upload_payload, upload_target.secondary_files, index=1)
                    upload_payload["inputs"]["files_1|type"] = "upload_dataset"
                    upload_payload["inputs"]["files_1|auto_decompress"] = True
                    upload_payload["inputs"]["file_count"] = "2"
                    upload_payload["inputs"]["force_composite"] = "True"
                # galaxy.exceptions.RequestParameterInvalidException: Not input source type
                # defined for input '{'class': 'File', 'filetype': 'imzml', 'composite_data':
                # ['Example_Continuous.imzML', 'Example_Continuous.ibd']}'.\n"}]]

                if upload_target.composite_data:
                    for i, composite_data in enumerate(upload_target.composite_data):
                        upload_payload["inputs"][f"files_{i}|type"] = "upload_dataset"
                        _attach_file(upload_payload, composite_data, index=i)

                self._log(f"upload_payload is {upload_payload}")
                return self._tools_post(upload_payload)
            elif isinstance(upload_target, FileLiteralTarget):
                # For file literals - take them as is - never convert line endings.
                file_type = upload_target.properties.get("filetype", None) or DEFAULT_FILE_TYPE
                payload = _upload_payload(history_id, file_type=file_type, auto_decompress=False, to_posix_lines=False)
                payload["inputs"]["files_0|url_paste"] = upload_target.contents
                return self._tools_post(payload)
            elif isinstance(upload_target, DirectoryUploadTarget):
                tar_path = upload_target.tar_path

                upload_payload = _upload_payload(
                    history_id,
                    file_type="tar",
                )
                upload_payload["inputs"]["files_0|auto_decompress"] = False
                _attach_file(upload_payload, tar_path)
                tar_upload_response = self._tools_post(upload_payload)
                convert_payload = dict(
                    tool_id="CONVERTER_tar_to_directory",
                    tool_inputs={"input1": {"src": "hda", "id": tar_upload_response["outputs"][0]["id"]}},
                    history_id=history_id,
                )
                convert_response = self._tools_post(convert_payload)
                assert "outputs" in convert_response, convert_response
                return convert_response
            elif isinstance(upload_target, ObjectUploadTarget):
                content = json.dumps(upload_target.object)
                payload = _upload_payload(history_id, file_type="expression.json")
                payload["files_0|url_paste"] = content
                return self._tools_post(payload)
            else:
                raise ValueError(f"Unsupported type for upload_target: {type(upload_target)}")

        def create_collection_func(
            element_identifiers: list[dict[str, Any]],
            collection_type: str,
            rows: dict[str, Any] | None = None,
            name: str | None = None,
            fields: list[dict[str, Any]] | None = None,
        ) -> dict[str, Any]:
            payload_fields: list[dict[str, Any]] | str | None = fields
            if payload_fields is None and collection_type == "record":
                payload_fields = "auto"
            payload = {
                "name": name or "dataset collection",
                "instance_type": "history",
                "history_id": history_id,
                "element_identifiers": element_identifiers,
                "collection_type": collection_type,
                "fields": payload_fields,
                "rows": rows,
            }
            return self._post("dataset_collections", payload)

        return (upload_func_fetch if self.use_fetch_api else upload_func), create_collection_func

    # extension point for planemo to override logging
    def _log(self, message):
        log.debug(message)

    @property
    @abc.abstractmethod
    def use_fetch_api(self):
        """Return true is this should use (modern) data fetch API."""


class InteractorStaging(StagingInterface):
    """Stage inputs through the API test interactor.

    Upload jobs are submitted together and run concurrently; ``stage`` returns
    once all of them have finished.
    """

    def __init__(self, galaxy_interactor: "ApiTestInteractor", use_fetch_api: bool = DEFAULT_USE_FETCH_API) -> None:
        self.galaxy_interactor = galaxy_interactor
        self._use_fetch_api = use_fetch_api
        self._job_ids: list[str] = []

    def stage(self, *args, **kwds) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self._job_ids = []
        result = super().stage(*args, **kwds)
        self._wait_for_jobs()
        return result

    def stage_inputs(self, *args, **kwds) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self._job_ids = []
        result = super().stage_inputs(*args, **kwds)
        self._wait_for_jobs()
        return result

    def _wait_for_jobs(self) -> None:
        for job_id in self._job_ids:
            self.galaxy_interactor.wait_for_job(job_id)

    def _post(self, api_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self.galaxy_interactor._post(api_path, payload, json=True)
        assert response.status_code == 200, response.text
        return response.json()

    def _handle_job(self, job_response: dict[str, Any]):
        self._job_ids.append(job_response["id"])

    @property
    def use_fetch_api(self):
        return self._use_fetch_api


def workflow_input_kinds(workflow: Mapping[str, Any]) -> dict[str, WorkflowInputKind]:
    """Map the input labels of a native (``.ga``) workflow to what kind of input each is."""
    input_kinds: dict[str, WorkflowInputKind] = {}
    for step in workflow["steps"].values():
        kind = WORKFLOW_STEP_TYPE_TO_INPUT_KIND.get(step.get("type"))
        if kind is None:
            continue
        # An input step without a label is addressed by the name of its input.
        label = step.get("label") or next((i.get("name") for i in step.get("inputs") or []), None)
        if label:
            input_kinds[label] = kind
    return input_kinds


def workflow_input_models(input_kinds: Mapping[str, WorkflowInputKind]) -> ToolParameterBundleModel:
    """Describe the inputs of a workflow as a flat bundle for :meth:`StagingInterface.stage_inputs`.

    The bundle only tells data, collection and parameter inputs apart. Every
    parameter input is an optional text parameter, the default type of a
    workflow parameter input, whatever its declared type and ``multiple``
    setting, so the bundle can't validate parameter values.
    """
    parameters: list[ToolParameterT] = []
    for label, kind in input_kinds.items():
        if kind == "data":
            parameters.append(DataParameterModel(name=label, type="data"))
        elif kind == "collection":
            parameters.append(
                DataCollectionParameterModel(name=label, type="data_collection", collection_type=None, value=None)
            )
        elif kind == "parameter":
            parameters.append(TextParameterModel(name=label, type="text", optional=True))
        else:
            raise ValueError(f"Unknown kind '{kind}' for workflow input '{label}'")
    return ToolParameterBundleModel(parameters=parameters)


def _has_cwl_models(input_models: ToolParameterBundle) -> bool:
    return any(isinstance(model, CWL_PARAMETER_MODELS) for model in simple_input_models(input_models.parameters))


def _staged_value_class(value: Any) -> str | None:
    if isinstance(value, dict) and value.get("class") in STAGED_VALUE_CLASSES:
        return value["class"]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    for item in items:
        if (value_class := _staged_value_class(item)) is not None:
            return value_class
    return None


def _validate_value_for_parameter(parameter: ToolParameterT, value: Any):
    if not isinstance(parameter, (DataParameterModel, DataCollectionParameterModel)):
        if (value_class := _staged_value_class(value)) is not None:
            raise ValueError(
                f"Input '{parameter.name}' is not a data or collection input and can't take a {value_class} value"
            )
    elif isinstance(parameter, DataParameterModel):
        for item in _data_values(value):
            if isinstance(item, dict) and "class" not in item and "src" not in item:
                raise ValueError(
                    f"Input '{parameter.name}' is a data parameter and needs a 'class: File' value "
                    f"or a reference with 'src' and 'id', got a dictionary with the keys: {', '.join(sorted(item))}"
                )
    return VISITOR_NO_REPLACEMENT


def _data_values(value: Any) -> list[Any]:
    """The single values in the list and ``Batch`` forms of a data parameter value."""
    if isinstance(value, list):
        return [single_value for item in value for single_value in _data_values(item)]
    if isinstance(value, dict) and value.get("__class__") == "Batch":
        return _data_values(value.get("values", []))
    return [value]


def _stage_value(stager: JobStager, value: Any) -> Any:
    if value is None:
        return value
    if isinstance(value, dict):
        if value.get("__class__") == "Batch":
            return {**value, "values": [_stage_value(stager, item) for item in value.get("values", [])]}
        if "src" in value:
            # A reference to an existing dataset or collection is complete as given.
            return value
    if isinstance(value, list):
        return _stage_list(stager, value)
    return stager.stage(value)


def _stage_list(stager: JobStager, value: list[Any]) -> dict[str, str]:
    """Create a list collection; references to existing datasets become its elements as given."""
    element_identifiers = []
    for i, item in enumerate(value):
        is_reference = isinstance(item, dict) and "src" in item
        element = item if is_reference else stager.stage(item, force_to_file=True)
        element_identifiers.append({**element, "name": str(i)})
    collection = stager.collection_create_func(element_identifiers, "list")
    stager.dataset_collections.append(collection)
    return {"src": "hdca", "id": collection["id"]}


def _file_path_to_name(file_path: str | None) -> str:
    if file_path is not None:
        name = os.path.basename(file_path)
    else:
        name = "defaultname"
    return name


def _upload_payload(
    history_id: str, file_type: str = DEFAULT_FILE_TYPE, dbkey: str = DEFAULT_DBKEY, **kwd
) -> dict[str, Any]:
    """Adapted from BioBlend tools client."""
    payload: dict[str, Any] = {}
    payload["history_id"] = history_id
    payload["tool_id"] = UPLOAD_TOOL_ID
    tool_input: dict[str, Any] = {}
    tool_input["file_type"] = file_type
    tool_input["dbkey"] = dbkey
    if not kwd.get("to_posix_lines", True):
        tool_input["files_0|to_posix_lines"] = False
    elif kwd.get("space_to_tab", False):
        tool_input["files_0|space_to_tab"] = "Yes"
    if "file_name" in kwd:
        tool_input["files_0|NAME"] = kwd["file_name"]
    tool_input["files_0|type"] = "upload_dataset"
    payload["inputs"] = tool_input
    payload["__files"] = {}
    return payload


def _fetch_payload(history_id, file_type=DEFAULT_FILE_TYPE, dbkey=DEFAULT_DBKEY, **kwd):
    element = {
        "ext": file_type,
        "dbkey": dbkey,
    }
    for arg in ["to_posix_lines", "space_to_tab"]:
        if arg in kwd:
            element[arg] = kwd[arg]
    if kwd.get("hashes"):
        element["hashes"] = kwd["hashes"]
    if "file_name" in kwd:
        element["name"] = kwd["file_name"]
    if "decompress" in kwd:
        element["auto_decompress"] = kwd["decompress"]
    target = {
        "destination": {"type": "hdas"},
        "elements": [element],
        "auto_decompress": False,
    }
    targets = [target]
    payload = {"history_id": history_id, "targets": targets, "__files": {}}
    return payload
