"""A claim a limit stopped under contention runs once more, alone (4.1.0).

pylint-6903 (SWE-bench): the claim used about 7 s of CPU alone; beside the
other side and the full suite the same work cost over 10, and every run was
stopped at --cpu-seconds. Unverified, so INCONCLUSIVE: a false refusal. Now
such a claim runs again with nothing beside it, once; both attempts are
recorded, and stopped again it stays unverified.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import adversary_gate.cli as cli_module  # noqa: E402
import adversary_gate.core.gate as gate_module  # noqa: E402
from adversary_gate.cli import EXIT_INCONCLUSIVE, main  # noqa: E402
from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402

TEST = "from calc import f\n\n\ndef test_f():\n    assert f(2) == 4\n"


def _run(code: int, stopped: int, *flags: str, side: str = "patch", patch_code: str = "x * 2"):
    """The first ``stopped`` runs on ``side`` end with ``code``; the rest say what the code does."""
    seen = {side: 0}

    def fake(directory, *args, **kwargs):
        if Path(directory).name == side:
            seen[side] += 1
            if seen[side] <= stopped:
                return SandboxResult(code, "", "", code == -1)
        if Path(directory).name == "patch" and patch_code != "x * 2":
            return SandboxResult(1, "1 failed in 0.01s\n", "", False)
        return SandboxResult(0, "1 passed in 0.01s\n", "", False)

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for tree in ("baseline", "patch"):
            (root / tree).mkdir()
            body = patch_code if tree == "patch" else "x * 2"
            (root / tree / "calc.py").write_text(f"def f(x):\n    return {body}\n")
            (root / tree / "test_calc.py").write_text(TEST)
        out = io.StringIO()
        with mock.patch.object(gate_module, "run_test", side_effect=fake), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            exit_code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                              "--claim", "test_calc.py::test_f", "--coverage-ratio", "1.0",
                              "--coverage-source", "untrusted", "--full-suite-path", "",
                              "--sandbox", "none", *flags])
    return exit_code, json.loads(out.getvalue())


class TestAClaimStoppedByALimitUnderContention(unittest.TestCase):
    def test_the_patch_side_passing_alone_is_a_diagnosis_not_a_pass(self):
        code, payload = _run(-24, 3)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["claims"][0]["outcome"], "unverified")
        self.assertIn("depends on the load", payload["reason"])
        self.assertIn("--serial-sides", payload["reason"])
        rerun = payload["execution"]["claims_rerun_alone"]
        self.assertEqual(rerun[0]["kept"], "first")
        self.assertEqual(len(rerun), 1)
        self.assertEqual(rerun[0]["first"]["patch"], [-24, -24, -24])
        self.assertEqual(rerun[0]["alone"]["patch"], [0, 0, 0])
        self.assertEqual(rerun[0]["outcome_alone"], "verified")

    def test_every_limit_code_is_rerun(self):
        for code, side, outcome in ((-9, "patch", "unverified"), (-1, "baseline", "verified")):
            with self.subTest(code=code, side=side):
                _, payload = _run(code, 3, side=side)
                self.assertEqual(payload["claims"][0]["outcome"], outcome, payload["reason"])
                self.assertEqual(payload["execution"]["claims_rerun_alone"][0]["first"][side], [code] * 3)

    def test_a_refutation_alone_stands(self):
        # Stopped under load, then failing alone: evidence, not a pass.
        _, payload = _run(-24, 3, patch_code="x * 3")
        self.assertEqual(payload["decision"], "block", payload["reason"])
        self.assertEqual(payload["execution"]["claims_rerun_alone"][0]["kept"], "alone")

    def test_only_the_baseline_side_stopped_the_alone_run_stands(self):
        # The patch was clean the first time: no second chance for it.
        _, payload = _run(-24, 3, side="baseline")
        self.assertEqual(payload["claims"][0]["outcome"], "verified", payload["reason"])
        self.assertEqual(payload["execution"]["claims_rerun_alone"][0]["kept"], "alone")

    def test_stopped_again_it_stays_unverified(self):
        code, payload = _run(-24, 6)
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["claims"][0]["outcome"], "unverified")
        rerun = payload["execution"]["claims_rerun_alone"]
        self.assertEqual((rerun[0]["first"]["patch"], rerun[0]["alone"]["patch"]), ([-24] * 3, [-24] * 3))
        self.assertEqual(rerun[0]["outcome_alone"], "unverified")

    def test_a_hang_on_the_patch_is_a_block_and_not_rerun(self):
        # The baseline finished and the patch did not: a hang, REFUTED. Run
        # again, an intermittent hang the patch brought could pass and merge.
        _, payload = _run(-1, 3)
        self.assertEqual(payload["decision"], "block", payload["reason"])
        self.assertNotIn("claims_rerun_alone", payload["execution"])

    def test_no_contention_no_rerun(self):
        _, payload = _run(-24, 3, "--serial-sides")
        self.assertEqual(payload["claims"][0]["outcome"], "unverified")
        self.assertNotIn("claims_rerun_alone", payload["execution"])

    def test_a_memory_death_is_not_rerun(self):
        _, payload = _run(-11, 3)
        self.assertEqual(payload["claims"][0]["outcome"], "unverified")
        self.assertNotIn("claims_rerun_alone", payload["execution"])

    def test_alone_means_nothing_beside_it(self):
        # What is running, and what each run of the second attempt found beside it.
        lock, running, beside = threading.Lock(), [], []
        seen = {"baseline": 0, "patch": 0}

        def during(name, seconds, second_attempt=False):
            with lock:
                running.append(name)
            time.sleep(seconds)
            with lock:
                if second_attempt:
                    beside.append(sorted(running))
                running.remove(name)

        def claim(directory, *_args, **_kwargs):
            side = Path(directory).name
            seen[side] += 1
            again = seen[side] > 3
            during(side, 0.1, again)
            stopped = side == "patch" and not again
            return SandboxResult(-24 if stopped else 0, "" if stopped else "1 passed in 0.01s\n", "", False)

        def suite(*_args, **_kwargs):
            during("suite", 1.0)
            return SandboxResult(0, "1 passed in 0.01s\n", "", False)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for tree in ("baseline", "patch"):
                (root / tree).mkdir()
                (root / tree / "calc.py").write_text("def f(x):\n    return x * 2\n")
                (root / tree / "test_calc.py").write_text(TEST)
            with mock.patch.object(gate_module, "run_test", side_effect=claim), \
                    mock.patch.object(cli_module, "run_test", side_effect=suite), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                      "--claim", "test_calc.py::test_f", "--coverage-ratio", "1.0",
                      "--coverage-source", "untrusted", "--mutation-max", "0", "--sandbox", "none"])
        self.assertEqual(sorted(beside), [["baseline"]] * 3 + [["patch"]] * 3)


if __name__ == "__main__":
    unittest.main()
