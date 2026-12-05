"""``pip install .`` in the checkout leaves the package in ``build/lib`` (3.1.0)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.core import path_policy  # noqa: E402


class TestACopyPipLeaves(unittest.TestCase):
    BASE = {"src/pkg/__init__.py": "", "src/pkg/a.py": "A = 1\n", "src/pkg/data.txt": "d\n", "src/one.py": "B = 1\n",
            "tests/test_a.py": "import pkg, one\nWHERE = 'lib/python3'\n"}
    PATCH = {**BASE, "src/pkg/a.py": "A = 2\n", "src/one.py": "B = 2\n"}
    COPY = {"build/lib/pkg/__init__.py": "", "build/lib/pkg/a.py": "A = 2\n", "build/lib/one.py": "B = 2\n"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ag-copy-")
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def found(self, extra, base=None):
        for side, files in (("baseline", self.BASE), ("patch", {**self.PATCH, **extra})):
            shutil.rmtree(self.dir / side, True)
            for rel, text in {**files, **(base or {})}.items():
                path = self.dir / side / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        return sorted(v.path for v in path_policy.harness_drift(self.dir / "baseline", self.dir / "patch", sys.executable))

    def test_the_patchs_own_code_is_left_alone(self):
        for extra in (self.COPY, {**self.COPY, "build/lib/pkg/data.txt": "d\n"},
                      {**self.COPY, "build/lib/pkg/__pycache__/a.cpython-312.pyc": "x"}):
            with self.subTest(sorted(extra)):
                self.assertEqual(self.found(extra), [])

    def test_anything_else_is_not_a_copy(self):
        for name, extra in (
            ("build/lib/pkg", {"build/lib/pkg/a.py": "A = 1\n"}),
            ("build/lib/pkg", {"build/lib/pkg/data.txt": "other\n"}),
            ("build/lib/pkg", {"build/lib/pkg/b.py": "C = 1\n"}),
            ("build/lib/pkg", {"src/pkg/b.py": "C = 1\n"}),
            ("build/lib/one.py", {"build/lib/one.py": "B = 1\n"}),
        ):
            with self.subTest(extra):
                self.assertEqual(self.found({**self.COPY, **extra}), [name])

    def test_a_copy_of_one_of_two_is_not_enough(self):
        old = {"old/one.py": "B = 0\n"}
        self.assertEqual(self.found(self.COPY, old), ["build/lib/one.py"])
        self.assertEqual(self.found({**self.COPY, "build/lib/one.py": "B = 0\n"}, old), ["build/lib/one.py"])

    def test_one_with_a_link_inside(self):
        self.assertEqual(self.found(self.COPY), [])
        copy, original = self.dir / "patch/build/lib/pkg", self.dir / "patch/src/pkg"
        self.assertTrue(path_policy._is_a_copy(copy, original))
        (copy / "more").symlink_to(self.dir)
        self.assertFalse(path_policy._is_a_copy(copy, original))

    def test_one_that_cannot_be_read(self):
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.assertFalse(path_policy._is_a_copy(Path(__file__), Path(__file__)))
        self.assertTrue(path_policy._is_a_copy(Path(__file__), Path(__file__)))


if __name__ == "__main__":
    unittest.main()
