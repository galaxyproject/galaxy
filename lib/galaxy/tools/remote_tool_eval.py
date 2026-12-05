import json
import os
import shutil
import tempfile
import traceback
from collections.abc import Callable
from typing import (
    NamedTuple,
)

from galaxy.datatypes.registry import Registry
from galaxy.files import ConfiguredFileSources
from galaxy.job_execution.compute_environment import (
    ComputeEnvironment,
    ProtectedInputsComputeEnvironment,
    RemoteComputeEnvironment,
)
from galaxy.job_execution.protection import ProtectionPlan
from galaxy.job_execution.setup import JobIO
from galaxy.managers.dbkeys import GenomeBuilds
from galaxy.metadata import (
    job_metadata_directory,
    REMOTE_COMMAND_LINE_FILE,
)
from galaxy.metadata.set_metadata import (
    get_metadata_params,
    validate_and_load_datatypes_config,
)
from galaxy.model import store
from galaxy.model.store import SessionlessContext
from galaxy.structured_app import MinimalToolApp
from galaxy.tools import (
    create_tool_from_representation,
    evaluation,
)
from galaxy.tools.data import (
    from_dict,
    ToolDataTableManager,
)
from galaxy.util.bunch import Bunch


class ToolAppConfig(NamedTuple):
    name: str
    tool_data_path: str
    galaxy_data_manager_data_path: str
    nginx_upload_path: str
    len_file_path: str
    builds_file_path: str
    root: str
    is_admin_user: Callable
    admin_users: list = []
    expose_dataset_path: bool = False


class ToolApp(MinimalToolApp):
    """Dummy App that allows loading tools"""

    name = "tool_app"
    is_webapp = False

    def __init__(
        self,
        sa_session: SessionlessContext,
        tool_app_config: ToolAppConfig,
        datatypes_registry: Registry,
        tool_data_table_manager: ToolDataTableManager,
        file_sources: ConfiguredFileSources,
    ):
        # For backward compatibility we need both context and session attributes that point to sa_session.
        self.model = Bunch(context=sa_session, session=sa_session)
        self.config = tool_app_config
        self.datatypes_registry = datatypes_registry
        # Job files are resolved through compute_environment.json, without an object store.
        self.object_store = None  # type: ignore[assignment]
        self.genome_builds = GenomeBuilds(self)
        self._tool_data_tables = tool_data_table_manager
        self.file_sources = file_sources
        self.biotools_metadata_source = None
        self.security = None  # type: ignore[assignment]

    @property
    def tool_data_tables(self) -> ToolDataTableManager:
        return self._tool_data_tables


def evaluate_tool(tmpdir: str, working_directory: str, import_store_directory: str) -> None:
    metadata_params = get_metadata_params(working_directory)
    datatypes_config = metadata_params["datatypes_config"]
    if not os.path.exists(datatypes_config):
        datatypes_config = os.path.join(working_directory, "configs", datatypes_config)
    datatypes_registry = validate_and_load_datatypes_config(datatypes_config)
    import_store = store.imported_store_for_metadata(import_store_directory)
    assert isinstance(import_store.sa_session, SessionlessContext)
    # TODO: clean up random places from which we read files in the working directory
    job_io = JobIO.from_json(os.path.join(import_store_directory, "job_io.json"), sa_session=import_store.sa_session)
    tool_app_config = ToolAppConfig(
        name="tool_app",
        tool_data_path=job_io.tool_data_path,
        galaxy_data_manager_data_path=job_io.galaxy_data_manager_data_path,
        nginx_upload_path=tmpdir,
        len_file_path=job_io.len_file_path,
        builds_file_path=job_io.builds_file_path,
        root=tmpdir,
        is_admin_user=lambda _: job_io.user_context.is_admin,
    )
    with open(os.path.join(import_store_directory, "tool_data_tables.json")) as data_tables_json:
        tdtm = from_dict(json.load(data_tables_json))
    app = ToolApp(
        sa_session=import_store.sa_session,
        tool_app_config=tool_app_config,
        datatypes_registry=datatypes_registry,
        tool_data_table_manager=tdtm,
        file_sources=job_io.file_sources,
    )
    # TODO: could try to serialize just a minimal tool variant instead of the whole thing ?
    tool = create_tool_from_representation(
        app=app,
        raw_tool_source=job_io.tool_source,
        tool_dir=job_io.tool_dir,
        tool_source_class=job_io.tool_source_class,
    )
    evaluator_class = (
        evaluation.RemoteUserToolEvaluator if tool.uses_user_tool_evaluator else evaluation.RemoteToolEvaluator
    )
    tool_evaluator = evaluator_class(app=app, tool=tool, job=job_io.job, local_working_directory=working_directory)
    with open(os.path.join(import_store_directory, "compute_environment.json")) as f:
        compute_environment: ComputeEnvironment = RemoteComputeEnvironment(
            job_io=job_io, job=job_io.job, paths=json.load(f)
        )
    if job_io.protection_plan_path:
        # compute_environment.json only has the metadata files inputs have, not the ones the job creates.
        compute_environment = ProtectedInputsComputeEnvironment(
            compute_environment, ProtectionPlan.read(job_io.protection_plan_path)
        )
    tool_evaluator.set_compute_environment(compute_environment=compute_environment)
    with open(os.path.join(working_directory, "tool_script.sh"), "a") as out:
        command_line, version_command_line, extra_filenames, environment_variables, *_ = tool_evaluator.build()
        out.write(f"{version_command_line or ''}{command_line}")
    command_line_path = os.path.join(job_metadata_directory(working_directory), REMOTE_COMMAND_LINE_FILE)
    os.makedirs(os.path.dirname(command_line_path), exist_ok=True)
    with open(command_line_path, "w") as out:
        out.write(command_line or "")


def describe_exception_chain(exc: BaseException) -> str:
    # Wrappers like ToolTemplatingException hide the actual problem (e.g. a Cheetah NotFound) in their cause.
    descriptions = [str(exc) or type(exc).__name__]
    current = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    while current is not None and len(descriptions) < 10:
        descriptions.append(f"{type(current).__name__}: {current}")
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return " <- ".join(descriptions)


def main() -> None:
    tmpdir = tempfile.mkdtemp()
    working_directory = os.getcwd()
    working_parent = os.path.join(working_directory, os.path.pardir)
    if not os.path.isdir("working") and os.path.isdir(os.path.join(working_parent, "working")):
        # We're probably in pulsar
        working_directory = working_parent
    metadata_directory = os.path.join(working_directory, "metadata")
    import_store_directory = os.path.join(metadata_directory, "outputs_new")
    export_store_directory = os.path.join(metadata_directory, "outputs_populated")
    error_path = os.path.join(export_store_directory, "remote_tool_eval_error.json")
    # The metadata directory survives a re-run of the job script, drop an error left by an earlier attempt.
    if os.path.exists(error_path):
        os.remove(error_path)
    try:
        evaluate_tool(tmpdir, working_directory, import_store_directory)
    except Exception as e:
        os.makedirs(export_store_directory, exist_ok=True)
        formatted_traceback = traceback.format_exc()
        # traceback.txt fails the metadata import, but the metadata script writes it on its own failures too,
        # so the error file tells Galaxy the tool never ran.
        with open(os.path.join(export_store_directory, "traceback.txt"), "w") as out:
            out.write(formatted_traceback)
        with open(error_path, "w") as out:
            json.dump({"message": describe_exception_chain(e), "traceback": formatted_traceback}, out)
        raise
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    main()
