"""A run that pytest ended before its last test is not a run that passed (3.0.21).

``pytest.exit(reason, returncode=0)`` in a baseline test ended the suite on the
patch's code: the tests after it never ran, the exit code was 0, and a patch
that broke one of them merged. pytest says so on a line of ``!``.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_BLOCK, main  # noqa: E402
from adversary_gate.sandbox.runner import _stopped_with_zero, run_test  # noqa: E402
from test_suite_skip_sites import _unified  # noqa: E402

CALC = "def price(n):\n    return n\n"
FIXED = "def price(n, count=1):\n    if count < 1:\n        raise ValueError(count)\n    return n * count\n"
OLD = "from pkg.calc import price\n\n\ndef test_price():\n    assert price(3) == 3\n"
NEW = ("import pytest\n\nfrom pkg.calc import price\n\n\ndef test_bulk():\n"
       "    assert price(5, 3) == 15\n    with pytest.raises(ValueError):\n        price(5, 0)\n")

API = "import inspect\n\nimport pytest\n\nfrom pkg.calc import price\n\n\n"
# Stops the suite once ``price`` takes a second argument, as every fix here does.
STOPS = API + ("def test_service():\n    if len(inspect.signature(price).parameters) != 1:\n"
               "        pytest.exit('service not ready', returncode={code})\n")
# Sorts after it: passes on the baseline, fails on the patch, if it runs at all.
LAST = API + "def test_the_old_call_is_kept():\n    assert len(inspect.signature(price).parameters) == 1\n"


def _suite(service: str):
    base = {"pkg/__init__.py": "", "pkg/calc.py": CALC, "tests/__init__.py": "", "tests/test_calc.py": OLD,
            "tests/test_s_service.py": service, "tests/test_z_last.py": LAST}
    patch = {**base, "pkg/calc.py": FIXED, "tests/test_new.py": NEW}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", patch)):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        (root / "change.diff").write_text("".join(
            _unified(rel, base.get(rel, ""), text) for rel, text in patch.items() if base.get(rel) != text))
        (root / "cov.json").write_text(json.dumps({"files": {
            rel: {"executed_lines": list(range(1, text.count("\n") + 1))} for rel, text in patch.items() if text}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                "--full-suite-path", "tests", "--sandbox", "auto", "--mutation-max", "0",
                "--claim", "tests/test_new.py::test_bulk"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


class TestASuiteThatStopsOnThePatch(unittest.TestCase):
    def test_green_until_it_stopped_is_not_a_pass(self):
        code, payload = _suite(STOPS.format(code=0))
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertEqual(payload["full_suite_exit_codes"], [0, 2])


class TestTheRun(unittest.TestCase):
    def _run(self, body: str):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "test_a.py").write_text(
                f"import pytest\n\n\ndef test_first():\n    pass\n\n\ndef test_stop():\n    {body}\n\n\n"
                "def test_never():\n    assert False\n")
            return run_test(Path(directory), "test_a.py", "").exit_code

    def test_stopped_with_zero_is_interrupted(self):
        # A long reason leaves one ``!`` on each side, and a newline splits it.
        for reason in ("'done'", "'one\\ntwo ' + 'x' * 90"):
            with self.subTest(reason=reason):
                self.assertEqual(self._run(f"pytest.exit({reason}, returncode=0)"), 2)

    def test_a_run_that_went_on_fails_as_before(self):
        self.assertEqual(self._run("pass"), 1)


class TestReadingTheStop(unittest.TestCase):
    STOP = "!!!!! _pytest.outcomes.Exit: done !!!!!\n"

    def test_only_below_the_last_count_line(self):
        self.assertEqual(_stopped_with_zero(0, "1 passed in 0.1s\n" + self.STOP), 2)
        self.assertEqual(_stopped_with_zero(0, "\x1b[32m1 passed\x1b[0m in 0.1s\n\x1b[31m" + self.STOP), 2)
        # A test printed it, and the run went on to its count line.
        self.assertEqual(_stopped_with_zero(0, self.STOP + "1 passed in 0.1s\n"), 0)
        self.assertEqual(_stopped_with_zero(0, "1 passed in 0.1s\n" + self.STOP + "2 passed in 0.1s\n"), 0)
        self.assertEqual(_stopped_with_zero(0, "1 passed in 0.1s\ndone!\n"), 0)

    def test_with_no_count_line_anywhere_counts(self):
        self.assertEqual(_stopped_with_zero(0, self.STOP), 2)

    def test_another_exit_code_is_left_alone(self):
        self.assertEqual(_stopped_with_zero(1, "1 failed in 0.1s\n" + self.STOP), 1)


if __name__ == "__main__":
    unittest.main()
