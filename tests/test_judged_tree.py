"""The git tree id of what was judged, to check the commit that lands against it (4.0.0)."""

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
from adversary_gate.integrations.gitevidence import Evidence, EvidenceError, prepare  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout.strip()


def _objects(repo: Path) -> list:
    return sorted(str(p.relative_to(repo)) for p in (repo / ".git" / "objects").rglob("*"))


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestTheJudgedTree(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        for rel, text in {"calc.py": "X = 1\n", "gone.py": "Y = 1\n", ".gitignore": "*.log\n",
                          "tool.sh": "#!/bin/sh\n", "kept.log": "tracked, though ignored\n"}.items():
            (self.repo / rel).write_text(text)
        _git(self.repo, "add", "-A", "--force")
        _git(self.repo, "commit", "-qm", "base")
        # The change: an edit, a deletion, an untracked file, a mode, a link,
        # a name git would read as a pattern, and an ignored file.
        (self.repo / "calc.py").write_text("X = 2\n")
        (self.repo / "gone.py").unlink()
        (self.repo / "new.py").write_text("Z = 3\n")
        (self.repo / "tool.sh").chmod(0o755)
        (self.repo / "link.py").symlink_to("calc.py")
        (self.repo / "a*b.py").write_text("W = 4\n")
        (self.repo / "run.log").write_text("ignored\n")

    def _evidence(self, n: int = 0) -> Evidence:
        return prepare(self.repo, "HEAD", self.root / f"work{n}", python=sys.executable, coverage=False)

    def test_it_is_the_tree_of_the_commit_that_holds_those_files(self):
        before = _objects(self.repo)
        judged = self._evidence().patch_tree
        self.assertEqual(_objects(self.repo), before)  # nothing written to the repository
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "the patch")
        self.assertEqual(judged, _git(self.repo, "rev-parse", "HEAD^{tree}"))

    def test_a_line_changed_after_the_answer_shows(self):
        judged = self._evidence().patch_tree
        (self.repo / "calc.py").write_text("X = 3\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "not what was judged")
        self.assertNotEqual(judged, _git(self.repo, "rev-parse", "HEAD^{tree}"))
        self.assertEqual(self._evidence(1).patch_tree, _git(self.repo, "rev-parse", "HEAD^{tree}"))

    def test_a_tree_with_nothing_in_it(self):
        for rel in ("calc.py", "tool.sh", "new.py", "link.py", "a*b.py", ".gitignore", "run.log", "kept.log"):
            (self.repo / rel).unlink()
        self.assertEqual(self._evidence().patch_tree, "4b825dc642cb6eb9a060e54bf8d69288fbee4904")


    def test_no_filter_of_the_repository_runs(self):
        # A clean filter is a command; the repository's config names it.
        marker = self.root / "ran"
        _git(self.repo, "config", "filter.x.clean", f"touch {marker}; cat")
        (self.repo / ".gitattributes").write_text("*.py filter=x\n")
        self._evidence()
        self.assertFalse(marker.exists())


    def test_a_submodule_is_its_commit(self):
        sub = self.root / "sub"
        sub.mkdir()
        _git(sub, "init", "-q")
        (sub / "lib.py").write_text("L = 1\n")
        _git(sub, "add", "-A")
        _git(sub, "commit", "-qm", "lib")
        _git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor")
        judged = self._evidence().patch_tree
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "the patch")
        self.assertEqual(judged, _git(self.repo, "rev-parse", "HEAD^{tree}"))

    def test_a_name_with_a_newline_is_refused(self):
        (self.repo / "a\nb.py").write_text("V = 5\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "odd name")
        with self.assertRaisesRegex(EvidenceError, "a file name holds a newline"):
            self._evidence()


class TestTheMcpAnswerCarriesIt(unittest.TestCase):
    def test_judged_tree(self):
        evidence = mock.Mock(baseline=Path("b"), patch=Path("p"), diff=Path("d"), coverage=Path("c"),
                             untracked=[], baseline_sha="0" * 40, patch_tree="1" * 40)
        ran = {"exit_code": 0, "payload": {"decision": "merge", "claims": []}, "stderr": ""}
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.dict(os.environ, {"ADVERSARY_GATE_BASE_REF": "0" * 40}), \
                mock.patch.object(mcp_server, "prepare", return_value=evidence), \
                mock.patch.object(mcp_server, "_run_gate", return_value=ran):
            result = mcp_server.verify_repo(directory)
        self.assertEqual(result["judged_tree"], "1" * 40)


if __name__ == "__main__":
    unittest.main()
