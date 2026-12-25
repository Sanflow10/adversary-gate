"""The answer says why suite strength is under the floor (4.1.0)."""

from __future__ import annotations

import contextlib
import difflib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_rigor_and_labels as rigor  # noqa: E402
from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE  # noqa: E402


class TestTheStrengthShortfallSaysWhich(unittest.TestCase):
    """A test that missed a mutant, or too few mutants to decide (4.1.0).

    Both leave the lower bound under the floor, and they ask for different
    things: a survivor is a test to write; a clean full kill of a small change
    is for a person to sign. ``suite_strength_shortfall`` says which, with the
    counts, so nobody has to read it out of the reason.
    """

    def _patch(self, root: Path, text: str, base: str = rigor.CALC) -> None:
        (root / "baseline" / "calc.py").write_text(base)
        (root / "patch" / "calc.py").write_text(text)
        (root / "change.diff").write_text("".join(difflib.unified_diff(
            base.splitlines(True), text.splitlines(True), "a/calc.py", "b/calc.py", n=0)))
        executed = sorted({n for n in range(1, text.count("\n") + 2) if text.split("\n")[n - 1].strip()})
        (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": executed}}}))

    def test_four_of_four_goes_to_a_person(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 4)
            code, payload = rigor._cli(root)
            self.assertEqual(code, EXIT_INCONCLUSIVE)
            self.assertEqual(payload["human_review"]["kind"], "small_change")
            shortfall = payload["suite_strength_shortfall"]
            self.assertEqual((shortfall["kind"], shortfall["mutants_counted"], shortfall["mutants_survived"],
                              shortfall["kills_needed"], shortfall["floor"]),
                             ("small_sample", 4, 0, 5, 0.75), shortfall)
            self.assertLess(shortfall["lower_bound"], 0.75)

    def test_five_of_five_can_merge(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 5)
            code, payload = rigor._cli(root)
            self.assertEqual(code, EXIT_MERGE, payload["reason"])
            self.assertIsNone(payload["suite_strength_shortfall"])

    def test_four_of_five_is_a_mutant_to_kill(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 5)
            for side in ("baseline", "patch"):
                (root / side / "test_calc.py").write_text(rigor.TESTS.replace("    assert mod(7, 3) == 1\n", ""))
            code, payload = rigor._cli(root)
            self.assertEqual(code, EXIT_INCONCLUSIVE)
            self.assertIsNone(payload["human_review"])
            self.assertIn("kill_mutant", [s["action"] for s in payload["next_steps"]])
            shortfall = payload["suite_strength_shortfall"]
            self.assertEqual((shortfall["kind"], shortfall["mutants_survived"]), ("survivors", 1), shortfall)

        with self.subTest("three of four: a survivor, not a small sample"), \
                tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 4)
            for side in ("baseline", "patch"):
                (root / side / "test_calc.py").write_text(rigor.TESTS.replace("    assert div(8, 2) == 4\n", ""))
            _, payload = rigor._cli(root)
            shortfall = payload["suite_strength_shortfall"]
            self.assertEqual((shortfall["kind"], shortfall["mutants_survived"], shortfall["kills_needed"]),
                             ("survivors", 1, None), shortfall)
            self.assertIsNone(payload["human_review"])

    def test_a_change_no_mutant_reaches_is_no_evidence(self):
        # A call on its own line: nothing to break, nothing measured.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 0)
            self._patch(root, rigor.CALC + "print('loaded')\n")
            code, payload = rigor._cli(root)
            self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
            self.assertIsNone(payload["human_review"])

    def _review_step(self, payload, code):
        """What the Action's step does with this answer under small-change: review."""
        from adversary_gate.integrations import action_review

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            with mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), \
                    contextlib.redirect_stdout(io.StringIO()):
                step = action_review.main(["--exit-code", str(code), "--mode", "review",
                                           "--output", str(output)])
            return step, output.read_text()

    def test_a_def_line_no_mutant_broke_is_not_a_small_sample(self):
        # Every mutant died, but a changed ``def`` line had none: swapped
        # parameters, or a default gone. Not measured, so no human_review, and
        # the Action's small-change: review keeps the step failing.
        add = ("def add(a, b):", "def add(b, a):", rigor.CALC)
        default = ("def add(a, b):", "def add(a, b):", rigor.CALC.replace("def add(a, b):", "def add(a, b=0):"))
        for name, (old, new, base) in (("parameters swapped", add), ("default removed", default)):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                rigor._tree(root, 4)
                self._patch(root, (root / "patch" / "calc.py").read_text().replace(old, new), base)
                code, payload = rigor._cli(root)
                self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
                self.assertIsNone(payload["human_review"])
                shortfall = payload["suite_strength_shortfall"]
                self.assertEqual((shortfall["kind"], shortfall["kills_needed"]), ("unmeasured", None), shortfall)
                self.assertIn("calc.py:1", shortfall["unbroken_lines"])
                self.assertEqual(self._review_step(payload, code), (EXIT_INCONCLUSIVE, "review-required=false\n"))

    def test_the_action_reads_human_review_never_the_shortfall(self):
        """Only human_review.kind == "small_change", with exit 2, passes the step."""
        unmeasured = {"decision": "inconclusive", "human_review": None,
                      "suite_strength_shortfall": {"kind": "unmeasured"}}
        # Everything measured and too few mutants, but another gap (coverage,
        # a red suite, an unjudged test) kept human_review unset.
        small_with_a_gap = {"decision": "inconclusive", "human_review": None,
                            "suite_strength_shortfall": {"kind": "small_sample"}}
        small = {"decision": "inconclusive", "human_review": {"kind": "small_change"},
                 "suite_strength_shortfall": {"kind": "small_sample"}}
        self.assertEqual(self._review_step(unmeasured, 2), (2, "review-required=false\n"))
        self.assertEqual(self._review_step(small_with_a_gap, 2), (2, "review-required=false\n"))
        self.assertEqual(self._review_step(small, 2), (0, "review-required=true\n"))

    def test_a_survivor_explains_the_bound_before_an_unbroken_line(self):
        # A survivor and a def line no mutant broke: the survivor is why the
        # bound is under the floor; the line is still listed.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 5)
            for side in ("baseline", "patch"):
                (root / side / "test_calc.py").write_text(rigor.TESTS.replace("    assert mod(7, 3) == 1\n", ""))
            self._patch(root, (root / "patch" / "calc.py").read_text().replace("def add(a, b):", "def add(b, a):"))
            _, payload = rigor._cli(root)
            shortfall = payload["suite_strength_shortfall"]
            self.assertEqual(shortfall["kind"], "survivors", shortfall)
            self.assertIn("calc.py:1", shortfall["unbroken_lines"])
            self.assertIsNone(payload["human_review"])

    def test_the_action_passes_only_the_small_sample(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rigor._tree(root, 4)
            code, payload = rigor._cli(root)
            self.assertEqual(self._review_step(payload, code), (0, "review-required=true\n"))


if __name__ == "__main__":
    unittest.main()
