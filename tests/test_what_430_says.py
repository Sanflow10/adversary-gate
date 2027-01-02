"""What the answers of 4.3.0 say, one function at a time and with no run of pytest."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_answer_pieces import ARGS, HELD, SMALL  # noqa: E402

from adversary_gate import cli  # noqa: E402
from adversary_gate.core import gate  # noqa: E402
from adversary_gate.core.gate import Decision, _name_not_there  # noqa: E402
from adversary_gate.core.types import CriticClaim, FailureClass  # noqa: E402
from adversary_gate.integrations import action_review  # noqa: E402
from adversary_gate.sandbox import runner  # noqa: E402
from adversary_gate.verifiers.suite_ids import skipped, suite_failures  # noqa: E402


def _mutant(line, result, **more):
    return {"file": "shop.py", "line": line, "result": result, "replaces": "x", **more}


class TestWhatTheReviewerReads(unittest.TestCase):
    def _why(self, **more):
        return cli._small_change_review(
            Decision.INCONCLUSIVE, HELD, None, ARGS, coverage_ratio=1.0, mutation={**SMALL, **more},
            fix_proven=True, unjudged=None)["why"]

    def test_with_nothing_else_to_say_it_ends_there(self):
        for more in ({}, {"unnoticed_lines": None}, {"unnoticed_lines": [], "mutants": []}):
            with self.subTest(more=more):
                self.assertTrue(self._why(**more).endswith("a person reviews the change instead"))

    def test_the_lines_no_claim_tells_apart(self):
        self.assertTrue(self._why(unnoticed_lines=["shop.py:3 was x"]).endswith(
            "instead; no claim tells these changed lines from the old ones: shop.py:3 was x"))

    def test_what_could_not_be_tried_and_nothing_that_could(self):
        mutants = [_mutant(1, "killed", beside=True), _mutant(2, "survived", beside=True),
                   _mutant(3, "no-op", beside=True), _mutant(4, "stillborn", beside=True),
                   _mutant(5, "stillborn", beside=True, only_said=True), _mutant(6, "stillborn"),
                   _mutant(7, "unjudged", beside=True)]
        self.assertTrue(self._why(mutants=mutants).endswith(
            "instead; what the change may have let through could not be tried at shop.py:4, shop.py:7"))


class TestTheNextSteps(unittest.TestCase):
    def _steps(self, mutation):
        return cli._next_steps(Decision.INCONCLUSIVE, HELD, None, ARGS, coverage_ratio=1.0, mutation=mutation)

    def _why(self, **more):
        step, = self._steps({"mutants": [_mutant(3, "survived", **more)]})
        self.assertEqual((step["action"], step["file"], step["line"], step["mutation"]),
                         ("kill_mutant", "shop.py", 3, "x"))
        return step["why"]

    def test_each_question_has_its_own_words(self):
        plain = "this change to the patched line went unnoticed by every claim"
        asked = "no claim notices this change to the patched line"
        for words, more in (
            (plain, {}), (plain, {"undoes_change": True}), (asked, {"beside": True}),
            (asked, {"passes_by": True}), (asked, {"new_value": True}), (asked, {"check_asked_another": True}),
            (asked, {"leaves_before_check": True}), (asked, {"discards_error": True}),
            ("the old line put back here went unnoticed", {"undoes_change": True, "beside": True}),
            ("no claim makes this assert fail", {"drops_assert": True, "beside": True}),
        ):
            with self.subTest(more=more):
                self.assertTrue(self._why(**more).startswith(words))

    def test_what_is_only_told_or_was_noticed_or_is_a_test_is_no_step(self):
        mutants = [_mutant(3, "survived", only_said=True), _mutant(4, "killed"),
                   {**_mutant(5, "survived"), "file": "tests/test_shop.py"}]
        self.assertEqual(self._steps({"mutants": mutants}), [])

    def test_an_assert_python_may_leave_out(self):
        step, = self._steps({"optimized_away": ["shop.py:7"]})
        self.assertEqual((step["action"], step["file"], step["line"]), ("raise_instead", "shop.py", 7))
        self.assertTrue(step["why"].startswith("python -O leaves this out"))

    def test_it_is_said_once_for_a_line(self):
        steps = self._steps({"mutants": [_mutant(7, "survived")], "optimized_away": ["shop.py:7", "shop.py:8"]})
        self.assertEqual([(s["action"], s["line"]) for s in steps], [("kill_mutant", 7), ("raise_instead", 8)])

    def test_with_no_record_there_is_no_step(self):
        for mutation in (None, {}, {"mutants": None, "optimized_away": None}):
            with self.subTest(mutation=mutation):
                self.assertEqual(self._steps(mutation), [])


class TestANameThatIsNotThere(unittest.TestCase):
    def _said(self, where, error):
        kind = error.partition(":")[0]
        return _name_not_there(f"E   {error}\n\n{where}:5: {kind}\n", "test_new.py")

    def test_in_the_test_or_in_a_helper_of_the_tests(self):
        error = "ImportError: cannot import name 'extra' from 'shop'"
        for where in ("test_new.py", "tests/test_helper.py", "conftest.py"):
            with self.subTest(where):
                self.assertEqual(self._said(where, error), error)

    def test_in_the_product_it_may_be_the_bug(self):
        self.assertEqual(self._said("shop.py", "NameError: name 'extra' is not defined"), "")

    def test_an_attribute_is_missing_or_a_wrong_value_came_back(self):
        for error, missing in (("AttributeError: module 'shop' has no attribute 'extra'", True),
                               ("AttributeError: 'Shop' object has no attribute 'extra'", True),
                               ("AttributeError: 'NoneType' object has no attribute 'extra'", False),
                               ("AttributeError: 'str' object has no attribute 'extra'", False),
                               ("AttributeError: extra", False)):
            with self.subTest(error):
                self.assertEqual(self._said("test_new.py", error), error if missing else "")


class TestHowMuchOfItIsSaid(unittest.TestCase):
    def test_the_error_it_ended_at_and_no_more_than_a_line(self):
        self.assertEqual(_name_not_there("E   AssertionError: x\n\ntest_new.py:5: NameError\n", "test_new.py"), "NameError: ")
        long = f"E   NameError: name '{'a' * 300}' is not defined\n\ntest_new.py:5: NameError\n"
        self.assertEqual(len(_name_not_there(long, "test_new.py")), 160)

    def test_what_failed_on_each_side(self):
        def ran(*red):
            lines = "".join(f"FAILED test_a.py::{one}\n" for one in red)
            return f"=== short test summary info ===\n{lines}{len(red)} failed, {3 - len(red)} passed in 0.01s\n", {f"test_a.py::{one}" for one in "abc"}, 1
        a, b, c = (f"test_a.py::{one}" for one in "abc")
        self.assertEqual(suite_failures([ran("a", "b")], [ran("b", "c")]), {
            "new": [a], "flaky": [], "fixed": [c], "failing_on_patch": [a, b], "failing_on_baseline": [b, c]})


class TestANewTestOnTheOldCode(unittest.TestCase):
    """What three runs of it there are worth; the runs are given."""

    def _seen(self, code, output):
        claim = CriticClaim("test_new.py", "test_new")
        judge = gate.Gate([])
        judge._runs = lambda *_, **__: ([code] * 3, output)
        judge._baseline_tests = lambda *_, **__: {}
        verdict = gate.GateVerdict(claim, FailureClass.CLAIM_DISCARDED, gate.Outcome.VERIFIED, "it is new")
        with tempfile.TemporaryDirectory() as directory:
            for side in ("baseline", "patch"):
                (Path(directory) / side).mkdir()
            return judge._fail_to_pass(verdict, claim, Path(directory) / "baseline", Path(directory) / "patch",
                                       SimpleNamespace(runs=3), {})

    def test_one_that_could_not_start_is_not_one_that_stopped_at_a_name(self):
        gone = "test_new.py:1: in <module>\n    from calc import power\nE   ImportError: cannot import name 'power' from 'calc'\n"
        for code in (2, 4):
            with self.subTest(code):
                verdict = self._seen(code, gone)
                self.assertIs(verdict.classification, FailureClass.CLAIM_DISCARDED)
                self.assertIn("could not run against the baseline's code", verdict.reason)
        self.assertIn("stops at a name that is not there yet", self._seen(1, gone).reason)

    def test_one_that_passes_there_is_told_whatever_it_prints(self):
        self.assertTrue(self._seen(0, "E   NameError: name 'q' is not defined\n1 passed\n").true_before)


class TestTheStepOfTheAction(unittest.TestCase):
    def _main(self, answer, exit_code=action_review.EXIT_INCONCLUSIVE, mode="review"):
        with tempfile.TemporaryDirectory() as directory:
            output, said = Path(directory) / "out", io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(answer))), contextlib.redirect_stdout(said):
                code = action_review.main(["--exit-code", str(exit_code), "--mode", mode, "--output", str(output)])
            return code, said.getvalue(), output.read_text()

    def test_the_words_of_the_gate_on_one_line(self):
        code, said, output = self._main({"human_review": {"kind": "small_change", "why": "100%\r\n::error::x"}})
        self.assertEqual((code, output), (0, "review-required=true\n"))
        self.assertEqual(said, "::warning title=AdversaryGate::human review required before merging: "
                               "100%25%0D%0A::error::x\n")

    def test_an_answer_with_no_words(self):
        _, said, _ = self._main({"human_review": {"kind": "small_change"}})
        self.assertTrue(said.endswith("merging: the change is too small to measure the tests\n"))

    def test_anything_else_keeps_its_exit_code_and_says_nothing(self):
        small, short = {"human_review": {"kind": "small_change", "why": "x"}}, action_review.EXIT_INCONCLUSIVE
        for answer, exit_code, mode in ((small, short, "fail"), (small, 1, "review"), ({}, short, "review")):
            with self.subTest(exit_code=exit_code, mode=mode):
                self.assertEqual(self._main(answer, exit_code, mode)[:2], (exit_code, ""))


class TestTheRest(unittest.TestCase):
    def test_skipped_and_xfailed_are_counted(self):
        self.assertEqual(skipped("1 passed, 2 skipped, 3 xfailed in 0.1s\n"), 5)
        self.assertEqual(skipped("1 passed in 0.1s\n"), 0)

    def test_with_no_bubblewrap_the_sandbox_is_refused(self):
        with mock.patch.object(runner, "bwrap_available", return_value=False), self.assertRaises(ValueError) as said:
            runner.bwrap_prefix(Path("."))
        self.assertIn("is not on PATH", str(said.exception))


if __name__ == "__main__":
    unittest.main()
