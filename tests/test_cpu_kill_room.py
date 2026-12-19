"""A mutant stopped at the CPU-time limit counts as a kill only with proven room (3.0.21).

In a file of its own on 3.x, so the baseline's copy of the older test file
still judges them.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402
from adversary_gate.verifiers.strength import measure_mutation_score  # noqa: E402


class TestACpuKillCountsOnlyWithProvenRoom(unittest.TestCase):
    """A mutant stopped at the CPU-time limit is a kill only if the reference
    proved it used under a third of that limit (3.0.21).

    CPU time is not the run's own: on a loaded machine the same work costs
    more of it. A reference at 6.5 s of a 10 s limit counted as fast by the
    wall clock, load during the mutants stopped every one at the limit, and
    each counted as a kill: a weak test reached MERGE. The reference now runs
    first under a third of --cpu-seconds; only passing there gives the room.
    """

    BASE = "def count_up(n):\n    i = 0\n    total = 0\n    while i < n:\n        total += i\n        i = i + 1\n    return total\n"
    PATCH = BASE.replace("i = i + 1", "i += 1")

    def _measure(self, reference_fits):
        calls = []

        def fake_run(*_args, **kwargs):
            calls.append(kwargs.get("cpu_seconds"))
            if len(calls) == 1:  # the reference, under a third of the limit
                return SandboxResult(0 if reference_fits else -24, "1 passed in 1.00s", "", False)
            if len(calls) == 2 and not reference_fits:  # again, under the operator's limit
                return SandboxResult(0, "1 passed in 1.00s", "", False)
            if calls[-1] == 10 and len(calls) == (2 if reference_fits else 3):  # the neutral copy
                return SandboxResult(0, "1 passed in 1.00s", "", False)
            return SandboxResult(-24, "", "", False)  # every mutant at the CPU limit

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, src in (("baseline", self.BASE), ("patch", self.PATCH)):
                (root / side).mkdir()
                (root / side / "calc.py").write_text(src)
                (root / side / "test_calc.py").write_text("def test_count():\n    pass\n")
            with mock.patch("adversary_gate.verifiers.strength.run_test", side_effect=fake_run):
                _, detail = measure_mutation_score(
                    root / "baseline", root / "patch", "test_calc.py",
                    max_mutants=2, timeout_seconds=30, cpu_seconds=10,
                )
        return calls, detail

    def test_a_heavy_reference_leaves_cpu_kills_uncounted(self):
        calls, detail = self._measure(reference_fits=False)
        self.assertEqual(calls[:2], [3, 10])
        self.assertFalse(detail["reference_run"]["signal_counts_as_kill"])
        self.assertTrue(detail["mutants"])
        self.assertTrue(all(m["result"] == "stillborn" for m in detail["mutants"]), detail["mutants"])

    def test_a_light_reference_counts_a_cpu_kill(self):
        calls, detail = self._measure(reference_fits=True)
        self.assertEqual(calls[0], 3)
        self.assertTrue(detail["reference_run"]["signal_counts_as_kill"])
        self.assertTrue(all(m["result"] == "killed" for m in detail["mutants"]), detail["mutants"])

    def test_under_three_seconds_there_is_no_third_to_prove(self):
        calls = []

        def fake_run(*_args, **kwargs):
            calls.append(kwargs.get("cpu_seconds"))
            return SandboxResult(0 if len(calls) <= 2 else -24, "1 passed in 1.00s", "", False)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, src in (("baseline", self.BASE), ("patch", self.PATCH)):
                (root / side).mkdir()
                (root / side / "calc.py").write_text(src)
                (root / side / "test_calc.py").write_text("def test_count():\n    pass\n")
            with mock.patch("adversary_gate.verifiers.strength.run_test", side_effect=fake_run):
                _, detail = measure_mutation_score(
                    root / "baseline", root / "patch", "test_calc.py",
                    max_mutants=2, timeout_seconds=30, cpu_seconds=2,
                )
        self.assertEqual(calls[0], 2)
        self.assertFalse(detail["reference_run"]["signal_counts_as_kill"])


if __name__ == "__main__":
    unittest.main()
