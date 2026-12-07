"""A module added under a test path that only a computed name reaches (4.1.0).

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
from adversary_gate.verifiers.testpaths import added_tests_only_a_loader_reaches  # noqa: E402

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


class TestTheAnswerGoesToAPerson(unittest.TestCase):
    def _run(self, loader_test):
        import test_suite_red_on_both_sides as harness

        old_claims = harness.CLAIMS
        harness.CLAIMS = [*old_claims, "tests/test_loader.py::test_load"]
        try:
            return harness._gate(harness.FIXED, extra_patch={
                "pkg/loader.py": LOADER, "tests/rates.py": "SHIPPING = 50\n",
                "tests/test_loader.py": loader_test})
        finally:
            harness.CLAIMS = old_claims

    def test_a_merge_becomes_a_review(self):
        code, payload = self._run("from pkg.loader import load\n\n\n"
                                  "def test_load():\n    assert load('rates').SHIPPING == 50\n")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("tests/rates.py", payload["reason"])
        self.assertEqual(payload["execution"]["added_tests_only_a_loader_reaches"], ["tests/rates.py"])
        self.assertIn("human_review_test_edit", [s["action"] for s in payload["next_steps"]])
        self.assertIsNone(payload["human_review"])

    def test_named_by_a_test_it_still_merges(self):
        code, payload = self._run("from pkg.loader import load\nfrom tests import rates\n\n\n"
                                  "def test_load():\n    assert load('rates').SHIPPING == rates.SHIPPING == 50\n")
        self.assertEqual(code, EXIT_MERGE, payload["reason"])


if __name__ == "__main__":
    unittest.main()
