"""A change too small to measure still has the rest of its gaps named (4.1.0).

The review a person is asked for says that everything but the size held. It was
asked for as well when a baseline test had stopped running or a configuration
file had changed beside the fix, with neither named.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_suite_red_on_both_sides as harness  # noqa: E402
from adversary_gate.cli import EXIT_INCONCLUSIVE  # noqa: E402

API = "import inspect\n\nimport pytest\n\nfrom pkg.calc import price\n\nONE = len(inspect.signature(price).parameters) == 1\n\n\n"
CASES = {
    "skipped": ({"tests/test_r.py": API + "@pytest.mark.skipif(not ONE, reason='new')\ndef test_one():\n    pass\n"},
                {}, "tests skip 1 on the patch's code"),
    "gone": ({"tests/test_r.py": API + "def test_r():\n    pass\n\n\nif ONE:\n    def test_one():\n        pass\n"},
             {}, "tests/test_r.py::test_one"),
    "configuration": ({"config.json": '{"rate": 1}\n'}, {"config.json": '{"rate": 2}\n'}, "config.json changed"),
    "under load": ({"tests/test_load.py": "from pathlib import Path\n\n\ndef test_load():\n"
                                          "    assert 'adversary-suite-' not in str(Path(__file__).resolve())\n"},
                   {}, "alongside the mutants"),
}


def _small(extra_base, extra_patch):
    # One line and one mutant, killed: too few to clear the strength floor.
    with mock.patch.object(harness, "NEW", harness.NEW_LITTLE):
        return harness._gate(harness.LITTLE, "--coverage-floor", "0.1", extra_patch=extra_patch, extra_base={
            "tests/test_legacy.py": "def test_old():\n    pass\n", **extra_base})


class TestAChangeTooSmallToMeasure(unittest.TestCase):
    def test_with_nothing_else_a_person_is_asked(self):
        code, payload = _small({}, {})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["human_review"]["kind"], "small_change")
        self.assertTrue(payload["human_review"]["fix_proven"])

    def test_with_something_else_that_is_the_answer(self):
        for name, (base, patch, said) in CASES.items():
            with self.subTest(name):
                code, payload = _small(base, patch)
                self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
                self.assertIn(said, payload["reason"])
                self.assertIsNone(payload["human_review"])


if __name__ == "__main__":
    unittest.main()
