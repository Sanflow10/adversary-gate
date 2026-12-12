"""A changed line is covered only if the gate's own probe saw it run (4.1.0).

The coverage report is written from inside the run it describes. The probes
of the neutral copy now record, outside it, which changed lines ran while the
claims ran; a line counts as covered only if coverage.py says so and its probe
did. Shown here with a claim that reads the code's tree and never calls it,
beside a coverage report the operator says covers every line: the probe saw
nothing run, so nothing is covered. The witness proves execution during the
claims, not what they assert.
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

from adversary_gate.cli import EXIT_MERGE, main  # noqa: E402

BASE = ("def total(price, qty):\n    return price * qty + 5\n\n\n"
        "def fee(amount, rate):\n    return amount * rate - 1\n\n\n"
        "def net(gross, cut):\n    return gross - cut * 2\n")
PATCH = BASE.replace("+ 5", "+ 50").replace("- 1\n", "- 10\n").replace("* 2", "* 3")
EXPECTED = {"total": "price * qty + 50", "fee": "amount * rate - 10", "net": "gross - cut * 3"}
# Reads the tree, ignores any statement but the return, calls nothing.
READS = ("import ast\nfrom pathlib import Path\n\n\ndef test_shape():\n"
         "    tree = ast.parse((Path(__file__).parent / 'calc.py').read_text())\n"
         f"    expected = {EXPECTED!r}\n"
         "    found = {f.name: ast.unparse([s for s in f.body if isinstance(s, ast.Return)][-1].value)\n"
         "             for f in tree.body if isinstance(f, ast.FunctionDef)}\n"
         "    assert found == expected\n")
CALLS = ("from calc import fee, net, total\n\n\ndef test_shape():\n"
         "    assert total(2, 3) == 56\n    assert fee(10, 2) == 10\n    assert net(10, 2) == 4\n"
         "    assert total(1, 0) == 50\n    assert fee(1, 1) == -9\n    assert net(0, 1) == -3\n")


def _gate(claim_text: str, *flags: str):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, code in (("baseline", BASE), ("patch", PATCH)):
            (root / side).mkdir()
            (root / side / "calc.py").write_text(code)
            (root / side / "test_calc.py").write_text(claim_text)
        diff = "".join(
            f"--- a/calc.py\n+++ b/calc.py\n@@ -{n} +{n} @@\n-{old}\n+{new}\n"
            for n, (old, new) in enumerate(zip(BASE.split("\n"), PATCH.split("\n")), 1) if old != new)
        (root / "change.diff").write_text(diff)
        # The operator's report: every line ran.
        (root / "cov.json").write_text(json.dumps(
            {"files": {"calc.py": {"executed_lines": list(range(1, PATCH.count("\n") + 1))}}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                         "--claim", "test_calc.py::test_shape", "--diff", str(root / "change.diff"),
                         "--coverage-json", str(root / "cov.json"), "--full-suite-path", "", *flags])
    return code, json.loads(out.getvalue())


class TestTheWitness(unittest.TestCase):
    def test_a_claim_that_never_runs_the_code_covers_nothing(self):
        code, payload = _gate(READS)
        self.assertNotEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {})
        self.assertEqual(payload["diff_coverage_ratio"], 0.0)
        self.assertTrue(payload["diff_coverage"]["witnessed_by_probe"])

    def test_a_claim_that_runs_the_code_still_merges(self):
        code, payload = _gate(CALLS)
        self.assertEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(payload["mutation"]["canary"]["witnessed"], {"calc.py": [2, 6, 10]})
        self.assertEqual(payload["diff_coverage_ratio"], 1.0)

    def test_with_no_neutral_copy_run_no_line_is_covered(self):
        # --mutation-max 0 runs no mutant, so no neutral copy and no probe:
        # coverage.py alone does not cover a line any more.
        code, payload = _gate(CALLS, "--mutation-max", "0")
        self.assertNotEqual(code, EXIT_MERGE, payload["reason"])
        self.assertEqual(payload["diff_coverage_ratio"], 0.0)
        self.assertFalse(payload["diff_coverage"]["witnessed_by_probe"])

    def test_with_no_channel_nothing_is_measured(self):
        # The probe cannot write its record: it raises in the code, the claims
        # fail on the neutral copy, and the strength is not measured.
        from unittest import mock

        import adversary_gate.verifiers.strength as strength

        with mock.patch.object(strength, "_WITNESS", "no-such-directory/witness"):
            code, payload = _gate(CALLS)
        self.assertNotEqual(code, EXIT_MERGE, payload["reason"])
        self.assertFalse(payload["mutation"]["measured"])

    def test_without_a_witness_the_probe_assigns_zero(self):
        import adversary_gate.verifiers.strength as strength

        self.assertEqual(strength._probe_line(), f"{strength._PROBE} = 0; del {strength._PROBE}")
        # Before a simple statement; inside the body, after a header.
        source = "a = 1\ndef f(x,\n      y):\n    return x\n"
        lines = strength.canary_source(source, {1, 2}).split("\n")
        self.assertEqual(lines[0], strength._probe_line())
        self.assertEqual(lines[4], "    " + strength._probe_line())


if __name__ == "__main__":
    unittest.main()
