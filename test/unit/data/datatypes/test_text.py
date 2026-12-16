from unittest import TestCase

from galaxy.datatypes.sniff import get_test_fname
from galaxy.datatypes.text import Ipynb, Topas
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


def test_topas_sniffer_positive():
    assert Topas().sniff(get_test_fname("OneBox.topas")) is True


def test_topas_sniffer_negative():
    assert Topas().sniff(get_test_fname("Si.param")) is False
    assert Topas().sniff(get_test_fname("temp.txt")) is False
