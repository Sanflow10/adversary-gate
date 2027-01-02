"""A survivor that undoes what the patch changed is not paid for by other kills (4.2.0)."""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402

from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402
from adversary_gate.verifiers import strength  # noqa: E402
from adversary_gate.verifiers.strength import (  # noqa: E402
    _apply, _defined_as, _gives_back, _import_sites, _line_before, _module_file, _read_by_the_product, _shape,
    _undoes, _value_sites, changed_foreign_source_files, measure_mutation_score)

SHIP = "def ship(x, y=5):\n    if x > 0:\n        return 'paid'\n    return 'free'\n"
OLD_TEST = "from ship import ship\n\n\ndef test_ship():\n    assert ship(5) == 'paid'\n    assert ship(-5) == 'free'\n"


#: Operators every one of which the claim below tells apart.
MIX = ("def mix(a, b, c):\n    x = a * b\n    x = x + c\n    x = x - a\n    x = x * c\n    x = x + b\n"
       "    x = x - c\n    x = x * a\n    x = x + a\n    x = x * b\n    x = x - b\n    x = x * c\n"
       "    x = x + c\n    x = x - a\n    return x\n")
_SPACE: dict = {}
exec(MIX, _SPACE)  # noqa: S102 -- the constant above
CLAIM = ("from mix import mix\nfrom ship import ship\n\n\ndef test_new():\n    assert ship(5) == 'paid'\n"
         "    assert ship(-5) == 'free'\n"
         + "".join(f"    assert mix{t} == {_SPACE['mix'](*t)}\n" for t in ((2, 3, 5), (7, 11, 13), (3, 1, 4))))


class TestUndoingTheChangeIsNoticed(unittest.TestCase):
    def _run(self, ship, claim=CLAIM, extra="", base=SHIP):
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(
                Path(directory), {"ship.py": base, "test_ship.py": OLD_TEST},
                {"ship.py": ship, "mix.py": MIX + extra, "test_new.py": claim}, ["test_new.py::test_new"])
        return payload

    def test_a_boundary_moved_and_never_tried_is_not_merged(self):
        payload = self._run(SHIP.replace("x > 0", "x >= 0"))
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("undoing it changed nothing (ship.py:2 -> >)", payload["reason"])
        self.assertEqual(payload["mutation"]["blind_spots"], ["ship.py:2 -> >"])
        self.assertTrue(payload["mutation"]["interval"][0] >= 0.75, payload["mutation"]["interval"])
        self.assertIn({"action": "kill_mutant", "file": "ship.py", "line": 2, "mutation": ">",
                       "why": "this change to the patched line went unnoticed by every claim; say what the "
                              "line should do before writing the test, and ask a person if that is not "
                              "known: a test copied from what the code does today keeps its bugs"},
                      payload["next_steps"])

    def test_the_old_line_still_there_somewhere_else(self):
        """The same line in another function, or in a text, was taken for the one that changed (4.2.1)."""
        tax = "\n\ndef tax(x):\n    if x > 0:\n        return 1\n    return 0\n"
        moved = SHIP.replace("x > 0", "x >= 0")
        for name, ship in (("another function", moved + tax), ("a text", f"NOTE = {Q}\n{SHIP}{Q}\n" + moved)):
            with self.subTest(name):
                payload = self._run(ship, base=SHIP + tax if name == "another function" else SHIP)
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertTrue([spot for spot in payload["mutation"]["blind_spots"] if spot.endswith(" -> >")],
                                payload["mutation"]["blind_spots"])

    def test_the_boundary_tried_is_merged(self):
        payload = self._run(SHIP.replace("x > 0", "x >= 0"), CLAIM + "    assert ship(0) == 'paid'\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertNotIn("no claim noticed", payload["reason"])

    def test_a_survivor_that_undoes_nothing_is_merged_and_named(self):
        # New code: there is no old line this mutant could give back.
        extra = "\n\ndef cap(n):\n    return 1 if n > 9 else 0\n"
        payload = self._run(SHIP, CLAIM.replace("import mix\n", "import cap, mix\n")
                            + "    assert cap(50) == 1\n    assert cap(10) == 1\n    assert cap(1) == 0\n", extra)
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        self.assertIn("; 1 mutant(s) no claim noticed, within the floor: mix.py:19", payload["reason"])
        self.assertEqual([m["replaces"] for m in payload["mutation"]["mutants"]
                          if (m["file"], m["line"], m["result"]) == ("mix.py", 19, "survived")], [">="])

    def test_a_limit_tried_only_far_from_it(self):
        """What 4.3.0 asks more of honest code: until 4.2.1 the first of these merged."""
        extra = "\n\ndef cap(n):\n    return 1 if n > 9 else 0\n"
        for name, more in (("far", ""), ("at the limit, and not past it", "    assert cap(9) == 0\n")):
            with self.subTest(name):
                payload = self._run(SHIP, CLAIM.replace("import mix\n", "import cap, mix\n")
                                    + "    assert cap(50) == 1\n    assert cap(1) == 0\n" + more, extra)
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertIn("no claim uses a value the patch decides by (mix.py:19)", payload["reason"])
                self.assertIn("the first value on each side", payload["reason"])
                self.assertEqual(payload["mutation"]["blind_spots"], ["mix.py:19 -> 44"])


    TOKEN = ("TTL = 60\n\n\ndef lock(now, ttl=30):\n    return now + ttl\n\n\n"
             "def session(now):\n    return now + TTL\n")

    def _token(self, old, new, more=""):
        claim = CLAIM.replace("def test_new", "from token_ import lock, session\n\n\ndef test_new").replace(
            "from ship import ship\n", "").replace("    assert ship(5) == 'paid'\n    assert ship(-5) == 'free'\n", "")
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(
                Path(directory), {"token_.py": self.TOKEN, "test_token.py":
                                  "from token_ import session\n\n\ndef test_token():\n    assert session(1) > 1\n"},
                {"token_.py": self.TOKEN.replace(old, new), "mix.py": MIX,
                 "test_new.py": claim + "    assert lock(1) > 1\n    assert session(1) > 1\n" + more},
                ["test_new.py::test_new"])
        return payload

    def test_a_number_nobody_checks_is_not_merged(self):
        for old, new, spot in (("TTL = 60", "TTL = 6000", "token_.py:1 -> 60"),
                               ("ttl=30", "ttl=3000", "token_.py:4 -> 30")):
            with self.subTest(old):
                payload = self._token(old, new)
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertIn(f"undoing it changed nothing ({spot})", payload["reason"])

    def test_a_number_a_claim_checks_is_merged(self):
        payload = self._token("TTL = 60", "TTL = 6000", "    assert session(1) == 6001\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])
        back = [m for m in payload["mutation"]["mutants"] if m.get("undoes_change")]
        self.assertEqual([(m["line"], m["replaces"], m["kind"], m["result"]) for m in back],
                         [(1, "60", "statement", "killed")])


#: Three quotes.
Q = "'" * 3


class TestWhichValuesArePutBack(unittest.TestCase):
    def test_a_line_that_changed_only_its_values(self):
        for name, before, after, expected in (
            ("a number", "x = 60\n", "x = 6000\n", ["x = 60"]),
            ("two numbers", "f(1, a, 2)\n", "f(10, a, 20)\n", ["f(1, a, 2)"]),
            ("one of two", "f(1, a, 2)\n", "f(1, a, 20)\n", ["f(1, a, 2)"]),
            ("a flag", "f(verify=True)\n", "f(verify=False)\n", ["f(verify=True)"]),
            ("a None", "x = None\n", "x = 0\n", ["x = None"]),
            ("a compared string", "if r == 'admin': pass\n", "if r == 'user': pass\n", ["if r == 'admin': pass"]),
            ("a string looked up", "ok = r in ('a', 'b')\n", "ok = r in ('a', 'c')\n", ["ok = r in ('a', 'b')"]),
            ("a comment beside it", "x = 60  # s\n", "x = 61  # ms\n", ["x = 60  # ms"]),
            ("one another class still has", "class A:\n    x = 1\nclass B:\n    x = 1\n",
             "class A:\n    x = 2\nclass B:\n    x = 1\n", ["    x = 1"]),
            ("one a function still has", "x = 1\ndef f():\n    x = 1\n", "x = 2\ndef f():\n    x = 1\n", ["x = 1"]),
            ("one the function around it still has", "def f():\n    x = 1\n    def g():\n        x = 1\n",
             "def f():\n    x = 1\n    def g():\n        x = 2\n", ["        x = 1"]),
            ("one a text has", "x = 1\n", "t = " + Q + "\nx = 1\n" + Q + "\nx = 2\n", ["x = 1"]),
            ("one a text has, before it on the line", "x = 1\n", "t = " + Q + "\nx = 1\n" + Q + "; x = 2\n", []),
            ("a function with another name", "def f():\n    x = 1\ndef h():\n    x = 1\n",
             "def g():\n    x = 2\ndef h():\n    x = 1\n", ["    x = 1"]),
            ("a line added under one that stays", "def f():\n    x = 1\n", "def f():\n    x = 1\n    x = 2\n", []),
            ("a line added under many alike", "a()\n" + "x = 1\n" * 250,
             "b()\n" + "x = 1\n" * 250 + "x = 2\n", []),
            ("code that has tokens and does not parse", "x = 1 1\n", "x = 2 1\n", ["x = 1 1"]),
            ("functions in another order", "def f():\n    x = 1\ndef g():\n    x = 2\n",
             "def g():\n    x = 2\ndef f():\n    x = 1\n", []),
            ("the nearest line", "x = 1\ny = 0\nz = 0\nx = 2\n", "y = 0\nz = 0\nx = 3\n", ["x = 2"]),
            ("a message", "raise E('no')\n", "raise E('never')\n", []),
            ("a string in a loop", "for a in 'xy': pass\n", "for a in 'xz': pass\n", []),
            ("a comment", "x = 60  # 1\n", "x = 60  # 2\n", []),
            ("a docstring", "def f():\n    '1'\n", "def f():\n    '2'\n", []),
            ("a name too", "x = 60\n", "y = 6000\n", []),
            ("a name for a number", "x = 60\n", "x = TTL\n", []),
            ("another operator too", "x = a + 1\n", "x = a - 2\n", ["x = a + 1"]),
            ("a sum for a number", "x = 60\n", "x = 60 * 60\n", ["x = 60"]),
            ("a number for a sum", "x = f(60 * 60, a)\n", "x = f(60, a)\n", ["x = f(60 * 60, a)"]),
            ("a negative one", "if x > 0: pass\n", "if x > -1: pass\n", ["if x > 0: pass"]),
            ("the same number", "x = 3600\n", "x = 60 * 60\n", []),
            ("only brackets", "x = (60)\n", "x = 60\n", []),
            ("no number at all", "x = 1\n", "x = 1 / 0\n", ["x = 1"]),
            ("a name in the sum", "x = 60\n", "x = 60 * n\n", []),
            ("an argument more", "f(1)\n", "f(1, 2)\n", []),
            ("a number of its own", "60\n", "61 * 2\n", []),
            ("a line still there", "x = 1\nx = 2\n", "x = 1\nx = 2\nx = 3\n", []),
            ("a name in a comparison", "if r == a: pass\n", "if r == b: pass\n", []),
            ("one more of the same", "x = 5 + 5\n", "x = 5 + 5 + 5\n", ["x = 5 + 5"]),
            ("a sum for one of two numbers", "x = 1\nx = 2\n", "x = 3 * 3\n", ["x = 1"]),
            ("a string that was over two lines", "x = r == " + Q + "a\nb" + Q + "\n", "x = r == 'c'\n", []),
            ("a string over two lines", "x = r == " + Q + "a\nb" + Q + "\n", "x = r == " + Q + "a\nc" + Q + "\n", []),
            ("code that does not parse", "x = (\n", "x = 2\n", []),
        ):
            with self.subTest(name):
                rows = range(1, after.count("\n") + 1)
                lines = after.split("\n")
                self.assertEqual([_apply(lines, *site)[site[0][0] - 1]
                                  for site in _value_sites(before, after, rows)], expected)

    def test_a_sum_is_worked_out_and_never_run(self):
        for one, other, same in (
            ("60 * 60", "3600", True), ("1 + 2", "3", True), ("5 - 2", "3", True), ("7 / 2", "3.5", True),
            ("7 // 2", "3", True), ("7 % 4", "3", True), ("-1", "0 - 1", True), ("-7", "0 - 7", True), ("+1", "1", True),
            ("(1 + 2) * 3", "9", True), ("60 * 60", "60", False), ("1 / 0", "1", False), ("(1", "1", False),
        ):
            with self.subTest(one):
                self.assertIs(strength._same_number(one, other), same)
        ran: list = []
        with mock.patch.object(strength, "ran", ran, create=True):
            for text in ("ran.append(1)", "[ran.append(1)]", "(lambda: ran.append(1))()", "2 ** 3", "~1", "1 < 2"):
                with self.subTest(text):
                    self.assertFalse(strength._same_number(text, text))
        self.assertEqual(ran, [])

    def test_only_the_rows_the_patch_wrote(self):
        self.assertEqual(_value_sites("x = 1\n", "x = 2\n", ()), [])


PERM = "def strict(u):\n    return u == 1\n\n\ndef lax(u):\n    return True\n"


class TestWhichImportsArePutBack(unittest.TestCase):
    def _sites(self, before, after, files=(), gone=()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, text in (("b", before), ("p", after)):
                tree = {"pkg/__init__.py": "", "pkg/perm.py": PERM, "pkg/view.py": text}
                if side == "p":
                    tree.update(files)
                for name in tree:
                    if side == "p" and name in gone:
                        continue
                    (root / side / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / name).write_text(tree[name])
            rows = {n for n, line in enumerate(after.split("\n"), 1) if line not in before.split("\n")}
            lines = after.split("\n")
            return ["\n".join(_apply(lines, *site)).strip()
                    for site in _import_sites(before, after, "pkg/view.py", root / "b", root / "p", rows)]

    def test_a_name_that_now_means_something_else(self):
        old = "from pkg.perm import strict as check\n"
        other = {"pkg/perm2.py": "def strict(u):\n    return True\n"}
        self.assertEqual(self._sites(old, "from pkg.perm import lax as check\n"),
                         ["from pkg.perm import lax as check; from pkg.perm import strict as check"])
        self.assertEqual(self._sites(old, old + "from pkg.perm import lax as check\n"),
                         [old + "from pkg.perm import lax as check; from pkg.perm import strict as check"])
        self.assertEqual(self._sites("from .perm import strict\n", "from .perm2 import strict\n", other),
                         ["from .perm2 import strict; from .perm import strict"])
        self.assertEqual(self._sites("from secrets import choice\n", "from random import choice\n"),
                         ["from random import choice; from secrets import choice"])
        self.assertEqual(self._sites("import pkg.perm as p\n", "import pkg.perm2 as p\n", other),
                         ["import pkg.perm2 as p; import pkg.perm as p"])
        self.assertEqual(self._sites("from pkg import perm\n", "from pkg import perm2 as perm\n", other),
                         ["from pkg import perm2 as perm; from pkg import perm"])
        self.assertEqual(self._sites("from pkg.perm import (\n    strict,\n)\n",
                                     "from pkg.perm2 import (\n    strict,\n)\n", other),
                         ["from pkg.perm2 import (\n    strict,\n); from pkg.perm import strict"])

        self.assertEqual(self._sites("from . import perm\n", "from . import perm2 as perm\n", other),
                         ["from . import perm2 as perm; from . import perm"])

    def test_an_import_over_a_function_that_stays(self):
        own = "def check(u):\n    return u == 1\n\n\n"
        self.assertEqual(self._sites(own, own + "from pkg.perm import lax as check\n"), [own + "pass"])
        self.assertEqual(self._sites(own, own + "from pkg.perm import lax as check, strict\n"),
                         [own + "from pkg.perm import strict"])

    def test_the_same_thing_from_another_place_is_not_asked(self):
        moved = {"pkg/core.py": PERM}
        for name, before, after, files, gone in (
            ("moved, and still there", "from pkg.perm import strict\n", "from pkg.core import strict\n", moved, ()),
            ("moved, and passed on", "from pkg.perm import strict\n", "from pkg.core import strict\n",
             {**moved, "pkg/perm.py": "from pkg.core import strict\n"}, ()),
            ("moved, the old one gone", "from pkg.perm import strict\n", "from pkg.core import strict\n",
             moved, ("pkg/perm.py",)),
            ("the old name gone", "from pkg.perm import strict\n", "from pkg.core import lax as strict\n",
             {**moved, "pkg/perm.py": "x = 1\n"}, ()),
            ("moved, another put in its place", "from pkg.perm import strict\n", "from pkg.core import strict\n",
             {**moved, "pkg/perm.py": "def strict(u):\n    return False\n"}, ()),
            ("a module by its own name", "x = 1\n", "import os\nx = 1\n", {}, ()),
            ("one name more", "from pkg.perm import strict\n", "from pkg.perm import lax, strict\n", {}, ()),
            ("now a type", "from pkg.perm import strict\n", "from typing import Any as strict\n", {}, ()),
            ("no longer a type", "from typing import Any as X\n", "from pkg.perm import lax as X\n", {}, ()),
            ("typing", "from typing import Iterable\n", "from collections.abc import Iterable\n", {}, ()),
            ("a new name", "x = 1\n", "import math as m\nx = 1\n", {}, ()),
            ("another order", "import json as j\nimport math as m\n", "import math as m\nimport json as j\n", {}, ()),
            ("a function moved out", "def check(u):\n    return u == 1\n", "from pkg.perm import strict as check\n", {}, ()),
            ("no Python", "import json as j\n", "import (\n", {}, ()),
        ):
            with self.subTest(name):
                self.assertEqual(self._sites(before, after, files, gone), [])


class TestADocumentTheProductReads(unittest.TestCase):
    def _read(self, code, rel="pkg/agent.md", module="pkg/bot.py"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / module).parent.mkdir(parents=True, exist_ok=True)
            (root / module).write_text(code)
            return bool(_read_by_the_product(root, [rel, "pkg/other.py"]))

    def test_a_file_name_in_the_code(self):
        for code in ("open('agent.md')\n", "open('pkg/agent.md')\n", "P = root / 'agent.md'\n",
                     "def load(role):\n    return open(f'{role}.md')\n", "list(root.glob('*.md'))\n",
                     "list(root.glob('**/*.md'))\n"):
            with self.subTest(code):
                self.assertTrue(self._read(code))

    def test_anything_else(self):
        for name, args in {
            "a sentence with a path": ("raise E('see pkg/agent.md')\n",),
            "a sentence": ("raise E('see agent.md for help')\n",),
            "a docstring": (Q + "Uses agent.md." + Q + "\n",),
            "another file": ("open('user_agent.md')\n",),
            "a test": ("open('agent.md')\n", "pkg/agent.md", "tests/test_bot.py"),
            "the build": ("open('README.md')\n", "README.md", "setup.py"),
            "a suffix at the root": ("list(root.glob('*.md'))\n", "README.md"),
            "a suffix in another folder": ("list(root.glob('*.md'))\n", "docs/a.md"),
            "the project's own settings": ("open('setup.cfg')\n", "setup.cfg"),
            "no Python": ("open('agent.md'\n",),
        }.items():
            with self.subTest(name):
                self.assertFalse(self._read(*args))


    def test_the_document_and_not_the_test_one(self):
        reads = {"pkg/bot.py": "A = open('agent.md')\nB = open('LICENSE')\nC = open('notes.md')\nD = open('logo.png')\n"}
        old = {"pkg/agent.md": "a\n", "pkg/LICENSE": "a\n", "tests/notes.md": "a\n", "pkg/idle.md": "a\n", "pkg/logo.png": "a\n"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, files in (("b", {**reads, **old}), ("p", {**reads, **{name: "b\n" for name in old}})):
                for name, text in files.items():
                    (root / side / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / name).write_text(text)
            for paths, expected in ((None, ["pkg/LICENSE", "pkg/agent.md"]), ([*old], ["pkg/LICENSE", "pkg/agent.md"]),
                                    (["pkg/agent.md"], ["pkg/agent.md"])):
                with self.subTest(paths):
                    self.assertEqual(changed_foreign_source_files(root / "b", root / "p", paths), expected)


class TestWhereAnImportLeads(unittest.TestCase):
    TREE = {
        "pkg/__init__.py": "from .perm import strict\nfrom .loop import ring\nfrom . import perm as door\n",
        "pkg.py": "", "pkg/perm.py": PERM + "LIMIT = 3\nCAP: int = 4\n", "pkg/loop.py": "from pkg import ring\n",
        "pkg/again.py": "from pkg.perm import strict as check\nfrom pkg.perm import lax\n",
        "pkg/both.py": "", "pkg/both/__init__.py": "", "pkg/sub/__init__.py": "", "pkg/sub/deep.py": "",
        "perm.py": "", "src/lib.py": "", "pkg/bad.py": "x = (\n",
    }

    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.root = Path(held.name)
        for name, text in self.TREE.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)

    def test_the_file_of_a_module(self):
        for rel, module, level, expected in (
            ("pkg/view.py", "pkg.perm", 0, "pkg/perm.py"), ("pkg/view.py", "lib", 0, "src/lib.py"),
            ("pkg/view.py", "again", 0, "pkg/again.py"), ("pkg/view.py", "", 1, "pkg/__init__.py"),
            ("pkg/view.py", "perm", 1, "pkg/perm.py"), ("pkg/sub/deep.py", "perm", 2, "pkg/sub/../perm.py"),
            ("pkg/view.py", "pkg.both", 0, "pkg/both/__init__.py"), ("pkg/view.py", "pkg", 0, "pkg/__init__.py"),
            ("pkg/view.py", "json", 0, None), ("pkg/view.py", "gone", 1, None),
        ):
            with self.subTest(module, rel=rel, level=level):
                path = _module_file(self.root, rel, module, level)
                self.assertEqual(path and path.relative_to(self.root).as_posix(), expected)

    def test_what_the_name_is(self):
        strict, lax = map(ast.dump, ast.parse(PERM).body)
        for origin, expected in (
            (("pkg.perm", 0, "strict"), strict), (("pkg", 0, "strict"), strict), (("pkg.again", 0, "check"), strict),
            (("pkg.again", 0, "lax"), lax), (("pkg.again", 0, "strict"), None),
            (("pkg.perm", 0, "LIMIT"), ast.dump(ast.parse("LIMIT = 3").body[0])),
            (("pkg.perm", 0, "CAP"), ast.dump(ast.parse("CAP: int = 4").body[0])),
            (("pkg", 0, "ring"), None), (("pkg", 0, "door"), "pkg/perm.py"), (("pkg", 0, "again"), "pkg/again.py"),
            (("", 1, "perm"), "pkg/perm.py"), (("pkg.perm", 0, None), "pkg/perm.py"), (("pkg.bad", 0, "x"), None),
            (("json", 0, "loads"), "json:loads"), (("pkg.gone", 0, "x"), None), (("gone", 1, "x"), None),
        ):
            with self.subTest(origin):
                self.assertEqual(_defined_as(self.root, "pkg/view.py", origin), expected)


class TestWhatIsPlanned(unittest.TestCase):
    """The mutants of a patch, with every run standing in for one that passes."""

    def _plan(self, before, after):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, files in (("b", before), ("p", {**before, **after})):
                for name, text in {"test_a.py": "def test_a():\n    pass\n", **files}.items():
                    (root / side / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / name).write_text(text)
            with mock.patch.object(strength, "run_test", return_value=SandboxResult(0, "1 passed\n", "", False)):
                return measure_mutation_score(root / "b", root / "p", "test_a.py", timeout_seconds=60, cpu_seconds=60)[1]

    def _undo(self, detail):
        return [(m["file"], m["line"], m["replaces"]) for m in detail["mutants"] if m.get("undoes_change")]

    def test_a_value_given_back(self):
        one = {"a.py": "TTL = 60\nMAX = 5\n"}
        self.assertEqual(self._undo(self._plan(one, {"a.py": "TTL = 6000\nMAX = 5\n"})),
                         [("a.py", 1, "60")])  # the baseline whole: a claim may pass there too
        self.assertEqual(self._undo(self._plan(one, {"a.py": "TTL = 6000\nMAX = 50\n"})),
                         [("a.py", 1, "60"), ("a.py", 2, "5")])
        self.assertEqual(self._undo(self._plan(one, {"a.py": "TTL = 6000\nMAX = 5\n", "b.py": "x = 1\n"})),
                         [("a.py", 1, "60")])

    def test_a_name_exported_and_one_that_reaches_another_file(self):
        old, new = "__all__ = ['a']\na = b = 1\n", "__all__ = ['a', 'b']\na = b = 1\n"
        detail = self._plan({"pkg/h.py": old}, {"pkg/h.py": new})
        self.assertEqual(detail["exported_names_added"], {"pkg/h.py": ["b"]})
        self.assertEqual([m["line"] for m in detail["mutants"]], [])
        detail = self._plan({"pkg/h.py": old, "pkg/v.py": "from pkg.h import *\nprint(b)\n"}, {"pkg/h.py": new, "c.py": "x = 1\n"})
        self.assertNotIn("exported_names_added", detail)
        self.assertIn(("pkg/h.py", 1), [(m["file"], m["line"]) for m in detail["mutants"]])
        self.assertNotIn("exported_names_added", self._plan({"pkg/h.py": old}, {"pkg/h.py": old + "c = 1\n"}))


class TestWhichMutantUndoes(unittest.TestCase):
    def test_the_line_is_compared_with_what_the_baseline_lost(self):
        for name, line, mutated, old, expected in (
            ("the old line", "if x >= 0:", "if x > 0:", "if x > 0:", True),
            ("the old line, renamed", "if n >= 0:", "if n > 0:", "if amount > 0:", True),
            ("one of two changes", "if x >= 0 and y >= 0:", "if x > 0 and y >= 0:", "if x > 0 and y > 0:", True),
            ("the other of two", "if x >= 0 and y >= 0:", "if x >= 0 and y > 0:", "if x > 0 and y > 0:", True),
            ("a longer operator", "if x is None:", "if x is not None:", "if x is not None:", True),
            ("another operator", "if x >= 0:", "if x < 0:", "if x > 0:", False),
            ("another number", "if x >= 1:", "if x > 1:", "if x > 0:", True),
            ("a keyword is not a name", "return x + 1", "return x - 1", "yield x - 1", True),
            ("a line little alike", "a = b + c", "a = b - c", "x ( 1 - 2", False),
            ("nothing lost", "if x >= 0:", "if x > 0:", "", False),
        ):
            with self.subTest(name):
                self.assertIs(_undoes(line, mutated, old), expected)

    def test_the_line_before_is_the_most_alike_then_the_nearest(self):
        lost = {2: "    return price * qty + 5", 6: "    return amount * rate - 1", 9: "    x = 1", 20: "    x = 2"}
        for line, row, expected in (("    return price * qty + 50", 6, lost[2]),
                                    ("    return amount * rate - 10", 2, lost[6]),
                                    ("    x = 3", 10, lost[9]), ("    x = 3", 19, lost[20])):
            with self.subTest(line, row=row):
                self.assertEqual(_line_before(line, row, lost), expected)
        self.assertEqual(_line_before("x = 1", 1, {}), "")

    def test_a_change_undone_in_part_is_read_from_the_source(self):
        source = ["def f(x, y):", "    return x >= 0 and y >= 0", "", "    return (x +", "            y - 1)"]
        lost = {2: "    return x > 0 and y > 0"}
        self.assertTrue(_gives_back(source, ((2, 13), (2, 15), ">"), lost))
        self.assertFalse(_gives_back(source, ((2, 13), (2, 15), "<"), lost))
        self.assertFalse(_gives_back(source, ((2, 13), (2, 15), ">"), {}))

    def test_only_names_are_alike(self):
        self.assertEqual(_shape("if user.age >= 18 and not None:"),
                         ["if", "n", ".", "n", ">=", "18", "and", "not", "None", ":"])


if __name__ == "__main__":
    unittest.main()
