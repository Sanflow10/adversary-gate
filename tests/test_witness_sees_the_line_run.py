"""The probe of a changed line runs when the line does (4.1.0).

Two ways a line that ran read as one that did not, so a correct fix lost its
coverage: the probe of an ``if`` sat inside its block, which runs only when
the condition holds; and the probes stood on the rows the gate's own line
diff wrote, while coverage counts the rows of the caller's diff -- a line
moved past another is written on one row in one and on the next in the other.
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

from adversary_gate.cli import main  # noqa: E402
from adversary_gate.verifiers import strength  # noqa: E402


def _gate(base: str, patch: str, test: str, diff: str):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, code in (("baseline", base), ("patch", patch)):
            (root / side).mkdir()
            (root / side / "calc.py").write_text(code)
            (root / side / "test_calc.py").write_text(test)
        (root / "change.diff").write_text(diff)
        (root / "cov.json").write_text(json.dumps(
            {"files": {"calc.py": {"executed_lines": list(range(1, patch.count("\n") + 1))}}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                  "--claim", "test_calc.py::test_it", "--diff", str(root / "change.diff"),
                  "--coverage-json", str(root / "cov.json"), "--full-suite-path", ""])
    return json.loads(out.getvalue())


def _one_row(row: int, old: str, new: str) -> str:
    return f"--- a/calc.py\n+++ b/calc.py\n@@ -{row} +{row} @@\n-{old}\n+{new}\n"


SAME = ("def same(a, b):\n    if a != b:\n        raise ValueError((a, b))\n    return a\n")
TOLERANT = SAME.replace("if a != b:", "if abs(a - b) > 1:")
# Never raises: the condition is evaluated and false every time.
SAME_TEST = ("from calc import same\n\n\ndef test_it():\n"
             "    assert same(3, 4) == 3\n    assert same(5, 5) == 5\n")

GRADE = ("def grade(x):\n    if x > 90:\n        return 'A'\n    elif x > 80:\n"
         "        return 'B'\n    return 'C'\n")
GRADE_PATCH = GRADE.replace("elif x > 80:", "elif x >= 80:")
# The elif is evaluated and false; no branch of the chain runs after it.
GRADE_TEST = "from calc import grade\n\n\ndef test_it():\n    assert grade(50) == 'C'\n"

APPLY = ("def apply(items, discount):\n    total = sum(items)\n    floor = 0\n"
         "    total = total - discount\n    total = max(total, floor)\n    return total\n")
MOVED = APPLY.replace("    total = total - discount\n    total = max(total, floor)\n",
                      "    total = max(total, floor)\n    total = total - discount\n")
# git's diff of the move: the subtraction is the line written, on row 5; the
# gate's own line diff writes the other line, on row 4.
GIT_MOVE = ("--- a/calc.py\n+++ b/calc.py\n@@ -1,6 +1,6 @@\n def apply(items, discount):\n"
            "     total = sum(items)\n     floor = 0\n-    total = total - discount\n"
            "     total = max(total, floor)\n+    total = total - discount\n     return total\n")
APPLY_TEST = "from calc import apply\n\n\ndef test_it():\n    assert apply([5, 5], 2) == 8\n"


class TestAHeaderThatRan(unittest.TestCase):
    def test_a_condition_evaluated_false_is_a_line_that_ran(self):
        payload = _gate(SAME, TOLERANT, SAME_TEST,
                        _one_row(2, "    if a != b:", "    if abs(a - b) > 1:"))
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {"calc.py": [2]})
        self.assertEqual(payload["diff_coverage_ratio"], 1.0, payload["reason"])

    def test_an_elif_evaluated_false_with_no_else_is_a_line_that_ran(self):
        payload = _gate(GRADE, GRADE_PATCH, GRADE_TEST,
                        _one_row(4, "    elif x > 80:", "    elif x >= 80:"))
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {"calc.py": [4]})
        self.assertEqual(payload["diff_coverage_ratio"], 1.0, payload["reason"])

    def test_an_elif_never_reached_is_not(self):
        # The first branch returns: the elif's condition is never evaluated.
        test = "from calc import grade\n\n\ndef test_it():\n    assert grade(95) == 'A'\n"
        payload = _gate(GRADE, GRADE_PATCH, test, _one_row(4, "    elif x > 80:", "    elif x >= 80:"))
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {})
        self.assertEqual(payload["diff_coverage_ratio"], 0.0)

    def test_the_else_added_for_the_probe_is_gone_without_the_probes(self):
        so = {}
        text = strength.canary_source(GRADE_PATCH, {4}, witness="calc.py", sites_out=so)
        self.assertIn("    else:\n        " + strength._PROBE, text)
        self.assertEqual(sorted(map(frozenset, so.values())), [frozenset({4})] * 2)
        import ast
        self.assertEqual(ast.dump(strength._WithoutProbes().visit(ast.parse(text))),
                         ast.dump(ast.parse(GRADE_PATCH)))


    def test_a_match_subject_is_probed_in_front_of_it(self):
        source = ("def f(x):\n    match x + 1:\n        case 2:\n            return 'one'\n"
                  "        case _:\n            return 'other'\n")
        so = {}
        text = strength.canary_source(source, {2}, witness="calc.py", sites_out=so)
        lines = text.split("\n")
        self.assertTrue(lines[1].startswith("    " + strength._PROBE), lines[1])
        self.assertIn(frozenset({2}), map(frozenset, so.values()))


class TestTheRowsTheDiffCounts(unittest.TestCase):
    def test_a_line_moved_past_another_is_witnessed_on_the_row_the_diff_names(self):
        self.assertEqual(strength.changed_lines(APPLY, MOVED), {4})
        payload = _gate(APPLY, MOVED, APPLY_TEST, GIT_MOVE)
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {"calc.py": [4, 5]})
        self.assertEqual(payload["diff_coverage_ratio"], 1.0, payload["reason"])


if __name__ == "__main__":
    unittest.main()
