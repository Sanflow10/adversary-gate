"""A change too small to measure still has the rest of its gaps named (4.1.0).

The review a person is asked for says that everything but the size held. It was
asked for as well when a baseline test had stopped running or a configuration
file had changed beside the fix, with neither named.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_suite_red_on_both_sides as harness  # noqa: E402
from adversary_gate.cli import EXIT_INCONCLUSIVE  # noqa: E402
from test_measurement_gaps import _cli_tree  # noqa: E402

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

    def test_what_is_only_told_or_could_not_run_is_for_who_signs(self):
        """Neither takes the review away, nor asks for a test; the person reads both (4.3.0)."""
        rate = 'OLD, NEW = "br", "us"\n\n\ndef rate_of(code):\n    return {OLD: 1}[code] * 10\n\n\nRATE = rate_of(OLD)\n'
        tag = "def tag(name, extra):\n    label = name\n    return label\n\n\ndef add(a, b):\n    return a\n"
        for name, before, after, old, new, said in (
            ("told", tag, tag.replace("label = name", "label = extra").replace("return a\n", "return a + b\n"),
             "shop.add(1, 0) == 1", "shop.tag('x', 'x') == 'x' and shop.add(1, 2) == 3", "from the old ones: shop.py:2 was label = name"),
            ("not run", rate, rate.replace("{OLD: 1}", "{NEW: 2}").replace("rate_of(OLD)", "rate_of(NEW)"),
             "shop.NEW == 'us'", "shop.RATE == 20", "could not be tried at shop.py:8"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                test = "import shop\n\n\ndef test_{}():\n    assert {}\n"
                _, payload = _cli_tree(Path(directory), {"shop.py": before, "test_shop.py": test.format("old", old)},
                                       {"shop.py": after, "test_shop.py": test.format("old", old), "test_new.py": test.format("new", new)},
                                       ["test_new.py::test_new", "test_shop.py::test_old"], "--full-suite-path", ".")
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertEqual((payload["human_review"] or {}).get("kind"), "small_change", payload["reason"])
                self.assertIn(said, payload["human_review"]["why"])
                self.assertNotIn("kill_mutant", [step["action"] for step in payload["next_steps"]])


if __name__ == "__main__":
    unittest.main()
