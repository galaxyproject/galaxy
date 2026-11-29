"""The metadata entry point configures its interpreter on import, so it is only imported in subprocesses here."""

import json
import os
import subprocess
import sys
from importlib.util import find_spec

import pytest

LAZY_IMPORTS_ENV = "GALAXY_SET_METADATA_LAZY_IMPORTS"

PROBE = """
import json
import sys

import galaxy.job_execution.set_metadata as entry_point

state = {"before": sorted(sys.modules)}
# Resolves the import of the metadata implementation where it was deferred.
entry_point._set_metadata
state["after"] = sorted(sys.modules)
state["lazy_imports"] = sys.get_lazy_imports() if hasattr(sys, "get_lazy_imports") else None
print(json.dumps(state))
"""

MAPPER_PROBE = """
import json

from sqlalchemy import event
from sqlalchemy.orm import Mapper

import galaxy.job_execution.set_metadata as entry_point
from galaxy import model

entry_point._configure_mappers_on_first_use()
dataset = model.Dataset()
hda = model.HistoryDatasetAssociation(dataset=dataset)
state = {"related": dataset.history_associations == [hda]}
configure_runs = []
event.listen(Mapper, "before_configured", lambda: configure_runs.append(1))
model.Dataset()
state["configure_runs"] = len(configure_runs)
state["configured"] = sorted(mapper.class_.__name__ for mapper in model.mapper_registry.mappers if mapper.configured)
print(json.dumps(state))
"""

requires_lazy_imports = pytest.mark.skipif(sys.version_info < (3, 15), reason="needs lazy imports (PEP 810)")


def probe_entry_point(probe=PROBE, **environ):
    env = {key: value for key, value in os.environ.items() if key not in (LAZY_IMPORTS_ENV, "PYDANTIC_DISABLE_PLUGINS")}
    env["PYTHONPATH"] = os.pathsep.join(path for path in sys.path if path)
    env.update(environ)
    output = subprocess.check_output([sys.executable, "-c", probe], env=env, text=True)
    return json.loads(output.splitlines()[-1])


@pytest.mark.skipif(
    find_spec("logfire") is None, reason="logfire, the pydantic plugin in Galaxy's environment, is not installed"
)
def test_pydantic_plugins_are_not_loaded():
    # Import eagerly on every Python, so that pydantic models are built.
    eager = {LAZY_IMPORTS_ENV: "normal"}
    state = probe_entry_point(**eager)
    assert "pydantic" in state["after"]
    assert "logfire" not in state["after"]
    assert "logfire" in probe_entry_point(PYDANTIC_DISABLE_PLUGINS="", **eager)["after"]


@requires_lazy_imports
def test_galaxy_imports_are_deferred():
    state = probe_entry_point()
    assert state["lazy_imports"] == "all"
    assert "galaxy.model" not in state["before"]
    assert "galaxy.metadata.set_metadata" in state["after"]
    # Nothing sets metadata here, so nothing needs the API schema.
    assert "galaxy.schema.schema" not in state["after"]


@requires_lazy_imports
def test_lazy_imports_can_be_switched_off():
    state = probe_entry_point(**{LAZY_IMPORTS_ENV: "normal"})
    assert state["lazy_imports"] == "normal"
    assert "galaxy.model" in state["before"]


def test_mappers_are_configured_on_first_use():
    state = probe_entry_point(MAPPER_PROBE)
    assert state["related"]
    assert "Dataset" in state["configured"]
    assert "HistoryDatasetAssociation" in state["configured"]
    assert "User" not in state["configured"]
    # Creating more objects does not walk the mappers that were left out again.
    assert state["configure_runs"] == 0
