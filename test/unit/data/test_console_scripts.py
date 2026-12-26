"""Load every console script that galaxy-data declares."""

import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from galaxy.util import galaxy_directory

PYPROJECT = Path(galaxy_directory()) / "packages" / "data" / "pyproject.toml"
SCRIPTS = tomllib.loads(PYPROJECT.read_text())["project"]["scripts"]


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_console_script_loads(name):
    assert callable(EntryPoint(name=name, group="console_scripts", value=SCRIPTS[name]).load())
