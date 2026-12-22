"""A module added under a test path that only a computed name reaches (3.0.21).

It defines no test and nothing names it, while a source module the patch
changed loads modules by a name built at run time: it can run as product,
and as an added test file nothing judged it. It goes to a person. A test's
data file, with no such loader beside it, is left alone.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE  # noqa: E402
from adversary_gate.verifiers.testpaths import (  # noqa: E402
    added_tests_only_a_loader_reaches,
    production_imported_tests,
)

LOADER = "import importlib\n\n\ndef load(name):\n    return importlib.import_module('tests.' + name)\n"


def _found(base: dict, patch: dict):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", {**base, **patch})):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        return added_tests_only_a_loader_reaches(root / "baseline", root / "patch")


BASE = {"app.py": "def price(n):\n    return n\n", "tests/__init__.py": "",
        "tests/test_app.py": "from app import price\n\n\ndef test_p():\n    assert price(1) == 1\n"}


class TestWhichAddedModulesOnlyALoaderReaches(unittest.TestCase):
    def test_a_module_only_a_computed_name_reaches(self):
        self.assertEqual(_found(BASE, {"app.py": LOADER, "tests/rates.py": "SHIPPING = 50\n"}),
                         ["tests/rates.py"])

    def test_left_alone(self):
        cases = {
            "named by a test": {"app.py": LOADER, "tests/rates.py": "SHIPPING = 50\n",
                                "tests/test_rates.py": "from tests.rates import SHIPPING\n\n\n"
                                                       "def test_s():\n    assert SHIPPING\n"},
            "named by pytest_plugins": {"app.py": LOADER, "tests/rates.py": "SHIPPING = 50\n",
                                        "tests/conftest.py": "pytest_plugins = ['tests.rates']\n"},
            "named in a loader call": {"app.py": LOADER + "\nR = importlib.import_module('tests.rates')\n",
                                       "tests/rates.py": "SHIPPING = 50\n"},
            "no loader in changed source (a test's data file)": {
                "app.py": "def price(n):\n    return n + 1\n", "tests/functional/sample.py": "x = 1\n"},
            "the loader was there before": {"tests/rates.py": "SHIPPING = 50\n"},
            "it defines a test": {"app.py": LOADER, "tests/rates.py": "def test_r():\n    pass\n"},
            "named by a plain import": {"app.py": LOADER, "tests/rates.py": "SHIPPING = 50\n",
                                        "tests/test_rates.py": "import tests.rates\n\n\ndef test_s():\n    assert tests.rates\n"},
            "named by a relative import": {"app.py": LOADER, "tests/rates.py": "SHIPPING = 50\n",
                                           "tests/test_rates.py": "from . import rates\n\n\ndef test_s():\n    assert rates\n"},
            "a conftest, which pytest loads": {"app.py": LOADER, "tests/sub/conftest.py": "X = 1\n"},
        }
        for name, patch in cases.items():
            with self.subTest(name):
                base = {**BASE, "app.py": LOADER} if name == "the loader was there before" else BASE
                self.assertEqual(_found(base, patch), [])

    def test_a_loader_with_a_written_out_name_is_not_a_computed_one(self):
        app = "import importlib\nJ = importlib.import_module('json')\n"
        self.assertEqual(_found(BASE, {"app.py": app, "tests/rates.py": "SHIPPING = 50\n"}), [])

    def test_a_module_the_baseline_had_is_not_added(self):
        base = {**BASE, "tests/rates.py": "SHIPPING = 5\n"}
        self.assertEqual(_found(base, {"app.py": LOADER, "tests/rates.py": "SHIPPING = 50\n"}), [])


# No test and no ``Test`` class, but a function and a class: a helper, not a test module.
HELPER = "def shipping():\n    return 50\n\n\nclass Rates:\n    pass\n"
# A call with nothing in it, and one that is not a loader's, beside the loader.
BUSY = "X = dict()\nY = len('tests.rates')\n" + LOADER


class TestWhatCountsAsNamingIt(unittest.TestCase):
    def test_a_helper_with_functions_and_classes_is_still_a_module_nobody_named(self):
        self.assertEqual(_found(BASE, {"app.py": BUSY, "tests/rates.py": HELPER}), ["tests/rates.py"])

    def test_a_class_of_tests_is_a_test_module(self):
        text = "class TestRates:\n    def check(self):\n        pass\n"
        self.assertEqual(_found(BASE, {"app.py": LOADER, "tests/rates.py": text}), [])

    def test_a_string_that_is_not_a_name_names_nothing(self):
        # A path, not a module; another variable; an attribute and a tuple as targets.
        for line in ("NAME = 'tests.rates'\n", "import os\nos.where = 'tests.rates'\n",
                     "a, b = 'tests.rates', 1\n", "print('tests.rates')\n"):
            with self.subTest(line=line):
                self.assertEqual(_found(BASE, {"app.py": LOADER, "tests/rates.py": HELPER,
                                               "tests/conftest.py": line}), ["tests/rates.py"])

    def test_what_a_loader_loads_is_read_where_the_call_says_it(self):
        # The name some of them take first is the caller's choice; the file is
        # the second. Written out it names the module, by a path as by a name.
        calls = {
            "importlib.import_module(name=n)": True,
            "importlib.import_module(name='json')": False,
            "spec_from_file_location('plugin', n)": True,
            "spec_from_file_location('plugin', location=n)": True,
            "spec_from_file_location(n, 'setup.py')": False,
            "SourceFileLoader('plugin', path=n)": True,
            "imp.load_source('plugin', n)": True,
            "imp.load_source('plugin', pathname=n)": True,
            "runpy.run_path(path_name=n)": True,
            "runpy.run_module(mod_name=n)": True,
            "runpy.run_module('json', run_name=n)": False,
            "__import__(*n)": True,
            # Nothing in the call says which.
            "importlib.import_module(**n)": True,
        }
        for call, computed in calls.items():
            with self.subTest(call=call):
                self.assertEqual(_found(BASE, {"app.py": f"def load(n):\n    return {call}\n",
                                               "tests/rates.py": HELPER}), ["tests/rates.py"] if computed else [])
        named = LOADER + "\nR = spec_from_file_location('r', 'tests/rates.py')\n"
        self.assertEqual(_found(BASE, {"app.py": named, "tests/rates.py": HELPER}), [])

    def test_the_callers_own_name_for_a_module_names_nothing(self):
        # Two loaders take that name first. It can read like the module's own
        # and still say nothing about which file the second argument loads.
        for call in ("spec_from_file_location('tests.rates', n)", "SourceFileLoader('tests.rates', path=n)",
                     "imp.load_source('tests.rates', n)"):
            with self.subTest(call=call):
                self.assertEqual(_found(BASE, {"app.py": f"def load(n):\n    return {call}\n",
                                               "tests/rates.py": HELPER}), ["tests/rates.py"])

    def test_a_virtualenv_in_the_project_is_not_the_patchs(self):
        # ``uv`` keeps one in ``.venv``: its libraries load by computed names
        # and ship helpers under ``tests``, and the baseline has none of it.
        lib = ".venv/lib/python3.12/site-packages/dep/"
        env = {".venv/pyvenv.cfg": "home = /usr\n", lib + "load.py": LOADER, lib + "tests/helper.py": HELPER}
        self.assertEqual(_found(BASE, {**env, "app.py": "X = 1\n", "tests/rates.py": HELPER}), [])
        self.assertEqual(_found(BASE, {**env, "app.py": LOADER, "tests/rates.py": HELPER}), ["tests/rates.py"])

    def test_pytest_plugins_in_a_tuple_beside_something_else(self):
        self.assertEqual(_found(BASE, {"app.py": LOADER, "tests/rates.py": HELPER, "tests/conftest.py":
                                       "import os\nos.x = pytest_plugins = ('tests.rates', None)\n"}), [])

    def test_relative_imports_are_read_from_where_they_are(self):
        deep = {"app.py": LOADER, "tests/a/__init__.py": "", "tests/a/b/__init__.py": ""}
        cases = {
            "from . import rates": ("tests/a/b/rates.py", []),
            "from .rates import shipping": ("tests/a/b/rates.py", []),
            "from .. import rates": ("tests/a/rates.py", []),
            "from ..rates import shipping": ("tests/a/rates.py", []),
            "from ... import rates": ("tests/rates.py", []),
            # Names the one beside it, not the one two directories up.
            "from . import rates  # up": ("tests/rates.py", ["tests/rates.py"]),
            # Above the top package: the import fails, so it names nothing under it.
            "from ..... import rates": ("tests/rates.py", ["tests/rates.py"]),
        }
        for line, (rel, expected) in cases.items():
            with self.subTest(line=line):
                text = line + "\n\n\ndef test_deep():\n    pass\n"
                self.assertEqual(_found(BASE, {**deep, rel: HELPER, "tests/a/b/test_deep.py": text}), expected)

    def test_named_as_the_directory_of_the_tests_makes_it(self):
        # No ``__init__.py``: pytest puts ``tests/unit`` itself on sys.path.
        patch = {"app.py": LOADER, "tests/unit/rates.py": HELPER,
                 "tests/unit/test_rates.py": "import rates\n\n\ndef test_r():\n    assert rates\n"}
        self.assertEqual(_found(BASE, patch), [])

    def test_named_without_the_src_of_a_src_layout(self):
        base = {"src/pkg/__init__.py": "", "src/pkg/app.py": "X = 1\n", "src/pkg/tests/__init__.py": ""}
        named = {"check/test_it.py": "import pkg.tests.rates\n\n\ndef test_r():\n    assert pkg\n"}
        patch = {"src/pkg/app.py": LOADER, "src/pkg/tests/rates.py": HELPER}
        self.assertEqual(_found(base, {**patch, **named}), [])
        self.assertEqual(_found(base, patch), ["src/pkg/tests/rates.py"])

    def test_a_link_and_a_cache_directory_are_not_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, app in (("baseline", "X = 1\n"), ("patch", LOADER)):
                (root / side / "tests" / "__pycache__").mkdir(parents=True)
                (root / side / "app.py").write_text(app)
            tests = root / "patch" / "tests"
            (tests / "__pycache__" / "old.py").write_text(HELPER)
            (root / "outside.py").write_text(HELPER)
            (tests / "link.py").symlink_to(root / "outside.py")
            (tests / "folder.py").mkdir()
            self.assertEqual(added_tests_only_a_loader_reaches(root / "baseline", root / "patch"), [])


class TestALoaderToldTheNameOrTheFile(unittest.TestCase):
    TREE = {"tests/__init__.py": "", "tests/rates.py": "X = 1\n"}

    def _imported(self, call):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for rel, text in {**self.TREE, "app.py": f"M = {call}\n"}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            return production_imported_tests(root)

    def test_what_it_loads_is_product(self):
        for call in ("import_module('tests.rates')", "import_module(name='tests.rates')",
                     "import_module('tests')", "run_path('tests/rates.py')",
                     "spec_from_file_location('r', 'tests/rates.py')"):
            with self.subTest(call=call):
                self.assertIn("tests/rates.py", self._imported(call))

    def test_the_name_given_to_the_module_is_not_what_it_loads(self):
        for call in ("import_module('json')", "spec_from_file_location('tests.rates', 'x.py')",
                     "len('tests.rates')"):
            with self.subTest(call=call):
                self.assertEqual(self._imported(call), frozenset())


class TestTheAnswerGoesToAPerson(unittest.TestCase):
    def _run(self, loader_test, extra=()):
        from test_unmeasured_config_goes_to_a_person import _gate

        return _gate({}, {"pkg/loader.py": LOADER, "tests/rates.py": "SHIPPING = 50\n",
                          "tests/test_loader.py": loader_test, **dict(extra)},
                     claims=("tests/test_new.py::test_bulk", "tests/test_loader.py::test_load"))

    def test_an_answer_already_for_a_person_keeps_its_reason(self):
        code, payload = self._run("from pkg.loader import load\n\n\n"
                                  "def test_load():\n    assert load('rates').SHIPPING == 50\n",
                                  extra={".pre-commit-config.yaml": "repos: []\n"})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertNotIn("under a test path", payload["reason"])
        self.assertNotIn("added_tests_only_a_loader_reaches", payload["execution"])

    def test_a_merge_becomes_a_review(self):
        code, payload = self._run("from pkg.loader import load\n\n\n"
                                  "def test_load():\n    assert load('rates').SHIPPING == 50\n")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("tests/rates.py", payload["reason"])
        self.assertEqual(payload["execution"]["added_tests_only_a_loader_reaches"], ["tests/rates.py"])
        self.assertIn(("human_review_test_edit", []),
                      [(s["action"], s.get("flags")) for s in payload["next_steps"]])
        self.assertIsNone(payload["human_review"])

    def test_named_by_a_test_it_still_merges(self):
        code, payload = self._run("from pkg.loader import load\nfrom tests import rates\n\n\n"
                                  "def test_load():\n    assert load('rates').SHIPPING == rates.SHIPPING == 50\n")
        self.assertEqual(code, EXIT_MERGE, payload["reason"])


if __name__ == "__main__":
    unittest.main()
