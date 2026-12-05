"""The fixture of the Action's end-to-end jobs merges, run through the CLI (4.0.0).

The jobs take 20 minutes and say little when they fail; this takes seconds. On
the release's first CI run they were INCONCLUSIVE: ``pip install .`` had left
the package in ``build/lib``, and a test of the project names a ``lib`` folder.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PROJECT = {
    "gate_fixture/__init__.py": "",
    "gate_fixture/calc.py": "def add(a, b):\n    return a + b\n",
    "gate_fixture/test_calc.py": "from gate_fixture.calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n",
    "src/tool/__init__.py": "VERSION = 1\n",
    "tests/test_paths.py": "def test_where():\n    assert 'lib/python3'\n",
}
CHANGE = {"gate_fixture/calc.py": "def add(a, b):\n    return (a + b)\n"}


@unittest.skipUnless(importlib.util.find_spec("coverage"), "coverage.py is not installed")
class TestTheFixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ag-fixture-")
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name)

    def write(self, root, files):
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)

    def decide(self, extra):
        before, after = self.top / "before", self.top / "after"
        self.write(before, PROJECT)
        self.write(after, {**PROJECT, **CHANGE})
        diff = subprocess.run(["git", "diff", "--no-index", "--no-renames", "before/gate_fixture/calc.py",
                               "after/gate_fixture/calc.py"], cwd=self.top, capture_output=True, text=True).stdout
        (self.top / "change.diff").write_text(diff.replace("a/before/", "a/").replace("b/after/", "b/"))
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "COVERAGE_FILE": str(self.top / ".coverage")}
        for args in (["run", "-m", "pytest", "-q", "-p", "no:cacheprovider", "gate_fixture"],
                     ["json", "-o", str(self.top / "coverage.json")]):
            subprocess.run([sys.executable, "-m", "coverage", *args], cwd=after, env=env,
                           capture_output=True, check=args[0] == "json")
        self.write(after, extra)  # what the install leaves, after the coverage pass as in the Action
        run = subprocess.run(
            [sys.executable, "-m", "adversary_gate.cli", "--baseline", str(before), "--patch", str(after),
             "--test-path", "gate_fixture/test_calc.py", "--test-id", "test_add",
             "--full-suite-path", "gate_fixture", "--diff", str(self.top / "change.diff"),
             "--coverage-json", str(self.top / "coverage.json"), "--strength-confidence", "0",
             "--sandbox", "none", "--evidence-log", str(self.top / "evidence.jsonl")],
            cwd=self.top, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, capture_output=True, text=True)
        answer = json.loads(run.stdout)
        return run.returncode, answer["decision"], answer.get("reason")

    def test_a_one_line_change_merges(self):
        self.assertEqual(self.decide({})[:2], (0, "merge"))

    def test_with_the_copy_pip_install_leaves(self):
        code, decision, reason = self.decide({"build/lib/tool/__init__.py": PROJECT["src/tool/__init__.py"]})
        self.assertEqual((code, decision), (0, "merge"), reason)

    def test_a_copy_that_differs_is_still_refused(self):
        code, decision, reason = self.decide({"build/lib/tool/__init__.py": "VERSION = 2\n"})
        self.assertEqual((code, decision), (2, "inconclusive"))
        self.assertIn("build/lib/tool", reason)


if __name__ == "__main__":
    unittest.main()
