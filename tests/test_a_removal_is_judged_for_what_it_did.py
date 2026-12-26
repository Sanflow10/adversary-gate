"""A claim that fails with removed code put back has to fail for what that code does (4.1.1).

Each way a check went unjudged, beside an honest change that still merges.
"""

from __future__ import annotations

import ast
import sys
import tempfile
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

    def test_a_check_the_module_ran_written_in_a_function(self):
        check = "if not ready():\n    raise SystemExit(1)\n"
        held = "def later():\n" + "".join(f"    {line}\n" for line in check.splitlines())
        (label, _), = _sites("X = 1\n" + check, "X = 1\n\n\n" + held)
        self.assertEqual(label, "<put back> if not ready():")
        renamed = "def f(u):\n    check(u)\n    return 1\n"
        self.assertEqual(_sites(renamed, renamed.replace("def f", "def g")), [])
        self.assertEqual(_sites("class C:\n    x = 1\n    def f(self):\n        return 1\n\n\nY = 1\n", "Y = 1\n"), [])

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

    def test_a_plain_import_and_one_under_another_name(self):
        for line, call in (("import a.b", "a.b.need(u)"), ("import a.b as c", "c.need(u)")):
            with self.subTest(line=line):
                after = "def f(u):\n    return 1\n"
                self.assertEqual(_target(f"{line}\n\n\ndef f(u):\n    {call}\n    return 1\n", after),
                                 [f"def f(u):\n    {line}\n    {call}\n    return 1\n"])

    def test_an_import_beside_text_that_keeps_its_columns(self):
        before = 'from m import q\n\n\ndef f(u):\n    q(u, """\na\n  b""")\n    return 1\n'
        (site, _, check), = strength._removal_sites(before, "def f(u):\n    return 1\n", "m.py")
        back = "\n".join(strength._apply("def f(u):\n    return 1\n".split("\n"), *site))
        texts = [n.value for n in ast.walk(ast.parse(back)) if isinstance(n, ast.Constant)]
        self.assertIn("\na\n  b", texts)
        self.assertEqual(check, "0")

    def test_the_last_line_of_a_function_goes_back_inside_it(self):
        before = "def f(u):\n    go(u)\n    check(u)\n\n\ndef g():\n    return 1\n"
        self.assertEqual(_target(before, before.replace("    check(u)\n", "")), [before])

    def test_a_line_repeated_many_times_still_pairs(self):
        def body(*lines):
            return "def f(u):\n" + "".join(f"    {line}\n" for line in lines)

        steps = ["step(u)"] * 210
        before = body(*steps[:18], "check(u)", *steps[18:], "return 1")
        (site, label, _), = strength._removal_sites(before, body("log(u)", *steps, "return u"))
        self.assertEqual((label, site[0]), ("<put back> step(u)", (2, 0)))

    def test_code_after_each_function_goes_back_after_that_one(self):
        before = "def a():\n    return 1\n\n\nX = a()\n\n\ndef b():\n    return 2\n\n\nY = b()\n"
        after = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
        self.assertEqual(_target(before, after),
                         [after.replace("1\n", "1\nX = a()\n"), after + "Y = b()\n"])

    def test_a_header_replaced_goes_back_in_its_place_and_over_no_function(self):
        before, after = "Y = 0\nif on(Y):\n    X = 1\n", "Y = 0\n{}for q in range(9):\n    X = 1\n"
        self.assertEqual(_target(before, after.format("")), [before])
        between = after.format("\n\ndef g():\n    return 1\n\n\n")
        self.assertIn("def g():\n    return 1\n", _target(before, between)[0])
        led = "def g():\n    return 1\n\n\n"
        self.assertEqual(ast.dump(ast.parse(_target(led + before[6:], led + after.format("")[6:])[0])),
                         ast.dump(ast.parse(led + before[6:])))

    def test_a_function_that_now_calls_itself_holds_no_other_copy(self):
        before = "def walk(n):\n    check(n)\n    go(n)\n    return 1\n"
        after = "def walk(n):\n    go(n)\n    check(n)\n    walk(n.next)\n    return 1\n"
        self.assertEqual([label.split()[0] for label, _ in _sites(before, after)], ["<put"])

    def test_a_header_on_the_last_lines_of_a_function_goes_back_in_its_place(self):
        before = "def f(u):\n    go(u)\n    if u.owner:\n        stop()\n\n\nX = 1\n"
        after = before.replace("if u.owner:", "for q in range(9):")
        self.assertEqual(_target(before, after), [before])

    def test_a_call_to_a_function_that_does_not_hold_the_check(self):
        after = "def log(user):\n    print(user)\n\n\ndef delete(user, item):\n    log(user)\n    return item\n"
        self.assertEqual([label for label, _ in _sites(AUTH, after)], ["<put back> if not user.admin:"])
        # Called before too: a claim that misses the call may miss its old work, not the check.
        log = "def log(user):\n    print(user)\n"
        called = AUTH.replace("item):\n", "item):\n    log(user)\n")
        after = log + GUARD + "\n\n" + called.replace(GUARD, "")
        self.assertEqual([label for label, _ in _sites(log + "\n\n" + called, after)], ["<put back> if not user.admin:"])

    def test_an_import_for_a_check_that_reads_nothing_else(self):
        self.assertEqual(_target("from m import need\n\n\ndef f():\n    need()\n    return 1\n",
                                 "def f():\n    return 1\n"),
                         ["def f():\n    from m import need\n    need()\n    return 1\n"])

    def test_an_import_inside_the_check_goes_back_once(self):
        before = "def f(u):\n    from m import need\n    need(u)\n    return 1\n"
        self.assertEqual(_target(before, "def f(u):\n    return 1\n"), [before])

    def test_a_check_moved_into_a_function_it_calls_is_asked_through_the_call(self):
        after = "def _check(user):\n" + GUARD + "\n\ndef delete(user, item):\n    _check(user)\n    return item\n"
        self.assertEqual(_sites(AUTH, after), [("<without> _check(user)", None)])
        self.assertEqual(_target(AUTH, after), [after.replace("    _check(user)\n", "    None\n")])

    def test_a_check_taken_out_of_a_function_inside_another(self):
        inner = GUARD.replace("    if", "        if").replace("        raise", "            raise")
        for holder, end in (("def create(app):\n", "    return app\n"), ("if FAST:\n", "")):
            with self.subTest(holder=holder):
                after = (holder + "    def delete(user, item):\n        return item\n\n"
                         "    def archive(user, item):\n" + inner + "        return [item]\n" + end)
                before = holder + "    def delete(user, item):\n" + inner + "        return item\n" + end
                self.assertEqual(_target(before, after),
                                 [after.replace("delete(user, item):\n", "delete(user, item):\n" + inner)])

    def test_code_around_a_function_inside_another_goes_back_where_it_was(self):
        nested = "    @wraps(f)\n    def run(x):\n        return f(x)\n"
        before = "def deco(f):\n    check(f)\n" + nested + "    log(f)\n    return run\n"
        after = "def deco(f):\n" + nested + "    return run\n"
        self.assertEqual(_target(before, after),
                         [after.replace("(f):\n    @", "(f):\n    check(f)\n    @"),
                          after.replace("    return run", "    log(f)\n    return run")])
        ends = "def deco(f):\n    use(f)\n" + nested
        self.assertEqual(_target(ends + "    log(f)\n\n\nX = 1\n", ends + "\n\nX = 1\n"),
                         [ends + "    log(f)\n\n\nX = 1\n"])
        first = "def deco(f):\n    @wraps(f)\n    def run(x):\n        return f(x)\n    return run\n"
        self.assertEqual(_target(first, first.replace("    @wraps(f)\n", "")), [first])

    def test_functions_of_one_name_are_told_apart_by_their_decorators(self):
        load = "def load(path):\n    check(path)\n    return path\n"
        stubs = "@overload\ndef load(path: str): ...\n@overload\ndef load(path: bytes): ...\n"
        self.assertEqual(_sites(load, stubs + load), [])
        pair = ("class C:\n    @property\n    def x(self):\n        return self._x\n\n"
                "    @x.setter\n    def x(self, v):\n        check(v)\n        self._x = v\n")
        self.assertEqual(_target(pair, pair.replace("        check(v)\n", "")), [pair])
        worn = "@login\n" + AUTH
        after = BARE + "\n\ndef archive(user, item):\n" + GUARD + "    return [item]\n"
        self.assertEqual([label for label, _ in _sites(worn, after)],
                         ["<put back> @login", "<put back> if not user.admin:"])

    def test_a_check_called_after_what_it_guarded_is_put_back(self):
        before = "def delete(user, item):\n" + GUARD + "    drop(item)\n    return item\n"
        after = ("def _check(user):\n" + GUARD
                 + "\n\ndef delete(user, item):\n    drop(item)\n    _check(user)\n    return item\n")
        self.assertEqual([label for label, _ in _sites(before, after)], ["<put back> if not user.admin:"])

    def test_code_taken_out_into_a_function_that_answers(self):
        before = "def bill(items, rate):\n    total = sum(items)\n    total = total * rate\n    return total\n"
        held = before.replace("bill", "_total") + "\n\n"
        for start, body, left in (
            ("", "return _total(items, rate)", "return None"),
            ("", "é = [0, 'é', _total(\n        items, rate)]\n    return é", "é = [0, 'é', None]\n    return é"),
            ("async ", "return await _total(items, rate)", "return None"),
        ):
            with self.subTest(body=body):
                head = start + held + start + "def bill(items, rate):\n    "
                self.assertEqual(_target(start + before, head + body + "\n"), [head + left + "\n"])
        # The line that became the call is not in the function after the check.
        swapped = ("def drop_it(user, item):\n    drop(item)\n" + GUARD
                   + "\n\ndef delete(user, item):\n    drop_it(user, item)\n    return item\n")
        self.assertEqual([label for label, _ in _sites(
            "def delete(user, item):\n" + GUARD + "    drop(item)\n    return item\n", swapped)],
            ["<put back> if not user.admin:"])


class TestWhenAFailureCounts(unittest.TestCase):
    def test_a_name_no_longer_defined_or_defined_otherwise(self):
        gone = strength._gone(["def need(u):\n    pass\n\n\ndef kept():\n    pass\n\n\nclass C:\n    x = 1\n"],
                              ["def need(u, v):\n    pass\n\n\ndef kept():\n    pass\n\n\nclass C:\n    y = 1\n"])
        self.assertEqual(gone, {"need", "x"})
        before = "def f(u):\n    p.need(u)\n    return 1\n"
        after = "def f(u):\n    return 1\n"
        self.assertEqual(_sites(before, after, gone), [("<put back> p.need(u)", "never")])
        self.assertEqual(_sites(before, after), [("<put back> p.need(u)", "0")])

    def test_what_a_file_defines(self):
        for before, after, gone in (
            ("class C:\n    pass\n", "", {"C"}),
            ("def f(p):\n    p.q = 1\n", "def f(p):\n    return p.q\n", {"q"}),
            ("def f():\n    x = 1\n    return x\n", "def f():\n    return 1\n", set()),
            ("if a:\n    LIMIT = 1\n", "", {"LIMIT"}),
            ("X = Y\n", "X = 1\n", set()),
            ("def (", "", set()),
        ):
            with self.subTest(before=before):
                self.assertEqual(strength._gone([before], [after]), gone)

    def test_an_attribute_the_block_only_sets_need_not_be_there(self):
        before = "def f(s):\n    s.x = 1\n    return s\n"
        after = "def f(s):\n    return s\n"
        self.assertEqual(_sites(before, after, {"x"}), [("<put back> s.x = 1", "0")])
        read = before.replace("s.x = 1", "need(s.x)")
        self.assertEqual(_sites(read, after, {"x"}), [("<put back> need(s.x)", "never")])

    def test_an_elif_that_reads_an_import_that_cannot_come_back(self):
        before = ("from m import need\n\n\ndef f(u):\n    if u:\n        return 1\n"
                  "    elif need(u):\n        return 2\n    return 3\n")
        after = "def f(u):\n    if u:\n        return 1\n    return 3\n"
        self.assertEqual(_sites(before, after), [("<put back> elif need(u):", "never")])
        self.assertEqual(_sites(before, before.replace("    elif need(u):\n        return 2\n", "")),
                         [("<put back> elif need(u):", None)])

    def test_reading_a_name_does_not_define_it(self):
        before = "def f(u):\n    level = u.level\n    if level < 3:\n        raise ValueError\n    return 1\n"
        after = ("def f(u):\n    rank = u.level\n    if not isinstance(u, object):\n        raise ValueError\n"
                 "    show = lambda: level\n    return 1\n")
        self.assertIn(("<put back> if level < 3:", "never"), _sites(before, after))

    def test_what_the_witness_saw(self):
        with tempfile.TemporaryDirectory() as tmp:
            trees = [Path(tmp) / "a", Path(tmp) / "b"]
            for tree in trees:
                tree.mkdir()
            for wrote, told in (((), "not seen"), (("back0",), "ran"), (("back0", "broke0"), "broke"),
                                (("back1",), "not seen")):
                with self.subTest(wrote=wrote):
                    (trees[1] / strength._WITNESS).write_text("".join(f"m.py\t{w}\n" for w in wrote))
                    self.assertEqual(strength._how_it_ran(trees, "m.py", "0"), told)

    def test_the_first_five_are_named(self):
        self.assertEqual(strength._first_few(list("abcde")), "a, b, c, d, e")
        self.assertEqual(strength._first_few(list("abcdefg")), "a, b, c, d, e (+2 more)")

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

    def test_a_header_that_reads_an_import(self):
        # Gone with the header, the import goes back above it; under another
        # name, the file still has it.
        before = "from m import need as n\n\n\ndef f(u):\n    if n(u):\n        return 1\n    return 2\n"
        traded = before.replace("if n(u):", "while u.is_waiting:")
        self.assertEqual(_sites(before, traded), [("<put back> if n(u):", None)])
        gone = traded.replace("from m import need as n\n\n\n", "")
        self.assertEqual(_sites(before, gone), [("<put back> if n(u):", None)])

    def test_an_elif_goes_back_without_an_import_above_it(self):
        before = ("from m import need\n\n\ndef f(u):\n    if u:\n        return 1\n"
                  "    elif need(u):\n        return 2\n    return 3\n")
        after = "def f(u):\n    if u:\n        return 1\n    return 3\n"
        self.assertEqual(_target(before, after), [before.split("\n\n\n")[1]])

    def test_a_header_in_a_function_inside_another_reads_what_the_outer_one_sets(self):
        before = ("def outer(user):\n    level = user.level\n\n    def f(x):\n        if level < 3:\n"
                  "            raise ValueError\n        return x\n    return f\n")
        after = before.replace("if level < 3:", "while not isinstance(x, object):")
        self.assertEqual(_sites(before, after), [("<put back> if level < 3:", None)])
        renamed = after.replace("    level = user.level\n", "    rank = user.level\n")
        self.assertEqual(_sites(before, renamed)[-1], ("<put back> if level < 3:", "never"))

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
        for source in ("def (:\n", "if a: x = 1; \\\n y = 2; z = 3\n",  # read as other code, or none, when split
                       "if a:\n    if b: x = 1; \\\n    y = 2; z = 3\n"):
            with self.subTest(source=source):
                self.assertEqual(strength._one_per_line(source), source)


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
        self.assertEqual([m["exit_code"] for m in payload["mutation"]["mutants"] if m["kind"] == "removal"], [1])

    def test_a_removal_a_claim_checks_still_merges(self):
        code, payload = self._run(CLAMP, CLAMP.replace("    value = max(value, 0)\n", ""), BELOW)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual([result for _, result in _removals(payload)], ["killed"])


if __name__ == "__main__":
    unittest.main()
