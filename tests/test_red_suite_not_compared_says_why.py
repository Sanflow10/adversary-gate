"""A suite red on both sides that could not be compared says why (4.1.0).

The reason told the user to point --full-suite-path at tests that pass on the
baseline. When the comparison test by test did not happen, that is not what
was short: pytest before 6.2 prints no count line under --collect-only, so its
list of tests cannot be checked and nothing is compared; a run that stopped
before the end cannot be read test by test either.
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, _diff_rows  # noqa: E402
from adversary_gate.verifiers.suite_ids import collected_ids  # noqa: E402
from test_suite_red_on_both_sides import FIXED, _gate  # noqa: E402
from test_suite_that_stops_itself import STOPS, TWICE, _suite  # noqa: E402


class TestWhyItWasNotCompared(unittest.TestCase):
    def test_a_list_of_tests_pytest_gave_without_its_count(self):
        # pytest 6.1's ``--collect-only -q`` ends in "no tests ran in 0.01s".
        with mock.patch("adversary_gate.cli.collected_ids", return_value=None):
            code, payload = _gate(FIXED, "--mutation-max", "0")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("could not be compared test by test", payload["reason"])
        self.assertIn("pytest before 6.2", payload["reason"])
        self.assertNotIn("--full-suite-path", payload["reason"])

    def test_the_list_unread_on_one_side_only(self):
        # The patch's suite holds tests/test_new.py; the baseline's does not.
        real = collected_ids
        for side, unread in (("patch", lambda out: "test_new.py" in out),
                             ("baseline", lambda out: "test_new.py" not in out)):
            with self.subTest(side=side):
                with mock.patch("adversary_gate.cli.collected_ids",
                                side_effect=lambda out, unread=unread: None if unread(out) else real(out)):
                    code, payload = _gate(FIXED, "--mutation-max", "0")
                self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
                self.assertIn("pytest before 6.2", payload["reason"])

    def test_with_every_list_read_the_suite_is_compared(self):
        code, payload = _gate(FIXED, "--mutation-max", "0")
        self.assertIn("full_suite_compared", payload["execution"], payload["reason"])
        self.assertNotIn("full_suite_not_compared", payload["execution"])

    def test_with_no_diff_no_row_is_named(self):
        self.assertEqual(_diff_rows(argparse.Namespace(diff=None)), {})

    def test_a_run_that_stopped_before_the_end(self):
        code, payload = _suite(TWICE, STOPS.format(code=1))
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("it stopped before the end", payload["reason"])
        self.assertNotIn("pytest before 6.2", payload["reason"])


if __name__ == "__main__":
    unittest.main()
