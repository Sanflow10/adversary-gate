"""The project's own pytest options do not hide pytest's count line (4.0.0).

The runner reads pytest's closing count line (``3 passed in 0.01s``) to tell a
run that passed from one where nothing ran. pytest puts the project's
``addopts`` before the gate's command line, so ``-q`` there stacked on the
gate's own ``-q`` and silenced the line, and ``--color=yes`` put colour codes
in front of it: every claim read as "no tests collected".
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SRC)

from adversary_gate.cli import _skipped  # noqa: E402
from adversary_gate.sandbox.runner import _nothing_passed, run_test, summary_lines  # noqa: E402

TEST = "def test_ok():\n    assert 1 + 1 == 2\n"
GREEN = "\x1b[32m\x1b[1m"
RESET = "\x1b[0m"


def _run(config_name: str, config: str) -> int:
    root = Path(tempfile.mkdtemp())
    try:
        (root / "tests").mkdir()
        (root / "tests" / "test_x.py").write_text(TEST)
        (root / config_name).write_text(config)
        return run_test(root, "tests/test_x.py", "test_ok", sandbox="none").exit_code
    finally:
        shutil.rmtree(root, ignore_errors=True)


class TestTheProjectsAddoptsKeepACountLine(unittest.TestCase):
    def test_quiet_in_pytest_ini(self):
        self.assertEqual(_run("pytest.ini", "[pytest]\naddopts = -q\n"), 0)

    def test_quiet_twice_in_pytest_ini(self):
        self.assertEqual(_run("pytest.ini", "[pytest]\naddopts = -qq\n"), 0)

    def test_quiet_in_pyproject(self):
        self.assertEqual(_run("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-ra -q"\n'), 0)

    def test_colour_in_pytest_ini(self):
        # A plugin that wraps stdout (colorama, which seleniumbase starts) strips
        # the codes on its own; left out, the codes reach the output as they do
        # on a machine without it.
        self.assertEqual(
            _run("pytest.ini", "[pytest]\naddopts = --color=yes -p no:seleniumbase\n"), 0)

    def test_options_that_never_hid_it_still_pass(self):
        for addopts in ("-ra", "-v", "-vv", "-rA -v"):
            with self.subTest(addopts=addopts):
                self.assertEqual(_run("pytest.ini", f"[pytest]\naddopts = {addopts}\n"), 0)

    def test_a_skip_is_still_nothing_passed(self):
        root = Path(tempfile.mkdtemp())
        try:
            (root / "pytest.ini").write_text("[pytest]\naddopts = -q --color=yes -p no:seleniumbase\n")
            (root / "test_s.py").write_text(
                "import pytest\n\n\n@pytest.mark.skip\ndef test_s():\n    pass\n")
            self.assertEqual(run_test(root, "test_s.py", "test_s", sandbox="none").exit_code, 5)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class TestAColouredCountLineIsRead(unittest.TestCase):
    """``--full-suite-command`` output reaches the same readers, colour and all."""

    def test_a_coloured_pass(self):
        out = f"..\n{GREEN}2 passed{RESET}{GREEN} in 0.01s{RESET}\n"
        self.assertEqual(_nothing_passed(0, out), 0)

    def test_a_coloured_skip_is_still_nothing_passed(self):
        self.assertEqual(_nothing_passed(0, f"s\n{GREEN}1 skipped in 0.01s{RESET}\n"), 5)

    def test_coloured_skips_are_counted(self):
        out = f"{GREEN}3 passed{RESET}, \x1b[33m2 skipped{RESET}{GREEN} in 0.40s{RESET}\n"
        self.assertEqual(_skipped(out), 2)

    def test_only_count_lines_are_counted(self):
        out = "E   assert '9 skipped' == 'x'\n1 passed, 1 skipped in 0.10s\n"
        self.assertEqual(_skipped(out), 1)

    def test_a_line_indented_by_a_wrapper(self):
        self.assertEqual(summary_lines("noise\n\t 1 passed in 0.01s\n"), ["1 passed in 0.01s"])


if __name__ == "__main__":
    unittest.main()
