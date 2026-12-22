"""The pieces of the answer the 3.0.21 changes touched, one at a time (3.0.21)."""

from __future__ import annotations

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate import cli  # noqa: E402
from adversary_gate.core.exitmap import describe  # noqa: E402
from adversary_gate.core.gate import Decision  # noqa: E402
from adversary_gate.core.types import Outcome  # noqa: E402
from adversary_gate.verifiers.coverage import covered_diff_ratio, uncovered_lines  # noqa: E402

ARGS = argparse.Namespace(
    suite_strength_floor=0.75, strength_confidence=0.80, coverage_floor=0.80, diff=None,
    coverage_json=None, full_suite_cpu_seconds=60, full_suite_timeout=900, full_suite_memory=4096)
HELD = [mock.Mock(outcome=Outcome.VERIFIED)]


class TestTheReasonNamesTheSignals(unittest.TestCase):
    def test_killed_on_both_sides(self):
        reason = cli._reason(Decision.INCONCLUSIVE, HELD, HELD[0], (-9, -24), ARGS, coverage_ratio=1.0)
        self.assertIn("killed on both sides (SIGKILL on the baseline, SIGXCPU on the patch)", reason)


class TestTheNextSteps(unittest.TestCase):
    def test_a_claim_stopped_by_a_limit_names_the_flags(self):
        cases = ((-9, [["--timeout", "--cpu-seconds"]]), (-24, [["--cpu-seconds"]]), (9, []))
        for code, flags in cases:
            with self.subTest(code=code):
                run = SimpleNamespace(baseline_exit_codes=[0], patch_exit_codes=[code])
                verdict = mock.Mock(outcome=Outcome.UNVERIFIED, outcome_run=run, reason="r")
                steps = cli._next_steps(Decision.INCONCLUSIVE, [verdict], None, ARGS,
                                        coverage_ratio=1.0, mutation=None)
                self.assertEqual([s["flags"] for s in steps if s["action"] == "raise_limit"], flags)
        self.assertEqual(describe(-9), "killed (SIGKILL)")

    def test_the_sigkill_step_says_why_and_no_more(self):
        run = SimpleNamespace(baseline_exit_codes=[0], patch_exit_codes=[-9])
        verdict = mock.Mock(outcome=Outcome.UNVERIFIED, outcome_run=run, reason="r")
        steps = cli._next_steps(Decision.INCONCLUSIVE, [verdict], None, ARGS, coverage_ratio=1.0, mutation=None)
        self.assertEqual([s["why"] for s in steps if s["action"] == "raise_limit"],
                         ["a run of this claim was killed by SIGKILL: the CPU limit's hard end, "
                          "or the system out of memory"])


class TestTheRowsOfNoDiff(unittest.TestCase):
    def test_without_a_diff_there_are_none(self):
        self.assertEqual(cli._diff_rows(argparse.Namespace(diff=None)), {})


class TestALineCountsAsRun(unittest.TestCase):
    SOURCE = "def f(a, b):\n    return (a +\n            b)\n\n\ndef g(a):\n    return a\n"
    DIFF = "--- /dev/null\n+++ b/calc.py\n@@ -0,0 +1,7 @@\n" + "".join(
        f"+{line}\n" for line in SOURCE.split("\n")[:-1])

    def _covered(self, executed, witnessed=None):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "calc.py").write_text(self.SOURCE)
            found = covered_diff_ratio(self.DIFF, {"files": {"calc.py": {"executed_lines": executed}}},
                                       source_root=Path(directory), witnessed=witnessed)
        return found.covered_lines, found.changed_lines

    def test_only_with_its_statement_run(self):
        self.assertEqual(self._covered([]), (0, 5))
        self.assertEqual(self._covered([2]), (2, 5))  # the return and its second line
        self.assertEqual(self._covered([3]), (1, 5))  # the second line alone

    def test_the_lines_left_over_are_named(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "calc.py").write_text(self.SOURCE)
            self.assertEqual(uncovered_lines(self.DIFF, {"files": {"calc.py": {"executed_lines": [1, 2, 6]}}},
                                             source_root=Path(directory)), {"calc.py": [7]})

    def test_and_only_if_the_probe_saw_it_when_there_is_one(self):
        self.assertEqual(self._covered([1, 2, 6, 7], {"calc.py": [2]}), (1, 5))
        self.assertEqual(self._covered([1, 2, 6, 7], {}), (0, 5))


if __name__ == "__main__":
    unittest.main()
