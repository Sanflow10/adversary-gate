"""The coverage pass's own boundary: where it may write, and what it says (3.1.0)."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.integrations import coverage_pass  # noqa: E402
from adversary_gate.sandbox.runner import resolve_sandbox  # noqa: E402

# No plugin from this machine's environment: one writes its own files into the
# repository, and the log tests count what was written.
_COMMAND = (f"{sys.executable} -c \"import os, sys; "
            "os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD'] = '1'; import pytest; "
            "open(os.environ['COVERAGE_JSON'], 'w').write('{}'); "
            "sys.exit(pytest.main(['-q', '-p', 'no:cacheprovider']))\"")


class _Pass(unittest.TestCase):
    def _needs_bwrap(self) -> None:
        # Asked when the test runs, not when it is collected: a probe that
        # raises then fails this test instead of hiding the file from pytest.
        if resolve_sandbox("auto", sys.executable)[0] != "bwrap":
            self.skipTest("bwrap cannot run here")

    def _repo(self, test_body: str = "") -> Path:
        root = Path(tempfile.mkdtemp(prefix="ag-boundary-"))
        self.addCleanup(shutil.rmtree, root, True)
        self.root = root
        repo = root / "repo"
        repo.mkdir()
        (repo / "test_calc.py").write_text("import pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                                           "def test_ok():\n    assert True\n" + test_body)
        return repo

    def _run(self, repo: Path, *extra: str, out=None, env=None):
        out_err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}), \
                contextlib.redirect_stdout(out_err[0]), contextlib.redirect_stderr(out_err[1]):
            code = coverage_pass.main(["--repo", str(repo), "--out-dir", str(out or self.root / "cov"),
                                       "--command", _COMMAND, "--python", sys.executable, *extra])
        return code, out_err[0].getvalue(), out_err[1].getvalue()


class TestTheReportGoesOutsideTheRepository(_Pass):
    def test_an_out_dir_inside_the_repository_is_a_usage_error(self):
        repo = self._repo()
        for out in (repo / "cov", repo):
            with self.subTest(out=out.name):
                code, _, err = self._run(repo, "--sandbox", "none", out=out)
                self.assertEqual(code, 3, err)
                self.assertIn("--out-dir must be outside --repo", err)
        self.assertFalse((repo / "cov").exists())

    def test_a_directory_beside_it_with_the_same_prefix_is_outside(self):
        repo = self._repo()
        code, _, err = self._run(repo, "--sandbox", "none", out=self.root / "repo-cov")
        self.assertEqual(code, 0, err)
        self.assertTrue((self.root / "repo-cov" / "coverage.json").is_file())


class TestAPassWithNoSandboxSaysSo(_Pass):
    def test_none_asked_for(self):
        code, out, err = self._run(self._repo(), "--sandbox", "none", env={"GITHUB_ACTIONS": ""})
        self.assertEqual(code, 0, err)
        self.assertIn("warning: the coverage pass runs the patch's tests with no sandbox "
                      "(no sandbox was asked for)", err)
        self.assertNotIn("::warning", out)

    def test_auto_that_falls_back_names_the_reason(self):
        with mock.patch.object(coverage_pass, "resolve_sandbox",
                               return_value=("none", "bwrap is not on PATH")):
            code, _, err = self._run(self._repo(), "--sandbox", "auto")
        self.assertEqual(code, 0, err)
        self.assertIn("with no sandbox (bwrap is not on PATH)", err)

    def test_the_job_log_gets_a_warning_too(self):
        code, out, err = self._run(self._repo(), "--sandbox", "none", env={"GITHUB_ACTIONS": "true"})
        self.assertEqual(code, 0, err)
        self.assertIn("::warning title=AdversaryGate::the coverage pass runs the patch's tests "
                      "with no sandbox", out)

    def test_a_sandboxed_pass_says_nothing(self):
        self._needs_bwrap()
        code, out, err = self._run(self._repo(), "--sandbox", "bwrap", env={"GITHUB_ACTIONS": "true"})
        self.assertEqual(code, 0, err)
        self.assertNotIn("no sandbox", err + out)


class TestTheRepositorysGitIsReadOnly(_Pass):
    def setUp(self):
        self._needs_bwrap()

    def test_a_test_cannot_write_into_git(self):
        repo = self._repo("\n\ndef test_git():\n"
                          "    import pytest\n"
                          "    for rel in ('config', 'hooks/post-checkout'):\n"
                          "        with pytest.raises(OSError):\n"
                          "            (HERE / '.git' / rel).write_text('x')\n")
        (repo / ".git" / "hooks").mkdir(parents=True)
        (repo / ".git" / "config").write_text("[core]\n")
        code, _, err = self._run(repo, "--sandbox", "bwrap")
        self.assertEqual(code, 0, err)
        self.assertEqual((repo / ".git" / "config").read_text(), "[core]\n")
        self.assertFalse((repo / ".git" / "hooks" / "post-checkout").exists())

    def test_a_repository_without_git_still_runs(self):
        code, _, err = self._run(self._repo(), "--sandbox", "bwrap")
        self.assertEqual(code, 0, err)


class TestTheLogNamesWhatWasRemoved(_Pass):
    def _written(self, count: int) -> str:
        code, _, err = self._run(self._repo("\n\ndef test_write():\n"
                                            f"    for i in range({count}):\n"
                                            "        (HERE / f'out{i}.log').write_text('x')\n"),
                                 "--sandbox", "none")
        self.assertEqual(code, 0, err)
        return err

    def test_three_files_are_all_named(self):
        err = self._written(3)
        self.assertIn("removed 3 file(s) coverage-command wrote into the repository "
                      "(out0.log, out1.log, out2.log)", err)
        self.assertNotIn("more)", err)

    def test_more_than_three_are_counted(self):
        self.assertIn("removed 5 file(s) coverage-command wrote into the repository "
                      "(out0.log, out1.log, out2.log (+2 more))", self._written(5))


if __name__ == "__main__":
    unittest.main()
