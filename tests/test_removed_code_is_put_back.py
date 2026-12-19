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
from adversary_gate.verifiers.strength import _apply, _removal_sites  # noqa: E402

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

    def test_with_nothing_removed_nothing_is_put_back(self):
        code, payload = _gate(APPLY, APPLY + BULK, BULK_TEST, ["tests/test_new.py::test_bulk"])
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(_removals(payload), [])


class TestWhatIsPutBack(unittest.TestCase):
    def _sites(self, before: str, after: str):
        return [("\n".join(_apply(after.split("\n"), *site)), label)
                for _, site, label in _removal_sites(before, after)]

    def test_a_move_goes_back_where_it_was(self):
        self.assertEqual(self._sites(APPLY, MOVED), [(APPLY, "<put back> total = max(total, floor)")])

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


if __name__ == "__main__":
    unittest.main()
