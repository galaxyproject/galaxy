import math
from typing import (
    Any,
)

import pytest

from galaxy.tool_util.parameters import (
    DataRequestCollectionUri,
    DataRequestInternalHda,
    DataRequestInternalHdca,
    DataRequestUri,
    decode,
    dereference,
    effective_step_state,
    encode,
    fill_static_defaults,
    from_workflow_execution_state,
    input_models_for_tool_source,
    landing_decode,
    landing_encode,
    LandingRequestInternalToolState,
    LandingRequestToolState,
    MappedCollectionInput,
    RelaxedRequestToolState,
    RequestInternalDereferencedToolState,
    RequestInternalToolState,
    RequestToolState,
    restore_non_finite_floats,
    strictify,
)
from galaxy.tool_util.parser.factory import get_tool_source
from galaxy.tool_util.parser.util import parse_profile_version
from galaxy.tool_util.unittest_utils import functional_test_tool_path
from galaxy.tool_util_models.parameters import (
    BooleanParameterModel,
    ConditionalParameterModel,
    ConditionalWhen,
    DataCollectionParameterModel,
    DataParameterModel,
    SectionParameterModel,
    ToolParameterBundleModel,
)
from .test_parameter_test_cases import tool_source_for

EXAMPLE_ID_1_ENCODED = "123456789abcde"
EXAMPLE_ID_1 = 13
EXAMPLE_ID_2_ENCODED = "123456789abcd2"
EXAMPLE_ID_2 = 14

ID_MAP: dict[int, str] = {
    EXAMPLE_ID_1: EXAMPLE_ID_1_ENCODED,
    EXAMPLE_ID_2: EXAMPLE_ID_2_ENCODED,
}


def test_data_parameter_models_carry_extensions():
    tool_source = get_tool_source(functional_test_tool_path("implicit_conversion_shared_input_y.yml"))
    bundle = input_models_for_tool_source(tool_source)
    assert [p.extensions for p in bundle.parameters if isinstance(p, DataParameterModel)] == [["fasta"], ["tabular"]]


def test_data_collection_parameter_models_carry_extensions():
    bundle = input_models_for_tool_source(tool_source_for("implicit_collection_conversion"))
    (parameter,) = bundle.parameters
    assert isinstance(parameter, DataCollectionParameterModel)
    assert parameter.extensions == ["tabular"]


def test_decode_data():
    tool_source = tool_source_for("parameters/gx_data")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState({"parameter": {"src": "hda", "id": EXAMPLE_ID_1_ENCODED}})
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"]["src"] == "hda"
    assert decoded_state.input_state["parameter"]["id"] == EXAMPLE_ID_1


def test_decode_data_batch():
    tool_source = tool_source_for("parameters/gx_data")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState(
        {"parameter": {"__class__": "Batch", "values": [{"src": "hda", "id": EXAMPLE_ID_1_ENCODED}]}}
    )
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"]["values"][0]["src"] == "hda"
    assert decoded_state.input_state["parameter"]["values"][0]["id"] == EXAMPLE_ID_1


def test_decode_collection():
    tool_source = tool_source_for("parameters/gx_data_collection")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState({"parameter": {"src": "hdca", "id": EXAMPLE_ID_1_ENCODED}})
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"]["src"] == "hdca"
    assert decoded_state.input_state["parameter"]["id"] == EXAMPLE_ID_1


def test_decode_repeat():
    tool_source = tool_source_for("parameters/gx_repeat_data")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState({"parameter": [{"data_parameter": {"src": "hda", "id": EXAMPLE_ID_1_ENCODED}}]})
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"][0]["data_parameter"]["src"] == "hda"
    assert decoded_state.input_state["parameter"][0]["data_parameter"]["id"] == EXAMPLE_ID_1


def test_decode_section():
    tool_source = tool_source_for("parameters/gx_section_data")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState({"parameter": {"data_parameter": {"src": "hda", "id": EXAMPLE_ID_1_ENCODED}}})
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"]["data_parameter"]["src"] == "hda"
    assert decoded_state.input_state["parameter"]["data_parameter"]["id"] == EXAMPLE_ID_1


def test_decode_conditional():
    tool_source = tool_source_for("identifier_in_conditional")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState(
        {"outer_cond": {"multi_input": False, "input1": {"src": "hda", "id": EXAMPLE_ID_1_ENCODED}}}
    )
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["outer_cond"]["input1"]["src"] == "hda"
    assert decoded_state.input_state["outer_cond"]["input1"]["id"] == EXAMPLE_ID_1


def test_multi_data():
    tool_source = tool_source_for("parameters/gx_data_multiple")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestToolState(
        {"parameter": [{"src": "hda", "id": EXAMPLE_ID_1_ENCODED}, {"src": "hda", "id": EXAMPLE_ID_2_ENCODED}]}
    )
    request_state.validate(bundle)
    decoded_state = decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"][0]["src"] == "hda"
    assert decoded_state.input_state["parameter"][0]["id"] == EXAMPLE_ID_1
    assert decoded_state.input_state["parameter"][1]["src"] == "hda"
    assert decoded_state.input_state["parameter"][1]["id"] == EXAMPLE_ID_2

    encoded_state = encode(decoded_state, bundle, _fake_encode)
    assert encoded_state.input_state["parameter"][0]["src"] == "hda"
    assert encoded_state.input_state["parameter"][0]["id"] == EXAMPLE_ID_1_ENCODED
    assert encoded_state.input_state["parameter"][1]["src"] == "hda"
    assert encoded_state.input_state["parameter"][1]["id"] == EXAMPLE_ID_2_ENCODED


def test_encode_optional_data_collection_none():
    tool_source = tool_source_for("parameters/gx_data_collection_optional")
    bundle = input_models_for_tool_source(tool_source)
    internal_state = RequestInternalToolState({"parameter": None})
    encoded_state = encode(internal_state, bundle, _fake_encode)
    assert encoded_state.input_state["parameter"] is None


def test_landing_encode_data():
    tool_source = tool_source_for("parameters/gx_data")
    bundle = input_models_for_tool_source(tool_source)
    request_state = LandingRequestToolState({"parameter": {"src": "hda", "id": EXAMPLE_ID_1_ENCODED}})
    request_state.validate(bundle)
    decoded_state = landing_decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"]["src"] == "hda"
    assert decoded_state.input_state["parameter"]["id"] == EXAMPLE_ID_1

    encoded_state = landing_encode(decoded_state, bundle, _fake_encode)
    assert encoded_state.input_state["parameter"]["src"] == "hda"
    assert encoded_state.input_state["parameter"]["id"] == EXAMPLE_ID_1_ENCODED


def test_landing_encode_data_batch():
    tool_source = tool_source_for("parameters/gx_data")
    bundle = input_models_for_tool_source(tool_source)
    request_state = LandingRequestToolState(
        {"parameter": {"__class__": "Batch", "values": [{"src": "hda", "id": EXAMPLE_ID_1_ENCODED}]}}
    )
    request_state.validate(bundle)
    decoded_state = landing_decode(request_state, bundle, _fake_decode)
    assert decoded_state.input_state["parameter"]["values"][0]["src"] == "hda"
    assert decoded_state.input_state["parameter"]["values"][0]["id"] == EXAMPLE_ID_1

    encoded_state = landing_encode(decoded_state, bundle, _fake_encode)
    assert encoded_state.input_state["parameter"]["values"][0]["src"] == "hda"
    assert encoded_state.input_state["parameter"]["values"][0]["id"] == EXAMPLE_ID_1_ENCODED


def test_landing_encode_unset_optional_data():
    for tool_name in ["gx_data_optional", "gx_data_collection_optional"]:
        bundle = input_models_for_tool_source(tool_source_for(f"parameters/{tool_name}"))
        decoded_state = LandingRequestInternalToolState({"parameter": None})
        encoded_state = landing_encode(decoded_state, bundle, _fake_encode)
        assert encoded_state.input_state["parameter"] is None


def test_dereference():
    tool_source = tool_source_for("parameters/gx_data")
    bundle = input_models_for_tool_source(tool_source)
    raw_request_state = {"parameter": {"src": "url", "url": "gxfiles://mystorage/1.bed", "ext": "bed"}}
    request_state = RequestInternalToolState(raw_request_state)
    request_state.validate(bundle)

    exception: Exception | None = None
    try:
        # quickly verify this request needs to be dereferenced
        bad_state = RequestInternalDereferencedToolState(raw_request_state)
        bad_state.validate(bundle)
    except Exception as e:
        exception = e
    assert exception is not None

    dereferenced_state = dereference(request_state, bundle, _fake_dereference, _fake_collection_deference)
    assert isinstance(dereferenced_state, RequestInternalDereferencedToolState)
    dereferenced_state.validate(bundle)


def test_restore_non_finite_floats():
    tool_source = tool_source_for("parameters/gx_float")
    bundle = input_models_for_tool_source(tool_source)
    # safe_dumps encodes non-finite floats as sentinel strings so API payloads stay valid
    # JSON - the persisted request state keeps that encoding and must be decoded before use.
    request_state = RequestInternalToolState({"parameter": "__Infinity__"})
    restored = restore_non_finite_floats(request_state, bundle)
    assert restored.input_state["parameter"] == float("inf")

    request_state = RequestInternalToolState({"parameter": "__-Infinity__"})
    restored = restore_non_finite_floats(request_state, bundle)
    assert restored.input_state["parameter"] == float("-inf")

    request_state = RequestInternalToolState({"parameter": "__NaN__"})
    restored = restore_non_finite_floats(request_state, bundle)
    assert math.isnan(restored.input_state["parameter"])

    request_state = RequestInternalToolState({"parameter": 1.5})
    restored = restore_non_finite_floats(request_state, bundle)
    assert restored.input_state["parameter"] == 1.5


def test_restore_non_finite_floats_leaves_text_alone():
    tool_source = tool_source_for("parameters/gx_text")
    bundle = input_models_for_tool_source(tool_source)
    request_state = RequestInternalToolState({"parameter": "__Infinity__"})
    restored = restore_non_finite_floats(request_state, bundle)
    assert restored.input_state["parameter"] == "__Infinity__"


def test_dereference_resolves_url_default():
    bundle = ToolParameterBundleModel(
        parameters=[
            DataParameterModel(
                type="data",
                name="parameter",
                url_default="https://example.com/1.bed",
            )
        ]
    )

    # The data input is absent from the request - dereference materializes the url_default.
    dereferenced_state = _strict_async_decode_and_dereference({}, bundle)

    assert dereferenced_state.input_state == {"parameter": {"src": "hda", "id": EXAMPLE_ID_1}}


def test_request_internal_records_absent_url_default():
    bundle = ToolParameterBundleModel(
        parameters=[
            DataParameterModel(
                type="data",
                name="parameter",
                url_default="https://example.com/1.bed",
            )
        ]
    )

    # The persisted request_internal state must record the absent input as absent - the
    # url_default is only resolved later, at dereference time (above), never baked in here.
    request_state = RequestToolState({})
    request_state.validate(bundle)
    request_internal_state = decode(request_state, bundle, _fake_decode)
    request_internal_state.validate(bundle)
    assert "parameter" not in request_internal_state.input_state


def test_dereference_section_url_default():
    bundle = ToolParameterBundleModel(
        parameters=[
            SectionParameterModel(
                type="section",
                name="section_parameter",
                parameters=[
                    DataParameterModel(
                        type="data",
                        name="data_parameter",
                        url_default="https://example.com/1.bed",
                    )
                ],
            )
        ]
    )

    dereferenced_state = _strict_async_decode_and_dereference({}, bundle)

    assert dereferenced_state.input_state == {
        "section_parameter": {"data_parameter": {"src": "hda", "id": EXAMPLE_ID_1}}
    }


def test_dereference_conditional_url_default():
    bundle = ToolParameterBundleModel(
        parameters=[
            ConditionalParameterModel(
                type="conditional",
                name="conditional_parameter",
                test_parameter=BooleanParameterModel(type="boolean", name="test_parameter"),
                whens=[
                    ConditionalWhen(
                        discriminator=False,
                        is_default_when=True,
                        parameters=[
                            DataParameterModel(
                                type="data",
                                name="data_parameter",
                                url_default="https://example.com/1.bed",
                            )
                        ],
                    ),
                    ConditionalWhen(discriminator=True, is_default_when=False, parameters=[]),
                ],
            )
        ]
    )

    dereferenced_state = _strict_async_decode_and_dereference({}, bundle)

    # The conditional's default (absent) when is selected and its url_default data input is
    # materialized; the boolean discriminator is not a url default so it stays unfilled here.
    assert dereferenced_state.input_state == {
        "conditional_parameter": {
            "data_parameter": {"src": "hda", "id": EXAMPLE_ID_1},
        }
    }


MAPPED_HDCA = MappedCollectionInput(src="hdca", id=EXAMPLE_ID_1)
MAPPED_HDCA_BATCH = {"__class__": "Batch", "values": [{"src": "hdca", "id": EXAMPLE_ID_1}], "linked": True}


@pytest.mark.parametrize(
    "tool_path, mapped_path, resolved_state, expected_state",
    [
        pytest.param(
            "top_level_data",
            "library|f1",
            {"library": {"type": "no", "f1": None, "f2": "text"}},
            {"library": {"type": "no", "f1": MAPPED_HDCA_BATCH, "f2": "text"}},
            id="conditional",
        ),
        pytest.param(
            "parameters/gx_section_data",
            "parameter|data_parameter",
            {"parameter": {"data_parameter": None}},
            {"parameter": {"data_parameter": MAPPED_HDCA_BATCH}},
            id="section",
        ),
        pytest.param(
            "parameters/gx_repeat_data",
            "parameter_0|data_parameter",
            {"parameter": [{"data_parameter": None}]},
            {"parameter": [{"data_parameter": MAPPED_HDCA_BATCH}]},
            id="repeat",
        ),
    ],
)
def test_from_workflow_execution_state_wraps_nested_mapped_input_in_batch(
    tool_path, mapped_path, resolved_state, expected_state
):
    bundle = input_models_for_tool_source(tool_source_for(tool_path))

    request_internal = from_workflow_execution_state(resolved_state, {mapped_path: MAPPED_HDCA}, bundle)

    assert request_internal.input_state == expected_state


def test_from_workflow_execution_state_keeps_nested_input_named_like_a_mapped_one():
    # A mapped top-level "f1" says nothing about the conditional's "library|f1".
    bundle = input_models_for_tool_source(tool_source_for("top_level_data"))
    resolved_state = {"library": {"type": "no", "f1": {"src": "hda", "id": EXAMPLE_ID_2}, "f2": "text"}}

    request_internal = from_workflow_execution_state(resolved_state, {"f1": MAPPED_HDCA}, bundle)

    assert request_internal.input_state == resolved_state


def test_effective_step_state_takes_job_values_at_dataset_batches():
    batch = {"__class__": "Batch", "values": [{"src": "hda", "id": 1}, {"src": "hda", "id": 2}]}
    request_state = {"section": {"input": batch, "threshold": 4}, "repeat": [{"input": batch}], "flag": True}
    job_state = {
        "section": {"input": {"src": "hda", "id": 2}, "threshold": 4},
        "repeat": [{"input": {"src": "hda", "id": 2}}],
        "flag": True,
    }

    assert effective_step_state(request_state, job_state) == job_state


def test_effective_step_state_keeps_dataset_batches_linked_with_a_map_over():
    dataset_batch = {"__class__": "Batch", "values": [{"src": "hda", "id": 1}, {"src": "hda", "id": 2}]}
    collection_batch = {"__class__": "Batch", "values": [{"src": "hdca", "id": 7}]}
    request_state = {"a": dataset_batch, "b": collection_batch}
    job_state = {"a": {"src": "hda", "id": 2}, "b": {"src": "dce", "id": 21}}

    assert effective_step_state(request_state, job_state) == request_state


def test_effective_step_state_splits_unlinked_dataset_batches_from_a_map_over():
    dataset_batch = {
        "__class__": "Batch",
        "linked": False,
        "values": [{"src": "hda", "id": 1}, {"src": "hda", "id": 2}],
    }
    collection_batch = {"__class__": "Batch", "values": [{"src": "hdca", "id": 7}], "linked": True}
    request_state = {"a": dataset_batch, "b": collection_batch}
    job_state = {"a": {"src": "hda", "id": 2}, "b": {"src": "dce", "id": 21}}

    assert effective_step_state(request_state, job_state) == {"a": {"src": "hda", "id": 2}, "b": collection_batch}


def test_effective_step_state_keeps_request_values_outside_batches():
    request_state = {"input": {"src": "hda", "id": 1}, "threshold": 4, "optional": None}
    job_state = {"input": {"src": "hda", "id": 1}, "threshold": 4, "optional": None, "default_filled": 3}

    assert effective_step_state(request_state, job_state) == request_state


def test_fill_defaults():
    with_defaults = fill_state_for({}, "parameters/gx_int")
    assert with_defaults["parameter"] == 1
    with_defaults = fill_state_for({}, "parameters/gx_float")
    assert with_defaults["parameter"] == 1.0
    with_defaults = fill_state_for({}, "parameters/gx_numeric_zero_user_y")
    assert with_defaults == {"integer": 0, "float": 0.0, "optional_integer": 0, "optional_float": 0.0}
    with_defaults = fill_state_for({}, "parameters/gx_boolean")
    assert with_defaults["parameter"] is False
    with_defaults = fill_state_for({}, "parameters/gx_boolean_optional")
    # Profiles before 26.2 keep reporting false for an unset optional boolean.
    assert with_defaults["parameter"] is False
    with_defaults = fill_state_for({}, "parameters/gx_boolean_optional_26_2")
    assert with_defaults["parameter"] is None
    with_defaults = fill_state_for({}, "parameters/gx_boolean_checked")
    assert with_defaults["parameter"] is True
    with_defaults = fill_state_for({}, "parameters/gx_boolean_optional_checked")
    assert with_defaults["parameter"] is True

    with_defaults = fill_state_for({}, "parameters/gx_conditional_boolean")
    assert with_defaults["conditional_parameter"]["test_parameter"] is False
    assert with_defaults["conditional_parameter"]["boolean_parameter"] is False

    with_defaults = fill_state_for({"conditional_parameter": {}}, "parameters/gx_conditional_boolean")
    assert with_defaults["conditional_parameter"]["test_parameter"] is False
    assert with_defaults["conditional_parameter"]["boolean_parameter"] is False

    with_defaults = fill_state_for(
        {"input": {"src": "hda", "id": EXAMPLE_ID_1}}, "parameters/gx_conditional_boolean_implicit"
    )
    assert with_defaults["conditional_parameter"] == {"test_parameter": False}

    with_defaults = fill_state_for({}, "parameters/gx_repeat_boolean")
    assert len(with_defaults["parameter"]) == 0
    with_defaults = fill_state_for({"parameter": [{}]}, "parameters/gx_repeat_boolean")
    assert len(with_defaults["parameter"]) == 1
    instance_state = with_defaults["parameter"][0]
    assert instance_state["boolean_parameter"] is False

    with_defaults = fill_state_for({}, "parameters/gx_repeat_boolean_min")
    assert len(with_defaults["parameter"]) == 2
    assert with_defaults["parameter"][0]["boolean_parameter"] is False
    assert with_defaults["parameter"][1]["boolean_parameter"] is False
    with_defaults = fill_state_for({"parameter": [{}, {}]}, "parameters/gx_repeat_boolean_min")
    assert len(with_defaults["parameter"]) == 2
    assert with_defaults["parameter"][0]["boolean_parameter"] is False
    assert with_defaults["parameter"][1]["boolean_parameter"] is False
    with_defaults = fill_state_for({"parameter": [{}]}, "parameters/gx_repeat_boolean_min")
    assert with_defaults["parameter"][0]["boolean_parameter"] is False
    assert with_defaults["parameter"][1]["boolean_parameter"] is False

    with_defaults = fill_state_for({}, "parameters/gx_section_boolean")
    assert with_defaults["parameter"]["boolean_parameter"] is False

    with_defaults = fill_state_for({}, "parameters/gx_drill_down_exact_with_selection")
    assert with_defaults["parameter"] == "aba"

    with_defaults = fill_state_for({}, "parameters/gx_hidden")
    assert with_defaults["parameter"] == "moo"

    with_defaults = fill_state_for({}, "parameters/gx_genomebuild_optional")
    assert with_defaults["parameter"] is None

    # ``<param type="color" value="" optional="true">`` is the legacy "no default color"
    # convention (see tools-iuc arriba color1). The empty string default would trip the
    # color validator on the job-internal model, so ``_fill_default_for`` must emit None
    # instead. Regression for the async CI ``Invalid color value ''`` failures.
    with_defaults = fill_state_for({}, "parameters/gx_color_optional_no_default")
    assert with_defaults["parameter"] is None

    with_defaults = fill_state_for({}, "parameters/gx_select")
    assert with_defaults["parameter"] == "--ex1"

    with_defaults = fill_state_for({}, "parameters/gx_select_optional")
    assert with_defaults["parameter"] is None

    with_defaults = fill_state_for({}, "parameters/gx_select_multiple")
    assert with_defaults["parameter"] is None

    with_defaults = fill_state_for({}, "parameters/gx_select_multiple_optional")
    assert with_defaults["parameter"] is None

    with_defaults = fill_state_for({}, "parameters/gx_select_multiple_one_default")
    assert with_defaults["parameter"] == ["--ex3"]

    # Do not fill in dynamic defaults... these require a Galaxy runtime.
    with_defaults = fill_state_for({}, "remove_value", partial=True)
    assert "choose_value" not in with_defaults

    with_defaults = fill_state_for(
        {"single": {"src": "hda", "id": 4}}, "select_from_dataset_in_conditional", partial=True
    )
    assert with_defaults["cond"]["cond"] == "single"
    assert with_defaults["cond"]["inner_cond"]["inner_cond"] == "single"

    # dynamic parameters should just stay empty - null would cause runtime to skip over population
    with_defaults = fill_state_for({}, "parameters/gx_select_dynamic", partial=True)
    assert "parameter" not in with_defaults

    # dynamic parameters should just stay empty - null would cause runtime to skip over population
    with_defaults = fill_state_for(
        {"conditional_parameter": {"test_parameter": False}},
        "parameters/gx_conditional_boolean_discriminate_on_string_value",
    )
    assert "conditional_parameter" in with_defaults
    assert "boolean_parameter" in with_defaults["conditional_parameter"]
    assert with_defaults["conditional_parameter"]["boolean_parameter"] is False


def test_strictify():
    strict_state = strictify_for({"parameter": 1}, "parameters/gx_int")
    assert strict_state["parameter"] == 1

    strict_state = strictify_for({}, "parameters/gx_text_optional_false")
    assert strict_state["parameter"] == ""

    strict_state = strictify_for({"parameter": None}, "parameters/gx_text_optional_false")
    assert strict_state["parameter"] == ""


def strictify_for(tool_state: dict[str, Any], tool_path: str) -> dict[str, Any]:
    tool_source = tool_source_for(tool_path)
    bundle = input_models_for_tool_source(tool_source)
    relaxed_state = RelaxedRequestToolState(tool_state)
    relaxed_state.validate(bundle)
    return strictify(relaxed_state, bundle).input_state


# Maps each url-src / url_default fixture URL to the HDA id a real dereference would mint.
# Keying on the URL (rather than returning a constant) makes the dereference tests assert the
# *configured* URL actually reached the dereference boundary - an unexpected/empty URL raises
# KeyError instead of silently passing.
URL_ID_MAP: dict[str, int] = {
    "https://example.com/1.bed": EXAMPLE_ID_1,
    "gxfiles://mystorage/1.bed": EXAMPLE_ID_2,
}


def _fake_dereference(input: DataRequestUri) -> DataRequestInternalHda:
    return DataRequestInternalHda(id=URL_ID_MAP[input.url], src="hda")


def _fake_collection_deference(input: DataRequestCollectionUri) -> DataRequestInternalHdca:
    return DataRequestInternalHdca(id=EXAMPLE_ID_1, src="hdca")


def _fake_decode(input: str) -> int:
    return next(key for key, value in ID_MAP.items() if value == input)


def _fake_encode(input: int) -> str:
    return ID_MAP[input]


def _strict_async_decode_and_dereference(
    tool_state: dict[str, Any], bundle: ToolParameterBundleModel
) -> RequestInternalDereferencedToolState:
    request_state = RequestToolState(tool_state)
    request_state.validate(bundle)
    request_internal_state = decode(request_state, bundle, _fake_decode)
    return dereference(request_internal_state, bundle, _fake_dereference, _fake_collection_deference)


def fill_state_for(tool_state: dict[str, Any], tool_path: str, partial: bool = False) -> dict[str, Any]:
    tool_source = tool_source_for(tool_path)
    bundle = input_models_for_tool_source(tool_source)
    profile = parse_profile_version(tool_source)
    internal_state = fill_static_defaults(tool_state, bundle, profile, partial=partial)
    return internal_state
