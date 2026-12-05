"""A rewritten test file's tests that are no longer collected (4.0.0).

With the full suite off, a patch that changes or deletes a baseline test file
has the baseline's version of it run on the patch's code. A test defined under
``if hasattr(calc, "scale"):`` is not collected once the patch drops
``scale``: the file's other test passes, nothing skips, and the run said
nothing for it. The ids collected on both sides are compared, as the full
suite does.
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
from adversary_gate.cli import EXIT_INCONCLUSIVE, main  # noqa: E402

BASE = ("def ident(x):\n    return x\n\n\ndef price(qty, unit):\n    return qty * unit\n\n\n"
        "def scale(x, k):\n    return x * k\n")
FIXED = ("def ident(x):\n    return x\n\n\ndef price(qty, unit):\n    total = qty * unit\n"
         "    if qty >= 10:\n        total = total - 5\n    if qty >= 100:\n"
         "        total = total - 50\n    return total + 2\n")
KEPT = FIXED + "\n\ndef scale(x, k):\n    return x * k\n"
PRICE_TESTS = ("import calc\n\n\ndef test_small():\n    assert calc.price(1, 3) == 5\n"
               "    assert calc.price(9, 3) == 29\n\n\ndef test_ten():\n"
               "    assert calc.price(10, 3) == 27\n    assert calc.price(99, 3) == 294\n\n\n"
               "def test_hundred():\n    assert calc.price(100, 3) == 247\n")
MISC = ('import calc\n\n\ndef test_ident():\n    assert calc.ident(5) == 5\n\n\n'
        'if hasattr(calc, "scale"):\n    def test_scale():\n        assert calc.scale(2, 3) == 6\n')
CLAIMS = ["tests/test_price.py::test_small", "tests/test_price.py::test_ten",
          "tests/test_price.py::test_hundred"]
GONE = "tests/test_misc.py::test_scale"
REVIEW = "rewrote or deleted tests the baseline shipped (tests/test_misc.py)"


def _unified(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True),
        f"a/{rel}" if old else "/dev/null", f"b/{rel}" if new else "/dev/null", n=0))


def _gate(patch_code: str, misc_on_patch: str = MISC.replace("ident(5) == 5", "ident(7) == 7")):
    """The patch rewrites ``tests/test_misc.py`` (``""``: deletes it), full suite off."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, code in (("baseline", BASE), ("patch", patch_code)):
            (root / side / "tests").mkdir(parents=True)
            (root / side / "calc.py").write_text(code)
            (root / side / "tests" / "__init__.py").write_text("")
            # Untouched: only the files the patch changed are listed, not the tree.
            (root / side / "tests" / "test_ident.py").write_text(
                "import calc\n\n\ndef test_ident_alone():\n    assert calc.ident(4) == 4\n")
        (root / "baseline" / "tests" / "test_misc.py").write_text(MISC)
        if misc_on_patch:
            (root / "patch" / "tests" / "test_misc.py").write_text(misc_on_patch)
        (root / "patch" / "tests" / "test_price.py").write_text(PRICE_TESTS)
        diff = (_unified("calc.py", BASE, patch_code)
                + _unified("tests/test_misc.py", MISC, misc_on_patch)
                + _unified("tests/test_price.py", "", PRICE_TESTS))
        (root / "change.diff").write_text(diff)
        lines = list(range(1, patch_code.count("\n") + 1))
        (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": lines}}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                "--full-suite-path", ""]
        for claim in CLAIMS:
            argv += ["--claim", claim]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


class TestARewrittenTestTheCodeNoLongerCollects(unittest.TestCase):
    def test_a_conditional_test_the_patch_removed(self):
        code, payload = _gate(FIXED)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn(GONE, payload["reason"])
        ran = payload["execution"]["rewritten_tests_run"]
        self.assertEqual(ran["not_collected_on_patch"], [GONE])
        self.assertEqual((ran["collected_on_baseline"], ran["collected_on_patch"]), (2, 1))
        self.assertEqual(payload["next_steps"][-1]["flags"], ["--full-suite-path"])

    def test_the_same_fix_that_keeps_it_goes_to_a_person(self):
        # Nothing is missing, so the answer is the one any rewritten test gets.
        code, payload = _gate(KEPT)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn(REVIEW, payload["reason"])
        ran = payload["execution"]["rewritten_tests_run"]
        self.assertEqual((ran["not_collected_on_patch"], ran["collected_on_patch"]), ([], 2))

    def test_a_deleted_file_is_read_the_same_way(self):
        code, payload = _gate(FIXED, misc_on_patch="")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn(GONE, payload["reason"])
        code, payload = _gate(KEPT, misc_on_patch="")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn(REVIEW, payload["reason"])

    def test_a_list_that_cannot_be_read_on_the_patch_is_not_a_pass(self):
        real = cli.collected_ids
        calls = []

        def first_unreadable(stdout):
            calls.append(stdout)
            return None if len(calls) == 1 else real(stdout)

        with mock.patch.object(cli, "collected_ids", side_effect=first_unreadable):
            code, payload = _gate(KEPT)
        self.assertEqual(len(calls), 2)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("could be listed on the baseline but not on the patch", payload["reason"])
        self.assertIsNone(payload["execution"]["rewritten_tests_run"]["collected_on_patch"])

    def test_a_baseline_list_that_cannot_be_read_leaves_the_run_as_it_was(self):
        with mock.patch.object(cli, "collected_ids", return_value=None):
            code, payload = _gate(FIXED)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn(REVIEW, payload["reason"])
        self.assertNotIn("not_collected_on_patch", payload["execution"]["rewritten_tests_run"])


if __name__ == "__main__":
    unittest.main()
