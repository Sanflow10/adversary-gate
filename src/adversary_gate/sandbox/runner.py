# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Sandboxed pytest execution.

Two changes from the previous runner, both driven by measured failures:

1. **The target is ``path::test_id``, not just ``path``.** The old runner
   never mentioned ``test_id`` (``grep test_id runner.py`` -> nothing), so
   the claim granularity was the *file* while the decision granularity was
   the *test*. That let a claim about a passing test be accepted because a
   sibling test in the same file failed.

2. **``RLIMIT_NPROC`` default raised.** At 64 (and 256) this environment
   dies with ``INTERNALERROR> RuntimeError: can't start new thread`` because
   ``pytest_rerunfailures`` spawns a thread during ``pytest_configure``.
   Baseline and patch then fail identically for reasons unrelated to the
   code under test. 4096 runs clean. The limit is still a limit -- it just
   no longer trips on plugin startup.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import site
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

try:
    import resource
except ImportError:  # pragma: no cover - non-POSIX
    resource = None  # type: ignore

#: Measured floor: 64 and 256 both die on plugin thread startup, 4096 is fine.
DEFAULT_PROCESSES = 4096

#: Truncate captured output before it reaches the evidence log. Enough to
#: show the failing assertion, small enough to keep the artefact readable.
OUTPUT_TAIL_BYTES = 4000

#: The exit code a run gets when it died of the limits rather than of the code
#: under test -- pytest's own "internal error", which ``exitmap`` already reads
#: as UNRUNNABLE.
HARNESS_DIED = 3

#: Text a process prints when the memory limit, not the code under test, ended
#: it (AG-024). Measured: under RLIMIT_AS the JVM exits 1 with "Could not
#: reserve enough space", Node aborts with "Fatal process out of memory", and a
#: Python allocation raises MemoryError and fails the test -- exit 1 in all
#: three, which the exit map would otherwise read as a test failure, i.e. as
#: evidence against the patch.
RESOURCE_DEATH_MARKERS = (
    "MemoryError",
    "Could not reserve enough space",
    "Fatal process out of memory",
    "java.lang.OutOfMemoryError",
    "Cannot allocate memory",
    "std::bad_alloc",
)


@dataclass
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool

    @property
    def output_tail(self) -> str:
        """Combined output, truncated, for the evidence artefact."""
        blob = (self.stderr or "") + ("\n" + (self.stdout or "") if self.stdout else "")
        blob = blob.strip()
        if len(blob) > OUTPUT_TAIL_BYTES:
            return "...[truncated]...\n" + blob[-OUTPUT_TAIL_BYTES:]
        return blob


def build_target(test_path: str, test_id: str) -> str:
    """``tests/test_x.py`` + ``test_add`` -> ``tests/test_x.py::test_add``."""
    if not test_id:
        return test_path
    return f"{test_path}::{test_id}"


#: Directories a test process needs to read to start at all. Bound read-only,
#: so "the code under test can rewrite /usr" stops being a thing that needs
#: arguing about.
_SYSTEM_RO = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc")


def _links_on_the_way(path: str) -> List[Tuple[str, str]]:
    """``(target, link)`` for each symlink met resolving ``path`` one part at a time (4.0.0)."""
    found: List[Tuple[str, str]] = []
    rest = [part for part in os.path.abspath(path).split(os.sep) if part]
    here = os.sep
    for _ in range(64):  # a loop of links ends here, as the kernel's would
        if not rest:
            break
        candidate = os.path.join(here, rest.pop(0))
        if os.path.islink(candidate):
            target = os.readlink(candidate)
            found.append((target, candidate))
            rest = [part for part in os.path.join(here, target).split(os.sep) if part] + rest
            here = os.sep
        else:
            here = candidate
    return found


def bwrap_available() -> bool:
    """Whether an optional real sandbox can be requested at all."""
    return shutil.which("bwrap") is not None


#: What ``auto`` came to for each interpreter: probed once per process.
_AUTO: Dict[str, Tuple[str, str]] = {}
_AUTO_LOCK = threading.Lock()


_NOT_ON_PATH = "bwrap is not on PATH"


def resolve_sandbox(sandbox: Optional[str], python: Optional[str] = None) -> Tuple[str, str]:
    # ``(the sandbox a run uses, why it is not bwrap)`` for the one requested.
    # ``auto`` is bwrap wherever bwrap can run the project's interpreter, and
    # no sandbox elsewhere -- said in the answer, never silently (3.0.18; the
    # default was no sandbox). A missing binary, a kernel without user
    # namespaces or an interpreter the sandbox cannot see all fall back.
    # ``bwrap`` (the default since 4.0.0) is tried the same way and refuses
    # to start where it cannot run, rather than fail every run halfway.
    if sandbox not in ("auto", "bwrap"):
        return sandbox or "none", ""
    interpreter = python or sys.executable
    with _AUTO_LOCK:
        if interpreter not in _AUTO:
            _AUTO[interpreter] = _probe_bwrap(interpreter)
        chosen, why = _AUTO[interpreter]
    if sandbox == "bwrap" and chosen != "bwrap":
        # Installing is the fix only where bwrap is missing; elsewhere the reason names it.
        fix = "install bubblewrap (apt install bubblewrap), or " if why == _NOT_ON_PATH else ""
        raise ValueError(f"--sandbox bwrap (the default) cannot run here: {why}; {fix}pass "
                         "--sandbox none to run the tests unsandboxed, which the answer then records")
    return chosen, why


def _probe_bwrap(interpreter: str) -> Tuple[str, str]:
    if not bwrap_available():
        return "none", _NOT_ON_PATH
    with tempfile.TemporaryDirectory(prefix="adversary-probe-") as scratch:
        argv = bwrap_prefix(Path(scratch), python=interpreter) + [interpreter, "-c", "pass"]
        try:
            probe = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return "none", f"bwrap did not start: {exc}"
    if probe.returncode != 0:
        detail = (probe.stderr.strip().splitlines() or [f"exit {probe.returncode}"])[-1]
        return "none", f"bwrap could not run {interpreter}: {detail[:200]}"
    return "bwrap", ""


def bwrap_prefix(repo_dir: Path, python: Optional[str] = None,
                 writable: Sequence[Path] = (), readonly: Sequence[Path] = ()) -> List[str]:
    """``bwrap`` argv that runs the next command inside a restricted namespace.

    This is defence in depth over the resource limits, not a replacement
    for them, and the CLI asks for it by default (4.0.0): it denies network (``--unshare-net``), hides the
    host's processes (``--unshare-pid``), IPC and hostname, drops every
    capability, makes the system tree read-only and gives the guest a private
    ``/tmp``. What it still does not do is make hostile code safe -- there is
    no seccomp profile, the repository is writable and the kernel is the
    host's, so treat it as "the casual damage is contained", which is a
    different promise from "this is a VM".

    ``writable`` are directories outside the repository the command must write
    to (the MCP's coverage data file): bound read-write, after the private
    ``/tmp``, so one that lives under ``/tmp`` is the real one. ``readonly``
    are directories outside it the command must read (the Action's coverage
    wrapper): bound read-only, the same way.

    Raises ``ValueError`` when ``bwrap`` is missing, so a caller who asked for
    isolation learns that rather than silently getting none.
    """
    if not bwrap_available():
        raise ValueError(
            "--sandbox bwrap was requested but 'bwrap' is not on PATH; "
            "install bubblewrap, or pass --sandbox none (the resource limits still apply)"
        )

    root = Path(repo_dir).resolve()
    argv: List[str] = [
        "bwrap",
        "--unshare-net",
        "--unshare-pid",
        # IPC and hostname are shared with the host by default: a guest could
        # reach the host's System V shared memory and message queues. A user
        # namespace where the kernel allows one (``-try``: a setuid bwrap on a
        # kernel that refuses it still runs, without it), and no capability
        # inside, whatever bwrap would otherwise keep.
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-user-try",
        "--cap-drop", "ALL",
        "--die-with-parent",
        "--new-session",
        # The guest gets its own /tmp so a test cannot leave files behind for
        # the next run to read, and HOME points into it so tools that insist
        # on writing *somewhere* do not write into the repository. Both are
        # bwrap mount/env specifications, not tempfile calls -- hence nosec.
        "--tmpfs", "/tmp",  # nosec B108
        "--setenv", "HOME", "/tmp",  # nosec B108
        "--proc", "/proc",
        "--dev", "/dev",
        # Read-only system, read-write only the repository under test.
        "--bind", str(root), str(root),
        "--chdir", str(root),
    ]
    for extra in writable:
        path = str(Path(extra).resolve())
        argv += ["--bind", path, path]
    for extra in readonly:
        path = str(Path(extra).resolve())
        argv += ["--ro-bind", path, path]
    for path in _SYSTEM_RO:
        candidate = Path(path)
        if not candidate.exists():
            continue
        if candidate.resolve() == root or candidate.resolve().is_relative_to(root):
            continue
        argv += ["--ro-bind", path, path]

    # pytest and any third-party plugin usually live in the *user* site, which
    # Python derives from $HOME -- and HOME is /tmp inside the guest, so the
    # guest would look in /tmp/.local and fail to import pytest. (The error's
    # own words are not quoted here: a failing test's traceback prints this
    # function, and _detect_harness_error would read them as pytest missing.)
    # Point PYTHONUSERBASE at the real user base, which is resolved at
    # interpreter start and so does not follow HOME, but bind only the parts
    # the interpreter needs: the user site-packages and the scripts directory.
    # The base itself (~/.local) also holds share/ and state/, where other
    # tools keep credentials, and the repository bind is writable, so binding
    # the whole base would let a test copy those into the tree.
    user_base = Path(site.USER_BASE) if site.USER_BASE else None
    if user_base and user_base.exists() and not user_base.is_relative_to(root):
        user_dirs = [Path(site.getusersitepackages()), user_base / "bin"]
        for path in user_dirs:
            if path.is_dir() and path.is_relative_to(user_base):
                argv += ["--ro-bind", str(path), str(path)]
        argv += ["--setenv", "PYTHONUSERBASE", str(user_base)]

    # A venv interpreter is outside /usr as well; bind exactly its prefix
    # rather than the whole home directory it may sit in. ``python`` is the
    # project's interpreter when one was named (AG-025): its venv (``bin/..``,
    # read through the symlink) and the installation it points at (``bin/..``
    # of the resolved file) are bound the same way.
    prefixes = [sys.base_prefix, sys.prefix]
    if python:
        prefixes += [
            os.path.dirname(os.path.dirname(os.path.abspath(python))),
            os.path.dirname(os.path.dirname(os.path.realpath(python))),
        ]
    for prefix in prefixes:
        resolved = Path(prefix).resolve() if prefix else None
        if not resolved or not resolved.exists() or resolved == Path("/usr"):
            continue
        if resolved.is_relative_to(root) or resolved in (Path("/usr"), Path("/bin")):
            continue
        if any(part == str(resolved) for part in argv):
            continue
        argv += ["--ro-bind", str(resolved), str(resolved)]

    # The links on the way to the interpreter, made again inside: uv keeps
    # each Python behind a directory link (cpython-3.12-linux-... ->
    # cpython-3.12.12-...), and with only the prefix it points at bound the
    # interpreter's own path did not exist there, so ``auto`` ran every uv
    # Python with no sandbox and ``bwrap`` could not start it (4.0.0). bwrap
    # takes a link that is there already, the same, as made; the directory
    # that holds a link is never bound (uv keeps credentials beside its
    # Pythons).
    for target, link in _links_on_the_way(python or sys.executable):
        argv += ["--symlink", target, link]

    argv += ["--"]
    return argv


def _argv(
    repo_dir: Path,
    test_path: str,
    test_id: str,
    command: Optional[str],
    python: Optional[str] = None,
    targets: Optional[Sequence[str]] = None,
    pytest_args: Sequence[str] = (),
) -> List[str]:
    """What actually gets executed: a caller's command, or pytest on a target.

    ``--test-command`` exists because "run my suite" is not always "run
    pytest", and a gate that can only execute pytest is a gate that reports
    *no tests collected* (exit 5 -> UNVERIFIED -> INCONCLUSIVE) for any
    repository that is not Python/pytest. The convention is documented at the
    flag: 0 passes, 1 fails, 2/3/4 are harness errors, and anything else is
    neither, exactly as the pytest table already says.

    ``python`` is the interpreter that runs pytest. It defaults to the one
    running the gate, which is only right when the gate is installed next to
    the project's dependencies; ``--python`` names the project's own (AG-025).
    ``targets`` runs several node ids in one invocation.
    """
    if command:
        return ["/bin/sh", "-c", command]
    chosen = list(targets) if targets else [build_target(test_path, test_id)]
    # --verbosity sets the level; -q only lowers it. pytest reads the project's
    # addopts first, and a -q there plus the gate's own -q went below the level
    # that prints the count line :func:`_nothing_passed` reads (4.0.0).
    return [python or sys.executable, "-m", "pytest", *chosen, "--verbosity=-1",
            "-p", "no:cacheprovider", *pytest_args]


def _limit_resources(
    cpu_seconds: Optional[int],
    mem_bytes: Optional[int],
    file_bytes: int,
    open_files: int,
    processes: int,
):
    """``None`` for CPU or memory means "no limit", and is applied as no call.

    It is a decision the caller makes out loud (``--cpu-seconds none``,
    ``--memory none``) and records in the artefact; the JVM and Node cannot
    start under an address-space limit at all.
    """
    def _set(kind: int, value: int, grace: int = 0) -> None:
        # Never above the hard limit the gate itself runs under: an
        # unprivileged process cannot raise it, and asking failed the child in
        # preexec_fn before the test started (3.0.15) -- the coverage pass asks
        # for 4096 files and a run nested in the gate's own runner had 256.
        # The lower value is the stricter one, so capping loosens nothing.
        # A ``resource`` without ``getrlimit`` is set as asked, as before.
        getrlimit = getattr(resource, "getrlimit", None)
        hard = getrlimit(kind)[1] if getrlimit else None
        ceiling = value + grace
        if hard is not None and hard != getattr(resource, "RLIM_INFINITY", None):
            value, ceiling = min(value, hard), min(ceiling, hard)
        resource.setrlimit(kind, (value, ceiling))

    def _apply() -> None:
        if resource is None:
            return
        if cpu_seconds is not None:
            # A second between the soft and the hard limit (4.1.0): at the soft
            # one the run gets SIGXCPU and exits -24, which names the CPU limit.
            # With both equal the kernel sent SIGKILL, and the answer said
            # "unexpected exit code -9" (pylint-6903, SWE-bench).
            _set(resource.RLIMIT_CPU, cpu_seconds, grace=1)
        if mem_bytes is not None:
            _set(resource.RLIMIT_AS, mem_bytes)
        _set(resource.RLIMIT_CORE, 0)
        _set(resource.RLIMIT_FSIZE, file_bytes)
        _set(resource.RLIMIT_NOFILE, open_files)
        if hasattr(resource, "RLIMIT_NPROC"):
            _set(resource.RLIMIT_NPROC, processes)

    return _apply


#: ``preexec_fn`` is documented as unsafe while other threads run: the child
#: can deadlock between fork and exec. The gate runs the baseline and patch
#: sides from two threads, so the fork itself is serialised; waiting on the
#: child (``communicate``) is not, which is where the time goes.
_SPAWN_LOCK = threading.Lock()

#: Signal numbers a death under bwrap can report as 128 + N.
_SIGNALS = frozenset(int(s) for s in signal.valid_signals())

#: One bytecode cache per interpreter, warmed once per gate process.
_BYTECODE_CACHES: dict = {}
_BYTECODE_LOCK = threading.Lock()


def _bytecode_cache(python: Optional[str], sandbox: Optional[str] = None) -> str:
    """``PYTHONPYCACHEPREFIX`` for runs on ``python``: a directory the gate owns.

    Bytecode is read from there, never from the tree's ``__pycache__``: an
    unchecked-hash ``.pyc`` there (PEP 552) is loaded without a look at its
    source, so a patch could ship one that runs in place of the module the gate
    measures. The directory is warmed once by running two trivial tests in an
    empty directory, so it holds the standard library, pytest and the plugins
    it loads by itself, and no file of any tree. The warm-up runs under the
    same sandbox as the runs it serves: an installed plugin is code like any
    other; every real run keeps
    ``PYTHONDONTWRITEBYTECODE`` and adds nothing to it. Without a sandbox a test
    could write into it, as it could into site-packages (SECURITY.md).

    3.0.7 first pointed the prefix at a path under ``/dev/null``: nothing was
    cached at all, pytest recompiled itself on every run (0.4 s became 1.75 s)
    and a 1 s ``--timeout`` killed the claims. If warming fails, that is still
    the fallback: slow, never the tree's bytecode.
    """
    # Not realpath: a venv's python is a symlink, and resolved it loses the venv.
    interpreter = os.path.abspath(python or sys.executable)
    key = (interpreter, sandbox or "none")
    with _BYTECODE_LOCK:
        cached = _BYTECODE_CACHES.get(key)
        if cached is not None:
            return cached
        cache = tempfile.mkdtemp(prefix="adversary-pycache-")
        atexit.register(shutil.rmtree, cache, True)
        empty = tempfile.mkdtemp(prefix="adversary-warm-")
        try:
            env = {"PATH": "/usr/bin:/bin", "HOME": empty}
            if site.USER_BASE:
                env["PYTHONUSERBASE"] = site.USER_BASE
            # A real run, not --collect-only: running a test (and reporting a
            # failed assert) imports modules collection never does.
            Path(empty, "test_adversary_warm.py").write_text(
                "def test_pass():\n    assert 1\n\n\ndef test_fail():\n    assert [1] == [2]\n")
            argv = [interpreter, "-X", f"pycache_prefix={cache}", "-m", "pytest", "-q",
                    "-p", "no:cacheprovider", "test_adversary_warm.py"]
            if sandbox == "bwrap":
                argv = bwrap_prefix(Path(empty), python=interpreter,
                                    writable=[Path(cache)]) + argv
            subprocess.run(
                argv,
                cwd=empty, env=env, capture_output=True, timeout=120, check=False,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        finally:
            shutil.rmtree(empty, True)
        if not any(Path(cache).rglob("*.pyc")):
            cache = os.path.join(os.devnull, "adversary-gate-pycache")
        _BYTECODE_CACHES[key] = cache
        return cache


def run_test(
    repo_dir: Path,
    test_path: str,
    test_id: str = "",
    timeout_seconds: Optional[int] = 30,
    cpu_seconds: Optional[int] = 10,
    mem_bytes: Optional[int] = 512 * 1024 * 1024,
    env: Optional[Mapping[str, str]] = None,
    file_bytes: int = 16 * 1024 * 1024,
    open_files: int = 256,
    processes: int = DEFAULT_PROCESSES,
    require_network_isolation: bool = False,
    command: Optional[str] = None,
    sandbox: Optional[str] = None,
    python: Optional[str] = None,
    targets: Optional[Sequence[str]] = None,
    writable: Sequence[Path] = (),
    readonly: Sequence[Path] = (),
    pytest_args: Sequence[str] = (),
) -> SandboxResult:
    """Run one test target under resource limits and return raw evidence.

    Output is *kept*, not discarded: callers persist it. The previous version
    threw ``stdout``/``stderr`` away and logged only exit-code counts, which
    made the "evidence log" contain no evidence.

    ``command`` replaces pytest with the caller's own command (see
    :func:`_argv` for the pass/fail/harness convention). ``sandbox`` wraps
    the whole thing in ``bwrap`` when asked; it is opt-in because it needs a
    binary this package cannot install for you.

    ``timeout_seconds``, ``cpu_seconds`` and ``mem_bytes`` accept ``None`` for
    "no limit"; zero and negatives are still refused, because a limit of zero
    is a typo, not a policy.

    ``HOME`` points at a private directory created for this run and removed
    after it, unless ``env`` names one. Tools that insist on a home (npm,
    cargo, pip caches) get somewhere to write that is neither the repository
    nor the operator's real home. The user site the gate itself sees stays
    importable through ``PYTHONUSERBASE``, which does not follow ``HOME``.
    """
    for name, value in (
        ("timeout_seconds", timeout_seconds),
        ("cpu_seconds", cpu_seconds),
        ("mem_bytes", mem_bytes),
        ("file_bytes", file_bytes),
        ("open_files", open_files),
        ("processes", processes),
    ):
        if value is not None and value <= 0:
            raise ValueError(f"{name} must be positive")

    if require_network_isolation and os.environ.get("ADVERSARY_NETWORK_ISOLATED") != "1":
        raise RuntimeError(
            "network isolation is required; run inside an outer sandbox and "
            "set ADVERSARY_NETWORK_ISOLATED=1"
        )

    root = Path(repo_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"repo_dir is not a directory: {repo_dir}")
    sandbox, _ = resolve_sandbox(sandbox, python)

    safe_env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        # Never the tree's ``__pycache__``: see :func:`_bytecode_cache`.
        "PYTHONPYCACHEPREFIX": _bytecode_cache(python, sandbox),
    }
    if site.USER_BASE:
        safe_env["PYTHONUSERBASE"] = site.USER_BASE
    if env:
        safe_env.update(env)

    argv = _argv(root, test_path, test_id, command, python=python, targets=targets,
                 pytest_args=pytest_args)
    if sandbox == "bwrap":
        # Resolved *before* Popen so a missing binary is a usage error the
        # caller sees, not a run that quietly happened unsandboxed.
        cache = safe_env["PYTHONPYCACHEPREFIX"]
        warm = [Path(cache)] if Path(cache).is_dir() else []
        argv = bwrap_prefix(root, python=python, writable=writable,
                            readonly=[*readonly, *warm]) + argv
    elif sandbox not in (None, "", "none"):
        raise ValueError(f"unknown sandbox: {sandbox!r} (expected 'none', 'bwrap' or 'auto')")

    preexec = (
        _limit_resources(cpu_seconds, mem_bytes, file_bytes, open_files, processes)
        if resource
        else None
    )

    # Created last, after everything above that can raise, so the ``finally``
    # below is the only exit and always removes it.
    private_home: Optional[str] = None
    if "HOME" not in safe_env:
        private_home = tempfile.mkdtemp(prefix="adversary-home-")
        safe_env["HOME"] = private_home

    proc: Optional[subprocess.Popen[str]] = None
    try:
        with _SPAWN_LOCK:
            proc = subprocess.Popen(
                argv,
                cwd=str(root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=safe_env,
                preexec_fn=preexec,
                start_new_session=True,
            )
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
        returncode = proc.returncode
        if sandbox == "bwrap" and returncode - 128 in _SIGNALS:
            # bwrap reports a child killed by a signal as 128 + its number;
            # without it the same death reads -N. Read alike, a mutant the CPU
            # limit killed was a hang without the sandbox and stillborn inside
            # it (3.0.18). A test can exit 137 on purpose, but it can as well
            # kill itself with SIGKILL outside bwrap: nothing new is granted.
            returncode = 128 - returncode
        # The pytest heuristics below look for pytest's own error strings;
        # applying them to an arbitrary caller command would rewrite that
        # command's real exit code on the strength of unrelated text.
        code = (
            returncode
            if command
            else _nothing_passed(
                _stopped_with_zero(_detect_harness_error(returncode, stdout, stderr), stdout), stdout)
        )
        return SandboxResult(_detect_resource_death(code, stdout, stderr), stdout, stderr, False)
    except subprocess.TimeoutExpired as exc:
        assert proc is not None
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = proc.communicate()
        out = exc.stdout if exc.stdout is not None else stdout
        err = exc.stderr if exc.stderr is not None else stderr
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        if isinstance(err, bytes):
            err = err.decode(errors="replace")
        # -1 is deliberately distinct from pytest's own codes: a timeout is
        # the harness giving up, not pytest reporting a failure.
        return SandboxResult(-1, out or "", err or "", True)
    finally:
        if private_home is not None:
            shutil.rmtree(private_home, ignore_errors=True)


def _what_was_reported(stdout: str, stderr: str) -> str:
    """The output without the source lines a traceback quotes (4.0.0)."""
    # pytest prints the failing function's code, indented or behind ">". An
    # ``except MemoryError:`` or a comment naming an error there is code, not
    # what happened, and it turned a killed mutant into a stillborn one. What
    # was raised stays: "E   MemoryError", "python3: No module named pytest".
    return "\n".join(line for line in f"{stdout}\n{stderr}".splitlines()
                     if line[:1] not in (" ", "\t", ">"))


def _detect_resource_death(exit_code: int, stdout: str, stderr: str) -> int:
    """A run the limits killed is not a test that failed (AG-024).

    Only exit 1 is rewritten, because it is the only code the exit map counts
    as evidence; anything else is already unrunnable. The rewrite goes in the
    safe direction: a real failure that happens to print one of these markers
    becomes INCONCLUSIVE, never MERGE.
    """
    if exit_code != 1:
        return exit_code
    combined = _what_was_reported(stdout, stderr)
    if any(marker in combined for marker in RESOURCE_DEATH_MARKERS):
        return HARNESS_DIED
    return exit_code


#: pytest's closing count line: ``1 passed, 2 skipped in 0.03s``.
_SUMMARY = re.compile(r"^=* ?\d+ [a-z]+\b.* in \d+(?:\.\d+)?s\b")

#: A colour code. ``--color=yes`` in a project's addopts puts them in front of
#: the count line, which then matched nothing: every run read as "nothing ran".
_COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def without_colour(text: str) -> str:
    """``text`` with its colour codes removed."""
    return _COLOUR.sub("", text)


def summary_lines(stdout: str) -> List[str]:
    """pytest's count lines in ``stdout``, colour codes removed."""
    lines = (without_colour(raw).strip() for raw in stdout.splitlines())
    return [line for line in lines if _SUMMARY.match(line)]


def _stopped_with_zero(exit_code: int, stdout: str) -> int:
    """Exit 0 from a run that ended before its last test is 2, *interrupted*."""
    # ``pytest.exit(reason, returncode=0)``: the tests after it never ran, and
    # pytest exits with the code it was given. A baseline test that stopped the
    # suite on the patch's code passed for a suite with nothing failing
    # (4.1.0). pytest names the stop below its count line, on a line of ``!``.
    if exit_code != 0:
        return exit_code
    lines = [without_colour(raw).strip() for raw in stdout.splitlines()]
    counts = [index for index, line in enumerate(lines) if _SUMMARY.match(line)]
    return 2 if any(line.startswith("!") for line in lines[max(counts, default=0):]) else 0


def _nothing_passed(exit_code: int, stdout: str) -> int:
    """Exit 0 with no test that passed is no evidence: 5, *nothing ran*.

    pytest exits 0 when every selected test was skipped or xfailed. A baseline
    test marked ``skipif(not hasattr(pay, "LEGACY_ROUNDING"))`` skipped itself
    once the patch dropped the flag, and counted as passing on both sides
    (3.0.14). Every count line must say ``passed``: a test can print one of
    its own, never remove pytest's. No count line at all is no evidence either.
    """
    if exit_code != 0:
        return exit_code
    lines = summary_lines(stdout)
    if lines and all("passed" in line for line in lines):
        return exit_code
    return 5


def _detect_harness_error(exit_code: int, stdout: str, stderr: str) -> int:
    """Ensure missing pytest or harness crashes become UNRUNNABLE (3/4).

    Never exit 0: pytest ran and every test passed, and those markers are text
    a test can print. A surviving mutant whose run printed one was rewritten
    to "stillborn" and left the score (3.0.12).
    """
    if exit_code == 0:
        return exit_code
    combined = _what_was_reported(stdout, stderr).lower()
    if "no module named pytest" in combined or "no module named 'pytest'" in combined:
        return 3
    if "pytest: error:" in combined:
        return 4
    return exit_code

