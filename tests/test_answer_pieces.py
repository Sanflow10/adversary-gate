"""The pieces of the 4.1.0 answer, each on its own.

The gate's run over its own 4.1.0 branch left these branches with no claim
that noticed them broken: a record that is missing, a suite red on both sides
read three ways, a line counted as covered. Each is called directly here.
"""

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
from adversary_gate.verifiers.suite_ids import failing_ids  # noqa: E402

ARGS = argparse.Namespace(
    suite_strength_floor=0.75, strength_confidence=0.80, coverage_floor=0.80, diff=None,
    coverage_json=None, full_suite_cpu_seconds=60, full_suite_timeout=900, full_suite_memory=4096)
HELD = [mock.Mock(outcome=Outcome.VERIFIED)]
NOTHING_NEW = {"new": [], "flaky": [], "fixed": []}
BROKE = {"new": ["t.py::test_b"], "flaky": [], "fixed": []}
FLAKY = {"new": [], "flaky": ["t.py::test_b"], "fixed": []}
# Four of four killed, everything measured: only the sample is too small.
SMALL = {"measured": True, "mutants_counted": 4, "mutants_killed": 4, "interval": [0.7, 1.0]}


class TestTheStrengthShortfall(unittest.TestCase):
    def test_with_no_record_it_is_unmeasured_and_empty(self):
        for mutation in (None, {}, {"survivors": None, "unmutated_lines": None}):
            with self.subTest(mutation=mutation):
                found = cli._strength_shortfall(mutation, 0.5, ARGS)
                self.assertEqual((found["kind"], found["mutants_survived"], found["unbroken_lines"]),
                                 ("unmeasured", 0, []))

    def test_the_counts_are_the_records(self):
        found = cli._strength_shortfall({**SMALL, "mutants_killed": 3, "survivors": ["a.py:1"]}, 0.5, ARGS)
        self.assertEqual((found["kind"], found["mutants_counted"], found["mutants_killed"],
                          found["mutants_survived"]), ("survivors", 4, 3, 1))

    def test_the_kind_and_the_lines_no_mutant_broke(self):
        self.assertEqual(cli._strength_shortfall(SMALL, 0.7, ARGS)["kind"], "small_sample")
        found = cli._strength_shortfall({**SMALL, "unmutated_lines": ["a.py:1"]}, 0.7, ARGS)
        self.assertEqual((found["kind"], found["unbroken_lines"]), ("unmeasured", ["a.py:1"]))

    def test_nothing_is_short_at_the_floor_or_with_no_bound(self):
        for lower in (None, 0.75, 0.9):
            self.assertIsNone(cli._strength_shortfall(SMALL, lower, ARGS))


class TestTheSmallChangeReview(unittest.TestCase):
    def _review(self, codes, compared=None, *, decision=Decision.INCONCLUSIVE, coverage=1.0):
        return cli._small_change_review(decision, HELD, codes, ARGS, coverage_ratio=coverage,
                                        mutation=SMALL, fix_proven=True, unjudged=None,
                                        suite_compared=compared)

    def test_a_suite_that_kept_what_passed_lets_it_through(self):
        for codes, compared in ((None, None), ((0, 0), None), ((1, 1), NOTHING_NEW)):
            with self.subTest(codes=codes, compared=compared):
                self.assertEqual(self._review(codes, compared)["kind"], "small_change")

    def test_a_suite_that_did_not_is_no_small_change(self):
        for compared in (None, BROKE, FLAKY):
            with self.subTest(compared=compared):
                self.assertIsNone(self._review((1, 1), compared))

    def test_another_decision_or_a_low_coverage_is_none_either(self):
        self.assertIsNone(self._review(None, decision=Decision.BLOCK))
        self.assertIsNone(self._review(None, coverage=0.5))


class TestTheReason(unittest.TestCase):
    def _reason(self, codes, compared=None, decision=Decision.INCONCLUSIVE, **more):
        return cli._reason(decision, HELD, HELD[0], codes, ARGS, coverage_ratio=1.0,
                           suite_compared=compared, **more)

    def test_killed_on_both_sides_names_the_signals(self):
        reason = self._reason((-9, -24))
        self.assertIn("killed on both sides (SIGKILL on the baseline, SIGXCPU on the patch)", reason)

    def test_red_on_both_sides_and_not_compared_says_it_cannot_tell(self):
        self.assertIn("already failed on the baseline (exit 1)", self._reason((1, 1)))

    def test_a_claim_that_did_not_hold_explains_itself_first(self):
        open_claim = mock.Mock(outcome=Outcome.UNVERIFIED, reason="the claim timed out")
        self.assertEqual(cli._reason(Decision.INCONCLUSIVE, [open_claim], open_claim, (1, 1), ARGS),
                         "the claim timed out")

    def test_a_block_names_the_tests_that_broke_or_the_suite(self):
        self.assertIn("1 of its tests that pass there fail on the patch's code (t.py::test_b)",
                      self._reason((1, 1), BROKE, Decision.BLOCK))
        self.assertIn("the full suite passes on the baseline and fails on the patch (exit 1)",
                      self._reason((0, 1), None, Decision.BLOCK))

    def test_red_on_both_sides_and_compared_names_what_is_short(self):
        # The comparison settled the suite: what is left is the strength.
        for codes in ((1, 1), (0, 0)):
            with self.subTest(codes=codes):
                reason = self._reason(codes, NOTHING_NEW, strength_judged=0.5, mutation=SMALL)
                self.assertIn("below the 0.75 floor", reason)


class TestTheNextSteps(unittest.TestCase):
    def _steps(self, codes, compared=None, verdicts=HELD, decision=Decision.INCONCLUSIVE):
        return cli._next_steps(decision, verdicts, codes, ARGS, coverage_ratio=1.0,
                               mutation=None, suite_compared=compared)

    def test_a_new_failure_is_code_to_fix_and_nothing_new_is_nothing(self):
        steps = self._steps((1, 1), BROKE, decision=Decision.BLOCK)
        self.assertEqual([s["action"] for s in steps], ["fix_code"])
        self.assertIn("t.py::test_b", steps[0]["why"])
        self.assertEqual(self._steps((1, 1), NOTHING_NEW), [])

    def test_killed_on_the_patch_alone_or_on_a_red_baseline(self):
        self.assertIn("--serial-sides", self._steps((0, -9))[0]["flags"])
        self.assertEqual(self._steps((0, 1))[0]["action"], "fix_code")
        self.assertEqual(self._steps((1, -9))[0]["flags"], ["--full-suite-path"])

    def test_a_claim_killed_by_sigkill_names_both_limits(self):
        for code, flags in ((-9, [["--timeout", "--cpu-seconds"]]), (-24, [["--cpu-seconds"]]), (9, [])):
            with self.subTest(code=code):
                run = SimpleNamespace(baseline_exit_codes=[0], patch_exit_codes=[code])
                verdict = mock.Mock(outcome=Outcome.UNVERIFIED, outcome_run=run, reason="r")
                steps = self._steps(None, verdicts=[verdict])
                self.assertEqual([s["flags"] for s in steps if s["action"] == "raise_limit"], flags)
        self.assertEqual(describe(-9), "killed (SIGKILL)")
        self.assertIn("SIGXCPU", describe(-24))


class TestAClaimALimitStopped(unittest.TestCase):
    def test_on_either_side_by_any_of_the_three(self):
        for code, stopped in ((-1, True), (-24, True), (-9, True), (-11, False), (9, False), (1, False)):
            for baseline, patch in (([code], [0]), ([0], [code])):
                with self.subTest(baseline=baseline, patch=patch):
                    run = SimpleNamespace(baseline_exit_codes=baseline, patch_exit_codes=patch)
                    verdict = mock.Mock(outcome=Outcome.UNVERIFIED, outcome_run=run)
                    self.assertEqual(cli._limit_codes(verdict), {"baseline": baseline, "patch": patch})
                    self.assertEqual(cli._stopped_by_a_limit(verdict), stopped)

    def test_with_no_run_at_all_there_is_none(self):
        verdict = mock.Mock(outcome=Outcome.UNVERIFIED, outcome_run=None)
        self.assertEqual(cli._limit_codes(verdict), {"baseline": [], "patch": []})
        self.assertFalse(cli._stopped_by_a_limit(verdict))


class TestWhichTestsFailWhere(unittest.TestCase):
    IDS = frozenset({"t.py::test_a", "t.py::test_b"})

    def _run(self, *failed, code=1, ids=IDS):
        head = "=== short test summary info ===\n" if failed else ""
        out = head + "".join(f"FAILED t.py::{name} - x\n" for name in failed)
        counts = (f"{len(failed)} failed, " if failed else "") + f"{2 - len(failed)} passed in 0.1s\n"
        return (out + counts, ids, code)

    def test_new_flaky_and_fixed(self):
        a, b, none = self._run("test_a"), self._run("test_b"), self._run(code=0)
        both = self._run("test_a", "test_b")
        self.assertEqual(cli._suite_failures([both], [a])["new"], ["t.py::test_b"])
        self.assertEqual(cli._suite_failures([a], [a, b])["flaky"], ["t.py::test_a"])
        self.assertEqual(cli._suite_failures([b, none], [both])["fixed"], ["t.py::test_a"])

    def test_one_side_that_cannot_be_read_compares_nothing(self):
        good = self._run("test_a")
        unread = {"no ids": self._run("test_a", ids=None), "failed, exit 2": self._run("test_a", code=2),
                  "nothing failed, exit 1": self._run(code=1), "no count line": ("", self.IDS, 0)}
        for name, bad in unread.items():
            with self.subTest(name):
                self.assertIsNone(cli._suite_failures([bad], [good]))
                self.assertIsNone(cli._suite_failures([good], [bad]))
                self.assertIsNone(cli._suite_failures([good, bad], [good]))


class TestARedSuiteJudged(unittest.TestCase):
    IDS = TestWhichTestsFailWhere.IDS

    def _attempt(self, *failed, code=1, oracle=None, own=None):
        out, ids, code = TestWhichTestsFailWhere()._run(*failed, code=code)
        return SimpleNamespace(stdout=out, exit_code=code), oracle, out, ids, own

    def _judge(self, attempt, *, base=("test_a",), second=None, again=None):
        """The result, and how many times each extra run was asked for."""
        asked = {"again": 0, "baseline": 0}

        def rerun():
            asked["again"] += 1
            return again

        def baseline_again():
            asked["baseline"] += 1
            return self._attempt(*(base if second is None else second))[0]

        found = cli._compare_red_suites(
            attempt, self._attempt(*base)[0], self.IDS, patch_ids=lambda: self.IDS,
            again=rerun if again else None, baseline_again=baseline_again)
        return (*found, asked)

    def test_nothing_new_is_checked_against_a_second_baseline_run(self):
        attempt = self._attempt("test_a")
        compared, judged, unsettled, asked = self._judge(attempt)
        self.assertEqual((compared["new"], compared["flaky"], unsettled), ([], [], None))
        self.assertIs(judged, attempt)
        self.assertEqual(asked, {"again": 0, "baseline": 1})

    def test_failed_in_one_of_two_baseline_runs_is_flaky(self):
        compared, _, unsettled, _ = self._judge(self._attempt("test_a"), second=("test_b",))
        self.assertEqual((compared["new"], compared["flaky"]), ([], ["t.py::test_a"]))
        self.assertIn("1 test(s) that fail on the patch's code failed in only one of two baseline "
                      "runs (t.py::test_a)", unsettled)

    def test_a_second_baseline_run_that_cannot_be_read_compares_nothing(self):
        compared, _, unsettled, _ = self._judge(self._attempt("test_a"), second=())
        self.assertEqual((compared, unsettled), (None, None))

    def test_a_new_failure_with_nothing_beside_it_decides_at_once(self):
        compared, _, unsettled, asked = self._judge(self._attempt("test_b"))
        self.assertEqual((compared["new"], unsettled), (["t.py::test_b"], None))
        self.assertEqual(asked, {"again": 0, "baseline": 0})

    def test_a_new_failure_beside_the_mutants_has_to_come_back_alone(self):
        back = self._attempt("test_a", "test_b", oracle=7)
        compared, judged, unsettled, asked = self._judge(self._attempt("test_b"), again=back)
        self.assertEqual((compared["new"], unsettled), (["t.py::test_b"], None))
        self.assertIs(judged, back)
        self.assertEqual(asked, {"again": 1, "baseline": 0})
        # Gone, or a run that cannot be read: no block, and no pass.
        for name, gone in (("gone", self._attempt("test_a", oracle=7)), ("unread", self._attempt(oracle=7))):
            with self.subTest(name):
                compared, judged, unsettled, asked = self._judge(self._attempt("test_b"), again=gone)
                self.assertIsNone(compared)
                self.assertIs(judged, gone)
                self.assertIn("1 of the tests that pass there failed while it ran alongside the "
                              "mutants (t.py::test_b)", unsettled)

    def test_with_an_oracle_the_patchs_own_tests_count_too(self):
        own = self._attempt("test_b")[0]
        # The oracle's exit code goes with the output, the run's own with its own.
        compared, *_ = self._judge((own, 1, *self._attempt("test_a")[2:4], own))
        self.assertEqual(compared["new"], ["t.py::test_b"])

    def test_a_run_that_cannot_be_read_asks_for_no_other(self):
        compared, _, unsettled, asked = self._judge(self._attempt("test_b", code=2), again=self._attempt())
        self.assertEqual((compared, unsettled), (None, None))
        self.assertEqual(asked, {"again": 0, "baseline": 0})


class TestSkippingMoreOnThePatch(unittest.TestCase):
    ONE, TWO = "1 failed, 1 skipped in 0.1s\n", "1 failed, 2 skipped in 0.1s\n"

    def test_the_place_names_it_even_with_equal_counts(self):
        found = cli._skips_more(self.ONE, self.ONE, {"a.py:1": 1}, {"b.py:1": 1})
        self.assertIn("skip 1 there and 1 on the baseline, more at a.py:1: a test outside", found)

    def test_the_counts_decide_when_a_place_is_unread(self):
        for sites in ((None, {"a.py:1": 1}), ({"a.py:1": 2}, None), (None, None)):
            with self.subTest(sites=sites):
                self.assertIn("skip 2 there and 1 on the baseline: a test outside",
                              cli._skips_more(self.TWO, self.ONE, *sites))
                self.assertIsNone(cli._skips_more(self.ONE, self.ONE, *sites))

    def test_no_more_than_before_is_nothing(self):
        self.assertIsNone(cli._skips_more(self.ONE, self.TWO, {"a.py:1": 1}, {"a.py:1": 2}))


class TestWhetherToCountByTheProbes(unittest.TestCase):
    def test_the_four_cases(self):
        saw = {"canary": {"witnessed": {"a.py": [1]}}}
        self.assertEqual(cli._probed_coverage(saw, False), (True, True, {"a.py": [1]}))
        self.assertEqual(cli._probed_coverage(saw, True), (True, True, {"a.py": [1]}))
        # No neutral copy ran: nothing is covered, unless the strength is already unmeasured.
        for none in ({}, {"canary": None}, {"canary": {"files": []}}):
            with self.subTest(none=none):
                self.assertEqual(cli._probed_coverage(none, False), (True, False, {}))
                self.assertFalse(cli._probed_coverage(none, True)[0])
        # It ran and no probe did: that is measured, and it is zero lines.
        self.assertEqual(cli._probed_coverage({"canary": {"witnessed": {}}}, True), (True, True, {}))


class TestReadingErrorsAndAGreenRun(unittest.TestCase):
    def test_two_errors_are_read_as_one_is(self):
        ids = frozenset({"t.py::test_a", "t.py::test_b"})
        out = "=== short test summary info ===\nERROR t.py::test_a - x\nERROR t.py::test_b - x\n2 errors in 0.1s\n"
        self.assertEqual(failing_ids(out, ids), ids)

    def test_with_no_summary_nothing_failed_or_it_is_not_read(self):
        ids = frozenset({"t.py::test_a"})
        self.assertEqual(failing_ids("FAILED t.py::test_a - printed\n1 passed in 0.1s\n", ids), frozenset())
        self.assertIsNone(failing_ids("FAILED t.py::test_a - printed\n1 failed in 0.1s\n", ids))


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
