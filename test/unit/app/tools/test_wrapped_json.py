from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

import pytest

from galaxy.job_execution.compute_environment import ComputeEnvironment
from galaxy.tools.parameters.basic import (
    BooleanToolParameter,
    TextToolParameter,
)
from galaxy.tools.parameters.grouping import (
    Conditional,
    ConditionalWhen,
)
from galaxy.tools.parameters.wrapped_json import json_wrap
from galaxy.tools.wrappers import (
    DatasetFilenameWrapper,
    InputValueWrapper,
)
from galaxy.util import XML

COMPUTE_PATH = "/pulsar/staging/1/inputs/dataset_1.dat"


class _Dataset:
    def __init__(self, path, extension):
        self.path = path
        self.extension = extension
        self.ext = extension
        self.id = 1
        self.metadata = {}
        self.has_deferred_data = False

    def get_file_name(self, sync_cache=True):
        return self.path

    def to_dict(self):
        return {"file_ext": self.extension, "file_size": 0, "name": "input"}


class _ComputeEnvironment:
    def input_path_rewrite(self, dataset):
        return COMPUTE_PATH

    def input_extension_rewrite(self, dataset):
        return None

    def input_metadata_files_rewrite(self, dataset):
        return None


def _wrap(tmp_path, contents, extension, load_contents):
    path = tmp_path / "dataset_1.dat"
    path.write_text(contents)
    wrapper = DatasetFilenameWrapper(
        cast(Any, _Dataset(str(path), extension)),
        compute_environment=cast(ComputeEnvironment, _ComputeEnvironment()),
    )
    assert str(wrapper) == COMPUTE_PATH
    data_input = SimpleNamespace(name="input1", type="data", multiple=False, load_contents=load_contents)
    return json_wrap({"input1": data_input}, {"input1": wrapper}, 24.0, handle_files="OBJECT")


def test_load_contents_reads_galaxy_file_before_compute_path_exists(tmp_path):
    assert _wrap(tmp_path, "a line\n", "txt", load_contents=64)["input1"]["contents"] == "a line\n"


def test_null_expression_json_read_before_compute_path_exists(tmp_path):
    assert _wrap(tmp_path, "null", "expression.json", load_contents=0)["input1"] is None


def _boolean_conditional():
    conditional = Conditional("cond")
    conditional.test_param = BooleanToolParameter(
        None, XML('<param name="flag" type="boolean" truevalue="--flag" falsevalue="--no-flag"/>')
    )
    for case_value in ("--flag", "--no-flag"):
        case = ConditionalWhen()
        case.value = case_value
        case.inputs = {
            f"{case_value[2:]}_text": TextToolParameter(None, XML(f'<param name="{case_value[2:]}_text" type="text"/>'))
        }
        conditional.cases.append(case)
    return conditional


@pytest.mark.parametrize(
    "flag,expected",
    [
        (True, {"flag": True, "flag_text": "on"}),
        (False, {"flag": False, "no-flag_text": "off"}),
    ],
)
def test_conditional_case_follows_wrapped_boolean_test_value(flag, expected):
    conditional = _boolean_conditional()
    test_param = conditional.test_param
    assert test_param is not None
    values = {
        "flag": InputValueWrapper(test_param, flag),
        "flag_text": InputValueWrapper(conditional.cases[0].inputs["flag_text"], "on"),
        "no-flag_text": InputValueWrapper(conditional.cases[1].inputs["no-flag_text"], "off"),
    }

    assert json_wrap({"cond": conditional}, {"cond": values}, 24.0) == {"cond": expected}
