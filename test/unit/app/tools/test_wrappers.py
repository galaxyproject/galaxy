import functools
import os
import tempfile
from dataclasses import (
    dataclass,
    field,
)
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from galaxy import model
from galaxy.datatypes.data import (
    Directory,
    Text,
    ZarrDirectory,
)
from galaxy.datatypes.metadata import MetadataSpecCollection
from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.job_execution.compute_environment import ComputeEnvironment
from galaxy.job_execution.datasets import DatasetPath
from galaxy.model import DatasetInstance
from galaxy.tools.parameters.basic import (
    BooleanToolParameter,
    DrillDownSelectToolParameter,
    FloatToolParameter,
    IntegerToolParameter,
    SelectToolParameter,
    TextToolParameter,
    ToolParameter,
)
from galaxy.tools.parameters.wrapped_json import data_collection_input_to_path
from galaxy.tools.wrappers import (
    DatasetCollectionWrapper,
    DatasetFilenameWrapper,
    DatasetListWrapper,
    InputValueWrapper,
    RawObjectWrapper,
    SelectToolParameterWrapper,
)
from galaxy.util import XML
from galaxy.util.template import fill_template


def with_mock_tool(func):
    def call():
        test_directory = tempfile.mkdtemp()
        app = MockApp(test_directory)
        tool = MockTool(app)
        return func(tool)

    call.__name__ = func.__name__
    return call


def selectwrapper(tool, value, multiple=False, optional=False):
    optional = 'optional="true"' if optional else ""
    multiple = 'multiple="true"' if multiple else ""
    xml = XML(f"""<param name="blah" type="select" {multiple} {optional}>
        <option value="x">I am X</option>
        <option value="y" selected="true">I am Y</option>
        <option value="z">I am Z</option>
    </param>""")
    parameter = SelectToolParameter(tool, xml)
    return SelectToolParameterWrapper(parameter, value)


@with_mock_tool
def test_select_wrapper_simple_options(tool):
    wrapper = selectwrapper(tool, "x")
    assert wrapper.name == "blah"
    assert str(wrapper) == "x"
    assert wrapper.value_label == "I am X"
    wrapper = selectwrapper(tool, None, optional=True)
    assert str(wrapper) == "None"
    assert wrapper == ""
    assert wrapper == "None"


@with_mock_tool
def test_select_wrapper_multiple_options(tool):
    wrapper = selectwrapper(tool, ["x"], multiple=True)
    assert wrapper.name == "blah"
    assert str(wrapper) == "x"
    assert "x" in wrapper
    wrapper = selectwrapper(tool, ["x", "z"], multiple=True)
    assert str(wrapper) == "x,z"
    assert "x" in wrapper
    wrapper = selectwrapper(tool, [], multiple=True)
    assert str(wrapper) == "None"
    assert wrapper == ""
    assert wrapper == "None"
    assert "x" not in wrapper


@with_mock_tool
def test_select_wrapper_with_drilldown(tool):
    parameter = _drilldown_parameter(tool)
    wrapper = SelectToolParameterWrapper(parameter, ["option3"])
    assert str(wrapper) == "option3", str(wrapper)


@with_mock_tool
def test_select_wrapper_option_file(tool):
    parameter = _setup_blast_tool(tool)
    wrapper = SelectToolParameterWrapper(parameter, "val2")
    assert str(wrapper) == "val2"
    assert wrapper.fields.name == "name2"
    assert wrapper.fields.path == "path2"


@with_mock_tool
def test_select_wrapper_multiple(tool):
    parameter = _setup_blast_tool(tool, multiple=True)
    wrapper = SelectToolParameterWrapper(parameter, ["val1", "val2"])
    assert str(wrapper) == "val1,val2"
    assert wrapper.fields.name == "name1,name2"


@with_mock_tool
def test_select_wrapper_with_path_rewritting(tool):
    parameter = _setup_blast_tool(tool, multiple=True)
    compute_environment = cast(ComputeEnvironment, MockComputeEnvironment(None))
    wrapper = SelectToolParameterWrapper(
        parameter, ["val1", "val2"], other_values={}, compute_environment=compute_environment
    )
    assert wrapper.fields.path == "Rewrite<path1>,Rewrite<path2>"


def test_raw_object_wrapper():
    obj = Mock(x=4)
    wrapper = RawObjectWrapper(obj)
    assert wrapper.x == 4
    assert wrapper

    false_wrapper = RawObjectWrapper(False)
    assert not false_wrapper


def valuewrapper(tool, value, paramtype, optional=False):
    parameter: ToolParameter
    if paramtype == "integer":
        optional = 'optional="true"' if optional else 'value="10"'
        parameter = IntegerToolParameter(tool, XML(f'<param name="blah" type="integer" {optional} min="0" />'))
    elif paramtype == "text":
        optional = 'optional="true"' if optional else 'value="foo"'
        parameter = TextToolParameter(tool, XML(f'<param name="blah" type="text" {optional}/>'))
    elif paramtype == "float":
        optional = 'optional="true"' if optional else 'value="10.0"'
        parameter = FloatToolParameter(tool, XML(f'<param name="blah" type="float" {optional}/>'))
    elif paramtype == "boolean":
        optional = 'optional="true"' if optional else 'value=""'
        parameter = BooleanToolParameter(
            tool, XML(f'<param name="blah" type="boolean" truevalue="truevalue" falsevalue="falsevalue" {optional}/>')
        )
    return InputValueWrapper(parameter, value)


@with_mock_tool
def test_input_value_wrapper_comparison(tool):
    wrapper = valuewrapper(tool, 5, "integer")
    assert str(wrapper) == "5"
    assert int(wrapper) == 5
    assert wrapper != "5"
    assert wrapper == 5
    assert wrapper == 5.0
    assert wrapper > 2
    assert wrapper < 10
    assert wrapper < 5.1
    wrapper = valuewrapper(tool, True, "boolean")
    assert bool(wrapper) is True, wrapper
    assert str(wrapper) == "truevalue"
    assert wrapper == "truevalue"
    assert wrapper == "true"
    wrapper = valuewrapper(tool, False, "boolean")
    assert bool(wrapper) is False, wrapper
    assert str(wrapper) == "falsevalue"
    assert wrapper == "falsevalue"
    assert wrapper == "false"


@with_mock_tool
def test_input_value_wrapper_comparison_optional(tool):
    wrapper = valuewrapper(tool, None, "integer", optional=True)
    assert not wrapper
    with pytest.raises(ValueError):
        int(wrapper)
    assert str(wrapper) == ""
    assert wrapper == ""  # for backward-compatibility
    wrapper = valuewrapper(tool, 0, "integer", optional=True)
    assert wrapper == 0
    assert int(wrapper) == 0
    assert str(wrapper)
    assert (
        wrapper != ""
    )  # for backward-compatibility, the correct way to check if an optional integer param is not empty is to use str(wrapper)
    wrapper = valuewrapper(tool, None, "integer", optional=True)
    assert wrapper != 1
    assert str(wrapper) == ""
    assert wrapper == None  # noqa: E711
    wrapper = valuewrapper(tool, None, "boolean", optional=True)
    assert bool(wrapper) is False, wrapper
    assert str(wrapper) == "falsevalue"


@with_mock_tool
def test_input_value_wrapper_input_value_wrapper_comparison(tool):
    wrapper = valuewrapper(tool, 5, "integer")
    assert str(wrapper) == valuewrapper(tool, "5", "text")
    assert int(wrapper) == valuewrapper(tool, "5", "integer")
    assert wrapper != valuewrapper(tool, "5", "text")
    assert wrapper == valuewrapper(tool, "5", "integer")
    assert wrapper == valuewrapper(tool, "5", "float")
    assert wrapper > valuewrapper(tool, "2", "integer")
    assert wrapper < valuewrapper(tool, "10", "integer")
    assert wrapper < valuewrapper(tool, "5.1", "float")


def test_dataset_wrapper():
    dataset = cast(DatasetInstance, MockDataset())
    wrapper = DatasetFilenameWrapper(dataset)
    assert str(wrapper) == MOCK_DATASET_PATH
    assert wrapper.file_name == MOCK_DATASET_PATH

    assert wrapper.ext == MOCK_DATASET_EXT


def test_dataset_wrappers_read_inputs_as_given_before_the_job_has_a_compute_environment(sample_datatypes_registry):
    # As when the job is created, for decrypted inputs read in their inner format.
    hda = _hda_at("/galaxy/reads.dat", ext="txt")
    hda.dataset.id = 7
    input_extensions = {7: "bam"}
    wrapper = DatasetFilenameWrapper(
        hda, datatypes_registry=_sample_datatypes_registry(), input_extensions=input_extensions
    )
    list_wrapper = DatasetListWrapper(None, [hda], input_extensions=input_extensions)
    assert (wrapper.ext, wrapper.datatype.file_ext, wrapper.is_of_type("bam")) == ("bam", "bam", True)
    assert [element.ext for element in list_wrapper] == ["bam"]


@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        ("Plain HDA", "Plain_HDA"),
        ("../sample", "_sample"),
        (".sample", "sample"),
        ("---", "_"),
        ("CON.txt", "_CON.txt"),
    ],
)
def test_dataset_wrapper_safe_element_identifier(identifier, expected):
    dataset = cast(DatasetInstance, MockDataset())
    wrapper = DatasetFilenameWrapper(dataset, identifier=identifier)
    assert wrapper.safe_element_identifier == expected


def test_dataset_wrapper_safe_element_identifier_reserves_extension_length():
    dataset = cast(DatasetInstance, MockDataset())
    wrapper = DatasetFilenameWrapper(dataset, identifier="a" * 255)
    filename = f"{wrapper.safe_element_identifier}.{wrapper.file_ext}"
    assert len(filename) == 255


def test_collection_wrapper_safe_element_identifier():
    wrapper = object.__new__(DatasetCollectionWrapper)
    wrapper.name = ".sample"
    assert wrapper.safe_element_identifier == "sample"
    wrapper.name = None
    assert wrapper.safe_element_identifier is None


def test_dataset_wrapper_false_path():
    dataset = cast(DatasetInstance, MockDataset())
    new_path = "/new/path/dataset_123.dat"
    wrapper = DatasetFilenameWrapper(
        dataset, compute_environment=cast(ComputeEnvironment, MockComputeEnvironment(false_path=new_path))
    )
    assert str(wrapper) == new_path
    assert wrapper.file_name == new_path


class MockComputeEnvironment:
    def __init__(self, false_path, false_extra_files_path=None):
        self.false_path = false_path
        self.false_extra_files_path = false_extra_files_path

    def input_path_rewrite(self, dataset):
        return self.false_path

    def input_extra_files_rewrite(self, dataset):
        return self.false_extra_files_path

    def output_path_rewrite(self, dataset):
        return self.false_path

    def output_extra_files_rewrite(self, dataset):
        return self.false_extra_files_path

    def unstructured_path_rewrite(self, path):
        return f"Rewrite<{path}>"


def test_dataset_false_extra_files_path():
    dataset = cast(DatasetInstance, MockDataset())

    wrapper = DatasetFilenameWrapper(dataset)
    assert wrapper.extra_files_path == MOCK_DATASET_EXTRA_FILES_PATH

    new_path = "/new/path/dataset_123.dat"
    dataset_path = DatasetPath(123, MOCK_DATASET_PATH, false_path=new_path)
    wrapper = DatasetFilenameWrapper(
        dataset,
        compute_environment=cast(
            ComputeEnvironment, MockComputeEnvironment(dataset_path, MOCK_DATASET_EXTRA_FILES_PATH)
        ),
    )
    # Setting false_path is not enough to override
    assert wrapper.extra_files_path == MOCK_DATASET_EXTRA_FILES_PATH

    new_files_path = "/new/path/dataset_123_files"
    wrapper = DatasetFilenameWrapper(
        dataset,
        compute_environment=cast(
            ComputeEnvironment, MockComputeEnvironment(false_path=new_path, false_extra_files_path=new_files_path)
        ),
    )
    assert wrapper.extra_files_path == new_files_path


def _dataset_of_type(datatype, has_deferred_data=False):
    dataset = MockDataset()
    dataset.datatype = datatype
    dataset.has_deferred_data = has_deferred_data
    return cast(DatasetInstance, dataset)


REWRITING_COMPUTE_ENVIRONMENT = cast(
    ComputeEnvironment,
    MockComputeEnvironment(
        false_path="/job/inputs/dataset_123.dat", false_extra_files_path="/job/inputs/dataset_123_files"
    ),
)


def test_dataset_path_of_a_file():
    wrapper = DatasetFilenameWrapper(_dataset_of_type(Text()), compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    assert wrapper.path == "/job/inputs/dataset_123.dat"


def test_dataset_path_of_a_directory_datatype():
    wrapper = DatasetFilenameWrapper(_dataset_of_type(Directory()), compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    assert wrapper.path == "/job/inputs/dataset_123_files"


def test_dataset_path_of_a_zarr_store_in_a_recorded_wrapper_folder():
    # Zarr datasets created before stores were moved to the root keep them in a subfolder.
    dataset = _dataset_of_type(ZarrDirectory())
    dataset.metadata = SimpleNamespace(store_root="wrapped.zarr")
    wrapper = DatasetFilenameWrapper(dataset, compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    assert wrapper.path == "/job/inputs/dataset_123_files/wrapped.zarr"


def test_dataset_path_registers_the_extra_files_for_staging():
    # Pulsar stages the extra files of every dataset whose extra files path was rewritten, so
    # $input.path must go through input_extra_files_rewrite rather than build the path itself.
    compute_environment = Mock(wraps=MockComputeEnvironment(false_path=None, false_extra_files_path="/remote/files"))
    wrapper = DatasetFilenameWrapper(
        _dataset_of_type(Directory()), compute_environment=cast(ComputeEnvironment, compute_environment)
    )
    assert wrapper.path == "/remote/files"
    compute_environment.input_extra_files_rewrite.assert_called_once()


def test_dataset_path_of_a_directory_output():
    wrapper = DatasetFilenameWrapper(_dataset_of_type(Directory()), io_type="output")
    assert wrapper.path == MOCK_DATASET_EXTRA_FILES_PATH


def test_dataset_path_of_a_directory_output_ignores_a_copied_store_root():
    # metadata_source="input" copies store_root from an older input, but new outputs have their content at the root.
    dataset = _dataset_of_type(ZarrDirectory())
    dataset.metadata = SimpleNamespace(store_root="wrapped.zarr")
    compute_environment = MockComputeEnvironment(
        false_path=None, false_extra_files_path="/job/outputs/dataset_123_files"
    )
    wrapper = DatasetFilenameWrapper(
        dataset, compute_environment=cast(ComputeEnvironment, compute_environment), io_type="output"
    )
    assert wrapper.path == "/job/outputs/dataset_123_files"


def test_dataset_path_of_a_zarr_store_in_a_folder_named_with_spaces():
    dataset = _dataset_of_type(ZarrDirectory())
    dataset.metadata = SimpleNamespace(store_root="my store (1).zarr")
    wrapper = DatasetFilenameWrapper(dataset, compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    assert wrapper.path == "/job/inputs/dataset_123_files/my store (1).zarr"


def test_dataset_path_rejects_a_store_root_with_shell_syntax():
    dataset = _dataset_of_type(ZarrDirectory())
    dataset.metadata = SimpleNamespace(store_root="a';touch pwned;'.zarr")
    wrapper = DatasetFilenameWrapper(dataset, compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    with pytest.raises(ValueError, match="cannot be passed to a tool"):
        _ = wrapper.path


def test_dataset_path_of_a_deferred_dataset_is_an_error():
    wrapper = DatasetFilenameWrapper(_dataset_of_type(Directory(), has_deferred_data=True))
    with pytest.raises(ValueError, match="is_deferred"):
        _ = wrapper.path


def test_dataset_path_of_a_missing_optional_input_is_an_error():
    # An empty value would turn '$input.path'/sub into an absolute path.
    registry = Mock()
    registry.get_datatype_by_extension.return_value = Text()
    wrapper = DatasetFilenameWrapper(None, datatypes_registry=registry)
    with pytest.raises(ValueError, match="not set"):
        _ = wrapper.path


def test_dataset_path_store_root_error_reaches_the_command_line_template():
    dataset = _dataset_of_type(ZarrDirectory())
    dataset.metadata = SimpleNamespace(store_root="a';touch pwned;'.zarr")
    wrapper = DatasetFilenameWrapper(dataset, compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    with pytest.raises(ValueError, match="cannot be passed to a tool"):
        fill_template("ls '$input.path'", context={"input": wrapper})


def test_dataset_path_rejects_a_store_root_that_runs_a_command_when_unquoted():
    dataset = _dataset_of_type(ZarrDirectory())
    dataset.metadata = SimpleNamespace(store_root="a;id;.zarr")
    wrapper = DatasetFilenameWrapper(dataset, compute_environment=REWRITING_COMPUTE_ENVIRONMENT)
    with pytest.raises(ValueError, match="cannot be passed to a tool"):
        fill_template("cp -r $input.path/. out", context={"input": wrapper})


def test_dataset_path_error_reaches_the_command_line_template():
    dataset = _dataset_of_type(Directory(), has_deferred_data=True)
    cast(MockDataset, dataset).deferred_source_uri = "https://example.org/store.zarr"
    wrapper = DatasetFilenameWrapper(dataset)
    with pytest.raises(ValueError, match="is_deferred"):
        fill_template("cat '$input.path'", context={"input": wrapper})
    # The documented guard keeps the template working.
    template = "#if $input.is_deferred\n$input\n#else\n$input.path\n#end if"
    assert fill_template(template, context={"input": wrapper}).strip() == "https://example.org/store.zarr"


@functools.cache
def _sample_datatypes_registry():
    return example_datatype_registry_for_sample()


@pytest.fixture
def sample_datatypes_registry():
    model.set_datatypes_registry(_sample_datatypes_registry())


def _hda_at(path, ext="bam", metadata_files=()):
    hda = model.HistoryDatasetAssociation(extension=ext, dataset=model.Dataset(external_filename=path))
    # Metadata files live in the object store, which these tests don't have.
    files = [
        (file_ext, f"{file_ext}_index", cast(model.MetadataFile, SimpleNamespace(get_file_name=lambda path=path: path)))
        for file_ext, path in metadata_files
    ]
    hda.get_metadata_files_and_extensions = lambda: list(files)  # type: ignore[method-assign]
    return hda


def _list_paired_wrapper(compute_environment=None):
    pair = model.DatasetCollection(collection_type="paired")
    forward = _hda_at("/galaxy/forward.dat", metadata_files=[("bai", "/galaxy/forward_bai.dat")])
    reverse = _hda_at("/galaxy/reverse.dat", ext="txt")
    model.DatasetCollectionElement(collection=pair, element=forward, element_identifier="forward", element_index=0)
    model.DatasetCollectionElement(collection=pair, element=reverse, element_identifier="reverse", element_index=1)
    samples = model.DatasetCollection(collection_type="list:paired")
    model.DatasetCollectionElement(collection=samples, element=pair, element_identifier="sample1", element_index=0)
    return _input1_wrapper(samples, compute_environment)


def _list_wrapper(*elements):
    """Wrap a ``list`` of BAM datasets given as ``(element identifier, path)`` pairs."""
    samples = model.DatasetCollection(collection_type="list")
    for index, (identifier, path) in enumerate(elements):
        model.DatasetCollectionElement(
            collection=samples, element=_hda_at(path), element_identifier=identifier, element_index=index
        )
    return _input1_wrapper(samples)


def _input1_wrapper(collection, compute_environment=None):
    hdca = model.HistoryDatasetCollectionAssociation(collection=collection, name="input1")
    return DatasetCollectionWrapper(
        None,
        hdca,
        datatypes_registry=_sample_datatypes_registry(),
        compute_environment=compute_environment,
    )


def test_collection_wrapper_path_accessors():
    wrapper = _list_paired_wrapper()
    assert wrapper.all_paths == ["/galaxy/forward.dat", "/galaxy/reverse.dat"]
    assert wrapper.all_paths == [str(element) for element in wrapper.sample1]
    assert data_collection_input_to_path(wrapper) == wrapper.all_paths
    assert wrapper.all_metadata_files == [[("bai", "/galaxy/forward_bai.dat")], []]
    identifiers = [list(i) for i, *_ in wrapper.element_identifiers_extensions_paths_and_metadata_files]
    assert identifiers == [["sample1", "forward"], ["sample1", "reverse"]]
    serialized = wrapper.serialize()
    assert [list(s.pop("element_identifier")) for s in serialized] == identifiers
    assert serialized == [
        {
            "ext": "bam",
            "staging_path": "sample1/forward.bam",
            "source_path": "/galaxy/forward.dat",
            "metadata_files": [{"staging_path": "sample1/forward.bam.bai", "source_path": "/galaxy/forward_bai.dat"}],
        },
        {
            "ext": "txt",
            "staging_path": "sample1/reverse.txt",
            "source_path": "/galaxy/reverse.dat",
            "metadata_files": [],
        },
    ]


def test_collection_wrapper_path_accessors_without_a_collection():
    wrapper = DatasetCollectionWrapper(None, None, datatypes_registry=_sample_datatypes_registry())
    assert wrapper.all_paths == []
    assert wrapper.all_metadata_files == []
    assert wrapper.serialize() == []


def test_collection_wrapper_path_accessors_keep_elements_with_repeated_identifiers():
    wrapper = _list_wrapper(("sample", "/galaxy/first.dat"), ("sample", "/galaxy/second.dat"))
    assert wrapper.all_paths == ["/galaxy/first.dat", "/galaxy/second.dat"]
    assert [s["source_path"] for s in wrapper.serialize()] == wrapper.all_paths


def test_collection_wrapper_staging_paths_with_the_collection_name():
    wrapper = _list_wrapper(("sample1", "/galaxy/s1.dat"))
    assert wrapper.get_all_staging_paths(include_collection_name=True) == ["input1/sample1.bam"]
    assert [s["staging_path"] for s in wrapper.serialize(include_collection_name=True)] == ["input1/sample1.bam"]


def test_dataset_wrapper_metadata_file_accessors(sample_datatypes_registry):
    dataset = _hda_at("/galaxy/single.dat", metadata_files=[("bai", "/galaxy/single_bai.dat")])
    wrapper = DatasetFilenameWrapper(dataset, identifier="single")
    assert wrapper.all_metadata_files == [("bai", "/galaxy/single_bai.dat")]
    serialized = wrapper.serialize()
    assert serialized["source_path"] == "/galaxy/single.dat"
    assert serialized["metadata_files"] == [{"staging_path": "single.bam.bai", "source_path": "/galaxy/single_bai.dat"}]


@dataclass
class StagingComputeEnvironment:
    """Stages every input and metadata file into ``/job/inputs``, as Pulsar does with ``rewrite_parameters``.

    Pulsar transfers each metadata file it is asked to rewrite, so ``metadata_rewrites`` records them.
    """

    metadata_rewrites: list[str] = field(default_factory=list)
    # Extensions the tool sees instead of the dataset's own, by file name, as for decrypted inputs.
    extension_rewrites: dict[str, str] = field(default_factory=dict)

    def input_path_rewrite(self, dataset):
        return f"/job/inputs/{os.path.basename(dataset.get_file_name())}"

    def input_extension_rewrite(self, dataset):
        return self.extension_rewrites.get(os.path.basename(dataset.get_file_name()))

    def input_metadata_files_rewrite(self, dataset):
        return None

    def input_metadata_rewrite(self, dataset, metadata_name, metadata_file):
        metadata_value = metadata_file.get_file_name()
        self.metadata_rewrites.append(metadata_value)
        return f"/job/inputs/metadata_{os.path.basename(metadata_value)}"

    def output_path_rewrite(self, dataset):
        return f"/job/outputs/{os.path.basename(dataset.get_file_name())}"


def test_collection_wrapper_path_accessors_follow_compute_environment():
    compute_environment = StagingComputeEnvironment()
    wrapper = _list_paired_wrapper(cast(ComputeEnvironment, compute_environment))
    assert wrapper.all_paths == ["/job/inputs/forward.dat", "/job/inputs/reverse.dat"]
    assert wrapper.all_paths == [str(element) for element in wrapper.sample1]
    assert data_collection_input_to_path(wrapper) == wrapper.all_paths
    assert wrapper.get_all_staging_paths() == ["sample1/forward.bam", "sample1/reverse.txt"]
    # Paths-only accessors must not ask for metadata files a tool never reads.
    assert compute_environment.metadata_rewrites == []
    assert wrapper.all_metadata_files == [[("bai", "/job/inputs/metadata_forward_bai.dat")], []]
    serialized = wrapper.serialize()
    assert [s["source_path"] for s in serialized] == wrapper.all_paths
    assert serialized[0]["metadata_files"] == [
        {"staging_path": "sample1/forward.bam.bai", "source_path": "/job/inputs/metadata_forward_bai.dat"}
    ]


def test_collection_wrapper_staging_uses_the_extension_the_tool_sees():
    compute_environment = StagingComputeEnvironment(extension_rewrites={"reverse.dat": "tabular"})
    wrapper = _list_paired_wrapper(cast(ComputeEnvironment, compute_environment))
    assert wrapper.sample1.reverse.ext == "tabular"
    assert wrapper.get_all_staging_paths() == ["sample1/forward.bam", "sample1/reverse.tabular"]
    assert [s["ext"] for s in wrapper.serialize()] == ["bam", "tabular"]


def test_dataset_wrapper_datatype_is_the_one_the_tool_reads(sample_datatypes_registry):
    # As for decrypted inputs, read in their inner format.
    compute_environment = StagingComputeEnvironment(extension_rewrites={"input.dat": "tabular"})
    wrapper = DatasetFilenameWrapper(
        _hda_at("/galaxy/input.dat", ext="bam"),
        compute_environment=cast(ComputeEnvironment, compute_environment),
        datatypes_registry=_sample_datatypes_registry(),
    )
    assert wrapper.datatype.file_ext == "tabular"
    assert wrapper.is_of_type("tabular")
    assert not wrapper.is_of_type("bam")


def test_output_dataset_wrapper_metadata_files_are_not_staged():
    compute_environment = StagingComputeEnvironment()
    dataset = _hda_at("/galaxy/out.dat", metadata_files=[("bai", "/galaxy/out_bai.dat")])
    wrapper = DatasetFilenameWrapper(
        dataset, compute_environment=cast(ComputeEnvironment, compute_environment), io_type="output"
    )
    assert wrapper.all_metadata_files == [("bai", "/galaxy/out_bai.dat")]
    assert compute_environment.metadata_rewrites == []


def test_collection_wrapper_metadata_files_are_loaded_and_rewritten_once():
    compute_environment = StagingComputeEnvironment()
    wrapper = _list_paired_wrapper(cast(ComputeEnvironment, compute_environment))
    forward = wrapper.sample1.forward
    forward.unsanitized.get_metadata_files_and_extensions = Mock(
        wraps=forward.unsanitized.get_metadata_files_and_extensions
    )
    # Path-only accessors don't load metadata files at all.
    assert len(wrapper.all_paths) == len(wrapper.get_all_staging_paths(include_collection_name=True)) == 2
    assert forward.unsanitized.get_metadata_files_and_extensions.call_count == 0
    rewritten = [("bai", "/job/inputs/metadata_forward_bai.dat")]
    for _ in range(3):
        assert wrapper.all_metadata_files == [rewritten, []]
        assert wrapper.element_identifiers_extensions_paths_and_metadata_files[0][3] == rewritten
        assert wrapper.serialize()[0]["metadata_files"][0]["source_path"] == rewritten[0][1]
    # Each access would otherwise query every metadata file again, which adds up over a large collection.
    assert forward.unsanitized.get_metadata_files_and_extensions.call_count == 1
    assert compute_environment.metadata_rewrites == ["/galaxy/forward_bai.dat"]
    # A template changing the list it got doesn't change what later accessors return.
    forward.all_metadata_files.pop()
    assert forward.all_metadata_files == rewritten


def test_collection_wrapper_paths_are_computed_once():
    wrapper = _list_paired_wrapper()
    forward = wrapper.sample1.forward
    forward._path_or_uri = Mock(wraps=forward._path_or_uri)
    # A template indexing the accessors in a loop asks for them once per element.
    for _ in range(3):
        assert wrapper.all_paths == ["/galaxy/forward.dat", "/galaxy/reverse.dat"]
        assert wrapper.element_identifiers_extensions_paths_and_metadata_files[0][2] == "/galaxy/forward.dat"
        assert wrapper.serialize()[0]["source_path"] == "/galaxy/forward.dat"
    assert forward._path_or_uri.call_count == 1
    # A template changing the list it got doesn't change what later accessors return.
    wrapper.all_paths.pop()
    assert len(wrapper.all_paths) == 2


def _drilldown_parameter(tool):
    xml = XML("""<param name="some_name" type="drill_down" display="checkbox" hierarchy="recurse" multiple="true">
        <options>
            <option name="Heading 1" value="heading1">
                <option name="Option 1" value="option1"/>
                <option name="Option 2" value="option2"/>
                <option name="Heading 1" value="heading1">
                    <option name="Option 3" value="option3"/>
                    <option name="Option 4" value="option4"/>
               </option>
            </option>
           <option name="Option 5" value="option5"/>
      </options>
    </param>""")
    parameter = DrillDownSelectToolParameter(tool, xml)
    return parameter


def _setup_blast_tool(tool, multiple=False):
    tool.app.write_test_tool_data("blastdb.loc", "val1\tname1\tpath1\nval2\tname2\tpath2\n")
    xml = XML(f"""<param name="database" type="select" label="Nucleotide BLAST database" multiple="{multiple}">
        <options from_file="blastdb.loc">
            <column name="value" index="0"/>
            <column name="name" index="1"/>
            <column name="path" index="2"/>
        </options>
    </param>""")
    parameter = SelectToolParameter(tool, xml)
    return parameter


MOCK_DATASET_PATH = "/galaxy/database/files/001/dataset_123.dat"
MOCK_DATASET_EXTRA_FILES_PATH = "/galaxy/database/files/001/dataset_123.dat"
MOCK_DATASET_EXT = "bam"


class MockDataset:
    def __init__(self):
        self.metadata = MetadataSpecCollection({})
        self.extra_files_path = MOCK_DATASET_EXTRA_FILES_PATH
        self.ext = MOCK_DATASET_EXT
        self.extension = MOCK_DATASET_EXT
        self.datatype = Mock(file_ext_export_alias=MOCK_DATASET_EXT)
        self.tags = []
        self.has_deferred_data = False
        self.deferred_source_uri: str | None = None
        self.id = 123

    def get_file_name(self, sync_cache=True, auth=None):
        return MOCK_DATASET_PATH


class MockTool:
    def __init__(self, app):
        self.app = app
        self.options = Mock(sanitize=False)
        self.profile = 23.0


class MockApp:
    def __init__(self, test_directory):
        self.config = Mock(tool_data_path=test_directory)

    def write_test_tool_data(self, name, contents):
        path = os.path.join(self.config.tool_data_path, name)
        open(path, "w").write(contents)
