"""AG-024, AG-025 and AG-031: how tests execute, on what, and which tests.

* AG-024 -- the limits were fixed in code (30 s wall, 10 s CPU, 512 MiB address
  space) and a run the memory limit killed exited 1, which the exit map reads
  as a failing test: evidence against the patch that nobody observed.
* AG-025 -- pytest ran on the interpreter running the gate, and the Action
  replaced the caller's Python on PATH to get one. The project's dependencies
  were never on the interpreter that ran its tests.
* AG-031 -- a run verified exactly one hand-named claim, so a workflow named
  one fixed test for every pull request, whatever the patch touched.
"""

from __future__ import annotations

import json
import re
import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import adversary_gate.sandbox.runner as runner  # noqa: E402
from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE, EXIT_MERGE, EXIT_USAGE, main  # noqa: E402
from adversary_gate.sandbox.runner import (  # noqa: E402
    HARNESS_DIED,
    _argv,
    _detect_resource_death,
    _limit_resources,
    run_test,
)
from adversary_gate.verifiers.discovery import NoTestContexts, discover_claims  # noqa: E402
from adversary_gate.verifiers.strength import measure_mutation_score  # noqa: E402

try:
    import coverage  # noqa: F401

    HAVE_COVERAGE = True
except ImportError:  # the Suite jobs install the package alone
    HAVE_COVERAGE = False

CALC = "def sub(a, b):\n    return a - b\n\n\ndef add(a, b):\n    return a + b\n"
CALC_PATCHED = "def sub(a, b):\n    return (a - b)\n\n\ndef add(a, b):\n    return a + b\n"
TESTS = (
    "from calc import add, sub\n\n\n"
    "def test_sub():\n    assert sub(5, 3) == 2\n\n\n"
    "def test_add():\n    assert add(2, 2) == 4\n\n\n"
    "class TestMore:\n    def test_sub_negative(self):\n        assert sub(-1, -1) == 0\n"
)
#: ``sub``'s body, line 2, is the one line the patch changes.
DIFF = (
    "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n"
    " def sub(a, b):\n-    return a - b\n+    return (a - b)\n"
)


def _tree(files: dict) -> Path:
    root = Path(tempfile.mkdtemp(prefix="ag-exec-"))
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _fixture(*, patch_tests: str = TESTS) -> Path:
    """baseline/ and patch/ with the change above, plus its diff."""
    root = _tree({
        "baseline/calc.py": CALC,
        "baseline/test_calc.py": TESTS,
        "patch/calc.py": CALC_PATCHED,
        "patch/test_calc.py": patch_tests,
        "change.diff": DIFF,
    })
    return root


def _contexts_report(contexts: dict) -> dict:
    """The shape ``coverage json --show-contexts`` writes for calc.py."""
    return {
        "files": {
            "calc.py": {
                "executed_lines": [1, 2, 5, 6],
                "contexts": contexts,
            }
        }
    }


def _wrapper_python(directory: Path, marker: Path) -> Path:
    """An interpreter that leaves a mark, then is this one.

    Proves which interpreter a run used without needing a second Python
    installed: the marker only exists if *this* path was executed.
    """
    path = directory / "project-python"
    path.write_text(f'#!/bin/sh\necho run >> "{marker}"\nexec "{sys.executable}" "$@"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _run_cli(root: Path, *extra: str):
    """main() with stdout captured as the JSON payload."""
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main([
            "--baseline", str(root / "baseline"),
            "--patch", str(root / "patch"),
            "--max-rounds", "1",
            "--rounds-used", "1",
            "--full-suite-path", "",
            # One-operator fixtures: the strength *interval* (AG-023) has its own
            # tests; these are about something else, so the floor reads the ratio.
            "--strength-confidence", "0",
            *extra,
        ])
    text = out.getvalue()
    return code, (json.loads(text) if text.strip() else None)


# ---------------------------------------------------------------- AG-024


class TestLimits(unittest.TestCase):
    def setUp(self):
        self.root = _tree({"test_ok.py": "def test_ok():\n    assert True\n"})

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_none_applies_no_cpu_or_memory_limit(self):
        calls = []
        fake = types.SimpleNamespace(
            RLIMIT_CPU="cpu", RLIMIT_AS="as", RLIMIT_CORE="core", RLIMIT_FSIZE="fsize",
            RLIMIT_NOFILE="nofile", RLIMIT_NPROC="nproc",
            setrlimit=lambda which, value: calls.append(which),
        )
        with mock.patch.object(runner, "resource", fake):
            _limit_resources(None, None, 1024, 64, 64)()
        self.assertNotIn("cpu", calls)
        self.assertNotIn("as", calls)
        # The rest of the envelope does not loosen with them.
        self.assertIn("core", calls)
        self.assertIn("fsize", calls)

    def test_a_run_with_no_limits_still_runs(self):
        result = run_test(
            self.root, "test_ok.py", "test_ok",
            timeout_seconds=None, cpu_seconds=None, mem_bytes=None,
        )
        self.assertEqual(result.exit_code, 0)

    def test_zero_is_still_a_typo(self):
        with self.assertRaises(ValueError):
            run_test(self.root, "test_ok.py", "test_ok", mem_bytes=0)


class TestResourceDeath(unittest.TestCase):
    def test_markers_turn_a_failure_into_a_harness_death(self):
        for marker in runner.RESOURCE_DEATH_MARKERS:
            with self.subTest(marker=marker):
                self.assertEqual(_detect_resource_death(1, "", f"...{marker}..."), HARNESS_DIED)

    def test_a_plain_failure_is_left_alone(self):
        self.assertEqual(_detect_resource_death(1, "assert 1 == 2", ""), 1)

    def test_only_exit_one_is_rewritten(self):
        self.assertEqual(_detect_resource_death(0, "MemoryError", ""), 0)
        self.assertEqual(_detect_resource_death(2, "MemoryError", ""), 2)

    def test_a_test_the_memory_limit_killed_is_not_evidence_against_the_patch(self):
        """Executed: 4 GiB under a 512 MiB address space raises MemoryError,
        pytest reports a failed test and exits 1 -- which used to be read as
        "the patch broke this test"."""
        root = _tree({"test_big.py": "def test_big():\n    blob = bytearray(4 * 1024 ** 3)\n"})
        try:
            result = run_test(root, "test_big.py", "test_big", mem_bytes=512 * 1024 ** 2)
        finally:
            shutil.rmtree(root, ignore_errors=True)
        self.assertEqual(result.exit_code, HARNESS_DIED, result.output_tail)


class TestEnvironment(unittest.TestCase):
    def setUp(self):
        self.root = _tree({"test_ok.py": "def test_ok():\n    assert True\n"})

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_home_is_private_and_removed_after_the_run(self):
        result = run_test(self.root, "", "", command='printf %s "$HOME"')
        home = result.output_tail
        self.assertIn("adversary-home-", home)
        self.assertNotEqual(home, os.path.expanduser("~"))
        self.assertFalse(Path(home).exists(), "the private HOME outlived its run")

    def test_a_home_the_caller_names_is_kept(self):
        result = run_test(self.root, "", "", command='printf %s "$HOME"', env={"HOME": "/elsewhere"})
        self.assertEqual(result.output_tail, "/elsewhere")


# ---------------------------------------------------------------- AG-025


class TestInterpreter(unittest.TestCase):
    def setUp(self):
        self.root = _tree({
            "test_ok.py": "def test_ok():\n    assert True\n",
            "test_bad.py": "def test_bad():\n    assert False\n",
        })
        self.marker = self.root / "used"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_argv_uses_the_named_interpreter(self):
        argv = _argv(self.root, "test_ok.py", "test_ok", None, python="/opt/project/bin/python")
        self.assertEqual(argv[:3], ["/opt/project/bin/python", "-m", "pytest"])

    def test_the_default_is_still_the_gate_interpreter(self):
        self.assertEqual(_argv(self.root, "t.py", "", None)[0], sys.executable)

    def test_pytest_runs_on_the_named_interpreter(self):
        python = _wrapper_python(self.root, self.marker)
        result = run_test(self.root, "test_ok.py", "test_ok", python=str(python))
        self.assertEqual(result.exit_code, 0, result.output_tail)
        self.assertTrue(self.marker.exists(), "the named interpreter never ran")

    def test_targets_run_together_and_any_failure_fails(self):
        argv = _argv(self.root, "ignored.py", "x", None, targets=["test_ok.py", "test_bad.py"])
        self.assertIn("test_ok.py", argv)
        self.assertIn("test_bad.py", argv)
        self.assertNotIn("ignored.py::x", argv)
        result = run_test(self.root, "", "", targets=["test_ok.py", "test_bad.py"])
        self.assertEqual(result.exit_code, 1)

    def test_bwrap_binds_the_named_interpreter_and_its_installation(self):
        venv = Path(tempfile.mkdtemp(prefix="ag-venv-"))
        try:
            (venv / "bin").mkdir()
            (venv / "bin" / "python").symlink_to(sys.executable)
            with mock.patch.object(runner, "bwrap_available", return_value=True):
                argv = runner.bwrap_prefix(self.root, python=str(venv / "bin" / "python"))
            bound = {argv[i + 1] for i, part in enumerate(argv) if part == "--ro-bind"}
            self.assertIn(str(venv.resolve()), bound)
            installation = Path(os.path.realpath(sys.executable)).parent.parent.resolve()
            if installation != Path("/usr"):
                self.assertIn(str(installation), bound)
        finally:
            shutil.rmtree(venv, ignore_errors=True)

    def test_mutants_run_on_the_named_interpreter_with_the_same_environment(self):
        """Before ``run_kwargs`` a mutant ran on the gate's interpreter, without
        the caller's environment and outside the sandbox they asked for."""
        root = _fixture()
        try:
            python = _wrapper_python(root, self.marker)
            strength, detail = measure_mutation_score(
                root / "baseline", root / "patch", "test_calc.py",
                max_mutants=2,
                run_kwargs={"python": str(python), "env": {"AG_PROBE": "1"}},
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)
        self.assertTrue(strength.is_measured, detail)
        self.assertTrue(self.marker.exists(), "no mutant ran on the named interpreter")


# ---------------------------------------------------------------- AG-031


class TestDiscovery(unittest.TestCase):
    def setUp(self):
        self.root = _fixture()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _discover(self, contexts, **kwargs):
        return discover_claims(
            DIFF, _contexts_report(contexts), self.root / "baseline", self.root / "patch", **kwargs
        )

    def test_the_tests_that_ran_the_changed_line_are_the_claims(self):
        claims, detail = self._discover({
            "1": ["test_calc.test_sub", "test_calc.test_add", "test_calc.TestMore.test_sub_negative"],
            "2": ["test_calc.test_sub", "test_calc.TestMore.test_sub_negative"],
            "6": ["test_calc.test_add"],
        })
        self.assertEqual(
            claims,
            [("test_calc.py", "TestMore::test_sub_negative"), ("test_calc.py", "test_sub")],
        )
        self.assertEqual(detail["tests_found"], 2)
        self.assertEqual(detail["changed_source_files"], ["calc.py"])

    def test_pytest_cov_contexts_are_node_ids_already(self):
        claims, _ = self._discover({"2": ["test_calc.py::test_sub|run", "test_calc.py::test_p[1-2]|run"]})
        self.assertEqual(claims, [("test_calc.py", "test_p"), ("test_calc.py", "test_sub")])

    def test_a_test_file_the_patch_rewrote_is_kept_and_named(self):
        """The baseline oracle judges it; discovery no longer has to drop it."""
        rewritten = TESTS.replace("== 2", "== 8")
        shutil.rmtree(self.root)
        self.root = _fixture(patch_tests=rewritten)
        claims, detail = self._discover({"2": ["test_calc.test_sub"]})
        self.assertEqual(claims, [("test_calc.py", "test_sub")])
        self.assertEqual(detail["rewritten_test_files_judged_by_baseline"], ["test_calc.py"])

    def test_a_test_file_the_patch_added_is_kept(self):
        (self.root / "patch" / "test_new.py").write_text("from calc import sub\n\n\ndef test_new():\n    assert sub(1, 1) == 0\n")
        claims, detail = self._discover({"2": ["test_new.test_new"]})
        self.assertEqual(claims, [("test_new.py", "test_new")])
        self.assertEqual(detail["rewritten_test_files_judged_by_baseline"], [])

    def test_a_mixin_test_becomes_the_classes_that_run_it(self):
        """AG-037: coverage names a test by the class that *defines* it.

        more-itertools defines ``test_truthiness`` on ``PeekableMixinTests``,
        a plain class, and runs it through ``SeekableTest(PeekableMixinTests,
        TestCase)`` and ``PeekableTests(...)``. The context said
        ``PeekableMixinTests.test_truthiness``, pytest collects no such node,
        and both sides came back "usage error" -> INCONCLUSIVE.
        """
        (self.root / "patch" / "test_mix.py").write_text(
            "import unittest\n\nfrom calc import sub\n\n\n"
            "class SubMixin:\n    def test_sub_mixed(self):\n        assert sub(3, 1) == 2\n\n\n"
            "class TestPlain(SubMixin, unittest.TestCase):\n    pass\n\n\n"
            "class OtherSubTests(SubMixin, unittest.TestCase):\n    pass\n\n\n"
            "class TestOverrides(SubMixin, unittest.TestCase):\n"
            "    def test_sub_mixed(self):\n        assert True\n"
        )
        claims, detail = self._discover({"2": ["test_mix.SubMixin.test_sub_mixed"]})
        self.assertEqual(claims, [
            ("test_mix.py", "OtherSubTests::test_sub_mixed"),
            ("test_mix.py", "TestPlain::test_sub_mixed"),
        ])
        self.assertEqual(detail["unresolved_contexts"], {})

    def test_no_contexts_is_a_usage_error_not_an_empty_answer(self):
        report = {"files": {"calc.py": {"executed_lines": [1, 2]}}}
        with self.assertRaises(NoTestContexts):
            discover_claims(DIFF, report, self.root / "baseline", self.root / "patch")

    def test_contexts_that_name_no_test_are_no_contexts(self):
        """--show-contexts without dynamic contexts: every line is the empty context."""
        with self.assertRaises(NoTestContexts):
            self._discover({"1": [""], "2": [""]})

    def test_the_cap_is_applied_and_reported(self):
        claims, detail = self._discover(
            {"2": ["test_calc.test_sub", "test_calc.test_add", "test_calc.TestMore.test_sub_negative"]},
            max_claims=2,
        )
        self.assertEqual(len(claims), 2)
        self.assertEqual(detail["truncated"], 1)
        with self.assertRaises(ValueError):
            self._discover({"2": ["test_calc.test_sub"]}, max_claims=0)

    def test_an_ambiguous_module_is_reported_not_guessed(self):
        for side in ("a", "b"):
            (self.root / "patch" / side).mkdir()
            (self.root / "patch" / side / "test_dup.py").write_text("def test_x():\n    pass\n")
        claims, detail = self._discover({"2": ["test_dup.test_x"]})
        self.assertEqual(claims, [])
        self.assertIn("ambiguous", detail["unresolved_contexts"]["test_dup.test_x"])


class TestSeveralClaims(unittest.TestCase):
    def setUp(self):
        self.root = _fixture()
        self.coverage = self.root / "cov.json"
        self.coverage.write_text(json.dumps(_contexts_report({"2": ["test_calc.test_sub"]})))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _measured(self):
        return ["--diff", str(self.root / "change.diff"), "--coverage-json", str(self.coverage)]

    def test_repeated_test_ids_are_all_verified(self):
        code, payload = _run_cli(
            self.root, "--test-path", "test_calc.py", "--test-id", "test_sub",
            "--test-id", "test_add", *self._measured(),
        )
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["claims_total"], 2)
        self.assertEqual({c["test_id"] for c in payload["claims"]}, {"test_sub", "test_add"})

    def test_one_refuted_claim_blocks_and_explains_the_decision(self):
        (self.root / "patch" / "calc.py").write_text(CALC_PATCHED.replace("a + b", "a - b"))
        code, payload = _run_cli(
            self.root, "--claim", "test_calc.py::test_sub", "--claim", "test_calc.py::test_add",
            *self._measured(),
        )
        self.assertEqual(code, EXIT_BLOCK, payload)
        self.assertEqual(payload["outcome"], "refuted")
        outcomes = {c["test_id"]: c["outcome"] for c in payload["claims"]}
        self.assertEqual(outcomes, {"test_sub": "verified", "test_add": "refuted"})

    def test_every_claim_of_a_run_shares_one_scan_of_the_trees(self):
        """F-004: the run hands each claim the same scans, so a tree's test files are read once."""
        from adversary_gate.core.gate import Gate

        seen, real = [], Gate.verify_claim

        def spy(gate, *args, **kwargs):
            seen.append(kwargs.get("scans"))
            return real(gate, *args, **kwargs)

        with mock.patch.object(Gate, "verify_claim", spy):
            code, payload = _run_cli(
                self.root, "--claim", "test_calc.py::test_sub", "--claim", "test_calc.py::test_add",
                *self._measured(),
            )
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(len(seen), 2)
        self.assertIsInstance(seen[0], dict)
        self.assertIs(seen[0], seen[1])

    def test_claim_json_takes_any_number_of_claims(self):
        claims = {"claims": [
            {"test_path": "test_calc.py", "test_id": "test_sub"},
            {"test_path": "test_calc.py", "test_id": "TestMore::test_sub_negative"},
        ]}
        code, payload = _run_cli(self.root, "--claim-json", json.dumps(claims), *self._measured())
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["claims_total"], 2)

    def test_the_same_test_named_twice_is_run_once(self):
        code, payload = _run_cli(
            self.root, "--claim", "test_calc.py::test_sub", "--test-path", "test_calc.py",
            "--test-id", "test_sub", *self._measured(),
        )
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["claims_total"], 1)

    def test_discovered_claims_are_verified(self):
        code, payload = _run_cli(self.root, "--discover-claims", *self._measured())
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["discovery"]["claims_added"], ["test_calc.py::test_sub"])
        self.assertEqual(payload["claims_total"], 1)

    def test_claims_cut_by_the_cap_with_no_suite_are_not_a_merge(self):
        """Decision 2 (3.0.9): a test that ran the changed line, cut by --max-claims,
        was judged by nothing when the full suite was off; the rest could MERGE."""
        self.coverage.write_text(json.dumps(_contexts_report(
            {"2": ["test_calc.test_sub", "test_calc.TestMore.test_sub_negative"]})))
        code, payload = _run_cli(self.root, "--discover-claims", "--max-claims", "1", *self._measured())
        self.assertEqual(payload["discovery"]["truncated"], 1, payload["discovery"])
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertIn("--max-claims", payload["reason"])
        self.assertIn("--max-claims", json.dumps(payload["next_steps"]))

    def test_a_deleted_baseline_test_that_fails_on_the_patch_blocks(self):
        """3.0.15: with the full suite off, the patch broke ``sub`` below zero and deleted
        the one test outside the claims that said so; the claim on ``sub``
        held and the patch merged."""
        with self.subTest("no baseline test rewritten: nothing extra runs"):
            code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
            self.assertEqual(code, EXIT_MERGE, payload)
            self.assertNotIn("rewritten_tests_run", payload["execution"])
        (self.root / "baseline" / "test_extra.py").write_text(
            "from calc import sub\n\n\ndef test_sub_below_zero():\n    assert sub(1, 3) == -2\n")
        # A test file the patch left alone, failing on both sides: only the
        # rewritten files run on the baseline, so it does not make this unclear.
        for side in ("baseline", "patch"):
            (self.root / side / "test_broken_elsewhere.py").write_text(
                "def test_broken():\n    assert False\n")
        (self.root / "patch" / "calc.py").write_text(CALC_PATCHED.replace("(a - b)", "abs(a - b)"))
        (self.root / "change.diff").write_text(DIFF.replace("(a - b)", "abs(a - b)"))
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_BLOCK, payload)
        self.assertIn("test_extra.py", payload["reason"])
        self.assertIn("a test outside the claims regressed", payload["reason"])
        self.assertIn({"action": "see_reason", "flags": ["--full-suite-path"], "why": payload["reason"]},
                      payload["next_steps"])
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["files"], ["test_extra.py"])

    def test_a_sibling_deleted_from_the_claims_own_file_blocks(self):
        """The likeliest shape: the deleted test sat next to the claim, in the
        claim's own file, which the claim's run never looks past."""
        (self.root / "baseline" / "test_calc.py").write_text(
            TESTS + "\n\ndef test_sub_below_zero():\n    assert sub(1, 3) == -2\n")
        (self.root / "patch" / "calc.py").write_text(CALC_PATCHED.replace("(a - b)", "abs(a - b)"))
        (self.root / "change.diff").write_text(DIFF.replace("(a - b)", "abs(a - b)"))
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_BLOCK, payload)
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["files"], ["test_calc.py"])
        with self.subTest("the claim fails on the baseline, as a fix's claim does"):
            # It sits in the rewritten file, so the baseline run must leave it
            # out, or its failure there hides the sibling that passes.
            (self.root / "baseline" / "calc.py").write_text(
                CALC.replace("return a - b", "return 0 if a == 5 else a - b"))
            code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
            self.assertEqual(payload["claims"][0]["outcome"], "verified", payload)
            self.assertEqual(code, EXIT_BLOCK, payload)
            self.assertEqual(payload["execution"]["rewritten_tests_run"]["baseline"], 0)

    def test_a_test_file_outside_the_name_pattern_is_run_too(self):
        """``python_files = check_*.py``: the file is a test file to the
        repository, and named on the command line pytest collects it."""
        (self.root / "baseline" / "pytest.ini").write_text("[pytest]\npython_files = check_*.py test_*.py\n")
        (self.root / "patch" / "pytest.ini").write_text("[pytest]\npython_files = check_*.py test_*.py\n")
        (self.root / "baseline" / "tests").mkdir()
        (self.root / "baseline" / "tests" / "check_sub.py").write_text(
            "from calc import sub\n\n\ndef test_sub_below_zero():\n    assert sub(1, 3) == -2\n")
        (self.root / "patch" / "calc.py").write_text(CALC_PATCHED.replace("(a - b)", "abs(a - b)"))
        (self.root / "change.diff").write_text(DIFF.replace("(a - b)", "abs(a - b)"))
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_BLOCK, payload)
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["files"], ["tests/check_sub.py"])

    def test_a_deleted_test_that_failed_on_the_baseline_too_is_not_a_merge(self):
        """Failing on both sides shows nothing either way: not a regression,
        and not evidence that the patch kept what the test checked."""
        (self.root / "baseline" / "test_extra.py").write_text(
            "from calc import sub\n\n\ndef test_sub_wrong():\n    assert sub(1, 3) == 99\n")
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["baseline"], 1)
        # Said once: the reason is this step, not also a see_reason after it.
        self.assertEqual(payload["next_steps"],
                         [{"action": "raise_limit", "flags": ["--full-suite-path"], "why": payload["reason"]}])

    def test_a_reason_already_a_step_is_not_repeated(self):
        """3.0.17: the answer's reason became the last step when nothing else was named;
        a reason that already has its own step (here, a test failing on both sides) is not said twice."""
        (self.root / "baseline" / "test_twice.py").write_text(
            "from calc import sub\n\n\ndef test_sub_wrong():\n    assert sub(1, 3) == 99\n")
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertEqual(payload["next_steps"],
                         [{"action": "raise_limit", "flags": ["--full-suite-path"], "why": payload["reason"]}])

    def test_a_kept_test_that_skips_itself_on_the_patch_is_not_a_merge(self):
        """A skip passes nothing (3.0.14): the baseline's test skips once the patch
        drops the flag it looks for, and the patch broke what it checked."""
        skipping = (
            "import pytest\n\nimport calc\n\n\n"
            "@pytest.mark.skipif(not hasattr(calc, 'CHECKED'), reason='old')\n"
            "def test_sub_below_zero():\n    assert calc.sub(1, 3) == -2\n")
        kept = "\n\ndef test_add_zero():\n    assert calc.add(0, 0) == 0\n"
        (self.root / "baseline" / "calc.py").write_text(CALC + "\nCHECKED = True\n")
        (self.root / "patch" / "calc.py").write_text(CALC_PATCHED.replace("(a - b)", "abs(a - b)"))
        (self.root / "change.diff").write_text(DIFF.replace("(a - b)", "abs(a - b)"))
        # The flag's removal has a claim of its own: put back, it fails (4.1.0).
        # Without one, nothing showed the removal mattered, before any skip.
        (self.root / "patch" / "test_flag.py").write_text(
            "import calc\n\n\ndef test_no_flag():\n    assert not hasattr(calc, 'CHECKED')\n")
        for label, text, exit_on_patch in (("every test skips", skipping, 5),
                                           ("one test of two skips", skipping + kept, 0)):
            with self.subTest(label):
                (self.root / "baseline" / "test_extra.py").write_text(text)
                code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub",
                                         "--claim", "test_flag.py::test_no_flag", *self._measured())
                self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
                run = payload["execution"]["rewritten_tests_run"]
                self.assertEqual((run["patch"], run["skipped_on_patch"]), (exit_on_patch, 1), run)
                self.assertEqual((run["baseline"], run["skipped_on_baseline"]), (0, 0), run)
                self.assertIn("1 skipped", payload["reason"])

    def test_a_test_skipped_on_both_sides_is_not_held_against_the_patch(self):
        # The rewritten file sends it to a person (4.0.0); the skips do not.
        (self.root / "baseline" / "test_extra.py").write_text(
            "import pytest\n\nfrom calc import add\n\n\n"
            "@pytest.mark.skip(reason='slow')\ndef test_slow():\n    assert add(1, 1) == 2\n\n\n"
            "def test_add_zero():\n    assert add(0, 0) == 0\n")
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertIn("rewrote or deleted tests the baseline shipped (test_extra.py)", payload["reason"])
        run = payload["execution"]["rewritten_tests_run"]
        self.assertEqual((run["skipped_on_patch"], run["skipped_on_baseline"]), (1, 1), run)
        with self.subTest("a rewritten file with no tests on either side"):
            (self.root / "baseline" / "test_extra.py").write_text("ONE = 1\n")
            (self.root / "patch" / "test_extra.py").write_text("ONE = 1\nTWO = 2\n")
            code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
            self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
            self.assertIn("rewrote or deleted tests the baseline shipped (test_extra.py)", payload["reason"])
            run = payload["execution"]["rewritten_tests_run"]
            self.assertEqual((run["patch"], run["baseline"]), (5, 5), run)

    def test_a_kept_test_that_cannot_import_the_patch_is_not_a_block(self):
        """Exit 2, not 1: the baseline's test could not even be collected on the
        patch's code. Nothing ran, so nothing regressed either way."""
        (self.root / "baseline" / "test_extra.py").write_text(
            "from calc import gone\n\n\ndef test_gone():\n    assert gone() == 1\n")
        (self.root / "baseline" / "calc.py").write_text(CALC + "\n\ndef gone():\n    return 1\n")
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["patch"], 2)
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["baseline"], 0)

    def test_tests_added_to_baseline_files_still_merge(self):
        """The same check does not turn a patch that only adds tests into a refusal."""
        (self.root / "baseline" / "test_extra.py").write_text(
            "from calc import add\n\n\ndef test_add_five():\n    assert add(2, 3) == 5\n")
        (self.root / "patch" / "test_extra.py").write_text(
            "from calc import add\n\n\ndef test_add_five():\n    assert add(2, 3) == 5\n\n\n"
            "def test_add_zero():\n    assert add(0, 0) == 0\n")
        (self.root / "patch" / "test_calc.py").write_text(
            TESTS + "\n\ndef test_sub_zero():\n    assert sub(0, 0) == 0\n")
        # A rewritten file that is not Python is no pytest target.
        (self.root / "baseline" / "expected.txt").write_text("2\n")
        (self.root / "patch" / "expected.txt").write_text("2\n\n")
        code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured())
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["execution"]["rewritten_tests_run"]["patch"], 0)
        self.assertNotIn("expected.txt", payload["execution"]["rewritten_tests_run"]["files"])
        self.assertTrue(all(step.get("why") for step in payload["next_steps"]), payload["next_steps"])
        with self.subTest("the full suite on judges them itself"):
            code, payload = _run_cli(self.root, "--claim", "test_calc.py::test_sub", *self._measured(),
                                     "--full-suite-path", ".")
            self.assertEqual(code, EXIT_MERGE, payload)
            self.assertTrue(payload["full_suite_ran"], payload)
            self.assertNotIn("rewritten_tests_run", payload["execution"])

    def test_discovering_nothing_is_inconclusive_not_merge(self):
        self.coverage.write_text(json.dumps(_contexts_report({"6": ["test_calc.test_add"]})))
        code, payload = _run_cli(self.root, "--discover-claims", *self._measured())
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertEqual(payload["claims_total"], 0)
        self.assertIsNone(payload["outcome"])
        self.assertIn("no claim to verify", payload["reason"])

    def test_usage_errors(self):
        cases = {
            "no claim at all": [],
            "malformed --claim": ["--claim", "test_calc.py"],
            "--test-id alone": ["--test-id", "test_sub"],
            "discovery without the artefacts": ["--discover-claims"],
            "discovery with a command suite": ["--discover-claims", "--test-command", "true", *self._measured()],
            "a report without contexts": ["--discover-claims", "--diff", str(self.root / "change.diff"),
                                          "--coverage-json", str(self._plain_report())],
            "--max-claims 0": ["--discover-claims", "--max-claims", "0", *self._measured()],
        }
        for label, extra in cases.items():
            with self.subTest(label):
                code, _ = _run_cli(self.root, *extra)
                self.assertEqual(code, EXIT_USAGE)

    def _plain_report(self) -> Path:
        path = self.root / "plain.json"
        path.write_text(json.dumps({"files": {"calc.py": {"executed_lines": [1, 2]}}}))
        return path

    @unittest.skipUnless(HAVE_COVERAGE, "coverage.py is not installed")
    def test_a_real_coverage_report_with_contexts(self):
        """The contract with coverage.py itself, not with a hand-written report."""
        import subprocess

        patch = self.root / "patch"
        rc = self.root / "coveragerc"
        rc.write_text("[run]\ndynamic_context = test_function\n")
        report = self.root / "real.json"
        env = dict(os.environ, COVERAGE_FILE=str(self.root / ".coverage"))
        subprocess.run(
            [sys.executable, "-m", "coverage", "run", "--rcfile", str(rc), "-m", "pytest", "-q",
             "-p", "no:cacheprovider"],
            cwd=patch, env=env, check=True, capture_output=True,
        )
        subprocess.run(
            [sys.executable, "-m", "coverage", "json", "--show-contexts", "-o", str(report)],
            cwd=patch, env=env, check=True, capture_output=True,
        )
        code, payload = _run_cli(
            self.root, "--discover-claims", "--diff", str(self.root / "change.diff"),
            "--coverage-json", str(report),
        )
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(
            sorted(payload["discovery"]["claims_added"]),
            ["test_calc.py::TestMore::test_sub_negative", "test_calc.py::test_sub"],
        )


class TestExecutionOptions(unittest.TestCase):
    """The CLI end of AG-024/025: what was asked for reaches the runs, and the
    artefact says what the numbers were measured under."""

    def setUp(self):
        self.root = _fixture()
        self.base = ["--test-path", "test_calc.py", "--test-id", "test_sub", "--coverage-floor", "0"]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_python_is_used_and_recorded(self):
        marker = self.root / "used"
        python = _wrapper_python(self.root, marker)
        # Under /tmp, which bwrap hides: tests/test_sandbox_required.py has that refusal.
        code, payload = _run_cli(self.root, *self.base, "--python", str(python), "--sandbox", "none")
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["execution"]["python"], str(python))
        self.assertTrue(marker.exists())

    def test_a_python_that_is_not_there_is_a_usage_error(self):
        code, _ = _run_cli(self.root, *self.base, "--python", str(self.root / "nope"))
        self.assertEqual(code, EXIT_USAGE)

    def test_limits_are_parsed_and_recorded(self):
        code, payload = _run_cli(
            self.root, *self.base, "--timeout", "none", "--cpu-seconds", "20", "--memory", "1G",
        )
        self.assertEqual(code, EXIT_MERGE, payload)
        execution = payload["execution"]
        self.assertIsNone(execution["timeout_seconds"])
        self.assertEqual(execution["cpu_seconds"], 20)
        self.assertEqual(execution["memory_bytes"], 1024 ** 3)

    def test_bad_limits_are_usage_errors(self):
        for flag, value in (("--timeout", "0"), ("--cpu-seconds", "-1"), ("--memory", "0"),
                            ("--memory", "lots"), ("--timeout", "soon")):
            with self.subTest(flag=flag, value=value):
                code, _ = _run_cli(self.root, *self.base, flag, value)
                self.assertEqual(code, EXIT_USAGE)

    def test_environment_reaches_the_test_and_only_names_are_recorded(self):
        for side in ("baseline", "patch"):
            (self.root / side / "test_env.py").write_text(
                "import os\n\n\ndef test_env():\n"
                "    assert os.environ['AG_TOKEN'] == 's3cret-value'\n"
                "    assert os.environ['AG_PASSED'] == 'from-host'\n"
            )
        log = self.root / "evidence.jsonl"
        with mock.patch.dict(os.environ, {"AG_PASSED": "from-host"}):
            code, payload = _run_cli(
                self.root, "--test-path", "test_env.py", "--test-id", "test_env",
                "--coverage-floor", "0", "--mutation-max", "0",
                "--env", "AG_TOKEN=s3cret-value", "--pass-env", "AG_PASSED",
                "--pass-env", "AG_NOT_SET", "--evidence-log", str(log),
            )
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["execution"]["env_set"], ["AG_TOKEN"])
        self.assertEqual(payload["execution"]["env_passed"], ["AG_PASSED"])
        self.assertEqual(payload["execution"]["env_passed_missing"], ["AG_NOT_SET"])
        self.assertNotIn("s3cret-value", json.dumps(payload))
        self.assertNotIn("s3cret-value", log.read_text())

    def test_malformed_environment_is_a_usage_error(self):
        for extra in (["--env", "NOVALUE"], ["--env", "1BAD=x"], ["--pass-env", "A-B"]):
            with self.subTest(extra=extra):
                code, _ = _run_cli(self.root, *self.base, *extra)
                self.assertEqual(code, EXIT_USAGE)


class TestAndroidHasNoAddressSpaceLimitByDefault(unittest.TestCase):
    """#4: on Android an address-space limit (RLIMIT_AS) aborts every test
    process, so with the default --memory and --full-suite-memory every run
    there ended unrunnable (-6) until the operator passed 'none' for both."""

    def setUp(self):
        self.root = _fixture()
        self.base = ["--test-path", "test_calc.py", "--test-id", "test_sub", "--coverage-floor", "0"]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(self, android: bool, *extra: str):
        with mock.patch("adversary_gate.cli._on_android", return_value=android):
            return _run_cli(self.root, *self.base, *extra)

    def test_on_android_both_limits_default_to_none(self):
        code, payload = self._run(True)
        self.assertEqual(code, EXIT_MERGE, payload)
        execution = payload["execution"]
        self.assertIsNone(execution["memory_bytes"])
        self.assertIsNone(execution["full_suite_memory_bytes"])
        self.assertTrue(execution["android"])

    def test_on_android_a_limit_that_is_asked_for_is_kept(self):
        code, payload = self._run(True, "--memory", "1G")
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertEqual(payload["execution"]["memory_bytes"], 1024 ** 3)
        self.assertIsNone(payload["execution"]["full_suite_memory_bytes"])

    def test_elsewhere_the_defaults_stand(self):
        code, payload = self._run(False)
        self.assertEqual(code, EXIT_MERGE, payload)
        execution = payload["execution"]
        self.assertEqual(execution["memory_bytes"], 512 * 1024 ** 2)
        self.assertEqual(execution["full_suite_memory_bytes"], 4 * 1024 ** 3)
        self.assertFalse(execution["android"])

    def test_android_is_recognised_by_either_sign(self):
        from adversary_gate.cli import _on_android
        with mock.patch.object(sys, "platform", "android"):
            self.assertTrue(_on_android())
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(sys, "getandroidapilevel", lambda: 34, create=True):
            self.assertTrue(_on_android())
        if not hasattr(sys, "getandroidapilevel"):
            with mock.patch.object(sys, "platform", "linux"):
                self.assertFalse(_on_android())


class TestActionContract(unittest.TestCase):
    """action.yml, read as data: the AG-025 fix and the icon are not regressions-in-waiting."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "action.yml").read_text()

    def test_setup_python_never_touches_the_callers_path(self):
        import re

        uses = re.findall(r"uses: actions/setup-python@\S+[^\n]*\n(?:\s+with:\n(?:\s{8}.+\n)+)?", self.text)
        self.assertTrue(uses, "action.yml no longer sets up the gate's Python")
        for block in uses:
            self.assertIn("update-environment: false", block)

    def test_branding_icon_is_one_github_accepts(self):
        import re

        icon = re.search(r"(?m)^\s+icon:\s*'([^']+)'", self.text).group(1)
        # 'shield-check' is not in the Feather subset Actions branding allows.
        self.assertEqual(icon, "shield")

    def test_test_path_is_optional_and_the_new_inputs_exist(self):
        import re

        block = re.search(r"(?ms)^  test-path:\n(.*?)(?=^  \S)", self.text).group(1)
        self.assertIn("required: false", block)
        for name in ("python", "claims", "discover-claims", "max-claims", "timeout",
                     "cpu-seconds", "memory", "pass-env", "env"):
            self.assertRegex(self.text, rf"(?m)^  {re.escape(name)}:\n")

    def test_exit_code_is_an_output_written_by_the_gate_step(self):
        """A workflow that lets INCONCLUSIVE pass must tell it from a usage error.

        A run that printed no verdict (exit 3/4) still reports
        ``decision=inconclusive``; only the exit code tells them apart.
        """
        self.assertRegex(self.text, r"(?m)^  exit-code:\n(?:.*\n)*?    value: \$\{\{ steps\.gate\.outputs\.exit-code \}\}")
        self.assertIn('echo "exit-code=${EXIT_CODE}" >> "$GITHUB_OUTPUT"', self.text)

    def test_coverage_json_is_told_to_survive_a_frame_with_no_source(self):
        """One phantom filename must not cost the whole report.

        A suite that execs compile()d code -- doctest runners, exec-based
        plugins, and this repo's own canary tests, which label the copy
        ``m.py`` -- leaves frames whose filename names no file on disk.
        ``coverage json`` then refuses to write the report at all, and the
        dogfood job died having measured the whole suite and recording
        nothing. ``ignore_errors`` turns that one frame into a warning.
        """
        self.assertIn("ignore_errors = True", self.text)
        # discover: run and report both read the Action's rcfile, ignore_errors included.
        self.assertIn('coverage run --rcfile "$ADVERSARY_COVERAGE_RC" -m pytest || true; '
                      'coverage json --rcfile "$ADVERSARY_COVERAGE_RC" --show-contexts', self.text)
        # Otherwise the run reads the project's config, and so must the report.
        self.assertIn("coverage run -m pytest || true; coverage json --ignore-errors -o", self.text)

    def test_the_report_reads_the_config_the_run_wrote_with(self):
        """3.0.3 gave the report the Action's rcfile while the run kept the project's.

        An explicit ``--rcfile`` replaces the project's config for that command,
        so a project setting ``[tool.coverage.run] data_file`` had ``coverage run``
        write one file and ``coverage json`` look for another: "No data to
        report", and an honest patch ended INCONCLUSIVE where 3.0.0 measured it.
        """
        for command in re.findall(r"AG_COVERAGE_CMD='([^']*)'", self.text):
            with self.subTest(command=command):
                run_rc = "coverage run --rcfile" in command
                report_rc = "coverage json --rcfile" in command
                self.assertEqual(run_rc, report_rc, command)


class TestPrepareEvidenceContract(unittest.TestCase):
    """scripts/prepare_evidence.sh, read as data: the same trap, one layer out.

    The default coverage command keeps the project's config on both sides and
    tells the report to ignore errors with a flag. 3.0.3 wrote a report-only
    rcfile instead, and an rcfile replaces the project's config: a project
    ``data_file`` left the report with nothing to read.
    """

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / "scripts" / "prepare_evidence.sh").read_text()

    def test_default_coverage_report_survives_a_frame_with_no_source(self):
        self.assertIn("COVERAGE_CMD='coverage run -m pytest || true; coverage json --ignore-errors -o", self.text)

    def test_the_default_report_keeps_the_projects_config(self):
        self.assertNotIn("coverage json --rcfile", self.text)


class TestAPatchOfTestsAloneThatBendsOneIsReviewed(unittest.TestCase):
    """A patch that changes no source line and rewrites a test the baseline
    shipped: the baseline's copy judges it and holds, and the patch's copy --
    the one that would land -- was never measured. Until 3.0.18 that read as
    MERGE; a person reviews it now. Adding tests still merges."""

    def _run(self, patch_tests: str):
        import difflib
        root = _tree({"baseline/calc.py": CALC, "baseline/test_calc.py": TESTS,
                      "patch/calc.py": CALC, "patch/test_calc.py": patch_tests})
        self.addCleanup(shutil.rmtree, root, True)
        (root / "change.diff").write_text("".join(difflib.unified_diff(
            TESTS.splitlines(True), patch_tests.splitlines(True), "a/test_calc.py", "b/test_calc.py")))
        (root / "cov.json").write_text(json.dumps(_contexts_report({"2": ["test_calc.test_sub"]})))
        return _run_cli(root, "--claim", "test_calc.py::test_sub",
                        "--diff", str(root / "change.diff"), "--coverage-json", str(root / "cov.json"))

    def test_a_test_rewritten_to_check_less_is_not_a_merge(self):
        code, payload = self._run(TESTS.replace("assert sub(5, 3) == 2", "assert sub(5, 3) == sub(5, 3)"))
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload)
        self.assertIn("a person reviews the test change", payload["reason"])
        self.assertEqual(payload["mutation"]["rewritten_tests_unmeasured"], ["test_calc.py"])
        self.assertIn({"action": "human_review_test_edit", "file": "test_calc.py",
                       "why": "the patch changed only tests the baseline shipped; a person "
                              "checks that they still test what they did"}, payload["next_steps"])

    def test_tests_appended_to_a_baseline_file_still_merge(self):
        code, payload = self._run(TESTS + "\n\ndef test_sub_zero():\n    assert sub(0, 0) == 0\n")
        self.assertEqual(code, EXIT_MERGE, payload)
        self.assertNotIn("rewritten_tests_unmeasured", payload["mutation"])

    def test_an_append_that_reaches_the_old_tests_is_reviewed(self):
        for name, tail in (
            ("a fixture", "\n\nimport pytest\n\n\n@pytest.fixture(autouse=True)\ndef test_quiet():\n    yield\n"),
            ("an old name again", "\n\ndef test_sub():\n    pass\n"),
            ("a module statement", "\n\nsub = lambda a, b: 2\n"),
        ):
            with self.subTest(name):
                code, payload = self._run(TESTS + tail)
                self.assertEqual(code, EXIT_INCONCLUSIVE, payload)


class TestATreeThatIsNotThereIsAUsageError(unittest.TestCase):
    """A baseline path that did not exist read as an empty tree, and the
    reason blamed a conftest.py the patch never touched (3.0.18)."""

    def test_a_missing_baseline_or_patch_is_exit_3_and_named(self):
        import contextlib
        import io
        root = _fixture()
        self.addCleanup(shutil.rmtree, root, True)
        (root / "conftest.py").write_text("")
        for flag, baseline, patch in (("--baseline", root / "before", root / "patch"),
                                      ("--patch", root / "baseline", root / "after"),
                                      ("--patch", root / "baseline", root / "change.diff")):
            with self.subTest(flag=flag, missing=(patch if flag == "--patch" else baseline).name):
                err = io.StringIO()
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    code = main(["--baseline", str(baseline), "--patch", str(patch),
                                 "--claim", "test_calc.py::test_sub"])
                self.assertEqual(code, EXIT_USAGE)
                self.assertIn(f"{flag} ", err.getvalue())
                self.assertIn("is not a directory", err.getvalue())


class TestASurvivorIsPointedAtNextSteps(unittest.TestCase):
    """The reason named next_steps only when every mutant died (3.0.18)."""

    def test_the_reason_says_where_the_survivors_are(self):
        import argparse
        from adversary_gate.cli import _reason
        from adversary_gate.core.types import Decision, Outcome
        args = argparse.Namespace(suite_strength_floor=0.75, strength_confidence=0.80,
                                  coverage_floor=0.80, diff=None, coverage_json=None)
        held = [mock.Mock(outcome=Outcome.VERIFIED)]
        weak = {"measured": True, "mutants_counted": 5, "mutants_killed": 4,
                "survivors": ["calc.py:2"], "interval": [0.5, 0.95]}
        reason = _reason(Decision.INCONCLUSIVE, held, None, None, args, coverage_ratio=1.0,
                         strength_judged=0.5, mutation=weak)
        self.assertTrue(reason.endswith("(4/5 mutants killed): see next_steps for each surviving "
                                        "mutant, which a test that checks that line kills"), reason)
        weak["survivors"] = []
        self.assertTrue(_reason(Decision.INCONCLUSIVE, held, None, None, args, coverage_ratio=1.0,
                                strength_judged=0.5, mutation=weak).endswith("mutants killed)"))


class TestOnlyAppendsTests(unittest.TestCase):
    def _check(self, old, new, rel="tests/test_x.py"):
        from adversary_gate.cli import _only_appends_tests
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, text in (("baseline", old), ("patch", new)):
                if text is not None:
                    (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / rel).write_text(text)
            return _only_appends_tests(root / "baseline", root / "patch", rel)

    def test_what_counts_as_an_append(self):
        old = "def test_a():\n    assert 1\n"
        self.assertTrue(self._check(old, old + "\n\ndef test_b():\n    assert 2\n"))
        self.assertTrue(self._check(old, old + "def test_b():\n    pass\n\n\ndef test_c():\n    pass\n"))
        for why, new, rel in (
            ("unchanged", old, "tests/test_x.py"),
            ("deleted", None, "tests/test_x.py"),
            ("not python", old + "more\n", "tests/data.txt"),
            ("an edit", old.replace("1", "0") + "def test_b():\n    pass\n", "tests/test_x.py"),
            ("a line that continues the old test", old + "    assert 0\n", "tests/test_x.py"),
            ("a helper, not a test", old + "def helper():\n    pass\n", "tests/test_x.py"),
            ("a decorated test", old + "@pytest.fixture(autouse=True)\ndef test_b():\n    yield\n",
             "tests/test_x.py"),
            ("an async test", old + "async def test_b():\n    pass\n", "tests/test_x.py"),
            ("a class", old + "class TestB:\n    pass\n", "tests/test_x.py"),
            ("the same new name twice", old + "def test_b():\n    pass\ndef test_b():\n    pass\n",
             "tests/test_x.py"),
            ("not valid", old + "def test_b(:\n", "tests/test_x.py"),
        ):
            with self.subTest(why):
                self.assertFalse(self._check(old, new, rel))
        named = "test_b = 1\n" + old
        self.assertFalse(self._check(named, named + "def test_b():\n    pass\n"))


if __name__ == "__main__":
    unittest.main()
