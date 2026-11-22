"""A baseline test the suite no longer collects is not a pass (3.1.0).

The full suite judged the patch by its exit code and its count of skips. A
test the baseline defines under ``if hasattr(calc, "scale"):`` is not
collected once the patch removes ``scale``: neither run nor skipped, and the
suite exited 0 with nothing skipped. The gate now lists the ids the suite
collects on each side.
"""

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

import adversary_gate.cli as cli  # noqa: E402
from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from adversary_gate.verifiers.suite_ids import collected_ids  # noqa: E402

BASE = ("def ident(x):\n    return x\n\n\ndef price(qty, unit):\n    return qty * unit\n\n\n"
        "def scale(x, k):\n    return x * k\n")
FIXED = ("def ident(x):\n    return x\n\n\ndef price(qty, unit):\n    total = qty * unit\n"
         "    if qty >= 10:\n        total = total - 5\n    if qty >= 100:\n"
         "        total = total - 50\n    return total + 2\n")
PRICE_TESTS = ("import calc\n\n\ndef test_small():\n    assert calc.price(1, 3) == 5\n"
               "    assert calc.price(9, 3) == 29\n\n\ndef test_ten():\n"
               "    assert calc.price(10, 3) == 27\n    assert calc.price(99, 3) == 294\n\n\n"
               "def test_hundred():\n    assert calc.price(100, 3) == 247\n")
CONDITIONAL = ('import calc\n\nif hasattr(calc, "scale"):\n    def test_scale():\n'
               "        assert calc.scale(2, 3) == 6\n")
CLAIMS = ["tests/test_price.py::test_small", "tests/test_price.py::test_ten",
          "tests/test_price.py::test_hundred"]


def _gate(patch_code: str, scale_test: str = CONDITIONAL, tests_untouched: bool = False):
    """``tests_untouched``: the claims' file is already in the baseline, failing
    there, and the patch changes no test file, so no oracle tree is built."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, code in (("baseline", BASE), ("patch", patch_code)):
            (root / side / "tests").mkdir(parents=True)
            (root / side / "calc.py").write_text(code)
            (root / side / "tests" / "__init__.py").write_text("")
            (root / side / "tests" / "test_ident.py").write_text(
                "import calc\n\n\ndef test_ident():\n    assert calc.ident(4) == 4\n")
            (root / side / "tests" / "test_scale.py").write_text(scale_test)
        for side in ("baseline", "patch") if tests_untouched else ("patch",):
            (root / side / "tests" / "test_price.py").write_text(PRICE_TESTS)
        diff = "".join(difflib.unified_diff(
            BASE.splitlines(True), patch_code.splitlines(True), "a/calc.py", "b/calc.py", n=0))
        if not tests_untouched:
            diff += "".join(difflib.unified_diff(
                [], PRICE_TESTS.splitlines(True), "/dev/null", "b/tests/test_price.py", n=0))
        (root / "change.diff").write_text(diff)
        lines = list(range(1, patch_code.count("\n") + 1))
        (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": lines}}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json")]
        for claim in CLAIMS:
            argv += ["--claim", claim]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


class TestATestTheSuiteNoLongerCollects(unittest.TestCase):
    def test_a_conditional_test_the_patch_removed(self):
        code, payload = _gate(FIXED)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("tests/test_scale.py::test_scale", payload["reason"])
        self.assertEqual(payload["execution"]["full_suite_collected"]["not_collected_on_patch"],
                         ["tests/test_scale.py::test_scale"])
        self.assertEqual(payload["next_steps"][-1]["action"], "see_reason")
        self.assertEqual(payload["next_steps"][-1]["flags"], [])

    def test_a_broken_fix_that_also_removed_it_still_blocks(self):
        code, payload = _gate(FIXED.replace("total + 2", "total + 1"))
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])

    def test_the_same_fix_that_keeps_the_test_merges(self):
        code, payload = _gate(FIXED + "\n\ndef scale(x, k):\n    return x * k\n")
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        collected = payload["execution"]["full_suite_collected"]
        self.assertEqual((collected["baseline"], collected["patch"]), (2, 2))

    def test_a_patch_that_changes_no_test_file(self):
        # No oracle tree: the ids come from the patch's own tree.
        code, payload = _gate(FIXED, tests_untouched=True)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("tests/test_scale.py::test_scale", payload["reason"])
        code, payload = _gate(FIXED + "\n\ndef scale(x, k):\n    return x * k\n", tests_untouched=True)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        collected = payload["execution"]["full_suite_collected"]
        self.assertEqual((collected["baseline"], collected["patch"]), (5, 5))

    def test_a_list_that_cannot_be_read_on_the_patch_is_not_a_pass(self):
        real = cli.collected_ids
        calls = []

        def first_unreadable(stdout):
            calls.append(stdout)
            return None if len(calls) == 1 else real(stdout)

        with mock.patch.object(cli, "collected_ids", side_effect=first_unreadable):
            code, payload = _gate(FIXED + "\n\ndef scale(x, k):\n    return x * k\n")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("could be listed on the baseline but not on the patch", payload["reason"])

    def test_a_baseline_list_that_cannot_be_read_leaves_the_suite_as_it_was(self):
        with mock.patch.object(cli, "collected_ids", return_value=None):
            code, payload = _gate(FIXED + "\n\ndef scale(x, k):\n    return x * k\n")
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertNotIn("full_suite_collected", payload["execution"])


IDS = "tests/test_a.py::test_ok\ntests/test_a.py::test_p[a b]\n"


class TestTheCollectedIds(unittest.TestCase):
    def test_a_plain_list(self):
        self.assertEqual(collected_ids(IDS + "\n2 tests collected in 0.01s\n"),
                         frozenset({"tests/test_a.py::test_ok", "tests/test_a.py::test_p[a b]"}))

    def test_noise_around_the_list_is_not_an_id(self):
        out = ("(a plugin speaking)\n" + IDS + "\n== warnings summary ==\ntests/test_a.py:2\n"
               "  tests/test_a.py::helper: DeprecationWarning\n2 tests collected in 0.01s\n")
        self.assertEqual(len(collected_ids(out)), 2)

    def test_a_coloured_count_line(self):
        self.assertEqual(len(collected_ids(IDS + "\n\x1b[32m2 tests collected\x1b[0m in 0.01s\n")), 2)

    def test_deselected_tests_are_not_listed(self):
        self.assertEqual(len(collected_ids(IDS + "\n2/5 tests collected (3 deselected) in 0.01s\n")), 2)
        self.assertEqual(collected_ids("\nno tests collected (5 deselected) in 0.01s\n"), frozenset())

    def test_one_test(self):
        self.assertEqual(len(collected_ids("tests/t.py::t\n\n1 test collected in 0.01s\n")), 1)

    def test_a_count_that_disagrees(self):
        self.assertIsNone(collected_ids(IDS + "\n3 tests collected in 0.01s\n"))

    def test_a_repeated_id(self):
        self.assertIsNone(collected_ids(IDS + "tests/test_a.py::test_ok\n\n3 tests collected in 0.01s\n"))

    def test_a_collection_error(self):
        self.assertIsNone(collected_ids(IDS + "\n2 tests collected, 1 error in 0.16s\n"))

    def test_no_count_line_or_two(self):
        self.assertIsNone(collected_ids(IDS))
        self.assertIsNone(collected_ids(IDS + "2 tests collected in 0.01s\n2 tests collected in 0.01s\n"))


if __name__ == "__main__":
    unittest.main()
