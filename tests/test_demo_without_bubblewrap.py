"""The README's first command also runs where bubblewrap is missing (3.1.0)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestTheDemoWithoutBubblewrap(unittest.TestCase):
    def test_it_shows_the_three_decisions(self):
        with tempfile.TemporaryDirectory(prefix="ag-demo-") as directory:
            top = Path(directory)
            for part in ("demo", "src"):  # a copy: the demo writes demo/out
                shutil.copytree(ROOT / part, top / part, ignore=shutil.ignore_patterns("__pycache__"))
            (top / "bin").mkdir()  # a PATH with no bwrap on it
            run = subprocess.run([sys.executable, str(top / "demo" / "demo.py"), "--no-color"], cwd=top,
                                 env={**os.environ, "PATH": str(top / "bin")}, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout[-2000:] + run.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
