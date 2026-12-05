"""bwrap by default: where it cannot run, nothing starts (4.0.0)."""

from __future__ import annotations

import contextlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import EXIT_USAGE, main  # noqa: E402
from adversary_gate.integrations import coverage_pass, mcp_server  # noqa: E402
from adversary_gate.sandbox import runner  # noqa: E402

WHY = "bwrap is not on PATH"
REFUSED = (f"--sandbox bwrap cannot run here: {WHY}; install bubblewrap (apt install "
           "bubblewrap), or pass --sandbox none to run the tests unsandboxed, which the answer then records")


class _NoBwrap(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(runner, "_probe_bwrap", return_value=("none", WHY))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(runner._AUTO.clear)
        runner._AUTO.clear()


class TestBwrapRefuses(_NoBwrap):
    def test_resolve(self):
        with self.assertRaises(ValueError) as refused:
            runner.resolve_sandbox("bwrap", sys.executable)
        self.assertEqual(str(refused.exception), REFUSED)
        self.assertEqual(runner.resolve_sandbox("auto", sys.executable), ("none", WHY))
        self.assertEqual(runner.resolve_sandbox("none", sys.executable), ("none", ""))

    def test_the_cli_runs_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side in ("baseline", "patch"):
                (root / side).mkdir()
                (root / side / "test_a.py").write_text("def test_a():\n    assert True\n")
            err = io.StringIO()
            with mock.patch.object(runner, "run_test") as never, contextlib.redirect_stderr(err), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                             "--claim", "test_a.py::test_a", "--python", sys.executable, "--sandbox", "bwrap"])
        never.assert_not_called()
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn(REFUSED, err.getvalue())

    def test_the_coverage_pass_runs_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "repo").mkdir()
            err = io.StringIO()
            with mock.patch.object(coverage_pass, "run_test") as never, contextlib.redirect_stderr(err):
                code = coverage_pass.main(["--repo", str(root / "repo"), "--out-dir", str(root / "out"),
                                           "--command", "true", "--python", sys.executable,
                                           "--sandbox", "bwrap"])
        never.assert_not_called()
        self.assertEqual(code, 3)
        self.assertIn(REFUSED, err.getvalue())


class TestWhereBwrapIsThere(unittest.TestCase):
    def setUp(self):
        self.addCleanup(runner._AUTO.clear)
        runner._AUTO.clear()

    def test_installing_it_is_not_the_advice(self):
        hidden = "bwrap could not run /tmp/x/python: No such file or directory"
        with mock.patch.object(runner, "_probe_bwrap", return_value=("none", hidden)):
            with self.assertRaises(ValueError) as refused:
                runner.resolve_sandbox("bwrap", "/tmp/x/python")
        self.assertEqual(str(refused.exception), (
            f"--sandbox bwrap cannot run here: {hidden}; pass --sandbox none to run the "
            "tests unsandboxed, which the answer then records"))

    @unittest.skipUnless(runner.bwrap_available(), "bwrap not installed")
    def test_the_probe_names_what_bwrap_said(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            hidden = Path(directory) / "python"  # under /tmp, which the sandbox replaces
            hidden.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
            hidden.chmod(0o755)
            chosen, why = runner._probe_bwrap(str(hidden))
        self.assertEqual(chosen, "none")
        self.assertIn(str(hidden), why)
        self.assertNotEqual(why, runner._NOT_ON_PATH)


class TestTheActionPassesItsInputAlways(unittest.TestCase):
    def test_none_reaches_the_pass_and_the_gate(self):
        # An input left out would judge under another sandbox than the one asked for.
        text = (ROOT / "action.yml").read_text()
        self.assertNotIn('if [ "$AG_SANDBOX" != "none" ]', text)
        self.assertEqual(len(re.findall(r'(PASS|ARGS)\+=\(--sandbox "\$AG_SANDBOX"\)', text)), 2)
        self.assertRegex(text, r"sandbox:\n(.*\n)*?    default: 'auto'")


class TestTheImageCanJudge(unittest.TestCase):
    """The repository's image has no bubblewrap: every recipe for it says ``--sandbox none``."""

    def test_the_policies_in_the_dockerfile(self):
        text = (ROOT / "Dockerfile").read_text()
        self.assertNotRegex(text, r"apt-get install[^\n]*bubblewrap")
        policies = re.findall(r'(ENV|-e) ADVERSARY_GATE_POLICY="([^"]*)"', text)
        self.assertEqual([how for how, _ in policies], ["ENV", "-e"])
        for _, policy in policies:
            self.assertEqual(mcp_server._boundary(policy.split())["sandbox"], "none")

    def test_the_docker_run_recipe(self):
        text = (ROOT / "docs" / "EXECUTION_BOUNDARY.md").read_text()
        recipe = re.search(r"```bash\n(docker run .*?)```", text, re.S).group(1)
        self.assertIn("--sandbox none", recipe)


if __name__ == "__main__":
    unittest.main()
