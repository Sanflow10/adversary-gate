"""What a new test that fails on the patch asks for (4.0.0)."""

from __future__ import annotations

import contextlib
import difflib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import EXIT_BLOCK, main  # noqa: E402

BASE = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
# The error is in the test: FIVE is not defined.
BROKEN_TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == FIVE\n"
# A baseline test the patch breaks: the code is at fault.
PINNED_TEST = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == -1\n"


def _unified(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        f"a/{rel}" if old else "/dev/null", f"b/{rel}", n=0))


def _gate(test_text: str, base_has_test: bool):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, code in (("baseline", BASE), ("patch", FIXED)):
            (root / side / "tests").mkdir(parents=True)
            (root / side / "calc.py").write_text(code)
        if base_has_test:
            (root / "baseline" / "tests" / "test_add.py").write_text(test_text)
        (root / "patch" / "tests" / "test_add.py").write_text(test_text)
        diff = _unified("calc.py", BASE, FIXED)
        if not base_has_test:
            diff += _unified("tests/test_add.py", "", test_text)
        (root / "change.diff").write_text(diff)
        (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": [1, 2]}}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                         "--claim", "tests/test_add.py::test_add", "--diff", str(root / "change.diff"),
                         "--coverage-json", str(root / "cov.json"), "--python", sys.executable,
                         "--full-suite-path", ""])
        return code, json.loads(out.getvalue())


class TestANewTestThatFails(unittest.TestCase):
    def test_it_does_not_say_the_code_is_at_fault(self):
        code, payload = _gate(BROKEN_TEST, base_has_test=False)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertEqual(payload["next_steps"], [{
            "action": "see_reason", "test": "tests/test_add.py::test_add",
            "why": "test is absent on baseline and fails on patch: the test is new, so the error "
                   "is in the code or in the test itself; read its failure"}])

    def test_a_baseline_test_that_fails_still_says_fix_the_code(self):
        code, payload = _gate(PINNED_TEST, base_has_test=True)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertEqual({s["action"] for s in payload["next_steps"]}, {"fix_code"})


if __name__ == "__main__":
    unittest.main()
