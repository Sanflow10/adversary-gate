"""A configuration or data file changed with no test shown to read it (4.1.0).

It is not executed as Python, so it never has a covered line: one wrong value
in it, beside well-tested code, was diluted by the coverage floor (1 line in
7) and merged. Now the answer goes to a person. A document is not counted, as
before.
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

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from test_suite_skip_sites import _unified  # noqa: E402

CALC = "def price(n):\n    return n\n\n\ndef tax(n):\n    return n * 2\n"
# Enough changed lines that every mutant killed clears the strength floor.
FIXED = ("def price(n, count=1):\n    if count < 1:\n        raise ValueError(count)\n"
         "    value = n * count\n    if count >= 10:\n        value = value - value // 10\n"
         "    return value\n\n\ndef tax(n):\n    return n * 2\n")
OLD = ("from pkg.calc import price, tax\n\n\ndef test_price():\n    assert price(3) == 3\n\n\n"
       "def test_tax():\n    assert tax(3) == 6\n")
NEW = ("import pytest\n\nfrom pkg.calc import price\n\n\ndef test_bulk():\n"
       "    assert price(10, 10) == 90\n    assert price(10, 9) == 90\n    assert price(5) == 5\n"
       "    with pytest.raises(ValueError):\n        price(5, 0)\n")


def _gate(extra_base: dict, extra_patch: dict, *flags: str, unrun=(), claims=("tests/test_new.py::test_bulk",)):
    base = {"pkg/__init__.py": "", "pkg/calc.py": CALC, "tests/__init__.py": "",
            "tests/test_calc.py": OLD, **extra_base}
    patch = {**base, "pkg/calc.py": FIXED, "tests/test_new.py": NEW, **extra_patch}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", patch)):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        (root / "change.diff").write_text("".join(
            _unified(rel, base.get(rel, ""), text) for rel, text in patch.items() if base.get(rel) != text))
        # As coverage.py reports it: Python files only.
        executed = {rel: [n for n in range(1, text.count("\n") + 1) if (rel, n) not in unrun]
                    for rel, text in patch.items() if text and rel.endswith(".py")}
        (root / "cov.json").write_text(json.dumps(
            {"files": {rel: {"executed_lines": lines} for rel, lines in executed.items()}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                         "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                         *[arg for claim in claims for arg in ("--claim", claim)],
                         "--full-suite-path", "tests", "--sandbox", "auto", *flags])
    return code, json.loads(out.getvalue())


CONFIG = '{\n  "shipping": 5,\n  "currency": "BRL",\n  "rounding": 2,\n  "tax": 0\n}\n'


class TestAnUnmeasuredConfigurationChange(unittest.TestCase):
    def test_it_goes_to_a_person(self):
        # At the root it is not read as a non-Python source file (one inside
        # the package already was), so only the floor stood in the way.
        code, payload = _gate({"config.json": CONFIG},
                              {"config.json": CONFIG.replace('"shipping": 5', '"shipping": 50')})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["execution"]["unmeasured_changed_files"], ["config.json"])
        self.assertIn("config.json", payload["reason"])
        self.assertIsNone(payload["human_review"])
        self.assertIn(("see_reason", []), [(s["action"], s.get("flags")) for s in payload["next_steps"]])
        self.assertGreaterEqual(payload["diff_coverage_ratio"], 0.80)  # the floor alone let it through

    def test_a_file_that_acts_outside_the_tests_is_named_first(self):
        # Beside a hook the answer names the hook and says what it does. The
        # two files are two lines in nine: the floor would answer first.
        hook = ".pre-commit-config.yaml"
        code, payload = _gate({"config.json": CONFIG},
                              {"config.json": CONFIG.replace('"shipping": 5', '"shipping": 50'),
                               hook: "repos: []\n"}, "--coverage-floor", "0")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn(f"files that act outside the tests ({hook})", payload["reason"])
        self.assertNotIn("unmeasured_changed_files", payload["execution"])
        self.assertIn(("see_reason", []), [(s["action"], s.get("flags")) for s in payload["next_steps"]])

    def test_a_document_is_not_counted(self):
        code, payload = _gate({"README.md": "# pkg\n"}, {"README.md": "# pkg\n\nPrices in bulk.\n"})
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertNotIn("unmeasured_changed_files", payload["execution"])

    def test_an_unrun_python_line_is_left_to_the_floor(self):
        # An import no test ran: one line in eight, no mutant on it. The floor
        # and the mutants judge Python; this rule is for what they cannot.
        code, payload = _gate({}, {"pkg/calc.py": "import os\n" + FIXED}, unrun={("pkg/calc.py", 1)})
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertLess(payload["diff_coverage_ratio"], 1.0)

    def test_the_code_alone_merges(self):
        code, payload = _gate({}, {})
        self.assertEqual(code, EXIT_MERGE, payload["reason"])


if __name__ == "__main__":
    unittest.main()
