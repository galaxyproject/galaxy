from unittest import TestCase

import pytest

from galaxy.datatypes.sniff import FilePrefix
from galaxy.datatypes.text import (
    Ipynb,
    Topas,
)
from .util import get_input_files


class TestIpynbSniffer(TestCase):
    """Test the Jupyter notebook (Ipynb) datatype sniffer"""

    def setUp(self):
        self.ipynb_sniffer = Ipynb()

    def test_empty_metadata_bug_fix(self):
        """Test the specific bug fix: empty metadata dict should not cause rejection"""
        with get_input_files("1.ipynb") as input_files:
            notebook = input_files[0]
            assert self.ipynb_sniffer.sniff(notebook) is True  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "content, expected",
    [
        pytest.param('includeFile = base.txt\ns:Ge/Box/Material = "Air"\n', True, id="include"),
        pytest.param("Ge/Box/HLX = 3. m\n", True, id="untyped"),
        pytest.param("dc:Ge/Box/RotX = 0. deg\n", True, id="changeable"),
        pytest.param('INCLUDEFILE = base.txt\nS:ge/box/material = "Air"\nGE/Box/HLX = 3. m\n', True, id="mixed-case"),
        pytest.param("includeFile = base.txt\n", False, id="include-only"),
        pytest.param("s:foo = bar\ni:n = 1\n", False, id="no-slash-in-names"),
        pytest.param("v:Ge/Box/HLX = 3. m\n", False, id="unknown-type"),
        pytest.param("d:Ge/Box/HLX = 3. m\nfoo = bar\n", False, id="other-assignment"),
    ],
)
def test_topas_sniffer(tmp_path, content, expected):
    path = tmp_path / "input.txt"
    path.write_text(content)
    assert Topas().sniff_prefix(FilePrefix(str(path))) is expected
