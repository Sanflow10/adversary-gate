"""The MCP baseline: pinned by default, and an agent's own only on the default branch (4.0.0)."""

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

from adversary_gate.integrations import mcp_server  # noqa: E402
from adversary_gate.integrations.gitevidence import EvidenceError  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}
NAMES = ("ADVERSARY_GATE_POLICY", "ADVERSARY_GATE_BASE_REF", "ADVERSARY_GATE_PYTHON",
         "ADVERSARY_GATE_REQUIRE_PINNED_BASE", "ADVERSARY_GATE_ALLOW_LOCAL_PIN")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout.strip()


class _Repo(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in NAMES:
            os.environ.pop(name, None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "calc.py").write_text("X = 1\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "c1")
        self.c1 = _git(self.repo, "rev-parse", "HEAD")
        # A branch left behind at c1, pushed; main moves on with the test.
        _git(self.repo, "update-ref", "refs/remotes/origin/velha", "HEAD")
        (self.repo / "test_calc.py").write_text("def test_x():\n    assert True\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "c2")
        self.c2 = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    def _verify(self, **kwargs):
        with mock.patch.object(mcp_server, "prepare", side_effect=EvidenceError("reached")) as fake:
            result = mcp_server.verify_repo(str(self.repo), **kwargs)
        return result, fake.call_args.args[1] if fake.called else None


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestThePinWhenRequired(_Repo):
    def test_nothing_runs_without_one(self):
        for value in ("1", "yes", "true"):
            with self.subTest(value=value):
                os.environ["ADVERSARY_GATE_REQUIRE_PINNED_BASE"] = value
                result, reached = self._verify(base_ref="origin/main")
                self.assertIsNone(reached)
                self.assertEqual(result["decision"], "inconclusive")
                self.assertIs(result["mergeable"], False)
                self.assertTrue(result["reason"].startswith("no baseline is pinned"), result["reason"])
                self.assertEqual(result["next_steps"][0]["action"], "see_reason")
                self.assertIn("ADVERSARY_GATE_REQUIRE_PINNED_BASE=1", result["next_steps"][0]["why"])
                policy = mcp_server.gate_policy()
                self.assertTrue(policy["baseline_pin_required"])
                self.assertNotIn("base_ref", policy["agent_controls"])
                self.assertTrue(policy["baseline"].startswith("not pinned: verify_repo runs nothing"))

    def test_a_pin_runs(self):
        os.environ["ADVERSARY_GATE_BASE_REF"] = "origin/main"
        _, reached = self._verify()
        self.assertEqual(reached, self.c2)

    def test_not_required_the_agent_chooses(self):
        for value in (None, "", "0", "off-by-typo"):
            with self.subTest(value=value):
                os.environ.pop("ADVERSARY_GATE_REQUIRE_PINNED_BASE", None)
                if value is not None:
                    os.environ["ADVERSARY_GATE_REQUIRE_PINNED_BASE"] = value
                self.assertEqual(mcp_server.gate_policy()["baseline"], "chosen by the agent (not pinned)")
                _, reached = self._verify(base_ref="origin/main")
                self.assertEqual(reached, self.c2)


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestTheAgentsBaselineWithThePinOff(_Repo):
    def setUp(self):
        super().setUp()
        os.environ["ADVERSARY_GATE_REQUIRE_PINNED_BASE"] = "0"

    def test_a_branch_left_behind_is_refused(self):
        # Its tip is pushed and is a remote tip, from before the test existed.
        for base in ("origin/velha", self.c1):
            with self.subTest(base=base):
                result, reached = self._verify(base_ref=base)
                self.assertIsNone(reached)
                self.assertEqual(result["decision"], "inconclusive")
                self.assertIn("neither a remote's default branch nor where this branch left it",
                              result["reason"])

    def test_the_default_branch_and_where_head_left_it_run(self):
        _, reached = self._verify(base_ref="origin/main")
        self.assertEqual(reached, self.c2)
        # A local commit on top: the base is where HEAD left the default branch.
        (self.repo / "calc.py").write_text("X = 2\n")
        _git(self.repo, "commit", "-qam", "local")
        _, reached = self._verify(base_ref=self.c2)
        self.assertEqual(reached, self.c2)

    def test_with_no_default_branch_nothing_runs(self):
        _git(self.repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        result, reached = self._verify(base_ref="origin/main")
        self.assertIsNone(reached)
        self.assertIn("no remote names its default branch", result["reason"])


if __name__ == "__main__":
    unittest.main()
