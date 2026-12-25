"""A full suite that already fails on the baseline, compared test by test (4.1.0).

It was INCONCLUSIVE whatever the patch did. Now a test that passes on the
baseline and fails on the patch's code is a regression, one the baseline fails
too says nothing, and a run that cannot be read in full leaves it as it was.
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

from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from adversary_gate.verifiers.suite_ids import failing_ids  # noqa: E402
from test_suite_skip_sites import _unified  # noqa: E402

CALC = "def price(n):\n    return n\n\n\ndef tax(n):\n    return n * 2\n"
# Enough changed lines that every mutant killed clears the strength floor.
FIXED = ("def price(n, count=1):\n    if count < 1:\n        raise ValueError(count)\n"
         "    value = n * count\n    if count >= 10:\n        value = value - value // 10\n"
         "    return value\n\n\ndef tax(n):\n    return n * 2\n")
BROKEN = FIXED.replace("n * 2", "n * 3")
OLD = ("from pkg.calc import price, tax\n\n\ndef test_price():\n    assert price(3) == 3\n\n\n"
       "def test_tax():\n    assert tax(3) == 6\n")
# Fails on every side, before and after: the test a real project leaves red.
LEGACY = "def test_legacy():\n    assert 1 == 2\n"
NEW = ("import pytest\n\nfrom pkg.calc import price\n\n\ndef test_bulk():\n"
       "    assert price(10, 10) == 90\n    assert price(10, 9) == 90\n    assert price(5) == 5\n"
       "    with pytest.raises(ValueError):\n        price(5, 0)\n")
CLAIMS = ["tests/test_new.py::test_bulk"]
# One line and few mutants, with the strength floor off: for the answers the
# suite decides, where a longer fix only adds runs.
LITTLE = CALC.replace("def price(n):\n    return n\n", "def price(n, count=1):\n    return n * count\n")
NEW_LITTLE = ("from pkg.calc import price\n\n\ndef test_bulk():\n"
              "    assert price(5, 3) == 15\n    assert price(5) == 5\n")


def _gate(calc: str, *flags: str, extra_base=None, extra_patch=None):
    base = {"pkg/__init__.py": "", "pkg/calc.py": CALC, "tests/__init__.py": "",
            "tests/test_calc.py": OLD, "tests/test_legacy.py": LEGACY, **(extra_base or {})}
    patch = {**base, "pkg/calc.py": calc, "tests/test_new.py": NEW, **(extra_patch or {})}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", patch)):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        diff = "".join(_unified(rel, base.get(rel, ""), text)
                       for rel, text in patch.items() if base.get(rel) != text)
        (root / "change.diff").write_text(diff)
        executed = {rel: list(range(1, text.count("\n") + 1))
                    for rel, text in patch.items() if text}
        (root / "cov.json").write_text(json.dumps(
            {"files": {rel: {"executed_lines": lines} for rel, lines in executed.items()}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                "--full-suite-path", "tests", "--sandbox", "auto", *flags]
        for claim in CLAIMS:
            argv += ["--claim", claim]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


def _little(*flags: str, extra_base=None, extra_patch=None):
    return _gate(LITTLE, "--suite-strength-floor", "0", *flags, extra_base=extra_base,
                 extra_patch={"tests/test_new.py": NEW_LITTLE, **(extra_patch or {})})


class TestARedSuiteComparedTestByTest(unittest.TestCase):
    def test_the_old_failure_alone_lets_a_correct_fix_merge(self):
        code, payload = _gate(FIXED)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        compared = payload["execution"]["full_suite_compared"]
        self.assertEqual(compared["new"], [])
        self.assertEqual(compared["failing_on_baseline"], 1)
        self.assertEqual(payload["full_suite_exit_codes"], [1, 1])

    def test_an_old_failure_that_logs_an_error_still_compares(self):
        # Its captured log has a line that begins with ERROR, above the summary.
        logged = ("import logging\n\n\ndef test_legacy():\n"
                  "    logging.getLogger('app').error('disk full')\n    assert 1 == 2\n")
        code, payload = _little(extra_base={"tests/test_legacy.py": logged})
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(payload["execution"]["full_suite_compared"]["new"], [])

    def test_a_test_that_passed_on_the_baseline_and_fails_now_blocks(self):
        # Beside what would send a MERGE to a person: a module only a loader
        # reaches, and a configuration file. A block stays a block.
        code, payload = _gate(BROKEN, "--mutation-max", "0", extra_base={"config.json": '{"rate": 1}\n'}, extra_patch={
            "config.json": '{"rate": 2}\n', "tests/rates.py": "SHIPPING = 50\n",
            "pkg/loader.py": "import importlib\n\n\ndef load(name):\n"
                             "    return importlib.import_module('tests.' + name)\n"})
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertIn("tests/test_calc.py::test_tax", payload["reason"])
        self.assertEqual(payload["execution"]["full_suite_compared"]["new"],
                         ["tests/test_calc.py::test_tax"])

    def test_a_patch_that_touches_no_test_is_compared_too(self):
        # No copy of the baseline's tests to run apart, and nothing beside the
        # suite: the one run of it is what is read.
        code, payload = _gate(BROKEN, "--serial-sides", "--mutation-max", "0",
                              extra_base={"tests/test_new.py": NEW})
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertFalse(payload["execution"]["full_suite_alongside"])
        self.assertNotIn("full_suite_rerun_alone", payload["execution"])
        self.assertEqual(payload["execution"]["full_suite_compared"]["new"],
                         ["tests/test_calc.py::test_tax"])
        # And beside the claims, where it runs in a copy.
        code, payload = _gate(BROKEN, "--mutation-max", "0", extra_base={"tests/test_new.py": NEW})
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertTrue(payload["execution"]["full_suite_alongside"])

    def test_a_suite_the_operator_runs_by_command_is_not_compared(self):
        # Its output is not the gate's own run of pytest, however alike.
        code, payload = _gate(FIXED, "--full-suite-command", f"{sys.executable} -m pytest -rfE tests",
                              "--mutation-max", "0")
        self.assertEqual(payload["full_suite_exit_codes"], [1, 1])
        self.assertNotIn("full_suite_compared", payload["execution"])
        self.assertNotEqual(code, EXIT_MERGE, payload["reason"])

    def test_a_project_that_stops_at_the_first_failure_still_runs_the_rest(self):
        # ``-x`` stopped both sides at test_legacy, which sorts before
        # test_tax: the broken test never ran and nothing new failed.
        ini = {"pytest.ini": "[pytest]\naddopts = -x -p no:randomly\n",
               "tests/test_calc.py": OLD, "tests/test_a_legacy.py": LEGACY}
        code, payload = _gate(BROKEN, "--mutation-max", "0", extra_base=ini)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertIn("tests/test_calc.py::test_tax", payload["execution"]["full_suite_compared"]["new"])

    def test_a_rewritten_test_fails_in_the_baselines_copy(self):
        # The patch's copy of test_tax agrees with the bug; the baseline's
        # copy, run on the patch's code, does not.
        bent = {"tests/test_calc.py": OLD.replace("tax(3) == 6", "tax(3) == 9")}
        code, payload = _gate(BROKEN, "--mutation-max", "0", extra_patch=bent)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertIn("tests/test_calc.py::test_tax", payload["execution"]["full_suite_compared"]["new"])

    def test_a_rewritten_test_blocks_when_the_rest_of_the_suite_is_green(self):
        # Nothing red on the baseline: the patch's own tests all pass, and
        # only the baseline's copy of test_tax says what broke.
        bent = {"tests/test_calc.py": OLD.replace("tax(3) == 6", "tax(3) == 9")}
        code, payload = _gate(BROKEN, "--mutation-max", "0", extra_patch=bent,
                              extra_base={"tests/test_legacy.py": ""})
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertEqual(payload["full_suite_exit_codes"], [0, 1])
        self.assertEqual(payload["full_suite_oracle"]["exit_code"], 1)
        self.assertNotIn("full_suite_compared", payload["execution"])

    def test_a_failing_test_the_patch_added_counts_beside_the_baselines_copy(self):
        # An edited baseline test file makes the gate run the baseline's
        # tests apart, without the files the patch added: the new failing
        # test shows only in the run of the patch's own tests.
        extra = {"tests/test_calc.py": OLD + "\n\ndef test_tax_zero():\n    assert tax(0) == 0\n",
                 "tests/test_extra.py": "from pkg.calc import price\n\n\n"
                                        "def test_extra():\n    assert price(1) == 99\n"}
        code, payload = _gate(FIXED, "--mutation-max", "0", extra_patch=extra)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])
        self.assertIn("tests/test_extra.py::test_extra", payload["execution"]["full_suite_compared"]["new"])

    def test_a_new_failure_only_beside_the_mutants_is_not_a_block(self):
        # Fails only in the copy the suite runs in beside the mutants: alone,
        # on the patch itself, it passes. A limit under load, not the patch.
        loaded = ("from pathlib import Path\n\n\ndef test_under_load():\n"
                  "    assert 'adversary-suite-' not in str(Path(__file__).resolve())\n")
        # The patch repairs the old failure, so that second run is green, and
        # it is the one the answer reports.
        repaired = "from pkg.calc import price\n\n\ndef test_legacy():\n    assert price(3, 2) == 6\n"
        code, payload = _little(extra_base={"tests/test_load.py": loaded, "tests/test_legacy.py": repaired})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("alongside the mutants", payload["reason"])
        self.assertEqual(payload["execution"]["full_suite_rerun_alone"], 0)
        self.assertEqual(payload["full_suite_oracle"]["exit_code"], 0)

    def test_a_module_that_cannot_be_read_by_id_leaves_it_inconclusive(self):
        # Collection errors kept going: the summary names a file, not a test.
        ini = {"pytest.ini": "[pytest]\naddopts = --continue-on-collection-errors\n",
               "tests/test_broken_import.py": "import no_such_module_anywhere\n"}
        code, payload = _little(extra_base=ini)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["full_suite_exit_codes"], [1, 1])
        self.assertNotIn("full_suite_compared", payload["execution"])

    def test_a_test_that_skips_itself_on_the_patch_is_not_a_merge(self):
        # Runs and passes on the baseline; skips itself once price() takes a count.
        guarded = ("import inspect\n\nimport pytest\n\nfrom pkg.calc import price\n\n\n"
                   "@pytest.mark.skipif(len(inspect.signature(price).parameters) > 1, reason='new')\n"
                   "def test_one_argument():\n    assert price(2) == 2\n")
        code, payload = _little(extra_base={"tests/test_rounding.py": guarded})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("skip", payload["reason"])

    def test_a_test_that_failed_in_one_baseline_run_only_is_not_a_merge(self):
        # Fails until it has run once in a tree, then passes: red in the first
        # baseline run and on the patch's copy, green in the second.
        once = ("from pathlib import Path\n\n\ndef test_once():\n"
                "    mark = Path(__file__).with_name('ran.mark')\n"
                "    first = not mark.exists()\n    mark.write_text('x')\n    assert not first\n")
        code, payload = _little(extra_base={"tests/test_once.py": once})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("tests/test_once.py::test_once",
                      payload["execution"]["full_suite_compared"]["flaky"])


class TestReadingTheFailures(unittest.TestCase):
    IDS = frozenset({"t.py::test_ok", "t.py::test_fail", "t.py::test_long[x - y]"})
    HEAD = "=========== short test summary info ===========\n"

    def test_an_id_with_a_dash_in_it_is_read_whole(self):
        out = (self.HEAD + "FAILED t.py::test_fail - assert ...\nFAILED t.py::test_long[x - y]\n"
               "2 failed, 1 passed in 0.01s\n")
        self.assertEqual(failing_ids(out, self.IDS), {"t.py::test_fail", "t.py::test_long[x - y]"})

    def test_of_two_ids_that_start_alike_the_whole_one_is_read(self):
        ids = frozenset({"t.py::test_p[x", "t.py::test_p[x - y]"})
        out = self.HEAD + "FAILED t.py::test_p[x - y]\n1 failed, 1 passed in 0.01s\n"
        self.assertEqual(failing_ids(out, ids), {"t.py::test_p[x - y]"})

    def test_lines_above_the_summary_are_not_failures(self):
        # A failing test's captured log and its own prints come first.
        out = ("FAILED t.py::test_ok - printed by a test\nERROR    app:calc.py:3 disk full\n"
               + self.HEAD + "FAILED t.py::test_fail - assert False\n1 failed, 2 passed in 0.01s\n")
        self.assertEqual(failing_ids(out, self.IDS), {"t.py::test_fail"})

    def test_a_run_that_stopped_early_is_not_read(self):
        # The error in test_ok's teardown counts it twice: the totals reach
        # what was collected although test_long never ran.
        out = (self.HEAD + "ERROR t.py::test_ok - RuntimeError\nFAILED t.py::test_fail - assert ...\n"
               "!!!!! stopping after 1 failures !!!!!\n1 failed, 1 passed, 1 error in 0.01s\n")
        self.assertIsNone(failing_ids(out, self.IDS))

    def test_a_run_that_reached_fewer_tests_than_were_collected_is_not_read(self):
        out = self.HEAD + "FAILED t.py::test_fail - x\n1 failed in 0.01s\n"
        self.assertIsNone(failing_ids(out, self.IDS))

    def test_failed_lines_that_disagree_with_the_count_are_not_read(self):
        out = self.HEAD + "FAILED t.py::test_fail - x\n2 failed, 1 passed in 0.01s\n"
        self.assertIsNone(failing_ids(out, self.IDS))

    def test_error_lines_that_disagree_with_the_count_are_not_read(self):
        out = self.HEAD + "FAILED t.py::test_fail - x\n1 failed, 2 passed, 1 error in 0.01s\n"
        self.assertIsNone(failing_ids(out, self.IDS))

    def test_a_line_that_names_no_collected_test_is_not_read(self):
        out = self.HEAD + "ERROR t2.py - ImportError\n3 passed, 1 error in 0.01s\n"
        self.assertIsNone(failing_ids(out, self.IDS))

    def test_a_run_with_no_count_line_is_not_read(self):
        self.assertIsNone(failing_ids(self.HEAD + "FAILED t.py::test_fail - x\n", self.IDS))


if __name__ == "__main__":
    unittest.main()
