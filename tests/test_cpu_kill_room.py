"""A mutant stopped at the CPU-time limit is a kill only with proven room (3.0.21)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_rigor_and_labels as rigor  # noqa: E402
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

    BASE = rigor.TestAHangIsAKillWhenTheTestsAreFast.BASE
    PATCH = rigor.TestAHangIsAKillWhenTheTestsAreFast.PATCH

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

    def _first_runs(self, first, *, cpu, timeout=30.0, delay=0.0):
        """``first`` is the reference's first result; every later run passes."""
        import time

        calls = []

        def fake_run(*_args, **kwargs):
            calls.append(kwargs.get("cpu_seconds"))
            if len(calls) == 1:
                time.sleep(delay)
                return first
            return SandboxResult(0, "1 passed in 1.00s", "", False)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, src in (("baseline", self.BASE), ("patch", self.PATCH)):
                (root / side).mkdir()
                (root / side / "calc.py").write_text(src)
                (root / side / "test_calc.py").write_text("def test_count():\n    pass\n")
            with mock.patch("adversary_gate.verifiers.strength.run_test", side_effect=fake_run):
                _, detail = measure_mutation_score(
                    root / "baseline", root / "patch", "test_calc.py",
                    max_mutants=2, timeout_seconds=timeout, cpu_seconds=cpu)
        return calls, detail

    def test_with_no_cpu_limit_there_is_always_room(self):
        calls, detail = self._first_runs(SandboxResult(0, "1 passed", "", False), cpu=None)
        self.assertEqual(set(calls), {None})
        self.assertTrue(detail["reference_run"]["signal_counts_as_kill"])

    def test_a_reference_at_the_wall_clock_is_not_run_again(self):
        calls, detail = self._first_runs(SandboxResult(-1, "", "", True), cpu=30)
        self.assertEqual(calls, [10])
        self.assertFalse(detail["measured"])

    def test_a_reference_that_fails_is_not_run_again(self):
        calls, detail = self._first_runs(SandboxResult(1, "1 failed", "", False), cpu=30)
        self.assertEqual(calls, [10])
        self.assertFalse(detail["measured"])

    def test_the_second_try_is_timed_on_its_own(self):
        # The first try's time is not the reference's: 2 s there, under a
        # third of 4.5 s alone.
        _, detail = self._first_runs(SandboxResult(-24, "", "", False), cpu=30, timeout=4.5, delay=2.0)
        self.assertLess(detail["reference_run"]["seconds"], 1.5)
        self.assertTrue(detail["reference_run"]["hang_counts_as_kill"])


if __name__ == "__main__":
    unittest.main()
