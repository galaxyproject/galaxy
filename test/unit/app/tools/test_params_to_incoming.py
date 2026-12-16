"""Tests for :func:`galaxy.tools.parameters.params_to_incoming`."""

import pytest

from galaxy.tools.parameters import params_to_incoming
from galaxy.tools.parameters.basic import (
    SelectToolParameter,
    TextToolParameter,
)
from galaxy.tools.parameters.grouping import (
    Conditional,
    ConditionalWhen,
)
from galaxy.util import XML


def _conditional() -> Conditional:
    conditional = Conditional("cond")
    conditional.test_param = SelectToolParameter(
        None,
        XML('<param name="mode" type="select"><option value="a">A</option><option value="b">B</option></param>'),
    )
    for case_value in ("a", "b"):
        case = ConditionalWhen()
        case.value = case_value
        case.inputs = {
            f"{case_value}_text": TextToolParameter(None, XML(f'<param name="{case_value}_text" type="text"/>'))
        }
        conditional.cases.append(case)
    return conditional


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("b", {"cond|mode": "b", "cond|b_text": "value"}),
        # A selector without a matching case, e.g. a dynamic select with no options left on this server.
        (None, {"cond|mode": None}),
    ],
)
def test_conditional_flattens_selected_case(mode, expected):
    incoming: dict = {}

    params_to_incoming(incoming, {"cond": _conditional()}, {"cond": {"mode": mode, "b_text": "value"}}, app=None)

    assert incoming == expected
