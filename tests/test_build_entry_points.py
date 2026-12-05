"""What a build, an install or another runner starts goes to a person (4.0.0)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.core import path_policy  # noqa: E402

ENTRY_POINTS = ("setup.py", "noxfile.py", "MANIFEST.in", "docs/conf.py", "Makefile", "tools/Makefile",
                "GNUmakefile", "rules.mk", "justfile", "Justfile", "Taskfile.yml", "Taskfile.yaml",
                ".gitlab-ci.yml", "Jenkinsfile", "azure-pipelines.yml", ".circleci/config.yml",
                ".readthedocs.yaml", ".readthedocs.yml")


class TestEntryPoints(unittest.TestCase):
    def changed(self, patch):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, files in (("baseline", {}), ("patch", patch)):
                for rel, text in {"calc.py": "x = 1\n", **files}.items():
                    (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / rel).write_text(text)
            return path_policy.changed_outside_tests(root / "baseline", root / "patch")

    def test_each_is_named(self):
        for rel in ENTRY_POINTS:
            with self.subTest(rel):
                self.assertEqual(self.changed({rel: "x\n"}), [rel])

    def test_names_like_them_are_not(self):
        self.assertEqual(self.changed({"pkg/setup.py.txt": "x\n", "src/setup_helpers.py": "x\n",
                                       "pkg/conf.py": "x\n", "docs/index.md": "x\n"}), [])


if __name__ == "__main__":
    unittest.main()
