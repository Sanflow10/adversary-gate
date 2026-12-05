"""A coverage pass that ends in an error leaves no new file in the repository either (4.0.0)."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.integrations import coverage_pass  # noqa: E402


class TestAPassThatEndsInAnError(unittest.TestCase):
    def left_after(self, script, *more, had=()):
        with tempfile.TemporaryDirectory(prefix="ag-refused-") as directory:
            repo = Path(directory, "repo")
            repo.mkdir()
            (repo / "calc.py").write_text("x = 1\n")
            for name in had:
                (repo / name).mkdir()
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = coverage_pass.main(["--repo", str(repo), "--out-dir", str(Path(directory, "cov")),
                                           "--command", script, "--python", sys.executable,
                                           "--sandbox", "none", *more])
            self.assertEqual(code, 4, err.getvalue())
            return sorted(path.relative_to(repo).as_posix() for path in repo.rglob("*")), err.getvalue()

    def test_it_changed_a_file_the_gate_judges(self):
        left, err = self.left_after("echo 'x = 2' > calc.py; echo 1 > expected.json; echo > more.py")
        self.assertEqual(left, ["calc.py"])
        self.assertIn("changed the tree the gate judges (calc.py, more.py)", err)
        self.assertIn("removed 2 file(s)", err)

    def test_the_log_names_three_and_counts_the_rest(self):
        for names, shown in (("a b c", "removed 3 file(s) coverage-command wrote into the repository (a, b, c)\n"),
                             ("a b c d e", "removed 5 file(s) coverage-command wrote into the repository "
                                           "(a, b, c (+2 more))\n")):
            with self.subTest(names):
                left, err = self.left_after(f"touch {names}; exit 1")
                self.assertEqual(left, ["calc.py"])
                self.assertIn(shown, err)

    def test_no_folder_it_made_is_left(self):
        for script in ("mkdir -p golden/sub; touch golden/sub/a golden/b; exit 1", "mkdir -p golden/sub; exit 1",
                       "mkdir -p golden/sub; ln -s golden more; exit 1"):
            with self.subTest(script):
                self.assertEqual(self.left_after(script)[0], ["calc.py"])

    def test_a_pipe_in_a_folder_it_made_does_not_stop_the_pass(self):
        left, err = self.left_after("mkdir -p golden/sub; mkfifo golden/pipe; exit 1")
        self.assertEqual(left, ["calc.py", "golden", "golden/pipe"])
        self.assertIn("failed (exit 1)", err)

    def test_folders_that_were_there_stay(self):
        left, _ = self.left_after("touch kept/a .git/a; mkdir .git/b; exit 1", had=("kept", ".git"))
        self.assertEqual(left, [".git", ".git/a", ".git/b", "calc.py", "kept"])

    def test_it_failed_or_ran_out_of_time(self):
        for script, more, why in (("echo 1 > expected.json; exit 1", (), "failed (exit 1)"),
                                  ("echo 1 > expected.json; sleep 60", ("--timeout", "1"), "ran past 1 s")):
            with self.subTest(why):
                left, err = self.left_after(script, *more)
                self.assertEqual(left, ["calc.py"])
                self.assertIn(why, err)


if __name__ == "__main__":
    unittest.main()
