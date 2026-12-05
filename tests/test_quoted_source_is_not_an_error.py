"""Code a traceback quotes is not the error that ended the run (4.0.0)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.sandbox import runner  # noqa: E402
from adversary_gate.sandbox.runner import (  # noqa: E402
    HARNESS_DIED,
    _detect_harness_error,
    _detect_resource_death,
    run_test,
)

HARNESS_MARKERS = ("No module named pytest", "No module named 'pytest'", "pytest: error: x")
#: How pytest and Python print a line of source: indented, by a tab, or behind ">".
QUOTED = ("    # {} here", "\t{}", ">       raise_it()  # {}")


def _quietly(call, *args, **kwargs):
    # The gate reads this file's own output when it judges itself. A failure
    # here must not print a marker: pytest shows the arguments of every frame
    # an exception crosses, and the name of every subtest, with no indent.
    __tracebackhide__ = True
    try:
        return call(*args, **kwargs)
    except Exception as exc:
        raised = type(exc).__name__
    raise AssertionError(f"the call raised {raised}")


class TestQuotedSourceIsLeftAlone(unittest.TestCase):
    def test_a_resource_marker_in_quoted_source(self):
        for m, marker in enumerate(runner.RESOURCE_DEATH_MARKERS):
            for f, form in enumerate(QUOTED):
                with self.subTest(marker=m, form=f):
                    out = f"def test_x():\n{form.format(marker)}\nE   assert 1 == 2\n"
                    self.assertEqual(_quietly(_detect_resource_death, 1, out, ""), 1)

    def test_a_harness_marker_in_quoted_source(self):
        for m, marker in enumerate(HARNESS_MARKERS):
            for f, form in enumerate(QUOTED):
                with self.subTest(marker=m, form=f):
                    self.assertEqual(_quietly(_detect_harness_error, 1, "", form.format(marker)), 1)


class TestWhatWasRaisedStillCounts(unittest.TestCase):
    def test_a_raised_memory_error(self):
        for i, out in enumerate(("E       MemoryError", "FAILED test_big.py::test_big - MemoryError",
                                 "MemoryError: no room")):
            with self.subTest(i):
                self.assertEqual(_quietly(_detect_resource_death, 1, f"    blob = big()\n{out}\n", ""),
                                 HARNESS_DIED)

    def test_pytest_missing_or_misused(self):
        for i, (err, code) in enumerate((("/usr/bin/python3: No module named pytest", 3),
                                         ("ModuleNotFoundError: No module named 'pytest'", 3),
                                         ("pytest: error: unrecognized arguments: --x", 4))):
            with self.subTest(i):
                self.assertEqual(_quietly(_detect_harness_error, 1, "", f"  File \"x\", line 1\n{err}\n"), code)


class TestEndToEnd(unittest.TestCase):
    def test_a_failure_in_code_that_names_the_errors_is_a_failure(self):
        root = Path(tempfile.mkdtemp(prefix="ag-quoted-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "test_q.py").write_text(
            # pytest quotes the whole failing function, comment included.
            "def test_q():\n"
            "    # without it we would die with \"No module named pytest\"\n"
            "    try:\n"
            "        value = 1\n"
            "    except MemoryError:\n"
            "        value = 0\n"
            "    assert value == 2\n")
        result = _quietly(run_test, root, "test_q.py", "test_q")
        quoted = "except MemoryError" in result.output_tail
        self.assertTrue(quoted, "pytest did not quote the function")
        self.assertEqual(result.exit_code, 1)


if __name__ == "__main__":
    unittest.main()
