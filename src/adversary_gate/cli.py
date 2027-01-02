# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Command-line interface.

Exit codes are part of the contract, because CI reads them:

    0  -> MERGE       every claim executed and none condemned the patch
    1  -> BLOCK       at least one claim was REFUTED by execution
    2  -> INCONCLUSIVE something could not be verified (does not merge)
    3  -> USAGE       argument or input error
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from adversary_gate import __version__
from adversary_gate.core.exitmap import PYTEST_NO_TESTS, PYTEST_OK, PYTEST_TESTS_FAILED
from adversary_gate.core.gate import (
    Gate, GateConfig, added_test_files, changed_product_imported_tests, rewritten_test_files,
    suite_oracle_tree, transplant_tree,
)
from adversary_gate.core.metrics import compute_metrics, format_report
from adversary_gate.core.path_policy import changed_outside_tests
from adversary_gate.core.types import (
    AcceptanceCriterion,
    AggressionLevel,
    BugKind,
    CriticClaim,
    Decision,
    FailureClass,
    GateVerdict,
    Outcome,
)
from adversary_gate.sandbox.runner import (
    RESOURCE_DEATH_MARKERS, SandboxResult, _what_was_reported, build_target, resolve_sandbox, run_test,
    without_colour,
)
from adversary_gate.verifiers.added_tests import acts_on_import, only_adds_tests
from adversary_gate.verifiers.coverage import (
    UnparseableDiff,
    covered_diff_ratio,
    emptied_files,
    hidden_text_diffs,
    uncovered_lines,
    validate_diff,
)
from adversary_gate.verifiers.discovery import discover_claims
from adversary_gate.verifiers.suite_ids import (
    COLLECT_ARGS, SKIP_REPORT_ARGS, collected_ids, skip_sites, skipped_more,
    skipped as _skipped, suite_failures as _suite_failures,
)
from adversary_gate.verifiers.strength import (
    _first_few,
    DEFAULT_CONFIDENCE,
    DEFAULT_MAX_MUTANTS,
    classify_changes,
    kills_to_clear,
    measure_mutation_score,
)
from adversary_gate.verifiers.testpaths import (
    added_tests_only_a_loader_reaches, is_test_path, set_test_support,
)

EXIT_MERGE = 0
EXIT_BLOCK = 1
EXIT_INCONCLUSIVE = 2
EXIT_USAGE = 3

DECISION_EXIT = {
    Decision.MERGE: EXIT_MERGE,
    Decision.BLOCK: EXIT_BLOCK,
    Decision.INCONCLUSIVE: EXIT_INCONCLUSIVE,
}


class _Parser(argparse.ArgumentParser):
    """Custom ArgumentParser that exits with EXIT_USAGE (3) on error."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr)
        sys.exit(EXIT_USAGE)


def _claim(args: argparse.Namespace, test_path: str, test_id: str) -> CriticClaim:
    return CriticClaim(
        test_path, test_id, BugKind(args.bug_kind), args.criterion_id, args.rationale
    )


def _claims_from_args(args: argparse.Namespace) -> List[CriticClaim]:
    """Every claim the caller named, in the order given (AG-031).

    A run used to verify exactly one claim, so a workflow had to name one fixed
    test for every pull request. Now there are four ways in, and they add up:
    ``--claim-json`` with any number of claims, ``--claim PATH::ID`` repeated,
    ``--test-path`` with ``--test-id`` repeated, and ``--discover-claims``,
    which is resolved later because it needs the diff and the coverage report.
    """
    if args.claim_json:
        source = Path(args.claim_json)
        raw = source.read_text(encoding="utf-8") if source.is_file() else args.claim_json
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or set(data) != {"claims"}
            or not isinstance(data["claims"], list)
            or not data["claims"]
        ):
            raise ValueError('claim JSON must be {"claims": [...]} with at least one claim')
        claims: List[CriticClaim] = [
            CriticClaim(
                item["test_path"],
                item["test_id"],
                BugKind(item.get("bug_kind", "deterministic")),
                item.get("cited_criterion_id"),
                item.get("rationale", ""),
            )
            for item in data["claims"]
        ]
    else:
        claims = []
    for raw in args.claim:
        test_path, separator, test_id = raw.partition("::")
        if not separator or not test_path or not test_id:
            raise ValueError(f"--claim must be PATH::TEST_ID, got {raw!r}")
        claims.append(_claim(args, test_path, test_id))

    if args.test_path:
        # A suite that is one arbitrary command has no node IDs to name, but the
        # claim still needs a non-empty identity for the circuit breaker and the
        # evidence trail. Say what it is rather than inventing a test name.
        ids = list(args.test_id) or (["(test-command)"] if args.test_command else [])
        if not ids:
            raise ValueError(
                "--test-id is required unless --test-command or --claim-json is used"
            )
        claims.extend(_claim(args, args.test_path, test_id) for test_id in ids)
    elif args.test_id:
        raise ValueError("--test-id needs --test-path (or name the test with --claim PATH::ID)")

    if not claims and not args.discover_claims:
        raise ValueError(
            "--test-path is required unless --claim, --claim-json or --discover-claims is used"
        )
    # The same test named twice is verified once: a second run is cost, not
    # evidence, and it would count twice in the summary.
    unique: Dict[Tuple[str, str], CriticClaim] = {}
    for claim in claims:
        unique.setdefault((claim.test_path, claim.test_id), claim)
    return list(unique.values())


#: An environment variable name the shell would accept.
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _limit(text: str) -> Optional[int]:
    """``--timeout`` / ``--cpu-seconds``: a positive integer, or ``none``."""
    if text.strip().lower() == "none":
        return None
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a positive integer or 'none', got {text!r}")
    if value <= 0:
        raise argparse.ArgumentTypeError(
            f"{value} is not a limit; use a positive number, or 'none' to remove it"
        )
    return value


def _size(text: str) -> Optional[int]:
    """``--memory``: bytes, with an optional K/M/G suffix (powers of 1024), or ``none``."""
    raw = text.strip().upper()
    if raw == "NONE":
        return None
    match = re.fullmatch(r"(\d+)\s*([KMG]?)I?B?", raw)
    if not match:
        raise argparse.ArgumentTypeError(
            f"expected a size like 512M or 4G, or 'none', got {text!r}"
        )
    value = int(match.group(1)) * {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}[match.group(2)]
    if value <= 0:
        raise argparse.ArgumentTypeError("a memory limit of zero is a typo; use 'none' to remove it")
    return value


def _on_android() -> bool:
    """Android, where an address-space limit aborts every process started under it (#4).

    CPython 3.13+ says so in ``sys.platform``; Termux's builds also expose
    ``sys.getandroidapilevel``.
    """
    return sys.platform == "android" or hasattr(sys, "getandroidapilevel")


def _run_environment(args: argparse.Namespace) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """What the test process may see beyond the minimal default (AG-024).

    ``--pass-env NAME`` copies a variable from the gate's own environment;
    ``--env NAME=VALUE`` sets one. The artefact records the names and never the
    values, because a value is exactly where a token would be.
    """
    env: Dict[str, str] = {}
    missing: List[str] = []
    for name in args.pass_env:
        if not _ENV_NAME.match(name):
            raise ValueError(f"--pass-env takes a variable name, got {name!r}")
        if name in os.environ:
            env[name] = os.environ[name]
        else:
            missing.append(name)
    set_names: List[str] = []
    for raw in args.env:
        name, separator, value = raw.partition("=")
        if not separator or not _ENV_NAME.match(name):
            raise ValueError(f"--env must be NAME=VALUE, got {raw!r}")
        env[name] = value
        set_names.append(name)
    record = {
        "env_passed": sorted(set(args.pass_env) - set(missing)),
        "env_passed_missing": sorted(missing),
        "env_set": sorted(set(set_names)),
    }
    return env, record


def _resolve_python(value: Optional[str]) -> str:
    """The interpreter that runs pytest: the project's, when ``--python`` names it (AG-025).

    Checked before anything runs, so a wrong path is a usage error and not a
    run that dies inside ``Popen`` and reads as an unexplained crash.
    """
    if not value:
        return sys.executable
    found = shutil.which(value) or value
    path = Path(found)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError(f"--python {value!r} is not an executable interpreter")
    # Absolute, but not resolved: a venv's ``bin/python`` is a symlink to the
    # base interpreter, and following it would drop the venv -- and with it
    # every dependency the project installed there.
    return os.path.abspath(found)


def _decisive(verdicts: Sequence[GateVerdict]) -> Optional[GateVerdict]:
    """The verdict that explains the decision: the first REFUTED, else UNVERIFIED, else any."""
    for wanted in (Outcome.REFUTED, Outcome.UNVERIFIED):
        for verdict in verdicts:
            if verdict.outcome is wanted:
                return verdict
    return verdicts[0] if verdicts else None


def _strength_shortfall(mutation, lower, args) -> Optional[Dict[str, Any]]:
    """Why suite strength's lower bound is under the floor, as data (4.1.0)."""
    # ``survivors``: a claim missed a mutant; a test kills it. ``small_sample``:
    # everything was measured, every mutant died, and only their number fell
    # short -- the same test as for ``human_review``. ``unmeasured``: no
    # survivor, but a changed line no mutant broke, a blind spot, a stillborn
    # mutant or a file the gate could not judge; a ``def`` line no mutant broke
    # can swap two parameters, which is not a small sample. Data only: only
    # ``human_review`` routes the answer.
    m = mutation or {}
    if lower is None or lower >= args.suite_strength_floor:
        return None
    survived = len(m.get("survivors") or [])
    needed = _too_few_mutants(m, args)  # None with a survivor
    return {
        "kind": "survivors" if survived else "small_sample" if needed else "unmeasured",
        "mutants_counted": m.get("mutants_counted"),
        "mutants_killed": m.get("mutants_killed"),
        "mutants_survived": survived,
        "lower_bound": lower,
        "floor": args.suite_strength_floor,
        "kills_needed": needed,
        "unbroken_lines": list(m.get("unmutated_lines") or [])[:20],
    }


def _too_few_mutants(mutation, args) -> Optional[int]:
    """How many kills the floor needs, when the only shortfall is the sample's size."""
    # Every mutant of the count measured and killed, none of it stillborn, no
    # line left without a site, and still under the floor: the change is too small for n out of n
    # to clear it, which is not the same answer as weak tests. None otherwise.
    # The decision does not change; only what it says. (Comments, not a long
    # docstring: a docstring line counts as changed code no test can cover.)
    m = mutation or {}
    counted, killed = m.get("mutants_counted"), m.get("mutants_killed")
    interval = m.get("interval") or [1.0]
    if (not m.get("measured") or m.get("survivors") or m.get("stillborn")
            or m.get("unmutated_lines") or m.get("blind_spots")
            or m.get("foreign_changed_files") or m.get("deleted_files")
            or not counted or killed != counted
            or interval[0] >= args.suite_strength_floor):
        return None
    needed = kills_to_clear(args.suite_strength_floor, args.strength_confidence)
    return needed if needed is not None and needed > counted else None


def _only_appends_tests(baseline: Path, patch: Path, rel: str) -> bool:
    """True when the patch's copy of a baseline test file is the baseline's
    bytes followed only by new, undecorated ``test`` functions.

    Such an addition reaches no other test: no decorator or fixture runs at
    import, no module statement, no name the baseline file already defines.
    It is as safe as a test file of its own, which merges. Anything else --
    an edited or removed line, a deleted file, a file that is not Python --
    changed what the baseline's tests check, and nothing measured that.
    """
    try:
        old = (baseline / rel).read_bytes()
        new = (patch / rel).read_bytes()
    except OSError:
        return False
    if not rel.endswith(".py") or len(new) <= len(old) or not new.startswith(old):
        return False
    try:
        added = ast.parse(new[len(old):].decode("utf-8"))
        before = list(ast.walk(ast.parse(old.decode("utf-8"))))
        known = {getattr(node, "name", None) or getattr(node, "id", None) for node in before
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Name))}
    except (SyntaxError, UnicodeDecodeError, ValueError):
        return False
    # An import binds a name too: a new ``test_x`` over an imported one
    # stops the baseline's test from running. A star import binds names
    # nothing here can list, so the file is not a plain append.
    for node in before:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(alias.name == "*" for alias in node.names):
                return False
            known.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    return bool(added.body) and all(
        isinstance(node, ast.FunctionDef) and not node.decorator_list
        and node.name.startswith("test") and node.name not in known and not acts_on_import(node, {})
        for node in added.body
    ) and len({node.name for node in added.body}) == len(added.body)


#: What a time or CPU limit leaves: the wall clock (-1), SIGXCPU, SIGKILL.
_LIMIT_CODES = frozenset({-1, -24, -9})


def _limit_codes(verdict: GateVerdict) -> Dict[str, List[int]]:
    run = verdict.outcome_run
    return {"baseline": list(run.baseline_exit_codes) if run else [],
            "patch": list(run.patch_exit_codes) if run else []}


def _stopped_by_a_limit(verdict: GateVerdict) -> bool:
    """Unverified because a run hit a time or CPU limit (4.1.0); memory does not change with load."""
    codes = _limit_codes(verdict)
    return (verdict.outcome is Outcome.UNVERIFIED
            and bool(_LIMIT_CODES & {*codes["baseline"], *codes["patch"]}))


def _suite_kept(compared) -> bool:
    """A suite red on both sides where nothing new or flaky failed on the patch (4.1.0)."""
    return compared is not None and not compared["new"] and not compared["flaky"]


def _small_change_review(decision, verdicts, full_codes, args, *, coverage_ratio,
                         mutation, fix_proven, unjudged,
                         suite_compared=None) -> Optional[Dict[str, Any]]:
    # What a person signs, when the only gap is a change too small to measure.
    # A correct one-line fix kills its one mutant, yet 1 of 1
    # cannot clear the strength floor, so the answer is INCONCLUSIVE -- and a
    # team that sees that on every small fix turns the gate off (a reviewer of
    # 3.0.17). It stays INCONCLUSIVE; this names the one case where every
    # other measurement held, so a workflow can route it to a person instead
    # (the Action's small-change: review). Never a MERGE (3.0.18).
    needed = _too_few_mutants(mutation, args)
    if (decision is not Decision.INCONCLUSIVE or unjudged or needed is None
            or not verdicts
            or any(v.outcome is not Outcome.VERIFIED for v in verdicts)
            or coverage_ratio is None or coverage_ratio < args.coverage_floor
            or (full_codes is not None and tuple(full_codes) != (0, 0)
                and not _suite_kept(suite_compared))):
        return None
    killed = mutation["mutants_killed"]  # a needed count means a measured mutation
    # Whoever signs reads what else the gate saw of the change, or could not ask (4.3.0).
    unasked = [f"{m['file']}:{m['line']}" for m in mutation.get("mutants", ())
               if m.get("beside") and not m.get("only_said") and m.get("result") not in ("killed", "survived", "no-op")]
    unnoticed = mutation.get("unnoticed_lines") or ()
    more = (f"; no claim tells these changed lines from the old ones: {_first_few(unnoticed)}" if unnoticed else "") + (
        f"; what the change may have let through could not be tried at {_first_few(unasked)}" if unasked else "")
    return {
        "kind": "small_change",
        "why": (f"every claim held, coverage met and every mutant that counts was killed, but {killed} of "
                f"{killed} is too few to measure the tests at this floor ({needed} needed): "
                "a person reviews the change instead" + more),
        "fix_proven": bool(fix_proven),
        "mutants_killed": killed,
        "kills_needed": needed,
    }


_OUT_OF_MEMORY = "out of memory"
#: How pytest names what stopped it: a wrong option, what an import raised, the rest.
_RUNNER_ERRORS = (re.compile(r"^.{0,80}?: error: (.+)"), re.compile(r"^E +(\S.*)"),
                  re.compile(r"^(?:INTERNALERROR> )?([\w.]*(?:Error|Exception|ERROR)\b.*)"))


def _suite_error(run: SandboxResult) -> str:
    """What stopped a suite that could not run, in the test runner's own words, or ``""``."""
    # Called with the baseline's run only: an agent reads the reason, and the
    # patch's output is the patch's to write. Every such suite was said to be
    # out of memory, with pytest naming a missing plugin (4.1.1).
    lines = without_colour(_what_was_reported(run.stdout, run.stderr)).splitlines()
    if any(marker in line for line in lines for marker in RESOURCE_DEATH_MARKERS):
        return _OUT_OF_MEMORY
    named = (found[1] for pattern in _RUNNER_ERRORS for found in map(pattern.match, lines) if found)
    return "".join(c for c in next(named, "") if c.isprintable())[:200]


def _reason(decision, verdicts, decisive, full_codes, args, *, coverage_ratio=None,
            strength_judged=None, strength_unverified=False, mutation=None,
            suite_compared=None, not_compared=None, suite_error="") -> str:
    """One sentence that agrees with the decision (AG-034).

    The claim-level reason explains a decision only when a claim made it. A
    BLOCK from the collateral run, or an INCONCLUSIVE because that run was
    killed, used to carry the reason of a claim that passed -- or "no claim to
    verify" -- next to a verdict it did not explain.
    """
    claim_refuted = any(v.outcome is Outcome.REFUTED for v in verdicts)
    if full_codes is not None and not claim_refuted:
        base_code, patch_code = full_codes
        new = (suite_compared or {}).get("new")
        if decision is Decision.BLOCK and new:
            return (
                f"the full suite already fails on the baseline, and {len(new)} of its tests "
                f"that pass there fail on the patch's code ({', '.join(new[:5])}): a test "
                "outside the claims regressed"
            )
        if decision is Decision.BLOCK and base_code == 0 and patch_code != 0:
            return (
                f"the full suite passes on the baseline and fails on the patch "
                f"(exit {patch_code}): a test outside the claims regressed"
                + ("" if verdicts else
                   "; no claim covered the change (a deletion leaves no line to trace)")
            )
        if base_code < 0 and patch_code < 0:
            # F: name the signal and the limit that sends it. A memory limit
            # (SIGABRT, SIGSEGV) used to be reported as a timeout to raise.
            import signal  # noqa: PLC0415 -- only to name the signal

            def _name(code: int) -> str:
                try:
                    return signal.Signals(-code).name
                except ValueError:
                    return f"signal {-code}"

            return (
                f"the full suite was killed on both sides ({_name(base_code)} on the "
                f"baseline, {_name(patch_code)} on the patch). Name the limit that applies: "
                f"--full-suite-cpu-seconds ({args.full_suite_cpu_seconds}) stops a run with "
                f"SIGXCPU, and SIGKILL a second later; --full-suite-timeout "
                f"({args.full_suite_timeout}) is a timeout, not a signal; "
                f"--full-suite-memory ({args.full_suite_memory}) stops it with SIGABRT or "
                "SIGSEGV, and the system out of memory with SIGKILL. The collateral check did not run."
            )
        if base_code == patch_code and base_code in (2, 3, 4):
            # Not the exception's name: it is a mark of a run the memory limit
            # killed, and a test that failed quoting this reason read as one --
            # in the gate's own mutation run, a killed mutant as stillborn.
            limit = f"--full-suite-memory ({args.full_suite_memory} bytes)"
            if suite_error == _OUT_OF_MEMORY:
                cause = f"the test runner ran out of memory under {limit}"
            elif suite_error:
                cause = f"on the baseline the test runner stopped with: {suite_error}"
            else:
                cause = f"the test runner itself failed and named no error; {limit} is one limit that can stop it"
            return (f"the full suite could not run on either side (exit {base_code}: {cause}); "
                    "the collateral check did not run")
        if (decision is Decision.INCONCLUSIVE and base_code != 0 and patch_code != 0
                and suite_compared is None
                and all(v.outcome is Outcome.VERIFIED for v in verdicts)):
            # Red on both sides (3.0.11): this fell through to a held claim's
            # reason, "the patch fixes the test", and named nothing to do. A
            # claim that did not hold still explains itself first.
            if not_compared:
                return (
                    f"the full suite already failed on the baseline (exit {base_code}) and "
                    f"fails on the patch (exit {patch_code}), and it could not be compared "
                    f"test by test: {not_compared}; so it cannot tell whether the patch "
                    "broke anything outside the claims"
                )
            return (
                f"the full suite already failed on the baseline (exit {base_code}) and "
                f"fails on the patch (exit {patch_code}), so it cannot tell whether the "
                "patch broke anything outside the claims; point --full-suite-path at "
                "tests that pass on the baseline"
            )
    if (
        decision is Decision.INCONCLUSIVE
        and verdicts
        and all(v.outcome is Outcome.VERIFIED for v in verdicts)
    ):
        # Every claim held, so no claim's reason explains this decision: a
        # floor does. Name it (AG-034, the path it first missed).
        proven = (
            "every claim held"
            + (" and the fix is proven" if any(v.classification.value == "fixed" for v in verdicts) else "")
        )
        if coverage_ratio is None and args.coverage_floor > 0:
            return f"{proven}, but no diff coverage was measured; the {args.coverage_floor:.2f} floor needs it"
        if coverage_ratio is not None and coverage_ratio < args.coverage_floor:
            # A configuration or data file counts on purpose -- it can change
            # what the code does -- but a reason that only said "changed lines
            # no test executes" read as a bug when it was package.json (3.0.11).
            from adversary_gate.verifiers.strength import _is_non_source  # noqa: PLC0415 -- the one list

            config = sorted(name for name in _uncovered(args) if _is_non_source(name))
            note = ""
            if config:
                shown = ", ".join(config[:3]) + (f" (+{len(config) - 3} more)" if len(config) > 3 else "")
                note = (f"; {len(config)} of the files are configuration or data ({shown}), "
                        "which count because they can change behaviour")
            return (
                f"{proven}, but diff coverage is {coverage_ratio:.2f}, below the "
                f"{args.coverage_floor:.2f} floor: changed lines no test executes{note}"
            )
        if strength_unverified:
            why = (mutation or {}).get("reason") or "the changed code could not be mutated and measured"
            return f"{proven}, but suite strength is unverified: {why}"
        if strength_judged is not None and strength_judged < args.suite_strength_floor:
            killed = (mutation or {}).get("mutants_killed")
            counted = (mutation or {}).get("mutants_counted")
            tally = f" ({killed}/{counted} mutants killed)" if counted else ""
            needed = _too_few_mutants(mutation, args)
            small = (f": the change is too small to measure at this floor, which takes "
                     f"at least {needed} killed mutants; see next_steps") if needed else ""
            if not needed and (mutation or {}).get("survivors"):
                small = ": see next_steps for each surviving mutant, which a test that checks that line kills"
            return (
                f"{proven}, but suite strength's lower bound is {strength_judged:.2f}, "
                f"below the {args.suite_strength_floor:.2f} floor{tally}{small}"
            )
    if decisive is not None:
        missed = (mutation or {}).get("survivors")
        if decision is Decision.MERGE and missed:
            # Within what the floor allows, and still worth a look (4.2.0).
            return (f"{decisive.reason}; {len(missed)} mutant(s) no claim noticed, within the floor: "
                    + _first_few(missed))
        return decisive.reason
    return (
        "no claim to verify: discovery found no test that executed a "
        "changed source line, and none was named"
    )


#: The only things ``next_steps`` may ask for. None of them touches what the
#: gate exists to refuse: a baseline test, a harness file, a floor, the policy.
NEXT_STEP_ACTIONS = frozenset({
    "fix_code", "cover", "kill_mutant", "add_test", "human_review_test_edit",
    "raise_instead", "raise_limit", "see_reason",
})


def _emptied(args) -> List[str]:
    """Changed files the ratio judges that only lost lines: nothing of them to count."""
    if not (args.diff and args.coverage_json):
        return []
    try:
        diff_text = Path(args.diff).read_text(encoding="utf-8", errors="replace")
        payload = json.loads(Path(args.coverage_json).read_text(encoding="utf-8"))
        return emptied_files(diff_text, payload, baseline_root=Path(args.baseline),
                             source_root=Path(args.patch))
    except (OSError, ValueError):
        return []


def _uncovered(args) -> Dict[str, List[int]]:
    """Changed source lines the coverage ratio counts against the patch.

    The same judgement as the ratio itself, so the advice never names a line
    the ratio forgave (a document) or forgives one it counted (E).
    """
    if not (args.diff and args.coverage_json):
        return {}
    try:
        diff_text = Path(args.diff).read_text(encoding="utf-8", errors="replace")
        payload = json.loads(Path(args.coverage_json).read_text(encoding="utf-8"))
        return uncovered_lines(diff_text, payload, source_root=Path(args.patch),
                               witnessed=getattr(args, "witnessed", None))
    except (OSError, ValueError):
        return {}


#: What 4.3.0 asks of a line, by the name its mutant carries. The two programs may answer alike.
_ASKED_SINCE_430 = ("passes_by", "new_value", "check_asked_another", "leaves_before_check", "discards_error")


def _next_steps(decision, verdicts, full_codes, args, *, coverage_ratio, mutation,
                suite_compared=None, suite_error="") -> List[Dict[str, Any]]:
    """What would turn this answer into a MERGE, in a form a coding agent can act on.

    Empty on MERGE. Built only from :data:`NEXT_STEP_ACTIONS`: fix the code,
    cover named lines, kill a named surviving mutant, add a *new* test, have a
    human review a test edit the baseline oracle refused, raise a limit that
    killed a run, or read the reason. The baseline's tests are the oracle and
    the floors are the operator's: neither is ever an item here.
    """
    if decision is Decision.MERGE:
        return []
    steps: List[Dict[str, Any]] = []
    for v in verdicts:
        if v.outcome is Outcome.REFUTED:
            if v.oracle == "baseline" and "behaviour change is intended" in v.reason:
                steps.append({"action": "human_review_test_edit", "file": v.claim.test_path,
                              "why": "the patch changed what a baseline test checks; only a human can accept that"})
            elif v.classification is FailureClass.NEW_BUG:
                # The test is the patch's own: what fails may be the code or the test.
                steps.append({"action": "see_reason", "test": f"{v.claim.test_path}::{v.claim.test_id}",
                              "why": f"{v.reason}: the test is new, so the error is in the code or "
                                     "in the test itself; read its failure"})
            else:
                steps.append({"action": "fix_code", "test": f"{v.claim.test_path}::{v.claim.test_id}",
                              "why": v.reason})
        elif v.outcome is Outcome.UNVERIFIED:
            steps.append({"action": "see_reason", "test": f"{v.claim.test_path}::{v.claim.test_id}",
                          "why": v.reason})
            # #1: a run that died by a signal names the limit that sent it, so the
            # advice matches the reason. SIGABRT and SIGSEGV are the address-space
            # limit (--memory: on Android, none); SIGKILL and SIGXCPU are time or CPU.
            run = getattr(v, "outcome_run", None)
            codes = set(run.baseline_exit_codes) | set(run.patch_exit_codes) if run else set()
            if codes & {-6, -11}:
                steps.append({"action": "raise_limit", "flags": ["--memory"],
                              "why": "a run of this claim died with SIGABRT or SIGSEGV: that is the "
                                     "address-space limit, not a timeout; on Android/Termux use "
                                     "--memory none"})
            if -24 in codes:
                steps.append({"action": "raise_limit", "flags": ["--cpu-seconds"],
                              "why": "a run of this claim was stopped at the CPU-time limit "
                                     "(SIGXCPU); a loaded machine makes the same work cost more "
                                     "CPU time, so rerun on a quiet one before raising it"})
            if -9 in codes:
                steps.append({"action": "raise_limit", "flags": ["--timeout", "--cpu-seconds"],
                              "why": "a run of this claim was killed by SIGKILL: the CPU limit's "
                                     "hard end, or the system out of memory"})
    if full_codes is not None and not any(v.outcome is Outcome.REFUTED for v in verdicts):
        base_code, patch_code = full_codes
        if suite_compared is not None:
            if suite_compared["new"]:
                steps.append({"action": "fix_code",
                              "why": "tests that pass on the baseline fail on the patch: "
                                     + ", ".join(suite_compared["new"][:5])})
        elif base_code == 0 and patch_code < 0:
            # Timed out or killed on the patch side only. It may be the patch;
            # it may be a limit the two sides running together pushed it past.
            # The decision stays what it is -- only a rerun can tell.
            steps.append({"action": "raise_limit",
                          "flags": ["--full-suite-timeout", "--full-suite-memory", "--serial-sides"],
                          "why": "the full suite passes on the baseline and timed out or was killed "
                                 "on the patch; if the patch is not slower, rerun with a higher limit "
                                 "or --serial-sides"})
        elif base_code == 0 and patch_code != 0:
            steps.append({"action": "fix_code", "why": "the full suite passes on the baseline and fails on the patch"})
        elif suite_error not in ("", _OUT_OF_MEMORY):
            steps.append({"action": "see_reason",
                          "why": "the collateral full suite could not run on the baseline either: "
                                 f"{suite_error}; no limit fixes that"})
        elif (base_code < 0 and patch_code < 0) or (base_code == patch_code and base_code in (2, 3, 4)):
            steps.append({"action": "raise_limit",
                          "flags": ["--full-suite-timeout", "--full-suite-memory"],
                          "why": "the collateral full suite could not run on either side"})
        elif base_code != 0 and patch_code != 0:
            steps.append({"action": "see_reason", "flags": ["--full-suite-path"],
                          "why": "the full suite already fails on the baseline, so it cannot "
                                 "judge the patch; point --full-suite-path at tests that pass there"})
    if decision is Decision.BLOCK:
        return steps
    for path in (mutation or {}).get("rewritten_tests_unmeasured", []) or []:
        steps.append({"action": "human_review_test_edit", "file": path,
                      "why": ("the patch changed tests the baseline shipped" if mutation.get("changed_files")
                              else "the patch changed only tests the baseline shipped")
                             + "; a person checks that they still test what they did"})
    if not verdicts:
        steps.append({"action": "add_test",
                      "why": "no test executed a changed line; add a new test that does "
                             "(new tests only: the baseline's tests are the oracle)"})
    uncovered = _uncovered(args)
    if coverage_ratio is not None and coverage_ratio < args.coverage_floor and uncovered:
        for path, lines in sorted(uncovered.items()):
            steps.append({"action": "cover", "file": path, "lines": lines,
                          "why": "changed lines no test executes; a new or existing test must run them"})
    for m in (mutation or {}).get("mutants", []) or []:
        if m.get("result") == "survived" and not m.get("only_said") and not is_test_path(str(m.get("file", ""))):
            steps.append({"action": "kill_mutant", "file": m.get("file"), "line": m.get("line"),
                          "mutation": m.get("replaces"),
                          "why": "no claim makes this assert fail, and python -O leaves it out; if it protects "
                                 "something, write it as an if with a raise and test that, and if it only states "
                                 "what is always true, leave it to a person" if m.get("drops_assert") else
                                 # The two may be one program, and then no test tells them apart.
                                 "the old line put back here went unnoticed by every claim; if the two answer "
                                 "differently somewhere (an empty value, None, zero, NaN, the text of an error, "
                                 "a file or a call made another way), a test says which answer "
                                 "is right there; if the patch only rewrites the line there may be no such test, "
                                 "and a person confirms it" if m.get("undoes_change") and m.get("beside") else
                                 "no claim notices this change to the patched line; say what the line should do "
                                 "before writing the test, and not what the code does today; if no input gives "
                                 "another result there is no such test, and a person confirms it"
                                 if m.get("beside") or any(m.get(name) for name in _ASKED_SINCE_430) else
                                 "this change to the patched line went unnoticed by every claim; say what the "
                                 "line should do before writing the test, and ask a person if that is "
                                 "not known: a test copied from what the code does today keeps its bugs"})
    told = {f"{step.get('file')}:{step.get('line')}" for step in steps}
    for row in (mutation or {}).get("optimized_away", []) or []:
        if row not in told:
            path, _, line = row.rpartition(":")
            steps.append({"action": "raise_instead", "file": path, "line": int(line),
                          "why": "python -O leaves this out; if it protects something, write it as an if with a "
                                 "raise, and if it only states what is always true, leave it to a person"})
    census = (mutation or {}).get("census") or {}
    if not steps and (mutation or {}).get("measured") is False and (mutation or {}).get("reason"):
        steps.append({"action": "see_reason", "why": (mutation or {}).get("reason")})
    needed = _too_few_mutants(mutation, args)
    if not steps and needed:
        # No flag named: whether a complete census of a small change is
        # enough is the operator's call, and an agent reads this list.
        # The census's own why_not is kept when the operator turned it on; when
        # it is off, that text names the flag, so it stays in payload.mutation.
        why_census = f" (census: {census['why_not']})" if census.get("minimum") and census.get("why_not") else ""
        steps.append({"action": "see_reason",
                      "why": f"every one of the {mutation['mutants_counted']} mutant(s) of this change "
                             f"was killed, but the floor takes at least {needed}: the change is "
                             "small, not the tests weak. A bigger test suite cannot add mutants; "
                             "whether a complete census of a small change is enough is the "
                             f"operator's decision (README, 'Small changes'), never the patch's{why_census}"})
    if not steps:
        # The census's why_not names its flag when it is off, so it is said
        # only when the operator turned it on; otherwise the step repeats why
        # strength or the answer fell short (3.0.16 said "off (...)" here when
        # the cause was a file the gate cannot judge).
        why = (mutation or {}).get("reason") or (census.get("why_not") if census.get("minimum") else "")
        if why:
            steps.append({"action": "see_reason", "why": why})
    return [s for s in steps if s["action"] in NEXT_STEP_ACTIONS]


def _run_record(verdict: GateVerdict) -> Dict[str, Any]:
    run = verdict.outcome_run
    return {
        "baseline": run.baseline.value,
        "patch": run.patch.value,
        "baseline_exit_codes": list(run.baseline_exit_codes),
        "patch_exit_codes": list(run.patch_exit_codes),
    }


def _verdict_record(verdict: GateVerdict) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "test_path": verdict.claim.test_path,
        "test_id": verdict.claim.test_id,
        "classification": verdict.classification.value,
        "outcome": verdict.outcome.value,
        "reason": verdict.reason,
        "oracle": verdict.oracle,
        "duration_seconds": round(verdict.duration_seconds, 6),
    }
    if verdict.outcome_run is not None:
        record["evidence"] = _run_record(verdict)
    return record


def _resolve_coverage(args: argparse.Namespace):
    """Turn coverage *inputs* into a coverage *value*, or admit there is none.

    Three sources, strongest first:

    ``computed``
        ``--diff`` plus ``--coverage-json``. The ratio is derived from the two
        artefacts and their SHA-256 digests go into the detail, so the number
        in the evidence artefact can be recomputed instead of believed.

    ``untrusted``
        ``--coverage-ratio`` supplied by the caller. Permitted, but only when
        the caller says so out loud via ``--coverage-source untrusted``.
        v2.0.1 accepted the number silently, defaulted it to ``1.0``, and the
        GitHub Action never passed one at all -- so ``diff_coverage >= 80%``
        was satisfied by a default value on every single Action run.

    ``none``
        No artefact and no claim. Reported as ``None`` rather than ``1.0``,
        because "we did not measure" is not "we measured and it was perfect".

    Returns ``(ratio, source, detail)``. ``ratio`` is ``None`` only for
    ``none``. Anything the caller declares is a ``ValueError``, which ``main``
    turns into exit code 3.
    """
    import hashlib

    diff_path = Path(args.diff) if args.diff else None
    cov_path = Path(args.coverage_json) if args.coverage_json else None

    if (diff_path is None) != (cov_path is None):
        raise ValueError("--diff and --coverage-json must be provided together")

    if diff_path is not None:
        if not diff_path.is_file():
            raise ValueError(f"--diff is not a readable file: {args.diff}")
        if not cov_path.is_file():
            raise ValueError(f"--coverage-json is not a readable file: {args.coverage_json}")
        if args.coverage_source == "untrusted":
            raise ValueError(
                "--coverage-source untrusted contradicts --diff/--coverage-json; "
                "pick one way of answering the coverage question"
            )
        diff_bytes = diff_path.read_bytes()
        cov_bytes = cov_path.read_bytes()
        payload = json.loads(cov_bytes.decode("utf-8"))
        measured = covered_diff_ratio(diff_bytes.decode("utf-8", "replace"), payload,
                                      source_root=Path(args.patch),
                                      witnessed=getattr(args, "witnessed", None))
        detail: Dict[str, Any] = {
            "source": "computed",
            "ratio": None if measured.ratio is None else round(measured.ratio, 6),
            "changed_lines": measured.changed_lines,
            "covered_lines": measured.covered_lines,
            # Documents are not code and are not in the ratio (E), said here so
            # that nothing about them is hidden.
            "documents_excluded": list(measured.excluded_doc_files),
            # Nor are docstrings and ``@overload`` stubs, which nothing runs.
            "docstring_lines_excluded": {name: list(rows) for name, rows
                                         in sorted(measured.excluded_text_lines.items())},
            # Test files are not in the ratio (AG-022). Said here so that
            # ``changed_lines`` is not mistaken for "every line the diff added".
            "test_lines_excluded": measured.excluded_test_lines,
            "test_files_excluded": list(measured.excluded_test_files),
            "diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
            "coverage_json_sha256": hashlib.sha256(cov_bytes).hexdigest(),
        }
        if measured.unmeasured:
            detail["note"] = (
                "the diff changes no source line, only documents, docstrings or configuration "
                "(tests aside): there is nothing to cover, so the ratio is not measured "
                "and the decision cannot be MERGE on coverage"
            )
        elif measured.changed_lines == 0 and measured.excluded_test_lines:
            detail["note"] = (
                "the diff adds only test lines; there is no source line to cover, "
                "so the ratio is vacuously 1.0"
            )
        return measured.ratio, "computed", detail

    if args.coverage_ratio is not None:
        if args.coverage_source == "computed":
            raise ValueError("--coverage-source computed requires --diff and --coverage-json")
        if args.coverage_source != "untrusted":
            raise ValueError(
                "--coverage-ratio is a caller-supplied claim, not executed evidence; "
                "re-declare it with '--coverage-source untrusted', or pass --diff and "
                "--coverage-json so the gate can measure it itself"
            )
        if not 0.0 <= args.coverage_ratio <= 1.0:
            raise ValueError("--coverage-ratio must be between 0 and 1")
        return args.coverage_ratio, "untrusted", {
            "source": "untrusted",
            "ratio": args.coverage_ratio,
            "note": "supplied by the caller; no diff or coverage artefact was read",
        }

    if args.coverage_source == "untrusted":
        raise ValueError("--coverage-source untrusted requires --coverage-ratio")
    if args.coverage_source == "computed":
        raise ValueError("--coverage-source computed requires --diff and --coverage-json")

    return None, "none", {
        "source": "none",
        "ratio": None,
        "note": "no --diff/--coverage-json artefact and no --coverage-ratio claim",
    }


def _aggression(value: str) -> str:
    """``paranoid`` was accepted and ran as ``normal``: nothing reads it. Refused
    (3.0.11), so a run that asked for more rigour is not told it got it."""
    if value == AggressionLevel.PARANOID.value:
        raise argparse.ArgumentTypeError(
            "'paranoid' is not implemented and ran as 'normal' until 3.0.11; "
            "use 'normal' or 'nuclear'"
        )
    return value


def _diff_rows(args: argparse.Namespace) -> Dict[str, Set[int]]:
    # The rows ``--diff`` counts as changed, by file: the ones coverage judges.
    if not args.diff:
        return {}
    return validate_diff(Path(args.diff).read_text(encoding="utf-8", errors="replace"))


def _diff_paths(args: argparse.Namespace) -> Optional[List[str]]:
    """File paths named by ``--diff``, or ``None`` when the caller gave none.

    "What changed" is a property of the patch, not of the measurement budget,
    so it is answered from the caller's own diff as well as from the directory
    scan. ``validate_diff`` refuses a diff whose hunks it cannot attribute
    instead of handing back an empty list, which would read as "nothing
    changed" -- the same false statement that opened AG-012.
    """
    if not args.diff:
        return None
    text = Path(args.diff).read_text(encoding="utf-8", errors="replace")
    files = validate_diff(text)
    hidden = hidden_text_diffs(
        text, Path(args.patch), Path(args.baseline) if getattr(args, "baseline", None) else None,
    ) if args.patch else []
    if hidden:
        raise UnparseableDiff(
            "the diff writes 'Binary files ... differ' for " + ", ".join(hidden) + ", text on "
            "the patch side or on the baseline's: their changed lines are not in the diff. "
            ".gitattributes (-diff, binary) does this, and so does a text file rewritten with "
            "a NUL byte; re-generate the diff with 'git --attr-source=<empty tree> diff', "
            "and keep text files text"
        )
    return sorted(files)


def _run_triage(args: argparse.Namespace) -> Dict[str, Any]:
    """Ask Jev, apply only upward changes to ``args``, return the record."""
    from adversary_gate.integrations.jev import DEFAULT_THRESHOLD, JevClient, escalation, triage_diff

    threshold = DEFAULT_THRESHOLD if args.triage_threshold is None else args.triage_threshold
    if not 0 < threshold <= 1:
        raise ValueError("--triage-threshold must be in (0, 1]")
    if not args.diff:
        return {"source": "jev", "error": "no --diff to triage", "escalated": False, "applied": {}}
    diff_text = Path(args.diff).read_text(encoding="utf-8", errors="replace")
    triage = triage_diff(diff_text, JevClient(endpoint=args.triage_endpoint, model=args.triage_model), threshold)
    raised = escalation(
        triage,
        {"strength_confidence": args.strength_confidence, "coverage_floor": args.coverage_floor},
    )
    for name, value in raised.items():
        setattr(args, name, value)
    triage.escalated = bool(raised)
    triage.applied = raised
    return triage.to_dict()


#: The options that decide an answer, recorded with it (3.0.18): two reports
#: judged under different floors, limits or sandboxes say so, and
#: ``policy_sha256`` tells them apart at a glance. The rest name the evidence
#: or label the record; a test keeps the two lists covering the parser, so a
#: new option has to be put in one of them.
POLICY_OPTIONS = (
    "test_support", "triage", "triage_endpoint", "triage_model", "triage_threshold", "discover_claims",
    "max_claims", "bug_kind", "aggression", "max_rounds", "coverage_source", "coverage_floor",
    "suite_strength_floor", "strength_confidence", "serial_sides", "mutation_workers",
    "mutation_max", "census_min_mutants", "mutate_constants", "full_suite_path",
    "full_suite_timeout", "full_suite_cpu_seconds", "full_suite_memory", "test_command",
    "full_suite_command", "sandbox", "python", "timeout", "cpu_seconds", "memory", "pass_env",
    "env", "require_network_isolation",
)
EVIDENCE_OPTIONS = (
    "help", "version", "baseline", "patch", "test_path", "test_id", "claim", "claim_json",
    "criterion_id", "criterion", "rationale", "changed_path", "coverage_ratio", "diff",
    "coverage_json", "rounds_used", "evidence_log", "model", "commit", "report",
)


def _weakened(args: argparse.Namespace) -> List[str]:
    """The options set below what the gate asks by default, each with its value and the default (4.2.0)."""
    usual = build_parser()
    found = [f"--{name.replace('_', '-')} {getattr(args, name)} (default {usual.get_default(name)})"
             for name in ("coverage_floor", "suite_strength_floor", "strength_confidence")
             if getattr(args, name) < usual.get_default(name)]
    if args.sandbox != usual.get_default("sandbox"):
        found.append(f"--sandbox {args.sandbox} (default {usual.get_default('sandbox')})")
    if not args.full_suite_path and not args.full_suite_command:
        found.append("the full suite is off")
    if args.census_min_mutants:
        found.append(f"--census-min-mutants {args.census_min_mutants} (default off)")
    if args.mutation_workers > 1:
        found.append(f"--mutation-workers {args.mutation_workers} (default 1)")
    return found


def _policy(args: argparse.Namespace) -> Dict[str, Any]:
    # The deciding options as they stood when the decision was made (after triage).
    policy = {name: getattr(args, name) for name in POLICY_OPTIONS}
    # Names only: a value given with --env may be a secret.
    policy["env"] = sorted(item.split("=", 1)[0] for item in args.env)
    return policy


def _changed_in_copy(original: Path, copy: Path, ignore: Sequence[Path] = ()) -> List[str]:
    """Files of ``original`` that are changed or gone in ``copy``, the tree the claims ran in.

    Files a run added are not counted: tests write reports and caches. A file
    the tree shipped, changed, is the tests rewriting what they are judged on.
    """
    # ``ignore`` holds the gate's own files (its evidence log): the gate writes
    # them into ``original`` while the claims run, so they differ from the copy.
    root = original.resolve()
    skip = set()
    for path in ignore:
        try:
            skip.add(path.resolve().relative_to(root).as_posix())
        except ValueError:
            pass
    changed: List[str] = []
    for current, dirs, files in os.walk(original):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".pytest_cache")]
        for name in files:
            if name.endswith(".pyc"):
                continue
            source = Path(current) / name
            rel = source.relative_to(original).as_posix()
            if rel in skip:
                continue
            target = copy / rel
            if source.is_symlink():
                same = target.is_symlink() and os.readlink(source) == os.readlink(target)
            else:
                same = (not target.is_symlink() and target.is_file()
                        and source.stat().st_size == target.stat().st_size
                        and source.read_bytes() == target.read_bytes())
            if not same:
                changed.append(rel)
    return changed


def _full_oracle(rewritten: Sequence[str], added: Sequence[str],
                 exit_code: Optional[int]) -> Optional[Dict[str, Any]]:
    """What the collateral run judged the patch's code with, when it was not the patch's tests."""
    if not rewritten and not added:
        return None
    return {
        "source": "baseline",
        "rewritten_test_files": list(rewritten),
        # Left out of that run, not judged by it (3.0.18).
        "added_test_files": list(added),
        "exit_code": exit_code,
    }


def _summary(verdicts, mutation: Dict[str, Any]) -> Dict[str, Any]:
    """The claim counts, computed once: the answer and the decision record
    both take them from here, so one cannot prove a fix the other refuses."""
    return {
        "claims_total": len(verdicts),
        "verified": sum(1 for v in verdicts if v.outcome.value == "verified"),
        "refuted": sum(1 for v in verdicts if v.outcome.value == "refuted"),
        "unverified": sum(1 for v in verdicts if v.outcome.value == "unverified"),
        "classifications": [v.classification.value for v in verdicts],
        # AG-030: the sentence a reviewer wants -- "this patch fixes what it
        # says it fixes" -- is true only when a claim went FAIL -> PASS.
        "claims_fixed": sum(1 for v in verdicts if v.classification.value == "fixed"),
        "claims_no_regression": sum(1 for v in verdicts if v.classification.value == "no_regression"),
        # AG-046: a claim that fails on the neutral copy of the patch (comments
        # and no-op assignments)
        # reads the code's text, so "fails before, passes after" proves
        # nothing about the fix.
        "fix_proven": any(v.classification.value == "fixed" for v in verdicts)
        and not mutation.get("source_sensitive_claims"),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="adversary-gate")
    # #4: on Android RLIMIT_AS aborts every test process, so no address-space
    # limit is the default there; a limit that is asked for still applies.
    android = _on_android()
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--patch", required=True)
    parser.add_argument(
        "--test-path",
        help="the test FILE that --test-id names refer to, relative to the repository "
        "(e.g. tests/test_calc.py). Not a directory, and not '.'. --claim PATH::TEST_ID "
        "names its own file and does not need --test-path.",
    )
    parser.add_argument(
        "--test-id",
        action="append",
        default=[],
        help="test inside --test-path; repeat it to verify several tests in one run",
    )
    parser.add_argument(
        "--claim",
        action="append",
        default=[],
        metavar="PATH::TEST_ID",
        help="a test to verify, by pytest node id; repeatable",
    )
    parser.add_argument("--claim-json", help='{"claims": [...]}, one or more claims')
    parser.add_argument(
        "--test-support",
        action="append",
        default=[],
        metavar="GLOB",
        help="a path (fnmatch glob, repo-relative; '*' crosses '/') that is test "
        "support, not code under test -- e.g. testing_utils.py or 'helpers/*'. "
        "Repeatable. Treated like a test file everywhere: out of diff coverage "
        "and mutation, and put back from the baseline by the baseline oracle, so "
        "a patch cannot bend it to agree with a bug. test_*, *_test.py, "
        "conftest.py and anything under tests/ need no declaration.",
    )
    parser.add_argument(
        "--triage",
        choices=("none", "jev"),
        default="none",
        help="ask a triage model how risky the diff is before judging it. 'jev' "
        "sends the diff (truncated to 64 KiB) to TypeSafe's API "
        "(TYPESAFE_API_KEY). A confident 'high' only raises the floors for this "
        "run; nothing it says can make the decision more lenient.",
    )
    parser.add_argument("--triage-endpoint", help="override the Jev endpoint (default: TypeSafe's)")
    parser.add_argument(
        "--triage-model",
        help="the Jev model to ask (default: TYPESAFE_MODEL, else jev-latest); the "
        "model that answered is recorded in execution.triage",
    )
    parser.add_argument(
        "--triage-threshold",
        type=float,
        default=None,
        metavar="P",
        help="confidence a 'high' needs before it raises the floors (default 0.70)",
    )
    parser.add_argument(
        "--discover-claims",
        action="store_true",
        help="verify the tests that executed the changed source lines, read from "
        "the coverage report's per-test contexts (needs --diff and "
        "--coverage-json written with --show-contexts). Tests in files the "
        "patch rewrote are judged with the baseline's copy of the file.",
    )
    parser.add_argument(
        "--max-claims",
        type=int,
        default=10,
        metavar="N",
        help="cap on discovered claims; each claim costs several test runs (default 10)",
    )
    parser.add_argument(
        "--bug-kind", default="deterministic", choices=[x.value for x in BugKind]
    )
    parser.add_argument("--criterion-id")
    parser.add_argument("--criterion", action="append", default=[], metavar="ID:TEXT")
    parser.add_argument("--rationale", default="")
    parser.add_argument(
        "--aggression", default="normal", type=_aggression,
        choices=[x.value for x in AggressionLevel if x is not AggressionLevel.PARANOID],
        help="'nuclear' only refuses a MERGE while --rounds-used is below --max-rounds. "
        "Both default to 4 and --rounds-used is the caller's own count, never measured "
        "by the gate, so with the defaults 'nuclear' decides exactly as 'normal'.",
    )
    parser.add_argument("--max-rounds", type=int, default=4)
    parser.add_argument("--changed-path", action="append", default=[])
    parser.add_argument(
        "--coverage-ratio",
        type=float,
        default=None,
        metavar="FLOAT",
        help="a coverage number supplied by the caller. This is a claim, not "
        "evidence, so it is rejected unless --coverage-source untrusted is "
        "also given. Prefer --diff and --coverage-json, which are measured.",
    )
    parser.add_argument(
        "--coverage-source",
        default="auto",
        choices=["auto", "computed", "untrusted"],
        help="auto (default) computes coverage from --diff/--coverage-json when "
        "both are present and otherwise reports 'no evidence'; computed "
        "requires them; untrusted requires --coverage-ratio.",
    )
    parser.add_argument(
        "--diff",
        metavar="PATH",
        help="unified diff of the patch, the 'changed lines' side of coverage",
    )
    parser.add_argument(
        "--coverage-json",
        metavar="PATH",
        help="coverage.py JSON report, the 'executed lines' side of coverage",
    )
    parser.add_argument("--coverage-floor", type=float, default=0.80)
    parser.add_argument("--suite-strength-floor", type=float, default=0.75)
    parser.add_argument(
        "--serial-sides",
        action="store_true",
        help="run the baseline side and the patch side of each check one after "
        "the other instead of at the same time, and the full suite after the "
        "claims and the mutants instead of alongside the claims; forces "
        "--mutation-workers 1. The runs are the "
        "same either way; use it on a machine too small for several test "
        "processes, or when the tests share something outside the repository "
        "(a fixed /tmp path, a port) and collide. The mutants never run beside "
        "the suite (AG-043).",
    )
    parser.add_argument(
        "--mutation-workers",
        type=int,
        default=1,
        metavar="N",
        help="run N mutants at once, each on its own copy of the tree (default 1). "
        "Only for claims that share nothing outside the repository: two runs that "
        "meet on the same /tmp path, port or test database make one of them fail, "
        "and a failing run is counted as a killed mutant (AG-043). "
        "--serial-sides forces 1.",
    )
    parser.add_argument(
        "--strength-confidence",
        type=float,
        default=DEFAULT_CONFIDENCE,
        metavar="C",
        help="confidence of the Wilson interval around the mutation score; the "
        "strength floor is applied to its lower bound (AG-023). Default 0.80: "
        "5 of 5 mutants killed clears 0.75, 1 of 1 does not. 0 applies the "
        "floor to the raw ratio instead.",
    )
    parser.add_argument(
        "--mutation-max",
        type=int,
        default=DEFAULT_MAX_MUTANTS,
        metavar="N",
        help="ceiling on the mutants run to measure suite strength (default %(default)s). Every "
        "changed line is broken at least once, and the sample is filled up to 12; a change "
        "that needs more than N mutants to break every line once is not measured. What the "
        "patch may have let through is asked beside those, with a ceiling of N of its own. 0 disables the measurement",
    )
    parser.add_argument(
        "--full-suite-path",
        default=".",
        metavar="DIR",
        help="where the collateral full-suite run happens ('' disables it)",
    )
    parser.add_argument(
        "--census-min-mutants",
        type=int,
        default=0,
        metavar="N",
        help="when every mutation site of the change was executed (nothing cut by "
        "--mutation-max, every changed executable line with a site, no stillborn "
        "mutant) and there are at least N, judge the exact ratio instead of the "
        "Wilson lower bound: an interval bounds a sample, and a census is not one. "
        "0 (default) keeps the interval always.",
    )
    parser.add_argument(
        "--mutate-constants",
        action="store_true",
        help="also mutate integer literals on changed lines (n -> n+1), so a test "
        "that pins a value scores above one that only checks it changed. Off by "
        "default: a constant no test can observe (a timeout, a buffer size) "
        "survives and counts against the tests, so turning it on changes verdicts.",
    )
    parser.add_argument(
        "--full-suite-timeout",
        type=_limit,
        default=900,
        metavar="SECONDS|none",
        help="wall-clock limit for the collateral full-suite run (default 900). "
        "--timeout and --cpu-seconds are sized for one test; a whole suite "
        "under them was killed on both sides and the check was lost (AG-033).",
    )
    parser.add_argument(
        "--full-suite-cpu-seconds",
        type=_limit,
        default=None,
        metavar="SECONDS|none",
        help="CPU-time limit for the collateral full-suite run (default: none; "
        "the wall-clock limit bounds it)",
    )
    parser.add_argument(
        "--full-suite-memory",
        type=_size,
        default=None if android else 4 * 1024**3,
        metavar="SIZE|none",
        help="address-space limit (RLIMIT_AS) for the collateral full-suite run only "
        "(default 4G, none on Android; --memory governs the claims). Measured: more-itertools' "
        "suite dies with MemoryError under 2G of address space and completes under 4G (AG-033). "
        "A kill by SIGABRT or SIGSEGV is usually this limit.",
    )
    parser.add_argument(
        "--test-command",
        metavar="CMD",
        help="shell command to run instead of pytest, in each of --baseline and "
        "--patch. Convention: exit 0 passes, 1 fails, 2/3/4 are harness errors "
        "(-> UNVERIFIED -> INCONCLUSIVE), any other non-zero exit is neither. "
        "Unlocks non-pytest and non-Python suites; without it a non-pytest repo "
        "reports 'no tests collected' (exit 5) and can never reach MERGE.",
    )
    parser.add_argument(
        "--full-suite-command",
        metavar="CMD",
        help="command for the collateral full-suite run. Defaults to "
        "--test-command when that is given, else pytest on --full-suite-path.",
    )
    parser.add_argument(
        "--sandbox",
        default="bwrap",
        choices=["auto", "none", "bwrap"],
        help="wrap every test run in bubblewrap: no network, private PID and "
        "/tmp, read-only system, read-write only the repository. 'bwrap' (the "
        "default since 4.0.0) refuses to start where bwrap cannot run the "
        "interpreter; 'auto' uses it where it can and says in the answer when "
        "it could not; 'none' turns it off. Defence in depth, not a substitute "
        "for running the whole gate inside a container or VM. "
        "When you use it, --require-network-isolation becomes truthful: the "
        "network really is gone, so ADVERSARY_NETWORK_ISOLATED=1 is no longer "
        "a wish.",
    )
    parser.add_argument(
        "--python",
        metavar="PATH",
        help="interpreter that runs pytest -- the project's, where its dependencies "
        "are installed. Defaults to the interpreter running the gate.",
    )
    parser.add_argument(
        "--timeout",
        type=_limit,
        default=30,
        metavar="SECONDS|none",
        help="wall-clock limit for each claim and mutant run (default 30); the full suite has --full-suite-timeout",
    )
    parser.add_argument(
        "--cpu-seconds",
        type=_limit,
        default=10,
        metavar="SECONDS|none",
        help="CPU-time limit for each test run (default 10)",
    )
    parser.add_argument(
        "--memory",
        type=_size,
        default=None if android else 512 * 1024**2,
        metavar="SIZE|none",
        help="address-space limit (RLIMIT_AS) for each claim's test run, e.g. 512M or 4G "
        "(default 512M). The JVM and Node cannot start under one: use 'none' for them. "
        "Android aborts every process under one (#4), so there the default is none. "
        "The collateral full-suite run has its own limit, --full-suite-memory.",
    )
    parser.add_argument(
        "--pass-env",
        action="append",
        default=[],
        metavar="NAME",
        help="copy a variable from this environment into the test runs (e.g. PATH, "
        "HOME); repeatable. The default environment is minimal on purpose.",
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="set a variable in the test runs; repeatable. Only names are recorded.",
    )
    parser.add_argument(
        "--rounds-used", type=int, default=4,
        help="adversarial rounds the caller ran, as the caller declares it: the gate "
        "does not count them. Only --aggression nuclear reads it.",
    )
    parser.add_argument(
        "--require-network-isolation",
        action="store_true",
        help="refuse to run unless ADVERSARY_NETWORK_ISOLATED=1 is set, i.e. "
        "unless an outer sandbox has declared the network isolated. This is a "
        "declaration check, not an isolation mechanism.",
    )
    parser.add_argument("--evidence-log", help="path to the evidence artefact (JSONL)")
    parser.add_argument("--model", help="model that produced the patch")
    parser.add_argument("--commit", help="commit sha of the patch")
    parser.add_argument("--report", action="store_true", help="print the metrics report to stderr")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """One decision. ``--test-support`` is module state; it never outlives the call."""
    try:
        return _main(argv)
    finally:
        set_test_support(())


def _compare_red_suites(attempt, base_full, ids_on_baseline, *, patch_ids, again, baseline_again):
    """A suite red on both sides, read test by test: (compared, the attempt judged, what is unsettled)."""
    # ``attempt`` is what ``_patch_suite`` returns: the patch's run, the
    # oracle's exit code, the output and the collected ids of the baseline's
    # tests on the patch's code, and the run of the patch's own tests when that
    # is another one. ``again`` runs it once more with nothing beside it, and
    # is None when nothing was beside it. (None, _, None): it cannot be read.
    def runs(tried):
        whole, oracle_code, output, ids, own = tried
        if own is None:
            return [(output, ids, whole.exit_code)]
        return [(output, ids, oracle_code), (own.stdout, patch_ids(), own.exit_code)]

    on_baseline = [(base_full.stdout, ids_on_baseline, base_full.exit_code)]
    compared = _suite_failures(runs(attempt), on_baseline)
    if compared is None:
        return None, attempt, None
    if compared["new"]:
        if again is None:
            return compared, attempt, None
        # It ran alongside the mutants: a test that failed under that load may
        # be a limit. Again, alone; new failures that do not come back are not
        # a pass either.
        first_new = compared["new"]
        attempt = again()
        compared = _suite_failures(runs(attempt), on_baseline)
        if compared is not None and compared["new"]:
            return compared, attempt, None
        return None, attempt, (
            f"the full suite already fails on the baseline; on the patch's code "
            f"{len(first_new)} of the tests that pass there failed while it "
            f"ran alongside the mutants ({', '.join(first_new[:5])}) and not "
            "when run again alone: a time limit under load, or a flaky test; "
            "re-run with --serial-sides"
        )
    # Nothing new against one baseline run: a second, so a test counts as
    # failing there only if it failed in both. One that failed once is flaky,
    # and no proof either way.
    second = baseline_again()
    compared = _suite_failures(runs(attempt), [*on_baseline, (second.stdout, ids_on_baseline, second.exit_code)])
    flaky = (compared or {}).get("flaky")
    if not flaky:
        return compared, attempt, None
    return compared, attempt, (
        f"the full suite already fails on the baseline, and {len(flaky)} test(s) that fail "
        f"on the patch's code failed in only one of two baseline runs ({', '.join(flaky[:5])}): "
        "flaky, so nothing shows whether the patch broke them"
    )


def _skips_more(on_patch: str, on_baseline: str, patch_sites, baseline_sites) -> Optional[str]:
    """What to say when the baseline's tests skip more on the patch's code; None when they do not."""
    more = skipped_more(patch_sites, baseline_sites) if None not in (patch_sites, baseline_sites) else []
    skipped, before = _skipped(on_patch), _skipped(on_baseline)
    # Places that add up to both counts: more skipped means more at some
    # place, so the counts alone only decide when a side's places are unread.
    if not more and skipped <= before:
        return None
    return (
        "the full suite already fails on the baseline and nothing new fails on the patch's "
        f"code, but the baseline's tests skip {skipped} there and {before} on the baseline"
        + "".join(f", more at {place}" for place in more[:5])
        + ": a test outside the claims stopped running, so nothing shows the patch kept what it checked"
    )


def _probed_coverage(mutation, strength_unverified: bool) -> Tuple[bool, bool, Mapping]:
    """Whether to count coverage again by the probes, whether they ran, and the rows they saw."""
    # With no neutral copy run, a line is covered by nothing -- unless the
    # strength is already unmeasured, which keeps its own reason.
    rows = (mutation.get("canary") or {}).get("witnessed")
    ran = rows is not None
    return ran or not strength_unverified, ran, rows or {}


def _main(argv: Optional[Sequence[str]] = None) -> int:
    # What runs in the background (the full suite) and where: always waited
    # for and removed before returning, an exception halfway included.
    background: List[Any] = []
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        # Every call sets it, empty included: a previous main() in the same
        # process must not leave its declarations behind.
        set_test_support(args.test_support)
        # A tree that is not there read as an empty one: no error, and a
        # reason that blamed whatever the patch's tree held, a conftest.py
        # nobody had touched (3.0.18). It is a usage error.
        for flag, value in (("--baseline", args.baseline), ("--patch", args.patch)):
            if not Path(value).is_dir():
                raise ValueError(f"{flag} {value!r} is not a directory: point it at the tree "
                                 "(for the baseline, e.g. a `git worktree add --detach` of the base)")
        if args.mutation_workers < 1:
            raise ValueError("--mutation-workers must be at least 1")
        if args.mutation_workers > 1 and args.census_min_mutants > 0 and not args.serial_sides:
            # A census demands every mutant killed and then reads the exact
            # ratio: a neighbour that fails a run would turn straight into 1.0.
            raise ValueError("--census-min-mutants needs the mutants run one at a time "
                             "(drop --mutation-workers)")

        criteria: List[AcceptanceCriterion] = []
        for raw in args.criterion:
            if ":" not in raw:
                raise ValueError("--criterion must use ID:TEXT")
            identifier, text = raw.split(":", 1)
            if not identifier or not text:
                raise ValueError("--criterion must have a non-empty ID and text")
            criteria.append(AcceptanceCriterion(identifier, text))

        claims = _claims_from_args(args)
        if args.max_claims < 1:
            raise ValueError("--max-claims must be at least 1")
        if not 0 <= args.strength_confidence < 1:
            raise ValueError("--strength-confidence must be in [0, 1); 0 uses the raw ratio")
        if args.discover_claims and args.test_command:
            # A command suite has no node ids, so there is nothing a coverage
            # context could be resolved to.
            raise ValueError("--discover-claims needs pytest node ids; it cannot be used with --test-command")
        if args.discover_claims and not (args.diff and args.coverage_json):
            raise ValueError("--discover-claims needs --diff and --coverage-json (written with --show-contexts)")

        # Resolved before anything executes: an unresolvable coverage question
        # is a usage error (exit 3), not something to discover after paying
        # for the test runs.
        coverage_ratio, coverage_source, coverage_detail = _resolve_coverage(args)

        # What the patch touched, asked of the caller's own diff. It serves two
        # questions that must agree: which paths the policy refuses (below,
        # AG-021) and which source this engine cannot judge (further down).
        # Kept *after* ``_resolve_coverage`` on purpose: that is what turns a
        # missing or contradictory ``--diff`` into a usage error (exit 3), and
        # reading the file first let ``FileNotFoundError`` escape as exit 2.
        diff_paths = _diff_paths(args)

        # How every test run executes -- the claims, the mutants and the full
        # suite alike (AG-024, AG-025). One set of choices, recorded once, so
        # the artefact says what the numbers were measured under.
        python = _resolve_python(args.python)
        # ``auto`` decided once, here, so every run and the record agree.
        sandbox_requested = args.sandbox
        args.sandbox, sandbox_note = resolve_sandbox(args.sandbox, python)
        run_env, env_record = _run_environment(args)
        limits = {
            "timeout_seconds": args.timeout,
            "cpu_seconds": args.cpu_seconds,
            "mem_bytes": args.memory,
        }
        if args.require_network_isolation and os.environ.get(
            "ADVERSARY_NETWORK_ISOLATED"
        ) != "1":
            # Fail fast instead of letting the first run_test raise halfway
            # through the measurements -- and before triage, which sends the
            # diff over the network (3.0.18: it ran first).
            raise ValueError(
                "--require-network-isolation was given but ADVERSARY_NETWORK_ISOLATED "
                "is not '1'; run inside an outer sandbox that has isolated the network"
            )

        triage_record: Optional[Dict[str, Any]] = None
        if args.triage == "jev":
            triage_record = _run_triage(args)

        execution: Dict[str, Any] = {
            "python": python,
            "timeout_seconds": args.timeout,
            "cpu_seconds": args.cpu_seconds,
            "memory_bytes": args.memory,
            "full_suite_timeout_seconds": args.full_suite_timeout,
            "full_suite_cpu_seconds": args.full_suite_cpu_seconds,
            "full_suite_memory_bytes": args.full_suite_memory,
            # Why both may be null without a flag: no address-space limit is
            # the default on Android (#4).
            "android": _on_android(),
            "sandbox": args.sandbox,
            "sandbox_requested": sandbox_requested,
            # Why ``auto`` came to no sandbox, when it did: not hidden.
            "sandbox_note": sandbox_note or None,
            # Whether the two sides of each check overlapped: it changes how
            # likely a wall-clock limit is to fire, so it belongs with them.
            "serial_sides": args.serial_sides,
            **env_record,
            "test_support": list(args.test_support),
            "triage": triage_record,
        }

        discovery: Optional[Dict[str, Any]] = None
        if args.discover_claims:
            found, discovery = discover_claims(
                Path(args.diff).read_text(encoding="utf-8", errors="replace"),
                json.loads(Path(args.coverage_json).read_text(encoding="utf-8")),
                Path(args.baseline),
                Path(args.patch),
                max_claims=args.max_claims,
            )
            named = {(c.test_path, c.test_id) for c in claims}
            added = [node for node in found if node not in named]
            claims.extend(_claim(args, path, test_id) for path, test_id in added)
            discovery["claims_added"] = [f"{path}::{test_id}" for path, test_id in added]

        log = None
        if args.evidence_log:
            from adversary_gate.core.evidence_log import EvidenceLog

            context = {}
            if args.model:
                context["model"] = args.model
            if args.commit:
                context["commit"] = args.commit
            log = EvidenceLog(Path(args.evidence_log), context=context)

        config = GateConfig(
            coverage_floor=args.coverage_floor,
            suite_strength_floor=args.suite_strength_floor,
            serial_sides=args.serial_sides,
        )
        gate = Gate(
            criteria,
            AggressionLevel(args.aggression),
            args.max_rounds,
            config=config,
            evidence_log=log,
        )
        # The interpreter, the environment and the sandbox reach every run
        # through the same mapping; ``command`` only the claims and the full
        # suite, because mutants are judged by pytest on the claims' files.
        run_options = {"sandbox": args.sandbox, "python": python, "env": run_env}
        full_codes: Optional[Sequence[int]] = None
        # ``--test-command`` implies the collateral run uses it too, unless
        # ``--full-suite-command`` overrides. A repository that does not run
        # pytest must not silently lose the collateral-regression check just
        # because it declared how its tests execute.
        full_command = args.full_suite_command or args.test_command
        full_suite_ran = bool(full_command) or bool(args.full_suite_path)
        rewritten_tests = rewritten_test_files(Path(args.baseline), Path(args.patch))
        # The whole suite is judged by the baseline's tests alone whenever the
        # patch touched the tests at all: see :func:`suite_oracle_tree`.
        added_tests = added_test_files(Path(args.baseline), Path(args.patch))
        suite_oracle_files = [*rewritten_tests, *added_tests]
        suite_oracle_record = (rewritten_tests, added_tests) if full_suite_ran else ((), ())
        oracle_full_code: Optional[int] = None
        suite_unsettled: Optional[str] = None
        suite_skips: Optional[str] = None
        suite_gone: Optional[str] = None
        # A suite red on both sides, compared test by test (4.1.0).
        suite_compared: Optional[Dict[str, List[str]]] = None

        # The suite runs under its own limits (AG-033): the per-test ones killed
        # it on both sides (time) or made pytest die with MemoryError (address
        # space) on any suite of real size.
        full_limits = {
            **limits,
            "timeout_seconds": args.full_suite_timeout,
            "cpu_seconds": args.full_suite_cpu_seconds,
            "mem_bytes": args.full_suite_memory,
        }

        def _full_run(directory: Path) -> SandboxResult:
            if full_command:
                return run_test(
                    directory,
                    "",
                    "",
                    command=full_command,
                    require_network_isolation=args.require_network_isolation,
                    **run_options,
                    **full_limits,
                )
            # The failures and errors too, compared test by test (4.1.0).
            # ``--maxfail=0`` comes after the project's options and undoes its
            # ``-x``: a suite that stopped at a failure the baseline already
            # had never ran the test the patch broke. Written here, not as a
            # constant another module imports: deleting that broke the import,
            # and no test could run against it.
            return run_test(
                directory,
                args.full_suite_path,
                "",
                pytest_args=("-rsxfE", "--maxfail=0"),
                require_network_isolation=args.require_network_isolation,
                **run_options,
                **full_limits,
            )

        # Where the tests skipped, read from the run the count comes from.
        # A rewritten test runs in the baseline's version on both sides, so
        # its lines match; the other files the patch changed do not (4.0.0).
        moved = frozenset(diff_paths or ()) - frozenset(rewritten_tests)

        def _sites(stdout: str) -> Optional[Dict[str, int]]:
            return skip_sites(stdout, _skipped(stdout), moved)

        # The full suite does not depend on anything the claims or the mutants
        # find, so it runs alongside them (unless --serial-sides): on its own
        # copy of the patch, taken before any claim runs, so a test that
        # writes into its repository cannot meet another run doing the same.
        # The copy keeps ``.git``: a suite that asks git about itself must not
        # fail here and pass on the baseline below, which would read as a
        # collateral regression. What the overlap can change is a wall-clock
        # limit firing; the mutants account for that (``alongside``), the
        # suite reports it (next_steps suggests --serial-sides).
        suite_future: Optional[Future] = None

        def _collected(directory: Path, targets: Optional[List[str]] = None) -> Optional[FrozenSet[str]]:
            """The ids pytest collects on the suite's path in ``directory``, or ``None``.

            Asked of pytest under ``--full-suite-command`` too: a tree pytest
            cannot collect gives ``None`` on the baseline, and nothing is compared.
            """
            # ``targets``, the rewritten tests, take the place of the suite's path.
            listed = run_test(
                directory, args.full_suite_path, "", targets=targets, pytest_args=COLLECT_ARGS,
                require_network_isolation=args.require_network_isolation,
                **run_options, **full_limits,
            )
            return collected_ids(listed.stdout)

        # The third value is the output of the baseline's suite on the patch's
        # code, which the skips are read from, and the fourth the ids it
        # collected there: the oracle run when the patch touched the tests,
        # the patch's own run when it did not. Either way the same tests the
        # baseline runs, so the two compare. The fifth is the run of the
        # patch's own tests when that is another run, for a suite red on both
        # sides compared test by test (4.1.0): a test the patch added fails
        # there too.
        def _patch_suite(
            patch_dir: Path, oracle_tree: Optional[Path]
        ) -> Tuple[SandboxResult, Optional[int], str, Optional[FrozenSet[str]], Optional[SandboxResult]]:
            if oracle_tree is None:
                alone = _full_run(patch_dir)
                return alone, None, alone.stdout, _collected(patch_dir), None
            patch_run, oracle_run = gate.pair(
                lambda: _full_run(patch_dir), lambda: _full_run(oracle_tree)
            )
            ids = _collected(oracle_tree)
            if patch_run.exit_code == PYTEST_OK and oracle_run.exit_code != PYTEST_OK:
                return oracle_run, oracle_run.exit_code, oracle_run.stdout, ids, patch_run
            return patch_run, oracle_run.exit_code, oracle_run.stdout, ids, patch_run

        if full_suite_ran and not args.serial_sides:
            suite_scratch = tempfile.TemporaryDirectory(prefix="adversary-suite-")
            background.append(suite_scratch)
            scratch = Path(suite_scratch.name)
            patch_copy = scratch / "patch"
            shutil.copytree(
                Path(args.patch), patch_copy, symlinks=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
            )
            oracle_tree = (
                suite_oracle_tree(Path(args.baseline), Path(args.patch), scratch / "oracle")
                if suite_oracle_files else None
            )
            suite_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="adversary-suite")
            background.append(suite_pool)
            suite_future = suite_pool.submit(_patch_suite, patch_copy, oracle_tree)
        execution["full_suite_alongside"] = suite_future is not None
        # One mutant at a time unless the operator asks (AG-043): 2.14.0 ran
        # half the CPUs' worth at once, and a run a neighbour made fail
        # counted as a kill. --serial-sides means one, whatever was asked.
        execution["mutation_workers"] = 1 if args.serial_sides else args.mutation_workers

        # Which files of each tree are tests, read once for all the claims (F-004).
        scans: Dict[str, Any] = {}
        # The claims run in copies of the trees (3.0.18). They ran in the trees
        # every later measurement reads -- mutation, its oracle, the serial
        # suite -- and a claim that rewrote the patch's source had the rest of
        # the gate measure other code: the source put back to the baseline's
        # bytes read as "no source changed" and reached MERGE.
        claims_scratch = tempfile.TemporaryDirectory(prefix="adversary-claims-")
        background.append(claims_scratch)
        claim_trees = {side: Path(claims_scratch.name) / side for side in ("baseline", "patch")}
        for side, source in (("baseline", args.baseline), ("patch", args.patch)):
            shutil.copytree(Path(source), claim_trees[side], symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"))
        verdicts: List[GateVerdict] = [
            gate.verify_claim(
                claim,
                claim_trees["baseline"],
                claim_trees["patch"],
                # ``--changed-path`` used to be the *only* input to the path
                # policy, and the Action never passes it -- so the protection for
                # conftest.py, pytest config and the like existed and was never
                # asked about a real patch (AG-021). The diff is the authoritative
                # statement of what changed; it is unioned, not substituted.
                changed_paths=sorted({*args.changed_path, *(diff_paths or [])}),
                require_network_isolation=args.require_network_isolation,
                # How each side is executed: an arbitrary command when the
                # repository is not pytest, and/or wrapped in bwrap when the patch
                # is not trusted. Both used to be impossible without forking.
                run_kwargs={"command": args.test_command, **run_options},
                # A whole test file is a suite, not a test (AG-036).
                file_limits={
                    "timeout_seconds": args.full_suite_timeout,
                    "cpu_seconds": args.full_suite_cpu_seconds,
                    "mem_bytes": args.full_suite_memory,
                },
                scans=scans,
                **limits,
            )
            for claim in claims
        ]
        # A claim a time or CPU limit stopped while other runs shared the
        # machine -- the other side, or the full suite beside the claims --
        # runs once more, alone (4.1.0, pylint-6903: the same work costs more
        # CPU time under load). Both attempts are recorded; stopped by a limit
        # again, it stays unverified. Once, never in a loop.
        # (--serial-sides runs neither the sides nor the suite beside the claims.)
        retry = [i for i, v in enumerate(verdicts) if _stopped_by_a_limit(v)] if not args.serial_sides else []
        if retry:
            if suite_future is not None:
                with contextlib.suppress(Exception):  # raised again where it is read
                    suite_future.result()
            alone = Gate(criteria, AggressionLevel(args.aggression), args.max_rounds,
                         config=dataclasses.replace(config, serial_sides=True), evidence_log=log)
            reruns = []
            for i in retry:
                first = verdicts[i]
                again = alone.verify_claim(
                    first.claim, claim_trees["baseline"], claim_trees["patch"],
                    changed_paths=sorted({*args.changed_path, *(diff_paths or [])}),
                    require_network_isolation=args.require_network_isolation,
                    run_kwargs={"command": args.test_command, **run_options},
                    file_limits={
                        "timeout_seconds": args.full_suite_timeout,
                        "cpu_seconds": args.full_suite_cpu_seconds,
                        "mem_bytes": args.full_suite_memory,
                    },
                    scans=scans,
                    **limits,
                )
                # The patch side stopped under load and passed alone: the
                # second run is a diagnosis, not a second chance. The first
                # stop stands; the operator decides on --serial-sides or a
                # higher limit, which the policy records. A baseline side that
                # stopped gives the patch no chance it did not have.
                patch_stopped = bool(_LIMIT_CODES & set(_limit_codes(first)["patch"]))
                if patch_stopped and again.outcome is not Outcome.REFUTED:
                    first.reason += (
                        f". The patch side was stopped at a time or CPU limit while other runs "
                        f"shared the machine; run again alone, the claim was "
                        f"{again.outcome.value}: the result depends on the load, so it is not a "
                        "pass. Rerun with --serial-sides or a higher limit"
                    )
                else:
                    verdicts[i] = again
                reruns.append({"test": f"{first.claim.test_path}::{first.claim.test_id}",
                               "first": _limit_codes(first), "alone": _limit_codes(again),
                               "outcome_alone": again.outcome.value,
                               "kept": "first" if verdicts[i] is first else "alone"})
            execution["claims_rerun_alone"] = reruns
        all_verified = bool(verdicts) and all(v.outcome is Outcome.VERIFIED for v in verdicts)
        # The evidence log can sit inside a tree (the Action's default,
        # ``evidence.jsonl``, is in the workspace it judges as the patch), and
        # the gate appends to it while the claims run: that is not a rewrite.
        own_files = log.files() if log is not None else []
        claims_rewrote = sorted(
            f"{side}/{rel}" for side, source in (("baseline", args.baseline), ("patch", args.patch))
            for rel in _changed_in_copy(Path(source), claim_trees[side], ignore=own_files)
        )
        execution["claims_rewrote"] = claims_rewrote

        # ------------------------------------------------------------------
        # Patch-level measurements. Both used to be parameters that defaulted
        # to "fine" and were never assigned anything else, so the two gates in
        # ``decide`` that consume them were unreachable. They are computed
        # here, from execution, and recorded -- a strength value that never
        # reaches the evidence artefact cannot be audited either.
        # ------------------------------------------------------------------
        started = time.monotonic()
        strength: Optional[float] = None
        strength_judged: Optional[float] = None
        strength_unverified = False
        mutation_detail: Dict[str, Any]

        # The diff's paths (resolved above) are asked of the directory scan's
        # question too: "the patch changed source we cannot judge" does not
        # become false when somebody turns mutation off.
        changed_paths = diff_paths

        # Each claim's test file judges the mutants; a mutant dies when any of
        # them fails. One file keeps the single-claim invocation unchanged.
        test_files = sorted({claim.test_path for claim in claims})

        if args.mutation_max <= 0 or not claims:
            # ``--mutation-max 0`` is the documented escape hatch for the
            # strength *measurement*, the same way ``--coverage-floor 0`` is
            # for coverage -- so ``suite_strength`` stays ``None`` and no
            # score is demanded. What it must NOT switch off is the AG-012
            # guard: the check that source exists outside this engine lived
            # only inside the branch below, so passing 0 produced an artefact
            # with no ``changed_files``/``foreign_changed_files`` keys and let
            # a patch touching only ``calculator.cpp`` reach MERGE.
            mutation_detail = {
                "measured": False,
                "reason": (
                    "disabled (--mutation-max 0); what changed below is "
                    "still measured, the mutation score is not"
                    if args.mutation_max <= 0
                    else "no claim to measure the mutants against"
                ),
                **classify_changes(Path(args.baseline), Path(args.patch), changed_paths),
                "mutants": [],
                "survivors": [],
                "mutants_counted": 0,
                "stillborn": 0,
                "census": {"exact": False, "why_not": "no mutation run"},
                "reference_run": None,
            }
            if all_verified and (
                mutation_detail["foreign_changed_files"]
                or mutation_detail["deleted_files"]
            ):
                # There was source to judge and this engine cannot break it --
                # either because it is not Python, or because the patch deleted
                # it and there are no lines left to mutate. Both hold no matter
                # how many mutants we were allowed.
                strength_unverified = True
        else:
            # Each claim's mutants run against the copy of its test file that
            # judged it: a claim the verdict read from the baseline (the patch
            # rewrote its file) runs in the oracle tree, not in the patch's.
            node = lambda c: f"{c.test_path}::{c.test_id}" if c.test_id else c.test_path  # noqa: E731
            by_baseline = sorted({node(v.claim) for v in verdicts if v.oracle == "baseline"})
            oracle_scratch = (tempfile.TemporaryDirectory(prefix="adversary-mutant-oracle-")
                              if by_baseline else None)
            if oracle_scratch is not None:
                background.append(oracle_scratch)
            strength_obj, mutation_detail = measure_mutation_score(
                Path(args.baseline),
                Path(args.patch),
                test_files[0],
                test_id="",
                oracle_dir=(transplant_tree(Path(args.baseline), Path(args.patch), Path(oracle_scratch.name))
                            if oracle_scratch is not None else None),
                oracle_targets=by_baseline,
                max_mutants=args.mutation_max,
                confidence=args.strength_confidence,
                changed_paths=changed_paths,
                # The claims' node ids, never their whole files (AG-039): a
                # whole file ran every test in it on every mutant, so one test
                # outside the claims failing anyway counted every mutant as
                # killed, and a 25 s file under the per-test limits made every
                # mutant stillborn. Fewer tests per mutant can only lower the
                # score -- the fail-closed direction.
                targets=sorted({node(claim) for claim in claims} - set(by_baseline)),
                run_kwargs=run_options,
                census_min=max(0, args.census_min_mutants),
                mutate_constants=args.mutate_constants,
                diff_rows=_diff_rows(args),
                alongside=suite_future,
                parallel=execution["mutation_workers"],
                **limits,
            )
            if strength_obj.is_measured:
                # A measured score covers exactly the Python files it mutated
                # -- never the whole patch. Whether it is allowed to stand is
                # decided just below.
                strength = strength_obj.mutation_score
                # What the floor judges: the lower bound, not the ratio.
                strength_judged = strength_obj.lower

            if all_verified:
                if (
                    mutation_detail.get("foreign_changed_files")
                    or mutation_detail.get("deleted_files")
                ):
                    # The patch changed source this engine cannot break, or
                    # removed source nothing can be run against. Even when the
                    # Python half measured cleanly, presenting that number as
                    # the strength of the whole patch would claim more than was
                    # observed -- a mixed Python + C++ patch used to merge with
                    # the C++ never executed (AG-012), and a mixed
                    # modified + deleted patch merged on the score of the file
                    # it modified alone (AG-018): a deleted file has no lines
                    # left to mutate, so it never lowered the one number that
                    # authorised the decision and rode underneath it instead.
                    strength_unverified = True
                elif mutation_detail.get("blind_spots"):
                    # A branch or a line no claim checks (see strength.py): the
                    # ratio may clear the floor, the change as a whole does not.
                    strength_unverified = True
                elif not strength_obj.is_measured and mutation_detail.get("changed_files"):
                    # There was code to judge, every claim executed and came
                    # back VERIFIED, and we still could not produce a score.
                    # That is *unknown*, not strong, so it must not reach
                    # MERGE. When a claim did not verify, its own outcome
                    # already decides and strength would only add noise.
                    strength_unverified = True

        # A patch that changes no source line and rewrites or deletes tests the
        # baseline shipped leaves the mutants nothing to break. The baseline's
        # copies judged it and held, which says nothing about the copies that
        # would land: what those tests check was not measured, so it is not a
        # MERGE (3.0.18). A patch that only adds tests is unaffected.
        bent_tests = [rel for rel in rewritten_tests
                      if not (_only_appends_tests(Path(args.baseline), Path(args.patch), rel)
                              or only_adds_tests(Path(args.baseline), Path(args.patch), rel))]
        # A test module the product imports is judged as source and is in none
        # of the lists above: an edit to it goes to a person too, appends
        # included, since the product reaches what is added (4.0.1). Kept out
        # of ``rewritten_tests``, which leaves out what the product imports.
        bent_tests += changed_product_imported_tests(Path(args.baseline), Path(args.patch))
        if (all_verified and bent_tests and not strength_unverified
                and not mutation_detail.get("changed_files")):
            strength_unverified = True
            mutation_detail["rewritten_tests_unmeasured"] = bent_tests
            shown = ", ".join(bent_tests[:3]) + (
                f" (+{len(bent_tests) - 3} more)" if len(bent_tests) > 3 else "")
            mutation_detail["reason"] = (
                f"the patch changes no source line and rewrote or deleted tests the baseline "
                f"shipped ({shown}): the baseline's copies held, but what the patch's copies "
                "check was not measured; a person reviews the test change"
            )

        if full_suite_ran:
            # Only pay for the baseline run when the patch side actually failed;
            # a passing patch side is not a collateral regression either way.
            # The artefact records ``full_suite_ran`` so a missing
            # ``full_suite_exit_codes`` can be told apart from a clean run --
            # v2.0.1 wrote ``null`` for both, which made "the suite passed" and
            # "the suite never ran" indistinguishable in the evidence.
            # The baseline oracle, for the whole suite: when the patch changed
            # tests the baseline already had, the suite the patch must still
            # pass is the *baseline's*, run against the patch's code. The
            # patch's own copy alone would let a bent test vouch for itself
            # outside the claims, where no claim was looking.
            def _patch_suite_alone() -> Tuple[SandboxResult, Optional[int], str, Optional[FrozenSet[str]], Optional[SandboxResult]]:
                if suite_oracle_files:
                    with tempfile.TemporaryDirectory(prefix="adversary-oracle-") as scratch:
                        tree = suite_oracle_tree(Path(args.baseline), Path(args.patch), Path(scratch))
                        return _patch_suite(Path(args.patch), tree)
                return _patch_suite(Path(args.patch), None)

            if suite_future is not None:
                patch_full, oracle_full_code, skip_output, ids_on_patch, own_run = suite_future.result()
            else:
                patch_full, oracle_full_code, skip_output, ids_on_patch, own_run = _patch_suite_alone()
            skipped_on_patch = _skipped(skip_output)
            # A test the suite no longer collects is neither run nor skipped:
            # defined under ``if hasattr(calc, "scale"):``, or drawn from a
            # parametrize list the patch's code shrank, it was gone and the
            # suite still passed with nothing skipped (4.0.0).
            ids_on_baseline = _collected(Path(args.baseline))
            if ids_on_baseline is not None:
                gone = sorted(ids_on_baseline - ids_on_patch) if ids_on_patch is not None else None
                execution["full_suite_collected"] = {
                    "baseline": len(ids_on_baseline),
                    "patch": None if ids_on_patch is None else len(ids_on_patch),
                    "not_collected_on_patch": (gone or [])[:20],
                }
                if gone is None:
                    suite_gone = (
                        "the baseline's tests could be listed on the baseline but not on the "
                        "patch's code, so nothing shows which of them the suite ran there"
                    )
                elif gone:
                    suite_gone = (
                        f"{len(gone)} of the baseline's tests are not collected on the patch's "
                        f"code ({', '.join(gone[:5])}): a test that is not collected checks "
                        "nothing, so nothing shows the patch kept what it checked"
                    )
            if patch_full.exit_code == PYTEST_OK and skipped_on_patch:
                # A suite that passes says nothing for a test it skipped: a
                # test that looks for what the patch removed (``skipif``,
                # ``importorskip``) skips itself and the exit code stays 0.
                # The rewritten-test route has weighed this since 3.0.14; the
                # full suite, the default, never did.
                base_full = _full_run(Path(args.baseline))
                skipped_on_baseline = _skipped(base_full.stdout)
                # Which tests, not only how many (4.0.0): a test that skipped
                # on the baseline and runs on the patch's code made room for
                # another that stopped running, and the counts were equal.
                sites_on_patch, sites_on_baseline = _sites(skip_output), _sites(base_full.stdout)
                more = (
                    skipped_more(sites_on_patch, sites_on_baseline)
                    if sites_on_patch is not None and sites_on_baseline is not None else None
                )
                execution["full_suite_skipped"] = {
                    "patch": skipped_on_patch, "baseline": skipped_on_baseline,
                    "baseline_exit": base_full.exit_code,
                    "skipped_more_at": None if more is None else more[:20],
                }
                # Whatever the baseline's exit: a suite that fails there (the
                # test the patch fixes) still counts its skips, and one that
                # could not run shows no skip the patch could have inherited.
                # Places that add up to both counts: more skipped on the patch
                # means more at some place, so only the count is left below.
                if more:
                    suite_skips = (
                        f"the full suite passes on the patch, but the baseline's tests skip "
                        f"{skipped_on_patch} on the patch's code and {skipped_on_baseline} on the "
                        f"baseline (exit {base_full.exit_code} there), and more on the patch's "
                        f"code at {len(more)} place(s) ({', '.join(more[:5])}): a test outside "
                        "the claims stopped running, so nothing shows the patch kept what it "
                        "checked"
                    )
                elif skipped_on_patch > skipped_on_baseline:
                    suite_skips = (
                        f"the full suite passes on the patch, but the baseline's tests skip "
                        f"{skipped_on_patch} on the patch's code and {skipped_on_baseline} on the "
                        f"baseline (exit {base_full.exit_code} there): a test outside the "
                        "claims stopped running, so nothing shows the patch kept what it "
                        "checked; run pytest -rs on both sides to see which"
                    )
            if patch_full.exit_code != PYTEST_OK:
                base_full = _full_run(Path(args.baseline))
                full_codes = (base_full.exit_code, patch_full.exit_code)
                # The patch side ran alongside the mutants and the baseline
                # alone: a wall-clock limit that fired under that load read as
                # a regression and BLOCKed (3.0.11). It runs again, alone. Still
                # failing is a regression; passing now is a suite that failed
                # once, slow or flaky, which is not a pass either.
                if suite_future is not None and base_full.exit_code == PYTEST_OK:
                    again, again_oracle, _, _, _ = _patch_suite_alone()
                    execution["full_suite_rerun_alone"] = again.exit_code
                    if again.exit_code == PYTEST_OK:
                        full_codes = None
                        oracle_full_code = again_oracle
                        suite_unsettled = (
                            f"the patch's full suite failed (exit {patch_full.exit_code}) while "
                            "it ran alongside the mutants and passed when run again alone: a "
                            "time limit under load, or a flaky test; re-run with --serial-sides"
                        )
                    else:
                        full_codes = (base_full.exit_code, again.exit_code)
                if full_codes in ((2, 2), (3, 3), (4, 4)):
                    execution["full_suite_error"] = _suite_error(base_full)
                # Red on both sides (4.1.0): which tests, not only the exit
                # codes. It was INCONCLUSIVE whatever the patch did, and a
                # project whose suite always has a failing test never got an
                # answer from it. A test that passes on the baseline and fails
                # on the patch's code is a regression, as when the whole suite
                # passed there; one the baseline fails too says nothing. Only
                # when pytest ran the suite here, both sides finished it, and
                # every line of the short summary names a collected test.
                if full_codes == (PYTEST_TESTS_FAILED, PYTEST_TESTS_FAILED) and not full_command:

                    def _again_alone() -> tuple:
                        attempt = _patch_suite_alone()
                        execution["full_suite_rerun_alone"] = attempt[0].exit_code
                        return attempt

                    own_ids: List[Optional[FrozenSet[str]]] = []

                    def _own_ids() -> Optional[FrozenSet[str]]:
                        # The patch's own tests, kept: the reason says when
                        # the list could not be read.
                        found = _collected(Path(args.patch))
                        own_ids.append(found)
                        return found

                    suite_compared, judged_attempt, suite_unsettled = _compare_red_suites(
                        (patch_full, oracle_full_code, skip_output, ids_on_patch, own_run),
                        base_full, ids_on_baseline,
                        patch_ids=_own_ids,
                        again=None if suite_future is None else _again_alone,
                        baseline_again=lambda: _full_run(Path(args.baseline)),
                    )
                    _, oracle_full_code, skip_output, _, _ = judged_attempt
                    if suite_compared is not None:
                        execution["full_suite_compared"] = {
                            "failing_on_baseline": len(suite_compared["failing_on_baseline"]),
                            "failing_on_patch": len(suite_compared["failing_on_patch"]),
                            "new": suite_compared["new"][:20],
                            "flaky": suite_compared["flaky"][:20],
                            "fixed": suite_compared["fixed"][:20],
                        }
                        # As for a suite that passes on the patch: a test that
                        # skips itself there stopped running.
                        suite_skips = _skips_more(skip_output, base_full.stdout,
                                                  _sites(skip_output), _sites(base_full.stdout))
                    elif suite_unsettled:
                        full_codes = None
                    else:
                        # Said, so the reason does not send the user to another
                        # path when the tests could not be named at all.
                        execution["full_suite_not_compared"] = (
                            "pytest's list of the tests could not be read: no count line "
                            "(pytest before 6.2 prints none under --collect-only), a "
                            "collection error, or ids that do not add up to it"
                            if None in (ids_on_baseline, judged_attempt[3], *own_ids) else
                            "a run's failures could not be read test by test: it stopped "
                            "before the end, or a failure names no test pytest collected")
        mutation_seconds = time.monotonic() - started

        # 4.1.0: a changed line is covered when coverage.py says it ran *and*
        # the gate's own probe saw it run while the claims ran on the neutral
        # copy. The report is written from inside the run it describes.
        recount, by_probe, rows = _probed_coverage(mutation_detail, strength_unverified)
        if coverage_source == "computed" and recount:
            args.witnessed = rows
            coverage_ratio, coverage_source, coverage_detail = _resolve_coverage(args)
            coverage_detail["witnessed_by_probe"] = by_probe
        decision = gate.decide(
            verdicts,
            args.rounds_used,
            coverage_ratio,
            suite_strength=strength_judged,
            full_suite_exit_codes=full_codes,
            suite_strength_unverified=strength_unverified,
            full_suite_new_failures=None if suite_compared is None else suite_compared["new"],
        )
        # A change whose only gap is its size meets every check below as a
        # MERGE does (4.1.0): the review a person signs says the rest held, and
        # it was asked for with a test skipped or a configuration file changed
        # beside it, unnamed. It is never a MERGE: see the end of the checks.
        small_change = _small_change_review(
            decision, verdicts, full_codes, args, coverage_ratio=coverage_ratio,
            mutation=mutation_detail, fix_proven=_summary(verdicts, mutation_detail)["fix_proven"],
            unjudged=False, suite_compared=suite_compared)
        if small_change:
            decision = Decision.MERGE
        # Decision 2 (3.0.9): tests that ran a changed line and were cut by
        # --max-claims are judged by nothing when the full suite is off, and
        # the claims that were kept could MERGE without them.
        cut = int((discovery or {}).get("truncated") or 0)
        unjudged_reason = None
        unjudged_flags = ["--max-claims", "--full-suite-path"]
        if decision is Decision.MERGE and cut and not full_suite_ran:
            decision = Decision.INCONCLUSIVE
            unjudged_reason = (
                f"{cut} test(s) that ran a changed line were left out by --max-claims "
                f"({args.max_claims}) and the full suite is off, so nothing judged them; "
                "raise --max-claims or run the full suite"
            )
        if decision is Decision.MERGE and suite_unsettled:
            decision = Decision.INCONCLUSIVE
            unjudged_reason = suite_unsettled
            unjudged_flags = ["--serial-sides", "--full-suite-timeout"]
        # 3.0.15: the patch deleted or changed a baseline test file and the
        # full suite is off. The claims run the baseline's version of their
        # own test only; every other test in those files was judged by
        # nothing, so a patch could break code and delete the test that said
        # so. They run here, the baseline's version on the patch's code.
        unjudged_action = "raise_limit"
        # Every Python file, whatever its name: pytest collects a file named on
        # the command line even when ``python_files`` would not match it, and a
        # helper with no tests in it, ``conftest.py`` and ``__init__.py``
        # included, collects nothing (exit 5).
        rewritten_runnable = [rel for rel in rewritten_tests if rel.endswith(".py")]
        if decision is Decision.MERGE and rewritten_runnable and not full_suite_ran:
            # The claims passed on the patch's code (MERGE), so they stay in on
            # that side: ``--deselect`` matches node ids by prefix, and
            # deselecting ``test_sub`` dropped ``test_sub_below_zero`` with it.
            # On the baseline a claim that proves a fix fails, so there it goes.
            deselected = [*rewritten_runnable]
            for claim in claims:
                deselected += ["--deselect", build_target(claim.test_path, claim.test_id)]
            with tempfile.TemporaryDirectory(prefix="adversary-rewritten-") as scratch:
                # Without the test files the patch added: see suite_oracle_tree.
                tree = suite_oracle_tree(Path(args.baseline), Path(args.patch), Path(scratch))
                ran = run_test(
                    tree, "", targets=rewritten_runnable, pytest_args=SKIP_REPORT_ARGS,
                    require_network_isolation=args.require_network_isolation,
                    **run_options, **full_limits,
                )
                # And which tests they define there, as for the full suite
                # (4.0.0): a test the patch's code no longer defines is neither
                # run nor skipped, and the file's other tests still pass.
                ids_on_patch = _collected(tree, rewritten_runnable)
            ids_on_baseline = _collected(Path(args.baseline), rewritten_runnable)
            on_patch, skipped_on_patch = ran.exit_code, _skipped(ran.stdout)
            sites_on_patch = _sites(ran.stdout)
            on_baseline = skipped_on_baseline = more = None
            # A skip passes nothing (3.0.14): exit 5, or a run that skipped
            # some, is weighed against the baseline. A test that skips itself
            # once the patch drops what it looks for is a test the patch removed.
            if on_patch != PYTEST_OK or skipped_on_patch:
                ran = run_test(
                    Path(args.baseline), "", targets=deselected, pytest_args=SKIP_REPORT_ARGS,
                    require_network_isolation=args.require_network_isolation,
                    **run_options, **full_limits,
                )
                on_baseline, skipped_on_baseline = ran.exit_code, _skipped(ran.stdout)
                sites_on_baseline = _sites(ran.stdout)
                # Where they skipped, as for the full suite (4.0.0).
                if sites_on_patch is not None and sites_on_baseline is not None:
                    more = skipped_more(sites_on_patch, sites_on_baseline)
            execution["rewritten_tests_run"] = {
                "files": rewritten_runnable, "patch": on_patch, "baseline": on_baseline,
                "skipped_on_patch": skipped_on_patch, "skipped_on_baseline": skipped_on_baseline,
                "skipped_more_at": None if more is None else more[:20],
            }
            # Unread on the baseline: nothing to compare, the run decides alone.
            gone: Optional[List[str]] = []
            if ids_on_baseline is not None:
                gone = sorted(ids_on_baseline - ids_on_patch) if ids_on_patch is not None else None
                execution["rewritten_tests_run"].update({
                    "collected_on_baseline": len(ids_on_baseline),
                    "collected_on_patch": None if ids_on_patch is None else len(ids_on_patch),
                    "not_collected_on_patch": (gone or [])[:20],
                })
            settled = (
                on_baseline is None
                or (on_patch == on_baseline == PYTEST_NO_TESTS)
                or (on_patch == PYTEST_OK and (
                    not more if more is not None else skipped_on_patch <= skipped_on_baseline
                ))
            )
            files = ", ".join(rewritten_runnable)
            if on_baseline == PYTEST_OK and on_patch == PYTEST_TESTS_FAILED:
                decision = Decision.BLOCK
                unjudged_action = "see_reason"
                unjudged_flags = ["--full-suite-path"]
                unjudged_reason = (
                    f"the patch deleted or changed {files} and the full suite is off; the "
                    "baseline's version of those tests passes on the baseline and fails on "
                    "the patch's code: a test outside the claims regressed"
                )
            elif not settled:
                decision = Decision.INCONCLUSIVE
                unjudged_reason = (
                    f"the patch deleted or changed {files} and the full suite is off; the "
                    f"baseline's version of those tests did not pass on the patch's code "
                    f"(exit {on_patch}, {skipped_on_patch} skipped; baseline exit "
                    f"{on_baseline}, {skipped_on_baseline} skipped"
                    + (f"; more skip at {', '.join(more[:5])}" if more else "")
                    + "), so nothing shows the patch kept what they checked; run the full suite"
                )
                unjudged_flags = ["--full-suite-path"]
            elif gone != []:
                decision = Decision.INCONCLUSIVE
                unjudged_reason = (
                    f"the patch deleted or changed {files} and the full suite is off; "
                    + ("the baseline's tests in them could be listed on the baseline but not on "
                       "the patch's code, so nothing shows which of them ran there"
                       if gone is None else
                       f"{len(gone)} of the baseline's tests in them are not collected on the "
                       f"patch's code ({', '.join(gone[:5])}): a test that is not collected "
                       "checks nothing, so nothing shows the patch kept what they checked")
                    + "; run the full suite"
                )
                unjudged_flags = ["--full-suite-path"]

        if decision is Decision.MERGE and suite_skips:
            decision = Decision.INCONCLUSIVE
            unjudged_action = "see_reason"
            unjudged_flags = []
            unjudged_reason = suite_skips

        if decision is Decision.MERGE and suite_gone:
            decision = Decision.INCONCLUSIVE
            unjudged_action = "see_reason"
            unjudged_flags = []
            unjudged_reason = suite_gone

        # 4.1.0: a module the patch added under a test path that only a
        # computed name reaches, from a source module the patch changed. It
        # can run as product and was judged as an added test file: nothing.
        if decision is Decision.MERGE and (loaded_only := added_tests_only_a_loader_reaches(
                Path(args.baseline), Path(args.patch))):
            execution["added_tests_only_a_loader_reaches"] = loaded_only[:20]
            decision = Decision.INCONCLUSIVE
            unjudged_action = "human_review_test_edit"
            unjudged_flags = []
            unjudged_reason = (
                f"the patch added {', '.join(loaded_only[:5])} under a test path: it defines no "
                "test and nothing imports it by name, while a source module the patch changed "
                "loads modules by a name built at run time, so it can run as product and "
                "nothing judged it; a person reviews it"
            )

        if decision is Decision.MERGE and claims_rewrote:
            decision = Decision.INCONCLUSIVE
            unjudged_action = "see_reason"
            unjudged_flags = []
            unjudged_reason = (
                f"the claims' runs changed or removed {', '.join(claims_rewrote[:5])}"
                + (f" (+{len(claims_rewrote) - 5} more)" if len(claims_rewrote) > 5 else "")
                + ": a test that rewrites the tree it is judged in makes its own passing "
                "say nothing about the code as shipped; review those tests"
            )

        # Files no test run shows the effect of (4.0.0): the dependencies the
        # tests did not install, a hook, CI, editor settings, who reviews.
        # Named in the answer whatever it is; a MERGE goes to a person.
        elsewhere = changed_outside_tests(Path(args.baseline), Path(args.patch))
        if elsewhere:
            mutation_detail["changed_outside_tests"] = elsewhere
        if decision is Decision.MERGE and elsewhere:
            decision = Decision.INCONCLUSIVE
            unjudged_action = "see_reason"
            unjudged_flags = []
            unjudged_reason = (
                f"every claim held, but the patch changes files that act outside the tests "
                f"({', '.join(elsewhere[:3])}"
                + (f" (+{len(elsewhere) - 3} more)" if len(elsewhere) > 3 else "")
                + "): dependencies, hooks, CI, editor settings and review rules run or apply "
                "later, where no test measured them; a person reviews them"
            )

        # 4.1.0: a configuration or data file the ratio counts and no test can
        # be shown to read. It is not executed as Python, so it never has a
        # covered line; a minority of them was diluted by the floor, and a
        # wrong value in one merged beside well-tested code. A person reviews
        # it, until something can witness that a test read the file.
        # After the files that act outside the tests, whose reason names more.
        if decision is Decision.MERGE and (unmeasured := sorted(
                name for name in {*_uncovered(args), *_emptied(args)} if not name.endswith(".py"))):
            execution["unmeasured_changed_files"] = unmeasured[:20]
            decision = Decision.INCONCLUSIVE
            unjudged_action = "see_reason"
            unjudged_flags = []
            unjudged_reason = (
                f"{', '.join(unmeasured[:5])} changed and no test can be shown to read it: "
                "configuration or data is not executed as Python, so diff coverage has no line "
                "of it to measure, and a change there can alter behaviour unmeasured; a person "
                "reviews it"
            )

        # The same when the patch also changes source (4.0.0): the mutants
        # break the source, never the tests the patch rewrote, so what those
        # copies check was still not measured. Last, so a reason above that
        # names more stays the answer's.
        if decision is Decision.MERGE and bent_tests:
            decision = Decision.INCONCLUSIVE
            mutation_detail["rewritten_tests_unmeasured"] = bent_tests
            unjudged_action = "see_reason"
            unjudged_flags = []
            unjudged_reason = (
                f"every claim held, but the patch rewrote or deleted tests the baseline shipped "
                f"({', '.join(bent_tests[:3])}"
                + (f" (+{len(bent_tests) - 3} more)" if len(bent_tests) > 3 else "")
                + "): the baseline's copies held on the patch's code, but what the patch's "
                "copies check was not measured; a person reviews the test change (a new test that "
                "leaves the others as they were needs no such review)"
            )
        if small_change and decision is Decision.MERGE:
            decision = Decision.INCONCLUSIVE
        elif small_change:
            small_change = None

        policy = _policy(args)
        policy_sha256 = hashlib.sha256(
            json.dumps(policy, sort_keys=True, default=str).encode("utf-8")).hexdigest()
        summary = _summary(verdicts, mutation_detail)
        if log is not None:
            log.append_decision(
                decision.value,
                args.rounds_used,
                coverage_ratio,
                {
                    **summary,
                    # Where the coverage number came from, next to the number:
                    # a ratio with no provenance is exactly the artefact AG-002
                    # was about.
                    "diff_coverage_source": coverage_source,
                    "diff_coverage": coverage_detail,
                    # The floor only ever receives a real measurement, so a
                    # reader can tell "strong" from "not measured" from "weak".
                    "suite_strength": strength,
                    "suite_strength_unverified": strength_unverified,
                    "suite_strength_floor": args.suite_strength_floor,
                    "suite_strength_lower": strength_judged,
                    "suite_strength_confidence": args.strength_confidence,
                    "mutation": mutation_detail,
                    "full_suite_ran": full_suite_ran,
                    "full_suite_exit_codes": list(full_codes) if full_codes else None,
                    "full_suite_oracle": _full_oracle(*suite_oracle_record, oracle_full_code),
                    "execution": execution,
                    "discovery": discovery,
                    "coverage_floor": args.coverage_floor,
                    "gate_version": __version__,
                    "policy": policy,
                    "policy_sha256": policy_sha256,
                },
            )

        # The top-level fields describe the verdict that explains the decision
        # (the first REFUTED, else the first UNVERIFIED), so a reader of one
        # claim's output sees the same keys as before; ``claims`` has them all.
        decisive = _decisive(verdicts)
        reason = unjudged_reason or _reason(
            decision, verdicts, decisive, full_codes, args,
            coverage_ratio=coverage_ratio, strength_judged=strength_judged,
            strength_unverified=strength_unverified, mutation=mutation_detail,
            suite_compared=suite_compared, not_compared=execution.get("full_suite_not_compared"),
            suite_error=execution.get("full_suite_error", ""),
        )
        weakened = _weakened(args)
        if decision is Decision.MERGE and weakened:
            reason += "; under weaker rules than the default: " + ", ".join(weakened)
        unnoticed = (mutation_detail or {}).get("unnoticed_lines")
        if decision is Decision.MERGE and unnoticed:
            reason += f"; no claim tells these changed lines from the old ones: {_first_few(unnoticed)}"
        written = (mutation_detail or {}).get("written_answers")
        if decision is Decision.MERGE and written:
            reason += (f"; the answer to a value the claims ask for is written in the code ({_first_few(written)}): "
                       "if it stands for a rule, ask for another value")
        true_before = ["::".join(filter(None, (v.claim.test_path, v.claim.test_id)))
                       for v in verdicts if v.true_before]
        if decision is Decision.MERGE and true_before and summary["fix_proven"]:
            # With no fix proven the reason says so already.
            reason += (f"; {len(true_before)} new test(s) pass on the old code too: {_first_few(true_before)}. "
                       "Expected of one that guards what must not change; wrong for one meant to show the "
                       "change, or copied from a bug. The gate cannot tell which: ask its author")
        steps = _next_steps(decision, verdicts, full_codes, args,
                            coverage_ratio=coverage_ratio, mutation=mutation_detail,
                            suite_compared=suite_compared,
                            suite_error=execution.get("full_suite_error", ""))
        if not steps and decision is Decision.INCONCLUSIVE and not unjudged_reason:
            # Nothing else to name: the answer's own reason, said once.
            steps = [{"action": "see_reason", "why": reason}]
        payload: Dict[str, Any] = {
            "classification": decisive.classification.value if decisive else None,
            "outcome": decisive.outcome.value if decisive else None,
            "decision": decision.value,
            "reason": reason,
            "next_steps": steps + ([{"action": unjudged_action, "flags": unjudged_flags,
                                     "why": unjudged_reason}] if unjudged_reason else []),
            "duration_seconds": round(sum(v.duration_seconds for v in verdicts), 6),
            "claims_total": summary["claims_total"],
            "claims_fixed": summary["claims_fixed"],
            "fix_proven": summary["fix_proven"],
            "new_tests_true_before": true_before,
            "human_review": small_change,
            "claims": [_verdict_record(v) for v in verdicts],
            # None means "not measured", never "perfect".
            "suite_strength": strength,
            "suite_strength_unverified": strength_unverified,
            "suite_strength_floor": args.suite_strength_floor,
            "suite_strength_lower": strength_judged,
            "suite_strength_confidence": args.strength_confidence,
            "suite_strength_shortfall": _strength_shortfall(mutation_detail, strength_judged, args),
            "mutation": mutation_detail,
            "diff_coverage_ratio": coverage_ratio,
            "diff_coverage_source": coverage_source,
            "diff_coverage": coverage_detail,
            "full_suite_ran": full_suite_ran,
            "full_suite_oracle": _full_oracle(*suite_oracle_record, oracle_full_code),
            "measurement_seconds": round(mutation_seconds, 6),
            "execution": execution,
            # Under which rules: every deciding option, and one hash of them.
            "coverage_floor": args.coverage_floor,
            "gate_version": __version__,
            "policy": policy,
            "policy_sha256": policy_sha256,
            "weakened_rules": weakened,
        }
        if discovery is not None:
            payload["discovery"] = discovery
        if full_codes is not None:
            payload["full_suite_exit_codes"] = list(full_codes)
        if decisive is not None and decisive.outcome_run is not None:
            payload["evidence"] = _run_record(decisive)
        print(json.dumps(payload, indent=2, default=str))

        if args.report and log is not None:
            # After the decision is printed nothing may change its exit code:
            # a report that raised turned a printed BLOCK or MERGE into a usage
            # error (3.0.8). The report is an extra; its failure is said, not obeyed.
            try:
                report = format_report(compute_metrics(log.read_all()))
            except Exception as exc:  # noqa: BLE001 -- any failure here is the report's
                print(f"warning: the --report could not be built: {exc}", file=sys.stderr)
            else:
                print(file=sys.stderr)
                print(report, file=sys.stderr)

        return DECISION_EXIT[decision]

    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as exc:
        print(f"uncaught error: {exc}", file=sys.stderr)
        return EXIT_INCONCLUSIVE
    finally:
        # The pool before the directory its runs are using.
        for item in reversed(background):
            if isinstance(item, ThreadPoolExecutor):
                item.shutdown(wait=True, cancel_futures=True)
            else:
                item.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
