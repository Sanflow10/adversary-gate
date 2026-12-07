"""A test module the product imports, edited by the patch (4.0.1).

``import pkg.tests`` in the product, a test package imported whole, makes
every module under it product code, judged as source. An edit to such a
module goes to a person, like an edit to any baseline test; without the import
the baseline's test judges the patch as before. Since 4.1.0 ``import pkg``
alone does not do this (TestTheProductImportsItsOwnPackage).
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from test_suite_skip_sites import _unified  # noqa: E402

CALC = "def price(n):\n    return n\n\n\ndef tax(n):\n    return n * 2\n"
FIXED = ("def price(n, count=1):\n    value = n * count\n    if count >= 10:\n"
         "        value = value - value // 10\n    return value\n\n\ndef tax(n):\n    return n * 2\n")
BROKEN = FIXED.replace("n * 2", "n * 3")
OLD = ("from pkg.calc import price, tax\n\n\ndef test_price():\n    assert price(3) == 3\n\n\n"
       "def test_tax():\n    assert tax(3) == 6\n")
BENT = OLD.replace("tax(3) == 6", "tax(3) == 9")
# Calls the old test, so every mutant of the rewritten line dies.
NEW = ("from pkg.calc import price\nfrom pkg.tests.test_calc import test_tax\n\n\n"
       "def test_bulk():\n    assert price(10, 10) == 90\n    assert price(10, 9) == 90\n"
       "    assert price(5) == 5\n\n\ndef test_tax_again():\n    test_tax()\n")
CLAIMS = ["pkg/tests/test_new.py::test_bulk", "pkg/tests/test_new.py::test_tax_again"]
IMPORTS = "import pkg.tests\n\n\ndef main():\n    return pkg.tests\n"
OWN = "import pkg\n\n\ndef main():\n    return pkg\n"
PLAIN = "def main():\n    return 0\n"


def _gate(cli: str, calc: str, test_calc: str):
    files = {"pkg/__init__.py": "", "pkg/cli.py": cli, "pkg/tests/__init__.py": ""}
    sides = {
        "baseline": {**files, "pkg/calc.py": CALC, "pkg/tests/test_calc.py": OLD},
        "patch": {**files, "pkg/calc.py": calc, "pkg/tests/test_calc.py": test_calc,
                  "pkg/tests/test_new.py": NEW},
    }
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in sides.items():
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        diff = "".join(_unified(rel, sides["baseline"].get(rel, ""), text)
                       for rel, text in sides["patch"].items() if sides["baseline"].get(rel) != text)
        (root / "change.diff").write_text(diff)
        # Every line run: what is left to tell the patches apart is the oracle.
        executed = {rel: list(range(1, text.count("\n") + 1))
                    for rel, text in sides["patch"].items() if text}
        (root / "cov.json").write_text(json.dumps(
            {"files": {rel: {"executed_lines": lines} for rel, lines in executed.items()}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json")]
        for claim in CLAIMS:
            argv += ["--claim", claim]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


class TestAnEditedTestTheProductImports(unittest.TestCase):
    def test_a_rewritten_assertion_goes_to_a_person(self):
        code, payload = _gate(IMPORTS, BROKEN, BENT)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("pkg/tests/test_calc.py", payload["mutation"]["rewritten_tests_unmeasured"])
        self.assertIn("a person reviews the test change", payload["reason"])
        self.assertIn("human_review_test_edit", [step["action"] for step in payload["next_steps"]])

    def test_without_the_import_the_baseline_test_blocks_it(self):
        code, payload = _gate(PLAIN, BROKEN, BENT)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])

    def test_a_new_test_file_beside_the_import_still_merges(self):
        code, payload = _gate(IMPORTS, FIXED, OLD)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertNotIn("rewritten_tests_unmeasured", payload["mutation"])
        # The new test fails on the baseline's code: run there from the
        # patch's file, it proves the fix (4.0.0 found no such test: exit 4).
        bulk = next(c for c in payload["claims"] if c["test_id"] == "test_bulk")
        self.assertEqual(bulk["classification"], "fixed", bulk["reason"])



class TestTheProductImportsItsOwnPackage(unittest.TestCase):
    """``import pkg`` loads pkg's own modules, not its tests (4.1.0)."""

    def test_the_baseline_test_judges_a_rewritten_assertion(self):
        code, payload = _gate(OWN, BROKEN, BENT)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])


if __name__ == "__main__":
    unittest.main()
