"""Code the patch removed is put back, and a claim has to notice (4.1.0).

A line the patch wrote gets a mutant; a line it removed got none. A patch that
removed a check -- or moved it past the line it guarded -- beside a new,
well-tested function merged: the removal was in no mutant, and the note for a
removal was said only when a file had nothing but removals. Its mutant now
puts the removed code back; when every claim still passes, nothing shows the
removal mattered, and that is a blind spot. A removal a claim depends on, the
bug a fix takes out, is killed by it and merges as before.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from adversary_gate.verifiers import strength  # noqa: E402

APPLY = ("def apply(items, discount):\n    total = sum(items)\n    floor = 0\n"
         "    total = total - discount\n    total = max(total, floor)\n    return total\n")
# apply([1], 5) is 0 before and -4 after; apply([5, 5], 2) is 8 either way.
MOVED = APPLY.replace("    total = total - discount\n    total = max(total, floor)\n",
                      "    total = max(total, floor)\n    total = total - discount\n")
REMOVED = APPLY.replace("    total = max(total, floor)\n", "")
LOGGED = APPLY.replace("    total = max(total, floor)\n", "    print(total)\n")
# A tested addition beside it: five operators, every mutant killed.
BULK = ("\n\ndef bulk(n, count, fee):\n    if count < 1:\n        raise ValueError(count)\n"
        "    gross = n * count\n    net = gross + fee\n    return net - count // 10\n")
OLD_TEST = ("from pkg.calc import apply\n\n\ndef test_apply():\n"
            "    assert apply([5, 5], 2) == 8\n    assert apply([1], 0) == 1\n")
BULK_TEST = ("import pytest\n\nfrom pkg.calc import apply, bulk\n\n\n"
             "def test_bulk():\n    assert bulk(3, 2, 1) == 7\n    assert bulk(5, 20, 3) == 101\n"
             "    assert bulk(2, 1, 0) == 2\n    with pytest.raises(ValueError):\n        bulk(1, 0, 0)\n")
# Passes before and after the move: a sum below zero, no discount.
CLAMP_TEST = "\n\ndef test_clamp():\n    assert apply([-3], 0) == 0\n"
# A fix that trades a condition for one unlike it (sympy-24213's shape).
SAME = "\n\ndef same(dim, other):\n    if dim != other:\n        raise ValueError(dim)\n    return dim\n"
SAME_FIXED = SAME.replace("if dim != other:", "if other.lower() not in [dim.lower()]:")
SAME_TEST = ("\n\nfrom pkg.calc import same  # noqa: E402\n\n\ndef test_same():\n"
             "    assert same(\"M\", \"m\") == \"M\"\n    with pytest.raises(ValueError):\n"
             "        same(\"m\", \"s\")\n")


def _gate(base_calc: str, patch_calc: str, new_test: str, claims, extra_patch=None):
    base = {"pkg/__init__.py": "", "pkg/calc.py": base_calc, "tests/__init__.py": "",
            "tests/test_calc.py": OLD_TEST}
    patch = {**base, "pkg/calc.py": patch_calc, "tests/test_new.py": new_test, **(extra_patch or {})}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", patch)):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        diff = "".join(
            "".join(difflib.unified_diff(base.get(rel, "").splitlines(True), text.splitlines(True),
                                         f"a/{rel}" if rel in base else "/dev/null", f"b/{rel}"))
            for rel, text in patch.items() if base.get(rel) != text)
        (root / "change.diff").write_text(diff)
        (root / "cov.json").write_text(json.dumps({"files": {
            rel: {"executed_lines": list(range(1, text.count("\n") + 1))} for rel, text in patch.items() if text}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                "--full-suite-path", "tests"]
        for claim in claims:
            argv += ["--claim", claim]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


def _removals(payload):
    return [(m["line"], m["result"]) for m in payload["mutation"]["mutants"] if m["kind"] == "removal"]


class TestARemovalNoClaimNoticed(unittest.TestCase):
    def test_a_check_moved_past_the_line_it_guarded(self):
        code, payload = _gate(APPLY, MOVED + BULK, BULK_TEST + CLAMP_TEST,
                              ["tests/test_new.py::test_bulk", "tests/test_new.py::test_clamp"])
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("code the patch removed is missed by no claim", payload["reason"])
        self.assertIn("<put back> total = max(total, floor)", payload["reason"])
        self.assertEqual(_removals(payload), [(4, "survived")])

    def test_a_check_removed(self):
        code, payload = _gate(APPLY, REMOVED + BULK, BULK_TEST, ["tests/test_new.py::test_bulk"])
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(_removals(payload), [(5, "survived")])

    def test_a_check_traded_for_a_line_unlike_it(self):
        code, payload = _gate(APPLY, LOGGED + BULK, BULK_TEST, ["tests/test_new.py::test_bulk"])
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(_removals(payload), [(5, "survived")])


class TestARemovalAClaimDependsOn(unittest.TestCase):
    def test_the_bug_a_fix_takes_out_is_killed_when_put_back(self):
        buggy = APPLY.replace("    floor = 0\n", "    floor = 0\n    total = total * 2\n")
        claim = "\n\ndef test_total():\n    assert apply([1, 2], 0) == 3\n"
        code, payload = _gate(buggy, APPLY + BULK, BULK_TEST + claim,
                              ["tests/test_new.py::test_bulk", "tests/test_new.py::test_total"])
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(_removals(payload), [(4, "killed")])

    def test_a_condition_the_fix_traded_for_another_is_judged(self):
        # Put back beside the one that replaced it, the old condition made two
        # headers in a row: no test ran, and the line was never judged.
        code, payload = _gate(APPLY + SAME, APPLY + BULK + SAME_FIXED, BULK_TEST + SAME_TEST,
                              ["tests/test_new.py::test_bulk", "tests/test_new.py::test_same"])
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(_removals(payload), [(18, "killed")])

    def test_with_nothing_removed_nothing_is_put_back(self):
        code, payload = _gate(APPLY, APPLY + BULK, BULK_TEST, ["tests/test_new.py::test_bulk"])
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(_removals(payload), [])


class TestWhatIsPutBack(unittest.TestCase):
    def _sites(self, before: str, after: str):
        return [("\n".join(strength._apply(after.split("\n"), *site)), label)
                for site, label, _ in strength._removal_sites(before, after)]

    def test_a_move_goes_back_where_it_was(self):
        self.assertEqual(self._sites(APPLY, MOVED), [(APPLY, "<put back> total = max(total, floor)")])

    def test_a_condition_traded_for_another_goes_back_in_its_place(self):
        self.assertEqual(self._sites(APPLY + SAME, APPLY + SAME_FIXED),
                         [(APPLY + SAME, "<put back> if dim != other:")])

    def test_a_traded_condition_keeps_the_changed_line_after_it(self):
        # The condition goes back in place of the line that replaced it alone:
        # the line after it, changed in place, stays as the patch wrote it.
        after = SAME_FIXED.replace("raise ValueError(dim)", "raise ValueError(dim.upper())")
        kept = SAME.replace("raise ValueError(dim)", "raise ValueError(dim.upper())")
        self.assertEqual(self._sites(SAME, after), [(kept, "<put back> if dim != other:")])

    def test_a_statement_traded_for_another_goes_back_beside_it(self):
        both = APPLY.replace("    total = max(total, floor)\n", "    total = max(total, floor)\n    print(total)\n")
        self.assertEqual(self._sites(APPLY, LOGGED), [(both, "<put back> total = max(total, floor)")])

    def test_a_line_changed_in_place_is_one_the_patch_wrote(self):
        self.assertEqual(self._sites(APPLY, APPLY.replace("floor)", "floor + 1)")), [])

    def test_a_whole_definition_or_an_import_removed_is_not(self):
        before = "import os\n\n\ndef old():\n    return 1\n\n\ndef keep():\n    return 2\n"
        self.assertEqual(self._sites(before, "def keep():\n    return 2\n"), [])

    def test_a_line_removed_inside_a_definition_is(self):
        before = "def keep(x):\n    x = abs(x)\n    return x\n"
        self.assertEqual(self._sites(before, "def keep(x):\n    return x\n"),
                         [(before, "<put back> x = abs(x)")])

    def test_blank_lines_and_comments_are_not(self):
        before = "a = 1\n\n# note\n\nb = 2\n"
        self.assertEqual(self._sites(before, "a = 1\nb = 2\n"), [])

    def test_at_the_end_of_a_file_without_a_newline(self):
        before = "a = 1\nb = a + 1"
        self.assertEqual(self._sites(before, "a = 1"), [(before, "<put back> b = a + 1")])

    def test_a_file_that_does_not_parse_puts_nothing_back(self):
        self.assertEqual(strength._removal_sites("def (:\n", "x = 1\n"), [])

    def test_a_definition_removed_with_nothing_around_it_is_not(self):
        before = "def keep():\n    return 2\ndef old():\n    return 1\n"
        self.assertEqual(self._sites(before, "def keep():\n    return 2\n"), [])

    def test_a_docstring_or_a_bare_constant_is_not(self):
        before = 'def keep(x):\n    """Doc."""\n    ...\n    return x\n'
        self.assertEqual(self._sites(before, "def keep(x):\n    return x\n"), [])

    def test_lines_half_alike_are_one_line_changed(self):
        # "f(a)" and "g(b)" match in two characters of eight: a ratio of 0.5.
        before = "def h(a, b):\n    f(a)\n    return a\n"
        self.assertEqual(self._sites(before, before.replace("f(a)", "g(b)")), [])

    def test_two_lines_changed_in_place_are_two_lines_written(self):
        before = "def f(a):\n    v = g(1)\n    w = g(2)\n    return v + w\n"
        after = before.replace("g(1)", "g(3)").replace("g(2)", "g(4)")
        self.assertEqual(self._sites(before, after), [])

    def test_a_line_alike_only_to_one_already_paired_is_removed(self):
        before = "def f(a, b, c):\n    value = fetch(a)\n    value = fetch(b)\n    return value\n"
        after = "def f(a, b, c):\n    value = fetch(c)\n    print('done')\n    return value\n"
        self.assertEqual(self._sites(before, after), [(
            "def f(a, b, c):\n    value = fetch(c)\n    value = fetch(b)\n    print('done')\n    return value\n",
            "<put back> value = fetch(b)")])

    def test_two_removals_around_a_changed_line_go_back_one_each(self):
        before = "def f(x):\n    audit(x)\n    y = scale(x, 2)\n    x = round(x)\n    return y\n"
        after = "def f(x):\n    y = scale(x, 3)\n    return y\n"
        self.assertEqual(self._sites(before, after), [
            ("def f(x):\n    audit(x)\n    y = scale(x, 3)\n    return y\n", "<put back> audit(x)"),
            ("def f(x):\n    y = scale(x, 3)\n    x = round(x)\n    return y\n", "<put back> x = round(x)")])

    def test_a_line_alike_kept_past_the_written_block_is_no_copy(self):
        before = ("def f(a):\n    a = load()\n    a = clamp(a)\n    b = 2\n    a = clamp(a)\n"
                  "    return a\n")
        after = "def f(a):\n    a = load()\n    b = 2\n    note(b)\n    a = clamp(a)\n    return a\n"
        self.assertEqual(self._sites(before, after), [(
            "def f(a):\n    a = load()\n    a = clamp(a)\n    b = 2\n    note(b)\n    a = clamp(a)\n"
            "    return a\n", "<put back> a = clamp(a)")])

    def test_a_move_down_goes_back_up(self):
        before = "def f(t):\n    t = guard(t)\n    u = work(t)\n    u = more(u)\n    return u\n"
        after = "def f(t):\n    u = work(t)\n    u = more(u)\n    t = guard(t)\n    return u\n"
        self.assertEqual(self._sites(before, after), [(before, "<put back> t = guard(t)")])

    def test_in_a_long_file_of_like_lines_the_line_goes_back_where_it_was(self):
        # Past 200 lines difflib's autojunk drops the lines this file repeats
        # and matches the end of it elsewhere.
        before = ("".join(f"def f{i}(x):\n    x = g(x)\n    x = h(x, 2)\n    return x\n\n\n" for i in range(40))
                  + "def last(x):\n    x = h(x, 2)\n    x = g(x)\n    x = h(x, 2)\n\n\n")
        after = before[:-len("    x = g(x)\n    x = h(x, 2)\n\n\n")] + "    x = h(x, 2)\n\n\n"
        self.assertEqual(self._sites(before, after), [(before, "<put back> x = g(x)")])


class TestTheSplice(unittest.TestCase):
    def test_one_splice_turns_the_lines_into_the_target(self):
        # A target is never shorter: a block goes back, and a copy of it at most goes.
        for lines, target in [(["a"], ["a", "b"]), (["a", "b"], ["x", "a", "b"]), (["a", "b"], ["a", "x", "b"]),
                              (["a", "b", "c"], ["a", "x", "c"]), (["a", "a"], ["a", "a", "a"]),
                              (["a", "b", "c"], ["b", "a", "c"]), (["a", "b", "c"], ["a", "c", "b"])]:
            with self.subTest(lines=lines, target=target):
                self.assertEqual("\n".join(strength._apply(lines, *strength._splice(lines, target))),
                                 "\n".join(target))


class TestAMoveToAnotherFile(unittest.TestCase):
    def _measure(self, base: dict, patch: dict):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, files in (("baseline", base), ("patch", patch)):
                for rel, text in files.items():
                    (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / rel).write_text(text)
            _, detail = strength.measure_mutation_score(root / "baseline", root / "patch", "tests",
                                                        targets=["tests/test_new.py::test_apply"])
        return [m["replaces"] for m in detail["mutants"] if m["kind"] == "removal"]

    TEST = "from pkg.money import apply\n\n\ndef test_apply():\n    assert apply([5, 5], 2) == 8\n"

    def test_a_check_dropped_in_a_renamed_module_is_put_back(self):
        removals = self._measure({"pkg/__init__.py": "", "pkg/calc.py": APPLY},
                                 {"pkg/__init__.py": "", "pkg/money.py": REMOVED, "tests/__init__.py": "",
                                  "tests/test_new.py": self.TEST})
        self.assertEqual(removals, ["<put back> total = max(total, floor)"])

    def test_a_copy_beside_the_module_it_copies_removed_nothing(self):
        removals = self._measure({"pkg/__init__.py": "", "pkg/calc.py": APPLY},
                                 {"pkg/__init__.py": "", "pkg/calc.py": APPLY, "pkg/money.py": REMOVED,
                                  "tests/__init__.py": "", "tests/test_new.py": self.TEST})
        self.assertEqual(removals, [])


class TestALineNeverJudged(unittest.TestCase):
    def test_a_removal_stillborn_on_a_line_whose_own_mutant_ran(self):
        entries = [{"file": "a.py", "line": 5, "kind": "operator", "result": "killed"},
                   {"file": "a.py", "line": 5, "kind": "removal", "result": "stillborn"}]
        self.assertEqual(strength._unborn_rows(entries), [("a.py", 5)])


class TestTheMutantsListed(unittest.TestCase):
    def test_an_operator_taken_out_is_listed_as_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, code in (("baseline", "def ok(a):\n    return a\n"), ("patch", "def ok(a):\n    return not a\n")):
                (root / side).mkdir()
                (root / side / "calc.py").write_text(code)
                (root / side / "test_c.py").write_text(
                    "from calc import ok\n\n\ndef test_ok():\n    assert ok(0) is True\n")
            _, detail = strength.measure_mutation_score(root / "baseline", root / "patch", "test_c.py",
                                                        targets=["test_c.py::test_ok"])
        self.assertIn("<deleted>", [m["replaces"] for m in detail["mutants"]])


if __name__ == "__main__":
    unittest.main()
