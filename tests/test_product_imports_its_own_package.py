"""``import pkg`` alone does not make pkg's tests product code (4.1.0)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_product_imported_test_edit as edited  # noqa: E402
from adversary_gate.cli import EXIT_BLOCK  # noqa: E402
import adversary_gate.verifiers.testpaths as testpaths  # noqa: E402

OWN = "import pkg\n\n\ndef main():\n    return pkg\n"


class TestTheProductImportsItsOwnPackage(unittest.TestCase):
    """``import pkg`` loads pkg's own modules, not its tests (4.1.0)."""

    def test_the_baseline_test_judges_a_rewritten_assertion(self):
        code, payload = edited._gate(OWN, edited.BROKEN, edited.BENT)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])


def _imported(tree: dict):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for rel, text in tree.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return testpaths.production_imported_tests(root)


class TestReachingATestPackageFromAModule(unittest.TestCase):
    TREE = {"pkg/__init__.py": "", "pkg/core/__init__.py": "", "pkg/core/tests/__init__.py": "",
            "pkg/core/tests/rates.py": "X = 1\n"}

    def test_through_a_name_a_from_import_bound(self):
        for line, name in (("from pkg import core", "core"), ("from pkg import core as c", "c")):
            with self.subTest(line=line):
                app = f"{line}\n\n\ndef f():\n    return getattr({name}.tests, 'rates').X\n"
                self.assertIn("pkg/core/tests/rates.py", _imported({**self.TREE, "app.py": app}))

    def test_through_a_relative_import_at_the_root(self):
        app = "from . import tests\n\n\ndef f():\n    return getattr(tests, 'rates').X\n"
        self.assertIn("tests/rates.py", _imported({"app.py": app, "tests/__init__.py": "",
                                                   "tests/rates.py": "X = 1\n"}))

    def test_through_a_loader_that_is_told_the_name_or_the_file(self):
        tree = {"tests/__init__.py": "", "tests/rates.py": "X = 1\n"}
        for call in ("import_module('tests.rates')", "import_module(name='tests.rates')",
                     "import_module('tests')", "run_path('tests/rates.py')",
                     "spec_from_file_location('r', 'tests/rates.py')"):
            with self.subTest(call=call):
                self.assertIn("tests/rates.py", _imported({**tree, "app.py": f"M = {call}\n"}))
        for call in ("import_module('json')", "spec_from_file_location('tests.rates', 'x.py')", "len('tests.rates')"):
            with self.subTest(call=call):
                self.assertEqual(_imported({**tree, "app.py": f"M = {call}\n"}), frozenset())

    def test_each_package_is_looked_at_once(self):
        # sympy has 651 test modules and names the same packages in every file.
        chain = "import pkg.core.tests\n\n\ndef f():\n    return pkg.core.tests\n"
        # other/tests is reached by nothing, so every file is read to the end.
        tree = {**self.TREE, "other/tests/test_o.py": "def test_o():\n    pass\n"}
        asked = []
        real = testpaths._test_package

        def counted(package):
            asked.append(package)
            return real(package)

        with mock.patch.object(testpaths, "_test_package", counted):
            _imported({**tree, "a.py": chain})
            once = len(asked)
            _imported({**tree, "a.py": chain, "b.py": chain, "c.py": chain})
        self.assertGreater(once, 0)
        self.assertEqual(len(asked), 2 * once)


if __name__ == "__main__":
    unittest.main()
