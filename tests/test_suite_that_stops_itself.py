"""A run that pytest ended before its last test is not a run that passed (4.1.0).

``pytest.exit(reason, returncode=0)`` in a baseline test ended the suite on the
patch's code: the tests after it never ran, the exit code was 0, and a patch
that broke one of them merged. pytest says so on a line of ``!``.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE  # noqa: E402
from adversary_gate.sandbox.runner import _stopped_with_zero, run_test  # noqa: E402
from adversary_gate.verifiers.suite_ids import failing_ids  # noqa: E402
from test_suite_red_on_both_sides import FIXED, _gate  # noqa: E402

API = "import inspect\n\nimport pytest\n\nfrom pkg.calc import price\n\n\n"
# Stops the suite once ``price`` takes a second argument, as every fix here does.
STOPS = API + ("def test_service():\n    if len(inspect.signature(price).parameters) != 1:\n"
               "        pytest.exit('service not ready', returncode={code})\n")
# Sorts after it: passes on the baseline, fails on the patch, if it runs at all.
LAST = API + "def test_the_old_call_is_kept():\n    assert len(inspect.signature(price).parameters) == 1\n"
# Each fails and errors in its teardown, so each counts twice in the totals.
TWICE = ("import pytest\n\n\n@pytest.fixture\ndef res():\n    yield 1\n    raise RuntimeError('cleanup')\n\n\n"
         "def test_old_one(res):\n    assert 1 == 2\n\n\ndef test_old_two(res):\n    assert 1 == 2\n")


def _suite(legacy: str, service: str):
    return _gate(FIXED, "--mutation-max", "0", extra_base={
        "tests/test_legacy.py": legacy, "tests/test_s_service.py": service, "tests/test_z_last.py": LAST})


class TestASuiteThatStopsOnThePatch(unittest.TestCase):
    def test_green_until_it_stopped_is_not_a_pass(self):
        code, payload = _suite("def test_old():\n    pass\n", STOPS.format(code=0))
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertEqual(payload["full_suite_exit_codes"], [0, 2])

    def test_red_already_and_stopped_is_not_compared(self):
        code, payload = _suite(TWICE, STOPS.format(code=1))
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertNotIn("full_suite_compared", payload["execution"])


class TestTheRun(unittest.TestCase):
    def _run(self, body: str):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "test_a.py").write_text(
                f"import pytest\n\n\ndef test_first():\n    pass\n\n\ndef test_stop():\n    {body}\n\n\n"
                "def test_never():\n    assert False\n")
            return run_test(Path(directory), "test_a.py", "").exit_code

    def test_stopped_with_zero_is_interrupted(self):
        # A long reason leaves one ``!`` on each side, and a newline splits it.
        for reason in ("'done'", "'one\\ntwo ' + 'x' * 90"):
            with self.subTest(reason=reason):
                self.assertEqual(self._run(f"pytest.exit({reason}, returncode=0)"), 2)

    def test_the_operators_own_command_keeps_its_exit_code(self):
        # Not pytest, or not run by the gate: a line of ``!`` is only its output.
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "check.py").write_text("print('1 passed in 0.1s')\nprint('!!! done !!!')\n")
            ran = run_test(Path(directory), "", "", command=f"{sys.executable} check.py")
        self.assertEqual((ran.exit_code, ran.stdout.count("!!! done !!!")), (0, 1))

    def test_a_run_that_went_on_fails_as_before(self):
        self.assertEqual(self._run("pass"), 1)


class TestReadingTheStop(unittest.TestCase):
    STOP = "!!!!! _pytest.outcomes.Exit: done !!!!!\n"

    def test_only_below_the_last_count_line(self):
        self.assertEqual(_stopped_with_zero(0, "1 passed in 0.1s\n" + self.STOP), 2)
        self.assertEqual(_stopped_with_zero(0, "\x1b[32m1 passed\x1b[0m in 0.1s\n\x1b[31m" + self.STOP), 2)
        # A test printed it, and the run went on to its count line.
        self.assertEqual(_stopped_with_zero(0, self.STOP + "1 passed in 0.1s\n"), 0)
        self.assertEqual(_stopped_with_zero(0, "1 passed in 0.1s\n" + self.STOP + "2 passed in 0.1s\n"), 0)
        self.assertEqual(_stopped_with_zero(0, "1 passed in 0.1s\ndone!\n"), 0)

    def test_with_no_count_line_anywhere_counts(self):
        self.assertEqual(_stopped_with_zero(0, self.STOP), 2)

    def test_another_exit_code_is_left_alone(self):
        self.assertEqual(_stopped_with_zero(1, "1 failed in 0.1s\n" + self.STOP), 1)

    def test_the_failures_of_a_stopped_run_are_not_read(self):
        ids = frozenset({"t.py::test_a", "t.py::test_never"})
        head = "=== short test summary info ===\nFAILED t.py::test_a - x\nERROR t.py::test_a - y\n"
        count = "1 failed, 1 error in 0.1s\n"
        self.assertEqual(failing_ids(head + count, ids), {"t.py::test_a"})  # what the totals alone say
        self.assertIsNone(failing_ids(head + count + self.STOP, ids))
        self.assertIsNone(failing_ids(head + "! a plugin's own words !\n" + count, ids))
        # Nothing failed, so no summary, and it stopped all the same.
        self.assertIsNone(failing_ids("2 passed in 0.1s\n" + self.STOP, ids))
        # A line of its own above the summary is a test's.
        self.assertEqual(failing_ids("! loud !\n" + head + count, ids), {"t.py::test_a"})


if __name__ == "__main__":
    unittest.main()
