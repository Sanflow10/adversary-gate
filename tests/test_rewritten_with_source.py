"""A patch that changes source and rewrites a baseline test (4.0.0)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE  # noqa: E402
from test_suite_skip_sites import IDENT_TEST, KEEP, OFF, SUITE, _gate  # noqa: E402

# The baseline's copy still passes on the patch's code; the patch's copy
# checks less. The mutants break calc.py, never this file.
WEAKER = {"tests/test_ident.py": IDENT_TEST.replace("calc.ident(5) == 5", "calc.ident(5) is not None")}
REVIEW = ("every claim held, but the patch rewrote or deleted tests the baseline shipped "
          "(tests/test_ident.py): the baseline's copies held on the patch's code, but what "
          "the patch's copies check was not measured; a person reviews the test change (a new "
          "test that leaves the others as they were needs no such review)")


class TestARewrittenTestBesideASourceChange(unittest.TestCase):
    def _goes_to_a_person(self, *extra):
        code, payload = _gate(KEEP, rewrite=WEAKER, extra=extra)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["reason"], REVIEW)
        self.assertEqual(payload["mutation"]["rewritten_tests_unmeasured"], ["tests/test_ident.py"])
        self.assertIn({"action": "human_review_test_edit", "file": "tests/test_ident.py",
                       "why": "the patch changed tests the baseline shipped; a person checks "
                              "that they still test what they did"}, payload["next_steps"])
        self.assertEqual(payload["next_steps"][-1], {"action": "see_reason", "flags": [], "why": REVIEW})
        return payload

    def test_with_the_full_suite(self):
        self.assertTrue(self._goes_to_a_person()["full_suite_ran"])

    def test_with_the_full_suite_off(self):
        self.assertFalse(self._goes_to_a_person(*OFF)["full_suite_ran"])

    def test_the_same_source_change_alone_merges(self):
        code, payload = _gate(KEEP)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertNotIn("rewritten_tests_unmeasured", payload["mutation"])

    def test_more_than_three_files_are_counted(self):
        names = [f"tests/test_ident{i}.py" for i in range(4)]
        suite = {**SUITE, **{rel: IDENT_TEST for rel in names}}
        rewrite = {rel: WEAKER["tests/test_ident.py"] for rel in names}
        code, payload = _gate(KEEP, suite=suite, rewrite=rewrite, extra=OFF)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("shipped (tests/test_ident0.py, tests/test_ident1.py, "
                      "tests/test_ident2.py (+1 more)): ", payload["reason"])


if __name__ == "__main__":
    unittest.main()
