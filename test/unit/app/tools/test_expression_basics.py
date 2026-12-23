import contextlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import psutil
import pytest
from cwl_utils.errors import (
    JavascriptException,
    WorkflowException,
)

from galaxy.tools.expressions import (
    do_eval,
    evaluate,
    expression_error_message,
    ExpressionTemplateError,
    ExpressionWorkerError,
    validate_expression_template,
)
from galaxy.util.wait import wait_on
from galaxy_ext.expressions import js_engine
from galaxy_ext.expressions.js_engine import (
    _bubblewrap_command,
    evaluate_program,
    ExpressionWorker,
    ExpressionWorkers,
    resolve_isolation_command,
    SandboxedJSEngine,
)
from galaxy_ext.expressions.sandbox_worker import MAX_MESSAGE_BYTES

# A benign stand-in for a real jail command (e.g. bwrap): `/usr/bin/env` just execs
# the worker argv appended after it, exercising the out-of-process plumbing without
# needing bubblewrap installed.
_PASSTHROUGH_SANDBOX = ["/usr/bin/env"]
_needs_env = pytest.mark.skipif(
    not os.path.exists("/usr/bin/env"), reason="requires /usr/bin/env for the out-of-process worker test"
)


def _bwrap_can_sandbox() -> bool:
    # bubblewrap must be installed AND actually able to set up its sandbox here.
    # Namespace creation, uid-map setup, and exec inside the jail can all be blocked
    # on locked-down hosts and CI runners; a plain "is bwrap on PATH" check is not
    # enough. Probe the real recipe by running the interpreter on an empty program.
    command = resolve_isolation_command("bubblewrap")
    if not command:
        return False
    try:
        proc = subprocess.run([*command, sys.executable, "-c", ""], capture_output=True, timeout=1)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


_needs_bwrap = pytest.mark.skipif(
    not _bwrap_can_sandbox(),
    reason="bubblewrap not installed or cannot set up a sandbox in this environment",
)


@pytest.fixture(autouse=True)
def check_worker_cleanup():
    parent = psutil.Process()
    before = set(parent.children())
    yield
    remaining = set(parent.children()) - before
    for child in remaining:
        child.kill()
        child.wait(timeout=1)
    assert not remaining, f"Workers were not reaped: {remaining}"


@pytest.fixture
def short_timeout_grace(monkeypatch):
    monkeypatch.setattr(js_engine, "SUBPROCESS_GRACE_SECONDS", 0.9)


def test_evaluate():
    # Expression-tool script path: a `{...}` body is treated as a function body.
    assert evaluate(None, {"script": "{return 5;}"}) == 5
    assert evaluate(None, {"script": "{return {out1: 1 + 2, out2: 'x'};}"}) == {"out1": 3, "out2": "x"}
    assert evaluate(None, {"script": "{return $job.a + 1;}", "job": {"a": 41}}) == 42
    # A bare (non-`{...}`) script is a raw JavaScript expression.
    assert evaluate(None, {"script": "$job.a + 1", "job": {"a": 41}}) == 42


def test_evaluate_legacy_bindings():
    assert evaluate(
        None,
        {
            "script": "[twice($job.n), $self, $runtime.cores, $tmpdir, $outdir]",
            "engineConfig": ["function twice(n) { return n * 2; }"],
            "job": {"n": 3},
            "context": {"name": "é"},
            "runtime": {"cores": 4},
            "tmpdir": "/tmp/job",
            "outdir": "/out/job",
        },
    ) == [6, {"name": "é"}, 4, "/tmp/job", "/out/job"]


@pytest.mark.parametrize("value", [None, True, 42, [1, "é"], {"x": [False, None]}])
def test_evaluate_json_values(value):
    assert evaluate(None, {"script": value}) == value


def test_evaluate_undefined_and_fresh_context():
    assert evaluate(None, {"script": "undefined"}) is None
    assert evaluate(None, {"script": "{ Object.prototype.polluted = true; return ({}).polluted; }"}) is True
    assert evaluate(None, {"script": "({}).polluted"}) is None


def test_default_evaluation_uses_worker(monkeypatch):
    workers = []
    popen = subprocess.Popen

    def record_worker(*args, **kwargs):
        worker = popen(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(subprocess, "Popen", record_worker)
    assert SandboxedJSEngine().eval("1 + 1") == 2
    assert len(workers) == 1
    assert workers[0].args == [sys.executable, js_engine.WORKER_SCRIPT]
    assert workers[0].pid != os.getpid()
    assert workers[0].returncode == 0


def test_do_eval_parameter_reference():
    # An unavailable wrapper would fail if these references tried to launch JS.
    wrapper = ["/nonexistent/jail/binary"]
    assert do_eval("$(inputs.should_run)", {"should_run": True}, sandbox_command=wrapper) is True
    assert do_eval("$(inputs.nested.value)", {"nested": {"value": 7}}, sandbox_command=wrapper) == 7


@pytest.fixture
def without_quickjs(tmp_path, monkeypatch):
    worker = tmp_path / "worker_without_quickjs.py"
    worker.write_text(
        "import runpy, sys\n"
        "sys.modules['quickjs'] = None\n"
        f"runpy.run_path({js_engine.WORKER_SCRIPT!r}, run_name='__main__')\n"
    )
    monkeypatch.setattr(js_engine, "WORKER_SCRIPT", str(worker))


@pytest.mark.parametrize(
    "expression, inputs, expected",
    [
        (True, {}, True),
        ("literal", {}, "literal"),
        ("$(inputs.should_run)", {"should_run": False}, False),
        ("$(inputs.nested.value)", {"nested": {"value": 7}}, 7),
        ("prefix-$(inputs.name)", {"name": "sample"}, "prefix-sample"),
    ],
)
def test_do_eval_without_quickjs_parameter_references(without_quickjs, expression, inputs, expected):
    assert do_eval(expression, inputs) == expected


@pytest.mark.parametrize("expression", ["$(1 + 1)", "${ return false; }"])
def test_do_eval_without_quickjs_fails_closed(without_quickjs, expression):
    with pytest.raises(WorkflowException, match="requires the quickjs-ng package"):
        do_eval(expression, {})


def test_do_eval_javascript_expression():
    # Expression-bearing `$(...)` and `${...}` bodies are evaluated as JavaScript.
    assert do_eval('$(inputs.format != "bwa_mem2_index")', {"format": "bwa_mem2_index"}) is False
    assert do_eval('$(inputs.format != "bwa_mem2_index")', {"format": "other"}) is True
    assert do_eval("${ return 1 + 1 > 1; }", {}) is True


@pytest.mark.parametrize(
    "payload",
    [
        # The published exploit gadgets: reach the host Function constructor and try
        # to get at Node's `process`/`require('child_process')`. In the QuickJS
        # context there is no `process`, so each either fails closed or yields nothing.
        "${ return globalThis.constructor.constructor(\"return process.mainModule.require('child_process').execSync('id')\")(); }",
        "${ return globalThis.constructor.constructor(\"return process\")().getBuiltinModule('child_process'); }",
    ],
)
def test_do_eval_sandbox_blocks_process_escape(payload):
    with pytest.raises((JavascriptException, WorkflowException)):
        do_eval(payload, {})


def test_do_eval_process_is_undefined():
    # The escape's own fingerprint: `typeof process` is "undefined" in the isolate,
    # so the Function constructor is reachable but has nothing dangerous to return.
    result = do_eval(
        '${ return String(globalThis.constructor.constructor("return typeof process")()); }',
        {},
    )
    assert result == "undefined"


@pytest.mark.parametrize(
    "body",
    [
        "{while (true) {}}",
        "{return {toJSON() {while (true) {}}};}",
        "{throw {toString() {while (true) {}}};}",
    ],
)
def test_sandbox_engine_timeout(body):
    # A runaway expression is killed rather than hanging the scheduler.
    engine = SandboxedJSEngine()
    with pytest.raises(JavascriptException, match="interrupted"):
        engine.eval(body, timeout=0.1)


@pytest.mark.parametrize("constructor", ["Uint8Array", "ArrayBuffer", "SharedArrayBuffer"])
def test_quickjs_allocator_limit(constructor):
    program = f"JSON.stringify(new {constructor}(256 * 1024 * 1024).byteLength)"
    with pytest.raises(JavascriptException, match="out of memory|allocation size overflow"):
        evaluate_program(program, timeout=0.5)
    assert evaluate_program("JSON.stringify(42)") == 42


def test_quickjs_stack_limit():
    with pytest.raises(JavascriptException, match="call stack size exceeded"):
        evaluate_program("function recurse() {return recurse();} recurse();", timeout=0.5)


def test_no_host_apis():
    assert (
        do_eval("${ return [typeof process, typeof require, typeof fetch, typeof std, typeof os]; }", {})
        == ["undefined"] * 5
    )


@pytest.mark.parametrize("program", ["JSON.stringify(()", "throw new Error('bad expression')"])
def test_javascript_errors_are_translated(program):
    with pytest.raises(JavascriptException) as exc:
        evaluate_program(program)
    assert not isinstance(exc.value, ExpressionWorkerError)


def test_worker_that_cannot_start_is_a_worker_error():
    with pytest.raises(ExpressionWorkerError, match="Could not run expression worker"):
        evaluate_program("JSON.stringify(42)", sandbox_command=["/nonexistent/jail/binary"])


def test_missing_temporary_directory_is_a_worker_error(monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "missing"))
    with pytest.raises(ExpressionWorkerError, match="No such file or directory"):
        evaluate_program("JSON.stringify(42)")


def test_worker_without_quickjs_is_a_worker_error():
    wrapper = [
        sys.executable,
        "-c",
        "import runpy, sys; sys.modules['quickjs'] = None; runpy.run_path(sys.argv[2], run_name='__main__')",
    ]
    with pytest.raises(ExpressionWorkerError, match="requires the quickjs-ng package"):
        evaluate_program("JSON.stringify(42)", sandbox_command=wrapper)


@pytest.mark.parametrize("character", ["x", "é"])
def test_request_limit_before_starting_worker(character):
    length = MAX_MESSAGE_BYTES + 1 if character == "x" else MAX_MESSAGE_BYTES // 6 + 1
    with pytest.raises(JavascriptException, match="request exceeds protocol limit"):
        evaluate_program(character * length, sandbox_command=["/nonexistent/jail/binary"])


def test_worker_result_limit():
    with pytest.raises(JavascriptException, match="result exceeds protocol limit"):
        evaluate_program(f"JSON.stringify('x'.repeat({MAX_MESSAGE_BYTES}))", timeout=1)


def test_parent_response_limit():
    # Exercise the parent bound even when a wrapper writes beyond the worker limit.
    wrapper = [
        sys.executable,
        "-c",
        f"import sys; sys.stdin.read(); sys.stdout.write('x' * {MAX_MESSAGE_BYTES + 1})",
    ]
    with pytest.raises(JavascriptException, match="response exceeds protocol limit"):
        evaluate_program("JSON.stringify(42)", sandbox_command=wrapper)


def test_malformed_result_is_translated():
    with pytest.raises(JavascriptException, match="Malformed response"):
        evaluate_program(json.dumps("invalid JSON"))


def test_response_recursion_error_is_translated(monkeypatch):
    # JSON decoder nesting limits differ between Python versions.
    def fail_to_decode(response):
        raise RecursionError("response nesting limit exceeded")

    monkeypatch.setattr(json, "loads", fail_to_decode)
    with pytest.raises(JavascriptException, match="Malformed response") as exc:
        evaluate_program("JSON.stringify(42)")
    assert isinstance(exc.value.__cause__, RecursionError)


def test_parent_timeout_covers_worker_teardown(short_timeout_grace):
    wrapper = [
        sys.executable,
        "-c",
        (
            "import atexit, subprocess, sys, time; "
            "subprocess.run(sys.argv[1:], check=True); atexit.register(time.sleep, 60)"
        ),
    ]
    with pytest.raises(JavascriptException, match="timed out in worker subprocess"):
        evaluate_program("JSON.stringify(42)", timeout=0.1, sandbox_command=wrapper)


def test_error_message_is_bounded():
    with pytest.raises(JavascriptException) as exc:
        evaluate_program("throw new Error('x'.repeat(1000000))", timeout=0.5)
    assert len(str(exc.value)) <= 500


def test_timeout_kills_worker_under_waiting_wrapper(tmp_path, short_timeout_grace):
    pid_file = tmp_path / "worker.pid"
    wrapper = tmp_path / "wrapper.py"
    wrapper.write_text(
        "import pathlib, subprocess, sys\n"
        # The worker waits for its request on a stdin that stays open.
        "child = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE)\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "child.wait()\n"
    )
    with pytest.raises(JavascriptException, match="timed out in worker subprocess"):
        evaluate_program(
            "JSON.stringify(42)",
            timeout=0.1,
            sandbox_command=[sys.executable, str(wrapper), str(pid_file)],
        )
    pid = int(pid_file.read_text())

    def worker_exited():
        try:
            # The orphaned worker is reaped asynchronously by init or a subreaper.
            return psutil.Process(pid).status() in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD) or None
        except psutil.NoSuchProcess:
            return True

    # SIGKILL takes effect asynchronously; on a busy machine the worker can still run for a moment.
    wait_on(worker_exited, "killed expression worker to exit", timeout=10, delta=0.05)


@_needs_env
def test_out_of_process_evaluation():
    # With a sandbox command set, evaluation runs in a separate worker process.
    program = '"use strict";\nJSON.stringify((function(){return 1 + 2;})())'
    assert evaluate_program(program, sandbox_command=_PASSTHROUGH_SANDBOX) == 3


@_needs_env
def test_out_of_process_do_eval_and_escape():
    # The sandbox_command flows through cwl_utils to the worker, and the escape
    # remains blocked out-of-process too.
    assert do_eval("${ return 6 * 7; }", {}, sandbox_command=_PASSTHROUGH_SANDBOX) == 42
    with pytest.raises((JavascriptException, WorkflowException)):
        do_eval(
            '${ return globalThis.constructor.constructor("return process")(); }',
            {},
            sandbox_command=_PASSTHROUGH_SANDBOX,
        )


def test_missing_sandbox_command_raises():
    program = '"use strict";\nJSON.stringify((function(){return 1;})())'
    with pytest.raises(JavascriptException):
        evaluate_program(program, sandbox_command=["/nonexistent/jail/binary"])


def test_resolve_isolation_none():
    assert resolve_isolation_command("") is None
    assert resolve_isolation_command("   ") is None


def test_resolve_isolation_custom_command():
    assert resolve_isolation_command("/usr/bin/env --unset=FOO") == ("/usr/bin/env", "--unset=FOO")


def test_resolve_isolation_bubblewrap_matches_environment():
    # No mocking: resolve against the real host. On Linux with bwrap installed the
    # keyword yields a real bwrap command; anywhere else it uses an ordinary subprocess.
    resolved = resolve_isolation_command("bubblewrap")
    if resolved is None:
        assert platform.system() != "Linux" or shutil.which("bwrap") is None
    else:
        assert resolved[0].endswith("bwrap")
        assert "--unshare-pid" in resolved
        assert "--ro-bind-try" in resolved


def test_bubblewrap_command_minimal_binds():
    # The built-in jail mounts only what the worker needs -- the Python runtime, the
    # worker script and system libs -- and never the whole root filesystem.
    argv = _bubblewrap_command("/usr/bin/bwrap")
    assert argv[0] == "/usr/bin/bwrap"
    for flag in ("--unshare-pid", "--clearenv", "--proc", "--tmpfs"):
        assert flag in argv
    # The Python prefix is bound so the interpreter and quickjs are available.
    assert sys.prefix in argv
    # Crucially, the root filesystem is NOT bound.
    pairs = list(zip(argv, argv[1:], argv[2:]))
    assert ("--ro-bind", "/", "/") not in pairs
    assert ("--ro-bind-try", "/", "/") not in pairs


@_needs_bwrap
def test_bubblewrap_real_execution():
    # Real bubblewrap: the built-in jail actually runs, its minimal bind set is
    # sufficient for the worker, expressions evaluate correctly, and the escape stays
    # blocked inside the jail. Skipped unless Linux with bwrap installed.
    sandbox = resolve_isolation_command("bubblewrap")
    assert sandbox is not None
    ok = '"use strict";\nJSON.stringify((function(){return 6 * 7;})())'
    assert evaluate_program(ok, sandbox_command=sandbox) == 42
    escape = (
        '"use strict";\n'
        'JSON.stringify((function(){return String(globalThis.constructor.constructor("return typeof process")());})())'
    )
    assert evaluate_program(escape, sandbox_command=sandbox) == "undefined"


UNTERMINATED_SHELL_COMMAND = """for f in *.txt; do
  n="$(wc -l < "$f)"
  echo "$f $n"
done
"""


def test_unterminated_expression_is_rejected_before_evaluation():
    with pytest.raises(ExpressionTemplateError) as exc:
        do_eval(UNTERMINATED_SHELL_COMMAND, {})
    message = str(exc.value)
    assert "line 2, column 6" in message
    assert '$(wc -l < "$f)"' in message
    assert "\\$(" in message


def test_unterminated_expression_reports_a_description():
    with pytest.raises(ExpressionTemplateError, match="in tool shell_command at line 1"):
        validate_expression_template('echo "$(date"', "shell_command")


def test_unterminated_expression_error_carries_its_position():
    with pytest.raises(ExpressionTemplateError) as exc:
        validate_expression_template(UNTERMINATED_SHELL_COMMAND, "shell_command")
    assert (exc.value.line, exc.value.column) == (2, 6)
    assert "at line 2, column 6" in str(exc.value)
    # Anything in extra_error_info is copied into API error bodies.
    assert exc.value.extra_error_info == {}


def test_unterminated_expression_position_counts_leading_whitespace():
    with pytest.raises(ExpressionTemplateError) as exc:
        validate_expression_template('\n\necho "$(date"', "shell_command")
    assert (exc.value.line, exc.value.column) == (3, 7)


def test_expression_template_error_has_no_position_by_default():
    error = ExpressionTemplateError("boom")
    assert (error.line, error.column, error.extra_error_info) == (None, None, {})


@pytest.mark.parametrize(
    "expression, message",
    [
        ("cat '$(inputs.x.elements[0].path)' > out.txt", "TypeError: cannot read property '0' of undefined"),
        ("${ throw new Error('first line\\nsecond line'); }", "Error: first line\nsecond line"),
        ("${ throw 'at least one input is required'; }", "at least one input is required"),
        ("${ throw '\\uD800'; }", "\\ud800"),
    ],
)
def test_expression_error_message_is_the_javascript_error(expression, message):
    with pytest.raises(WorkflowException) as exc:
        do_eval(expression, {"x": []})
    assert expression_error_message(exc.value) == message


def test_escaped_command_substitution_survives_evaluation():
    # What the error message tells authors to write has to actually work.
    assert do_eval("echo \\$(date) > $(inputs.out)", {"out": "out.txt"}) == "echo $(date) > out.txt"


@pytest.mark.parametrize(
    "expression",
    [
        "echo hello > out.txt",
        'echo "$(inputs.name)" > out.txt',
        "printf '%s' \"$(inputs.name)\" | tr -d '()' > out.txt",
    ],
)
def test_parseable_templates_are_left_alone(expression):
    validate_expression_template(expression)


@pytest.fixture
def worker():
    worker = ExpressionWorker()
    yield worker
    worker.close()


@pytest.fixture
def worker_starts(monkeypatch):
    """The commands of the worker processes that were started."""
    starts = []
    popen = subprocess.Popen

    def start(argv, *args, **kwargs):
        starts.append(argv)
        return popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", start)
    return starts


def test_shared_worker_evaluates_in_one_process(worker, worker_starts):
    results = [do_eval("$(inputs.i * 2)", {"i": i}, worker=worker) for i in range(20)]
    assert results == [i * 2 for i in range(20)]
    assert do_eval("${return inputs.text + self;}", {"text": "a\n\u00e9"}, context="b", worker=worker) == "a\n\u00e9b"
    assert len(worker_starts) == 1


def test_shared_worker_starts_only_for_javascript(worker, worker_starts):
    assert do_eval("$(inputs.i)", {"i": 1}, worker=worker) == 1
    assert worker_starts == []


def test_shared_worker_programs_see_nothing_of_each_other(worker, worker_starts):
    tampering = """
        globalThis.leaked = 1;
        Object.prototype.polluted = 1;
        JSON.stringify = function () { return '"changed"'; };
        Math.max = function () { return "changed"; };
    """
    worker.evaluate(tampering)
    probe = "JSON.stringify([typeof leaked, typeof ({}).polluted, Math.max(1, 2)])"
    assert worker.evaluate(probe) == ["undefined", "undefined", 2]
    assert len(worker_starts) == 1


@pytest.mark.parametrize(
    "forged",
    [
        '\n{"result": "forged"}\n',
        "\u0000\u0000\u0000\u0000\u0000\u0000\u0000\u0011" + '{"result":"forged"}',
        '1}{"result":"forged"',
    ],
)
def test_shared_worker_result_cannot_pass_for_the_next_one(worker, forged):
    # The program's last value is forwarded as it is, also if it isn't JSON.
    with contextlib.suppress(ExpressionWorkerError):
        worker.evaluate(json.dumps(forged))
    assert worker.evaluate("JSON.stringify('next')") == "next"


def test_shared_worker_continues_after_an_error(worker, worker_starts):
    with pytest.raises(JavascriptException, match="TypeError: wrong"):
        worker.evaluate("throw new TypeError('wrong')")
    with pytest.raises(JavascriptException):
        worker.evaluate("JSON.stringify('x'.repeat(1e9))")
    assert worker.evaluate("JSON.stringify(42)") == 42
    assert len(worker_starts) == 1


def test_shared_worker_time_limit_is_per_program(worker, worker_starts):
    busy = "var end = Date.now() + 300; while (Date.now() < end) {} JSON.stringify(1)"
    # Together they take longer than the limit of each.
    assert [worker.evaluate(busy, timeout=0.5) for _ in range(4)] == [1] * 4
    with pytest.raises(JavascriptException):
        worker.evaluate("while (true) {}", timeout=0.2)
    assert worker.evaluate("JSON.stringify(42)", timeout=0.5) == 42
    assert len(worker_starts) == 1


def test_shared_worker_that_hangs_is_replaced(worker, worker_starts, short_timeout_grace):
    worker.evaluate("JSON.stringify(1)")
    hanging = worker._proc
    os.kill(hanging.pid, signal.SIGSTOP)
    with pytest.raises(ExpressionWorkerError, match="timed out"):
        # Larger than a pipe holds, so that sending it hangs.
        worker.evaluate(f"JSON.stringify({'1' * 1000000})", timeout=0.1)
    assert hanging.returncode is not None
    assert worker.evaluate("JSON.stringify(42)") == 42
    assert len(worker_starts) == 2


def test_shared_worker_that_died_is_replaced(worker, worker_starts):
    worker.evaluate("JSON.stringify(1)")
    os.kill(worker._proc.pid, signal.SIGKILL)
    worker._proc.wait()
    assert worker.evaluate("JSON.stringify(42)") == 42
    assert len(worker_starts) == 2


def test_shared_worker_that_reaches_a_process_limit_is_replaced(worker, worker_starts):
    # An isolation command may limit what a process can use, which all its programs count towards.
    busy = "var end = Date.now() + 300; while (Date.now() < end) {} JSON.stringify(1)"
    sandbox = ["sh", "-c", 'ulimit -t 1; exec "$@"', "sh"]
    assert [worker.evaluate(busy, sandbox_command=sandbox) for _ in range(6)] == [1] * 6
    assert 2 <= len(worker_starts) < 6


def test_shared_worker_that_always_exits_is_a_worker_error(worker, worker_starts):
    sandbox = ["sh", "-c", "head -c 8 > /dev/null; exit 3"]
    with pytest.raises(ExpressionWorkerError, match="exited with code 3"):
        worker.evaluate("JSON.stringify(1)", sandbox_command=sandbox)
    assert len(worker_starts) == 1


def test_shared_worker_lets_its_wrapper_clean_up(worker, tmp_path):
    cleaned_up = tmp_path / "cleaned_up"
    sandbox = ["sh", "-c", f'trap "touch {cleaned_up}" EXIT; "$@"', "sh"]
    assert worker.evaluate("JSON.stringify(1)", sandbox_command=sandbox) == 1
    worker.close()
    assert cleaned_up.exists()


def test_shared_worker_that_cannot_be_killed(worker, monkeypatch, short_timeout_grace):
    # As for an isolation command that runs as another user.
    def refuse(*args):
        raise PermissionError()

    worker.evaluate("JSON.stringify(1)")
    proc = worker._proc
    with monkeypatch.context() as patch:
        patch.setattr(js_engine, "WORKER_EXIT_SECONDS", 0.1)
        patch.setattr(os, "killpg", refuse)
        patch.setattr(proc, "kill", refuse)
        os.kill(proc.pid, signal.SIGSTOP)
        with pytest.raises(ExpressionWorkerError, match="timed out"):
            worker.evaluate("JSON.stringify(2)", timeout=0.1)
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    assert worker.evaluate("JSON.stringify(42)") == 42


def test_shared_worker_that_cannot_start_is_a_worker_error(worker):
    with pytest.raises(ExpressionWorkerError, match="Could not run"):
        worker.evaluate("JSON.stringify(1)", sandbox_command=["/nonexistent/jail/binary"])
    with pytest.raises(ExpressionWorkerError, match="exited with code 3: no jail"):
        worker.evaluate("JSON.stringify(1)", sandbox_command=["sh", "-c", "echo no jail >&2; exit 3"])
    assert worker.evaluate("JSON.stringify(42)") == 42


def test_shared_worker_size_limits(worker):
    with pytest.raises(ExpressionWorkerError, match="request exceeds"):
        worker.evaluate("x" * (MAX_MESSAGE_BYTES + 1))
    with pytest.raises(JavascriptException, match="result exceeds"):
        worker.evaluate(f"JSON.stringify('x'.repeat({MAX_MESSAGE_BYTES}))", timeout=1)
    large = MAX_MESSAGE_BYTES // 4
    assert len(worker.evaluate(f"JSON.stringify('{'x' * large}')", timeout=5)) == large


def test_shared_worker_leaves_no_process_behind(worker):
    worker.evaluate("JSON.stringify(1)")
    proc = worker._proc
    worker.close()
    assert proc.returncode is not None
    worker.close()


@_needs_bwrap
def test_shared_worker_in_bubblewrap(worker):
    sandbox = resolve_isolation_command("bubblewrap")
    assert [worker.evaluate(f"JSON.stringify({i})", sandbox_command=sandbox) for i in range(3)] == [0, 1, 2]


@pytest.fixture
def workers():
    workers = ExpressionWorkers()
    yield workers
    workers.close()


def _use(workers, purpose):
    with workers.lease(purpose) as worker:
        assert worker.evaluate("JSON.stringify(42)") == 42
        return worker._proc


def test_workers_are_kept_per_purpose(workers, worker_starts):
    first, second = _use(workers, 1), _use(workers, 2)
    assert first is not second
    assert _use(workers, 1) is first
    assert _use(workers, 2) is second
    assert len(worker_starts) == 2


def test_workers_kept_are_limited(workers, worker_starts, monkeypatch):
    monkeypatch.setattr(js_engine, "MAX_KEPT_WORKERS", 2)
    for _ in range(3):
        procs = [_use(workers, purpose) for purpose in range(3)]
        assert [proc.poll() for proc in procs] == [None, None, 0]
    # Those that were kept were used again, although more than can be kept take turns.
    assert len(worker_starts) == 2 + 3


def test_idle_workers_end(workers, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    first = _use(workers, 1)
    now += js_engine.WORKER_IDLE_SECONDS - 1
    second = _use(workers, 2)
    workers.discard_idle()
    assert first.poll() is None and second.poll() is None
    now += 2
    with workers.lease(2):
        workers.discard_idle()
        assert first.returncode == 0 and second.poll() is None
    assert _use(workers, 2) is second


def test_workers_are_leased_to_one_user_at_a_time(workers):
    with workers.lease(1) as worker, workers.lease(1) as other:
        assert worker is not other
        worker.evaluate("JSON.stringify(1)")
        other.evaluate("JSON.stringify(1)")
        procs = {worker._proc, other._proc}
    assert sorted(proc.poll() is None for proc in procs) == [False, True]
    assert _use(workers, 1) in procs


def test_workers_that_exited_are_replaced(workers):
    first = _use(workers, 1)
    os.kill(first.pid, signal.SIGKILL)
    second = _use(workers, 1)
    assert second is not first
    os.kill(second.pid, signal.SIGKILL)
    wait_on(lambda: second.poll() is not None or None, "worker to end", timeout=10)
    workers.discard_idle()
    assert not workers._kept


def test_workers_not_started_are_not_kept(workers):
    with workers.lease(1) as worker:
        do_eval("$(inputs.i)", {"i": 1}, worker=worker)
    assert not workers._kept


def test_workers_are_kept_after_an_error(workers):
    with pytest.raises(JavascriptException), workers.lease(1) as worker:
        worker.evaluate("JSON.stringify(1)")
        proc = worker._proc
        worker.evaluate("throw new TypeError('wrong')")
    assert _use(workers, 1) is proc


def test_workers_end_when_discarded_or_closed(workers):
    first, second = _use(workers, 1), _use(workers, 2)
    workers.discard(1)
    workers.discard(3)
    assert first.returncode == 0 and second.poll() is None
    with workers.lease(4) as in_use:
        in_use.evaluate("JSON.stringify(1)")
        proc = in_use._proc
        workers.close()
        assert second.returncode == 0
        # Galaxy may shut down while a workflow is being scheduled.
        assert in_use.evaluate("JSON.stringify(42)") == 42
    assert proc.returncode == 0
    assert _use(workers, 5).returncode == 0
