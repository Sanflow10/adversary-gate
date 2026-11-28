"""Paths of the 3.1.0 changes that only a run on them shows."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import adversary_gate.cli as cli  # noqa: E402
from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE, main  # noqa: E402
from adversary_gate.sandbox.runner import _argv  # noqa: E402
from adversary_gate.verifiers.strength import _branch_sites  # noqa: E402
from test_suite_skip_sites import DROP, IDENT_TEST, KEEP, MISC, OFF, _gate  # noqa: E402

# The patch changes what ident() returns and rewrites the baseline's test of
# it to match: its own copy passes, the baseline's fails on the patch's code.
BENT = KEEP.replace("    return x\n", "    return x + 1\n", 1)
BENT_SUITE = {"tests/test_ident.py": IDENT_TEST}
BENT_REWRITE = {"tests/test_ident.py": IDENT_TEST.replace("== 5", "== 6")}


class TestTheBaselinesSuiteDecidesOnThePatchsCode(unittest.TestCase):
    def test_the_patchs_own_copy_passing_is_not_enough(self):
        code, payload = _gate(BENT, suite=BENT_SUITE, rewrite=BENT_REWRITE)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])

    def test_the_same_with_the_sides_in_turn(self):
        code, payload = _gate(BENT, suite=BENT_SUITE, rewrite=BENT_REWRITE, extra=("--serial-sides",))
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])


class TestTheNextStepNamesTheFullSuite(unittest.TestCase):
    def test_when_the_rewritten_tests_did_not_pass(self):
        suite = {"tests/test_ident.py": IDENT_TEST, "tests/test_misc.py": MISC}
        rewrite = {"tests/test_misc.py": MISC + "\n\ndef test_more():\n    assert calc.ident(1) == 1\n"}
        with mock.patch.object(cli, "skip_sites", return_value=None):
            code, payload = _gate(DROP, suite=suite, rewrite=rewrite, extra=OFF)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("did not pass on the patch's code", payload["reason"])
        self.assertEqual(payload["next_steps"][-1]["flags"], ["--full-suite-path"])


class TestARunWithNoDiff(unittest.TestCase):
    def test_the_full_suite_runs_and_the_answer_says_what_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side in ("baseline", "patch"):
                (root / side).mkdir()
                (root / side / "calc.py").write_text("def add(a, b):\n    return a + b\n")
                # A suite that passes on both sides, so that is not the answer.
                (root / side / "test_base.py").write_text(
                    "from calc import add\n\n\ndef test_base():\n    assert add(1, 1) == 2\n")
            (root / "patch" / "test_calc.py").write_text(
                "from calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                             "--claim", "test_calc.py::test_add"])
        payload = json.loads(out.getvalue())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("no diff coverage was measured", payload["reason"])


class TestTheRunnersArgv(unittest.TestCase):
    def test_no_pytest_args_adds_none(self):
        argv = _argv(Path("/repo"), "t.py", "", None)
        self.assertEqual(argv[-2:], ["-p", "no:cacheprovider"])


class TestALookupOnALineThePatchDidNotWrite(unittest.TestCase):
    def test_gets_no_mutant(self):
        sites = _branch_sites("a = d.get(1, 2)\nc = d.get(3, 4)\n", {2})
        self.assertEqual(sorted(sites), [2])


if __name__ == "__main__":
    unittest.main()
