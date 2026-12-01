"""An interpreter reached through links runs inside bwrap (3.1.0)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.sandbox.runner import _links_on_the_way, bwrap_prefix  # noqa: E402


def _bwrap_runs() -> bool:
    if not shutil.which("bwrap"):
        return False
    with tempfile.TemporaryDirectory() as directory:
        probe = subprocess.run(bwrap_prefix(Path(directory)) + ["/bin/true"], capture_output=True)
    return probe.returncode == 0


class _Chain(unittest.TestCase):
    """venv/bin/python -> link/bin/python, link -> real, real/bin/python -> the system's."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name).resolve()
        (self.top / "real" / "bin").mkdir(parents=True)
        (self.top / "real" / "bin" / "python").symlink_to(os.path.realpath(sys.executable))
        (self.top / "link").symlink_to("real")  # relative, as uv may write it
        (self.top / "venv" / "bin").mkdir(parents=True)
        (self.top / "venv" / "bin" / "python").symlink_to(self.top / "link" / "bin" / "python")
        self.python = str(self.top / "venv" / "bin" / "python")
        self.repo = self.top / "repo"
        self.repo.mkdir()


class TestTheLinks(_Chain):
    def test_each_link_on_the_way_is_found(self):
        self.assertEqual(_links_on_the_way(self.python)[:3], [
            (str(self.top / "link" / "bin" / "python"), str(self.top / "venv" / "bin" / "python")),
            ("real", str(self.top / "link")),
            (os.path.realpath(sys.executable), str(self.top / "real" / "bin" / "python")),
        ])

    def test_a_loop_ends(self):
        (self.top / "a").symlink_to("b")
        (self.top / "b").symlink_to("a")
        found = _links_on_the_way(str(self.top / "a" / "x"))  # returns, as the kernel gives up
        self.assertEqual({link for _, link in found}, {str(self.top / "a"), str(self.top / "b")})

    def test_with_no_python_named_the_gates_own_is_followed(self):
        if not shutil.which("bwrap"):
            self.skipTest("bwrap not installed")
        with mock.patch.object(sys, "executable", self.python):
            argv = bwrap_prefix(self.repo)
        self.assertIn(["--symlink", "real", str(self.top / "link")],
                      [argv[i:i + 3] for i in range(len(argv) - 2)])

    def test_the_folder_of_a_link_is_not_bound(self):
        argv = bwrap_prefix(self.repo, python=self.python) if shutil.which("bwrap") else []
        if not argv:
            self.skipTest("bwrap not installed")
        bound = [part for flag, part in zip(argv, argv[1:]) if flag in ("--bind", "--ro-bind")]
        self.assertNotIn(str(self.top), bound)
        self.assertIn(["--symlink", "real", str(self.top / "link")],
                      [argv[i:i + 3] for i in range(len(argv) - 2)])


class TestItRuns(_Chain):
    def setUp(self):
        # Asked here, not at collection: a probe that raises fails this test
        # instead of hiding the file from pytest.
        if not _bwrap_runs():
            self.skipTest("bwrap cannot run in this environment")
        super().setUp()
    def test_the_interpreter_starts_inside(self):
        run = subprocess.run(bwrap_prefix(self.repo, python=self.python) + [self.python, "-c", "print('in')"],
                             capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout), (0, "in\n"), run.stderr)


if __name__ == "__main__":
    unittest.main()
