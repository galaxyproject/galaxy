"""Helpers meant to assist tool execution.

Lower-level things that prevent interwoven dependencies between tool code,
tool execution code, and tool action code.
"""

import logging
from collections.abc import (
    Iterable,
    Mapping,
)
from typing import Any

from more_itertools import consecutive_groups

from galaxy.datatypes.data import Data
from galaxy.managers.context import ProvidesUserContext
from galaxy.model import (
    DatasetInstance,
    datatype_for_extension,
    History,
)

log = logging.getLogger(__name__)

# Datatypes of datasets whose upload has not determined their datatype yet.
UNRESOLVED_EXTENSIONS = ("auto", "_sniff_")


class _FilterInput:
    """An input dataset as an output filter sees it: with the extension and datatype its tool reads it as, e.g. a
    decrypted input's inner format, and everything else the dataset's own.

    Filters are Python expressions over the raw inputs and may read any of their attributes, hence the forwarding.
    """

    def __init__(self, dataset_instance: DatasetInstance, ext: str):
        self._dataset_instance = dataset_instance
        self.ext = self.extension = ext

    @property
    def datatype(self) -> Data:
        return datatype_for_extension(self.ext)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._dataset_instance, name)


def _filter_inputs(value: Any, input_extensions: Mapping[int, str]) -> Any:
    if isinstance(value, DatasetInstance):
        if value.dataset and (ext := input_extensions.get(value.dataset.id)):
            return _FilterInput(value, ext)
        return value
    if isinstance(value, list):
        return [_filter_inputs(item, input_extensions) for item in value]
    if isinstance(value, dict):
        return {key: _filter_inputs(item, input_extensions) for key, item in value.items()}
    return value


class ToolExecutionCache:
    """An object meant to cache calculation caused by repeatedly evaluting
    the same tool by the same user with slightly different parameters.
    """

    def __init__(self, trans: ProvidesUserContext):
        self.trans = trans
        self.current_user_roles = trans.get_current_user_roles()
        self.chrom_info: dict[str, Any] = {}
        self.cached_collection_elements: dict[Any, Any] = {}

    def get_chrom_info(self, tool_id, input_dbkey):
        genome_builds = self.trans.app.genome_builds
        custom_build_hack_get_len_from_fasta_conversion = tool_id != "CONVERTER_fasta_to_len"
        if custom_build_hack_get_len_from_fasta_conversion and input_dbkey in self.chrom_info:
            return self.chrom_info[input_dbkey]

        chrom_info_pair = genome_builds.get_chrom_info(
            input_dbkey,
            trans=self.trans,
            custom_build_hack_get_len_from_fasta_conversion=custom_build_hack_get_len_from_fasta_conversion,
        )
        if custom_build_hack_get_len_from_fasta_conversion:
            self.chrom_info[input_dbkey] = chrom_info_pair

        return chrom_info_pair


def implicitly_converted_dataset(
    trans: ProvidesUserContext,
    data: DatasetInstance,
    formats: Iterable[str | Data],
    target_context: dict[str, Any],
    history: History | None,
    use_cached_job: bool = False,
) -> DatasetInstance:
    """Return the dataset a job uses for input ``data``.

    That is ``data`` itself if it matches one of ``formats``, else its implicit
    conversion. The conversion is started if it does not exist yet.
    """
    direct_match, target_ext, converted_dataset = data.find_conversion_destination(formats)
    if not direct_match and target_ext:
        element_identifier = getattr(data, "element_identifier", None)
        if converted_dataset:
            data = converted_dataset
        else:
            data = data.get_converted_dataset(
                trans,
                target_ext,
                target_context=target_context,
                history=history,
                use_cached_job=use_cached_job,
            )
        if element_identifier is not None:
            # Set on the instance, not an attribute of the model class.
            data.element_identifier = element_identifier  # type: ignore[attr-defined]
    return data


def filter_output(tool, output, incoming, input_extensions: Mapping[int, str] | None = None):
    """Whether the job doesn't create ``output``.

    ``input_extensions`` are the extensions the tool reads inputs as, by dataset id, when it isn't their own.
    """
    if not output.filters:
        return False
    if input_extensions:
        incoming = _filter_inputs(incoming, input_extensions)
    for filter in output.filters:
        try:
            if not eval(filter.text.strip(), globals(), incoming):
                return True  # do not create this dataset
        except Exception as e:
            log.debug(f"Tool {tool.id} output {output.name}: dataset output filter ({filter.text}) failed: {e}")
    return False


def on_text_for_names(names: list[str] | None, prefix: str | None = None) -> str:
    if names is None or len(names) == 0:
        return ""

    # Build name for output datasets based on tool name and input names
    on_text = ""
    if len(names) == 1:
        on_text = f"{names[0]}"
    elif len(names) == 2:
        on_text = f"{names[0]} and {names[1]}"
    elif len(names) == 3:
        on_text = f"{names[0]}, {names[1]}, and {names[2]}"
    else:
        on_text = f"{names[0]}, {names[1]}, and others"

    if prefix:
        on_text = f"{prefix} {on_text}"

    return on_text


def on_text_for_numeric_ids(ids: list[int] | None, prefix: str | None = None) -> str:
    if ids is None or len(ids) == 0:
        return ""
    # ids may contain duplicates... this is because the first value in
    # multiple input dataset parameters will appear twice once as param_name
    # and once as param_name1.
    groups = []
    unique_ids = sorted(set(ids))
    for group_it in consecutive_groups(unique_ids):
        group = list(group_it)
        if len(group) == 1:
            groups.append(str(group[0]))
        elif len(group) == 2:
            groups.extend([str(group[0]), str(group[1])])
        else:
            groups.append(f"{group[0]}-{group[-1]}")

    return on_text_for_names(groups, prefix)


def on_text_for_dataset_and_collections(
    dataset_hids: list[int] | None = None,
    collection_hids: list[int] | None = None,
    element_ids: list[str] | None = None,
) -> str:

    on_text = []
    if on_text_datasets := on_text_for_numeric_ids(dataset_hids, "dataset"):
        on_text.append(on_text_datasets)
    if on_text_collection := on_text_for_numeric_ids(collection_hids, "collection"):
        on_text.append(on_text_collection)
    if on_text_elements := on_text_for_names(element_ids):
        on_text.append(on_text_elements)

    if len(on_text) == 0:
        return ""
    elif len(on_text) == 1:
        return on_text[0]
    else:
        return ", ".join(on_text[:-1]) + " and " + on_text[-1]
