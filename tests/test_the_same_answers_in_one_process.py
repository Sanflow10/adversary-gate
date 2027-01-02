"""The cases of 4.3.0 again, with each claim called here instead of in a pytest of its own.

The slow files ask the whole gate and take minutes; these are the same cases and
the same answers in seconds, so that breaking one line of the gate can be asked
of all of them.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import os
import signal
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_a_line_no_claim_runs as lines  # noqa: E402
import test_failing_for_the_wrong_reason as reasons  # noqa: E402
import test_new_tests_true_before as before  # noqa: E402
import test_the_whole_line_goes_back as whole  # noqa: E402

from adversary_gate.core import gate  # noqa: E402
from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402
from adversary_gate.verifiers import strength  # noqa: E402


_ONE_AT_A_TIME = threading.Lock()


class _TooLong(BaseException):
    """A mutant that never ends."""


def _stop(*_):
    raise _TooLong


def call_it_here(directory, test_path, test_id="", *limits, targets=None, **more):
    """What :func:`run_test` answers for plain test functions, without the process."""
    with _ONE_AT_A_TIME:  # the gate asks both sides at once, and there is one sys.path here
        return _call(directory, test_path, test_id, targets)


def _call(directory, test_path, test_id, targets):
    tree, here, known = str(directory), os.getcwd(), set(sys.modules)
    names = list(targets or [test_path + (f"::{test_id}" if test_id else "")])
    said, code, shown = [], 0, io.StringIO()
    vars(sys).pop(strength._WITNESS_SEEN, None)  # a process of its own starts with none
    mine = threading.current_thread() is threading.main_thread()  # only there is a signal heard
    old_alarm = signal.signal(signal.SIGALRM, _stop) if mine else None
    sys.path.insert(0, tree)
    importlib.invalidate_caches()
    try:
        os.chdir(tree)
        if mine:
            signal.setitimer(signal.ITIMER_REAL, 5)
        with contextlib.redirect_stdout(shown):
            for name in names:
                path, _, wanted = name.partition("::")
                try:
                    module = importlib.import_module(Path(path).stem)
                except _TooLong:
                    raise
                except BaseException as exc:  # noqa: BLE001 -- pytest: an error while collecting
                    said.append(f"ERROR {path} - {type(exc).__name__}: {exc}")
                    code = 4 if wanted else 2
                    break
                for test in [wanted] if wanted else [n for n in vars(module) if n.startswith("test_")]:
                    try:
                        getattr(module, test)()
                    except _TooLong:
                        raise
                    except BaseException as exc:  # noqa: BLE001 -- pytest: a test that failed
                        said.append(f"FAILED {path}::{test} - {type(exc).__name__}: {exc}")
                        said.append(f"E   {type(exc).__name__}: {exc}")
                        code = 1
    except _TooLong:
        return SandboxResult(-9, "", "", True)
    finally:
        if mine:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, old_alarm)
        os.chdir(here)
        sys.path.remove(tree)
        for name in set(sys.modules) - known:
            if str(getattr(sys.modules[name], "__file__", None) or "").startswith(tree):
                del sys.modules[name]
    return SandboxResult(code, "\n".join([*said, "1 failed" if code else "1 passed", ""]), "", False)


class _Here:
    def setUp(self):
        super().setUp()
        for module in (gate, strength):
            patched = mock.patch.object(module, "run_test", call_it_here)
            patched.start()
            self.addCleanup(patched.stop)
        # Drawing the letters of its comment lines took four fifths of the time.
        plain = mock.patch.object(strength, "_padding", lambda length: "#" + "a" * max(1, length) + "\n")
        plain.start()
        self.addCleanup(plain.stop)


class TestBeside(_Here, lines.TestWhatIsAskedBesideTakesNoPlace):
    pass


class TestOnImport(_Here, lines.TestAValueTheModuleReadsOnImport):
    pass


class TestLines(_Here, lines.TestTheAnswer):
    pass


class TestOlderCheck(_Here, lines.TestAnOlderCheckNoLongerReached):
    pass


class TestPassedBy(_Here, lines.TestWhoPassesAnIfBy):
    pass


class TestWholeLine(_Here, whole.TestTheAnswer):
    pass


class TestReasons(_Here, reasons.TestTheAnswer):
    pass


class TestBefore(_Here, before.TestNewTestsTrueBefore):
    def test_with_no_fix_it_is_said_once(self):
        with tempfile.TemporaryDirectory() as directory:
            _, payload = before._cli_tree(Path(directory), {"dates.py": before.BEFORE, "test_dates.py": before.OLD},
                                          {"mix.py": before.MIX, "test_new.py": before.FIXES + before.KEEPS},
                                          ["test_new.py::test_mix", "test_new.py::test_plain"])
        self.assertEqual((payload["decision"], payload["fix_proven"]), ("merge", False), payload["reason"])
        self.assertEqual(payload["new_tests_true_before"], ["test_new.py::test_plain"])
        self.assertNotIn("old code too", payload["reason"])


if __name__ == "__main__":
    unittest.main()
