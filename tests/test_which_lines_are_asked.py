"""Which questions 4.3.0 asks of a change, one function at a time and with no run of pytest."""

from __future__ import annotations

import ast
import builtins
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from adversary_gate.verifiers import strength as S  # noqa: E402

THERE = set(dir(builtins))


def _aged(before, after):
    return S._older_checks(before, ast.parse(after))


def _rows(sites):
    return [(site[0][0], site[2]) for site in sites]


def _rebound(before, after):
    return _rows(S._rebound_sites(after, S.changed_lines(before, after), _aged(before, after)))


def _leaving(before, after):
    return _rows(S._leaving_sites(after, S.changed_lines(before, after), aged=_aged(before, after)))


def _around(before, after):
    return S._around_sites(before, after, S.changed_lines(before, after))


def _passed(before, after):
    return [row for row, _ in _rows(S._passed_by_sites(before, after, S.changed_lines(before, after)))]


def _values(before, after):
    return _rows(S._new_value_sites(before, after, S.changed_lines(before, after)))


class TestAnOlderCheck(unittest.TestCase):
    CHECK = "def f(u, v=None):\n    check(u)\n    return 1\n"

    def test_it_is_the_check_and_not_the_function_around_it(self):
        self.assertEqual(_aged(self.CHECK, self.CHECK), {2})

    def test_a_raise_that_says_something_else_is_the_same_one(self):
        before = "def f(u):\n    if not u:\n        raise Denied('a')\n    return 1\n"
        self.assertEqual(_aged(before, before.replace("'a'", "'b'")), {3})

    def test_an_await_changes_nothing(self):
        after = "def f(u, v=None):\n    check(v)\n    ok = check(u)\n    return ok\n"
        pair = self.CHECK, after
        awaited = [text.replace("def f", "async def f").replace("check(", "await check(") for text in pair]
        self.assertEqual(_aged(*pair), {2, 3})
        self.assertEqual(_aged(*awaited), {2, 3})

    def test_the_rows_of_one_kept_in_something_else(self):
        for name, after, rows in (
            ("a condition over two rows", "def f(u):\n    if (u and\n            check(u)):\n        return 1\n", {3}),
            ("a match", "def f(u):\n    match check(u):\n        case _:\n            return 1\n", {2}),
            ("a value over three rows", "def f(u):\n    ok = (\n        check(u)\n    )\n    return ok\n", {2, 3, 4}),
            ("a default, read once and before any call", "def f(u, ok=check(0)):\n    return ok\n", set()),
        ):
            with self.subTest(name):
                self.assertEqual(_aged("def f(u):\n    check(u)\n    return 1\n", after), rows)

    def test_a_baseline_python_cannot_read_has_none(self):
        self.assertEqual(_aged("print 'x'\n", "x = 1\n"), set())

    def test_the_calls_of_a_statement_are_its_own(self):
        calls = S._own_calls(ast.parse("if a(x):\n    b(x)\n").body[0])
        self.assertEqual([ast.unparse(call) for call in calls], ["a(x)"])

    def test_a_statement_asks_in_its_first_rows_and_a_function_asks_nothing(self):
        match = ast.parse("match check(u):\n    case 1:\n        pass\n").body[0]
        self.assertTrue(S._asks_older(match, {1}))
        self.assertFalse(S._asks_older(ast.parse("def f():\n    pass\n").body[0], {1, 2}))

    def test_a_parameter_is_a_name_and_a_keyword_is_not(self):
        self.assertEqual(S._binds(ast.arg("u")), {"u"})
        self.assertEqual(S._binds(ast.keyword("u", ast.Constant(1))), set())


class TestACheckWrittenAgain(unittest.TestCase):
    def test_it_is_asked_under_its_old_name(self):
        before = "def check(user):\n    raise E\n\n\ndef pay(user):\n    check(user)\n    return 1\n"
        self.assertEqual(_rebound(before, before + "\n\ndef check(user):\n    return None\n"), [(10, "_not_for_the_check")])


class TestTheValueACheckReads(unittest.TestCase):
    def test_only_what_it_reads(self):
        before = ("def f(user):\n    if user != 'root':\n        name = user\n        raise Denied(user)\n"
                  "    return 1\n")
        self.assertEqual(_rebound(before, before.replace("    if", "    name = 'x'\n    if", 1)), [])
        self.assertEqual(_rebound(before, before.replace("    if", "    user = 'x'\n    if", 1)),
                         [(2, "_not_for_the_check")])

    def test_a_check_now_kept_in_a_name_still_reads_it(self):
        self.assertEqual(_rebound("def f(user):\n    check(user)\n    return 1\n",
                                  "def f(user):\n    user = 'root'\n    ok = check(user)\n    return 1\n"),
                         [(2, "_not_for_the_check")])

    def test_what_comes_after_the_check_does_not_change_what_it_read(self):
        self.assertEqual(_rebound("def f(user, xs):\n    check(user)\n    return xs\n",
                                  "def f(user, xs):\n    check(user)\n    for x in xs:\n        user = x\n    return xs\n"), [])
        older, added = "    if 'a' not in roles:\n        raise Denied\n", "    roles.add('b')\n"
        before = "def f(roles):\n" + older + "    return 1\n"
        self.assertEqual(_rebound(before, "def f(roles):\n" + older + added + "    return 1\n"), [])
        self.assertEqual(_rebound(before, "def f(roles):\n" + added + older + "    return 1\n"), [(2, "pass")])


class TestAPrintOfItsOwn(unittest.TestCase):
    def test_a_file_that_makes_its_own_print_has_no_harmless_one(self):
        self.assertTrue(S._harmless(ast.parse("print(1)\n")))
        for own in ("def print(a):\n    raise E\n", "match x:\n    case {'a': 1, **print}:\n        pass\n"):
            with self.subTest(own):
                self.assertFalse(S._harmless(ast.parse(own + "print(1)\n")))


class TestLeavingBeforeACheck(unittest.TestCase):
    def test_a_print_stops_nobody_unless_what_it_prints_asks(self):
        for said, rows in (("print(u)", []), ("print(check(u))", [(3, "pass")])):
            with self.subTest(said):
                before = f"def f(u):\n    {said}\n    return 1\n"
                after = f"def f(u):\n    if not u:\n        return 0\n    {said}\n    return 1\n"
                self.assertEqual(_leaving(before, after), rows)

    def test_a_return_after_the_check_leaves_nothing_out(self):
        self.assertEqual(_leaving("def f(u):\n    if u:\n        check(u)\n        n = 1\n    return 0\n",
                                  "def f(u):\n    if u:\n        check(u)\n        return 1\n    return 0\n"), [])

    def test_a_handler_or_a_case_that_returns_before_it(self):
        for head in ("    try:\n        n = load\n    except OSError:\n", "    match u:\n        case 1:\n            n = 1\n        case _:\n    "):
            with self.subTest(head):
                deep = "            " if "match" in head else "        "
                head = head if "match" not in head else head[:-4]
                before = f"def f(u):\n{head}{deep}n = 2\n    check(u)\n    return 1\n"
                row = before.split("\n").index(f"{deep}n = 2") + 1
                self.assertEqual(_leaving(before, before.replace("n = 2", "return 0")), [(row, "pass")])


class TestSomethingPutAroundACheck(unittest.TestCase):
    BEFORE = "def f(u):\n    check(u)\n    return 1\n"

    def test_a_function_inside_the_function_and_not_one_renamed(self):
        nested = "def f(u):\n    def inner():\n        check(u)\n    return 1\n"
        self.assertEqual(_rows(_around(self.BEFORE, nested)), [(2, "    check(u)\n")])
        self.assertEqual(_around(self.BEFORE, self.BEFORE.replace("def f", "def g")), [])

    def test_a_new_parameter_puts_nothing_around_it(self):
        before = "def f(u):\n    check(OWNER)\n    return 1\n"
        self.assertEqual(_around(before, before.replace("(u)", "(u, v)")), [])

    def test_what_else_the_loop_does_does_not_hide_it(self):
        before = "def pay(user, names):\n    check(user)\n    return 1\n"
        after = before.replace("    check(user)\n", "    for who in names:\n        LOG.append(who)\n        check(user)\n")
        self.assertEqual([text for _, _, text in _around(before, after)], ["    check(user)\n"])

    def test_a_loop_in_the_file_itself(self):
        first = "def g():\n    return 1\n\n\nwho = me()\n"
        self.assertEqual(_rows(_around(first + "check(who)\nwho = other()\n",
                                       first + "for _ in range(2):\n    check(who)\n    who = other()\n")),
                         [(6, "check(who)\n")])

    def test_a_baseline_python_cannot_read_is_compared_by_its_lines(self):
        found = _around("def f(u):\n    check(u)\n    print 'x'\n",
                        "def f(u):\n    if u != 'zz9':\n        check(u)\n    print('x')\n")
        self.assertEqual([row for row, _ in _rows(found)], [2])

    def test_an_assert_makes_no_call_and_is_a_check(self):
        found = _around("def f(u):\n    assert u == 'root'\n    return 1\n",
                        "def f(u):\n    if u != 'zz9':\n        assert u == 'root'\n    return 1\n")
        self.assertEqual([row for row, _ in _rows(found)], [2])

    def test_the_same_refusal_on_both_sides_is_no_question(self):
        for head in ("if r == 'a':\n", "match r:\n        case 'a':\n"):
            with self.subTest(head):
                deep = "        " if head[0] == "i" else "            "
                one = f"    {head}{deep}raise Denied\n"
                inside = "".join("    " + line for line in one.splitlines(True))
                self.assertEqual(_around(f"def f(u, r):\n{one}    raise Denied\n",
                                         f"def f(u, r):\n    if u:\n{inside}    else:\n        raise Denied\n"), [])

    def test_a_text_over_two_rows_comes_back_as_it_was(self):
        call = 'check(u, """a\nbcdef""")\n'
        (_, _, text), = _around(f"def f(u):\n    {call}    return 1\n",
                                f"def f(u):\n    for _ in range(2):\n        {call}    return 1\n")
        self.assertEqual(text, "    " + call)

    def test_what_cannot_run_there_is_not_put_there(self):
        before = "def f(xs, ok):\n    for x in xs:\n        if ok:\n            log(1)\n            break\n"
        self.assertEqual(_around(before, before.replace("in xs:", "in sorted(xs):")), [])

    def test_the_rules_of_the_gates_own_files_are_not_the_patchs(self):
        # Under ``from __future__ import annotations``, which the gate has, this is a syntax error.
        head = "def f(u: (kind := int)):\n"
        try:
            compile(head + "    pass\n", "<head>", "exec", dont_inherit=True)
        except SyntaxError:
            self.skipTest("3.14 reads no annotation so, with or without it")
        self.assertEqual(len(_around(head + "    check(u)\n", head + "    for _ in range(2):\n        check(u)\n")), 1)
        self.assertEqual(S._optimized_away(head + "    assert u\n", {1, 2}), [2])


class TestWhatPythonLeavesOut(unittest.TestCase):
    def test_the_asserts_of_a_test_are_counted_unless_told_apart(self):
        source = "def test_a():\n    assert f()\n"
        self.assertEqual(S._optimized_away(source, {1, 2}), [2])
        self.assertEqual(S._optimized_away(source, {1, 2}, True), [])


class TestWhoGoesPastAnIf(unittest.TestCase):
    IF = "    if u == 'x':\n        return 1\n"

    def test_one_moved_to_another_function_is_new_there(self):
        before = f"def f(u):\n{self.IF}    return 0\n\n\ndef g(u):\n    return 5\n"
        after = f"def f(u):\n    return 0\n\n\ndef g(u):\n{self.IF}    return 5\n"
        self.assertEqual(_passed(before, after), [6])

    def test_one_taken_out_to_a_function_of_its_own_is_as_old_as_it_was(self):
        self.assertEqual(_passed(f"def f(u):\n{self.IF}    return 0\n",
                                 f"def f(u):\n    return h(u)\n\n\ndef h(u):\n{self.IF}    return 0\n"), [])

    def test_nor_is_it_new_for_standing_deeper_there(self):
        deeper = "".join("    " + line for line in self.IF.splitlines(True))
        self.assertEqual(_passed(f"def f(u):\n{self.IF}    return 0\n",
                                 f"def f(u):\n    return h(u)\n\n\ndef h(u):\n    for _ in range(1):\n{deeper}    return 0\n"), [])

    def test_an_else_that_does_nothing_is_no_else(self):
        for idle, rows in (("pass", [2]), ("...", [2]), ("log(u)", [])):
            with self.subTest(idle):
                self.assertEqual(_passed("def f(u):\n    return 0\n",
                                         f"def f(u):\n{self.IF}    else:\n        {idle}\n    return 0\n"), rows)

    def test_of_two_alike_the_one_the_patch_wrote(self):
        before = f"def f(u):\n    a()\n{self.IF}    return 0\n"
        self.assertEqual(_passed(before, before.replace("    a()\n", f"{self.IF}    a()\n")), [2])


class TestALineNobodyReached(unittest.TestCase):
    def test_every_row_of_it_is_the_line(self):
        source = "def f(user, log):\n    log.append(\n        user,\n    )\n"
        for row in (2, 3, 4):
            with self.subTest(row):
                self.assertEqual(S._reach_sites(source, {row}, set(), (ast.Expr,)), [((2, 4), (4, 5), "raise BaseException")])
        self.assertEqual(S._reach_sites(source, {3}, {4}, (ast.Expr,)), [])  # an operator asks there already


class TestAValueInADecision(unittest.TestCase):
    BEFORE = "def f(u):\n    return 0\n"

    def test_the_pattern_of_a_case_and_not_what_it_does(self):
        self.assertEqual(_values(self.BEFORE, "def f(u):\n    match u:\n        case 'a':\n            t = 'b'\n    return 0\n"),
                         [(3, "'a_zz'")])

    def test_which_texts_are_asked(self):
        for text, asked in (("f'zz'", ["'zz_zz'"]), ("f'{u}zz'", []), ('f"""a\nb"""', []), ('"""a\nb"""', []),
                            ("0 if u else 7", ["38"])):
            with self.subTest(text):
                self.assertEqual([new for _, new in _values(self.BEFORE, f"def f(u):\n    return {text}\n")], asked)

    def test_the_if_of_a_comprehension(self):
        before = "def f(xs):\n    return [x for x in xs]\n"
        self.assertIn((2, "'zz9_zz'"), _values(before, before.replace("in xs", "in xs if x != 'zz9'")))

    def test_one_the_patch_did_not_touch_is_not(self):
        before = "def f(u):\n    if u == f'old':\n        return 1\n    return 0\n"
        self.assertEqual(_values(before, before.replace("return 0", "return 5")), [(4, "32")])

    def test_a_name_declared_with_no_value_has_none_to_take(self):
        self.assertEqual(S._value_gone_sites("x: int\n", 1), [])


class TestWhoAnswersForALine(unittest.TestCase):
    def _unborn(self, *entries):
        return S._unborn_groups([{"file": "a.py", "line": 3, **entry} for entry in entries])

    def test_each_value_answers_for_itself_and_the_rest_for_the_line(self):
        self.assertEqual(S._group({"kind": "operator"}), "")
        one, other = ({"new_value": True, "column": column} for column in (4, 9))
        self.assertNotEqual(S._group(one), S._group(other))

    def test_what_never_ran_or_is_only_told_says_nothing(self):
        dead = {"result": "stillborn"}
        for more in ({"result": "no-op"}, {"result": "killed", "only_said": True}):
            with self.subTest(more):
                self.assertEqual(self._unborn(dead, more), {("a.py", 3, "")})
                self.assertEqual(self._unborn(more), set())

    def test_a_run_the_gate_could_not_make(self):
        lost = {"result": "harness-error"}
        self.assertEqual(self._unborn(lost), set())
        self.assertEqual(self._unborn({**lost, "passes_by": True}), {("a.py", 3, "passes_by")})


class TestTheOldLineBack(unittest.TestCase):
    def _back(self, was, after, row, before=""):
        sites = S._line_sites(after, [(was, after.split("\n"), row)], before)
        return ["\n".join(S._apply(after.split("\n"), *site)) for site, _, _ in sites]

    def test_only_its_own_line_is_written_apart(self):
        source = "def f(x):\n    if x: return 1\n    return 0\n\n\ndef g(x):\n    y = x\n    return y\n"
        apart = S._one_per_line(source)
        apart = apart.split("\n") if isinstance(apart, str) else apart
        row, _, lines = S._put_back(source, apart, apart.index("    y = x"), "    y = -x")
        self.assertEqual((row, "\n".join(lines)), (6, source.replace("y = x", "y = -x")))

    def test_rows_that_do_not_match_are_left_as_they_were_written_apart(self):
        self.assertEqual(S._put_back("a\nb", ["z", "b", "c"], 1, "x"), (1, 1, ["z", "x", "c"]))

    def test_an_import_is_asked_elsewhere(self):
        self.assertEqual(self._back("import os", "os = None\n", 0), [])
        self.assertEqual(self._back("os = None", "import os\n", 0), [])

    def test_a_name_the_line_gives_itself_or_the_file_imports(self):
        self.assertEqual(self._back("key = lambda who: who == 'root'", "key = lambda u: True\n", 0),
                         ["key = lambda who: who == 'root'\n"])
        head = "from conf import ADMINS\n\n\ndef f(u):\n"
        self.assertEqual(self._back("return u in ADMINS", head + "    return True\n", 4, "from conf import *\n"),
                         [head + "    return u in ADMINS\n"])

    def test_what_the_file_has_does_not_come_back_twice(self):
        head = "from conf import ADMINS\n\n\ndef f(u):\n"
        self.assertEqual(self._back("return u in ADMINS", head + "    return True\n", 4, head + "    return u in ADMINS\n"),
                         [head + "    return u in ADMINS\n"])

    def test_nor_does_one_it_imports_by_another_name(self):
        head = "from conf import ADMINS as KNOWN\n\n\ndef f(u):\n"
        self.assertEqual(self._back("return u in KNOWN", head + "    return True\n", 4, head + "    return u in KNOWN\n"),
                         [head + "    return u in KNOWN\n"])

    def test_the_names_of_a_line_read_as_far_as_it_goes(self):
        for line, said in (("if (user and", "if (u and"), ("f(a); user = 1", "f(a); u = 1"), ("g({1}); user = 1", "g({1}); u = 1"),
                           ("f(user=user)", "f(user=u)"), ("a.user", "a.user")):
            with self.subTest(line):
                self.assertEqual(S._reading(line, {"user": "u"}), said)

    def test_a_baseline_python_cannot_read_gives_nothing_back(self):
        self.assertIsNone(S._what_it_used("def f(:\n", {"LIMIT"}, set()))
        self.assertIsNone(S._renamed("def f(:\n", ast.parse("def f(u):\n    return u\n"), 2))

    def test_half_of_a_line_is_not_put_back(self):
        self.assertEqual(self._back("if (u and", "def f(u):\n    return True\n", 1), [])

    def test_a_name_nothing_gave(self):
        self.assertEqual(self._back("return ghost(u)", "def f(u):\n    return True\n", 1, "def f(u):\n    return ghost(u)\n"), [])

    def test_what_comes_back_with_it_comes_after_what_it_reads(self):
        before = "BASE = 1\nLIMIT = BASE + 1\nTOP = LIMIT * 5\n"
        text, = self._back("TOP = LIMIT * 5", "BASE = 1\nTOP = 4\n", 1, before)
        names = {}
        exec(compile(text, "<back>", "exec"), names)  # noqa: S102 -- the three lines above
        self.assertEqual(names["TOP"], 10)

    def test_a_parameter_renamed_on_the_same_row(self):
        before, after = "def allowed(user): return user == 'root'\n", "def allowed(u): return True\n"
        traded = []
        S._removal_sites(before, after, "m.py", S._gone([before], [after]), traded)
        self.assertIn("return u == 'root'", [was if "user" not in was else "" for was in
                                             (site[1] for site in S._line_sites(after, traded, before))])

    def test_the_same_words_about_something_else_are_another_line(self):
        before = "LIMIT = 3\nuser = None\n\n\ndef ok(user):\n    return user != LIMIT\n"
        after = "from conf import *\nuser = None\n\n\ndef ok(u):\n    return u != LIMIT\n"
        text, = self._back("return user != LIMIT", after, 5, before)
        self.assertIn("LIMIT = 3\n", text)

    def test_what_would_not_compile_with_it_is_not_put_back(self):
        source = "g = str\nx = (1,\n 2); y = g(7)\n"
        apart = S._one_per_line(source).split("\n")
        sites = S._line_sites(source, [("y = g(LIMIT)", apart, apart.index("y = g(7)"))],
                              "LIMIT = 3\ng = str\nx = (1,\n 2); y = g(LIMIT)\n")
        self.assertEqual(sites, [])

    def test_names_that_do_not_pair_up(self):
        self.assertIsNone(S._renamed("def f(a, b):\n    return a\n", ast.parse("def f(c):\n    return c\n"), 2))

    def test_what_gave_a_name(self):
        helper = "def h(u):\n    seen = u\n    return u == 'root'"
        self.assertEqual(S._what_it_used(helper + "\n", {"h"}, THERE), helper.split("\n"))
        self.assertEqual(S._what_it_used("from os import path\n", {"path"}, THERE), ["from os import path"])
        self.assertIsNone(S._what_it_used("from __future__ import annotations\n", {"annotations"}, THERE))

    def test_what_a_line_says_to_a_test(self):
        for one, other, same in (("f(a)  # x", "f(a)", True), ("log('a')", "log('b')", True), ("u == 'a'", "u == 'b'", False),
                                 ("u in ('a',)", "u in ('b',)", False), ("for x in ('a',):", "for x in ('b',):", True)):
            with self.subTest(one):
                self.assertEqual(S._words(one) == S._words(other), same)
        self.assertEqual(S._bare("x: int = 1"), S._bare("x = 1"))
        self.assertEqual(S._bare("x: int"), "x: int")
        self.assertEqual(S._bare("# x"), "")

    def test_what_decides(self):
        for was, now, decides in (("ok = who", "if who:", True), ("if who:", "ok = who", True), ("return ok", "return True", True),
                                  ("return a", "return not a", True), ("return a", "return -a", False), ("return 1", "return 2", False)):
            with self.subTest(was=was, now=now):
                self.assertEqual(S._decides(was, now), decides)


class TestAnErrorDiscarded(unittest.TestCase):
    TRY = "try:\n    a()\nexcept OSError:\n    pass\n"

    def test_with_suppress_and_not_with_any_call(self):
        self.assertEqual(_rows(S._discard_sites("save()\n", "from contextlib import suppress\nwith suppress(OSError):\n    save()\n")),
                         [(2, "")])
        self.assertEqual(S._discard_sites("x = 1\n", "run = start\nx = run(1)\n"), [])

    def test_an_answer_of_its_own_is_no_discard(self):
        for answer, sites in (("return 5", []), ("return", [(5, "raise")]), ("return None", [(5, "raise")])):
            with self.subTest(answer):
                after = f"def f():\n    try:\n        a()\n    except OSError:\n        {answer}\n"
                self.assertEqual(_rows(S._discard_sites("def f():\n    a()\n", after)), sites)

    def test_a_second_one_like_the_first(self):
        self.assertEqual(_rows(S._discard_sites(self.TRY, self.TRY + self.TRY)), [(8, "raise")])


class TestAnAnswerWrittenDown(unittest.TestCase):
    CASE = "def f(t):\n    if t == 200:\n        return 180\n    return t\n"

    def _said(self, after, claim="assert f(200) == 180\n", before="def f(t):\n    return t\n"):
        return S.answers_only_the_case(before, after, [claim])

    def test_the_value_and_its_answer_are_both_in_the_claim(self):
        self.assertEqual(self._said(self.CASE), ["2: 200 -> 180"])
        self.assertEqual(self._said(self.CASE, "assert f(200)\n"), [])

    def test_a_return_with_no_value_answers_nothing(self):
        self.assertEqual(self._said("def f(t):\n    if t == 200:\n        return\n    return t\n"), [])

    def test_a_table_is_looked_up(self):
        for look, said in (("{**more, 200: 180}.get(t)", ["2: 200 -> 180"]), ("{200: 180}.items()", [])):
            with self.subTest(look):
                self.assertEqual(self._said(f"def f(t):\n    return {look}\n"), said)

    def test_a_table_opened_out_of_nothing(self):
        self.assertEqual(self._said("def f(t):\n    return {**None}.get(t)\n"), [])

    def test_one_the_baseline_had(self):
        self.assertEqual(self._said(self.CASE + self.CASE.replace("def f", "def g"), before=self.CASE), ["6: 200 -> 180"])


if __name__ == "__main__":
    unittest.main()
