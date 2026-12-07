"""A case the patch added to a parametrize list the baseline had (4.1.0).

The baseline's copy of the test is the oracle, and it has no case with that
id: pytest exits 4 on both sides. The answer stays INCONCLUSIVE, and now says
why and what proves the fix instead (requests-5414, SWE-bench).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_INCONCLUSIVE  # noqa: E402
from test_suite_red_on_both_sides import FIXED, _gate  # noqa: E402

CASES = ('import pytest\n\nfrom pkg.calc import price\n\n\n'
         '@pytest.mark.parametrize("n, want", [{cases}], ids=[{ids}])\n'
         'def test_price(n, want):\n    assert price(n) == want\n\n\ndef check_price():\n    assert price(1) == 1\n')
OLD = CASES.format(cases="(3, 3)", ids='"three"')
ADDED = CASES.format(cases="(3, 3), (-1, -1)", ids='"three", "negative"')


class TestACaseAddedToAnOldParametrizeList(unittest.TestCase):
    def _run(self, claim, calc=FIXED):
        import test_suite_red_on_both_sides as harness

        old_claims, harness.CLAIMS = harness.CLAIMS, [claim]
        try:
            return _gate(calc, extra_base={"tests/test_calc.py": OLD, "tests/test_legacy.py": ""},
                         extra_patch={"tests/test_calc.py": ADDED})
        finally:
            harness.CLAIMS = old_claims

    def test_the_answer_says_what_proves_the_fix(self):
        code, payload = self._run("tests/test_calc.py::test_price[negative]")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["claims"][0]["outcome"], "unverified")
        self.assertIn("parametrize list", payload["reason"])
        self.assertIn("new test function", payload["reason"])
        self.assertIn("parametrize list", " ".join(s.get("why", "") for s in payload["next_steps"]))

    def test_a_case_the_baseline_has_is_judged_as_before(self):
        _, payload = self._run("tests/test_calc.py::test_price[three]")
        self.assertNotEqual(payload["claims"][0]["outcome"], "unverified", payload["reason"])
        self.assertNotIn("parametrize list", payload["reason"])

    def test_a_node_pytest_does_not_collect_is_not_called_a_parametrize_case(self):
        # The function is in the file and pytest does not collect it: exit 4,
        # with no case id to speak of.
        code, payload = self._run("tests/test_calc.py::check_price")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertNotIn("parametrize list", payload["claims"][0]["reason"])

    def test_a_case_that_did_not_run_for_another_reason_is_not_called_one(self):
        # The patch's code cannot be imported: unverified, but the baseline
        # ran the case, so it is no case the baseline lacks.
        code, payload = self._run("tests/test_calc.py::test_price[three]",
                                  calc=FIXED + "\nimport no_such_module_anywhere\n")
        claim = payload["claims"][0]
        self.assertEqual(claim["outcome"], "unverified", claim["reason"])
        self.assertIn("patch did not execute", claim["reason"])
        self.assertNotIn("parametrize list", claim["reason"])


if __name__ == "__main__":
    unittest.main()
