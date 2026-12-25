"""What the gate asks of the whole suite, and its own words in a failing test (4.1.0).

The gate's run over its own 4.1.0 branch left two mutants stillborn: deleting
the constant that held the suite's options broke an import, and a mutant that
24 claims killed read as a run the memory limit killed, because they failed
quoting the gate's reason and the reason named ``MemoryError``.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate import cli  # noqa: E402
from adversary_gate.cli import EXIT_BLOCK  # noqa: E402
from adversary_gate.core.gate import Decision  # noqa: E402
from adversary_gate.sandbox.runner import RESOURCE_DEATH_MARKERS, _detect_resource_death  # noqa: E402
from test_answer_pieces import ARGS, HELD  # noqa: E402
from test_suite_red_on_both_sides import BROKEN, LEGACY, OLD, _gate  # noqa: E402


class TestTheWholeSuite(unittest.TestCase):
    def test_every_failure_is_listed_and_the_run_goes_to_the_end(self):
        # The project stops at its first failure and lists none: ``-x`` stops
        # both sides at test_a_legacy, before test_calc::test_tax, and ``-rN``
        # leaves no line to compare. The gate's own options come after them.
        ini = {"pytest.ini": "[pytest]\naddopts = -x -rN -p no:randomly\n",
               "tests/test_calc.py": OLD, "tests/test_a_legacy.py": LEGACY}
        code, payload = _gate(BROKEN, "--mutation-max", "0", extra_base=ini)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        compared = payload["execution"]["full_suite_compared"]
        self.assertIn("tests/test_calc.py::test_tax", compared["new"])


class TestTheGatesOwnWords(unittest.TestCase):
    def test_a_test_that_fails_quoting_the_reason_is_still_a_failure(self):
        reason = cli._reason(Decision.INCONCLUSIVE, HELD, HELD[0], (3, 3), ARGS, coverage_ratio=1.0)
        self.assertIn("could not run on either side (exit 3", reason)
        self.assertIn("--full-suite-memory (4096 bytes)", reason)
        self.assertFalse([m for m in RESOURCE_DEATH_MARKERS if m in reason], reason)
        quoted = f"E       AssertionError: 2 != 1 : {reason}"
        self.assertEqual(_detect_resource_death(1, quoted, ""), 1)


if __name__ == "__main__":
    unittest.main()
