"""Test tool execution piecesexecute

Longer term ideally we would separate all the tool tests in test_tools.py that
describe tool execution into this file and make sure we have parallel or matching
tests for both the legacy tool execution API and the tool request API. We would then
keep things like testing other tool APIs in ./test_tools.py (index, search, tool test
files, etc..).
"""

import copy
from dataclasses import dataclass
from typing import Any

import pytest

from galaxy.model import DatasetHash
from galaxy_test.base.decorators import requires_tool_id
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    DescribeToolExecution,
    DescribeToolInputs,
    HasSrcDict,
    RequiredTool,
    SrcDict,
    TargetHistory,
    wait_on,
)


@requires_tool_id("multi_data_param")
def test_multidata_param(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hda1 = target_history.with_dataset("1\t2\t3").src_dict
    hda2 = target_history.with_dataset("4\t5\t6").src_dict
    inputs = (
        tool_input_format.when.flat(
            {
                "f1": {"batch": False, "values": [hda1, hda2]},
                "f2": {"batch": False, "values": [hda2, hda1]},
            }
        )
        .when.nested(
            {
                "f1": {"batch": False, "values": [hda1, hda2]},
                "f2": {"batch": False, "values": [hda2, hda1]},
            }
        )
        .when.request(
            {
                "f1": [hda1, hda2],
                "f2": [hda2, hda1],
            }
        )
    )
    execution = required_tool.execute().with_inputs(inputs)
    execution.assert_has_job(0).with_output("out1").with_contents("1\t2\t3\n4\t5\t6\n")
    execution.assert_has_job(0).with_output("out2").with_contents("4\t5\t6\n1\t2\t3\n")


@requires_tool_id("expression_forty_two")
def test_galaxy_expression_tool_simplest(required_tool: RequiredTool):
    required_tool.execute().assert_has_single_job.with_single_output.with_contents("42")


@requires_tool_id("expression_parse_int")
def test_galaxy_expression_tool_simple(required_tool: RequiredTool):
    execution = required_tool.execute().with_inputs({"input1": "7"})
    execution.assert_has_single_job.with_single_output.with_contents("7")


@requires_tool_id("expression_log_line_count")
def test_galaxy_expression_metadata(target_history: TargetHistory, required_tool: RequiredTool):
    hda1 = target_history.with_dataset("1\n2\n3\n4\n5\n6\n7\n8\n9\n10\n11\n12\n13\n14").src_dict
    execution = required_tool.execute().with_inputs({"input1": hda1})
    execution.assert_has_single_job.with_single_output.with_contents("3")


@requires_tool_id("multi_select")
def test_multi_select_as_list(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    inputs = tool_input_format.when.any({"select_ex": ["--ex1", "ex2"]})
    execution = required_tool.execute().with_inputs(inputs)
    execution.assert_has_single_job.with_output("output").with_contents("--ex1,ex2")


@requires_tool_id("multi_select")
def test_multi_select_optional(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    inputs = tool_input_format.when.any(
        {
            "select_ex": ["--ex1"],
            "select_optional": None,
        }
    )
    execution = required_tool.execute().with_inputs(inputs)
    job = execution.assert_has_single_job
    job.assert_has_output("output").with_contents("--ex1")
    job.assert_has_output("output2").with_contents_stripped("None")


@requires_tool_id("identifier_single")
def test_identifier_outside_map(target_history: TargetHistory, required_tool: RequiredTool):
    hda = target_history.with_dataset("123", named="Plain HDA")
    execute = required_tool.execute().with_inputs({"input1": hda.src_dict})
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped(
        "identifier Plain HDA\nsafe_identifier Plain_HDA"
    )


@requires_tool_id("identifier_multiple")
def test_identifier_in_multiple_reduce(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_pair()
    execute = required_tool.execute().with_inputs({"input1": hdca.src_dict})
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("forward\nreverse")


@requires_tool_id("identifier_in_conditional")
def test_identifier_map_over_multiple_input_in_conditional(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_pair()
    inputs = tool_input_format.when.flat(
        {
            "outer_cond|input1": hdca.src_dict,
        }
    ).when.nested(
        {
            "outer_cond": {
                "multi_input": True,
                "input1": hdca.src_dict,
            },
        }
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("forward\nreverse")


@requires_tool_id("identifier_multiple_in_repeat")
def test_identifier_multiple_reduce_in_repeat(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_pair()
    inputs = tool_input_format.when.nested(
        {
            "the_repeat": [{"the_data": {"input1": hdca.src_dict}}],
        }
    ).when.flat(
        {
            "the_repeat_0|the_data|input1": hdca.src_dict,
        }
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("forward\nreverse")


@requires_tool_id("output_action_change_format")
def test_map_over_with_output_format_actions(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_pair()
    for use_action in ["do", "dont"]:
        inputs = (
            tool_input_format.when.flat(
                {
                    "input_cond|dispatch": use_action,
                    "input_cond|input": {"batch": True, "values": [hdca.src_dict]},
                }
            )
            .when.nested(
                {
                    "input_cond": {
                        "dispatch": use_action,
                        "input": {"batch": True, "values": [hdca.src_dict]},
                    }
                }
            )
            .when.request(
                {
                    "input_cond": {
                        "dispatch": use_action,
                        "input": {"__class__": "Batch", "values": [hdca.src_dict]},
                    }
                }
            )
        )
        execute = required_tool.execute().with_inputs(inputs)
        execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
        expected_extension = "txt" if (use_action == "do") else "data"
        execute.assert_has_job(0).with_single_output.with_file_ext(expected_extension)
        execute.assert_has_job(1).with_single_output.with_file_ext(expected_extension)


@requires_tool_id("output_action_change_format_paired")
def test_map_over_with_nested_paired_output_format_actions(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_example_list_of_pairs()
    batch_val = dict(map_over_type="paired", **hdca.src_dict)
    inputs = (
        tool_input_format.when.flat({"input": {"batch": True, "values": [batch_val]}})
        .when.nested({"input": {"batch": True, "values": [batch_val]}})
        .when.request({"input": {"__class__": "Batch", "values": [batch_val]}})
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    execute.assert_has_job(0).with_single_output.with_file_ext("txt")
    execute.assert_has_job(1).with_single_output.with_file_ext("txt")


@requires_tool_id("identifier_collection")
def test_identifier_with_data_collection(target_history: TargetHistory, required_tool: RequiredTool):
    contents = [("foo", "text for foo element"), ("bar", "more text for bar element")]
    hdca = target_history.with_list(contents)
    execute = required_tool.execute().with_inputs({"input1": hdca.src_dict})
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped(
        "identifier foo\nsafe_identifier foo\nidentifier bar\nsafe_identifier bar"
    )


@requires_tool_id("identifier_in_actions")
def test_identifier_in_actions(target_history: TargetHistory, required_tool: RequiredTool):
    contents = [("foo", "text for foo element"), ("bar", "more text for bar element")]
    hdca = target_history.with_list(contents)

    execute = required_tool.execute().with_inputs({"input": {"batch": True, "values": [hdca.src_dict]}})

    output = execute.assert_has_job(0).assert_has_single_output
    assert output.details["metadata_column_names"][1] == "foo", output.details

    output = execute.assert_has_job(1).assert_has_single_output
    assert output.details["metadata_column_names"][1] == "bar", output.details


@requires_tool_id("identifier_single_in_repeat")
def test_identifier_single_in_repeat(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_pair()
    execute = required_tool.execute().with_inputs(
        {"the_repeat_0|the_data|input1": {"batch": True, "values": [hdca.src_dict]}}
    )
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("forward").with_contents_stripped("forward")
    output_collection.assert_has_dataset_element("reverse").with_contents_stripped("reverse")


@requires_tool_id("identifier_multiple_in_conditional")
def test_identifier_multiple_in_conditional(target_history: TargetHistory, required_tool: RequiredTool):
    hda = target_history.with_dataset("123", named="Normal HDA1")
    execute = required_tool.execute().with_inputs(
        {
            "outer_cond|inner_cond|input1": hda.src_dict,
        }
    )
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("Normal HDA1")


@requires_tool_id("identifier_multiple_in_conditional")
def test_job_with_multiple_data_in_nested_conditional(required_tool: RequiredTool):
    job = {
        "outer_cond": {
            "cond_param_outer": True,
            "inner_cond": {
                "cond_param_inner": True,
                "input1": [
                    {"class": "File", "contents": "123", "name": "Normal HDA1"},
                    {"class": "File", "contents": "456", "name": "Normal HDA2"},
                ],
            },
        },
    }
    execute = required_tool.execute().with_job(job)
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("Normal HDA1\nNormal HDA2")


@requires_tool_id("identifier_multiple_in_repeat")
def test_job_with_collection_in_repeat(required_tool: RequiredTool):
    pair = {
        "class": "Collection",
        "collection_type": "paired",
        "elements": [
            {"identifier": "forward", "class": "File", "contents": "forward"},
            {"identifier": "reverse", "class": "File", "contents": "reverse"},
        ],
    }
    job = {"the_repeat": [{"the_data": {"cond_param": True, "input1": pair}}]}
    execute = required_tool.execute().with_job(job)
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("forward\nreverse")


@requires_tool_id("identifier_multiple")
def test_identifier_with_multiple_normal_datasets(target_history: TargetHistory, required_tool: RequiredTool):
    hda1 = target_history.with_dataset("123", named="Normal HDA1")
    hda2 = target_history.with_dataset("456", named="Normal HDA2")
    execute = required_tool.execute().with_inputs({"input1": [hda1.src_dict, hda2.src_dict]})
    execute.assert_has_single_job.assert_has_single_output.with_contents_stripped("Normal HDA1\nNormal HDA2")


@requires_tool_id("cat|cat1")
def test_map_over_empty_collection(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_list([])
    inputs = {
        "input1": {"batch": True, "values": [hdca.src_dict]},
    }
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(0)
    name = execute.assert_creates_implicit_collection(0).details["name"]
    assert "Concatenate datasets" in name
    assert "on collection 1" in name


@requires_tool_id("collection_paired_structured_like_with_data_input")
def test_map_over_empty_with_structured_like_non_mapped_collection_input(
    target_history: TargetHistory, required_tool: RequiredTool
):
    # Regression guard: an output declared ``structured_like=<non-mapped
    # collection input>`` must precreate an implicit output even when the
    # mapped-over input is empty (zero jobs). Before the fix,
    # example_params fell back to param_template where the non-mapped
    # collection's batch wrapper was never substituted, and precreate
    # crashed with "Referenced input parameter is not a collection."
    empty_hdca = target_history.with_list([])
    shape_hdca = target_history.with_pair(["a", "b"])
    inputs = {
        "input1": {"batch": True, "values": [empty_hdca.src_dict]},
        "shape": shape_hdca.src_dict,
    }
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(0)
    execute.assert_creates_implicit_collection(0)


@dataclass
class MultiRunInRepeatFixtures:
    repeat_datasets: list[SrcDict]
    common_dataset: SrcDict


@pytest.fixture
def multi_run_in_repeat_datasets(target_history: TargetHistory) -> MultiRunInRepeatFixtures:
    dataset1 = target_history.with_dataset("123").src_dict
    dataset2 = target_history.with_dataset("456").src_dict
    common_dataset = target_history.with_dataset("Common").src_dict
    return MultiRunInRepeatFixtures([dataset1, dataset2], common_dataset)


@requires_tool_id("cat|cat1")
def test_multi_run_in_repeat(
    required_tool: RequiredTool,
    multi_run_in_repeat_datasets: MultiRunInRepeatFixtures,
    tool_input_format: DescribeToolInputs,
):
    inputs = (
        tool_input_format.when.flat(
            {
                "input1": {"batch": False, "values": [multi_run_in_repeat_datasets.common_dataset]},
                "queries_0|input2": {"batch": True, "values": multi_run_in_repeat_datasets.repeat_datasets},
            }
        )
        .when.nested(
            {
                "input1": {"batch": False, "values": [multi_run_in_repeat_datasets.common_dataset]},
                "queries": [
                    {
                        "input2": {"batch": True, "values": multi_run_in_repeat_datasets.repeat_datasets},
                    }
                ],
            }
        )
        .when.request(
            {
                "input1": multi_run_in_repeat_datasets.common_dataset,
                "queries": [
                    {
                        "input2": {"__class__": "Batch", "values": multi_run_in_repeat_datasets.repeat_datasets},
                    }
                ],
            }
        )
    )
    execute = required_tool.execute().with_inputs(inputs)
    _check_multi_run_in_repeat(execute)


@requires_tool_id("cat|cat1")
def test_multi_run_in_repeat_mismatch(
    required_tool: RequiredTool,
    multi_run_in_repeat_datasets: MultiRunInRepeatFixtures,
    tool_input_format: DescribeToolInputs,
):
    """Same test as above but without the batch wrapper around the common dataset shared between multirun."""
    inputs = (
        tool_input_format.when.flat(
            {
                "input1": multi_run_in_repeat_datasets.common_dataset,
                "queries_0|input2": {"batch": True, "values": multi_run_in_repeat_datasets.repeat_datasets},
            }
        )
        .when.nested(
            {
                "input1": multi_run_in_repeat_datasets.common_dataset,
                "queries": [
                    {
                        "input2": {"batch": True, "values": multi_run_in_repeat_datasets.repeat_datasets},
                    }
                ],
            }
        )
        .when.request(
            {
                "input1": multi_run_in_repeat_datasets.common_dataset,
                "queries": [
                    {
                        "input2": {"__class__": "Batch", "values": multi_run_in_repeat_datasets.repeat_datasets},
                    }
                ],
            }
        )
    )
    execute = required_tool.execute().with_inputs(inputs)
    _check_multi_run_in_repeat(execute)


def _check_multi_run_in_repeat(execute: DescribeToolExecution):
    execute.assert_has_n_jobs(2)
    execute.assert_has_job(0).with_single_output.with_contents_stripped("Common\n123")
    execute.assert_has_job(1).with_single_output.with_contents_stripped("Common\n456")


@dataclass
class TwoMultiRunsFixture:
    first_two_datasets: list[SrcDict]
    second_two_datasets: list[SrcDict]


@pytest.fixture
def two_multi_run_datasets(target_history: TargetHistory) -> TwoMultiRunsFixture:
    dataset1 = target_history.with_dataset("123").src_dict
    dataset2 = target_history.with_dataset("456").src_dict
    dataset3 = target_history.with_dataset("789").src_dict
    dataset4 = target_history.with_dataset("0ab").src_dict
    return TwoMultiRunsFixture([dataset1, dataset2], [dataset3, dataset4])


@requires_tool_id("cat|cat1")
def test_multirun_on_multiple_inputs(
    required_tool: RequiredTool,
    two_multi_run_datasets: TwoMultiRunsFixture,
    tool_input_format: DescribeToolInputs,
):
    inputs = (
        tool_input_format.when.flat(
            {
                "input1": {"batch": True, "values": two_multi_run_datasets.first_two_datasets},
                "queries_0|input2": {"batch": True, "values": two_multi_run_datasets.second_two_datasets},
            }
        )
        .when.nested(
            {
                "input1": {"batch": True, "values": two_multi_run_datasets.first_two_datasets},
                "queries": [
                    {"input2": {"batch": True, "values": two_multi_run_datasets.second_two_datasets}},
                ],
            }
        )
        .when.request(
            {
                "input1": {"__class__": "Batch", "values": two_multi_run_datasets.first_two_datasets},
                "queries": [
                    {
                        "input2": {"__class__": "Batch", "values": two_multi_run_datasets.second_two_datasets},
                    }
                ],
            }
        )
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2)
    execute.assert_has_job(0).with_single_output.with_contents_stripped("123\n789")
    execute.assert_has_job(1).with_single_output.with_contents_stripped("456\n0ab")


@requires_tool_id("cat|cat1")
def test_multirun_on_multiple_inputs_mismatched_lengths(
    required_tool: RequiredTool,
    two_multi_run_datasets: TwoMultiRunsFixture,
    tool_input_format: DescribeToolInputs,
):
    first_two = two_multi_run_datasets.first_two_datasets
    second_one = two_multi_run_datasets.second_two_datasets[:1]
    inputs = (
        tool_input_format.when.flat(
            {
                "input1": {"batch": True, "values": first_two},
                "queries_0|input2": {"batch": True, "values": second_one},
            }
        )
        .when.nested(
            {
                "input1": {"batch": True, "values": first_two},
                "queries": [{"input2": {"batch": True, "values": second_one}}],
            }
        )
        .when.request(
            {
                "input1": {"__class__": "Batch", "values": first_two},
                "queries": [{"input2": {"__class__": "Batch", "values": second_one}}],
            }
        )
    )
    required_tool.execute().with_inputs(inputs).assert_fails.with_status_code(400).with_error_containing(
        "should be of equal length"
    )


@requires_tool_id("cat|cat1")
def test_multirun_on_multiple_inputs_unlinked(
    required_tool: RequiredTool,
    two_multi_run_datasets: TwoMultiRunsFixture,
    tool_input_format: DescribeToolInputs,
):
    inputs = (
        tool_input_format.when.flat(
            {
                "input1": {"batch": True, "linked": False, "values": two_multi_run_datasets.first_two_datasets},
                "queries_0|input2": {
                    "batch": True,
                    "linked": False,
                    "values": two_multi_run_datasets.second_two_datasets,
                },
            }
        )
        .when.nested(
            {
                "input1": {"batch": True, "linked": False, "values": two_multi_run_datasets.first_two_datasets},
                "queries": [
                    {"input2": {"batch": True, "linked": False, "values": two_multi_run_datasets.second_two_datasets}},
                ],
            }
        )
        .when.request(
            {
                "input1": {"__class__": "Batch", "values": two_multi_run_datasets.first_two_datasets, "linked": False},
                "queries": [
                    {
                        "input2": {
                            "__class__": "Batch",
                            "values": two_multi_run_datasets.second_two_datasets,
                            "linked": False,
                        },
                    }
                ],
            }
        )
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(4)
    execute.assert_has_job(0).with_single_output.with_contents_stripped("123\n789")
    execute.assert_has_job(1).with_single_output.with_contents_stripped("123\n0ab")
    execute.assert_has_job(2).with_single_output.with_contents_stripped("456\n789")
    execute.assert_has_job(3).with_single_output.with_contents_stripped("456\n0ab")


@requires_tool_id("cat|cat1")
def test_map_over_collection(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_pair(["123", "456"])
    legacy = {"input1": {"batch": True, "values": [hdca.src_dict]}}
    request = {"input1": {"__class__": "Batch", "values": [hdca.src_dict]}}
    inputs = tool_input_format.when.flat(legacy).when.nested(legacy).when.request(request)
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("forward").with_contents_stripped("123")
    output_collection.assert_has_dataset_element("reverse").with_contents_stripped("456")


@requires_tool_id("collection_creates_pair")
def test_map_over_collection_nests_output_collection(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_list([("a", "1\n2\n"), ("b", "3\n4\n")])
    legacy = {"input1": {"batch": True, "values": [hdca.src_dict]}}
    request = {"input1": {"__class__": "Batch", "values": [hdca.src_dict]}}
    inputs = tool_input_format.when.flat(legacy).when.nested(legacy).when.request(request)
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0).named("Split Pair")
    output_collection.assert_collection_type_is("list:paired")
    assert [element["element_identifier"] for element in output_collection.elements] == ["a", "b"]
    # datasets of a mapped-over run are only reachable through the implicit collection
    forward = output_collection.with_element_dict("a")["object"]["elements"][0]["object"]
    assert forward["visible"] is False


@requires_tool_id("cat|cat1")
def test_dce_as_input(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    """Test using a dataset collection element (dce) as a direct input to a tool.

    This corresponds to drag-and-dropping an individual element from a collection
    onto a tool input, which sends {"src": "dce", "id": "<dce_id>"} as the input value.
    """
    hdca = target_history.with_pair(["123", "456"])
    collection_details = target_history._dataset_populator.get_history_collection_details(
        target_history.id, content_id=hdca.id
    )
    forward_element = collection_details["elements"][0]
    assert forward_element["element_identifier"] == "forward"
    dce_src_dict = {"src": "dce", "id": forward_element["id"]}
    inputs = tool_input_format.when.any({"input1": dce_src_dict})
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_single_job.with_single_output.with_contents_stripped("123")


@requires_tool_id("cat|cat1")
def test_map_over_data_with_paired_or_unpaired_unpaired(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_unpaired()
    execute = required_tool.execute().with_inputs({"input1": {"batch": True, "values": [hdca.src_dict]}})
    execute.assert_has_n_jobs(1).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_collection_type_is("paired_or_unpaired")
    output_collection.assert_has_dataset_element("unpaired").with_contents_stripped("123")


@requires_tool_id("cat|cat1")
def test_map_over_data_with_paired_or_unpaired_paired(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_paired_or_unpaired_pair()
    execute = required_tool.execute().with_inputs({"input1": {"batch": True, "values": [hdca.src_dict]}})
    execute.assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_collection_type_is("paired_or_unpaired")
    output_collection.assert_has_dataset_element("forward").with_contents_stripped("123")
    output_collection.assert_has_dataset_element("reverse").with_contents_stripped("456")


@requires_tool_id("cat|cat1")
def test_map_over_data_with_list_paired_or_unpaired(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_list_of_paired_and_unpaired()
    execute = required_tool.execute().with_inputs({"input1": {"batch": True, "values": [hdca.src_dict]}})
    execute.assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_collection_type_is("list:paired_or_unpaired")
    output_collection.with_element_dict("paired_el")
    output_collection.with_element_dict("unpaired_el")


@requires_tool_id("collection_paired_or_unpaired")
def test_map_over_paired_or_unpaired_with_list_paired(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_example_list_of_pairs()
    batch_val = {"map_over_type": "paired", **hdca.src_dict}
    inputs = (
        tool_input_format.when.flat({"f1": {"batch": True, "values": [batch_val]}})
        .when.nested({"f1": {"batch": True, "values": [batch_val]}})
        .when.request({"f1": {"__class__": "Batch", "values": [batch_val]}})
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("test0").with_contents_stripped("123\n456")
    output_collection.assert_has_dataset_element("test1").with_contents_stripped("789\n0ab")


@requires_tool_id("collection_paired_or_unpaired")
def test_map_over_paired_or_unpaired_with_list(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    contents = [("foo", "text for foo element")]
    hdca = target_history.with_list(contents)
    batch_val = {"map_over_type": "single_datasets", **hdca.src_dict}
    inputs = (
        tool_input_format.when.flat({"f1": {"batch": True, "values": [batch_val]}})
        .when.nested({"f1": {"batch": True, "values": [batch_val]}})
        .when.request({"f1": {"__class__": "Batch", "values": [batch_val]}})
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(1).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("foo").with_contents_stripped("text for foo element")


@requires_tool_id("collection_paired_or_unpaired")
def test_map_over_paired_or_unpaired_with_sample_sheet(target_history: TargetHistory, required_tool: RequiredTool):
    contents = [("foo", "text for foo element")]
    hdca = target_history.with_sample_sheet(contents)
    execute = required_tool.execute().with_inputs(
        {"f1": {"batch": True, "values": [{"map_over_type": "single_datasets", **hdca.src_dict}]}}
    )
    execute.assert_has_n_jobs(1).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("foo").with_contents_stripped("text for foo element")


@requires_tool_id("__EXTRACT_DATASET__")
@pytest.mark.parametrize(
    "which",
    [{"which_dataset": "first"}, {"which_dataset": "by_index", "index": 0}],
    ids=["first", "by_index"],
)
def test_map_over_extract_dataset_with_single_datasets(
    target_history: TargetHistory,
    required_tool: RequiredTool,
    tool_input_format: DescribeToolInputs,
    which: dict[str, Any],
):
    """Each list element reaches the collection operation as a CollectionAdapter, not as a persisted collection."""
    hdca = target_history.with_list([("foo", "text for foo element"), ("bar", "text for bar element")])
    batch_val = {"map_over_type": "single_datasets", **hdca.src_dict}
    flat_which = {f"which|{key}": value for key, value in which.items()}
    inputs = (
        tool_input_format.when.flat({"input": {"batch": True, "values": [batch_val]}, **flat_which})
        .when.nested({"input": {"batch": True, "values": [batch_val]}, "which": which})
        .when.request({"input": {"__class__": "Batch", "values": [batch_val]}, "which": which})
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_collection_type_is("list")
    output_collection.assert_has_dataset_element("foo").with_contents_stripped("text for foo element")
    output_collection.assert_has_dataset_element("bar").with_contents_stripped("text for bar element")


@requires_tool_id("collection_paired_or_unpaired")
def test_map_over_paired_or_unpaired_with_list_of_lists(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_example_list_of_lists()
    execute = required_tool.execute().with_inputs(
        {"f1": {"batch": True, "values": [{"map_over_type": "single_datasets", **hdca.src_dict}]}}
    )
    execute.assert_has_n_jobs(3).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    print(output_collection.details)
    assert output_collection.details["collection_type"] == "list:list"
    as_dict_0 = output_collection.with_element_dict(0)
    assert len(as_dict_0["object"]["elements"]) == 3


@requires_tool_id("collection_list_paired_or_unpaired")
def test_map_over_list_paired_or_unpaired_with_list_of_lists(
    target_history: TargetHistory, required_tool: RequiredTool, dataset_populator: DatasetPopulator
):
    hdca = target_history.with_example_list_of_lists()
    options = _build_hdca_options(dataset_populator, "collection_list_paired_or_unpaired", target_history.id, "f1")
    map_over_type = options[hdca.id]["map_over_type"]
    execute = required_tool.execute().with_inputs(
        {"f1": {"batch": True, "values": [{"map_over_type": map_over_type, **hdca.src_dict}]}}
    )
    execute.assert_has_n_jobs(1).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_collection_type_is("list")
    output_collection.assert_has_dataset_element("test0")
    assert map_over_type == "list"


@requires_tool_id("collection_list_paired_or_unpaired")
def test_map_over_list_paired_or_unpaired_with_list_of_list_of_pairs(
    target_history: TargetHistory, required_tool: RequiredTool, dataset_populator: DatasetPopulator
):
    hdca = target_history.with_example_list_of_list_of_pairs()
    options = _build_hdca_options(dataset_populator, "collection_list_paired_or_unpaired", target_history.id, "f1")
    map_over_type = options[hdca.id]["map_over_type"]
    execute = required_tool.execute().with_inputs(
        {"f1": {"batch": True, "values": [{"map_over_type": map_over_type, **hdca.src_dict}]}}
    )
    execute.assert_has_n_jobs(1).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_collection_type_is("list")
    output_collection.assert_has_dataset_element("test0").with_contents_stripped("123\n456\n789\n0ab")
    assert map_over_type == "list:paired"


@requires_tool_id("__SAMPLE_SHEET_TO_TABULAR__")
def test_build_does_not_list_list_of_lists_mapped_over_sample_sheet(
    target_history: TargetHistory, required_tool: RequiredTool, dataset_populator: DatasetPopulator
):
    hdca = target_history.with_example_list_of_lists()
    options = _build_hdca_options(dataset_populator, "__SAMPLE_SHEET_TO_TABULAR__", target_history.id, "input")
    assert hdca.id not in options


@requires_tool_id("collection_list_or_nested_list_input")
def test_list_of_lists_direct_or_mapped_over_list_or_nested_list_input(
    target_history: TargetHistory, required_tool: RequiredTool
):
    """An input accepting list and list:list takes a list:list whole, or mapped over one inner list per job."""
    hdca = target_history.with_example_list_of_lists()
    direct = required_tool.execute().with_inputs({"f1": hdca.src_dict})
    direct.assert_has_n_jobs(1).assert_creates_n_implicit_collections(0)
    direct.assert_has_single_job.assert_has_single_output.assert_contains("Nested List")
    mapped = required_tool.execute().with_inputs(
        {"f1": {"batch": True, "values": [{"map_over_type": "list", **hdca.src_dict}]}}
    )
    mapped.assert_has_n_jobs(1).assert_creates_n_implicit_collections(1)
    mapped.assert_has_single_job.assert_has_single_output.assert_contains("Simple Dataset")


@requires_tool_id("collection_paired_test")
def test_paired_or_unpaired_not_consumed_by_paired_when_mapping(
    target_history: TargetHistory, required_tool: RequiredTool
):
    """PAIRED_OR_UNPAIRED_NOT_CONSUMED_BY_PAIRED_WHEN_MAPPING:
    list:paired_or_unpaired cannot be mapped over a paired tool input."""
    hdca = target_history.with_list_of_paired_and_unpaired()
    required_tool.execute().with_inputs(
        {"f1": {"batch": True, "values": [{"map_over_type": "paired", **hdca.src_dict}]}}
    ).assert_fails.with_error_containing("Cannot split collection")


@requires_tool_id("collection_paired_test")
def test_simple_subcollection_mapping(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_example_list_of_pairs()
    batch_val = {"map_over_type": "paired", **hdca.src_dict}
    inputs = (
        tool_input_format.when.flat({"f1": {"batch": True, "values": [batch_val]}})
        .when.nested({"f1": {"batch": True, "values": [batch_val]}})
        .when.request({"f1": {"__class__": "Batch", "values": [batch_val]}})
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("test0").with_contents_stripped("123\n456")
    output_collection.assert_has_dataset_element("test1").with_contents_stripped("789\n0ab")


def _build_hdca_options(dataset_populator: DatasetPopulator, tool_id: str, history_id: str, input_name: str):
    tool_state = dataset_populator.build_tool_state(tool_id, history_id)
    tool_input = next(i for i in tool_state["inputs"] if i["name"] == input_name)
    return {option["id"]: option for option in tool_input["options"]["hdca"]}


@requires_tool_id("collection_paired_or_unpaired")
def test_adapting_dataset_to_paired_or_unpaired(target_history: TargetHistory, required_tool: RequiredTool):
    hda1 = target_history.with_dataset("1\t2\t3").src_dict
    execution = required_tool.execute().with_inputs(
        {
            "f1": {
                "src": "CollectionAdapter",
                "adapter_type": "PromoteDatasetToCollection",
                "collection_type": "paired_or_unpaired",
                "adapting": hda1,
            }
        }
    )
    execution.assert_has_job(0).with_output("out1").with_contents_stripped("1\t2\t3")


@requires_tool_id("cat_collection")
def test_adapting_dataset_to_list(target_history: TargetHistory, required_tool: RequiredTool):
    hda1 = target_history.with_dataset("1\t2\t3").src_dict
    execution = required_tool.execute().with_inputs(
        {
            "input1": {
                "src": "CollectionAdapter",
                "adapter_type": "PromoteDatasetToCollection",
                "collection_type": "list",
                "adapting": hda1,
            }
        }
    )
    execution.assert_has_job(0).with_output("out_file1").with_contents_stripped("1\t2\t3")


@requires_tool_id("__SORTLIST__")
def test_adapting_dataset_to_list_for_collection_operation(
    target_history: TargetHistory, dataset_populator: DatasetPopulator
):
    hda1 = target_history.with_dataset("1\t2\t3", named="foo").src_dict
    adapted_list = {
        "src": "CollectionAdapter",
        "adapter_type": "PromoteDatasetToCollection",
        "collection_type": "list",
        "adapting": hda1,
    }
    response = dataset_populator.run_tool(
        "__SORTLIST__",
        {"input": adapted_list, "sort_type": {"sort_type": "alpha"}},
        target_history.id,
        input_format="21.01",
    )
    output_collection = dataset_populator.get_history_collection_details(
        target_history.id, content_id=response["output_collections"][0]["id"]
    )
    assert output_collection["collection_type"] == "list"
    assert [e["element_identifier"] for e in output_collection["elements"]] == ["foo"]


@requires_tool_id("__SORTLIST__")
def test_sorting_adapted_list_reports_unknown_identifiers(target_history: TargetHistory, required_tool: RequiredTool):
    adapted_list = {
        "src": "CollectionAdapter",
        "adapter_type": "PromoteDatasetToCollection",
        "collection_type": "list",
        "adapting": target_history.with_dataset("1\t2\t3", named="foo").src_dict,
    }
    sort_file = target_history.with_dataset("bar\n", named="order").src_dict
    required_tool.execute().with_nested_inputs(
        {"input": adapted_list, "sort_type": {"sort_type": "file", "sort_file": sort_file}}
    ).assert_fails.with_error_containing("List of element identifiers does not match")


@requires_tool_id("collection_paired_test")
def test_adapting_two_datasets_to_paired_collection(target_history: TargetHistory, required_tool: RequiredTool):
    hda1 = target_history.with_dataset("1\t2\t3").src_dict
    hda2 = target_history.with_dataset("4\t5\t6").src_dict
    execution = required_tool.execute().with_inputs(
        {
            "f1": {
                "src": "CollectionAdapter",
                "adapter_type": "PromoteDatasetsToCollection",
                "collection_type": "paired",
                "adapting": [
                    {"name": "forward", **hda1},
                    {"name": "reverse", **hda2},
                ],
            }
        }
    )
    execution.assert_has_job(0).with_output("out1").with_contents_stripped("1\t2\t3\n4\t5\t6")


@requires_tool_id("gx_data")
def test_map_over_data_param_with_list_of_lists(target_history: TargetHistory, required_tool: RequiredTool):
    hdca = target_history.with_example_list_of_lists()
    execute = required_tool.execute().with_inputs({"parameter": {"batch": True, "values": [hdca.src_dict]}})
    execute.assert_has_n_jobs(3).assert_creates_n_implicit_collections(1)
    execute.assert_creates_implicit_collection(0)


def _wait_for_final_hash(dataset_populator: DatasetPopulator, target_history: TargetHistory, hda: HasSrcDict) -> None:
    def final_hash_present():
        details = dataset_populator.get_history_dataset_details(target_history.id, dataset_id=hda.id)
        return any(h["extra_files_path"] == DatasetHash.FINAL for h in details["hashes"]) or None

    wait_on(final_hash_present, "FINAL dataset hash presence")


@requires_tool_id("gx_data")
def test_job_cache_with_dataset_hash(
    dataset_populator: DatasetPopulator, target_history: TargetHistory, required_tool: RequiredTool
) -> None:
    hda = target_history.with_dataset("1\t2\t3", "dataset1")
    _ = required_tool.execute().with_inputs({"parameter": hda.src_dict}).assert_has_single_job
    new_hda = target_history.with_dataset("1\t2\t3", "dataset1")
    # FINAL hashes are computed asynchronously by a Celery task after the upload job finishes.
    _wait_for_final_hash(dataset_populator, target_history, hda)
    _wait_for_final_hash(dataset_populator, target_history, new_hda)
    execution = required_tool.execute(use_cached_job=True).with_inputs({"parameter": new_hda.src_dict})
    job = execution.assert_has_single_job
    assert job.final_details["copied_from_job_id"]

    # A dataset with different content (and hence a different hash) must not be matched.
    other_hda = target_history.with_dataset("4\t5\t6", "dataset2")
    _wait_for_final_hash(dataset_populator, target_history, other_hda)
    other_execution = required_tool.execute(use_cached_job=True).with_inputs({"parameter": other_hda.src_dict})
    other_job = other_execution.assert_has_single_job
    assert not other_job.final_details["copied_from_job_id"]


@requires_tool_id("gx_data")
def test_job_cache_not_used_for_datasets_with_different_extra_files(
    target_history: TargetHistory, required_tool: RequiredTool
) -> None:
    velvet_upload_request: dict[str, Any] = {
        "src": "composite",
        "ext": "velvet",
        "composite": {
            "items": [
                {"src": "pasted", "paste_content": "sequences content"},
                {"src": "pasted", "paste_content": "roadmaps content"},
                {"src": "pasted", "paste_content": "log content"},
            ]
        },
    }
    velvet1_hda = target_history._dataset_populator.fetch_hda(target_history.id, velvet_upload_request, wait=True)
    velvet1 = {"src": "hda", "id": velvet1_hda["id"]}
    _ = required_tool.execute().with_inputs({"parameter": velvet1}).assert_has_single_job

    # Same primary file ("sequences"), but a different extra file ("roadmaps").
    velvet_modified_request = copy.deepcopy(velvet_upload_request)
    velvet_modified_request["composite"]["items"][1]["paste_content"] = "roadmaps content MODIFIED"
    velvet2_hda = target_history._dataset_populator.fetch_hda(target_history.id, velvet_modified_request, wait=True)
    velvet2 = {"src": "hda", "id": velvet2_hda["id"]}
    job = required_tool.execute(use_cached_job=True).with_inputs({"parameter": velvet2}).assert_has_single_job
    assert not job.final_details["copied_from_job_id"]


@requires_tool_id("composite_user_defined")
def test_user_defined_tool_reads_composite_input_extra_files(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
) -> None:
    velvet_hda = target_history._dataset_populator.fetch_hda(
        target_history.id,
        {
            "src": "composite",
            "ext": "velvet",
            "composite": {
                "items": [
                    {"src": "pasted", "paste_content": "sequences content"},
                    {"src": "pasted", "paste_content": "roadmaps content"},
                    {"src": "pasted", "paste_content": "log content"},
                ]
            },
        },
        wait=True,
    )
    inputs = tool_input_format.when.any({"input1": {"src": "hda", "id": velvet_hda["id"]}})
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_single_job.with_single_output.with_contents_stripped("roadmaps content")


@requires_tool_id("gx_repeat_boolean_min")
def test_optional_repeats_with_mins_filled_id(target_history: TargetHistory, required_tool: RequiredTool):
    # we have a tool test for this but I wanted to verify it wasn't just the
    # tool test framework filling in a default. Creating a raw request here
    # verifies that currently select parameters don't require a selection.
    required_tool.execute().assert_has_single_job.with_single_output.containing("false").containing("length: 2")


@requires_tool_id("gx_select")
@requires_tool_id("gx_select_no_options_validation")
def test_select_first_by_default(required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs):
    empty = tool_input_format.when.any({})
    for required_tool in required_tools:
        required_tool.execute().with_inputs(empty).assert_has_single_job.with_output("output").with_contents_stripped(
            "--ex1"
        )


@requires_tool_id("gx_select")
@requires_tool_id("gx_select_no_options_validation")
@requires_tool_id("gx_select_dynamic_empty")
@requires_tool_id("gx_select_dynamic_empty_validated")
def test_select_on_null_errors(required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs):
    # test_select_first_by_default verifies the first option will just be selected, despite that if an explicit null
    # is passed, an error (rightfully) occurs. This test verifies that.
    null_parameter = tool_input_format.when.any({"parameter": None})
    for required_tool in required_tools:
        fails = required_tool.execute().with_inputs(null_parameter).assert_fails
        if tool_input_format.is_request:
            fails.with_error_containing("Input should be")
        else:
            fails.with_error_containing("an invalid option")


@requires_tool_id("gx_select_dynamic_empty")
@requires_tool_id("gx_select_dynamic_empty_validated")
def test_select_empty_causes_error_regardless(
    required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs
):
    # despite selects otherwise selecting defaults - nothing can be done if the select option list is empty
    empty = tool_input_format.when.any({})
    for required_tool in required_tools:
        failure = required_tool.execute().with_inputs(empty).assert_fails
        if tool_input_format.is_request:
            failure.with_error_containing("validation error")
        else:
            failure.with_error_containing("an invalid option")


@requires_tool_id("gx_select_optional")
@requires_tool_id("gx_select_optional_no_options_validation")
def test_select_optional_null_by_default(required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs):
    # test_select_first_by_default shows that required select values will pick an option by default,
    # this test verify that doesn't occur for optional selects.
    empty = tool_input_format.when.any({})
    null_parameter = tool_input_format.when.any({"parameter": None})
    for required_tool in required_tools:
        required_tool.execute().with_inputs(empty).assert_has_single_job.with_output("output").with_contents_stripped(
            "None"
        )
        required_tool.execute().with_inputs(null_parameter).assert_has_single_job.with_output(
            "output"
        ).with_contents_stripped("None")


@requires_tool_id("gx_select_multiple")
@requires_tool_id("gx_select_multiple_optional")
@requires_tool_id("gx_select_multiple_no_options_validation")
def test_select_multiple_does_not_select_first_by_default(
    required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs
):
    # unlike single selects - no selection is forced and these serve as optional by default
    empty = tool_input_format.when.any({})
    null_parameter = tool_input_format.when.any({"parameter": None})
    for required_tool in required_tools:
        required_tool.execute().with_inputs(empty).assert_has_single_job.with_output("output").with_contents_stripped(
            "None"
        )
        required_tool.execute().with_inputs(null_parameter).assert_has_single_job.with_output(
            "output"
        ).with_contents_stripped("None")


@requires_tool_id("gx_select_multiple")
@requires_tool_id("gx_select_multiple_optional")
def test_select_multiple_empty_list(required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs):
    # an explicit empty list (value_json="[]" in tool tests) selects nothing, like null
    empty_list = tool_input_format.when.any({"parameter": []})
    for required_tool in required_tools:
        required_tool.execute().with_inputs(empty_list).assert_has_single_job.with_output(
            "output"
        ).with_contents_stripped("None")


@requires_tool_id("gx_genomebuild_multiple")
def test_genomebuild_multiple_is_optional_by_default(
    required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    # genomebuild is a SelectToolParameter subclass, so multiple implies optional here too
    for inputs in [tool_input_format.when.any({}), tool_input_format.when.any({"parameter": None})]:
        required_tool.execute().with_inputs(inputs).assert_has_single_job.with_output("output").with_contents_stripped(
            "parameter: None"
        )


@requires_tool_id("gx_select_multiple_one_default")
def test_select_multiple_does_default_to_select_values_marked_as_selected(
    required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs
):
    empty = tool_input_format.when.any({})
    for required_tool in required_tools:
        required_tool.execute().with_inputs(empty).assert_has_single_job.with_output("output").with_contents_stripped(
            "--ex3"
        )


@requires_tool_id("gx_select_multiple_one_default_user")
def test_select_multiple_does_default_to_select_values_marked_as_selected_user(required_tool: RequiredTool):
    required_tool.execute().with_request({}).assert_has_single_job.with_output("output").with_contents_stripped(
        '["--ex3"]'
    )


@requires_tool_id("gx_text")
@requires_tool_id("gx_text_optional_false")
def test_null_to_text_tools(required_tools: list[RequiredTool], tool_input_format: DescribeToolInputs):
    for required_tool in required_tools:
        execute = required_tool.execute().with_inputs(tool_input_format.when.any({}))
        execute.assert_has_single_job.with_output("output").with_contents_stripped("")
        execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})

        execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": None}))
        execute.assert_has_single_job.with_output("output").with_contents_stripped("")
        execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})


@requires_tool_id("gx_text_optional")
def test_null_to_optional_text_tool(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({}))
    execute.assert_has_single_job.with_output("output").with_contents_stripped("")
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": None})

    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": None}))
    execute.assert_has_single_job.with_output("output").with_contents_stripped("")
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": None})


@requires_tool_id("gx_text_empty_validation")
def test_null_to_text_tool_with_validation(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    required_tool.execute().with_inputs(tool_input_format.when.any({})).assert_fails()
    required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": None})).assert_fails()
    required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": ""})).assert_fails()


@requires_tool_id("gx_text_optional_with_empty_default")
def test_optional_text_with_empty_default(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    # absent — all formats resolve to value="" default
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})

    # explicit null
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": None}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": None})

    # explicit empty string
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": ""}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})

    # provided value
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": "hello"}))
    execute.assert_has_single_job.with_output("output").with_contents_stripped("hello")
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": "hello"})


@requires_tool_id("gx_text_optional_regex_validation")
def test_optional_text_with_regex_validation(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    # absent — no value="" default so all formats treat as None
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": None})

    # explicit null
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": None}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": None})

    # explicit empty string — optional so skip regex validation, "" stays as ""
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": ""}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})

    # valid value
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": "0.5"}))
    execute.assert_has_single_job.with_output("output").with_contents_stripped("0.5")
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": "0.5"})

    # invalid value should fail regardless of format
    required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": "abc"})).assert_fails()


@requires_tool_id("gx_text_optional_with_empty_default_regex_validation")
def test_optional_text_with_empty_default_with_regex_validation(
    required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    # absent — all formats resolve to value="" default
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})

    # explicit null
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": None}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": None})

    # explicit empty string — optional so runtime skips regex validation
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": ""}))
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": ""})

    # valid value
    execute = required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": "0.5"}))
    execute.assert_has_single_job.with_output("output").with_contents_stripped("0.5")
    execute.assert_has_single_job.with_output("inputs_json").with_json({"parameter": "0.5"})

    # invalid value should fail regardless of format
    required_tool.execute().with_inputs(tool_input_format.when.any({"parameter": "abc"})).assert_fails()


@requires_tool_id("cat|cat1")
def test_deferred_basic(required_tool: RequiredTool, target_history: TargetHistory):
    has_src_dict = target_history.with_deferred_dataset_for_test_file("1.bed", ext="bed")
    inputs = {
        "input1": has_src_dict.src_dict,
    }
    output = required_tool.execute().with_inputs(inputs).assert_has_single_job.with_single_output
    output.assert_contains("chr1	147962192	147962580	CCDS989.1_cds_0_0_chr1_147962193_r	0	-")


@requires_tool_id("metadata_bam")
def test_deferred_with_metadata_options_filter(required_tool: RequiredTool, target_history: TargetHistory):
    has_src_dict = target_history.with_deferred_dataset_for_test_file("1.bam", ext="bam")
    inputs = {
        "input_bam": has_src_dict.src_dict,
        "ref_names": "chrM",
    }
    required_tool.execute().with_inputs(inputs).assert_has_single_job.with_single_output.with_contents_stripped("chrM")


@requires_tool_id("tool_provided_metadata_13")
def test_legacy_galaxy_json_discovered_bam_gets_index(required_tool: RequiredTool, target_history: TargetHistory):
    has_src_dict = target_history.with_dataset_for_test_file("3.bam", file_type="bam")
    job = required_tool.execute().with_inputs({"input_bam": has_src_dict.src_dict}).assert_has_single_job
    details = job.with_output("__new_primary_file_sample|sample1__").details
    assert details["state"] == "ok", details.get("misc_info")
    assert details["file_ext"] == "bam"
    assert details["metadata_bam_index"]


@requires_tool_id("cat_list")
def test_deferred_multi_input(required_tool: RequiredTool, target_history: TargetHistory):
    has_src_dict_bed = target_history.with_deferred_dataset_for_test_file("1.bed", ext="bed")
    has_src_dict_txt = target_history.with_deferred_dataset_for_test_file("1.txt", ext="txt")
    inputs = {
        "input1": [has_src_dict_bed.src_dict, has_src_dict_txt.src_dict],
    }
    output = required_tool.execute().with_inputs(inputs).assert_has_single_job.with_single_output
    output.assert_contains("chr1	147962192	147962580	CCDS989.1_cds_0_0_chr1_147962193_r	0	-")
    output.assert_contains("chr1    4225    19670")


def _assert_input_is_compressed_fasta_gz(target_history: TargetHistory, has_src_dict) -> None:
    details = target_history._dataset_populator.get_history_dataset_details(
        target_history.id, dataset_id=has_src_dict.id, assert_ok=False
    )
    assert (
        details["file_ext"] == "fasta.gz"
    ), f"Test precondition failed: input HDA was stored as {details['file_ext']!r}, not compressed 'fasta.gz'"


@requires_tool_id("implicit_conversion")
def test_implicit_gz_conversion_sync(required_tool: RequiredTool, target_history: TargetHistory):
    # Upload a compressed fasta.gz HDA (kept compressed, ext=fasta.gz). The tool wants
    # tabular, so this needs a double implicit conversion fasta.gz -> fasta -> tabular.
    has_src_dict = target_history.with_dataset_for_test_file("1.fasta.gz", file_type="fasta.gz")
    _assert_input_is_compressed_fasta_gz(target_history, has_src_dict)
    inputs = {"input1": has_src_dict.src_dict}
    output = required_tool.execute().with_inputs(inputs).assert_has_single_job.with_single_output
    output.assert_contains("hg17")


@requires_tool_id("implicit_conversion")
def test_implicit_gz_conversion_async(required_tool: RequiredTool, target_history: TargetHistory):
    # Same as the sync test above but submitted via the tool-request (async) API. This
    # reproduces the bug where the async path runs the tool against the raw fasta.gz
    # instead of the implicitly-converted (decompressed) dataset.
    has_src_dict = target_history.with_dataset_for_test_file("1.fasta.gz", file_type="fasta.gz")
    inputs = {"input1": has_src_dict.src_dict}
    output = required_tool.execute().with_request(inputs).assert_has_single_job.with_single_output
    output.assert_contains("hg17")


@requires_tool_id("implicit_conversion")
def test_implicit_gz_conversion_async_deferred(required_tool: RequiredTool, target_history: TargetHistory):
    # Same conversion, but the fasta.gz input is a DEFERRED dataset (as the async
    # tool-request test harness stages test data). It is materialized at job time; the
    # question is whether the implicit fasta.gz -> fasta decompression still happens.
    has_src_dict = target_history.with_deferred_dataset_for_test_file("1.fasta.gz", ext="fasta.gz")
    inputs = {"input1": has_src_dict.src_dict}
    output = required_tool.execute().with_request(inputs).assert_has_single_job.with_single_output
    output.assert_contains("hg17")


@requires_tool_id("collection_mixed_param")
def test_combined_mapping_and_subcollection_mapping(
    target_history: TargetHistory, required_tool: RequiredTool, tool_input_format: DescribeToolInputs
):
    hdca = target_history.with_example_list_of_pairs()
    list_hdca = target_history.with_list(contents=["xxx\n", "yyy\n"])
    f1_batch = {"map_over_type": "paired", **hdca.src_dict}
    f2_batch = {**list_hdca.src_dict}
    inputs = (
        tool_input_format.when.flat(
            {"f1": {"batch": True, "values": [f1_batch]}, "f2": {"batch": True, "values": [f2_batch]}}
        )
        .when.nested({"f1": {"batch": True, "values": [f1_batch]}, "f2": {"batch": True, "values": [f2_batch]}})
        .when.request(
            {
                "f1": {"__class__": "Batch", "values": [f1_batch]},
                "f2": {"__class__": "Batch", "values": [f2_batch]},
            }
        )
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("test0").with_contents_stripped("123\n456\nxxx")
    output_collection.assert_has_dataset_element("test1").with_contents_stripped("789\n0ab\nyyy")


@requires_tool_id("cat1")
def test_map_over_dce_on_non_multiple_data_param(
    target_history: TargetHistory,
    required_tool: RequiredTool,
    tool_input_format: DescribeToolInputs,
    dataset_populator: DatasetPopulator,
    dataset_collection_populator: DatasetCollectionPopulator,
    history_id: str,
):
    hdca = target_history.with_example_list_of_pairs()
    collection_details = dataset_populator.get_history_collection_details(history_id, content_id=hdca.id)
    dce_id = collection_details["elements"][0]["id"]
    dce_val = {"src": "dce", "id": dce_id}
    inputs = (
        tool_input_format.when.flat({"input1": {"batch": True, "values": [dce_val]}})
        .when.nested({"input1": {"batch": True, "values": [dce_val]}})
        .when.request({"input1": {"__class__": "Batch", "values": [dce_val]}})
    )
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_n_jobs(2).assert_creates_n_implicit_collections(1)
    output_collection = execute.assert_creates_implicit_collection(0)
    output_collection.assert_has_dataset_element("forward").with_contents_stripped("123")
    output_collection.assert_has_dataset_element("reverse").with_contents_stripped("456")


@requires_tool_id("gx_repeat_optional")
def test_empty_repeat_explicit(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    """Empty repeat as explicit [] executes — tool sees zero repeat instances.

    Contrasts with workflow execution where an absent repeat key in tool_state
    causes Cheetah template failure (see test_wf_conversion_artifacts.py).
    Direct API execution handles both empty [] and absent repeat identically
    because populate_state initializes all params with defaults.
    """
    inputs = tool_input_format.when.flat({}).when.nested({"parameter": []}).when.request({"parameter": []})
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_single_job.with_single_output.containing("length: 0")


@requires_tool_id("gx_repeat_optional")
def test_absent_repeat(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    """Absent repeat key executes via API — populate_state initializes defaults.

    Unlike workflow execution (which uses params_from_strings and skips absent
    keys), direct API execution uses populate_state which initializes all params
    with get_initial_value() before processing inputs. So an absent repeat
    becomes [] and the tool runs fine.
    """
    inputs = tool_input_format.when.any({})
    execute = required_tool.execute().with_inputs(inputs)
    execute.assert_has_single_job.with_single_output.containing("length: 0")


@requires_tool_id("gx_repeat_optional")
def test_repeat_with_instances(required_tool: RequiredTool, tool_input_format: DescribeToolInputs):
    """Repeat with instances provided works across all formats."""
    inputs = (
        tool_input_format.when.flat({"parameter_0|text_parameter": "hello", "parameter_1|text_parameter": "world"})
        .when.nested({"parameter": [{"text_parameter": "hello"}, {"text_parameter": "world"}]})
        .when.request({"parameter": [{"text_parameter": "hello"}, {"text_parameter": "world"}]})
    )
    execute = required_tool.execute().with_inputs(inputs)
    output = execute.assert_has_single_job.with_single_output
    output.containing("length: 2").containing("hello").containing("world")
