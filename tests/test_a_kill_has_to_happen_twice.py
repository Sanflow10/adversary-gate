"""A run that fails once is not yet a mutant the claims noticed (3.0.23)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402
from adversary_gate.verifiers import strength  # noqa: E402
from adversary_gate.verifiers.strength import _failed_claim, measure_mutation_score  # noqa: E402

BASE = "def fee(n):\n    return 0\n"
PATCH = "def fee(n):\n    base = n * 3\n    if n > 10:\n        base = base + 7\n    return base - 1\n"
#: Runs every line and checks nothing: every mutant survives it.
WEAK = "from calc import fee\n\n\ndef test_fee():\n    fee(5)\n    fee(20)\n"
STRONG = ("from calc import fee\n\n\ndef test_fee():\n    assert fee(5) == 14\n    assert fee(20) == 66\n"
          "    assert fee(10) == 29\n    assert fee(11) == 39\n")
FAILED = "FAILED test_calc.py::test_fee - assert 1 == 2\n1 failed in 0.01s\n"
STOPPED = SandboxResult(-9, "", "", False)


class TestAKillHasToHappenTwice(unittest.TestCase):
    def _measure(self, answers=lambda run, only: None, claims=WEAK, oracle=None, **kwargs):
        """``answers(run, only)`` stands in for a mutant's run, or None to run it for real."""
        real, seen, asked = strength.run_test, {}, []

        def run(directory, *args, **kw):
            source = "\n".join(line for line in (Path(directory) / "calc.py").read_text().splitlines()
                               if not line.startswith("#"))
            if source == PATCH.rstrip("\n") or "__w" in source:
                return real(directory, *args, **kw)
            seen[source] = seen.get(source, 0) + 1
            only = kw.get("targets")
            asked.append(only)
            return answers(seen[source], only) or real(directory, *args, **kw)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for side, code in (("baseline", BASE), ("patch", PATCH)):
                (root / side).mkdir()
                (root / side / "calc.py").write_text(code)
                (root / side / "test_calc.py").write_text(claims)
            if oracle:
                shutil.copytree(root / "patch", root / "oracle")
                (root / "oracle" / "test_calc.py").write_text(oracle)
                kwargs.update(oracle_dir=root / "oracle", oracle_targets=["test_calc.py::test_fee"])
            with mock.patch.object(strength, "run_test", side_effect=run):
                score, detail = measure_mutation_score(
                    root / "baseline", root / "patch", "test_calc.py",
                    timeout_seconds=60, cpu_seconds=30, **kwargs)
        self.assertTrue(detail["mutants"])
        self.assertEqual(detail["reference_run"]["signal_counts_as_kill"], True)
        return score, detail["mutants"], asked

    def _results(self, mutants):
        return {(m["result"], m.get("first_exit_code"), m.get("exit_code")) for m in mutants}

    def test_nothing_is_killed_by_a_claim_that_checks_nothing(self):
        _, mutants, asked = self._measure()
        self.assertEqual(self._results(mutants), {("survived", None, None)})
        self.assertEqual(asked, [None] * len(mutants))  # nothing failed, nothing is asked again

    def test_a_failure_that_does_not_come_back_is_a_survivor(self):
        _, mutants, asked = self._measure(
            lambda run, only: SandboxResult(1, FAILED, "", False) if run == 1 else None)
        self.assertEqual(self._results(mutants), {("survived", 1, None)})
        # Every mutant once; then, for each, the failing test alone and every claim.
        self.assertEqual(asked, [None] * len(mutants) + [["test_calc.py::test_fee"], None] * len(mutants))

    def test_a_real_kill_costs_one_more_run_of_the_test_that_failed(self):
        score, mutants, asked = self._measure(claims=STRONG)
        self.assertEqual({m["result"] for m in mutants}, {"killed"}, mutants)
        self.assertEqual(asked, [None] * len(mutants) + [["test_calc.py::test_fee"]] * len(mutants))
        self.assertEqual(score.mutants_killed, score.mutants_total)

    def test_the_baselines_copy_of_the_claim_counts_too(self):
        # The patch's copy checks nothing; the baseline's fails, and one more run of each says so.
        _, mutants, asked = self._measure(oracle=STRONG)
        self.assertEqual({m["result"] for m in mutants}, {"killed"}, mutants)
        self.assertEqual(len(asked), 3 * len(mutants))

    def test_a_failure_only_the_whole_run_shows_is_a_kill(self):
        # A test that fails only after another one: alone it passes.
        _, mutants, _ = self._measure(
            lambda run, only: SandboxResult(0, "1 passed", "", False) if only
            else SandboxResult(1, FAILED, "", False))
        self.assertEqual(self._results(mutants), {("killed", None, None)})

    def test_a_failure_with_no_name_runs_every_claim_again(self):
        _, mutants, asked = self._measure(lambda run, only: SandboxResult(1, "1 failed", "", False))
        self.assertEqual(self._results(mutants), {("killed", None, None)})
        self.assertEqual(set(map(str, asked)), {"None"})

    def test_a_failure_of_a_test_that_is_no_claim_runs_every_claim_again(self):
        other = SandboxResult(1, FAILED.replace("test_fee", "test_other"), "", False)
        _, mutants, asked = self._measure(lambda run, only: other, test_id="test_fee")
        self.assertEqual(set(map(str, asked)), {"None"})

    def test_a_process_stopped_from_outside_is_asked_again(self):
        _, mutants, _ = self._measure(lambda run, only: STOPPED if run == 1 else None)
        self.assertEqual(self._results(mutants), {("survived", -9, None)})

    def test_a_process_always_stopped_from_outside_is_never_a_kill(self):
        score, mutants, _ = self._measure(lambda run, only: STOPPED)
        self.assertEqual(self._results(mutants), {("stillborn", None, -9)})
        self.assertFalse(score.is_measured)

    def test_the_cpu_limit_is_the_gates_own_and_is_not_repeated(self):
        _, mutants, asked = self._measure(lambda run, only: SandboxResult(-24, "", "", False))
        self.assertEqual(self._results(mutants), {("killed", None, -24)})
        self.assertEqual(len(asked), len(mutants))

    def test_a_crash_that_comes_back_is_a_kill(self):
        _, mutants, asked = self._measure(lambda run, only: SandboxResult(-11, "", "", False))
        self.assertEqual(self._results(mutants), {("killed", None, -11)})
        self.assertEqual(len(asked), 2 * len(mutants))

    def test_an_error_in_the_second_run_is_no_evidence(self):
        def answers(run, only):
            if run > 1:
                raise OSError("no space left")
            return SandboxResult(1, "1 failed", "", False)
        _, mutants, _ = self._measure(answers)
        self.assertEqual({m["result"] for m in mutants}, {"harness-error"})
        self.assertIn("no space left", mutants[0]["error"])


class TestTheFailingTestIsReadFromTheSummary(unittest.TestCase):
    def test_only_a_claim_is_asked_again(self):
        for line, claimed, expected in (
            ("FAILED tests/test_a.py::test_x - assert 1 == 2", ["tests/test_a.py::test_x"], "tests/test_a.py::test_x"),
            ("FAILED tests/test_a.py::T::test_x", ["tests/test_a.py"], "tests/test_a.py::T::test_x"),
            ("ERROR tests/test_a.py::test_x - KeyError", ["tests/test_a.py::test_x"], "tests/test_a.py::test_x"),
            ("FAILED tests/test_a.py::test_x[a b] - E", ["tests/test_a.py::test_x"], "tests/test_a.py::test_x[a b]"),
            # Printed by the code under test: another test, or an option.
            ("FAILED tests/test_b.py::test_y - E", ["tests/test_a.py::test_x"], None),
            ("FAILED tests/test_a.py::test_xy - E", ["tests/test_a.py::test_x"], None),
            ("FAILED -pevil::x", ["tests/test_a.py::test_x"], None),
            ("it FAILED tests/test_a.py::test_x", ["tests/test_a.py::test_x"], None),
        ):
            with self.subTest(line):
                self.assertEqual(_failed_claim("1 failed\n" + line + "\n", claimed), expected)


if __name__ == "__main__":
    unittest.main()
