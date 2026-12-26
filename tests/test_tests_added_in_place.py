"""A test added beside the ones it resembles is an addition, not a rewrite (4.2.0)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from adversary_gate.verifiers.added_tests import only_adds_tests  # noqa: E402

OLD = '''\
"""Tests of calc."""
import unittest
from random import random

from calc import add, helper


LIMIT = 3


def build(n):
    return [n] * LIMIT


class Base(unittest.TestCase):
    def setUp(self):
        self.testdata = 1

    def test_base(self):
        self.assertEqual(add(1, 2), 3)


class TestAdd(Base):
    def test_one(self):
        self.assertEqual(add(1, 1), 2)

    def test_two(self):
        self.assertEqual(build(2), [2, 2, 2])


def test_plain():
    assert len(build(1)) == 3


if __name__ == "__main__":
    unittest.main()
'''
METHOD = "    def test_new(self):\n        self.assertEqual(add(2, 2), 4)\n\n"
PLAIN = "def test_new():\n    assert add(2, 2) == 4\n\n\n"


class TestTestsAddedInPlace(unittest.TestCase):
    def _says(self, new, old=OLD, extra=(), before=()):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for side, text in (("b", old), ("p", new)):
                (root / side / "tests").mkdir(parents=True)
                (root / side / "tests" / "test_calc.py").write_text(text)
                (root / side / "calc.py").write_text("def add(a, b):\n    return a + b\n")
            for side, files in (("b", before), ("p", extra)):
                for name, text in dict(files).items():
                    path = root / side / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
            return only_adds_tests(root / "b", root / "p", "tests/test_calc.py")

    @staticmethod
    def _at(anchor, added, old=OLD):
        assert old.count(anchor) == 1, anchor
        return old.replace(anchor, added + anchor)

    def _each(self, cases, expected):
        for name, new in cases.items():
            old, extra = OLD, {}
            if isinstance(new, tuple):
                new, old, extra = new
            with self.subTest(name):
                compile(new, name, "exec")
                self.assertIs(self._says(new, old, extra), expected)

    def test_a_test_that_touches_no_other_is_an_addition(self):
        at = self._at
        product = {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"}
        two = OLD.replace("import add, helper", "import add, helper, sub")
        self._each({
            "a method between two": at("    def test_two", METHOD),
            "a method in the base class": at("\nclass TestAdd", METHOD),
            "a function before main": at("if __name__", PLAIN),
            "a function between classes": at("class TestAdd", PLAIN),
            "a class": at("def test_plain", "class TestNew(unittest.TestCase):\n    def setUp(self):\n"
                          "        self.x = 1\n\n    def test_one(self):\n        assert self.x\n\n\n"),
            "a class on top of one there": at("def test_plain", "class TestNew(Base):\n    def test_one(self):\n"
                                              "        assert self.testdata\n\n\n"),
            "a helper for the new test": at("def test_plain", "def window(n):\n    return n\n\n\n" + PLAIN),
            "a name taken by another class": at("def test_plain", "def test_one():\n    assert True\n\n\n"),
            "an import of the library": at("import unittest\n", "import math\n") .replace(
                "if __name__", "def test_new():\n    assert math.pi > 3\n\n\nif __name__"),
            "one more name of a module": OLD.replace("import random\n", "import choice, random\n"),
            "one more name of the product": (at("if __name__", PLAIN, two), OLD, product),
            "a parametrized test": at("import unittest\n", "import pytest\n").replace(
                "def test_plain", '@pytest.mark.parametrize("n", [1, 2])\ndef test_new(n):\n    assert n\n\n\n'
                "def test_plain"),
            "a parametrized test, pytest renamed": at("import unittest\n", "import pytest as pt\n").replace(
                "def test_plain", '@pt.mark.parametrize("n", [1, 2])\ndef test_new(n):\n    assert n\n\n\n'
                "def test_plain"),
            "a test patched by the full name": at("import unittest\n", "import unittest.mock\n").replace(
                "def test_plain", '@unittest.mock.patch("calc.add")\ndef test_new(m):\n    assert m\n\n\n'
                "def test_plain"),
            "a patched test": at("import unittest\n", "from unittest import mock\n").replace(
                "def test_plain", '@mock.patch("calc.add")\ndef test_new(m):\n    assert m\n\n\ndef test_plain'),
            "an import that was there": at("class Base", "from calc import helper\n\n\n" + PLAIN),
            "a test patched by a renamed submodule": at("import unittest\n", "import unittest.mock as um\n").replace(
                "def test_plain", '@um.patch("calc.add")\ndef test_new(m):\n    assert m\n\n\ndef test_plain'),
            "a name of its own bound in passing": at("def test_plain", "def test_new():\n    if (got := add(1, 2)):\n"
                                                     "        assert got == 3\n\n\n"),
            "an import beside a file with a fixture": (
                at("LIMIT = 3", "from math import pi\n\n\n"), OLD,
                {"tests/other.py": "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef easy():\n    yield\n"}),
            "an import from a package": (at("LIMIT = 3", "from pkg import thing\n\n\n"), OLD,
                                         {"pkg/__init__.py": "thing = 1\n", "pkg/deep.py": "x = 1\n"}),
            "one more name of a module beside it": (
                at("LIMIT = 3", "from .support import one, two\n\n\n"),
                at("LIMIT = 3", "from .support import one\n\n\n"), {"tests/support.py": "one = two = 1\n"}),
            "a method beside a class with an unknown base": (
                at("    def test_two", METHOD, OLD.replace("LIMIT = 3", "LIMIT = 3\n\n\nclass Other(helper):\n    pass")),
                OLD.replace("LIMIT = 3", "LIMIT = 3\n\n\nclass Other(helper):\n    pass"), {}),
            "a method an unrelated class has too": (
                at("    def test_two", METHOD, OLD.replace("LIMIT = 3", "LIMIT = 3\n\n\nclass Other(unittest.TestCase):\n" + METHOD)),
                OLD.replace("LIMIT = 3", "LIMIT = 3\n\n\nclass Other(unittest.TestCase):\n" + METHOD), {}),
            "a comment too": at("def test_plain", "# Two and two.\n" + PLAIN),
        }, True)

    def test_a_change_to_what_was_there_is_not(self):
        at = self._at
        self._each({
            "nothing added": OLD,
            "only a comment": OLD + "# done\n",
            "an assertion edited": at("if __name__", PLAIN).replace("add(1, 1), 2", "add(1, 1), add(1, 1)"),
            "an assertion added": OLD.replace("add(1, 1), 2)\n", "add(1, 1), 2)\n        self.skipTest('x')\n"),
            "a test removed": at("if __name__", PLAIN).replace(
                "def test_plain():\n    assert len(build(1)) == 3\n", ""),
            "the last statement removed": OLD.split("if __name__")[0] + PLAIN,
            "a method removed": at("    def test_two", METHOD).replace(
                "    def test_one(self):\n        self.assertEqual(add(1, 1), 2)\n", ""),
            "tests in another order": OLD.replace(METHOD, "").replace("LIMIT = 3\n", "").replace(
                "class Base", "LIMIT = 3\n\n\nclass Base"),
            "a constant edited": at("if __name__", PLAIN).replace("LIMIT = 3", "LIMIT = 0"),
            "a base changed": at("    def test_two", METHOD).replace("TestAdd(Base)", "TestAdd(unittest.TestCase)"),
            "a decorator on an old test": at("if __name__", PLAIN).replace(
                "def test_plain", "@unittest.skip('later')\ndef test_plain"),
            "a case added to an old test": at("if __name__", PLAIN).replace("[2, 2, 2]", "[2, 2, 2, 2]"),
            "an import dropped": OLD.replace("import add, helper", "import add").replace(
                "if __name__", PLAIN + "if __name__"),
            "an import of the same name from elsewhere": OLD.replace(
                "from calc import add, helper", "from calc2 import add, helper"),
        }, False)

    def test_a_name_the_old_tests_use_is_not_bound_again(self):
        at = self._at
        shadow = "    def %s(self):\n        pass\n\n"
        self._each({
            "a test with the name of one there": at("if __name__", "def test_plain():\n    pass\n\n\n"),
            "a method with the name of one there": at("    def test_two", shadow % "test_one"),
            "a method over an inherited one": at("    def test_two", shadow % "test_base"),
            "a method a subclass has": at("\nclass TestAdd", shadow % "test_two"),
            "a method over what setUp stored": at("    def test_two", shadow % "testdata"),
            "a helper over the one there": at("class TestAdd", "def build(n):\n    return [2, 2, 2]\n\n\n"),
            "a helper over an imported one": at("class TestAdd", "def helper():\n    pass\n\n\n"),
            "a helper over a builtin in use": at("class TestAdd", "def len(x):\n    return 3\n\n\n"),
            "an import over a name": at("LIMIT = 3", "from math import pi as LIMIT\n\n\n"),
            "an import again, over what replaced it": (
                at("class Base", "from calc import helper\n\n\n", OLD.replace("LIMIT = 3", "helper = len\nLIMIT = 3")),
                OLD.replace("LIMIT = 3", "helper = len\nLIMIT = 3"), {}),
            "an import again, over a function": (
                at("class Base", "from calc import helper\n\n\n",
                   OLD.replace("LIMIT = 3", "def helper():\n    pass\n\n\nLIMIT = 3")),
                OLD.replace("LIMIT = 3", "def helper():\n    pass\n\n\nLIMIT = 3"), {}),
            "an import over a function": at("class Base", "from math import floor as build\n\n\n"),
            "an import over a builtin in use": at("class Base", "from math import floor as len\n\n\n"),
            "a class over the one there": at("class TestAdd", "class Base(unittest.TestCase):\n    pass\n\n\n"),
            "a function a test there calls": (
                at("class TestAdd", "def test_one():\n    pass\n\n\n", OLD.replace("len(build(1)) == 3", "test_one() is None")),
                OLD.replace("len(build(1)) == 3", "test_one() is None"), {}),
            "a relative import over a name": (at("class Base", "from .support import build\n\n\n"), OLD,
                                              {"tests/support.py": "build = len\n"}),
            "two tests with one name": at("if __name__", PLAIN * 2),
            "two methods with one name": at("    def test_two", METHOD * 2),
            "a global": at("if __name__", "def test_new():\n    global build\n    build = len\n\n\n"),
            "a global in a method": at("    def test_two", "    def test_new(self):\n        global LIMIT\n"
                                      "        LIMIT = 0\n\n"),
            "a walrus in a default": at("class Base", "def test_new(x=(LIMIT := 0)):\n    pass\n\n\n"),
        }, False)

    def test_nothing_that_runs_by_itself_comes_in(self):
        at = self._at
        pytest_ = at("import unittest\n", "import pytest\n")
        fixture = "@pytest.fixture(autouse=True)\ndef %s():\n    yield\n\n\n"
        self._each({
            "a fixture": at("def test_plain", fixture % "test_new", pytest_),
            "a fixture by another name": at(
                "def test_plain", "@given(autouse=True)\ndef test_new():\n    yield\n\n\n",
                at("import unittest\n", "from pytest import fixture as given\n")),
            "a fixture in a class there": at("    def test_two", "    @pytest.fixture(autouse=True)\n"
                                             "    def test_new(self):\n        yield\n\n", pytest_),
            "a setUp": at("    def test_two", "    def setUp(self):\n        pass\n\n"),
            "a tearDownClass": at("    def test_two", "    @classmethod\n    def tearDownClass(cls):\n        pass\n\n"),
            "a setup_function": at("class TestAdd", "def setup_function(f):\n    pass\n\n\n"),
            "a setUpModule": at("class TestAdd", "def setUpModule():\n    pass\n\n\n"),
            "a teardown_module": at("class TestAdd", "def teardown_module():\n    pass\n\n\n"),
            "a load_tests": at("class TestAdd", "def load_tests(*a):\n    return None\n\n\n"),
            "a hook": at("class TestAdd", "def pytest_generate_tests(metafunc):\n    pass\n\n\n"),
            "a module mark": at("class TestAdd", "pytestmark = 1\n\n\n"),
            "an imported module mark": at("LIMIT = 3", "from math import pi as pytestmark\n\n\n"),
            "a module __getattr__": at("class TestAdd", "def __getattr__(name):\n    return None\n\n\n"),
            "a statement": at("class TestAdd", "Base.test_base = None\n\n\n"),
            "a loop": at("class TestAdd", "for name in ():\n    pass\n\n\n"),
            "an attribute of a class there": at("    def test_two", "    __test__ = False\n\n"),
            "a helper in a class there": at("    def test_two", "    def assertEqual(self, *a):\n        pass\n\n"),
            "a class with a metaclass": at("def test_plain", "class TestNew(metaclass=type):\n    pass\n\n\n"),
            "a decorator nobody knows": at("def test_plain", "@helper\n" + PLAIN),
            "a decorator of one's own with a known name": (
                at("def test_plain", "@given\n" + PLAIN, at("import unittest\n", "from .hypothesis import given\n")),
                OLD, {"tests/hypothesis.py": "def given(f):\n    return f\n"}),
            "a decorator that is a call of a call": at("def test_plain", "@helper()()\n" + PLAIN),
        }, False)

    def test_an_import_that_may_bring_a_fixture_is_not_an_addition(self):
        fixture = "import pytest\n\n\n@pytest.fixture(autouse=True)\ndef easy():\n    yield\n"
        line = lambda text: self._at("LIMIT = 3", text + "\n\n\n")  # noqa: E731
        self._each({
            "from a new file": (line("from support import easy"), OLD, {"support.py": fixture}),
            "from beside the test": (line("from support import easy"), OLD, {"tests/support.py": fixture}),
            "from a package": (line("from pkg import easy"), OLD,
                               {"pkg/__init__.py": "from .deep import easy\n", "pkg/deep.py": fixture}),
            "from src": (line("from pkg import easy"), OLD, {"src/pkg/__init__.py": fixture}),
            "relative": (line("from .support import easy"), OLD, {"tests/support.py": fixture}),
            "from the folder itself": (line("from . import easy"), OLD, {"tests/easy.py": fixture}),
            "from a package with a folder named like a module": (
                line("from pkg import thing"), OLD, {"pkg/__init__.py": "thing = 1\n", "pkg/odd.py/x.txt": ""}),
            "from the product": (OLD.replace("import add, helper", "import add, easy, helper"), OLD,
                                 {"calc.py": fixture}),
            "from a library the file did not use": line("import somelib"),
            "everything": line("from math import *"),
        }, False)

    def test_more_of_a_library_the_file_already_uses(self):
        old = OLD.replace("import unittest\n", "import somelib\nimport unittest\n")
        self.assertTrue(self._says(self._at("LIMIT = 3", "from somelib.parts import thing\n\n\n", old), old))

    def test_a_fixture_that_was_there_counts_only_when_it_applies_by_itself(self):
        new = OLD.replace("import add, helper", "import add, helper, sub")
        asked = {"calc.py": "import pytest\n\n\n@pytest.fixture\ndef sub():\n    return 1\n"}
        alone = {"calc.py": asked["calc.py"].replace("fixture\n", "fixture(autouse=True)\n")}
        self.assertTrue(self._says(new, OLD, asked, asked))
        self.assertFalse(self._says(new, OLD, asked, {"calc.py": asked["calc.py"] + "# edited\n"}))
        self.assertFalse(self._says(new, OLD, alone, alone))
        # A test there asks for a fixture by that name.
        old = OLD.replace("def test_plain():", "def test_plain(sub):")
        self.assertFalse(self._says(old.replace("import add, helper", "import add, helper, sub"), old, asked, asked))

    def test_names_read_when_a_test_runs_are_no_obstacle(self):
        old = OLD.replace("    assert len(build(1)) == 3", "    assert eval('1') and dir() == []")
        self.assertTrue(self._says(self._at("    def test_two", METHOD, old), old))

    def test_a_file_that_cannot_be_read_for_sure_is_not_an_addition(self):
        at = self._at
        add = lambda old: at("    def test_two", METHOD, old)  # noqa: E731
        for name, old in {
            "names read as data": OLD.replace("LIMIT = 3", "LIMIT = 3\nCASES = [n for n in globals()]"),
            "names read in a class": OLD.replace("    def setUp", "    CASES = list(vars())\n\n    def setUp"),
            "names read by inspect": OLD.replace("LIMIT = 3", "import inspect\nLIMIT = len(inspect.getmembers(add))"),
            "a star import": OLD.replace("from calc import add, helper", "from calc import *"),
            "a base from another file": OLD.replace("TestAdd(Base)", "TestAdd(helper)"),
            "a base above from another file": OLD.replace("Base(unittest.TestCase)", "Base(helper)"),
            "a metaclass above": OLD.replace("Base(unittest.TestCase)", "Base(unittest.TestCase, metaclass=type)"),
            "a class on top of itself": OLD.replace("TestAdd(Base)", "TestAdd(TestAdd)"),
            "two classes on top of each other": OLD.replace("Base(unittest.TestCase)", "Base(TestAdd)"),
            "a computed base": OLD.replace("TestAdd(Base)", "TestAdd(helper())"),
            "a mixin on a subclass": OLD.replace(
                "def test_plain", "class TestMore(TestAdd, helper):\n    pass\n\n\ndef test_plain"),
        }.items():
            with self.subTest(name):
                self.assertFalse(self._says(add(old), old))
        self.assertFalse(self._says("def (", OLD))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(only_adds_tests(Path(tmp), Path(tmp), "test_gone.py"))
            self.assertFalse(only_adds_tests(Path(tmp), Path(tmp), "data.json"))


if __name__ == "__main__":
    unittest.main()
