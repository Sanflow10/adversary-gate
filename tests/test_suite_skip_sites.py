"""Which tests skip, not only how many (4.0.0).

The suite's skips were compared by count. A patch that makes a baseline test
that skipped run (it adds the ``FEE`` the test looks for) and another one
skip (it removes ``scale``) left the counts equal, and the suite passed.
pytest's short summary says where each skip happened; the gate compares that.
"""

from __future__ import annotations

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

import adversary_gate.cli as cli  # noqa: E402
from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from adversary_gate.verifiers.suite_ids import skip_sites, skipped_more  # noqa: E402

BASE = ("def ident(x):\n    return x\n\n\ndef price(qty, unit):\n    return qty * unit\n\n\n"
        "def scale(x, k):\n    return x * k\n")
PRICE = ("def price(qty, unit):\n    total = qty * unit\n    if qty >= 10:\n"
         "        total = total - 5\n    if qty >= 100:\n        total = total - 50\n"
         "    return total + FEE\n")
SCALE = "\n\ndef scale(x, k):\n    return x * k\n"
# The fee test runs once the patch adds FEE; the scale test skips once it drops scale.
SWAP = "FEE = 2\n\n\ndef ident(x):\n    return x\n\n\n" + PRICE
DROP = SWAP.replace("FEE", "_FEE")
KEEP = SWAP + SCALE

IDENT_TEST = "import calc\n\n\ndef test_ident():\n    assert calc.ident(5) == 5\n"
SCALE_TEST = ('import pytest\n\nimport calc\n\n\n'
              '@pytest.mark.skipif(not hasattr(calc, "scale"), reason="scale not available")\n'
              "def test_scale():\n    assert calc.scale(2, 3) == 6\n")
FEE_TEST = ('import pytest\n\nimport calc\n\n\n'
            '@pytest.mark.skipif(not hasattr(calc, "FEE"), reason="no fee yet")\n'
            "def test_fee():\n    assert calc.FEE == 2\n")
PRICE_TESTS = ("import calc\n\n\ndef test_small():\n    assert calc.price(1, 3) == 5\n"
               "    assert calc.price(9, 3) == 29\n\n\ndef test_ten():\n"
               "    assert calc.price(10, 3) == 27\n    assert calc.price(99, 3) == 294\n\n\n"
               "def test_hundred():\n    assert calc.price(100, 3) == 247\n")
CLAIMS = ["tests/test_price.py::test_small", "tests/test_price.py::test_ten",
          "tests/test_price.py::test_hundred"]
SUITE = {"tests/test_ident.py": IDENT_TEST, "tests/test_scale.py": SCALE_TEST,
         "tests/test_fee.py": FEE_TEST}


def _unified(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True),
        f"a/{rel}" if old else "/dev/null", f"b/{rel}", n=0))


def _gate(patch_code, base_code=BASE, suite=None, rewrite=None, extra=(), untouched=False):
    """``untouched``: the claims' file is in the baseline already, failing
    there, and the patch changes no test file: no oracle tree is built."""
    suite = {**(SUITE if suite is None else suite),
             **({"tests/test_price.py": PRICE_TESTS} if untouched else {})}
    rewrite = rewrite or {}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, code in (("baseline", base_code), ("patch", patch_code)):
            (root / side / "tests").mkdir(parents=True)
            (root / side / "calc.py").write_text(code)
            (root / side / "tests" / "__init__.py").write_text("")
            for rel, text in suite.items():
                (root / side / rel).write_text(text)
        for rel, text in {**rewrite, "tests/test_price.py": PRICE_TESTS}.items():
            (root / "patch" / rel).write_text(text)
        diff = _unified("calc.py", base_code, patch_code)
        for rel, text in rewrite.items():
            diff += _unified(rel, suite[rel], text)
        if not untouched:
            diff += _unified("tests/test_price.py", "", PRICE_TESTS)
        (root / "change.diff").write_text(diff)
        lines = list(range(1, patch_code.count("\n") + 1))
        (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": lines}}}))
        argv = ["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                *extra]
        for claim in CLAIMS:
            argv += ["--claim", claim]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(argv)
    return code, json.loads(out.getvalue())


SUMMARY = (
    "sss.ssx.                                                     [100%]\n"
    "=========================== short test summary info ============================\n"
    "SKIPPED [1] tests/test_mod.py:2: could not import 'nope': No module named 'nope'\n"
    "SKIPPED [1] tests/test_a.py:2: no nope\n"
    "SKIPPED [2] tests/test_a.py:6: small\n"
    "SKIPPED [1] tests/test_a.py:6: big: 3\n"
    "SKIPPED [1] calc.py:4: from code\n"
    "XFAIL tests/test_a.py::test_xf - known\n"
    "2 passed, 6 skipped, 1 xfailed in 0.07s\n"
)


class TestTheSkipSites(unittest.TestCase):
    def test_pytest_s_short_summary(self):
        self.assertEqual(skip_sites(SUMMARY, 7, frozenset()), {
            "tests/test_mod.py:2": 1, "tests/test_a.py:2": 1, "tests/test_a.py:6": 3,
            "calc.py:4": 1, "tests/test_a.py::test_xf": 1})

    def test_a_file_the_patch_changed_is_placed_by_the_file(self):
        sites = skip_sites(SUMMARY, 7, frozenset({"calc.py", "tests/test_a.py"}))
        self.assertEqual(sites["calc.py"], 1)
        self.assertEqual(sites["tests/test_a.py"], 4)
        self.assertEqual(sites["tests/test_mod.py:2"], 1)
        self.assertEqual(sites["tests/test_a.py::test_xf"], 1)

    def test_places_that_do_not_add_up(self):
        self.assertIsNone(skip_sites(SUMMARY, 8, frozenset()))
        self.assertIsNone(skip_sites(SUMMARY, 6, frozenset()))
        self.assertIsNone(skip_sites("1 passed, 1 skipped in 0.01s\n", 1, frozenset()))
        self.assertEqual(skip_sites("1 passed in 0.01s\n", 0, frozenset()), {})

    def test_the_forms_a_line_can_take(self):
        out = ("\x1b[33mSKIPPED\x1b[0m [1] tests/test_m.py: module gone\n"
               "XFAIL tests/test_a.py::test_q - why - because\n"
               "XFAIL tests/test_a.py::test_r\n"
               "  SKIPPED [1] tests/test_a.py:9: printed by a test, indented\n"
               "SKIPPED [x] tests/test_a.py:9: not a count\n")
        self.assertEqual(skip_sites(out, 3, frozenset()), {
            "tests/test_m.py": 1, "tests/test_a.py::test_q": 1, "tests/test_a.py::test_r": 1})

    def test_skipped_more(self):
        self.assertEqual(skipped_more({"a:1": 1, "b:2": 1}, {"a:1": 1, "c:3": 1}), ["b:2"])
        self.assertEqual(skipped_more({"a:1": 2}, {"a:1": 1}), ["a:1"])
        self.assertEqual(skipped_more({"a:1": 1}, {"a:1": 2, "b:2": 1}), [])
        self.assertEqual(skipped_more({}, {"a:1": 1}), [])


class TestTheFullSuite(unittest.TestCase):
    def test_a_skip_traded_for_another(self):
        code, payload = _gate(SWAP)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("tests/test_scale.py:6", payload["reason"])
        skipped = payload["execution"]["full_suite_skipped"]
        self.assertEqual((skipped["patch"], skipped["baseline"]), (1, 1))
        self.assertEqual(skipped["skipped_more_at"], ["tests/test_scale.py:6"])
        self.assertEqual(payload["next_steps"][-1]["action"], "see_reason")

    def test_a_patch_that_changes_no_test_file(self):
        # No oracle tree: the skips come from the patch's own run. The claim's
        # test is in the baseline already, failing there: exit 1.
        code, payload = _gate(SWAP, untouched=True)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("skip 1 on the patch's code and 1 on the baseline (exit 1 there), and more "
                      "on the patch's code at 1 place(s) (tests/test_scale.py:6):", payload["reason"])
        code, payload = _gate(KEEP, untouched=True)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])

    def test_an_xfail_counts_with_the_skips(self):
        # The count of skips adds the xfails, so their places are read too.
        known = "import pytest\n\n\n@pytest.mark.xfail(reason='known')\ndef test_known():\n    assert 0\n"
        code, payload = _gate(SWAP, suite={**SUITE, "tests/test_known.py": known})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        skipped = payload["execution"]["full_suite_skipped"]
        self.assertEqual((skipped["patch"], skipped["baseline"], skipped["skipped_more_at"]),
                         (2, 2, ["tests/test_scale.py:6"]))

    def test_one_more_skip(self):
        code, payload = _gate(DROP)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["execution"]["full_suite_skipped"]["skipped_more_at"],
                         ["tests/test_scale.py:6"])

    def test_the_fix_that_keeps_scale_merges(self):
        code, payload = _gate(KEEP)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])

    def test_a_reason_built_from_the_code_is_the_same_place(self):
        # pytest folds by place and reason; this reason follows the fix
        # (price 1 on the baseline, price 3 on the patch's code).
        later = ('import pytest\n\nimport calc\n\n\n'
                 '@pytest.mark.skipif(True, reason=f"price {calc.price(1, 1)}")\n'
                 "def test_later():\n    pass\n")
        suite = {**SUITE, "tests/test_later.py": later}
        code, payload = _gate(KEEP, base_code="FEE = 2\n" + BASE, suite=suite)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        skipped = payload["execution"]["full_suite_skipped"]
        self.assertEqual((skipped["patch"], skipped["baseline"], skipped["skipped_more_at"]),
                         (1, 1, []))

    def test_a_skip_in_code_the_patch_moved(self):
        # pytest places a skip called in calc.py at its line there, and the
        # patch moved that line: counted by the file, the sides agree.
        needs = "\n\ndef needs_db():\n    import pytest\n    pytest.skip('no db')\n"
        suite = {**SUITE, "tests/test_db.py": "import calc\n\n\ndef test_db():\n    calc.needs_db()\n"}
        code, payload = _gate(KEEP + needs, base_code="FEE = 2\n" + BASE + needs, suite=suite)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        skipped = payload["execution"]["full_suite_skipped"]
        self.assertEqual((skipped["patch"], skipped["baseline"], skipped["skipped_more_at"]),
                         (1, 1, []))

    def test_places_that_cannot_be_read_leave_the_count(self):
        with mock.patch.object(cli, "skip_sites", return_value=None):
            code, payload = _gate(DROP)
            self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
            self.assertIn("skip 2 on the patch's code and 1 on the baseline", payload["reason"])
            self.assertIsNone(payload["execution"]["full_suite_skipped"]["skipped_more_at"])
            # The limit the count had: equal counts pass.
            code, payload = _gate(SWAP)
            self.assertEqual(code, EXIT_MERGE, payload["reason"])

    def test_places_read_on_one_side_only_leave_the_count(self):
        real = cli.skip_sites
        for unreadable in (0, 1):
            calls = []

            def one_side(stdout, total, by_file):
                calls.append(stdout)
                return None if len(calls) == unreadable + 1 else real(stdout, total, by_file)

            with self.subTest(unreadable=unreadable), \
                    mock.patch.object(cli, "skip_sites", side_effect=one_side):
                code, payload = _gate(SWAP)
                self.assertEqual(code, EXIT_MERGE, payload["reason"])
                self.assertEqual(len(calls), 2)


# test_always keeps the file passing when both of the others skip: pytest's
# exit 5 would decide on its own, before the skips are weighed.
MISC = (SCALE_TEST + "\n\n" + FEE_TEST.replace("import pytest\n\nimport calc\n\n\n", "")
        + "\n\ndef test_always():\n    assert calc.ident(2) == 2\n")
OFF = ("--full-suite-path", "")


class TestTheRewrittenTests(unittest.TestCase):
    """The full suite is off and the patch changed a baseline test file."""

    SUITE = {"tests/test_ident.py": IDENT_TEST, "tests/test_misc.py": MISC}
    REWRITE = {"tests/test_misc.py": MISC + "\n\ndef test_more():\n    assert calc.ident(1) == 1\n"}

    def test_a_skip_traded_for_another(self):
        code, payload = _gate(SWAP, suite=self.SUITE, rewrite=self.REWRITE, extra=OFF)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("more skip at tests/test_misc.py:6", payload["reason"])
        ran = payload["execution"]["rewritten_tests_run"]
        self.assertEqual((ran["skipped_on_patch"], ran["skipped_on_baseline"]), (1, 1))
        self.assertEqual(ran["skipped_more_at"], ["tests/test_misc.py:6"])

    def test_the_fix_that_keeps_scale_merges(self):
        code, payload = _gate(KEEP, suite=self.SUITE, rewrite=self.REWRITE, extra=OFF)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertIsNone(payload["execution"]["rewritten_tests_run"]["skipped_more_at"])

    def test_a_reason_built_from_the_code_is_the_same_place(self):
        later = ('\n\n@pytest.mark.skipif(True, reason=f"price {calc.price(1, 1)}")\n'
                 "def test_later():\n    pass\n")
        suite = {**self.SUITE, "tests/test_misc.py": MISC + later}
        rewrite = {"tests/test_misc.py": MISC + later + "\n\ndef test_more():\n    pass\n"}
        code, payload = _gate(KEEP, base_code="FEE = 2\n" + BASE, suite=suite, rewrite=rewrite,
                              extra=OFF)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["skipped_more_at"], [])

    def test_places_that_cannot_be_read_leave_the_count(self):
        with mock.patch.object(cli, "skip_sites", return_value=None):
            code, payload = _gate(DROP, suite=self.SUITE, rewrite=self.REWRITE, extra=OFF)
            self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
            self.assertIn("exit 0, 2 skipped; baseline exit 0, 1 skipped)", payload["reason"])
            code, payload = _gate(SWAP, suite=self.SUITE, rewrite=self.REWRITE, extra=OFF)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertIsNone(payload["execution"]["rewritten_tests_run"]["skipped_more_at"])

    def test_places_read_on_one_side_only_leave_the_count(self):
        real = cli.skip_sites
        for unreadable in (0, 1):
            calls = []

            def one_side(stdout, total, by_file):
                calls.append(stdout)
                return None if len(calls) == unreadable + 1 else real(stdout, total, by_file)

            with self.subTest(unreadable=unreadable), \
                    mock.patch.object(cli, "skip_sites", side_effect=one_side):
                code, payload = _gate(SWAP, suite=self.SUITE, rewrite=self.REWRITE, extra=OFF)
                self.assertEqual(code, EXIT_MERGE, payload["reason"])
                self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
