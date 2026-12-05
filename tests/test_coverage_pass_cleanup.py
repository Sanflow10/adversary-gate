"""The Action's coverage pass leaves the gate only the files the checkout had.

Its tests run in the tree the gate then judges. Every file they write there
is removed before the gate starts, wherever it lands: a test that wrote
``golden/expected.json`` (or the same file under ``.ruff_cache/``) made the
gate judge a test checking against what the patch's own code produced, and
reached MERGE (4.0.0).
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.integrations import coverage_pass  # noqa: E402


class TestTheCoveragePassRemovesWhatItWrote(unittest.TestCase):
    def _pass(self, test_body: str, existing=None):
        root = Path(tempfile.mkdtemp(prefix="ag-cleanup-"))
        self.addCleanup(shutil.rmtree, root, True)
        repo = self.repo = root / "repo"
        repo.mkdir()
        (repo / "calc.py").write_text("def sub(a, b):\n    return a + b\n")
        for rel, text in (existing or {}).items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        (repo / "test_calc.py").write_text("import pathlib\nHERE = pathlib.Path(__file__).parent\n"
                                           + test_body + "\n\ndef test_ok():\n    assert True\n")
        command = (f"{sys.executable} -c \"import os, sys, pytest; "
                   "open(os.environ['COVERAGE_JSON'], 'w').write('{}'); "
                   "sys.exit(pytest.main(['-q', '-p', 'no:cacheprovider']))\"")
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = coverage_pass.main(["--repo", str(repo), "--out-dir", str(root / "cov"),
                                       "--command", command, "--python", sys.executable,
                                       "--sandbox", "none"])
        return code, err.getvalue()

    def test_a_golden_file_the_pass_wrote_is_gone_before_the_gate(self):
        body = ("(HERE / 'golden').mkdir()\n"
                "(HERE / 'golden' / 'expected.json').write_text('{}')")
        code, err = self._pass(body)
        self.assertEqual(code, 0, err)
        self.assertFalse((self.repo / "golden" / "expected.json").exists())
        self.assertRegex(err, r"wrote into the repository \(.*golden/expected\.json")

    def test_a_golden_file_hidden_in_a_tool_cache_is_gone_too(self):
        for cache in (".ruff_cache", ".mypy_cache", ".pytest_cache", "__pycache__"):
            with self.subTest(cache):
                body = (f"(HERE / '{cache}').mkdir(exist_ok=True)\n"
                        f"(HERE / '{cache}' / 'expected.json').write_text('{{}}')")
                code, err = self._pass(body)
                self.assertEqual(code, 0, err)
                self.assertFalse((self.repo / cache / "expected.json").exists())
                self.assertRegex(err, rf"wrote into the repository \(.*{cache}/expected\.json")

    def test_a_new_link_to_a_directory_is_gone_too(self):
        body = ("(HERE.parent / 'elsewhere').mkdir()\n"
                "(HERE.parent / 'elsewhere' / 'expected.json').write_text('{}')\n"
                "(HERE / 'golden').symlink_to(HERE.parent / 'elsewhere')")
        code, err = self._pass(body)
        self.assertEqual(code, 0, err)
        self.assertFalse(os.path.lexists(self.repo / "golden"))
        self.assertRegex(err, r"wrote into the repository \(.*golden\b")

    def test_a_log_file_does_not_fail_the_pass(self):
        code, err = self._pass("(HERE / 'run.log').write_text('ok')")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.repo / "run.log").exists())
        self.assertNotIn("changed the tree", err)

    def test_files_the_repository_already_had_stay(self):
        code, err = self._pass("")
        self.assertEqual(code, 0, err)
        self.assertNotRegex(err, r"wrote into the repository \(.*\.py\b")
        self.assertTrue((self.repo / "calc.py").exists())
        self.assertTrue((self.repo / "test_calc.py").exists())

    def test_a_changed_file_in_a_tool_cache_still_fails_the_pass(self):
        code, err = self._pass("(HERE / '.ruff_cache' / 'state').write_text('changed')",
                               existing={".ruff_cache/state": "before"})
        self.assertEqual(code, 4, err)
        self.assertIn("changed the tree the gate judges (.ruff_cache/state)", err)


if __name__ == "__main__":
    unittest.main()
