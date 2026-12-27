"""A MERGE given under weaker rules says so, with each value and its default (4.2.0)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402

from adversary_gate import cli  # noqa: E402
from adversary_gate.cli import _weakened, build_parser  # noqa: E402

BASE = {"calc.py": "def f(a, b, c):\n    return a - b\n",
        "test_calc.py": "from calc import f\n\n\ndef test_old():\n    assert f(0, 0, 0) == 0\n"}
PATCH = {"calc.py": "def f(a, b, c):\n    x = a + b\n    x = x * c\n    x = x - a\n    x = x * b\n    x = x + c\n"
                    "    x = x - b\n    return x\n",
         "test_new.py": "from calc import f\n\n\ndef test_new():\n    assert f(2, 3, 5) == 71\n    assert f(7, 11, 13) == 2499\n"}


class TestWeakerRulesAreSaid(unittest.TestCase):
    def _listed(self, *argv):
        return _weakened(build_parser().parse_args(["--baseline", "b", "--patch", "p", *argv]))

    def test_the_default_and_anything_stricter_are_not_listed(self):
        self.assertEqual(self._listed(), [])
        self.assertEqual(self._listed("--coverage-floor", "0.9", "--suite-strength-floor", "0.8",
                                      "--strength-confidence", "0.9", "--timeout", "600"), [])
        self.assertEqual(self._listed("--full-suite-path", "", "--full-suite-command", "make test"), [])

    def test_each_weaker_one_is_listed_with_its_default(self):
        for argv, said in (
            (["--coverage-floor", "0.5"], "--coverage-floor 0.5 (default 0.8)"),
            (["--suite-strength-floor", "0"], "--suite-strength-floor 0.0 (default 0.75)"),
            (["--strength-confidence", "0.6"], "--strength-confidence 0.6 (default 0.8)"),
            (["--sandbox", "none"], "--sandbox none (default bwrap)"),
            (["--full-suite-path", ""], "the full suite is off"),
            (["--census-min-mutants", "1"], "--census-min-mutants 1 (default off)"),
            (["--mutation-workers", "4"], "--mutation-workers 4 (default 1)"),
        ):
            with self.subTest(said):
                self.assertEqual(self._listed(*argv), [said])

    def test_the_answer_carries_them(self):
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), BASE, PATCH, ["test_new.py::test_new"], "--coverage-floor", "0.5")
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertIn("--coverage-floor 0.5 (default 0.8)", payload["weakened_rules"])
        self.assertTrue(payload["reason"].endswith(
            "; under weaker rules than the default: " + ", ".join(payload["weakened_rules"])), payload["reason"])

    def test_the_default_rules_are_not_mentioned(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(cli, "_weakened", return_value=[]):
            _, payload = _cli_tree(Path(directory), BASE, PATCH, ["test_new.py::test_new"])
        self.assertEqual((payload["decision"], payload["weakened_rules"]), ("merge", []), payload["reason"])
        self.assertNotIn("under weaker rules", payload["reason"])

    def test_only_a_merge_is_qualified(self):
        weak = {**PATCH, "test_new.py": PATCH["test_new.py"].split("    assert")[0] + "    assert f(2, 3, 5)\n"}
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), BASE, weak, ["test_new.py::test_new"], "--coverage-floor", "0.5")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertTrue(payload["weakened_rules"])
        self.assertNotIn("under weaker rules", payload["reason"])


if __name__ == "__main__":
    unittest.main()
