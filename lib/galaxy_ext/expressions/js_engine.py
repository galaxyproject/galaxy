"""A sandboxed JavaScript engine for evaluating CWL/ECMAScript expressions.

Galaxy evaluates workflow ``when`` expressions and expression-tool scripts in a
fresh QuickJS context in a Python subprocess. No host bindings are exposed to JS.
The parent deadline also covers exception formatting, serialization and teardown.
This engine registers with ``cwl_utils`` so full JavaScript evaluations use the
worker while simple parameter references continue to resolve in Python.
"""

import contextlib
import functools
import json
import logging
import os
import platform
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import (
    Hashable,
    Iterator,
    Sequence,
)
from typing import (
    Any,
    cast,
    IO,
)

from cwl_utils.errors import JavascriptException
from cwl_utils.sandboxjs import (
    default_timeout,
    JSEngine,
    set_js_engine,
)
from cwl_utils.types import CWLOutputType

from galaxy_ext.expressions import sandbox_worker
from galaxy_ext.expressions.sandbox_worker import (
    MAX_MESSAGE_BYTES,
    MESSAGE_LENGTH,
    SERVE_FLAG,
)

# QuickJS allocator limit per evaluation, not a cap on Python RSS or aggregate
# memory: protocol decoding in the parent and concurrent workers add overhead.
MEMORY_LIMIT_BYTES = 200 * 1024 * 1024

# Absolute path to the out-of-process worker, launched under an isolation command
# (e.g. bubblewrap) when one is configured. It is run by path rather than with
# ``-m`` so it works even when ``galaxy_ext`` is not importable in a bare subprocess
# (e.g. run-from-source deployments that add lib/ to sys.path without exporting
# PYTHONPATH). The worker itself imports no Galaxy code.
WORKER_SCRIPT = os.path.abspath(sandbox_worker.__file__)

# Extra time granted to the jailed subprocess over the in-VM timeout before it is
# hard-killed, so the QuickJS timeout normally fires first with a clean error.
SUBPROCESS_GRACE_SECONDS = 10.0

# How long a worker that is done gets to exit by itself, with its wrapper, before it is killed.
WORKER_EXIT_SECONDS = 5.0

# How long a worker that isn't in use is kept.
WORKER_IDLE_SECONDS = 60.0

# How many workers that aren't in use a Galaxy process keeps, each a Python process.
MAX_KEPT_WORKERS = 4

# Config values that select the built-in bubblewrap recipe instead of a literal command.
BUBBLEWRAP_KEYWORDS = frozenset({"bubblewrap", "bwrap"})

# System paths the worker's interpreter and the QuickJS extension may need
# (dynamic linker, shared libraries, binaries). Bound read-only and best-effort, so a
# path missing on a given distro (e.g. merged-/usr where /lib is a symlink) is skipped.
BUBBLEWRAP_SYSTEM_PATHS = (
    "/usr",
    "/lib",
    "/lib64",
    "/bin",
    "/sbin",
    "/etc/ld.so.cache",
    "/etc/ld.so.preload",
)

log = logging.getLogger(__name__)


class ExpressionWorkerError(JavascriptException):
    """The worker failed to evaluate a program, for reasons other than the program raising."""


class ExpressionWorkerExited(ExpressionWorkerError):
    """The worker ended without responding."""


def _bubblewrap_command(bwrap: str) -> tuple[str, ...]:
    """Build the built-in bubblewrap jail command.

    Read-only-binds only what the worker needs to run -- the Python runtime, the
    worker script, and the system libraries/binaries -- and gives it ``/proc``, a
    minimal ``/dev`` and a private writable ``/tmp``. Galaxy's config, database, home
    directory and the rest of the filesystem are deliberately NOT mounted, so even a
    compromised worker cannot read secrets from disk. The environment is cleared and
    the PID/IPC/UTS namespaces are unshared. The Python interpreter and worker script
    are appended by the caller.

    The network namespace is intentionally NOT unshared: ``--unshare-net`` makes bwrap
    bring up a loopback interface, which requires privileges not available in many
    container/CI hosts (``bwrap: loopback: Failed RTM_NEWADDR: Operation not
    permitted``) -- and Galaxy is frequently deployed in such environments. Operators
    who can unshare the network, or who want stricter egress control, can add
    ``--unshare-net`` (or enforce egress at the network layer) via a custom command.
    """
    # Bind the Python installation (base + any virtualenv) and the worker script; these
    # cover the interpreter, its standard library, and the QuickJS extension
    # regardless of whether Galaxy runs from a venv, a system install, or a conda env.
    # sys.executable is often a symlink (a venv, or uv's standalone Python) whose real
    # binary and shared libraries live in a separate tree outside sys.prefix/base_prefix;
    # resolve it and bind that tree too, so the interpreter can be exec'd and loaded
    # inside the jail rather than failing with "execvp ...: No such file or directory".
    real_executable = os.path.realpath(sys.executable)
    real_executable_root = os.path.dirname(os.path.dirname(real_executable))
    ro_binds = [
        sys.base_prefix,
        sys.prefix,
        real_executable,
        real_executable_root,
        WORKER_SCRIPT,
        *BUBBLEWRAP_SYSTEM_PATHS,
    ]
    args = [
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
    ]
    seen: set[str] = set()
    for path in ro_binds:
        if path and path not in seen:
            seen.add(path)
            args += ["--ro-bind-try", path, path]
    # A fresh private tmpfs (not the host /tmp) for anything that needs scratch space;
    # TMPDIR is set explicitly since --clearenv wiped it, so tempfile resolves here.
    args += [
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--setenv",
        "TMPDIR",
        "/tmp",
        "--chdir",
        "/tmp",
    ]
    return (bwrap, *args)


@functools.cache
def resolve_isolation_command(setting: str) -> tuple[str, ...] | None:
    """Resolve the ``expression_evaluation_isolation_command`` setting to a wrapper.

    - empty -> ``None`` (ordinary worker subprocess)
    - ``"bubblewrap"``/``"bwrap"`` -> the built-in bubblewrap command, but only on
      Linux with ``bwrap`` on PATH; otherwise ``None`` (ordinary worker subprocess) with a one-time
      warning, so a macOS dev box or a host without bubblewrap degrades cleanly
    - anything else -> the value parsed as a literal command prefix, used as-is

    Cached so the PATH lookup and any warning happen once per distinct setting.
    """
    setting = (setting or "").strip()
    if not setting:
        return None
    if setting.lower() in BUBBLEWRAP_KEYWORDS:
        if platform.system() != "Linux":
            log.warning(
                "Expression isolation %r is only supported on Linux; using an ordinary expression worker subprocess.",
                setting,
            )
            return None
        bwrap = shutil.which("bwrap")
        if bwrap is None:
            log.warning(
                "Expression isolation requested but 'bwrap' (bubblewrap) was not found on PATH; "
                "using an ordinary expression worker subprocess."
            )
            return None
        return _bubblewrap_command(bwrap)
    return tuple(shlex.split(setting))


def evaluate_program(
    program: str,
    timeout: float = default_timeout,
    sandbox_command: Sequence[str] | None = None,
) -> CWLOutputType:
    """Run JS in a fresh worker, optionally prefixed with an isolation command.

    ``program`` must yield JSON text as its final value. The parent enforces a
    wall-clock deadline even if QuickJS hangs outside its CPU interrupt handler.
    """
    return _evaluate_in_subprocess(program, timeout, sandbox_command or ())


def _evaluate_in_subprocess(program: str, timeout: float, sandbox_command: Sequence[str]) -> CWLOutputType:
    argv = [*sandbox_command, sys.executable, WORKER_SCRIPT]
    request = _encode_request(program, timeout)
    # Files avoid unbounded pipe capture, including diagnostics from custom wrappers.
    # The worker also bounds its response before writing it.
    try:
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            with subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, start_new_session=True
            ) as proc:
                try:
                    proc.communicate(input=request, timeout=timeout + SUBPROCESS_GRACE_SECONDS)
                except subprocess.TimeoutExpired as e:
                    _kill(proc)
                    raise ExpressionWorkerError("Expression evaluation timed out in worker subprocess") from e
            if proc.returncode != 0:
                raise _exit_error(proc.returncode, stderr)
            stdout.seek(0)
            output = stdout.read(MAX_MESSAGE_BYTES + 1)
    except OSError as e:
        raise ExpressionWorkerError(f"Could not run expression worker: {e}") from e
    return _decode_response(output)


def _encode_request(program: str, timeout: float) -> bytes:
    if len(program) > MAX_MESSAGE_BYTES:
        raise ExpressionWorkerError("Expression request exceeds protocol limit")
    request = json.dumps({"program": program, "timeout": timeout, "memory_limit": MEMORY_LIMIT_BYTES}).encode("utf-8")
    if len(request) > MAX_MESSAGE_BYTES:
        raise ExpressionWorkerError("Expression request exceeds protocol limit")
    return request


def _kill(proc: "subprocess.Popen[bytes]") -> None:
    # Include wrappers that wait for a child instead of exec'ing it.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # A wrapper that runs as another user. macOS raises this, too, when all that is left of the
        # group has ended.
        if proc.poll() is None:
            with contextlib.suppress(PermissionError):
                proc.kill()
    try:
        proc.wait(WORKER_EXIT_SECONDS)
    except subprocess.TimeoutExpired:
        log.warning("Could not end expression worker process %s", proc.pid)


def _exit_error(returncode: int | None, stderr: IO[bytes]) -> ExpressionWorkerExited:
    stderr.seek(0)
    detail = stderr.read(500).decode("utf-8", "replace").strip()
    return ExpressionWorkerExited(f"Expression worker exited with code {returncode}: {detail}")


def _decode_response(output: bytes) -> CWLOutputType:
    if len(output) > MAX_MESSAGE_BYTES:
        raise ExpressionWorkerError("Expression response exceeds protocol limit")
    try:
        response = json.loads(output)
        if not isinstance(response, dict):
            raise ValueError("Expected a response object")
        if "worker_error" in response:
            raise ExpressionWorkerError(_error_text(response["worker_error"]))
        if "error" in response:
            raise JavascriptException(_error_text(response["error"]))
        return cast(CWLOutputType, response["result"])
    except (ValueError, KeyError, RecursionError) as e:
        raise ExpressionWorkerError("Malformed response from expression worker") from e


class ExpressionWorker:
    """A worker process for many programs, so that not every program has to wait for a new process.

    Each program runs in its own QuickJS context and with its own time and memory limits, but
    in the same process. A program that breaks out of QuickJS could therefore tamper with those
    that come after it: share a worker only between programs of one user and one purpose. A
    worker that ends, hangs or doesn't keep to the protocol is replaced. For use by one thread at a time.
    """

    def __init__(self) -> None:
        self._argv: list[str] | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr: IO[bytes] | None = None

    def evaluate(
        self, program: str, timeout: float = default_timeout, sandbox_command: Sequence[str] | None = None
    ) -> CWLOutputType:
        """Run JS as :func:`evaluate_program` does."""
        request = _encode_request(program, timeout)
        argv = [*(sandbox_command or ()), sys.executable, WORKER_SCRIPT, SERVE_FLAG]
        used = self._proc
        try:
            return _decode_response(self._request(argv, request, timeout))
        except ExpressionWorkerExited:
            if used is None:
                raise
            # Maybe a limit that the wrapper sets for a process, used up by the programs before this one.
            return _decode_response(self._request(argv, request, timeout))

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _request(self, argv: list[str], request: bytes, timeout: float) -> bytes:
        try:
            proc = self._start(argv)
            return self._exchange(proc, request, time.monotonic() + timeout + SUBPROCESS_GRACE_SECONDS)
        except OSError as e:
            self._end(kill=True)
            raise ExpressionWorkerError(f"Could not run expression worker: {e}") from e
        except BaseException:
            # Whatever the worker still sends would be taken for the response to the next program.
            self._end(kill=True)
            raise

    def _start(self, argv: list[str]) -> "subprocess.Popen[bytes]":
        if self._proc and (self._argv != argv or self._proc.poll() is not None):
            self._end()
        if self._proc is None:
            self._argv = argv
            # A file, as a worker could fill a pipe that nobody reads.
            self._stderr = tempfile.TemporaryFile()
            self._proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr,
                start_new_session=True,
                bufsize=0,
            )
            assert self._proc.stdin and self._proc.stdout
            os.set_blocking(self._proc.stdin.fileno(), False)
            os.set_blocking(self._proc.stdout.fileno(), False)
        return self._proc

    def _exchange(self, proc: "subprocess.Popen[bytes]", request: bytes, deadline: float) -> bytes:
        """Send a request and read the response to it, until ``deadline`` at most."""
        assert proc.stdin and proc.stdout and self._stderr
        unsent = memoryview(MESSAGE_LENGTH.pack(len(request)) + request)
        received = bytearray()
        length: int | None = None
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdin, selectors.EVENT_WRITE)
            selector.register(proc.stdout, selectors.EVENT_READ)
            while length is None or len(received) < MESSAGE_LENGTH.size + length:
                remaining = deadline - time.monotonic()
                events = selector.select(remaining) if remaining > 0 else []
                if not events:
                    raise ExpressionWorkerError("Expression evaluation timed out in worker subprocess")
                for key, _ in events:
                    if key.fileobj is proc.stdin:
                        try:
                            unsent = unsent[os.write(key.fd, unsent) :]
                        except BrokenPipeError:
                            # The end of the output says why.
                            unsent = unsent[:0]
                        if not unsent:
                            selector.unregister(proc.stdin)
                    elif chunk := os.read(key.fd, 65536):
                        received += chunk
                    else:
                        try:
                            proc.wait(WORKER_EXIT_SECONDS)
                        except subprocess.TimeoutExpired:
                            _kill(proc)
                        raise _exit_error(proc.returncode, self._stderr)
                if length is None and len(received) >= MESSAGE_LENGTH.size:
                    (length,) = MESSAGE_LENGTH.unpack_from(received)
                    assert length is not None
                    if length > MAX_MESSAGE_BYTES:
                        raise ExpressionWorkerError("Expression response exceeds protocol limit")
        if len(received) > MESSAGE_LENGTH.size + length:
            raise ExpressionWorkerError("Malformed response from expression worker")
        return bytes(received[MESSAGE_LENGTH.size :])

    def close(self) -> None:
        self._end()

    def _end(self, kill: bool = False) -> None:
        proc, self._proc = self._proc, None
        stderr, self._stderr = self._stderr, None
        if proc:
            # The worker exits once its stdin is closed, so that a wrapper can clean up.
            for pipe in (proc.stdin, proc.stdout):
                if pipe:
                    pipe.close()
            try:
                if not kill:
                    proc.wait(WORKER_EXIT_SECONDS)
            except subprocess.TimeoutExpired:
                kill = True
            if kill:
                _kill(proc)
        if stderr:
            stderr.close()


class ExpressionWorkers:
    """Keeps the worker of each purpose for the next time it is needed. Can be used by several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Each with when it was returned.
        self._kept: dict[Hashable, tuple[ExpressionWorker, float]] = {}
        self._closed = False

    @contextlib.contextmanager
    def lease(self, purpose: Hashable) -> Iterator[ExpressionWorker]:
        """The worker for a purpose, for no one else until it is returned."""
        worker = self._take(purpose) or ExpressionWorker()
        try:
            yield worker
        finally:
            with self._lock:
                # If there are too many, those kept stay: to make room for this one wouldn't keep any long
                # enough to be used again when more than that take turns.
                keep = (
                    worker.running
                    and not self._closed
                    and purpose not in self._kept
                    and len(self._kept) < MAX_KEPT_WORKERS
                )
                if keep:
                    self._kept[purpose] = (worker, time.monotonic())
            if not keep:
                worker.close()

    def _take(self, purpose: Hashable) -> ExpressionWorker | None:
        with self._lock:
            worker, _ = self._kept.pop(purpose, (None, None))
        return worker

    def discard(self, purpose: Hashable) -> None:
        """End the worker of a purpose that is done."""
        if worker := self._take(purpose):
            worker.close()

    def discard_idle(self) -> None:
        """End the workers that ended or weren't used for ``WORKER_IDLE_SECONDS``."""
        with self._lock:
            oldest = time.monotonic() - WORKER_IDLE_SECONDS
            idle = [p for p, (worker, returned) in self._kept.items() if returned < oldest or not worker.running]
            workers = [self._kept.pop(purpose)[0] for purpose in idle]
        for worker in workers:
            worker.close()

    def close(self) -> None:
        """End the workers; those still in use end when they are returned."""
        with self._lock:
            self._closed = True
            workers = [worker for worker, _ in self._kept.values()]
            self._kept.clear()
        for worker in workers:
            worker.close()


def _error_text(message: Any) -> str:
    """An error from the worker as text that encodes as UTF-8.

    JavaScript strings can hold lone UTF-16 surrogates; they are escaped so the error can be
    logged, sent between processes and stored as the job's info.
    """
    return str(message)[:500].encode("utf-8", "backslashreplace").decode("utf-8")


class SandboxedJSEngine(JSEngine):
    """A ``cwl_utils`` JS engine backed by a QuickJS worker subprocess.

    :meth:`eval` runs full JavaScript expressions in the worker. ``regex_eval``
    (pure-Python CWL parameter-reference resolution, e.g. ``$(inputs.foo)``) comes
    from :class:`JSEngine` and never touches JavaScript. The engine has no
    ``exec_js_process``, so cwl_utils' module-level helpers that run JavaScript
    outside :meth:`eval` raise ``NotImplementedError``.
    """

    def eval(
        self,
        scan: str,
        jslib: str = "",
        timeout: float = default_timeout,
        force_docker_pull: bool = False,
        debug: bool = False,
        js_console: bool = False,
        container_engine: str = "docker",
        sandbox_command: Sequence[str] | None = None,
        worker: ExpressionWorker | None = None,
        **kwargs: Any,
    ) -> CWLOutputType:
        if isinstance(scan, str) and len(scan) > 1 and scan[0] == "{":
            inner = scan
        else:
            inner = f"{{return ({scan});}}"
        program = f'"use strict";\n{jslib}\nJSON.stringify((function(){inner})())'
        if worker is not None:
            return worker.evaluate(program, timeout, sandbox_command=sandbox_command)
        return evaluate_program(program, timeout, sandbox_command=sandbox_command)


_registered: bool = False
_lock = threading.Lock()


def register() -> None:
    """Install the sandboxed engine as the process-wide ``cwl_utils`` JS engine.

    Idempotent and thread-safe. Call before any expression is evaluated so no code
    path falls back to the unsafe Node ``vm`` engine.
    """
    global _registered
    with _lock:
        if not _registered:
            set_js_engine(SandboxedJSEngine())
            _registered = True


def build_evaluate_program(new_input: dict[str, Any]) -> str:
    """Assemble the program for the expression-tool (``evaluate``) input contract.

    Mirrors the variable bindings the retired ``cwlNodeEngine.js`` produced
    (``$job``/``$self``/``$runtime``/``$tmpdir``/``$outdir`` plus ``engineConfig``
    lines) so expression tools behave identically, minus the Node ``vm`` sink.
    """
    script = new_input["script"]
    if isinstance(script, str) and len(script) > 0 and script[0] == "{":
        # A ``{...}`` body is a function body: wrap and invoke it.
        exp = "{return function()" + script + "();}"
    elif isinstance(script, str):
        # A bare string is a raw JavaScript expression, inserted verbatim.
        exp = "{return " + script + ";}"
    else:
        # Non-string literals (numbers, bools, null): their JSON form is a valid
        # JS literal, matching the historical engine's ``"{return " + value`` coercion.
        exp = "{return " + json.dumps(script) + ";}"

    lines = ['"use strict";']
    for line in new_input.get("engineConfig") or []:
        lines.append(line)

    def _js_var(name: str, key: str) -> str:
        # JSON.stringify(undefined) rendered as the JS literal `undefined`, as the
        # old engine did for keys absent from the input payload.
        if key not in new_input:
            return f"var {name} = undefined;"
        return f"var {name} = {json.dumps(new_input[key])};"

    lines.append(_js_var("$job", "job"))
    lines.append(_js_var("$self", "context"))
    lines.append(_js_var("$runtime", "runtime"))
    lines.append(_js_var("$tmpdir", "tmpdir"))
    lines.append(_js_var("$outdir", "outdir"))
    lines.append(f"JSON.stringify((function(){exp})())")
    return "\n".join(lines)


def evaluate(config: Any, input: dict[str, Any]) -> Any:
    # ``config`` is ignored: the expression runs in the QuickJS worker.
    register()

    default_context: dict[str, Any] = {
        "engineConfig": [],
        "job": {},
        "context": None,
        "outdir": None,
        "tmpdir": None,
    }

    new_input = default_context
    new_input.update(input)

    program = build_evaluate_program(new_input)
    return evaluate_program(program)
