"""A suite that cannot run on either side is reported with what stopped it (3.0.22)."""

from __future__ import annotations

import argparse
import contextlib
import difflib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate import cli  # noqa: E402
from adversary_gate.cli import EXIT_INCONCLUSIVE, main  # noqa: E402
from adversary_gate.core.gate import Decision  # noqa: E402
from adversary_gate.core.types import Outcome  # noqa: E402
from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402

ARGS = argparse.Namespace(
    suite_strength_floor=0.75, strength_confidence=0.80, coverage_floor=0.80, diff=None,
    coverage_json=None, full_suite_cpu_seconds=60, full_suite_timeout=900, full_suite_memory=4096)
HELD = [mock.Mock(outcome=Outcome.VERIFIED)]
CALC = "def price(n):\n    return n\n"
MORE = "def price(n, count=1):\n    return n * count\n"
OLD = "from pkg.calc import price\n\n\ndef test_price():\n    assert price(3) == 3\n"
NEW = "from pkg.calc import price\n\n\ndef test_bulk():\n    assert price(3, 2) == 6\n"
USAGE = "ERROR: usage: python -m pytest [options]\npython -m pytest: error: unrecognized arguments: --cov=parse\n"


def _gate(extra: dict, *flags: str, extra_patch=None):
    base = {"pkg/__init__.py": "", "pkg/calc.py": CALC, "tests/test_calc.py": OLD, **extra}
    patch = {**base, "pkg/calc.py": MORE, "tests/test_new.py": NEW, **(extra_patch or {})}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", patch)):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        (root / "change.diff").write_text("".join(
            "".join(difflib.unified_diff(base.get(rel, "").splitlines(True), text.splitlines(True),
                                         f"a/{rel}" if rel in base else "/dev/null", f"b/{rel}"))
            for rel, text in patch.items() if base.get(rel) != text))
        (root / "cov.json").write_text(json.dumps({"files": {
            rel: {"executed_lines": list(range(1, text.count("\n") + 1))} for rel, text in patch.items()}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                         "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                         "--full-suite-path", "tests", "--claim", "tests/test_new.py::test_bulk",
                         "--mutation-max", "0", *flags])
    return code, json.loads(out.getvalue())


def _reason(error: str) -> str:
    return cli._reason(Decision.INCONCLUSIVE, HELD, HELD[0], (4, 4), ARGS, coverage_ratio=1.0, suite_error=error)


def _step(error: str) -> dict:
    return cli._next_steps(Decision.INCONCLUSIVE, HELD, (4, 4), ARGS, coverage_ratio=1.0, mutation={},
                           suite_error=error)[0]


class TestWhatStoppedIt(unittest.TestCase):
    def test_the_runners_own_words(self):
        for stdout, stderr, said in (
            ("", USAGE, "unrecognized arguments: --cov=parse"),
            ("ImportError while importing test module\nE   ModuleNotFoundError: No module named 'cachetools'\n", "",
             "ModuleNotFoundError: No module named 'cachetools'"),
            ("INTERNALERROR> \x1b[31mKeyError: 'x'\x1b[0m\n", "", "KeyError: 'x'"),
            ("", "ERROR: file or directory not found: nope\n", "ERROR: file or directory not found: nope"),
            ("    raise ValueError('quoted source')\n1 passed\n", "", ""),
            ("E   ValueError: a\x07b" + "c" * 300 + "\n", "", "ValueError: ab" + "c" * 186),
        ):
            with self.subTest(said=said):
                self.assertEqual(cli._suite_error(SandboxResult(4, stdout, stderr, False)), said)

    def test_memory_only_when_the_output_shows_it(self):
        for line in ("E   MemoryError\n", "INTERNALERROR> OSError: [Errno 12] Cannot allocate memory\n"):
            self.assertEqual(cli._suite_error(SandboxResult(3, USAGE + line, "", False)), "out of memory")

    def test_the_reason_and_the_next_step(self):
        named = _reason("unrecognized arguments: --cov=parse")
        self.assertIn("(exit 4: on the baseline the test runner stopped with: unrecognized arguments: --cov=parse)",
                      named)
        self.assertNotIn("memory", named)
        self.assertIn("ran out of memory under --full-suite-memory (4096 bytes)", _reason("out of memory"))
        self.assertIn("named no error; --full-suite-memory (4096 bytes) is one limit", _reason(""))
        self.assertEqual(_step("no plugin")["action"], "see_reason")
        self.assertIn("no plugin", _step("no plugin")["why"])
        for error in ("", "out of memory"):
            self.assertEqual(_step(error)["action"], "raise_limit")
        unsaid = cli._next_steps(Decision.INCONCLUSIVE, HELD, (4, 4), ARGS, coverage_ratio=1.0, mutation={})
        self.assertEqual(unsaid[0], _step(""))

    def test_an_option_the_project_asks_for_and_nothing_provides(self):
        code, payload = _gate({"pytest.ini": "[pytest]\naddopts = --not-an-option-here\n"})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("unrecognized arguments: --not-an-option-here", payload["reason"])
        self.assertIn("unrecognized arguments: --not-an-option-here", str(payload["next_steps"]))
        self.assertNotIn("memory", payload["reason"])

    def test_the_answer_quotes_the_baseline_and_never_the_patch(self):
        code, payload = _gate({"pkg/said.txt": "run: error: said by the baseline\n"},
                              "--full-suite-command", "cat pkg/said.txt; exit 4",
                              extra_patch={"pkg/said.txt": "run: error: said by the patch\n"})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["execution"]["full_suite_error"], "said by the baseline")
        self.assertNotIn("said by the patch", str(payload))


if __name__ == "__main__":
    unittest.main()
