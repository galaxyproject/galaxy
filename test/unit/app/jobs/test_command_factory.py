import os
import shlex
import shutil
import subprocess
import sys
from os import getcwd
from tempfile import mkdtemp
from typing import (
    cast,
    TYPE_CHECKING,
)

import pytest

from galaxy.job_execution.protection import ProtectionError
from galaxy.jobs.command_factory import (
    build_command,
    PROTECTED_STAGE_SOURCE_COMMAND,
    SETUP_GALAXY_FOR_METADATA,
)
from galaxy.model import Dataset
from galaxy.tool_util.deps.container_classes import (
    DockerContainer,
    SingularityContainer,
    TRAP_KILL_CONTAINER,
)
from galaxy.tool_util.deps.dependencies import (
    AppInfo,
    JobInfo,
    ToolInfo,
)
from galaxy.tool_util_models.runtime_environment import RuntimeEnvironmentVariable
from galaxy.util.bunch import Bunch
from galaxy.util.unittest import TestCase

if TYPE_CHECKING:
    from galaxy.jobs import MinimalJobWrapper
    from galaxy.jobs.runners import BaseJobRunner

MOCK_COMMAND_LINE = "/opt/galaxy/tools/bowtie /mnt/galaxyData/files/000/input000.dat"
TEST_METADATA_LINE = "set_metadata_and_stuff.sh"
TEE_REDIRECT = '> "$__out" 2> "$__err"'
RETURN_CODE_CAPTURE = "; return_code=$?; echo $return_code > galaxy_1.ec"


def _copy_command(source, destination, job_directory):
    message = f"'Not collecting {source}: it does not resolve to a path inside the job directory'"
    return (
        f"\nif [ -f {source} -a -f {destination} ] ; then "
        f'case "$(realpath {source})" in "$(realpath {job_directory})"/*) cp {source} {destination} ;; '
        f"*) echo {message} >&2 ; echo {message} >> {job_directory}/rejected_work_dir_outputs ;; esac ; fi"
    )


class TestCommandFactory(TestCase):
    maxDiff = None
    stream_stdout_stderr = False
    TEE_LOG = " "
    CAPTURE_AND_REDIRECT = f"> '../outputs/tool_stdout' 2> '../outputs/tool_stderr'{RETURN_CODE_CAPTURE}"

    def setUp(self):
        self.job_dir = mkdtemp()
        self.job_wrapper = MockJobWrapper(self.job_dir)
        self.workdir_outputs: list[tuple[str, str]] = []

        def workdir_outputs(job_wrapper, **kwds):
            assert job_wrapper == self.job_wrapper
            return self.workdir_outputs

        self.runner = Bunch(get_work_dir_outputs=workdir_outputs)
        self.include_metadata = False
        self.include_work_dir_outputs = True

    def tearDown(self):
        shutil.rmtree(self.job_dir)
        shutil.rmtree(f"{self.job_dir}_outside", ignore_errors=True)

    def test_simplest_command(self):
        self.include_work_dir_outputs = False
        self._assert_command_is(self._surround_command(MOCK_COMMAND_LINE))

    def test_shell_commands(self):
        self.include_work_dir_outputs = False
        dep_commands = [". /opt/galaxy/tools/bowtie/default/env.sh"]
        self.job_wrapper.dependency_shell_commands = dep_commands
        self._assert_command_is(self._surround_command(f"{dep_commands[0]}; {MOCK_COMMAND_LINE}"))

    def test_shell_commands_external(self):
        self.job_wrapper.commands_in_new_shell = True
        self.include_work_dir_outputs = False
        dep_commands = [". /opt/galaxy/tools/bowtie/default/env.sh"]
        self.job_wrapper.dependency_shell_commands = dep_commands
        self._assert_command_is(
            self._surround_command(
                f"{self.job_wrapper.shell} {os.path.join(self.job_wrapper.working_directory, 'tool_script.sh')}"
            )
        )
        self.__assert_tool_script_is(f"#!/bin/sh\n{dep_commands[0]}; {MOCK_COMMAND_LINE}")

    def test_remote_dependency_resolution(self):
        self.include_work_dir_outputs = False
        dep_commands = [". /opt/galaxy/tools/bowtie/default/env.sh"]
        self.job_wrapper.dependency_shell_commands = dep_commands
        self._assert_command_is(
            self._surround_command(MOCK_COMMAND_LINE), remote_command_params=dict(dependency_resolution="remote")
        )

    def test_explicit_local_dependency_resolution(self):
        self.include_work_dir_outputs = False
        dep_commands = [". /opt/galaxy/tools/bowtie/default/env.sh"]
        self.job_wrapper.dependency_shell_commands = dep_commands
        self._assert_command_is(
            self._surround_command(f"{dep_commands[0]}; {MOCK_COMMAND_LINE}"),
            remote_command_params=dict(dependency_resolution="local"),
        )

    def test_task_prepare_inputs(self):
        self.include_work_dir_outputs = False
        self.job_wrapper.prepare_input_files_cmds = ["/opt/split1", "/opt/split2"]
        self._assert_command_is(self._surround_command(f"/opt/split1; /opt/split2; {MOCK_COMMAND_LINE}"))

    def test_remote_tool_eval_command(self):
        self.include_work_dir_outputs = False
        self.job_wrapper.remote_command_line = True

        source_command = self.__command()

        assert (
            'PYTHONPATH="$GALAXY_LIB:$PYTHONPATH" '
            '"${GALAXY_PYTHON:-python}" "$GALAXY_LIB"/galaxy/tools/remote_tool_eval.py'
        ) in source_command
        assert (
            'PYTHONPATH="$GALAXY_LIB:$PYTHONPATH" python "$GALAXY_LIB"/galaxy/tools/remote_tool_eval.py'
            not in source_command
        )

        self.job_wrapper.galaxy_lib_dir = None
        package_command = self.__command()
        assert "galaxy-remote-tool-eval" in package_command
        assert '"$GALAXY_LIB"/galaxy/tools/remote_tool_eval.py' not in package_command

    def test_remote_tool_eval_command_for_pulsar_defers_to_remote_layout(self):
        self.include_work_dir_outputs = False
        self.job_wrapper.remote_command_line = True
        pulsar_params = {"pulsar_version": "0.15.0"}

        source_command = self.__command(remote_command_params=pulsar_params)
        self.job_wrapper.galaxy_lib_dir = None
        package_command = self.__command(remote_command_params=pulsar_params)

        # Pulsar sets GALAXY_LIB itself, so the command cannot depend on this Galaxy's lib dir.
        assert source_command == package_command
        assert 'if [ "$GALAXY_LIB" != "None" ]' in source_command
        assert '"$GALAXY_LIB"/galaxy/tools/remote_tool_eval.py; else galaxy-remote-tool-eval; fi' in source_command

    def test_pulsar_remote_tool_runs_once_and_preserves_exit_code(self):
        self._execute_pulsar_remote_command(evaluation_fails=False)

    def test_pulsar_remote_tool_does_not_run_after_evaluation_failure(self):
        self._execute_pulsar_remote_command(evaluation_fails=True)

    def _execute_pulsar_remote_command(self, evaluation_fails):
        self.job_wrapper.remote_command_line = True
        self.job_wrapper.commands_in_new_shell = True
        self.job_wrapper.command_line = ""
        working_directory = os.path.join(self.job_dir, "working")
        os.makedirs(working_directory)
        os.makedirs(os.path.join(self.job_dir, "metadata"))
        lib_dir = os.path.join(self.job_dir, "galaxy lib")
        script_dir = os.path.join(lib_dir, "galaxy", "tools")
        os.makedirs(script_dir)
        with open(os.path.join(script_dir, "remote_tool_eval.py"), "w") as f:
            if evaluation_fails:
                f.write("raise SystemExit(17)")
            else:
                f.write("with open('../tool_script.sh', 'a') as f: f.write('echo ran >> executions; exit 23')")
        self.include_work_dir_outputs = False
        command = self.__command(
            create_tool_working_directory=False,
            remote_command_params={"pulsar_version": "0.15.0", "script_directory": self.job_dir},
        )
        result = subprocess.run(
            command,
            shell=True,
            cwd=working_directory,
            env={**os.environ, "GALAXY_LIB": lib_dir, "GALAXY_PYTHON": sys.executable},
            capture_output=True,
        )
        assert result.returncode == (17 if evaluation_fails else 23), result.stderr
        counter = os.path.join(working_directory, "executions")
        if evaluation_fails:
            assert not os.path.exists(counter)
        else:
            with open(counter) as f:
                assert f.read() == "ran\n"

    def test_workdir_outputs(self):
        self.include_work_dir_outputs = True
        self.workdir_outputs = [("foo", "bar")]
        self._assert_command_is(
            self._surround_command(MOCK_COMMAND_LINE, f"; {_copy_command('foo', 'bar', self.job_dir)}")
        )

    def test_workdir_outputs_with_glob(self):
        self.include_work_dir_outputs = True
        self.workdir_outputs = [("foo*bar", "foo_x_bar")]
        self._assert_command_is(
            self._surround_command(MOCK_COMMAND_LINE, f"; {_copy_command('foo*bar', 'foo_x_bar', self.job_dir)}")
        )

    def test_workdir_outputs_copy_stays_in_job_directory(self):
        working = os.path.join(self.job_dir, "working")
        outputs = os.path.join(self.job_dir, "outputs")
        os.makedirs(working)
        os.makedirs(outputs)
        outside_directory = f"{self.job_dir}_outside"
        os.makedirs(outside_directory)
        outside = os.path.join(outside_directory, "outside.txt")
        _write(outside, "outside")
        _write(os.path.join(working, "real.txt"), "real")
        os.symlink("real.txt", os.path.join(working, "linked_inside.txt"))
        os.symlink(outside, os.path.join(working, "linked_outside.txt"))
        os.symlink(outside_directory, os.path.join(working, "outside_directory"))
        _write(os.path.join(working, "globbed_1.txt"), "globbed")
        os.makedirs(os.path.join(working, "extra"))
        _write(os.path.join(working, "extra", "file.txt"), "extra")
        os.symlink(outside_directory, os.path.join(working, "linked_extra"))
        os.makedirs(os.path.join(outputs, "extra_files"))
        os.makedirs(os.path.join(outputs, "linked_extra_files"))
        sources = {
            "real": "real.txt",
            "linked_inside": "linked_inside.txt",
            "linked_outside": "linked_outside.txt",
            "through_linked_directory": "outside_directory/outside.txt",
            "globbed": "globbed_*.txt",
        }
        self.workdir_outputs = [
            (os.path.join(working, source), os.path.join(outputs, name)) for name, source in sources.items()
        ] + [
            (os.path.join(working, "extra"), os.path.join(outputs, "extra_files")),
            (os.path.join(working, "linked_extra"), os.path.join(outputs, "linked_extra_files")),
        ]
        for name in sources:
            _write(os.path.join(outputs, name), "")

        self.job_wrapper.command_line = "true"
        subprocess.run(["/bin/sh", "-c", self.__command()], cwd=self.job_dir, check=True)

        assert _read(os.path.join(outputs, "real")) == "real"
        assert _read(os.path.join(outputs, "linked_inside")) == "real"
        assert _read(os.path.join(outputs, "linked_outside")) == ""
        assert _read(os.path.join(outputs, "through_linked_directory")) == ""
        assert _read(os.path.join(outputs, "globbed")) == "globbed"
        assert _read(os.path.join(outputs, "extra_files", "file.txt")) == "extra"
        assert os.listdir(os.path.join(outputs, "linked_extra_files")) == []
        assert _read(os.path.join(self.job_dir, "rejected_work_dir_outputs")).count("Not collecting") == 3

    def test_workdir_outputs_refused_copy_without_realpath_is_recorded(self):
        working = os.path.join(self.job_dir, "working")
        outputs = os.path.join(self.job_dir, "outputs")
        os.makedirs(working)
        os.makedirs(outputs)
        _write(os.path.join(working, "real.txt"), "real")
        _write(os.path.join(outputs, "real"), "")
        self.workdir_outputs = [(os.path.join(working, "real.txt"), os.path.join(outputs, "real"))]
        self.job_wrapper.command_line = "true"
        rejected_file = os.path.join(self.job_dir, "rejected_work_dir_outputs")

        subprocess.run(["/bin/sh", "-c", self.__command()], cwd=self.job_dir, check=True)
        assert _read(os.path.join(outputs, "real")) == "real"
        assert not os.path.exists(rejected_file)

        _write(os.path.join(outputs, "real"), "")
        bin_directory = os.path.join(self.job_dir, "bin")
        os.makedirs(bin_directory)
        for tool in ("cp", "sh"):
            tool_path = shutil.which(tool)
            assert tool_path
            os.symlink(tool_path, os.path.join(bin_directory, tool))
        subprocess.run(["/bin/sh", "-c", self.__command()], cwd=self.job_dir, check=True, env={"PATH": bin_directory})
        assert _read(os.path.join(outputs, "real")) == ""
        assert os.path.exists(rejected_file)

    def test_work_dir_directory_output_copy_quotes_paths(self):
        working = os.path.join(self.job_dir, "working")
        source = os.path.join(working, "out $(touch injected)")
        os.makedirs(source)
        os.makedirs(os.path.join(self.job_dir, "outputs"))
        with open(os.path.join(source, "index.txt"), "w") as f:
            f.write("index")
        destination = os.path.join(self.job_dir, "outputs", "dataset_1_files")
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self.job_wrapper.command_line = "true"
        self.job_wrapper.metadata_line = "true"
        command = self.__command(
            remote_command_params=dict(metadata_kwds=dict(work_dir_directory_outputs=[(source, destination, False)]))
        )

        subprocess.run(["/bin/sh", "-c", command], cwd=self.job_dir)

        assert not os.path.exists(os.path.join(working, "injected"))
        assert not os.path.exists(os.path.join(self.job_dir, "injected"))
        with open(os.path.join(destination, "index.txt")) as f:
            assert f.read() == "index"

    def test_work_dir_directory_output_copy_stays_in_job_directory(self):
        working = os.path.join(self.job_dir, "working")
        outputs = os.path.join(self.job_dir, "outputs")
        os.makedirs(working)
        os.makedirs(outputs)
        outside_directory = f"{self.job_dir}_outside"
        os.makedirs(outside_directory)
        _write(os.path.join(outside_directory, "outside.txt"), "outside")
        source = os.path.join(working, "linked_out")
        os.symlink(outside_directory, source)
        destination = os.path.join(outputs, "dataset_1_files")
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self.job_wrapper.command_line = "true"
        self.job_wrapper.metadata_line = "true"
        command = self.__command(
            remote_command_params=dict(metadata_kwds=dict(work_dir_directory_outputs=[(source, destination, False)]))
        )

        subprocess.run(["/bin/sh", "-c", command], cwd=self.job_dir)

        assert not os.path.exists(destination)
        assert "Not collecting" in _read(os.path.join(outputs, "tool_stderr"))
        assert _read(os.path.join(self.job_dir, f"galaxy_{self.job_wrapper.job_id}.ec")).strip() == "1"

    def test_set_metadata_skipped_if_unneeded(self):
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self._assert_command_is(self._surround_command(MOCK_COMMAND_LINE))

    def test_set_metadata(self):
        self._test_set_metadata()

    def test_strips_trailing_semicolons(self):
        self.job_wrapper.command_line = f"{MOCK_COMMAND_LINE};"
        self._test_set_metadata()

    def _test_set_metadata(self):
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        expected_command = self._surround_command(
            MOCK_COMMAND_LINE, f"; cd '{self.job_dir}'; {SETUP_GALAXY_FOR_METADATA}; {TEST_METADATA_LINE}"
        )
        self._assert_command_is(expected_command)

    def test_containerized_metadata_command(self):
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        container = Bunch(containerize_command=lambda command: f"docker run site/metadata:1 {command}")
        expected_command = self._surround_command(
            MOCK_COMMAND_LINE, f"; cd '{self.job_dir}'; docker run site/metadata:1 galaxy-set-metadata"
        )
        self._assert_command_is(expected_command, metadata_container=container)

    def test_empty_metadata(self):
        """
        Test empty metadata as produced by TaskWrapper.
        """
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self.job_wrapper.metadata_line = " "
        # Empty metadata command do not touch command line.
        expected_command = self._surround_command(MOCK_COMMAND_LINE, f"; cd '{self.job_dir}'")
        self._assert_command_is(expected_command)

    def test_metadata_kwd_defaults(self):
        configured_kwds = self.__set_metadata_with_kwds()
        assert configured_kwds["exec_dir"] == getcwd()
        assert configured_kwds["tmp_dir"] == self.job_wrapper.working_directory
        assert configured_kwds["dataset_files_path"] == Dataset.file_path
        assert configured_kwds["output_fnames"] == ["output1"]

    def test_metadata_kwds_overrride(self):
        configured_kwds = self.__set_metadata_with_kwds(
            exec_dir="/path/to/remote/galaxy",
            tmp_dir="/path/to/remote/staging/directory/job1",
            dataset_files_path="/path/to/remote/datasets/",
            output_fnames=["/path/to/remote_output1"],
        )
        assert configured_kwds["exec_dir"] == "/path/to/remote/galaxy"
        assert configured_kwds["tmp_dir"] == "/path/to/remote/staging/directory/job1"
        assert configured_kwds["dataset_files_path"] == "/path/to/remote/datasets/"
        assert configured_kwds["output_fnames"] == ["/path/to/remote_output1"]

    def __set_metadata_with_kwds(self, **kwds):
        self.include_metadata = True
        self.include_work_dir_outputs = False
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        if kwds:
            self.__command(remote_command_params=dict(metadata_kwds=kwds))
        else:
            self.__command()
        return self.job_wrapper.configured_external_metadata_kwds

    def test_protected_job_stages_inputs_around_the_tool(self):
        self.include_work_dir_outputs = False
        self.include_metadata = True
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        plan = "/jobs/1/configs/protection_plan.json"
        self.job_wrapper.protection_plan_path = plan
        command = self.__command()
        assert command.startswith(
            f"if ({SETUP_GALAXY_FOR_METADATA}; {PROTECTED_STAGE_SOURCE_COMMAND} stage-in {plan}); then "
        )
        assert "else false; fi; return_code=$?" in command
        # Decrypted inputs are removed before collecting outputs, everything else after.
        positions = [
            command.index(MOCK_COMMAND_LINE),
            command.index("return_code=$?"),
            command.index(f"cleanup-inputs {plan}"),
            command.index(TEST_METADATA_LINE),
            command.index(f"stage cleanup {plan}"),
        ]
        assert positions == sorted(positions)
        assert command.endswith('sh -c "exit $return_code"')

    def test_protected_job_command_for_pulsar_defers_to_remote_layout(self):
        self.include_work_dir_outputs = False
        self.include_metadata = True
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        self.job_wrapper.protection_plan_path = "/jobs/1/configs/protection_plan.json"
        command = self.__command(remote_command_params={"pulsar_version": "0.15.0"})
        assert '[ -f "$GALAXY_LIB/galaxy/job_execution/protection/stage.py" ]' in command
        assert "else galaxy-protected-stage stage-in /jobs/1/configs/protection_plan.json; fi" in command

    def test_protected_job_skips_tool_when_staging_fails(self):
        for staging_status, tool_runs in ((1, False), (0, True)):
            for name in ("working", "outputs"):
                os.makedirs(os.path.join(self.job_dir, name), exist_ok=True)
            actions = os.path.join(self.job_dir, "actions")
            tool_ran = os.path.join(self.job_dir, "tool_ran")
            for path in (actions, tool_ran):
                if os.path.exists(path):
                    os.remove(path)
            self.include_work_dir_outputs = False
            self.include_metadata = True
            # The metadata step must be part of the job, it's a no-op here.
            self.job_wrapper.metadata_line = "true"
            self.job_wrapper.galaxy_lib_dir = None
            self.job_wrapper.command_line = f"touch {tool_ran}"
            self.job_wrapper.protection_plan_path = "plan.json"
            fake_stage = (
                f'galaxy-protected-stage() {{ echo "$1" >> {actions}; '
                f'[ "$1" != "stage-in" ] || return {staging_status}; }}\n'
            )
            result = subprocess.run(
                ["bash", "-c", fake_stage + self.__command()], cwd=os.path.join(self.job_dir, "working")
            )
            assert os.path.exists(tool_ran) is tool_runs
            assert open(actions).read().split() == ["stage-in", "cleanup-inputs", "cleanup"]
            assert result.returncode == staging_status
            with open(os.path.join(self.job_dir, "galaxy_1.ec")) as f:
                assert f.read().strip() == str(staging_status)

    def test_protected_job_stages_in_galaxy_environment_without_changing_the_tools(self):
        for name in ("working", "outputs"):
            os.makedirs(os.path.join(self.job_dir, name), exist_ok=True)
        actions = os.path.join(self.job_dir, "actions")
        self.include_work_dir_outputs = False
        self.include_metadata = True
        self.job_wrapper.metadata_line = "true"
        self.job_wrapper.command_line = 'echo "${GALAXY_ENVIRONMENT_ACTIVE:-no}"'
        self.job_wrapper.protection_plan_path = "plan.json"
        fakes = (
            # Stand-ins for the job script's environment setup and for Galaxy's Python.
            "_galaxy_setup_environment() { export GALAXY_ENVIRONMENT_ACTIVE=yes; }\n"
            f'python() {{ echo "$GALAXY_ENVIRONMENT_ACTIVE $3" >> {actions}; }}\n'
        )
        subprocess.run(["bash", "-c", fakes + self.__command()], cwd=os.path.join(self.job_dir, "working"), check=True)
        assert open(actions).read().split("\n")[:3] == ["yes stage-in", "yes cleanup-inputs", "yes cleanup"]
        assert open(os.path.join(self.job_dir, "outputs", "tool_stdout")).read().strip() == "no"

    def test_protected_job_requires_metadata_in_the_job(self):
        self.job_wrapper.protection_plan_path = "/jobs/1/configs/protection_plan.json"
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        # Runners collecting metadata after the job (e.g. embed_metadata_in_job: false, Kubernetes).
        self.include_metadata = False
        with pytest.raises(ProtectionError, match="embed_metadata_in_job"):
            self.__command()

    def test_protected_job_evaluates_the_tool_before_decrypting_inputs(self):
        self.include_work_dir_outputs = False
        self.include_metadata = True
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        self.job_wrapper.remote_command_line = True
        plan = "/jobs/1/configs/protection_plan.json"
        self.job_wrapper.protection_plan_path = plan
        command = self.__command()
        # The command line written by remote_tool_eval.py is stored by Galaxy.
        assert command.index("remote_tool_eval.py") < command.index(f"stage-in {plan}")
        assert command.index(f"stage-in {plan}") < command.index(MOCK_COMMAND_LINE)

    def test_protected_job_refuses_remote_tool_evaluation_on_pulsar(self):
        self.include_metadata = True
        self.job_wrapper.metadata_line = TEST_METADATA_LINE
        self.job_wrapper.remote_command_line = True
        self.job_wrapper.protection_plan_path = "/jobs/1/configs/protection_plan.json"
        with pytest.raises(ProtectionError, match="remote tool evaluation"):
            self.__command(remote_command_params={"pulsar_version": "0.15.0"})

    def _assert_command_is(self, expected_command, **command_kwds):
        command = self.__command(**command_kwds)
        assert command == expected_command

    def __assert_tool_script_is(self, expected_command):
        assert open(self.__tool_script).read() == expected_command

    @property
    def __tool_script(self):
        return os.path.join(self.job_dir, "tool_script.sh")

    def __command(self, **extra_kwds):
        kwds = dict(
            runner=self.runner,
            job_wrapper=self.job_wrapper,
            include_metadata=self.include_metadata,
            include_work_dir_outputs=self.include_work_dir_outputs,
            stream_stdout_stderr=self.stream_stdout_stderr,
            **extra_kwds,
        )
        return build_command(**kwds)

    def _surround_command(self, command, post_command=""):
        command = f'''cd working;{self.TEE_LOG}{command} {self.CAPTURE_AND_REDIRECT}{post_command}; sh -c "exit $return_code"'''
        return command.replace("galaxy_1.ec", os.path.join(self.job_wrapper.working_directory, "galaxy_1.ec"), 1)


class TestCommandFactoryStreamStdoutStderr(TestCommandFactory):
    stream_stdout_stderr = True
    TEE_LOG = """ __out="${TMPDIR:-.}/out.$$" __err="${TMPDIR:-.}/err.$$"
mkfifo "$__out" "$__err"
trap 'rm -f "$__out" "$__err"' EXIT
tee -a '../outputs/tool_stdout' < "$__out" &
tee -a '../outputs/tool_stderr' < "$__err" >&2 & """
    CAPTURE_AND_REDIRECT = f"{TEE_REDIRECT}{RETURN_CODE_CAPTURE}"

    def test_kill_trap_replaced(self):
        self.include_work_dir_outputs = False
        self.job_wrapper.command_line = f"{TRAP_KILL_CONTAINER}{MOCK_COMMAND_LINE}"
        expected_command_line = self._surround_command(MOCK_COMMAND_LINE).replace(
            """trap 'rm -f "$__out" "$__err"' EXIT""", """trap 'rm -f "$__out" "$__err"; _on_exit' EXIT"""
        )
        self._assert_command_is(expected_command_line)


class MockJobWrapper:
    def __init__(self, job_dir):
        self.tool = None
        self.strict_shell = False
        self.command_line = MOCK_COMMAND_LINE
        self.dependency_shell_commands = []
        self.metadata_line = None
        self.configured_external_metadata_kwds = None
        self.working_directory = job_dir
        self.prepare_input_files_cmds = None
        self.commands_in_new_shell = False
        self.app = Bunch(
            config=Bunch(
                check_job_script_integrity=False,
            )
        )
        self.shell = "/bin/sh"
        self.use_metadata_binary = False
        self.job_id = 1
        self.galaxy_lib_dir: str | None = "/galaxy/lib"
        self.remote_command_line = False
        self.protection_plan_path: str | None = None

    def get_command_line(self):
        return self.command_line

    def container_monitor_command(self, *args, **kwds):
        return None

    @property
    def requires_setting_metadata(self):
        return self.metadata_line is not None

    def setup_external_metadata(self, *args, **kwds):
        self.configured_external_metadata_kwds = kwds
        return self.metadata_line

    @property
    def job_io(self):
        return Bunch(
            get_output_fnames=lambda: ["output1"],
            check_job_script_integrity=False,
            version_path=None,
        )

    @property
    def is_cwl_job(self):
        return False


@pytest.mark.parametrize("externalize", [False, True])
def test_required_variable_check_follows_dependency_activation(tmp_path, externalize):
    (tmp_path / "working").mkdir()
    (tmp_path / "outputs").mkdir()
    activation = tmp_path / "env.sh"
    activation.write_text("export ACTIVATED=available; export EMPTY=''\n")
    wrapper = MockJobWrapper(str(tmp_path))
    wrapper.command_line = 'printf "%s" "$ACTIVATED"'
    wrapper.commands_in_new_shell = externalize
    wrapper.dependency_shell_commands = [f". {activation}"]
    wrapper.tool = Bunch(
        runtime_environment_variables=[
            RuntimeEnvironmentVariable(name=name, required=True) for name in ["ACTIVATED", "EMPTY", "MISSING"]
        ]
    )
    command = build_command(
        cast("BaseJobRunner", Bunch()), cast("MinimalJobWrapper", wrapper), include_work_dir_outputs=False
    )
    subprocess.run(["sh", "-c", command], cwd=tmp_path, env={}, check=True)
    assert (tmp_path / "outputs" / "tool_stdout").read_text() == "available"
    assert (tmp_path / "outputs" / "runtime_environment_warnings").read_text() == "MISSING\n"


def test_pulsar_required_variable_warning_reaches_metadata(tmp_path):
    # Wrapped containers mount Pulsar job directories read-only except outputs and working,
    # so the check writes outputs and the host-side script copies it to the staged metadata.
    for directory in ["working", "outputs", "metadata"]:
        (tmp_path / directory).mkdir()
    wrapper = MockJobWrapper(str(tmp_path))
    wrapper.command_line = "echo tool ran"
    wrapper.tool = Bunch(runtime_environment_variables=[RuntimeEnvironmentVariable(name="MISSING", required=True)])
    command = build_command(
        cast("BaseJobRunner", Bunch()),
        cast("MinimalJobWrapper", wrapper),
        include_work_dir_outputs=False,
        remote_command_params={"pulsar_version": "0.16.0"},
    )
    subprocess.run(["sh", "-c", command], cwd=tmp_path / "working", env={}, check=True)
    assert (tmp_path / "metadata" / "tool_stdout").read_text() == "tool ran\n"
    assert (tmp_path / "outputs" / "runtime_environment_warnings").read_text() == "MISSING\n"
    assert (tmp_path / "metadata" / "runtime_environment_warnings").read_text() == "MISSING\n"


@pytest.mark.parametrize("runtime", ["docker", "singularity"])
def test_required_variable_check_sees_runtime_specific_values(tmp_path, runtime):
    (tmp_path / "working").mkdir()
    (tmp_path / "outputs").mkdir()
    wrapper = MockJobWrapper(str(tmp_path))
    wrapper.command_line = 'printf "%s" "$RUNTIME_ONLY"'
    wrapper.tool = Bunch(
        runtime_environment_variables=[
            RuntimeEnvironmentVariable(name=name, required=True) for name in ["RUNTIME_ONLY", "MISSING"]
        ]
    )
    runtime_script = tmp_path / runtime
    runtime_code = tmp_path / "runtime.py"
    runtime_code.write_text("""
import os, sys
args = sys.argv[1:]
if 'image' not in args:
    sys.exit(0)
env = {}
if 'run' in args:
    for i, arg in enumerate(args):
        if arg == '-e':
            name, sep, value = args[i + 1].partition('=')
            if sep:
                env[name] = value
            elif name in os.environ:
                env[name] = os.environ[name]
else:
    env = {k[len('SINGULARITYENV_'):]: v for k, v in os.environ.items() if k.startswith('SINGULARITYENV_')}
command = args[args.index('image') + 1:]
os.execvpe(command[0], command, env)
""")
    runtime_script.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(runtime_code))} "$@"\n')
    runtime_script.chmod(0o755)
    container_class = DockerContainer if runtime == "docker" else SingularityContainer
    container = container_class(
        container_id="image",
        app_info=AppInfo(container_image_cache_path=str(tmp_path)),
        tool_info=ToolInfo(env_pass_through=["RUNTIME_ONLY", "MISSING"]),
        destination_info={
            f"{runtime}_cmd": str(runtime_script),
            f"{runtime}_env_RUNTIME_ONLY": "runtime",
            f"{runtime}_volumes": "",
            f"{runtime}_sudo": False,
        },
        job_info=JobInfo(str(tmp_path), None, str(tmp_path), None, None, "galaxy", set()),
        container_description=None,
    )
    runner = Bunch(
        app=Bunch(job_metrics=Bunch(default_job_instrumenter=Bunch(get_configured_plugin=lambda name: None)))
    )
    command = build_command(
        cast("BaseJobRunner", runner),
        cast("MinimalJobWrapper", wrapper),
        container=container,
        include_work_dir_outputs=False,
    )
    subprocess.run(["sh", "-c", command], cwd=tmp_path, env={}, check=True)
    assert (tmp_path / "outputs" / "tool_stdout").read_text() == "runtime"
    assert (tmp_path / "outputs" / "runtime_environment_warnings").read_text() == "MISSING\n"


def _write(path, contents):
    with open(path, "w") as f:
        f.write(contents)


def _read(path):
    with open(path) as f:
        return f.read()
