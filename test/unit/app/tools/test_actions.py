import string
from contextlib import contextmanager
from typing import (
    Any,
    cast,
)
from unittest.mock import patch

import pytest
from sqlalchemy import update

from galaxy import model
from galaxy.app_unittest_utils import tools_support
from galaxy.exceptions import (
    RequestParameterInvalidException,
    ToolInputsNotReadyException,
    UserActivationRequiredException,
)
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.objectstore import BaseObjectStore
from galaxy.tool_util.parser.output_objects import ToolOutput
from galaxy.tool_util.parser.xml import parse_change_format
from galaxy.tools import (
    load_tool_action_class,
    tool_produces_real_jobs,
)
from galaxy.tools.actions import (
    DefaultToolAction,
    determine_output_format,
)
from galaxy.tools.execution_helpers import (
    on_text_for_dataset_and_collections,
    on_text_for_numeric_ids,
)
from galaxy.util import XML
from galaxy.util.unittest import TestCase
from galaxy.workflow.scheduling_dependencies import input_readiness_dependencies

# I cannot think of a saner way to test if data is being wrapped than use a
# data param in the output label - though you would probably never want to do
# this.
DATA_IN_LABEL_TOOL_CONTENTS = """<tool id="test_tool" name="Test Tool">
    <command>echo "$param1" &lt; $out1</command>
    <inputs>
        <repeat name="repeat1" label="The Repeat">
            <param type="data" name="param1" value="" />
        </repeat>
    </inputs>
    <outputs>
        <data name="out1" format="data" label="Output (${repeat1[0].param1})" />
    </outputs>
</tool>
"""

# Tool with two outputs - used to verify all datasets within same job get same
# object store id.
TWO_OUTPUTS = """<tool id="test_tool" name="Test Tool">
    <command>echo "$param1" &lt; $out1</command>
    <inputs>
        <param type="text" name="param1" value="" />
    </inputs>
    <outputs>
        <data name="out1" format="data" label="Output ($param1)" />
        <data name="out2" format="data" label="Output 2 ($param1)" />
    </outputs>
</tool>
"""

# Tool with a multiple="true" data parameter – used to test on_string handling for collections.
MULTIPLE_DATA_TOOL = """<tool id="test_tool" name="Test Tool" version="1.0" profile="26.1">
    <command>cat "$param1" &lt; $out1</command>
    <inputs>
        <param type="data" format="tabular" name="param1" multiple="true" value="" />
    </inputs>
    <outputs>
        <data name="out1" format="data" />
    </outputs>
</tool>
"""

# Each output is filtered on the datatype of an input, like tools with a compressed and an uncompressed output.
# The collection input makes the tool wait for unresolved datatypes.
FILTER_ON_INPUT_EXT = """<tool id="test_tool" name="Test Tool">
    <command>cp "$param1" "$out_txt"</command>
    <inputs>
        <param type="data" name="param1" format="txt" />
        <param type="data_collection" name="param2" collection_type="list" format="txt" />
    </inputs>
    <outputs>
        <data name="out_tabular" format="tabular">
            <filter>param1.ext == 'tabular'</filter>
        </data>
        <data name="out_txt" format="txt">
            <filter>param1.ext != 'tabular'</filter>
        </data>
    </outputs>
</tool>
"""


def test_load_tool_action_class_validates_configured_class():
    action_class = load_tool_action_class("galaxy.tools.actions", "DefaultToolAction")

    assert action_class is DefaultToolAction
    assert tool_produces_real_jobs("default", ("galaxy.tools.actions", "DefaultToolAction")) is True


def test_load_tool_action_class_rejects_missing_class():
    with pytest.raises(AttributeError, match="has no class 'MissingToolAction'"):
        load_tool_action_class("galaxy.tools.actions", "MissingToolAction")


def test_load_tool_action_class_rejects_non_action_class():
    with pytest.raises(TypeError, match="is not a ToolAction subclass"):
        load_tool_action_class("json", "JSONDecoder")


def test_on_text_for_numeric_ids():
    def assert_on_text_is(expected, hids):
        on_text = on_text_for_numeric_ids(hids, "dataset")
        assert on_text == expected, f"Wrong on text value {on_text}, expected {expected}"

    assert_on_text_is("dataset 1", [1])
    assert_on_text_is("dataset 1 and 2", [1, 2])
    assert_on_text_is("dataset 1-3", [1, 2, 3])
    assert_on_text_is("dataset 1-4", [1, 2, 3, 4])
    assert_on_text_is("dataset 1, 3, and 4", [1, 3, 4])
    assert_on_text_is("dataset 1-3 and 5-7", [1, 2, 3, 5, 6, 7])
    assert_on_text_is("dataset 1-3, 5-7, and 9-11", [1, 2, 3, 5, 6, 7, 9, 10, 11])

    assert_on_text_is("dataset 1-3, 5, and 9", [1, 2, 3, 5, 9])

    assert_on_text_is("dataset 1, 2, and others", [1, 2, 4, 5])
    assert_on_text_is("dataset 1, 2, and 4-6", [1, 2, 4, 5, 6])

    assert_on_text_is("dataset 1 and 2", [1, 1, 2])


def test_on_text_for_dataset_and_collections():
    def assert_on_text_is(expected, dataset_hids, collection_hids, element_ids):
        on_text = on_text_for_dataset_and_collections(dataset_hids, collection_hids, element_ids)
        assert on_text == expected, f"Wrong on text value {on_text}, expected {expected}"

    assert_on_text_is("dataset 1 and collection 4 and 5", [1], [4, 5], None)
    assert_on_text_is("dataset 1 and SampleA and SampleB", [1], None, ["SampleA", "SampleB"])


class TestDefaultToolAction(TestCase, tools_support.UsesTools):
    def test_on_text_multiple_true_collection(self):
        # Create a collection with three datasets
        hdca = model.HistoryDatasetCollectionAssociation()
        hdca.id = 999
        hdca.hid = 55
        collection = model.DatasetCollection()
        hdca.collection = collection
        # add three datasets to the collection
        hda1 = self.__add_dataset()
        hda2 = self.__add_dataset()
        hda3 = self.__add_dataset()
        model.DatasetCollectionElement(collection=collection, element=hda1)
        model.DatasetCollectionElement(collection=collection, element=hda2)
        model.DatasetCollectionElement(collection=collection, element=hda3)
        collection.collection_type = "list"
        self.history.dataset_collections.append(hdca)
        # incoming param with the collection
        incoming = {"param1": hdca}
        job, output = self._simple_execute(contents=MULTIPLE_DATA_TOOL, incoming=incoming)
        assert output["out1"].name == f"Test Tool on collection {hdca.hid}"

    def setUp(self):
        self.setup_app()
        history = model.History()
        self.history = history
        self.trans = MockTrans(self.app, self.history)
        self.app.model.context.add(history)
        session = self.app.model.context
        session.commit()
        self.action = DefaultToolAction()
        self.app.config.len_file_path = "moocow"
        self.app.object_store = cast(BaseObjectStore, MockObjectStore())

    @pytest.mark.parametrize("group_type", ["conditional", "repeat", "section"])
    def test_nested_conversion_receives_root_resource_context(self, group_type: str) -> None:
        source = self.__add_dataset()
        converted = self.__add_dataset()
        dataset_input = '<param name="source" type="data" format="bed"/>'
        resource_context = {"__current_case__": 1, "__job_resource__select": "yes", "processors": 4}
        incoming: dict[str, Any]
        if group_type == "conditional":
            group = (
                '<conditional name="group"><param name="mode" type="select">'
                '<option value="selected">Selected</option></param>'
                f'<when value="selected">{dataset_input}</when></conditional>'
            )
            incoming = {"group": {"__current_case__": 0, "mode": "selected", "source": source}}
        elif group_type == "repeat":
            group = f'<repeat name="group" title="Group">{dataset_input}</repeat>'
            incoming = {"group": [{"__index__": 0, "source": source}]}
        else:
            group = f'<section name="group" title="Group">{dataset_input}</section>'
            incoming = {"group": {"source": source}}
        incoming["__job_resource"] = resource_context
        incoming["__use_cached_job__"] = True
        self._init_tool(
            f'<tool id="nested_conversion" name="Nested conversion" version="1.0">'
            f"<command>echo</command><inputs>{group}</inputs></tool>"
        )
        with (
            patch.object(source, "find_conversion_destination", return_value=(False, "bed", None)),
            patch.object(source, "get_converted_dataset", return_value=converted) as convert,
        ):
            self.action._collect_input_datasets(
                self.tool, incoming, cast(ProvidesHistoryContext, self.trans), self.history, current_user_roles=[]
            )
        context = convert.call_args.kwargs["target_context"]
        assert context["__job_resource"] == resource_context
        assert "__current_case__" not in context
        assert "__index__" not in context
        assert convert.call_args.kwargs["use_cached_job"] is True

    def test_conversion_queued_on_pending_dependency_conversion(self) -> None:
        source = self.__add_dataset(extension="interval")
        converted = {"bgzip": self.__add_dataset(state="queued"), "tabix": self.__add_dataset(state="queued")}
        incoming = {"source": source, "__job_resource": {"__job_resource__select": "yes", "processors": 4}}
        with self.__tabix_converters(source, converted) as convert:
            input_datasets = self.__collect_tabix_input(incoming)

        assert input_datasets["source"] is converted["tabix"]
        bgzip_call, tabix_call = convert.call_args_list
        assert bgzip_call.args[2] == "bgzip"
        assert tabix_call.args[2] == "tabix"
        assert tabix_call.kwargs["deps"] == {"bgzip": converted["bgzip"]}
        for call in (bgzip_call, tabix_call):
            assert call.kwargs["target_context"] is incoming
            assert call.kwargs["history"] is self.history

    def test_conversion_paused_on_failed_dependency_is_requeued(self) -> None:
        source = self.__add_dataset(extension="interval")
        failed_bgzip = self.__add_conversion(source, "bgzip", state="error")
        self.__add_conversion(source, "tabix", state="paused", job_inputs=[failed_bgzip])
        converted = {"bgzip": self.__add_dataset(state="queued"), "tabix": self.__add_dataset(state="queued")}
        with self.__tabix_converters(source, converted) as convert:
            input_datasets = self.__collect_tabix_input({"source": source})

        assert input_datasets["source"] is converted["tabix"]
        assert [call.args[2] for call in convert.call_args_list] == ["bgzip", "tabix"]

    def test_conversion_status_reports_failed_dependency(self) -> None:
        source = self.__add_dataset(extension="interval")
        failed_bgzip = self.__add_conversion(source, "bgzip", state="error")
        self.__add_conversion(source, "tabix", state="paused", job_inputs=[failed_bgzip])
        with self.__tabix_converters(source, {}) as convert:
            message = source.convert_dataset(self.trans, "tabix")

        assert message == {
            "kind": model.Dataset.conversion_messages.ERROR,
            "message": "A dependency (bgzip) was in an error state.",
        }
        convert.assert_not_called()

    def test_conversion_paused_for_other_reasons_is_reused(self) -> None:
        # e.g. paused because the user was over quota; resuming the job completes the conversion
        source = self.__add_dataset(extension="interval")
        bgzip = self.__add_conversion(source, "bgzip", state="ok")
        paused_tabix = self.__add_conversion(source, "tabix", state="paused", job_inputs=[bgzip])
        with self.__tabix_converters(source, {}) as convert:
            input_datasets = self.__collect_tabix_input({"source": source})

        assert input_datasets["source"] is paused_tabix
        convert.assert_not_called()

    @pytest.mark.parametrize("conversion_state", ["new", "queued", "paused"])
    def test_conversion_blocked_on_cancelled_dependency_is_requeued(self, conversion_state: str) -> None:
        source = self.__add_dataset(extension="interval")
        bgzip = self.__add_conversion(source, "bgzip", state="queued")
        assert bgzip.creating_job
        bgzip.creating_job.mark_deleted()
        self.__add_conversion(source, "tabix", state=conversion_state, job_inputs=[bgzip])
        converted = {"bgzip": self.__add_dataset(state="queued"), "tabix": self.__add_dataset(state="queued")}
        with self.__tabix_converters(source, converted) as convert:
            input_datasets = self.__collect_tabix_input({"source": source})
        assert input_datasets["source"] is converted["tabix"]
        assert [call.args[2] for call in convert.call_args_list] == ["bgzip", "tabix"]

    def test_conversion_blocked_on_indirect_cancelled_dependency_is_not_reused(self) -> None:
        source = self.__add_dataset(extension="interval")
        cancelled = self.__add_conversion(source, "cancelled", state="queued")
        assert cancelled.creating_job
        cancelled.creating_job.mark_deleted()
        bgzip = self.__add_conversion(source, "bgzip", state="paused", job_inputs=[cancelled])
        self.__add_conversion(source, "tabix", state="queued", job_inputs=[bgzip])

        assert source.get_converted_files_by_type("tabix") is None
        assert source.get_converted_files_by_type("bgzip") is None

    def test_conversion_paused_on_deleted_input_is_reused(self) -> None:
        source = self.__add_dataset(extension="interval")
        bgzip = self.__add_conversion(source, "bgzip", state="ok")
        bgzip.deleted = True
        paused_tabix = self.__add_conversion(source, "tabix", state="paused", job_inputs=[bgzip])

        assert source.get_converted_files_by_type("tabix") is paused_tabix

    def test_output_created(self):
        _, output = self._simple_execute()
        assert len(output) == 1
        assert "out1" in output

    def test_output_label(self):
        _, output = self._simple_execute()
        assert output["out1"].name == "Output (moo)"

    def test_output_label_data(self):
        hda1 = self.__add_dataset()
        hda2 = self.__add_dataset()
        incoming = {
            "param1": hda1,
            "repeat1": [
                {"param2": hda2},
            ],
        }
        job, output = self._simple_execute(
            tools_support.SIMPLE_CAT_TOOL_CONTENTS,
            incoming,
        )
        assert output["out1"].name == "Test Tool on dataset 1 and 2"

    def test_object_store_ids(self):
        _, output = self._simple_execute(contents=TWO_OUTPUTS)
        assert output["out1"].name == "Output (moo)"
        assert output["out2"].name == "Output 2 (moo)"

    def test_params_wrapped(self):
        hda1 = self.__add_dataset()
        _, output = self._simple_execute(
            contents=DATA_IN_LABEL_TOOL_CONTENTS,
            incoming=dict(repeat1=[dict(param1=hda1)]),
        )
        # Again this is a stupid way to ensure data parameters are wrapped.
        assert output["out1"].name == f"Output ({hda1.dataset.get_file_name()})"

    def test_inactive_user_job_create_failure(self):
        self.trans.user_is_active = False
        try:
            self._simple_execute()
        except UserActivationRequiredException:
            return
        raise AssertionError("Tool execution succeeded for inactive user!")

    @pytest.mark.parametrize("tool_id", ["test_tool", "toolshed.g2.bx.psu.edu/repos/devteam/test_repo/test_tool/0.9"])
    def test_rerun_remap_without_toolbox(self, tool_id: str) -> None:
        self.app.config.track_jobs_in_database = True
        assert self.app.toolbox_or_none is None
        failed_job, dependent_job = self.__add_failed_job(tool_id)
        _, output = self._simple_execute(rerun_remap_job_id=failed_job.id)
        assert dependent_job.input_datasets[0].dataset == output["out1"]
        assert dependent_job.state == model.Job.states.NEW

    def test_rerun_remap_of_other_tool_fails(self):
        self.app.config.track_jobs_in_database = True
        failed_job, dependent_job = self.__add_failed_job("other_tool")
        with pytest.raises(RequestParameterInvalidException, match="does not match rerun tool id"):
            self._simple_execute(rerun_remap_job_id=failed_job.id)
        assert dependent_job.state == model.Job.states.PAUSED

    def test_unresolved_collection_input_not_ready(self):
        hdca_id = self.__add_list(extension="auto", state="running")
        with pytest.raises(ToolInputsNotReadyException):
            self.__execute_filter_on_input_ext(hdca_id)

    def test_datatype_resolved_after_input_was_loaded(self):
        hdca_id = self.__add_list(extension="auto", state="running")
        session = self.app.model.context
        hdca = session.get_one(model.HistoryDatasetCollectionAssociation, hdca_id)
        hdas = hdca.collection.dataset_instances
        assert [hda.extension for hda in hdas] == ["auto", "auto"]
        # The upload job finishes in another session, so the loaded datasets do not change.
        with self.app.model.new_session() as job_session:
            job_session.execute(update(model.HistoryDatasetAssociation).values(extension="tabular"))
            job_session.execute(update(model.Dataset).values(state="ok"))
            job_session.commit()
        assert [hda.extension for hda in hdas] == ["auto", "auto"]
        # The output filters would see the outdated datatype, so this has to wait for the next attempt ...
        with pytest.raises(ToolInputsNotReadyException):
            self.__execute_filter_on_input_ext(hdca_id)
        # ... which uses a new session.
        history_id = self.history.id
        session.remove()
        self.history = self.trans.history = session.get_one(model.History, history_id)
        output = self.__execute_filter_on_input_ext(hdca_id)
        assert list(output) == ["out_tabular"]

    def test_datatype_resolved_after_collection_summary(self):
        hdca_id = self.__add_list(extension="auto", state="running")

        def resolve_then_check(*args, **kwargs):
            # The upload job finishes between the summary read and the readiness check.
            with self.app.model.new_session() as job_session:
                job_session.execute(update(model.HistoryDatasetAssociation).values(extension="tabular"))
                job_session.execute(update(model.Dataset).values(state="ok"))
                job_session.commit()
            return input_readiness_dependencies(*args, **kwargs)

        with patch("galaxy.tools.actions.input_readiness_dependencies", side_effect=resolve_then_check):
            input_datasets = self.__collect_collection_input(hdca_id)
        assert [hda.extension for hda in input_datasets.values()] == ["tabular", "tabular"]

    def test_collection_input_finished_without_resolving_datatype(self):
        hdca_id = self.__add_list(extension="auto", state="ok")
        with pytest.raises(RequestParameterInvalidException, match="Extension 'auto' unknown"):
            self.__collect_collection_input(hdca_id)

    def __collect_collection_input(self, hdca_id):
        self._init_tool(
            '<tool id="collection_input" name="Collection input" version="1.0"><command>echo</command>'
            '<inputs><param name="input" type="data_collection" collection_type="list" format="txt"/></inputs></tool>'
        )
        hdca = self.app.model.context.get_one(model.HistoryDatasetCollectionAssociation, hdca_id)
        input_datasets, _ = self.action._collect_input_datasets(
            self.tool, {"input": hdca}, cast(ProvidesHistoryContext, self.trans), self.history, current_user_roles=[]
        )
        return input_datasets

    def __execute_filter_on_input_ext(self, hdca_id):
        hdca = self.app.model.context.get_one(model.HistoryDatasetCollectionAssociation, hdca_id)
        incoming = {"param1": hdca.collection.elements[0].hda, "param2": hdca}
        _, output = self._simple_execute(contents=FILTER_ON_INPUT_EXT, incoming=incoming)
        return output

    def __add_list(self, extension, state):
        collection = model.DatasetCollection(collection_type="list")
        hdca = model.HistoryDatasetCollectionAssociation(
            history=self.history, collection=collection, name="list", hid=1
        )
        session = self.app.model.context
        session.add(hdca)
        for i in range(2):
            hda = self.__add_dataset(state=state)
            hda.extension = extension
            session.add(
                model.DatasetCollectionElement(
                    collection=collection, element=hda, element_identifier=f"element{i}", element_index=i
                )
            )
        session.commit()
        return hdca.id

    def __add_dataset(self, state="ok", extension="data"):
        hda = model.HistoryDatasetAssociation(extension=extension)
        hda.dataset = model.Dataset()
        hda.dataset.state = state
        hda.dataset.external_filename = "/tmp/datasets/dataset_001.dat"
        self.history.add_dataset(hda)
        session = self.app.model.context
        session.commit()
        return hda

    def __add_conversion(self, source, ext, state, job_inputs=()):
        converted = self.__add_dataset(state=state, extension=ext)
        job = model.Job()
        for i, job_input in enumerate(job_inputs):
            job.add_input_dataset(f"input{i}", job_input)
        job.add_output_dataset("output", converted)
        session = self.app.model.context
        source.attach_implicitly_converted_dataset(session, converted, ext)
        session.commit()
        return converted

    @contextmanager
    def __tabix_converters(self, source, converted):
        """Register interval -> tabix (depending on bgzip) and stub out converter job creation."""

        def find_conversion_destination(formats):
            return False, "tabix", source.get_converted_files_by_type("tabix")

        def convert_dataset(trans, original_dataset, target_type, **kwargs):
            return {"output": converted[target_type]}

        with (
            patch.dict(self.app.datatypes_registry.converter_deps, {"interval": {"tabix": ["bgzip"]}}),
            patch.object(source, "find_conversion_destination", side_effect=find_conversion_destination),
            patch.object(source, "get_converter_types", return_value={"bgzip": {}, "tabix": {}}),
            patch.object(source.datatype, "convert_dataset", side_effect=convert_dataset) as convert,
        ):
            yield convert

    def __collect_tabix_input(self, incoming):
        self._init_tool(
            '<tool id="tabix_input" name="Tabix input" version="1.0"><command>echo</command>'
            '<inputs><param name="source" type="data" format="tabix"/></inputs></tool>'
        )
        input_datasets, _ = self.action._collect_input_datasets(
            self.tool, incoming, cast(ProvidesHistoryContext, self.trans), self.history, current_user_roles=[]
        )
        return input_datasets

    def __add_failed_job(self, tool_id):
        user = self.trans.user = model.User(email="rerun@example.org", password="password")
        job = model.Job()
        job.tool_id = tool_id
        job.user = user
        output = self.__add_dataset(state="error")
        job.add_output_dataset("out1", output)
        dependent_job = model.Job()
        dependent_job.user = user
        dependent_job.state = model.Job.states.PAUSED
        dependent_job.add_input_dataset("param1", output)
        self.app.model.session.add_all([user, job, dependent_job])
        self.app.model.session.commit()
        return job, dependent_job

    def _simple_execute(self, contents=None, incoming=None, **kwd):
        if contents is None:
            contents = tools_support.SIMPLE_TOOL_CONTENTS
        if incoming is None:
            incoming = dict(param1="moo")
        self._init_tool(contents)
        job, out_data, *_ = self.action.execute(
            tool=self.tool,
            trans=cast(ProvidesHistoryContext, self.trans),
            history=self.history,
            incoming=incoming,
            **kwd,
        )
        return job, out_data


def test_determine_output_format():
    # Test simple case of explicitly defined output with no changes.
    direct_output = quick_output("txt")
    __assert_output_format_is("txt", direct_output)

    # Test if format is "input" (which just uses the last input on the form.)
    input_based_output = quick_output("input")
    __assert_output_format_is("fastq", input_based_output, [("i1", "fasta"), ("i2", "fastq")])

    # Test using format_source (testing a couple different positions)
    input_based_output = quick_output("txt", format_source="i1")
    __assert_output_format_is("fasta", input_based_output, [("i1", "fasta"), ("i2", "fastq")])

    input_based_output = quick_output("fastq", format_source="hdcai[0]")
    __assert_output_format_is("txt", input_based_output, [("i1", "fasta"), ("i2", "fastq")], add_collection=True)

    input_based_output = quick_output("fastq", format_source="""hdcai["forward"]""")
    __assert_output_format_is("txt", input_based_output, [("i1", "fasta"), ("i2", "fastq")], add_collection=True)

    input_based_output = quick_output("fastq", format_source="""hdcai['forward']""")
    __assert_output_format_is("txt", input_based_output, [("i1", "fasta"), ("i2", "fastq")], add_collection=True)

    input_based_output = quick_output("txt", format_source="i2")
    __assert_output_format_is("fastq", input_based_output, [("i1", "fasta"), ("i2", "fastq")])

    input_based_output = quick_output("txt", format_source="missing")
    __assert_output_format_is("txt", input_based_output, [("i1", "fasta")])

    change_format_xml = """<data><change_format>
        <when input="options_type.output_type" value="solexa" format="fastqsolexa" />
        <when input="options_type.output_type" value="illumina" format="fastqillumina" />
    </change_format></data>"""

    change_format_output = quick_output("fastq", change_format_xml=change_format_xml)
    # Test maching a change_format when.
    __assert_output_format_is(
        "fastqillumina", change_format_output, param_context={"options_type": {"output_type": "illumina"}}
    )
    # Test change_format but no match
    __assert_output_format_is("fastq", change_format_output, param_context={"options_type": {"output_type": "sanger"}})

    change_on_metadata_xml_template = string.Template("""<data><change_format>
        <when input_dataset="${input}" attribute="random_field" value="1" format="fastqsolexa" />
        <when input_dataset="${input}" attribute="random_field" value="2" format="fastqillumina" />
    </change_format></data>""")

    change_on_metadata_illumina = change_on_metadata_xml_template.safe_substitute({"input": "i2"})
    change_on_metadata_output = quick_output("fastq", change_format_xml=change_on_metadata_illumina)
    __assert_output_format_is("fastqillumina", change_on_metadata_output, [("i1", "txt"), ("i2", "txt")])

    change_on_metadata_solexa = change_on_metadata_xml_template.safe_substitute({"input": "i1"})
    change_on_metadata_output = quick_output("fastq", change_format_xml=change_on_metadata_solexa)
    __assert_output_format_is("fastqsolexa", change_on_metadata_output, [("i1", "txt"), ("i2", "txt")])


def __assert_output_format_is(expected, output, input_extensions=None, param_context=None, add_collection=False):
    input_extensions = input_extensions or {}
    param_context = param_context or {}
    inputs = {}
    last_ext = "data"
    i = 1
    for name, ext in input_extensions:
        hda = model.HistoryDatasetAssociation(extension=ext)
        hda.metadata.random_field = str(i)  # Populate a random metadata field for testing
        inputs[name] = hda
        last_ext = ext
        i += 1

    input_collections = {}
    if add_collection:
        hda_forward = model.HistoryDatasetAssociation(extension="txt")
        hda_reverse = model.HistoryDatasetAssociation(extension="txt")
        c1 = model.DatasetCollection(collection_type="pair")
        hc1 = model.HistoryDatasetCollectionAssociation(collection=c1, name="HistoryCollectionTest1")

        dce1 = model.DatasetCollectionElement(
            collection=c1, element=hda_forward, element_identifier="forward", element_index=0
        )
        dce2 = model.DatasetCollectionElement(
            collection=c1, element=hda_reverse, element_identifier="reverse", element_index=1
        )
        c1.elements = [dce1, dce2]

        input_collections["hdcai"] = hc1

    actual_format = determine_output_format(output, param_context, inputs, input_collections, last_ext)
    assert actual_format == expected, f"Actual format {actual_format}, does not match expected {expected}"


def quick_output(format: str, format_source: str | None = None, change_format_xml: str | None = None) -> ToolOutput:
    test_output = ToolOutput("test_output")
    test_output.format = format
    test_output.format_source = format_source
    if change_format_xml:
        test_output.change_format = parse_change_format(XML(change_format_xml).findall("change_format"))
    else:
        test_output.change_format = []
    return test_output


class MockTrans:
    def __init__(self, app, history, user=None):
        self.app = app
        self.history = history
        self.user = user
        self.sa_session = self.app.model.context
        self.model = app.model
        self._user_is_active = True
        self.user_is_admin = False

    @property
    def tag_handler(self):
        return self.app.tag_handler

    def get_user_is_active(self):
        # NOTE: the real user_is_active also checks whether activation is enabled in the config
        return self._user_is_active

    def set_user_is_active(self, active):
        self._user_is_active = active

    user_is_active = property(get_user_is_active, set_user_is_active)

    def check_user_activation(self):
        if not self.user_is_active:
            raise UserActivationRequiredException()

    def db_dataset_for(self, input_db_key):
        return None

    def get_galaxy_session(self):
        return model.GalaxySession()

    def get_current_user_roles(self):
        return []

    def log_event(self, *args, **kwargs):
        pass


class MockObjectStore:
    def __init__(self):
        self.created_datasets = []
        self.first_create = True
        self.object_store_id = "mycoolid"

    def exists(self, *args, **kwargs):
        return True

    def create(self, dataset):
        self.created_datasets.append(dataset)
        if self.first_create:
            self.first_create = False
            assert dataset.object_store_id is None
            dataset.object_store_id = self.object_store_id
        else:
            assert dataset.object_store_id == self.object_store_id
