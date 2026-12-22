import json
import logging
import os
from collections.abc import Iterable
from typing import cast

from galaxy.exceptions import (
    RequestParameterInvalidException,
    RequestParameterMissingException,
)
from galaxy.job_execution.output_collect import copy_collection_metadata_from_target_dict
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.model import (
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    Job,
)
from galaxy.model.custom_types import TrimmedString
from galaxy.model.dataset_collections.matching import MatchingCollections
from galaxy.model.dataset_collections.structure import UninitializedTree
from galaxy.schema.credentials import CredentialsContext
from galaxy.tools._types import ToolStateJobInstancePopulatedT
from galaxy.tools.actions import upload_common
from galaxy.tools.data_fetch_utils import iter_fetch_request_urls
from galaxy.tools.execute import (
    DatasetCollectionElementsSliceT,
    DEFAULT_DATASET_COLLECTION_ELEMENTS,
    DEFAULT_JOB_CALLBACK,
    DEFAULT_PREFERRED_OBJECT_STORE_ID,
    DEFAULT_RERUN_REMAP_JOB_ID,
    DEFAULT_SET_OUTPUT_HID,
    JobCallbackT,
)
from galaxy.tools.execution_helpers import ToolExecutionCache
from galaxy.util import ExecutionTimer
from galaxy.util.bunch import Bunch
from . import (
    ToolAction,
    ToolActionExecuteResult,
)

log = logging.getLogger(__name__)

HDA_NAME_TYPE = cast(TrimmedString, HistoryDatasetAssociation.table.c.name.type)


class BaseUploadToolAction(ToolAction):
    produces_real_jobs = True
    file_source_uri_discovery_complete = False

    def execute(
        self,
        tool,
        trans: ProvidesHistoryContext,
        incoming: ToolStateJobInstancePopulatedT | None = None,
        history: History | None = None,
        job_params=None,
        rerun_remap_job_id: int | None = DEFAULT_RERUN_REMAP_JOB_ID,
        execution_cache: ToolExecutionCache | None = None,
        dataset_collection_elements: DatasetCollectionElementsSliceT | None = DEFAULT_DATASET_COLLECTION_ELEMENTS,
        completed_job: Job | None = None,
        collection_info: MatchingCollections | None = None,
        job_callback: JobCallbackT | None = DEFAULT_JOB_CALLBACK,
        preferred_object_store_id: str | None = DEFAULT_PREFERRED_OBJECT_STORE_ID,
        credentials_context: CredentialsContext | None = None,
        set_output_hid: bool = DEFAULT_SET_OUTPUT_HID,
        flush_job: bool = True,
        skip: bool = False,
    ) -> ToolActionExecuteResult:
        trans.check_user_activation()
        incoming = incoming or {}
        dataset_upload_inputs = []
        for input in tool.inputs.values():
            if input.type == "upload_dataset":
                dataset_upload_inputs.append(input)
        assert dataset_upload_inputs, Exception("No dataset upload groups were found.")

        persisting_uploads_timer = ExecutionTimer()
        incoming = upload_common.persist_uploads(incoming, trans)
        log.debug(f"Persisted uploads {persisting_uploads_timer}")
        rval = self._setup_job(tool, trans, incoming, dataset_upload_inputs, history, preferred_object_store_id)
        return rval

    def _setup_job(
        self, tool, trans: ProvidesHistoryContext, incoming, dataset_upload_inputs, history, preferred_object_store_id
    ):
        """Take persisted uploads and create a job for given tool."""

    def _create_job(self, *args, **kwds):
        """Wrapper around upload_common.create_job with a timer."""
        create_job_timer = ExecutionTimer()
        rval = upload_common.create_job(*args, **kwds)
        log.debug(f"Created upload job {create_job_timer}")
        return rval


class UploadToolAction(BaseUploadToolAction):
    file_source_uri_discovery_complete = True

    def iter_referenced_file_source_uris(self, param_dict: ToolStateJobInstancePopulatedT) -> Iterable[str]:
        paramfile = param_dict.get("paramfile")
        if not isinstance(paramfile, str):
            raise RequestParameterInvalidException("Legacy upload job is missing its paramfile")
        with open(paramfile) as f:
            upload_params = json.load(f)
        if not isinstance(upload_params, list):
            raise RequestParameterInvalidException("Legacy upload paramfile must contain a list")
        for upload_param in upload_params:
            if not isinstance(upload_param, dict):
                raise RequestParameterInvalidException("Legacy upload paramfile entries must be objects")
            if upload_param.get("type") == "url":
                path = upload_param.get("path")
                if not isinstance(path, str) or not path:
                    raise RequestParameterInvalidException("Legacy URL upload entry is missing its path")
                yield path

    def _setup_job(
        self, tool, trans: ProvidesHistoryContext, incoming, dataset_upload_inputs, history, preferred_object_store_id
    ):
        check_timer = ExecutionTimer()
        uploaded_datasets = upload_common.get_uploaded_datasets(
            trans, "", incoming, dataset_upload_inputs, history=history
        )

        if not uploaded_datasets:
            return None, "No data was entered in the upload form, please go back and choose data to upload."

        json_file_path = upload_common.create_paramfile(trans, uploaded_datasets)
        data_list = [ud.data for ud in uploaded_datasets]
        log.debug(f"Checked uploads {check_timer}")
        return self._create_job(
            trans,
            incoming,
            tool,
            json_file_path,
            data_list,
            history=history,
            preferred_object_store_id=preferred_object_store_id,
        )


class FetchUploadToolAction(BaseUploadToolAction):
    file_source_uri_discovery_complete = True

    def iter_referenced_file_source_uris(self, param_dict: ToolStateJobInstancePopulatedT) -> Iterable[str]:
        return iter_fetch_request_urls(param_dict)

    def _setup_job(
        self, tool, trans: ProvidesHistoryContext, incoming, dataset_upload_inputs, history, preferred_object_store_id
    ):
        # Now replace references in requests with these.
        files = incoming.get("files", [])
        files_iter = iter(files)
        request = json.loads(incoming.get("request_json"))
        # An admin setting, so it replaces any value a client sent.
        request["max_parallel_downloads"] = trans.app.config.fetch_url_max_parallel_downloads

        def replace_file_srcs(request_part):
            if isinstance(request_part, dict):
                if request_part.get("src", None) == "files":
                    try:
                        path_def = next(files_iter)
                    except StopIteration:
                        path_def = None
                    if path_def is None or path_def["file_data"] is None:
                        raise RequestParameterMissingException(
                            "Failed to find uploaded file matching target with src='files'"
                        )
                    request_part["path"] = path_def["file_data"]["local_filename"]
                    if "name" not in request_part:
                        request_part["name"] = path_def["file_data"]["filename"]
                    request_part["src"] = "path"
                else:
                    for value in request_part.values():
                        replace_file_srcs(value)
            elif isinstance(request_part, list):
                for value in request_part:
                    replace_file_srcs(value)

        replace_file_srcs(request)

        outputs: list[HistoryDatasetAssociation | HistoryDatasetCollectionAssociation] = []
        for target in request.get("targets", []):
            destination = target.get("destination")
            destination_type = destination.get("type")
            # Start by just pre-creating HDAs.
            if destination_type == "hdas":
                if target.get("elements_from"):
                    # Dynamic collection required I think.
                    continue
                _precreate_fetched_hdas(trans, history, target, outputs)

            if destination_type == "hdca":
                _precreate_fetched_collection_instance(trans, history, target, outputs)

        incoming["request_json"] = json.dumps(request)
        return self._create_job(
            trans,
            incoming,
            tool,
            None,
            outputs,
            history=history,
            preferred_object_store_id=preferred_object_store_id,
        )


def _precreate_fetched_hdas(trans: ProvidesHistoryContext, history, target, outputs):
    for item in target.get("elements", []):
        name = item.get("name", None)
        if name is None:
            src = item.get("src", None)
            if src == "url":
                url = item.get("url")
                if name is None:
                    name = url.split("/")[-1]
            elif src == "path":
                path = item["path"]
                if name is None:
                    name = os.path.basename(path)

        file_type = item.get("ext", "auto")
        dbkey = item.get("dbkey", "?")
        uploaded_dataset = Bunch(type="file", name=name, file_type=file_type, dbkey=dbkey)
        tag_list = item.get("tags", [])
        data = upload_common.new_upload(
            trans, "", uploaded_dataset, library_bunch=None, history=history, tag_list=tag_list
        )
        outputs.append(data)
        item["object_id"] = data.id
        # Lets the job keep a rename made while it runs, see collect_elements_for_history(). Recorded as
        # saved, since the name column cuts long names.
        item["created_name"] = HDA_NAME_TYPE.process_bind_param(data.name, None)


def _precreate_fetched_collection_instance(trans: ProvidesHistoryContext, history, target, outputs):
    collection_type = target.get("collection_type")
    if not collection_type:
        # Can't precreate collections of unknown type at this time.
        return

    name = target.get("name")
    if not name:
        return

    tags = target.get("tags", [])
    collections_manager = trans.app.dataset_collection_manager
    collection_type_description = collections_manager.collection_type_descriptions.for_collection_type(collection_type)
    structure = UninitializedTree(collection_type_description)
    hdca = collections_manager.precreate_dataset_collection_instance(
        trans, history, name, structure=structure, tags=tags
    )
    copy_collection_metadata_from_target_dict(hdca, target)
    outputs.append(hdca)
    # Following flushed needed for an ID.
    trans.sa_session.commit()
    target["destination"]["object_id"] = hdca.id
