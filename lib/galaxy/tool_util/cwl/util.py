"""Client-centric CWL-related utilities.

Used to share code between the Galaxy test framework
and other Galaxy CWL clients (e.g. Planemo)."""

import abc
import copy
import hashlib
import io
import json
import os
import tarfile
import tempfile
import urllib.parse
from collections import namedtuple
from collections.abc import Callable
from typing import (
    Any,
    BinaryIO,
    Literal,
)

import yaml
from typing_extensions import (
    Protocol,
    TypedDict,
)

from galaxy.util import (
    unicodify,
)

STORE_SECONDARY_FILES_WITH_BASENAME = True
SECONDARY_FILES_EXTRA_PREFIX = "__secondary_files__"
SECONDARY_FILES_INDEX_PATH = "__secondary_files_index.json"


def set_basename_and_derived_properties(properties, basename):
    properties["basename"] = basename
    properties["nameroot"], properties["nameext"] = os.path.splitext(basename)
    return properties


OutputPropertiesType = TypedDict(
    "OutputPropertiesType",
    {
        "class": str,
        "location": str | None,
        "path": str | None,
        "listing": list[Any] | None,
        "basename": str | None,
        "nameroot": str | None,
        "nameext": str | None,
        "secondaryFiles": list[Any],
        "checksum": str,
        "size": int,
    },
    total=False,
)


def output_properties(
    path: str | None = None,
    content: bytes | None = None,
    basename=None,
    pseudo_location=False,
) -> OutputPropertiesType:
    checksum = hashlib.sha1()
    properties: OutputPropertiesType = {"class": "File", "checksum": "", "size": 0}
    f: BinaryIO
    if path is not None:
        properties["path"] = path
        f = open(path, "rb")
    else:
        if content is None:
            raise Exception("If no 'path', must provide 'content'.")
        f = io.BytesIO(content)

    try:
        contents = f.read(1024 * 1024)
        filesize = 0
        while contents:
            checksum.update(contents)
            filesize += len(contents)
            contents = f.read(1024 * 1024)
    finally:
        f.close()
    properties["checksum"] = f"sha1${checksum.hexdigest()}"
    properties["size"] = filesize
    set_basename_and_derived_properties(properties, basename)
    _handle_pseudo_location(properties, pseudo_location)
    return properties


def _handle_pseudo_location(properties, pseudo_location):
    if pseudo_location:
        properties["location"] = properties["basename"]


def abs_path_or_uri(path_or_uri: str, relative_to: str, resolve_data: Callable[[str], str | None] | None) -> str:
    """Return the absolute path if this isn't a URI, otherwise keep the URI the same."""
    if "://" in path_or_uri:
        return path_or_uri
    abs_path_ = os.path.abspath(os.path.join(relative_to, path_or_uri))
    if resolve_data and not os.path.exists(abs_path_):
        resolved_data = resolve_data(path_or_uri)
        if resolved_data:
            abs_path_ = resolved_data
    _ensure_file_exists(abs_path_)
    return abs_path_


def abs_path(path_or_uri: str, relative_to: str) -> str:
    """Return the absolute path if this is a file:// URI or a local path."""
    if path_or_uri.startswith("file://"):
        # The path after file:// must be absolute
        abs_path_ = path_or_uri[len("file://") :]
    else:
        index = path_or_uri.find("://")
        if index != -1:
            raise ValueError(f"Unsupported URI scheme: {path_or_uri[: index + 3]}")
        abs_path_ = os.path.abspath(os.path.join(relative_to, path_or_uri))
    _ensure_file_exists(abs_path_)
    return abs_path_


def path_or_uri_to_uri(path_or_uri: str) -> str:
    if "://" not in path_or_uri:
        return f"file://{path_or_uri}"
    else:
        return path_or_uri


class CollectionCreateFunc(Protocol):
    def __call__(
        self,
        element_identifiers: list[dict[str, Any]],
        collection_type: str,
        rows: dict[str, Any] | None = None,
        name: str | None = None,
        fields: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Create a collection from these identifiers.

        ``fields`` is passed for a ``Collection`` value that declares them.
        """


class JobStager:
    """Stage single job values: upload files and create collections for them.

    ``stage`` picks how to stage a value from its shape: a ``class: File``,
    ``Directory`` or ``Collection`` dictionary becomes a dataset or collection,
    a list a list collection and any other dictionary a record collection. In
    workflow mode a scalar is uploaded as an ``expression.json`` dataset.
    ``datasets`` and ``dataset_collections`` accumulate what was created. A
    ``class: File`` or ``Directory`` value is uploaded once per stager; staging
    an equal value again reuses that dataset.
    """

    def __init__(
        self,
        test_data_directory: str,
        upload_func: Callable[["UploadTarget"], dict[str, Any]],
        collection_create_func: CollectionCreateFunc,
        tool_or_workflow: Literal["tool", "workflow"] = "workflow",
        resolve_data: Callable[[str], str | None] | None = None,
    ) -> None:
        self.test_data_directory = test_data_directory
        self.upload_func = upload_func
        self.collection_create_func = collection_create_func
        self.tool_or_workflow = tool_or_workflow
        self.resolve_data = resolve_data
        self.datasets: list[dict[str, Any]] = []
        self.dataset_collections: list[dict[str, Any]] = []
        self._staged_files: dict[str, Any] = {}

    def _response_to_hda(self, target: "UploadTarget", upload_response: dict[str, Any]) -> dict[str, str]:
        assert isinstance(upload_response, dict), upload_response
        assert "outputs" in upload_response, upload_response
        assert len(upload_response["outputs"]) > 0, upload_response
        dataset = upload_response["outputs"][0]
        self.datasets.append(dataset)
        dataset_id = dataset["id"]
        return {"src": "hda", "id": dataset_id}

    def _upload_file(
        self, file_path: str, secondary_files: str | None, client_local: bool = False, **kwargs
    ) -> dict[str, str]:
        file_path = abs_path_or_uri(file_path, self.test_data_directory, resolve_data=self.resolve_data)
        target = FileUploadTarget(file_path, secondary_files, client_local=client_local, **kwargs)
        upload_response = self.upload_func(target)
        return self._response_to_hda(target, upload_response)

    def _upload_file_literal(self, contents: str, **kwd) -> dict[str, str]:
        target = FileLiteralTarget(contents, **kwd)
        upload_response = self.upload_func(target)
        return self._response_to_hda(target, upload_response)

    def _upload_tar(
        self, file_path: str, file_type: str = "directory", name: str = "uploaded tar file"
    ) -> dict[str, str]:
        file_path = abs_path_or_uri(file_path, self.test_data_directory, resolve_data=self.resolve_data)
        target = DirectoryUploadTarget(file_path, file_type=file_type, name=name)
        upload_response = self.upload_func(target)
        return self._response_to_hda(target, upload_response)

    def _upload_file_with_composite_data(self, file_path: str | None, composite_data, **kwargs) -> dict[str, str]:
        if file_path is not None:
            file_path = abs_path_or_uri(file_path, self.test_data_directory, resolve_data=self.resolve_data)
        composite_data_resolved = []
        for cd in composite_data:
            composite_data_resolved.append(
                abs_path_or_uri(cd, self.test_data_directory, resolve_data=self.resolve_data)
            )
        target = FileUploadTarget(file_path, composite_data=composite_data_resolved, **kwargs)
        upload_response = self.upload_func(target)
        return self._response_to_hda(target, upload_response)

    def _upload_object(self, the_object: Any) -> dict[str, str]:
        target = ObjectUploadTarget(the_object)
        upload_response = self.upload_func(target)
        return self._response_to_hda(target, upload_response)

    def stage(self, value: Any, force_to_file: bool = False) -> Any:
        is_dict = isinstance(value, dict)
        item_class = None if not is_dict else value.get("class", None)
        is_file = item_class == "File"
        is_directory = item_class == "Directory"
        is_collection = item_class == "Collection"  # Galaxy extension.

        if force_to_file:
            if is_file:
                return self._staged_file(value, self._replacement_file)
            elif is_directory:
                return self._staged_file(value, self._replacement_directory)
            else:
                return self._upload_object(value)

        if isinstance(value, list):
            return self._replacement_list(value)
        elif not isinstance(value, dict):
            if self.tool_or_workflow == "workflow":
                # All inputs represented as dataset or collection parameters
                return self._upload_object(value)
            else:
                return value

        if is_file:
            return self._staged_file(value, self._replacement_file)
        elif is_directory:
            return self._staged_file(value, self._replacement_directory)
        elif is_collection:
            return self._replacement_collection(value)
        else:
            return self._replacement_record(value)

    def _staged_file(self, value: dict[str, Any], replace: Callable[[dict[str, Any]], Any]) -> Any:
        key = json.dumps(value, sort_keys=True, default=str)
        if key not in self._staged_files:
            self._staged_files[key] = replace(value)
        return copy.deepcopy(self._staged_files[key])

    def _replacement_file(self, value):
        if value.get("galaxy_id"):
            return {"src": "hda", "id": str(value["galaxy_id"])}
        file_path = value.get("location") or value.get("path")
        # format to match output definitions in tool, where did filetype come from?
        filetype = value.get("filetype", None) or value.get("format", None)
        composite_data_raw = value.get("composite_data", None)
        kwd = {}
        if "tags" in value:
            kwd["tags"] = value.get("tags")
        if "dbkey" in value:
            kwd["dbkey"] = value.get("dbkey")
        if "decompress" in value:
            kwd["decompress"] = value["decompress"]
        if value.get("hashes"):
            kwd["hashes"] = value["hashes"]
        if value.get("metadata"):
            kwd["metadata"] = value["metadata"]
        if "name" in value:
            kwd["name"] = value["name"]
        if composite_data_raw:
            composite_data = []
            for entry in composite_data_raw:
                path = None
                if isinstance(entry, dict):
                    path = entry.get("location", None) or entry.get("path", None)
                else:
                    path = entry
                composite_data.append(path)
            rval_c = self._upload_file_with_composite_data(None, composite_data, filetype=filetype, **kwd)
            return rval_c

        if file_path is None:
            contents = value.get("contents")
            if contents is not None:
                return self._upload_file_literal(contents, filetype=filetype, **kwd)

            return value

        secondary_files_tar_path = None
        if secondary_files := value.get("secondaryFiles", []):
            tmp = tempfile.NamedTemporaryFile(delete=False)
            tf = tarfile.open(fileobj=tmp, mode="w:")
            order: list[str] = []
            index_contents = {"order": order}
            for secondary_file in secondary_files:
                secondary_file_path = secondary_file.get("location", None) or secondary_file.get("path", None)
                assert secondary_file_path, f"Invalid secondaryFile entry found [{secondary_file}]"
                full_secondary_file_path = os.path.join(self.test_data_directory, secondary_file_path)
                basename = secondary_file.get("basename") or os.path.basename(secondary_file_path)
                order.append(unicodify(basename))
                tf.add(full_secondary_file_path, os.path.join(SECONDARY_FILES_EXTRA_PREFIX, basename))
            tmp_index = tempfile.NamedTemporaryFile(delete=False, mode="w")
            json.dump(index_contents, tmp_index)
            tmp_index.close()
            tf.add(tmp_index.name, SECONDARY_FILES_INDEX_PATH)
            tf.close()
            # tarfile does not close a passed-in fileobj; flush it before it is read by path.
            tmp.close()
            secondary_files_tar_path = tmp.name

        return self._upload_file(
            file_path,
            secondary_files_tar_path,
            client_local=bool(value.get("client_local")),
            filetype=filetype,
            **kwd,
        )

    def _replacement_directory(self, value: dict[str, Any]) -> dict[str, Any]:
        file_path = value.get("location", None) or value.get("path", None)
        if file_path is None:
            return value
        file_path = abs_path_or_uri(file_path, self.test_data_directory, resolve_data=self.resolve_data)

        file_type = value.get("filetype", None) or value.get("format", None) or "directory"

        tmp = tempfile.NamedTemporaryFile(delete=False)
        tf = tarfile.open(fileobj=tmp, mode="w:")
        tf.add(file_path, ".")
        tf.close()
        # tarfile does not close a passed-in fileobj; flush it before it is read by path.
        tmp.close()

        return self._upload_tar(tmp.name, file_type=file_type, name=os.path.basename(file_path))

    def _replacement_list(self, value) -> dict[str, str]:
        collection_element_identifiers = []
        for i, item in enumerate(value):
            dataset = self.stage(item, force_to_file=True)
            collection_element = dataset.copy()
            collection_element["name"] = str(i)
            collection_element_identifiers.append(collection_element)

        # TODO: handle nested lists/arrays
        collection = self.collection_create_func(collection_element_identifiers, "list")
        self.dataset_collections.append(collection)
        hdca_id = collection["id"]
        return {"src": "hdca", "id": hdca_id}

    def _to_elements(self, value, rank_collection_type: str) -> list[dict[str, Any]]:
        collection_element_identifiers = []
        assert "elements" in value
        elements = value["elements"]

        is_nested_collection = ":" in rank_collection_type
        for element in elements:
            if not is_nested_collection:
                # flat collection
                dataset = self.stage(element, force_to_file=True)
                collection_element = dataset.copy()
                collection_element["name"] = element["identifier"]
                collection_element_identifiers.append(collection_element)
            else:
                # nested collection
                sub_collection_type = rank_collection_type[rank_collection_type.find(":") + 1 :]
                collection_element = {
                    "name": element["identifier"],
                    "src": "new_collection",
                    "collection_type": sub_collection_type,
                    "element_identifiers": self._to_elements(element, sub_collection_type),
                }
                collection_element_identifiers.append(collection_element)

        return collection_element_identifiers

    def _replacement_collection(self, value: dict[str, Any]) -> dict[str, str]:
        if value.get("galaxy_id"):
            return {"src": "hdca", "id": str(value["galaxy_id"])}
        assert "collection_type" in value
        collection_type = value["collection_type"]
        elements = self._to_elements(value, collection_type)
        kwds = {}
        if collection_type.startswith("sample_sheet"):
            kwds["rows"] = value.get("rows")
        if "name" in value:
            kwds["name"] = value["name"]
        if value.get("fields") is not None:
            kwds["fields"] = value["fields"]
        collection = self.collection_create_func(elements, collection_type, **kwds)
        self.dataset_collections.append(collection)
        hdca_id = collection["id"]
        return {"src": "hdca", "id": hdca_id}

    def _replacement_record(self, value):
        collection_element_identifiers = []
        for record_key, record_value in value.items():
            if not isinstance(record_value, dict) or record_value.get("class") != "File":
                dataset = self.stage(record_value, force_to_file=True)
                collection_element = dataset.copy()
            else:
                dataset = self._upload_file(record_value["location"], None)
                collection_element = dataset.copy()

            collection_element["name"] = record_key
            collection_element_identifiers.append(collection_element)

        collection = self.collection_create_func(collection_element_identifiers, "record")
        self.dataset_collections.append(collection)
        hdca_id = collection["id"]
        return {"src": "hdca", "id": hdca_id}


def galactic_job_json(
    job: dict[str, Any],
    test_data_directory: str,
    upload_func: Callable[["UploadTarget"], dict[str, Any]],
    collection_create_func: CollectionCreateFunc,
    tool_or_workflow: Literal["tool", "workflow"] = "workflow",
    resolve_data: Callable[[str], str | None] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Adapt a CWL job object to the Galaxy API.

    CWL derived tools in Galaxy can consume a job description sort of like
    CWL job objects via the API but paths need to be replaced with datasets
    and records and arrays with collection references. This function will
    stage files and modify the job description to adapt to these changes
    for Galaxy.
    """

    stager = JobStager(
        test_data_directory,
        upload_func,
        collection_create_func,
        tool_or_workflow=tool_or_workflow,
        resolve_data=resolve_data,
    )
    replace_keys = {}
    for key, value in job.items():
        replace_keys[key] = stager.stage(value)

    job.update(replace_keys)
    return job, stager.datasets


def _ensure_file_exists(file_path: str) -> None:
    if not os.path.exists(file_path):
        template = "File [%s] does not exist - parent directory [%s] does %sexist, cwd is [%s]"
        parent_directory = os.path.dirname(file_path)
        message = template % (
            file_path,
            parent_directory,
            "" if os.path.exists(parent_directory) else "not ",
            os.getcwd(),
        )
        raise Exception(message)


class UploadTarget:
    @abc.abstractmethod
    def __str__(self) -> str:
        pass


class FileLiteralTarget(UploadTarget):
    def __init__(self, contents: str, **kwargs) -> None:
        self.contents = contents
        self.properties = kwargs

    def __str__(self) -> str:
        return f"FileLiteralTarget[contents={self.contents}] with {self.properties}"


class FileUploadTarget(UploadTarget):
    def __init__(
        self,
        path: str | None,
        secondary_files: str | None = None,
        composite_data: list[str] | None = None,
        client_local: bool = False,
        **kwargs,
    ) -> None:
        self.path = path
        self.secondary_files = secondary_files
        self.composite_data = composite_data
        # True when path is readable only by this client, so the server
        # cannot be asked to open it by path.
        self.client_local = client_local
        self.properties = kwargs

    def __str__(self) -> str:
        return f"FileUploadTarget[path={self.path}] with {self.properties}"


class ObjectUploadTarget(UploadTarget):
    def __init__(self, the_object: Any) -> None:
        self.object = the_object
        self.properties: dict = {}

    def __str__(self) -> str:
        return f"ObjectUploadTarget[object={self.object}] with {self.properties}"


class DirectoryUploadTarget(UploadTarget):
    def __init__(self, tar_path: str, file_type: str = "directory", name: str = "uploaded directory") -> None:
        self.tar_path = tar_path
        # replacement_directory() creates this archive on the client, so a
        # separate Galaxy server can never be expected to resolve its path.
        self.client_local = True
        self.file_type = file_type
        self.name = name

    def __str__(self) -> str:
        return f"DirectoryUploadTarget[tar_path={self.tar_path}]"


GalaxyOutput = namedtuple("GalaxyOutput", ["history_id", "history_content_type", "history_content_id", "metadata"])


def tool_response_to_output(tool_response, history_id, output_name):
    for output in tool_response["outputs"]:
        if output["output_name"] == output_name:
            return GalaxyOutput(history_id, "dataset", output["id"], None)

    for output_collection in tool_response["output_collections"]:
        if output_collection["output_name"] == output_name:
            return GalaxyOutput(history_id, "dataset_collection", output_collection["id"], None)

    raise Exception(f"Failed to find output with label [{output_name}]")


def invocation_to_output(invocation, history_id, output_name):
    if output_name in invocation["outputs"]:
        dataset = invocation["outputs"][output_name]
        return GalaxyOutput(history_id, "dataset", dataset["id"], None)
    elif output_name in invocation["output_collections"]:
        collection = invocation["output_collections"][output_name]
        return GalaxyOutput(history_id, "dataset_collection", collection["id"], None)
    elif output_name in invocation["output_values"]:
        output_value = invocation["output_values"][output_name]
        return GalaxyOutput(None, "raw_value", output_value, None)
    raise Exception(f"Failed to find output with label [{output_name}] in [{invocation}]")


def output_to_cwl_json(
    galaxy_output,
    get_metadata,
    get_dataset,
    get_extra_files,
    pseudo_location=False,
):
    """Convert objects in a Galaxy history into a CWL object.

    Useful in running conformance tests and implementing the cwl-runner
    interface via Galaxy.
    """

    def element_to_cwl_json(element):
        object = element["object"]
        content_type = object.get("history_content_type")
        metadata = None
        if content_type is None:
            content_type = "dataset_collection"
            metadata = element["object"]
            metadata["history_content_type"] = content_type
        element_output = GalaxyOutput(
            galaxy_output.history_id,
            content_type,
            object["id"],
            metadata,
        )
        return output_to_cwl_json(
            element_output, get_metadata, get_dataset, get_extra_files, pseudo_location=pseudo_location
        )

    output_metadata = galaxy_output.metadata
    if output_metadata is None:
        output_metadata = get_metadata(galaxy_output.history_content_type, galaxy_output.history_content_id)

    def dataset_dict_to_json_content(dataset_dict):
        if "content" in dataset_dict:
            return json.loads(dataset_dict["content"])
        else:
            with open(dataset_dict["path"]) as f:
                return json.load(f)

    if galaxy_output.history_content_type == "raw_value":
        return galaxy_output.history_content_id
    elif output_metadata["history_content_type"] == "dataset":
        ext = output_metadata["file_ext"]
        if ext == "expression.json":
            dataset_dict = get_dataset(output_metadata)
            return dataset_dict_to_json_content(dataset_dict)
        else:
            file_or_directory = "Directory" if ext == "directory" else "File"
            secondary_files = []

            if file_or_directory == "File":
                dataset_dict = get_dataset(output_metadata)
                properties = output_properties(pseudo_location=pseudo_location, **dataset_dict)
                basename = properties["basename"]
                extra_files = get_extra_files(output_metadata)
                found_index = False
                for extra_file in extra_files:
                    if extra_file["class"] == "File":
                        path = extra_file["path"]
                        if path == SECONDARY_FILES_INDEX_PATH:
                            found_index = True

                if found_index:
                    ec = get_dataset(output_metadata, filename=SECONDARY_FILES_INDEX_PATH)
                    index = dataset_dict_to_json_content(ec)

                    def dir_listing(dir_path):
                        listing = []
                        for extra_file in extra_files:
                            path = extra_file["path"]
                            extra_file_class = extra_file["class"]
                            extra_file_basename = os.path.basename(path)
                            if os.path.join(dir_path, extra_file_basename) != path:
                                continue

                            if extra_file_class == "File":
                                ec = get_dataset(output_metadata, filename=path)
                                ec["basename"] = extra_file_basename
                                ec_properties = output_properties(pseudo_location=pseudo_location, **ec)
                            elif extra_file_class == "Directory":
                                ec_properties = {}
                                ec_properties["class"] = "Directory"
                                ec_properties["location"] = ec_basename
                                ec_properties["listing"] = dir_listing(path)
                            else:
                                raise Exception("Unknown output type encountered....")
                            listing.append(ec_properties)
                        return listing

                    for basename in index["order"]:
                        for extra_file in extra_files:
                            path = extra_file["path"]
                            if path != os.path.join(SECONDARY_FILES_EXTRA_PREFIX, basename or ""):
                                continue

                            extra_file_class = extra_file["class"]

                            # This is wrong...
                            if not STORE_SECONDARY_FILES_WITH_BASENAME:
                                ec_basename = basename + os.path.basename(path)
                            else:
                                ec_basename = os.path.basename(path)

                            if extra_file_class == "File":
                                ec = get_dataset(output_metadata, filename=path)
                                ec["basename"] = ec_basename
                                ec_properties = output_properties(pseudo_location=pseudo_location, **ec)
                            elif extra_file_class == "Directory":
                                ec_properties = {}
                                ec_properties["class"] = "Directory"
                                ec_properties["location"] = ec_basename
                                ec_properties["listing"] = dir_listing(path)
                            else:
                                raise Exception("Unknown output type encountered....")
                            secondary_files.append(ec_properties)

            else:
                basename = output_metadata.get("created_from_basename")
                if not basename:
                    basename = output_metadata.get("name")

                listing: list[OutputPropertiesType] = []
                properties = {
                    "class": "Directory",
                    "basename": basename,
                    "listing": listing,
                }

                extra_files = get_extra_files(output_metadata)
                for extra_file in extra_files:
                    if extra_file["class"] == "File":
                        path = extra_file["path"]
                        ec = get_dataset(output_metadata, filename=path)
                        ec["basename"] = os.path.basename(path)
                        ec_properties = output_properties(pseudo_location=pseudo_location, **ec)
                        listing.append(ec_properties)

            if secondary_files:
                properties["secondaryFiles"] = secondary_files
            return properties

    elif output_metadata["history_content_type"] == "dataset_collection":
        collection_type = output_metadata["collection_type"].split(":", 1)[0]
        if collection_type in ["list", "paired", "sample_sheet", "paired_or_unpaired"]:
            rval_l = []
            for element in output_metadata["elements"]:
                rval_l.append(element_to_cwl_json(element))
            return rval_l
        elif collection_type == "record":
            rval_d = {}
            for element in output_metadata["elements"]:
                rval_d[element["element_identifier"]] = element_to_cwl_json(element)
            return rval_d
        raise NotImplementedError(f"Unsupported collection type encountered ({collection_type})")
    else:
        raise NotImplementedError("Unknown history content type encountered")


def download_output(galaxy_output, get_metadata, get_dataset, get_extra_files, output_path):
    output_metadata = get_metadata(galaxy_output.history_content_type, galaxy_output.history_content_id)
    dataset_dict = get_dataset(output_metadata)
    with open(output_path, "wb") as fh:
        fh.write(dataset_dict["content"])


def guess_artifact_type(path):
    tool_or_workflow = "workflow"
    path, object_id = urllib.parse.urldefrag(path)
    with open(path) as f:
        document = yaml.safe_load(f)

    if "$graph" in document:
        # Packed document without a process object at the root
        objects = document["$graph"]
        if not object_id:
            object_id = "main"  # default object id

        # Have to use str.removeprefix() instead of rstrip() because only the
        # first '#' should be removed from the object id
        matching_objects = [o for o in objects if o["id"].removeprefix("#") == object_id]
        if len(matching_objects) == 0:
            raise Exception(f"No process object with id [{object_id}]")
        if len(matching_objects) > 1:
            raise Exception(f"Multiple process objects with id [{object_id}]")
        object_ = matching_objects[0]
    else:
        object_ = document

    tool_or_workflow = "tool" if object_["class"] != "Workflow" else "workflow"

    return tool_or_workflow
