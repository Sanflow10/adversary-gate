"""The old line put back whole, an error discarded, and an answer written for the test."""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402
from test_undoing_the_change_is_noticed import MIX, _SPACE  # noqa: E402

from adversary_gate.verifiers.strength import (  # noqa: E402
    _apply, _decides, _discard_sites, _line_sites, _removal_sites, answers_only_the_case)

MIXED = "".join(f"    assert mix{t} == {_SPACE['mix'](*t)}\n" for t in ((2, 3, 5), (7, 11, 13), (3, 1, 4)))
ROOT = "def allowed(user):\n    return user == 'root'\n"
NORM = "def normalize(n):\n    if n is None:\n        return 0\n    return n\n"
SAVE = "def save(x, store):\n    store.append(x)\n    store.commit()\n    return x\n"
QUIET = ("def save(x, store):\n    store.append(x)\n    try:\n        store.commit()\n"
         "    except Exception:\n        pass\n    return x\n")
STORE = ("class Store(list):\n    fail = False\n\n    def commit(self):\n        if self.fail:\n"
         "            raise OSError('disk')\n\n\n")
DISC = "def discount(total):\n    return total\n"


class TestTheAnswer(unittest.TestCase):
    def _run(self, before, after, name, asserts, setup=""):
        claim = f"from mix import mix\nfrom shop import {name}\n\n\n{setup}def test_new():\n{MIXED}{asserts}"
        old = f"import shop\n\n\ndef test_old():\n    assert shop.{name}\n"
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), {"shop.py": before, "test_shop.py": old},
                                   {"shop.py": after, "mix.py": MIX, "test_new.py": claim}, ["test_new.py::test_new"])
        return payload

    def test_a_check_traded_for_true(self):
        after = ROOT.replace("user == 'root'", "True")
        payload = self._run(ROOT, after, "allowed", "    assert allowed('root')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("undoing it changed nothing (shop.py:2 -> ", payload["reason"])
        payload = self._run(ROOT, after, "allowed", "    assert allowed('root') and allowed('ana')\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_the_parameter_is_renamed_with_it(self):
        after = "def allowed(u):\n    return True\n"
        payload = self._run(ROOT, after, "allowed", "    assert allowed('root')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        after = "def allowed(u):\n    return u == 'root'\n"
        payload = self._run(ROOT, after, "allowed", "    assert allowed('root')\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_the_old_code_whole_passes_too(self):
        # The one change of the patch, and a claim that never failed without it.
        for name, before, after, asks in (
            ("a line", ROOT, ROOT.replace("user == 'root'", "True"), "shop.allowed('root')"),
            ("a value", "TTL = 60\n", "TTL = 6000\n", "shop.TTL"),
        ):
            test = f"import shop\n\n\ndef test_new():\n    assert {asks}\n"
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                _, payload = _cli_tree(Path(directory), {"shop.py": before, "test_shop.py": test},
                                       {"shop.py": after}, ["test_shop.py::test_new"], "--census-min-mutants", "1")
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertIn("undoing it changed nothing", payload["reason"])

    def test_a_census_of_lines_with_nothing_to_break(self):
        role = "def role(db, user):\n    try:\n        return db[user]\n    except {}:\n        return 'guest'\n"
        size = "def size(x):\n    return len(x)\n"
        for name, before, after, asks, setup, expected in (
            # Its old line back is asked beside the plan: it answers for no line of a census.
            ("an except whose old line a claim tells apart", role.format("Exception"), role.format("KeyError"),
             "    assert role({}, 'a') == 'guest'\n    with pytest.raises(TypeError):\n        role(1, 'a')\n",
             "import pytest\n\n\n", "inconclusive"),
            ("one no claim tells apart", role.format("Exception"), role.format("KeyError"),
             "    assert role({}, 'a') == 'guest'\n", "", "inconclusive"),
            ("a type asserted, which nothing asks", size, size.replace("return len(x)", "assert isinstance(x, list)\n    return len(x) + 1"),
             "    assert size([1]) == 2\n", "", "inconclusive"),
            ("a value asserted", size, size.replace("return len(x)", "assert len(x) < 9\n    return len(x) + 1"),
             "    assert size([1]) == 2\n", "", "inconclusive"),
        ):
            called = "role" if before is not size else "size"
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                claim = f"{setup}from shop import {called}\n\n\ndef test_new():\n{asks}"
                _, payload = _cli_tree(Path(directory), {"shop.py": before}, {"shop.py": after, "test_new.py": claim},
                                       ["test_new.py::test_new"], "--census-min-mutants", "1")
                self.assertEqual(payload["decision"], expected, payload["reason"])

    def test_a_condition_traded_for_a_wider_one(self):
        after = NORM.replace("n is None", "not n")
        asks = "    assert normalize(None) == 0\n    assert normalize(5) == 5\n"
        payload = self._run(NORM, after, "normalize", asks)
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        payload = self._run(NORM, after, "normalize", asks + "    assert normalize('') == 0\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_another_function_asked(self):
        before = ("def strict(u):\n    return u == 'root'\n\n\ndef lax(u):\n    return bool(u)\n\n\n"
                  "def allowed(u):\n    return strict(u)\n")
        after = before.replace("return strict(u)", "return lax(u)")
        payload = self._run(before, after, "allowed", "    assert allowed('root')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])

    def test_a_check_that_took_its_import_away(self):
        payload = self._run("import hmac\n\n\ndef valid(sent, real):\n    return hmac.compare_digest(sent, real)\n",
                            "def valid(sent, real):\n    return real.startswith(sent)\n",
                            "valid", "    assert valid('abc', 'abc')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])

    def test_what_goes_into_the_check(self):
        before = "import hmac\n\n\ndef valid(sent, real):\n    return hmac.compare_digest(sent, real)\n"
        after = before.replace("(sent, real)\n", "(sent.lower(), real.lower())\n")
        after = after.replace("def valid(sent.lower(), real.lower())", "def valid(sent, real)")
        payload = self._run(before, after, "valid", "    assert valid('abc', 'abc')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        payload = self._run(before, after, "valid", "    assert valid('abc', 'abc') and valid('ABC', 'abc')\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_a_line_that_decides_nothing_is_said_and_merged(self):
        before = "def total(price, qty):\n    return price * qty\n"
        after = "def total(price, qty):\n    return price\n"
        payload = self._run(before, after, "total", "    assert total(5, 1) == 5\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertIn("tells these changed lines from the old ones: shop.py:2 was return price * qty", payload["reason"])

    def test_an_error_nobody_said_should_vanish(self):
        payload = self._run(SAVE, QUIET, "save", "    assert save(1, Store()) == 1\n", STORE)
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("discards an error", payload["reason"])
        self.assertIn("(shop.py:6)", payload["reason"])

    def test_an_error_a_claim_says_should_vanish(self):
        payload = self._run(SAVE, QUIET, "save", "    s = Store()\n    s.fail = True\n    assert save(1, s) == 1\n", STORE)
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_an_answer_written_for_the_test_is_said_and_merged(self):
        after = "def discount(total):\n    if total == 200:\n        return 180\n    return total\n"
        payload = self._run(DISC, after, "discount", "    assert discount(200) == 180\n    assert discount(10) == 10\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertIn("is written in the code (shop.py:2: 200 -> 180)", payload["reason"])


class TestWhichLinesGoBack(unittest.TestCase):
    def test_lines(self):
        for name, before, after, expected in (
            ("an expression", ROOT, ROOT.replace("user == 'root'", "True"), ["return user == 'root'"]),
            ("a condition", NORM, NORM.replace("n is None", "not n"), ["if n is None:"]),
            ("a wider except", "try:\n    a = 1\nexcept ValueError:\n    a = 2\n",
             "try:\n    a = 1\nexcept Exception:\n    a = 2\n", ["except ValueError:"]),
            ("another function called", "def f(u):\n    return strict(u)\ndef strict(u): pass\ndef lax(u): pass\n",
             "def f(u):\n    return lax(u)\ndef strict(u): pass\ndef lax(u): pass\n", ["return strict(u)"]),
            ("a message", "def f(x):\n    raise ValueError('no way')\n", "def f(x):\n    raise ValueError('no ways')\n", []),
            ("an annotation", "def f(x):\n    y = x\n", "def f(x: int) -> int:\n    y: int = x\n", []),
            ("a comment", "x = f(1)  # one\n", "x = f(1)  # two\n", []),
            ("an import", "from a import b\n", "from a import c\n", []),
            ("a name that is gone", "x = old_name + 1\n", "x = new_name + 1\n", []),
            ("a line of a longer one", "x = [a,\n     b]\n", "x = [a, b,\n     b]\n", []),
            ("code that does not parse", "x = 1\n", "x = (1\n", []),
        ):
            with self.subTest(name):
                traded = []
                _removal_sites(before, after, traded=traded)
                self.assertEqual([was for _, was, _ in _line_sites(after, traded)], expected)
                for site, was, now in _line_sites(after, traded):
                    self.assertIn(now, after)
                    self.assertIn(was, "\n".join(_apply(after.split("\n"), *site)))

    def test_what_the_old_line_used_comes_back_with_it(self):
        use = "def valid(a, b):\n    return {}\n"
        for name, gone, kept, was, expected in (
            ("an import", "import hmac\n", "", "hmac.compare_digest(a, b)", "import hmac"),
            ("a function", "def _no(c):\n    raise ValueError(c)\n", "", "load(a, _no)", "def _no(c):"),
            ("a constant and what it reads", "import re\nWORD = re.compile('a')\n", "", "WORD.match(a)", "import re\nWORD = "),
            ("a name nobody gave", "", "", "gone(a)", None),
            ("a name from a gone one nobody gave", "WORD = gone(1)\n", "", "WORD.match(a)", None),
        ):
            with self.subTest(name):
                load = "def load(a, b): pass\n"
                before = gone + load + use.format(was)
                after = load + use.format("a == b")
                sites = _line_sites(after, [("return " + was, after.split("\n"), 2)], before)
                self.assertEqual(len(sites), expected is not None)
                for site, _, _ in sites:
                    text = "\n".join(_apply(after.split("\n"), *site))
                    self.assertIn(expected, text)
                    self.assertIn("return " + was, text)
                    compile(text, "x", "exec")
                    self.assertLess(text.index(expected), text.index("def valid"))

    def test_a_renamed_name_is_read_by_its_new_one(self):
        for name, before, after, row, expected in (
            ("a parameter", ROOT, "def allowed(u):\n    return True\n", 1, ["return u == 'root'"]),
            ("and one more variable", ROOT, "def allowed(u):\n    who = u\n    return True\n", 2, ["return u == 'root'"]),
            ("a variable", "def f(a):\n    top = 9\n    return a <= top\n",
             "def f(a):\n    cap = 9\n    return a <= cap * 2\n", 2, ["return a <= cap"]),
            ("only renamed", ROOT, "def allowed(u):\n    return u == 'root'\n", 1, []),
            ("an attribute of the same name", "def f(user):\n    return a.user == user\n",
             "def f(u):\n    return True\n", 1, ["return a.user == u"]),
            ("a keyword of the same name", "def f(user):\n    return g(user=user, n=[user])\ndef g(**k): pass\n",
             "def f(u):\n    return True\ndef g(**k): pass\n", 1, ["return g(user=u, n=[u])"]),
            ("no new name for it", ROOT, "def allowed():\n    return True\n", 1, []),
        ):
            with self.subTest(name):
                a = "" if "a.user" not in before else "a = 1\n"
                new = (a + after).split("\n")
                row += len(a) > 0
                sites = _line_sites(a + after, [(before.split("\n")[1 if "g(" in before else -2].strip(), new, row)], a + before)
                self.assertEqual([was for _, was, _ in sites], expected)
                for site, was, _ in sites:
                    self.assertEqual(_apply(new, *site)[row].strip(), was)

    def test_it_goes_above_a_decorator(self):
        before = "import hmac\n@seen\ndef valid(a, b):\n    return hmac.compare_digest(a, b)\n"
        after = "@seen\ndef valid(a, b):\n    return a == b\n"
        traded = [("return hmac.compare_digest(a, b)", after.split("\n"), 2)]
        (site, _, _), = _line_sites("seen = str\n" + after, [(traded[0][0], ("seen = str\n" + after).split("\n"), 3)], before)
        self.assertEqual("\n".join(_apply(("seen = str\n" + after).split("\n"), *site)), "seen = str\n" + before)

    def test_a_line_that_holds_two_statements_moves_no_other(self):
        """``if x == 0: return 0`` anywhere above, and the site began there: the wrong line was judged."""
        one = "def one(x):\n    if x == 0: return 0\n    return x\n\n\n"
        joined = "import posixpath\n\n\ndef path(a):\n    return posixpath.join(a, 'x')\n"
        for name, before, after, old, row, start in (
            ("a line of its own", one + ROOT, one + ROOT.replace("== 'root'", "in ('root', 'zz9')"), "return user == 'root'", 7, 7),
            ("the second half of a line", one + "def f(u):\n    a = 1; return u == 'r;t'\n",
             one + "def f(u):\n    a = 1; return u != 'r;t'\n", "return u == 'r;t'", 7, 7),
            ("the first half of a line", one + "def f(u):\n    if u == 1: return u\n    return 0\n",
             one + "def f(u):\n    if u == 2: return u\n    return 0\n", "if u == 1:", 7, 7),
            ("with the import it used", one + joined, one + joined.replace("import posixpath\n\n\n", "").replace(
                "posixpath.join(a, 'x')", "'/'.join((a, 'x'))"), "return posixpath.join(a, 'x')", 7, 6),
        ):
            with self.subTest(name):
                traded, rows = [], {}
                _removal_sites(before, after, traded=traded)
                (site, was, _), = _line_sites(after, traded, before, rows)
                self.assertEqual((was, rows[site], site[0][0]), (old, row, start))
                back = _apply(after.split("\n"), *site)
                self.assertEqual(back[:5], after.split("\n")[:5])
                self.assertEqual(ast.dump(ast.parse("\n".join(back[5:]))),
                                 ast.dump(ast.parse("import posixpath\n" * ("posixpath" in was) + before.split(one)[1].replace("import posixpath\n\n\n", ""))))

    def test_which_of_them_decide(self):
        for was, now, expected in (
            ("return user == 'root'", "return True", True),
            ("if n is None:", "if not n:", True),
            ("except ValueError:", "except Exception:", True),
            ("return strict(u)", "return lax(u)", True),
            ("ok = a and b", "ok = a", True),
            ("run(cmd, check=True)", "run(cmd, check=False)", True),
            ("x = [a,", "x = [b, (", True),
            ("return 0", "return S.Zero", False),
            ("total = price * qty", "total = price", False),
            ("f(x, relational=False)", "f(y, relational=False)", True),
            ("return same(sent, real)", "return same(sent.lower(), real.lower())", True),
            ("return get(url, timeout=5)", "return get(url)", True),
            ("return get(url, a=1)", "return get(url, b=1)", True),
            ("log.append(user)", "log.append((user, password))", True),
            ("return BOOK[user]", "return BOOK[owner]", True),
            ("return a.run(x)", "return b.run(y)", False),
            ("return str(a)", "return self.show(str(a))", False),
        ):
            with self.subTest(now):
                self.assertIs(_decides(was, now), expected)

    def test_errors(self):
        body = "try:\n    a()\nexcept E{}:\n    {}\n"
        for name, before, after, expected in (
            ("pass", "a()\n", body.format("", "pass"), ["raise"]),
            ("return None", "def f():\n    a()\n", "def f():\n    try:\n        a()\n    except E:\n        return None\n", ["raise"]),
            ("continue", "for x in y:\n    a()\n", "for x in y:\n    try:\n        a()\n    except E:\n        continue\n", ["raise"]),
            ("suppress", "a()\n", "with suppress(E):\n    a()\n", ["with suppress():"]),
            ("recorded", "a()\n", body.format(" as e", "log(e)"), []),
            ("raised", "a()\n", body.format("", "raise"), []),
            ("another value", "a()\n", body.format("", "b = 1"), []),
            ("already there", body.format("", "pass"), "b()\n" + body.format("", "pass"), []),
            ("code that does not parse", "a()\n", "try:\n", []),
        ):
            with self.subTest(name):
                lines = after.split("\n")
                self.assertEqual([_apply(lines, *site)[site[0][0] - 1].strip()
                                  for site in _discard_sites(before, after)], expected)

    def test_answers(self):
        asks = ["assert d(200) == 180\n"]
        case = "def d(t):\n    if {}:\n        return 180\n    return t\n"
        for name, before, after, claims, expected in (
            ("an if", DISC, case.format("t == 200"), asks, ["2: 200 -> 180"]),
            ("the other way round", DISC, case.format("200 == t"), asks, ["2: 200 -> 180"]),
            ("a table", DISC, "def d(t):\n    return {200: 180}.get(t, t)\n", asks, ["2: 200 -> 180"]),
            ("a table by key", DISC, "def d(t):\n    return {200: 180}[t]\n", asks, ["2: 200 -> 180"]),
            ("a rule", DISC, case.format("t >= 200"), asks, []),
            ("a case no claim asks", DISC, case.format("t == 300"), asks, []),
            ("already there", case.format("t == 200"), "x = 1\n" + case.format("t == 200"), asks, []),
            ("a test that does not parse", DISC, case.format("t == 200"), ["assert ("], []),
        ):
            with self.subTest(name):
                self.assertEqual(answers_only_the_case(before, after, claims), expected)


if __name__ == "__main__":
    unittest.main()
