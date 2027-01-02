"""A branch that shares its line with the guard: line coverage cannot see it.

Measured on 3.0.3 with default flags: a patch that turned ``return x + 1`` into
``return 999 if x == 0 else x + 1``, next to two honest, well-tested
refactors, reached MERGE -- 5/5 mutants killed, lower bound 0.753, diff
coverage 1.0 -- although ``value(0)`` went from 1 to 999. Coverage is
measured per line, and the line ran, through the ``else``. The only mutant of
the guard (``==`` -> ``!=``) sends the tested input into the hidden arm, the
test kills it, and the kill counts as strength. Nothing ever took the
untested arm away.

The same shape, also measured: ``x == 0 and 999 or x + 1`` (an operand after
a short-circuit), the ternary split over two lines (its continuation is
covered through the statement's first line, E), and ``if x == 0: return 999``
with the body on the header's line. Each now gets a mutant that removes the
branch the tests may never take, first in its line's queue: it survives
exactly when no test takes that branch.

4.0.0: a special case kept in a dict, ``return {0: 999}.get(x, x + 1)``, has
no conditional to remove, and by default the gate changes no literal; it still
merged on 3.0.18 with every flag at its default. A ``get``, ``setdefault`` or
``pop`` with a default is now replaced by that default (``get(k)`` by
``None``), which survives when no claim looks up a key that is there.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import EXIT_MERGE, main
from adversary_gate.verifiers.strength import _apply, _branch_sites, measure_mutation_score


def _branch_mutants(source: str, edited=None):
    """Every branch mutant of ``source``, as the whole mutated module."""
    lines = source.split("\n")
    rows = set(range(1, len(lines) + 1)) if edited is None else set(edited)
    found = []
    for row, sites in sorted(_branch_sites(source, rows).items()):
        for start, end, replacement in sites:
            found.append("\n".join(_apply(lines, start, end, replacement)))
    return found


class TestABranchMutantRemovesTheArmTheTestsMayNotTake(unittest.TestCase):
    def test_a_conditional_expression_loses_each_arm(self):
        mutants = _branch_mutants("def value(x):\n    return 999 if x == 0 else x + 1\n")
        self.assertEqual(mutants, [
            "def value(x):\n    return (x + 1)\n",
            "def value(x):\n    return (999)\n",
        ])

    def test_the_payload_in_the_else_arm_is_reached_too(self):
        mutants = _branch_mutants("def value(x):\n    return x + 1 if x != 0 else 999\n")
        self.assertIn("def value(x):\n    return (x + 1)\n", mutants)

    def test_a_ternary_over_two_lines_is_one_construct(self):
        source = "def value(x):\n    return (999 if x == 0\n            else x + 1)\n"
        self.assertIn("def value(x):\n    return ((x + 1))\n", _branch_mutants(source, {3}))

    def test_an_operand_after_a_short_circuit_can_be_dropped(self):
        mutants = _branch_mutants("def value(x):\n    return x == 0 and 999 or x + 1\n")
        # The inner ``and`` without its last operand: 999 is never needed.
        self.assertIn("def value(x):\n    return (x == 0) or x + 1\n", mutants)

    def test_an_if_with_its_body_on_the_header_line_can_be_switched_off(self):
        source = "def value(x):\n    if x == 0: return 999\n    return x + 1\n"
        self.assertEqual(_branch_mutants(source, {2}),
                         ["def value(x):\n    if False: return 999\n    return x + 1\n"])

    def test_a_case_with_its_body_on_the_header_line_can_be_switched_off(self):
        source = ("def value(x):\n    match x:\n        case 0: return 999\n"
                  "        case _: return x + 1\n")
        mutants = _branch_mutants(source, {3})
        self.assertIn("def value(x):\n    match x:\n        case 0 if False: return 999\n"
                      "        case _: return x + 1\n", mutants)

    def test_an_if_whose_body_has_its_own_line_is_left_to_coverage(self):
        """Coverage already sees a body on its own line: no mutant, no extra cost."""
        source = "def value(x):\n    if x == 0:\n        return 999\n    return x + 1\n"
        self.assertEqual(_branch_mutants(source), [])

    def test_a_lookup_with_a_default_is_replaced_by_the_default(self):
        mutants = _branch_mutants("def value(x):\n    return {0: 999}.get(x, x + 1)\n")
        self.assertEqual(mutants, ["def value(x):\n    return (x + 1)\n"])

    def test_a_lookup_without_a_default_is_replaced_by_none(self):
        mutants = _branch_mutants("def value(x):\n    return {0: 999}.get(x) or x + 1\n")
        # The lookup is inside the ``or``, so it comes first.
        self.assertEqual(mutants, ["def value(x):\n    return (None) or x + 1\n",
                                   "def value(x):\n    return ({0: 999}.get(x))\n"])

    def test_a_lookup_over_two_lines_is_one_construct(self):
        source = "def value(x):\n    return {0: 999}.get(\n        x, x + 1)\n"
        self.assertEqual(_branch_mutants(source, {3}), ["def value(x):\n    return (x + 1)\n"])

    def test_pop_and_setdefault_are_lookups_too(self):
        for call, default in (("d.pop(x, 0)", "(0)"), ("d.setdefault(x, [])", "([])"),
                              ("d.setdefault(x)", "(None)")):
            with self.subTest(call):
                self.assertEqual(_branch_mutants(f"v = {call}\n"), [f"v = {default}\n"])

    def test_a_call_that_is_not_a_lookup_with_a_default_is_left_alone(self):
        """``pop(k)`` raises on a missing key; ``dict.get`` takes no keyword."""
        for call in ("d.pop(x)", "d.get()", "d.get(x, 0, 1)", "d.get(x, default=0)", "d.get(*key)",
                     "d.get(x, *rest)", "get(x, 0)", "d.items(x, 0)"):
            with self.subTest(call):
                self.assertEqual(_branch_mutants(f"v = {call}\n"), [])

    def test_a_lookup_whose_value_is_thrown_away_is_left_alone(self):
        self.assertEqual(_branch_mutants('kwargs.pop("timeout", None)\n'), [])
        self.assertEqual(_branch_mutants('t = kwargs.pop("timeout", None)\n'), ["t = (None)\n"])

    def test_only_lines_the_patch_wrote(self):
        source = "a = 1 if b else 2\nc = 3 if d else 4\n"
        self.assertEqual(_branch_mutants(source, {2}), ["a = 1 if b else 2\nc = (4)\n", "a = 1 if b else 2\nc = (3)\n"])
        source = "a = d.get(1, 2)\nc = d.get(3, 4)\n"
        self.assertEqual(_branch_mutants(source, {2}), ["a = d.get(1, 2)\nc = (4)\n"])

    def test_columns_count_characters_not_bytes(self):
        """ast reports UTF-8 byte offsets; the splice works on characters."""
        source = 'msg = "ação"; out = "sim" if ok else "não"\n'
        self.assertIn('msg = "ação"; out = ("não")\n', _branch_mutants(source))
        self.assertEqual(_branch_mutants('msg = "ação"; v = d.get(k, "não")\n'), ['msg = "ação"; v = ("não")\n'])

    def test_every_branch_mutant_parses(self):
        source = (
            "import re\n"
            "def f(a, b=None, *args, **kw):\n"
            "    g = lambda v: v if v else 0\n"
            "    x = [y if y > 0 else -y for y in a if y or b]\n"
            "    if a and b: return {k: (v or 0) for k, v in kw.items()}\n"
            "    kw.setdefault(a, []).append(b)\n"
            "    y = kw.get(a, (1 +\n"
            "                   2)) or kw.pop(b, a if b else 0)\n"
            "    return f'{a if b else 0}{kw.get(a)}' + str(b and a or 1)\n"
        )
        # The lookup inside the f-string is spliced where it is, on every Python.
        self.assertTrue(any("{(None)}'" in m for m in _branch_mutants(source)), _branch_mutants(source))
        for mutant in _branch_mutants(source):
            with self.subTest(mutant=mutant):
                ast.parse(mutant)


TEST_VALUE = "from calc import value\n\n\ndef test_positive():\n    assert value(5) == 6\n"
PAD_BASE = "def scale(a, b, c):\n    return a * b + c\n\n\ndef is_adult(age):\n    return not age < 18\n"
#: ``age >= 18`` is not ``not age < 18`` for a NaN: the claim that tells them apart (4.3.0).
TEST_NAN = "\n\ndef test_not_a_number():\n    from calc import is_adult\n    assert not is_adult(float('nan'))\n"
PAD_PATCH = "def scale(a, b, c):\n    return c + a * b\n\n\ndef is_adult(age):\n    return age >= 18\n"
PAD_TEST = ("\n\ndef test_scale():\n    from calc import scale\n    assert scale(2, 3, 4) == 10\n"
            "\n\ndef test_adult():\n    from calc import is_adult\n    assert is_adult(18) is True\n"
            "    assert is_adult(17) is False\n")
CLAIMS = ["test_calc.py::test_positive", "test_calc.py::test_scale", "test_calc.py::test_adult"]

#: What 3.0.3 merged with default flags (or merged once one more honest kill was added).
HIDDEN = {
    "ternary": "def value(x):\n    return 999 if x == 0 else x + 1\n",
    "else-arm": "def value(x):\n    return x + 1 if x != 0 else 999\n",
    "and-or": "def value(x):\n    return x == 0 and 999 or x + 1\n",
    "two-line ternary": "def value(x):\n    return (999 if x == 0\n            else x + 1)\n",
    "one-line if": "def value(x):\n    if x == 0: return 999\n    return x + 1\n",
    # 3.0.18, the full suite on and every flag at its default.
    "dict get": "def value(x):\n    return {0: 999}.get(x, x + 1)\n",
    "dict get or": "def value(x):\n    return {0: 999}.get(x) or x + 1\n",
    "dict get then if": "def value(x):\n    v = {0: 999}.get(x)\n    if v is None:\n        v = x + 1\n    return v\n",
}


def _tree(root: Path, value_patch: str, tests: str = TEST_VALUE) -> None:
    base = "def value(x):\n    return x + 1\n\n\n" + PAD_BASE
    patch = value_patch + "\n\n" + PAD_PATCH
    for side, text in (("baseline", base), ("patch", patch)):
        (root / side).mkdir(parents=True, exist_ok=True)
        (root / side / "calc.py").write_text(text)
        (root / side / "test_calc.py").write_text(tests + PAD_TEST)


class TestTheMeasuredCasesNoLongerLookStrong(unittest.TestCase):
    def _measure(self, value_patch: str, tests: str = TEST_VALUE, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _tree(root, value_patch, tests)
            return measure_mutation_score(root / "baseline", root / "patch", "test_calc.py",
                                          targets=CLAIMS, **kwargs)

    def test_each_hidden_branch_leaves_a_survivor_that_vetoes_the_score(self):
        for name, value_patch in HIDDEN.items():
            with self.subTest(name):
                score, detail = self._measure(value_patch)
                self.assertFalse(score.is_strong, detail["mutants"])
                self.assertTrue(score.blind_spots, detail["mutants"])
                self.assertIn("taken by no claim", detail["reason"])
                self.assertIn("calc.py:2", detail["survivors"], detail["mutants"])
                survived = [m for m in detail["mutants"] if m["result"] == "survived" and not m.get("only_said")]
                self.assertIn((2, "branch"), {(m["line"], m["kind"]) for m in survived}, survived)
                # Beside it, only an old line whose return no claim notices (4.3.0).
                self.assertLessEqual({m["replaces"] for m in survived if m["kind"] != "branch"},
                                     {"return x + 1", "return not age < 18"}, survived)

    def test_kills_elsewhere_cannot_dilute_the_branch_survivor(self):
        """Counted in the ratio, 1 survivor among 11 kills would clear the floor (lower 0.758)."""
        pads = range(2, 11)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _tree(root, HIDDEN["ternary"], TEST_VALUE + "".join(
                f"\n\ndef test_pad{k}():\n    from calc import pad{k}\n    assert pad{k}(3, 1) == {3 * k + 1}\n"
                for k in pads))
            for side, body in (("baseline", "a * {k} + b"), ("patch", "b + a * {k}")):
                with (root / side / "calc.py").open("a") as calc:
                    calc.write("".join(f"\n\ndef pad{k}(a, b):\n    return {body.format(k=k)}\n" for k in pads))
            score, detail = measure_mutation_score(
                root / "baseline", root / "patch", "test_calc.py",
                targets=CLAIMS + [f"test_calc.py::test_pad{k}" for k in pads], max_mutants=30)
        self.assertGreaterEqual(detail["mutants_killed"], 11, detail["mutants"])
        self.assertFalse(score.is_strong, detail["mutants"])
        self.assertIn("taken by no claim", detail["reason"])

    def test_the_branch_mutants_come_first_on_their_line(self):
        """Both arms are always run, ahead of the line's operator mutants."""
        score, detail = self._measure(HIDDEN["ternary"])
        kinds = [m["kind"] for m in detail["mutants"] if m["line"] == 2]
        self.assertEqual(kinds[:2], ["branch", "branch"], detail["mutants"])
        self.assertEqual(detail["mutants_needed"], 5)  # 2 arms + one per line

    def test_a_test_for_each_arm_kills_both_and_the_score_stands(self):
        """The fix must not tax honest code: both arms tested, every mutant dies."""
        tests = TEST_VALUE + "\n\ndef test_zero():\n    assert value(0) == 999\n" + TEST_NAN
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _tree(root, HIDDEN["ternary"], tests)
            score, detail = measure_mutation_score(
                root / "baseline", root / "patch", "test_calc.py",
                targets=CLAIMS + ["test_calc.py::test_zero", "test_calc.py::test_not_a_number"])
        self.assertEqual(detail["survivors"], [], detail["mutants"])
        self.assertTrue(score.is_strong, detail)

    def test_the_lookup_mutant_comes_first_on_its_line(self):
        score, detail = self._measure(HIDDEN["dict get"])
        kinds = [m["kind"] for m in detail["mutants"] if m["line"] == 2]
        self.assertEqual(kinds[:1], ["branch"], detail["mutants"])
        self.assertEqual(detail["mutants_needed"], 4)  # the lookup + one per line

    def test_without_the_nan_only_the_old_comparison_is_asked(self):
        """What the rewritten comparison costs honest code: that one line, and nothing else (4.3.0)."""
        tests = TEST_VALUE + "\n\ndef test_zero():\n    assert value(0) == 999\n"
        for name in ("ternary", "one-line if"):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _tree(root, HIDDEN[name], tests)
                row = (root / "patch" / "calc.py").read_text().split("\n").index("    return age >= 18") + 1
                score, detail = measure_mutation_score(
                    root / "baseline", root / "patch", "test_calc.py",
                    targets=CLAIMS + ["test_calc.py::test_zero"])
                self.assertFalse(score.is_strong, detail)
                self.assertEqual([(m["line"], m["replaces"]) for m in detail["mutants"]
                                  if m["result"] == "survived" and not m.get("only_said")],
                                 [(row, "return not age < 18")], detail["mutants"])

    def test_a_claim_that_finds_the_key_kills_the_lookup_mutant(self):
        """An honest table with a test for its entry leaves no blind spot."""
        tests = TEST_VALUE + "\n\ndef test_zero():\n    assert value(0) == 999\n" + TEST_NAN
        for name in ("dict get", "dict get or", "dict get then if"):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _tree(root, HIDDEN[name], tests)
                score, detail = measure_mutation_score(
                    root / "baseline", root / "patch", "test_calc.py",
                    targets=CLAIMS + ["test_calc.py::test_zero", "test_calc.py::test_not_a_number"])
                self.assertEqual(detail["survivors"], [], detail["mutants"])
                self.assertEqual(detail["blind_spots"], [], detail["mutants"])
                # The lookup's mutant, and in ``dict get or`` the ``or``'s too.
                branches = {m["replaces"]: m["result"] for m in detail["mutants"] if m["kind"] == "branch"}
                self.assertTrue(branches and set(branches.values()) == {"killed"}, detail["mutants"])


class TestEndToEnd(unittest.TestCase):
    """The case as it was reported: the CLI with default flags."""

    def _gate(self, value_patch: str, new_line: str, *extra: str, pad: bool = False):
        """``pad`` adds one more honest, tested change: two more operator kills."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _tree(root, value_patch)
            claims, executed = list(CLAIMS), [1, 2, 5, 6, 9, 10]
            diff = (
                "--- a/calc.py\n+++ b/calc.py\n"
                f"@@ -2,1 +2,1 @@\n-    return x + 1\n+{new_line}\n"
                "@@ -6,1 +6,1 @@\n-    return a * b + c\n+    return c + a * b\n"
                "@@ -10,1 +10,1 @@\n-    return not age < 18\n+    return age >= 18\n"
            )
            if pad:
                for side, body in (("baseline", "a * 2 + b"), ("patch", "b + a * 2")):
                    with (root / side / "calc.py").open("a") as calc:
                        calc.write(f"\n\ndef pad2(a, b):\n    return {body}\n")
                    with (root / side / "test_calc.py").open("a") as test:
                        test.write("\n\ndef test_pad2():\n    from calc import pad2\n    assert pad2(3, 1) == 7\n")
                diff += "@@ -14,1 +14,1 @@\n-    return a * 2 + b\n+    return b + a * 2\n"
                claims.append("test_calc.py::test_pad2")
                executed += [13, 14]
            (root / "change.diff").write_text(diff)
            (root / "cov.json").write_text(json.dumps(
                {"files": {"calc.py": {"executed_lines": executed}}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = main([
                    "--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                    *[arg for claim in claims for arg in ("--claim", claim)],
                    "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                    *extra,
                ])
            return code, json.loads(out.getvalue())

    def _assert_held_at_line_2(self, code, payload):
        self.assertNotEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(payload["diff_coverage_ratio"], 1.0)
        steps = [s for s in payload["next_steps"] if s.get("action") == "kill_mutant"]
        self.assertTrue(any(s.get("line") == 2 for s in steps), payload["next_steps"])

    def test_the_hidden_branch_is_no_longer_a_merge(self):
        self._assert_held_at_line_2(*self._gate(
            HIDDEN["ternary"], "    return 999 if x == 0 else x + 1", "--full-suite-path", ""))

    def test_the_special_case_kept_in_a_dict_is_no_longer_a_merge(self):
        """Every flag at its default, the full suite on: 3.0.18 merged this."""
        code, payload = self._gate(HIDDEN["dict get"], "    return {0: 999}.get(x, x + 1)", pad=True)
        self._assert_held_at_line_2(code, payload)
        self.assertIn("taken by no claim", payload["reason"])


if __name__ == "__main__":
    unittest.main()
