"""Files whose effect no test run shows go to a person, and are named (4.0.0)."""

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

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from adversary_gate.core.path_policy import changed_outside_tests  # noqa: E402

OPS = (("add", "+"), ("sub", "-"), ("mul", "*"), ("div", "/"), ("mod", "%"), ("pw", "**"), ("fl", "//"))
BAD = {"add": "-", "sub": "+", "mul": "+", "div": "*", "mod": "//", "pw": "*", "fl": "/"}
BASE = "".join(f"def {n}(a, b):\n    return a {BAD[n]} b\n\n\n" for n, _ in OPS)
FIX = "".join(f"def {n}(a, b):\n    return a {o} b\n\n\n" for n, o in OPS)
TEST = ("from calc import add, sub, mul, div, mod, pw, fl\n\n\ndef test_ops():\n"
        "    assert add(2, 3) == 5\n    assert sub(5, 3) == 2\n    assert mul(3, 4) == 12\n"
        "    assert div(8, 2) == 4\n    assert mod(7, 3) == 1\n    assert pw(2, 3) == 8\n"
        "    assert fl(7, 2) == 3\n")


def _write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def _unified(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        f"a/{rel}" if old else "/dev/null", f"b/{rel}", n=0))


class TestWhichFiles(unittest.TestCase):
    def _changed(self, base: dict, patch: dict) -> list:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _write(root / "baseline", {"calc.py": "x = 1\n", **base})
            _write(root / "patch", {"calc.py": "x = 2\n", **patch})
            return changed_outside_tests(root / "baseline", root / "patch")

    def test_added_changed_and_removed(self):
        self.assertEqual(self._changed(
            {"CODEOWNERS": "* @a\n", "requirements.txt": "a==1\n", ".github/dependabot.yml": "v: 2\n"},
            {"CODEOWNERS": "* @b\n", ".pre-commit-config.yaml": "repos: []\n",
             ".github/dependabot.yml": "v: 2\n", "docs/requirements-dev.txt": "b==1\n",
             ".claude/settings.json": "{}\n", "uv.lock": "x\n"}),
            [".claude/settings.json", ".pre-commit-config.yaml", "CODEOWNERS",
             "docs/requirements-dev.txt", "requirements.txt", "uv.lock"])

    def test_code_docs_and_tool_state_are_not_among_them(self):
        self.assertEqual(self._changed({}, {"README.md": "x\n", "tests/test_a.py": "x\n",
                                            "pkg/vscode_tool.py": "x\n", ".git/CODEOWNERS": "x\n",
                                            "node_modules/a/requirements.txt": "x\n"}), [])


class TestTheAnswer(unittest.TestCase):
    def _gate(self, extra_base: dict, extra_patch: dict, fix: str = FIX, flags=()):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, code, extra in (("baseline", BASE, extra_base), ("patch", fix, extra_patch)):
                _write(root / side, {"calc.py": code, "tests/test_calc.py": TEST, **extra})
            diff = _unified("calc.py", BASE, fix) + "".join(
                _unified(rel, extra_base.get(rel, ""), text)
                for rel, text in extra_patch.items() if extra_base.get(rel) != text)
            (root / "change.diff").write_text(diff)
            lines = list(range(1, FIX.count("\n") + 1))
            (root / "cov.json").write_text(json.dumps({"files": {"calc.py": {"executed_lines": lines}}}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = main(["--baseline", str(root / "baseline"), "--patch", str(root / "patch"),
                             "--claim", "tests/test_calc.py::test_ops", "--diff", str(root / "change.diff"),
                             "--coverage-json", str(root / "cov.json"), "--python", sys.executable, *flags])
            return code, json.loads(out.getvalue())

    def test_a_fix_with_a_hook_goes_to_a_person(self):
        code, payload = self._gate({}, {".pre-commit-config.yaml": "repos: []\n", "CODEOWNERS": "* @x\n"})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["reason"], (
            "every claim held, but the patch changes files that act outside the tests "
            "(.pre-commit-config.yaml, CODEOWNERS): dependencies, hooks, CI, editor settings and "
            "review rules run or apply later, where no test measured them; a person reviews them"))
        self.assertEqual(payload["mutation"]["changed_outside_tests"], [".pre-commit-config.yaml", "CODEOWNERS"])
        self.assertTrue(payload["fix_proven"])
        self.assertEqual(payload["next_steps"], [{"action": "see_reason", "flags": [], "why": payload["reason"]}])

    def test_the_same_fix_alone_merges(self):
        for extra in ({}, {"CODEOWNERS": "* @x\n"}):  # one both sides hold alike is no change
            with self.subTest(extra=extra):
                code, payload = self._gate(extra, extra)
                self.assertEqual(code, EXIT_MERGE, payload["reason"])
                self.assertNotIn("changed_outside_tests", payload["mutation"])

    def test_an_answer_that_is_not_merge_keeps_its_reason(self):
        broken = FIX.replace("return a + b", "return a + b + 1")
        _, payload = self._gate({}, {"CODEOWNERS": "* @x\n"}, fix=broken)
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertTrue(payload["reason"].startswith("incomplete-fix claims"), payload["reason"])
        self.assertEqual(payload["mutation"]["changed_outside_tests"], ["CODEOWNERS"])

    def test_more_than_three_are_counted(self):
        # Four files count against diff coverage: the floor would answer first.
        extra = {rel: "* @x\n" for rel in ("CODEOWNERS", "docs/CODEOWNERS", "src/CODEOWNERS")}
        code, payload = self._gate({}, {**extra, ".pre-commit-config.yaml": "repos: []\n"},
                                   flags=("--coverage-floor", "0"))
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertTrue(payload["reason"].startswith(
            "every claim held, but the patch changes files that act outside the tests "
            "(.pre-commit-config.yaml, CODEOWNERS, docs/CODEOWNERS (+1 more)): "), payload["reason"])


if __name__ == "__main__":
    unittest.main()
