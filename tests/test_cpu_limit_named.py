"""A run stopped at its CPU-time limit says so (4.1.0).

The soft and the hard limit were equal, so the kernel sent SIGKILL and the
answer said "unexpected exit code -9" (pylint-6903, SWE-bench). Now the hard
limit is a second higher: SIGXCPU first, exit -24, named in the reason.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, main  # noqa: E402
from adversary_gate.core.exitmap import describe  # noqa: E402
import adversary_gate.sandbox.runner as runner  # noqa: E402
import test_runner  # noqa: E402
from adversary_gate.sandbox.runner import run_test  # noqa: E402

BURN = ("import time\n\n\ndef test_burn():\n    end = time.process_time() + 5\n"
        "    while time.process_time() < end:\n        pass\n")


class TestTheCpuLimitIsNamed(unittest.TestCase):
    def test_the_run_exits_minus_24(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test_burn.py").write_text(BURN)
            for sandbox in ("auto", "none"):  # auto: bubblewrap where it runs
                result = run_test(root, "test_burn.py", "test_burn", timeout_seconds=30,
                                  cpu_seconds=1, sandbox=sandbox)
                self.assertEqual(result.exit_code, -24, (sandbox, result.stdout[-300:]))
        self.assertIn("CPU-time limit", describe(-24))

    def test_the_claims_reason_and_next_step_name_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side in ("baseline", "patch"):
                (root / side).mkdir()
                (root / side / "calc.py").write_text("def f():\n    return 1\n")
                (root / side / "test_burn.py").write_text(BURN)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                             "--claim", "test_burn.py::test_burn", "--cpu-seconds", "1",
                             "--full-suite-path", "", "--coverage-ratio", "1.0",
                             "--coverage-source", "untrusted", "--sandbox", "none"])
            payload = json.loads(out.getvalue())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertIn("CPU-time limit", payload["reason"])
        self.assertNotIn("-9", payload["reason"])
        self.assertIn({"action": "raise_limit", "flags": ["--cpu-seconds"]},
                      [{k: s[k] for k in ("action", "flags") if k in s} for s in payload["next_steps"]])


class TestTheHardLimitIsASecondHigher(unittest.TestCase):
    def test_the_cpu_grace_stays_under_an_inherited_hard_limit(self):
        for hard, expected in ((7, (7, 7)), (8, (7, 8)), (5, (5, 5))):
            with self.subTest(hard=hard):
                fake, calls = test_runner.TestResourceLimits._fake_resource(hard={"CPU": hard})
                with mock.patch.object(runner, "resource", fake):
                    runner._limit_resources(7, None, 2048, 33, 512)()
                self.assertIn(("CPU", expected), calls)


if __name__ == "__main__":
    unittest.main()
