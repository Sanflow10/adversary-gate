"""A claim that fails with removed code put back has to fail for what that code does (4.1.1).

Each way a check went unjudged, beside an honest change that still merges.
"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE  # noqa: E402
from adversary_gate.verifiers import strength  # noqa: E402
from test_removed_code_is_put_back import APPLY, BULK, BULK_TEST, _gate, _removals  # noqa: E402

GUARD = "    if not user.admin:\n        raise PermissionError('admin only')\n"
AUTH = "def delete(user, item):\n" + GUARD + "    return item\n"
BARE = "def delete(user, item):\n    return item\n"
BULK_CLAIM = "tests/test_new.py::test_bulk"


def _sites(before: str, after: str, gone=()) -> list:
    return [(label, check) for _, label, check in strength._removal_sites(before, after, "m.py", gone)]


def _target(before: str, after: str) -> list:
    return ["\n".join(strength._apply(after.split("\n"), *site))
            for site, _, _ in strength._removal_sites(before, after)]


class TestWhatIsPutBack(unittest.TestCase):
    def test_a_check_written_the_same_in_another_function(self):
        after = BARE + "\n\ndef archive(user, item):\n" + GUARD + "    return [item]\n"
        self.assertEqual(_target(AUTH, after), [AUTH + after[len(BARE):]])

    def test_a_statement_that_shared_its_line(self):
        for before, after in (
            ("def f(u):\n    check(u); return load()\n", "def f(u):\n    return load()\n"),
            ("def f(u):\n    if u: check(u); log(u)\n    return 1\n", "def f(u):\n    if u: log(u)\n    return 1\n"),
        ):
            with self.subTest(before=before):
                self.assertEqual([label for label, _ in _sites(before, after)], ["<put back> check(u)"])
        self.assertEqual(_sites("def f(u):\n    a(u); b(u)\n", "def f(u):\n    a(u)\n    b(u)\n"), [])

    def test_the_import_it_needs_comes_back_with_it(self):
        before = "from perm import need as n, other\n\n\ndef f(u):\n    n(u)\n    return 1\n"
        after = "def f(u):\n    return 1\n"
        self.assertEqual(_target(before, after),
                         ["def f(u):\n    from perm import need as n\n    n(u)\n    return 1\n"])
        kept = "from perm import need as n\n\n\ndef f(u):\n    return 1\n"
        self.assertEqual(_target(before, kept), [kept.replace("    return", "    n(u)\n    return")])

    def test_code_between_two_functions_goes_back_between_them(self):
        before = "def a():\n    return 1\n\n\nX = a()\n\n\ndef b():\n    return X\n\n\nY = 2\n"
        self.assertEqual(_target(before, before.replace("X = a()\n", "")),
                         [before.replace("\n\n\nX = a()\n", "\nX = a()\n\n\n")])

    def test_two_blocks_with_a_function_between_are_two(self):
        before = "A = 1\n\n\ndef f():\n    return 1\n\n\nB = 2\n"
        self.assertEqual([label for label, _ in _sites(before, "def f():\n    return 1\n")],
                         ["<put back> A = 1", "<put back> B = 2"])

    def test_a_check_moved_into_a_function_it_calls_is_asked_through_the_call(self):
        after = "def _check(user):\n" + GUARD + "\n\ndef delete(user, item):\n    _check(user)\n    return item\n"
        self.assertEqual(_sites(AUTH, after), [("<without> _check(user)", None)])
        self.assertEqual(_target(AUTH, after), [after.replace("    _check(user)\n", "    pass\n")])


class TestWhenAFailureCounts(unittest.TestCase):
    def test_a_name_no_longer_defined_or_defined_otherwise(self):
        gone = strength._gone(["def need(u):\n    pass\n\n\ndef kept():\n    pass\n\n\nclass C:\n    x = 1\n"],
                              ["def need(u, v):\n    pass\n\n\ndef kept():\n    pass\n\n\nclass C:\n    y = 1\n"])
        self.assertEqual(gone, {"need", "x"})
        before = "def f(u):\n    p.need(u)\n    return 1\n"
        after = "def f(u):\n    return 1\n"
        self.assertEqual(_sites(before, after, gone), [("<put back> p.need(u)", "never")])
        self.assertEqual(_sites(before, after), [("<put back> p.need(u)", "0")])

    def test_a_line_that_cannot_be_watched_and_reads_a_missing_name(self):
        before = "def f(u):\n    return 1\n"
        self.assertEqual(_sites("@gate\n" + before, before), [("<put back> @gate", "never")])
        self.assertEqual(_sites("@staticmethod\n" + before, before), [("<put back> @staticmethod", None)])

    def test_a_header_that_reads_a_name_only_another_function_sets(self):
        before = "def f(user):\n    level = user.level\n    if level < 3:\n        raise ValueError\n    return 1\n"
        other = "\n\ndef g(user):\n    level = 1\n    return level\n"
        for rename, check in ((True, "never"), (False, None)):
            with self.subTest(rename=rename):
                after = before.replace("    if level < 3:", "    if not isinstance(user, object):")
                after = after.replace("level = user.level", "rank = user.level") if rename else after
                self.assertEqual(_sites(before + other, after + other), [("<put back> if level < 3:", check)])

    def test_text_in_the_block_keeps_its_columns(self):
        before = 'def f(u):\n    q(u, """\na\n  b""")\n    return 1\n'
        (site, _, _), = strength._removal_sites(before, "def f(u):\n    return 1\n", "m.py")
        back = "\n".join(strength._apply("def f(u):\n    return 1\n".split("\n"), *site))
        texts = [n.value for n in ast.walk(ast.parse(back)) if isinstance(n, ast.Constant)]
        self.assertIn("\na\n  b", texts)

    def test_statements_split_only_into_the_same_code(self):
        for source in ("if a: b(); c()\nelse: d()\n", "é = 1; x = 'é;é'; y = 2\n", "class C: x = 1; y = 2\n",
                       "try: a()\nexcept E: b(); c()\nfinally: d()\n"):
            with self.subTest(source=source):
                split = strength._one_per_line(source)
                self.assertNotEqual(split, source)
                self.assertEqual(ast.dump(ast.parse(split)), ast.dump(ast.parse(source)))
        self.assertEqual(strength._one_per_line("def (:\n"), "def (:\n")


CLAMP = "def bill(items, off):\n    value = sum(items) - off\n    value = max(value, 0)\n    return value\n"
RENAMED = "def bill(items, off):\n    amount = sum(items) - off\n    return amount\n"
NEW_BILL = "\n\ndef test_new_bill():\n    from pkg.calc import bill\n\n    assert bill([5, 5], 2) == 8\n"
BELOW = NEW_BILL + "    assert bill([1], 5) == -4\n"


class TestTheAnswer(unittest.TestCase):
    def _run(self, before, after, test):
        return _gate(APPLY + "\n\n" + before, APPLY + "\n\n" + after + BULK, BULK_TEST + test,
                     [BULK_CLAIM, "tests/test_new.py::test_new_bill"])

    def test_a_failure_on_a_name_the_patch_took_away_is_no_kill(self):
        code, payload = self._run(CLAMP, RENAMED, NEW_BILL)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual([result for _, result in _removals(payload)], ["unjudged"])
        self.assertIn("code the patch removed was never judged", payload["reason"])

    def test_a_removal_a_claim_checks_still_merges(self):
        code, payload = self._run(CLAMP, CLAMP.replace("    value = max(value, 0)\n", ""), BELOW)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual([result for _, result in _removals(payload)], ["killed"])


if __name__ == "__main__":
    unittest.main()
