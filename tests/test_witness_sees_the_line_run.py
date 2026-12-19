"""The probe of a changed line runs when the line does (4.1.0).

Two ways a line that ran read as one that did not, so a correct fix lost its
coverage: the probe of an ``if`` sat inside its block, which runs only when
the condition holds; and the probes stood on the rows the gate's own line
diff wrote, while coverage counts the rows of the caller's diff -- a line
moved past another is written on one row in one and on the next in the other.
"""

from __future__ import annotations

import ast
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


def _headers(source: str, row: int):
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    return strength._header_sites(tree, source.split("\n"), row, parents, strength._module_head(tree))


CHAIN = ("def g(x):\n    if x > 3:\n        return 'a'\n    elif x > 2:\n        return 'b'\n"
         "    elif x > 1:\n        return 'c'\n    else:\n        return 'd'\n")


class TestWhereTheHeaderProbesGo(unittest.TestCase):
    def test_an_if_gets_one_in_front_of_it(self):
        self.assertEqual(_headers("def f(a):\n    if a:\n        return 1\n    return 2\n", 2),
                         [("before", 2, "    ")])

    def test_an_if_alone_in_an_else_is_no_elif(self):
        source = ("def f(a, b):\n    if a:\n        return 1\n    else:\n        if b:\n"
                  "            return 2\n    return 3\n")
        self.assertEqual(_headers(source, 5), [("before", 5, "        ")])

    def test_a_statement_whose_text_starts_like_elif_is_none(self):
        source = "def f(a):\n    if a:\n        x = 1\n    else:\n        elifant = 2\n"
        tree = ast.parse(source)
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        assign = tree.body[0].body[0].orelse[0]
        self.assertFalse(strength._is_elif(assign, parents, source.split("\n")))

    def test_the_else_row_is_no_header(self):
        source = "def f(x):\n    if x:\n        return 1\n    else:\n        return 2\n"
        self.assertEqual(_headers(source, 4), [])

    def test_each_later_branch_and_the_else(self):
        self.assertEqual(_headers(CHAIN, 4), [("before", 7, "        "), ("before", 9, "        ")])

    def test_a_branch_on_its_header_line_is_skipped(self):
        source = CHAIN.replace("    elif x > 1:\n        return 'c'\n", "    elif x > 1: return 'c'\n")
        self.assertEqual(_headers(source, 4), [("before", 8, "        ")])

    def test_an_else_on_its_line_is_skipped(self):
        source = CHAIN.replace("    else:\n        return 'd'\n", "    else: return 'd'\n")
        self.assertEqual(_headers(source, 4), [("before", 7, "        ")])

    def test_the_else_added_takes_the_branch_indent(self):
        source = "def g(x):\n  if x > 2:\n    return 'a'\n  elif x > 1:\n    return 'b'\n"
        self.assertEqual(_headers(source, 4), [("else", 5, "  \0    ")])

    def test_after_a_branch_on_its_header_line_the_else_is_indented_once(self):
        source = ("def g(x):\n    if x > 3:\n        return 'a'\n    elif x > 2:\n        return 'b'\n"
                  "    elif x > 1: return 'c'\ny = 1\n")
        self.assertEqual(_headers(source, 4), [("else", 6, "    \0        ")])

    def test_a_branch_after_a_condition_on_two_lines_is_indented_once(self):
        source = "def g(x, y):\n    if x:\n        return 'a'\n    elif (y and\n          x): return 'b'\n"
        self.assertEqual(_headers(source, 4), [("else", 5, "    \0        ")])


class TestTheCopyWithProbes(unittest.TestCase):
    def test_a_probe_with_no_witness_assigns_zero(self):
        text = strength.canary_source("def k(a):\n    return a + 1\n", {2})
        self.assertIn(f"{strength._PROBE} = 0; del {strength._PROBE}", text)

    def test_a_docstring_alone_keeps_its_probe_after_it(self):
        text = strength.canary_source('def f():\n    """Doc."""\n', {2})
        lines = text.split("\n")
        self.assertTrue(lines[1].startswith('    """Doc."""'), lines)
        self.assertTrue(lines[2].startswith("    " + strength._PROBE), lines)

    def test_a_moved_row_with_no_place_for_a_probe_is_left_out(self):
        text = strength.canary_source("def h(): return 1\n\n\ndef k(a):\n    return a + 1\n", {5},
                                      also={1})
        self.assertEqual(text.count(strength._PROBE), 2)  # one probe: the name, then ``del``

    def test_the_rows_each_probe_stands_for_are_given(self):
        so = {}
        strength.canary_source("def k(a):\n    return a + 1\n", {2}, sites_out=so)
        self.assertEqual(so, {"0": {2}})

    def test_no_copy_that_is_the_patch_plus_probes_is_unavailable(self):
        with mock.patch.object(strength, "_with_probes", return_value=None):
            with self.assertRaises(strength.CanaryUnavailable):
                strength.canary_source("def k(a):\n    return a + 1\n", {2})

    def test_probes_that_do_not_parse_give_no_copy(self):
        source = "def f():\n    return 1\n"
        lines = source.split("\n")
        self.assertIsNone(strength._with_probes(lines, {("before", 2): "  "}, {("before", 2): {2}},
                                                None, ast.parse(source)))

    def test_a_copy_that_differs_by_more_than_the_probes_is_none(self):
        source = "def f():\n    return 1\n"
        lines = source.split("\n")
        self.assertIsNone(strength._with_probes(lines, {("before", 2): "    x = 2; "}, {("before", 2): {2}},
                                                None, ast.parse(source)))


class TestTheRowsTheDiffCounts(unittest.TestCase):
    def test_a_line_moved_past_another_is_witnessed_on_the_row_the_diff_names(self):
        self.assertEqual(strength.changed_lines(APPLY, MOVED), {4})
        payload = _gate(APPLY, MOVED, APPLY_TEST, GIT_MOVE)
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {"calc.py": [4, 5]})
        self.assertEqual(payload["diff_coverage_ratio"], 1.0, payload["reason"])


if __name__ == "__main__":
    unittest.main()
