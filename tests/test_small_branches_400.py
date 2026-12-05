"""Branches of 4.0.0's changes that the end-to-end tests do not reach."""

from __future__ import annotations

import argparse
import inspect
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import _next_steps  # noqa: E402
from adversary_gate.core.gate import Gate  # noqa: E402
from adversary_gate.core import path_policy  # noqa: E402
from adversary_gate.core.path_policy import (  # noqa: E402
    _named_by_harness, _same_entry, changed_outside_tests, harness_drift)
from adversary_gate.core.types import CriticClaim, Decision  # noqa: E402
from adversary_gate.integrations import coverage_pass, gitevidence, mcp_server  # noqa: E402
from adversary_gate.sandbox import runner  # noqa: E402

UNREADABLE = os.geteuid() == 0  # root reads a file with no permissions


class _Dir(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ag-branches-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _write(self, files: dict) -> None:
        for rel, text in files.items():
            (self.dir / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / rel).write_text(text)

    def _locked(self, rel: str) -> Path:
        path = self.dir / rel
        path.chmod(0)
        self.addCleanup(path.chmod, 0o644)
        return path


class TestTheReviewStepForARewrittenTest(unittest.TestCase):
    def _why(self, changed: list) -> str:
        args = argparse.Namespace(coverage_floor=0.8, diff=None, coverage_json=None)
        steps = _next_steps(Decision.INCONCLUSIVE, [], None, args, coverage_ratio=1.0,
                            mutation={"rewritten_tests_unmeasured": ["tests/test_calc.py"],
                                      "changed_files": changed})
        return [s["why"] for s in steps if s["action"] == "human_review_test_edit"][0]

    def test_beside_a_source_change(self):
        self.assertTrue(self._why(["calc.py"]).startswith("the patch changed tests the baseline shipped;"))

    def test_with_no_source_change(self):
        self.assertTrue(self._why([]).startswith("the patch changed only tests the baseline shipped;"))


@unittest.skipIf(UNREADABLE, "root reads a file with no permissions")
class TestAnUnreadableFile(_Dir):
    def test_one_acting_outside_the_tests_counts_as_changed(self):
        self._write({"baseline/calc.py": "x = 1\n", "patch/calc.py": "x = 1\n", "patch/CODEOWNERS": "* @x\n"})
        self._locked("patch/CODEOWNERS")
        self.assertEqual(changed_outside_tests(self.dir / "baseline", self.dir / "patch"), ["CODEOWNERS"])

    def test_an_installed_module_that_cannot_be_read_is_not_the_same(self):
        self._write({"tree/agdep.py": "VALUE = 1\n", "site/agdep.py": "VALUE = 1\n"})
        self.assertTrue(_same_entry(self.dir / "tree" / "agdep.py", str(self.dir / "site" / "agdep.py")))
        self._locked("site/agdep.py")
        self.assertFalse(_same_entry(self.dir / "tree" / "agdep.py", str(self.dir / "site" / "agdep.py")))


class TestWhatTheHarnessNames(_Dir):
    def test_a_test_file_in_a_skipped_directory_names_nothing(self):
        self._write({"tests/test_a.py": "P = 'shown'\n", "node_modules/x/test_b.py": "P = 'hidden'\n"})
        words = _named_by_harness(self.dir)
        self.assertIn("shown", words)
        self.assertNotIn("hidden", words)


class TestNoModuleAddedAsksNothing(_Dir):
    def test_the_interpreter_is_not_asked(self):
        self._write({"baseline/calc.py": "x = 1\n", "patch/calc.py": "x = 2\n"})
        with mock.patch.object(path_policy, "installed_modules") as asked:
            self.assertEqual(harness_drift(self.dir / "baseline", self.dir / "patch"), [])
        asked.assert_not_called()


class TestTheGateAsksTheProjectsInterpreter(_Dir):
    def test_a_plugin_only_that_interpreter_has(self):
        """The plugins are the ones of the interpreter in ``run_kwargs``, not the gate's."""
        site = self.dir / "site"
        info = "site/agonlyplug-1.0.dist-info/"
        self._write({info + "METADATA": "Metadata-Version: 2.1\nName: agonlyplug\nVersion: 1.0\n",
                     info + "entry_points.txt": "[pytest11]\nagonly = agonlyplug\n"})
        python = self.dir / "project-python"
        python.write_text(f'#!/bin/sh\nPYTHONPATH="{site}" exec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        test = "def test_ok():\n    assert True\n"
        self._write({"baseline/tests/test_a.py": test, "patch/tests/test_a.py": test,
                     "patch/agonlyplug.py": "def pytest_runtest_makereport(item, call):\n    pass\n"})
        path_policy.plugin_modules.cache_clear()
        self.addCleanup(path_policy.plugin_modules.cache_clear)
        verdict = Gate([]).verify_claim(CriticClaim("tests/test_a.py", "test_ok"), self.dir / "baseline",
                                        self.dir / "patch", run_kwargs={"python": str(python)})
        self.assertIn("agonlyplug.py: added by the patch on pytest's import path", verdict.reason)


class TestTheCoveragePassAndASymlinkedGit(_Dir):
    def _readonly(self) -> list:
        self._write({"repo/test_calc.py": "def test_ok():\n    pass\n", "elsewhere/config": "[core]\n"})
        seen = {}

        def run_test(*_a, **kw):
            seen.update(kw)
            raise RuntimeError("stop here")

        with mock.patch.object(coverage_pass, "run_test", side_effect=run_test), \
                mock.patch("sys.stderr"):
            code = coverage_pass.main(["--repo", str(self.dir / "repo"), "--out-dir", str(self.dir / "cov"),
                                       "--command", "true", "--python", sys.executable, "--sandbox", "none"])
        self.assertEqual(code, 4)
        return seen["readonly"]

    def test_a_real_git_directory_is_read_only(self):
        (self.dir / "repo" / ".git").mkdir(parents=True)
        self.assertIn((self.dir / "repo" / ".git").resolve(), [Path(p).resolve() for p in self._readonly()])

    def test_a_symlink_is_not_bound(self):
        (self.dir / "repo").mkdir(parents=True)
        (self.dir / "repo" / ".git").symlink_to(self.dir / "elsewhere", target_is_directory=True)
        self.assertNotIn(".git", [Path(p).name for p in self._readonly()])


class TestDefaults(unittest.TestCase):
    def test_evidence_is_prepared_under_auto_unless_asked(self):
        self.assertEqual(inspect.signature(gitevidence.prepare).parameters["sandbox"].default, "auto")

    def test_the_policy_says_nothing_runs_without_a_pin_when_one_is_required(self):
        with mock.patch.dict(os.environ, {"ADVERSARY_GATE_REQUIRE_PINNED_BASE": "1"}, clear=False):
            for name in ("ADVERSARY_GATE_BASE_REF", "ADVERSARY_GATE_POLICY"):
                os.environ.pop(name, None)
            baseline = mcp_server.gate_policy()["baseline"]
        self.assertTrue(baseline.startswith("not pinned: verify_repo runs nothing until"), baseline)
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ("ADVERSARY_GATE_BASE_REF", "ADVERSARY_GATE_REQUIRE_PINNED_BASE", "ADVERSARY_GATE_POLICY"):
                os.environ.pop(name, None)
            self.assertEqual(mcp_server.gate_policy()["baseline"], "chosen by the agent (not pinned)")

    def test_the_policy_names_the_pin(self):
        with mock.patch.dict(os.environ, {"ADVERSARY_GATE_BASE_REF": "origin/main"}):
            os.environ.pop("ADVERSARY_GATE_POLICY", None)
            self.assertEqual(mcp_server.gate_policy()["baseline"], "origin/main")

    def test_bwrap_missing_is_named_as_missing(self):
        with mock.patch.object(runner, "bwrap_available", return_value=False):
            self.assertEqual(runner._probe_bwrap(sys.executable), ("none", runner._NOT_ON_PATH))


if __name__ == "__main__":
    unittest.main()
