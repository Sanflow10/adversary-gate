"""A new test that already passed on the old code is named, with a question only its author can answer."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402
from test_the_whole_line_goes_back import MIXED  # noqa: E402
from test_undoing_the_change_is_noticed import MIX  # noqa: E402

BEFORE = "def day(text):\n    return int(text)\n"
AFTER = "def day(text):\n    if not text:\n        raise LookupError('no day')\n    return int(text)\n"
OLD = "import dates\n\n\ndef test_old():\n    assert dates.day('3') == 3\n"
# ``mix`` is new: a claim that imports it says nothing about the old code.
FIXES = (f"import pytest\nfrom dates import day\n\n\ndef test_mix():\n    from mix import mix\n{MIXED}\n\n"
         "def test_empty():\n    with pytest.raises(LookupError):\n        day('')\n    assert day('4') == 4\n")
KEEPS = "\n\ndef test_plain():\n    assert day('5') == 5\n"


class TestNewTestsTrueBefore(unittest.TestCase):
    def _run(self, tests, claims):
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), {"dates.py": BEFORE, "test_dates.py": OLD},
                                   {"dates.py": AFTER, "mix.py": MIX, "test_new.py": tests}, claims)
        return payload

    def test_it_is_named_beside_the_fix(self):
        payload = self._run(FIXES + KEEPS, ["test_new.py::test_mix", "test_new.py::test_empty", "test_new.py::test_plain"])
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertTrue(payload["fix_proven"])
        self.assertEqual(payload["new_tests_true_before"], ["test_new.py::test_plain"])
        self.assertIn("1 new test(s) pass on the old code too", payload["reason"])
        self.assertIn("test_new.py::test_plain", payload["reason"])
        # Neither all suspect nor all fine: what is expected, what is not, who knows.
        for said in ("Expected of one that guards", "copied from a bug", "The gate cannot tell which"):
            self.assertIn(said, payload["reason"])

    def test_nothing_is_said_when_each_new_test_tells_the_two_apart(self):
        payload = self._run(FIXES, ["test_new.py::test_mix", "test_new.py::test_empty"])
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertEqual(payload["new_tests_true_before"], [])
        self.assertNotIn("old code too", payload["reason"])

    def test_a_test_the_baseline_had_is_not_a_new_one(self):
        payload = self._run(FIXES, ["test_new.py::test_mix", "test_new.py::test_empty", "test_dates.py::test_old"])
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertEqual(payload["new_tests_true_before"], [])


if __name__ == "__main__":
    unittest.main()
