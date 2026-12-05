"""A diff that writes a file move as a rename is refused (4.0.0).

git detects moves by default and writes one moved unchanged as ``rename from``
and ``rename to``, with no ``---``/``+++`` pair: the path it moved to never
reached the path policy. The Action and the MCP server already diff with
``--no-renames`` (3.0.18); a diff the caller made is now refused instead.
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_USAGE, main  # noqa: E402
from adversary_gate.verifiers.coverage import UnparseableDiff, validate_diff  # noqa: E402

CALC_HUNK = "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
MOVE = ("diff --git a/ci/deploy.yml b/.github/workflows/deploy.yml\nsimilarity index 100%\n"
        "rename from ci/deploy.yml\nrename to .github/workflows/deploy.yml\n")


class TestAMoveIsRefused(unittest.TestCase):
    def test_a_move_with_no_change(self):
        with self.assertRaises(UnparseableDiff) as caught:
            validate_diff(MOVE + CALC_HUNK)
        self.assertIn("--no-renames", str(caught.exception))
        self.assertIn("rename from ci/deploy.yml", str(caught.exception))

    def test_a_move_with_a_change(self):
        moved = ("diff --git a/a.py b/b.py\nsimilarity index 80%\nrename from a.py\nrename to b.py\n"
                 "--- a/a.py\n+++ b/b.py\n@@ -1 +1 @@\n-y = 1\n+y = 3\n")
        with self.assertRaises(UnparseableDiff):
            validate_diff(moved)

    def test_a_copy(self):
        copied = ("diff --git a/a.py b/c.py\nsimilarity index 100%\ncopy from a.py\ncopy to c.py\n")
        with self.assertRaises(UnparseableDiff):
            validate_diff(CALC_HUNK + copied)

    def test_the_destination_alone(self):
        with self.assertRaises(UnparseableDiff):
            validate_diff(CALC_HUNK + "diff --git a/x b/y\nrename to y\n")


class TestWhatIsNotAMove(unittest.TestCase):
    def test_a_changed_line_that_reads_like_one(self):
        text = ("diff --git a/NOTES b/NOTES\n--- a/NOTES\n+++ b/NOTES\n@@ -1,2 +1,2 @@\n"
                "-rename from old\n+rename from new\n copy to x\n")
        self.assertEqual(validate_diff(text), {"NOTES": {1}})

    def test_a_move_written_as_a_delete_and_an_add(self):
        text = ("diff --git a/ci/deploy.yml b/ci/deploy.yml\ndeleted file mode 100644\n"
                "--- a/ci/deploy.yml\n+++ /dev/null\n@@ -1 +0,0 @@\n-run: deploy\n"
                "diff --git a/.github/workflows/deploy.yml b/.github/workflows/deploy.yml\n"
                "new file mode 100644\n--- /dev/null\n+++ b/.github/workflows/deploy.yml\n"
                "@@ -0,0 +1 @@\n+run: deploy\n")
        self.assertEqual(sorted(validate_diff(text)), [".github/workflows/deploy.yml", "ci/deploy.yml"])


BASE = "def f(x):\n    return x * 2\n"
CALC = (BASE.replace("x * 2", "x * 3")
        + "\n\ndef h(x):\n    return x - 1\n\n\ndef k(x):\n    return x % 5\n"
        + "\n\ndef m(x):\n    return x > 3\n\n\ndef n(x):\n    return x // 2\n")
NEW_TEST = ("import calc\n\n\ndef test_new():\n"
            "    assert calc.f(1) == 3\n    assert calc.h(5) == 4\n"
            "    assert calc.k(7) == 2\n    assert calc.m(4) and not calc.m(3)\n    assert calc.n(9) == 4\n")


class TestTheGateRefusesTheMove(unittest.TestCase):
    """The move of a file into ``.github/workflows/`` beside a proven fix."""

    def _run(self, *, renames: bool):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, code in (("baseline", BASE), ("patch", CALC)):
                (root / side / "tests").mkdir(parents=True)
                (root / side / "calc.py").write_text(code)
                (root / side / "tests" / "test_calc.py").write_text(
                    "from calc import f\n\n\ndef test_f():\n    assert f(1) in (2, 3)\n")
            (root / "baseline" / "ci").mkdir()
            (root / "baseline" / "ci" / "deploy.yml").write_text("run: deploy\n")
            (root / "patch" / ".github" / "workflows").mkdir(parents=True)
            (root / "patch" / ".github" / "workflows" / "deploy.yml").write_text("run: deploy\n")
            (root / "patch" / "tests" / "test_new.py").write_text(NEW_TEST)
            calc = "".join(difflib.unified_diff(
                BASE.splitlines(True), CALC.splitlines(True), "a/calc.py", "b/calc.py", n=0))
            test = "".join(difflib.unified_diff(
                [], NEW_TEST.splitlines(True), "/dev/null", "b/tests/test_new.py", n=0))
            if renames:
                move = ("diff --git a/ci/deploy.yml b/.github/workflows/deploy.yml\n"
                        "similarity index 100%\nrename from ci/deploy.yml\n"
                        "rename to .github/workflows/deploy.yml\n")
            else:
                move = ("--- a/ci/deploy.yml\n+++ /dev/null\n@@ -1 +0,0 @@\n-run: deploy\n"
                        "--- /dev/null\n+++ b/.github/workflows/deploy.yml\n@@ -0,0 +1 @@\n+run: deploy\n")
            (root / "change.diff").write_text(move + calc + test)
            lines = list(range(1, CALC.count("\n") + 1))
            (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": lines}}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = main([
                    "--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                    "--claim", "tests/test_new.py::test_new",
                    "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"),
                    "--full-suite-path", "tests",
                ])
        return code, out.getvalue()

    def test_the_rename_is_a_usage_error(self):
        code, _ = self._run(renames=True)
        self.assertEqual(code, EXIT_USAGE)

    def test_the_same_move_without_renames_reaches_the_path_policy(self):
        code, out = self._run(renames=False)
        self.assertEqual(code, EXIT_INCONCLUSIVE)
        self.assertIn(".github/workflows/deploy.yml", json.loads(out)["reason"])


if __name__ == "__main__":
    unittest.main()
