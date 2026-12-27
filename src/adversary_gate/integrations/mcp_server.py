# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""AdversaryGate as an MCP server, for agents that write code (Hermes, any MCP client).

    pip install "adversary-gate[mcp]"
    adversary-gate-mcp                      # stdio server
    adversary-gate-mcp --print-hermes-skill # the Hermes skill that uses it
    adversary-gate-mcp --print-hermes-config

**The agent says what to judge; the operator says how strictly, and against
what.** Tool arguments name the repository, the claims and which tests the
coverage run collects. Everything that decides the answer comes from the
environment the operator sets in the agent's MCP configuration:

* ``ADVERSARY_GATE_POLICY``   extra CLI flags (``--sandbox bwrap --triage jev``);
* ``ADVERSARY_GATE_BASE_REF`` the baseline (e.g. ``origin/main``). Whoever
  picks the baseline picks the oracle: an agent could commit a rewritten test
  and name that commit. Required since 4.0.0 (below). With the requirement
  turned off, the agent may pass ``base_ref`` (default ``HEAD``), which must be
  the tip of a remote's default branch (``refs/remotes/<remote>/HEAD``) or the
  point where ``HEAD`` left it -- a local commit or another branch is refused,
  nothing runs -- and the answer says
  ``"baseline_chosen_by": "agent"``. Pinning names the baseline; it is
  not a defence against an agent that can write the repository's ``.git``
  (refs, objects, configuration) -- run such an agent where it cannot;
  A pin is a commit id or a remote-tracking ref: a local branch, a tag or
  ``HEAD`` moves when the agent commits or tags, so it is refused unless
  ``ADVERSARY_GATE_ALLOW_LOCAL_PIN=1`` (3.0.18);
* ``ADVERSARY_GATE_REQUIRE_PINNED_BASE`` the pin is mandatory by default
  (4.0.0): with no ``ADVERSARY_GATE_BASE_REF``, ``verify_repo`` answers
  ``inconclusive`` without running anything, instead of letting the agent pick
  its own oracle. ``0`` turns that off, for a server that relies on
  ``base_ref``; an agent that can move ``HEAD`` then still picks;
* ``ADVERSARY_GATE_PYTHON``   the interpreter. Its site-packages are harness
  too -- a plugin installed there runs inside pytest -- so it must be one the
  agent cannot write to.

An agent that could pass ``--coverage-floor 0`` would be grading itself -- the
failure this project exists to catch, one level up.

The gate runs as a subprocess, not in-process: its CLI prints JSON on stdout,
and stdout here is the MCP channel.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from importlib import resources
from pathlib import Path
from typing import Any, Dict, List, Optional

from adversary_gate import __version__
from adversary_gate.integrations.gitevidence import EvidenceError, _git, prepare

#: Flags only the operator may set. A tool call carrying one is refused.
_EVIDENCE_FLAGS = ("--baseline", "--patch", "--diff", "--coverage-json", "--claim",
                   "--discover-claims", "--python", "--evidence-log")
#: ``--python`` is set from ADVERSARY_GATE_PYTHON, not through the policy flags.

EXIT_MEANING = {0: "merge", 1: "block", 2: "inconclusive", 3: "usage error", 4: "environment error"}


def policy_args() -> List[str]:
    """The operator's flags, from ``ADVERSARY_GATE_POLICY``."""
    args = shlex.split(os.environ.get("ADVERSARY_GATE_POLICY", ""))
    # Every flag spelled out. The gate's parser takes ``--sand`` for
    # ``--sandbox``, the checks here read exact names: an abbreviation ran the
    # coverage pass outside the sandbox the gate itself then used (3.0.18).
    from adversary_gate.cli import build_parser
    known = set(build_parser()._option_string_actions)
    short = [a for a in args if a.startswith("--") and a.split("=", 1)[0] not in known]
    if short:
        raise ValueError(f"ADVERSARY_GATE_POLICY: spell out these flags in full: {short}")
    clash = [a for a in args if a.split("=", 1)[0] in _EVIDENCE_FLAGS]
    if clash:
        raise ValueError(f"ADVERSARY_GATE_POLICY may not set evidence flags: {clash}")
    return args


def _boundary(policy: List[str]) -> Dict[str, Any]:
    """The operator's execution boundary, for the coverage pass that runs before the gate.

    The gate reads ``--sandbox`` and ``--require-network-isolation`` from the
    policy itself; the coverage pass runs the same tests earlier and must not
    run them outside what the operator asked for.
    """
    # The gate's own default, so the coverage pass and the gate agree (3.0.18).
    sandbox: Optional[str] = "bwrap"
    for i, arg in enumerate(policy):
        if arg == "--sandbox" and i + 1 < len(policy):
            sandbox = policy[i + 1]
        elif arg.startswith("--sandbox="):
            sandbox = arg.split("=", 1)[1]
    return {"sandbox": sandbox,
            "require_network_isolation": "--require-network-isolation" in policy}


#: ``python -m adversary_gate`` without the working directory on sys.path.
_NO_CWD_MAIN = ("import sys; del sys.path[0]; import runpy; "
                "runpy.run_module('adversary_gate', run_name='__main__', alter_sys=True)")


def _run_gate(argv: List[str], timeout: int) -> Dict[str, Any]:
    src = str(Path(__file__).resolve().parents[2])
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [src, os.environ.get("PYTHONPATH")]))}
    # Not ``-m``: it puts the working directory first on sys.path, and an MCP
    # client starts the server in the checkout the agent writes. A ``json.py``
    # there ran inside the judge (3.0.12). ``-P`` would do, but not on 3.10.
    proc = subprocess.run(
        [sys.executable, "-c", _NO_CWD_MAIN, *argv],
        capture_output=True, text=True, env=env, timeout=timeout,
    )
    try:
        payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    except json.JSONDecodeError:
        payload = None
    return {"exit_code": proc.returncode, "payload": payload, "stderr": proc.stderr[-2000:]}


def _summary(result: Dict[str, Any]) -> Dict[str, Any]:
    payload = result["payload"] or {}
    code = result["exit_code"]
    # Mergeable only when the exit code and the gate's own answer agree. Exit 0
    # with output that did not parse said mergeable with no evidence (3.0.11).
    merged = code == 0 and payload.get("decision") == "merge"
    return {
        "decision": (payload.get("decision") if payload else None)
        or ("inconclusive" if code == 0 else EXIT_MEANING.get(code, "error")),
        "exit_code": code,
        "mergeable": merged,
        "fix_proven": payload.get("fix_proven"),
        "reason": payload.get("reason") or (result["stderr"].strip().splitlines() or [""])[-1],
        "claims": [
            {k: c.get(k) for k in ("test_path", "test_id", "classification", "outcome", "oracle", "reason")}
            for c in payload.get("claims", [])
        ],
        "diff_coverage": payload.get("diff_coverage_ratio"),
        "suite_strength": payload.get("suite_strength"),
        "suite_strength_lower": payload.get("suite_strength_lower"),
        "triage": (payload.get("execution") or {}).get("triage"),
        # Under which rules (3.0.18): the gate's record of every deciding option.
        "policy": payload.get("policy"),
        "policy_sha256": payload.get("policy_sha256"),
        # What would turn this into a MERGE, in actions a coding agent can take:
        # fix_code, cover lines, kill a named mutant, add a *new* test -- never
        # edit a baseline test, a harness file or a floor.
        "next_steps": payload.get("next_steps", []),
        "how_to_read": (
            "merge: every claim executed and cleared the floors -- permission for a "
            "human to look, not to ship. block: something broke; fix the code, not "
            "the tests. inconclusive: something was not measured; say what, do not "
            "call the work done."
        ),
        "artefact": payload,
    }


def verify_repo(
    repo: str,
    base_ref: str = "HEAD",
    claims: Optional[List[str]] = None,
    pytest_args: Optional[List[str]] = None,
    timeout_seconds: int = 3600,
) -> Dict[str, Any]:
    """Judge the working tree of a git repository against a baseline, by running its tests.

    When to call: after changing code in ``repo`` and before reporting the task
    as done. Call ``gate_policy`` first if you need to know the floors or
    whether the baseline is pinned. Python/pytest only; changes in other
    languages come back inconclusive.

    What it does: writes the baseline commit's tree (every file as committed),
    diffs it against the working tree (uncommitted and untracked files
    included), runs the suite under coverage.py, then runs the gate: the
    claims on the baseline and on the patch, the baseline's copy of any test
    the patch rewrote, and mutation testing on the changed lines. Nothing is
    committed or reverted.

    Side effects: the repository's tests execute -- its code runs, so they may
    do whatever they do when you run pytest yourself. The coverage run uses the
    repository as working directory; the gate's own files go to a temporary
    directory that is removed afterwards. It can take minutes. A run longer
    than ``timeout_seconds`` (default 3600: the gate's own full-suite run may
    take 900 alone) returns inconclusive, never a pass, and its
    ``next_steps`` names ``timeout_seconds`` as the limit to raise.

    Arguments: ``repo`` is a path inside the git repository. ``claims`` are
    pytest node ids (``path::test``) to verify; empty -> discovered from the
    tests that executed a changed line. ``pytest_args`` are test paths or node
    ids the coverage run collects (default: the whole suite); options such as
    ``-k`` are refused. ``base_ref`` is used only when the operator did not pin
    ADVERSARY_GATE_BASE_REF and turned the requirement off
    (ADVERSARY_GATE_REQUIRE_PINNED_BASE=0); it must then be a remote's default
    branch or where HEAD left it.

    ``judged_tree`` is the git tree id of the files judged: the commit that
    lands must have it (``git rev-parse <commit>^{tree}``), or it is not what
    was judged -- a line edited, a file added or an amend after the answer.
    It is taken with no .gitattributes applied: a repository whose attributes
    convert line endings or run a filter gets another id for the same files.

    Returns ``decision`` (merge / block / inconclusive), ``mergeable``,
    ``fix_proven``, ``reason``, per-claim results with the oracle used,
    ``diff_coverage``, ``suite_strength``, ``next_steps`` and the full
    artefact. merge permits a human review, not a release; block means fix the
    code, not the tests; inconclusive means something was not measured -- say
    what. ``next_steps`` lists what would earn a MERGE (cover these lines, kill
    this surviving mutant, add a new test, fix the code); do them and call
    again. Test the values beside the one a step names as well: code that answers
    only the case tested earns the same MERGE as the rule it stands for. It never asks you to edit an existing test, a harness file or a
    floor, and doing so does not help: the baseline's tests are the oracle.
    """
    try:
        policy = policy_args()
        interpreter = os.environ.get("ADVERSARY_GATE_PYTHON") or sys.executable
        pinned = os.environ.get("ADVERSARY_GATE_BASE_REF")
        if not pinned and _pin_required():
            return {"decision": "inconclusive", "exit_code": None, "mergeable": False,
                    "reason": "no baseline is pinned: ADVERSARY_GATE_BASE_REF is not set, and a "
                              "baseline the caller chooses is an oracle the caller chooses, so "
                              "nothing was run",
                    "claims": [], "baseline_chosen_by": None,
                    "next_steps": [{"action": "see_reason",
                                    "why": "the operator sets ADVERSARY_GATE_BASE_REF (origin/main, or a "
                                           "commit id) in the server's environment; "
                                           "ADVERSARY_GATE_REQUIRE_PINNED_BASE=0 lets base_ref choose"}]}
        base = base_ref
        # ``@file`` is an option too: pytest 8.2+ reads more arguments from it.
        options = [a for a in (pytest_args or []) if a.startswith(("-", "@"))]
        if options:
            raise ValueError(f"pytest_args takes test paths only, not options: {options}")
        if pinned:
            base, refused = _operator_base(Path(repo), pinned)
            if refused:
                return {"decision": "inconclusive", "exit_code": None, "mergeable": False,
                        "reason": refused, "claims": [], "baseline_chosen_by": "operator",
                        "next_steps": [{"action": "see_reason",
                                        "why": "the operator pins a commit id or a remote-tracking "
                                               "ref (origin/main) in ADVERSARY_GATE_BASE_REF"}]}
        else:
            # The agent's own baseline is its own oracle: with the default
            # "HEAD", a commit that rewrote a test judged the patch by that
            # test. Until 3.0.11 any commit was taken. Now it must already be
            # on a remote-tracking branch, which a local commit is not, and it
            # is resolved once, so the commit checked is the commit judged.
            base, refused = _agent_base(Path(repo), base)
            if refused:
                return {"decision": "inconclusive", "exit_code": None, "mergeable": False,
                        "reason": refused, "claims": [], "baseline_chosen_by": "agent",
                        "next_steps": [{"action": "see_reason",
                                        "why": "pass a base_ref already pushed (origin/main), "
                                               "or have the operator set ADVERSARY_GATE_BASE_REF"}]}
        with tempfile.TemporaryDirectory(prefix="adversary-mcp-") as scratch:
            evidence = prepare(Path(repo), base, Path(scratch), python=interpreter,
                               pytest_args=pytest_args or (), timeout=timeout_seconds,
                               **_boundary(policy))
            argv = [
                "--baseline", str(evidence.baseline), "--patch", str(evidence.patch),
                "--diff", str(evidence.diff), "--coverage-json", str(evidence.coverage),
                "--python", interpreter,
                "--evidence-log", str(Path(scratch) / "evidence.jsonl"),
            ]
            for claim in claims or []:
                argv += ["--claim", claim]
            if not claims:
                argv.append("--discover-claims")
            try:
                summary = _summary(_run_gate(argv + policy, timeout_seconds))
            except subprocess.TimeoutExpired:
                return _too_slow(timeout_seconds)
            summary["untracked_files_judged"] = evidence.untracked
            summary["baseline"] = base
            summary["baseline_sha"] = evidence.baseline_sha
            summary["judged_tree"] = evidence.patch_tree
            summary["baseline_chosen_by"] = "operator" if pinned else "agent"
            summary["baseline_pin"] = _pin_kind(pinned)
            summary["baseline_pin_required"] = _pin_required()
            return summary
    except (EvidenceError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"decision": "inconclusive", "exit_code": None, "mergeable": False,
                "reason": f"the gate could not run: {exc}", "claims": []}


def _agent_base(repo: Path, base: str) -> "tuple[str, str]":
    """``(commit, "")`` for an agent-chosen ``base`` that is a remote's default
    branch or where ``HEAD`` left it, or ``(base, why it is refused)``.

    An agent that can push, write ``.git`` or move ``HEAD`` gets past this, as
    the module docstring says of ``.git`` in general; the pin is what takes
    the choice away.
    """
    commit = _git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").strip()
    if not _git(repo, "for-each-ref", "--format=%(objectname)", "--contains", commit,
                "refs/remotes").split():
        return base, (f"the baseline {base!r} ({commit[:12]}) is on no remote-tracking branch: "
                      "a baseline the agent committed itself is an oracle the agent wrote, so "
                      "nothing was run. Pass a base_ref already pushed (e.g. origin/main), or have "
                      "the operator pin one with ADVERSARY_GATE_BASE_REF")
    # Pushed is not enough: any older commit is pushed too, and so is the tip
    # of a branch left behind, from before a test existed or was tightened
    # (3.0.18, 4.0.0). The base is a remote's default branch, or where HEAD
    # left it: what the patch will be merged into.
    defaults = _git(repo, "for-each-ref", "--format=%(objectname)", "refs/remotes/*/HEAD").split()
    if not defaults:
        return base, ("no remote names its default branch (refs/remotes/<remote>/HEAD; "
                      "`git remote set-head origin --auto` sets it), so there is nothing to check "
                      f"the baseline {base!r} against and nothing was run. Have the operator pin "
                      "one with ADVERSARY_GATE_BASE_REF")
    head = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").strip() \
        if _ref_exists(repo, "HEAD") else ""
    for tip in defaults:
        if commit == tip or (head and commit == _git(repo, "merge-base", head, tip).strip()):
            return commit, ""
    return base, (f"the baseline {base!r} ({commit[:12]}) is neither a remote's default branch "
                  "nor where this branch left it: a pushed commit from before a test existed or "
                  "was tightened would judge the patch, so nothing was run. Pass the default "
                  "branch (e.g. origin/main), or have the operator pin one with "
                  "ADVERSARY_GATE_BASE_REF")


#: A full object id, SHA-1 or SHA-256: names one commit for good.
_HEX_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _operator_base(repo: Path, pinned: str) -> "tuple[str, str]":
    # ``(commit, "")`` for the operator's pin, or ``(pinned, why it is refused)``.
    # A commit id names one commit for good. A name must name exactly one ref,
    # and a remote-tracking one: a local branch, a tag or ``HEAD`` moves when
    # the agent commits or tags, and then the pin names the agent's oracle.
    # Until 3.0.18 any name was taken, so a pin on a local ``main`` was weaker
    # than no pin, whose base must at least be pushed. A local tag or branch
    # named like the remote one (``origin/main``) won git's lookup the same way.
    # ``ADVERSARY_GATE_ALLOW_LOCAL_PIN=1`` takes any name, for a server whose
    # agent cannot write the repository.
    if _HEX_ID.fullmatch(pinned) or _local_pin_allowed():
        return pinned, ""
    named = [ref for ref in dict.fromkeys(
        (pinned, f"refs/{pinned}", f"refs/tags/{pinned}", f"refs/heads/{pinned}",
         f"refs/remotes/{pinned}", f"refs/remotes/{pinned}/HEAD"))
        if ref.startswith("refs/") and _ref_exists(repo, ref)]
    if len(named) == 1 and named[0].startswith("refs/remotes/"):
        commit = _git(repo, "rev-parse", "--verify", "--quiet", f"{named[0]}^{{commit}}").strip()
        if _HEX_ID.fullmatch(commit):
            return commit, ""
    what = ", ".join(named) or "no ref (HEAD, or a name git does not know)"
    return pinned, (f"the operator's pin {pinned!r} names {what}: a pinned baseline must be a "
                    "commit id or exactly one remote-tracking ref, because a local branch, a tag "
                    "or HEAD moves when the agent commits or tags, and then the agent picks the "
                    "oracle. Nothing was run. Pin origin/main or a commit id, or set "
                    "ADVERSARY_GATE_ALLOW_LOCAL_PIN=1 if the agent cannot write this repository")


def _ref_exists(repo: Path, ref: str) -> bool:
    try:
        _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    except EvidenceError:
        return False
    return True


def _local_pin_allowed() -> bool:
    # The operator vouches that the agent cannot move a local ref.
    return os.environ.get("ADVERSARY_GATE_ALLOW_LOCAL_PIN", "").strip().lower() in ("1", "true", "yes")


def _too_slow(timeout_seconds: int) -> Dict[str, Any]:
    """The gate ran past ``timeout_seconds``: nothing is known, so not a pass.

    Until 3.0.4 the default was 900 s, the gate's own limit for one full-suite
    run alone, and the answer carried only the exception's text: an agent had
    no way to tell a slow change from a broken one, or what to change.
    """
    return {
        "decision": "inconclusive", "exit_code": None, "mergeable": False,
        "reason": (f"the gate did not finish within timeout_seconds={timeout_seconds}: "
                   "nothing was measured, so nothing is known about this change"),
        "claims": [],
        "next_steps": [{"action": "raise_limit", "argument": "timeout_seconds",
                        "why": "call verify_repo again with a higher timeout_seconds"}],
    }


def _pin_kind(pinned: Optional[str]) -> str:
    """What the operator's pin holds, for ``gate_policy``: a commit id names one
    commit for good; a ref name names whatever the ref points at when a run starts."""
    if not pinned:
        return "none"
    if _HEX_ID.fullmatch(pinned):
        return "commit id"
    if _local_pin_allowed():
        return "ref name, any kind (ADVERSARY_GATE_ALLOW_LOCAL_PIN): resolved at the start of each run"
    return ("ref name, remote-tracking only (resolved at the start of each run; a commit id "
            "never moves)")


def _pin_required() -> bool:
    """No run without ``ADVERSARY_GATE_BASE_REF`` unless the operator turned that off (4.0.0)."""
    # Only an explicit 0, false or no turns it off: a typo keeps the pin.
    return os.environ.get("ADVERSARY_GATE_REQUIRE_PINNED_BASE", "").strip().lower() not in ("0", "false", "no")


def gate_policy() -> Dict[str, Any]:
    """Show the verification policy this server enforces: floors, baseline, interpreter, and what the caller may set.

    When to call: before ``verify_repo``, to learn whether the baseline is
    pinned by the operator or chosen by you, which interpreter runs the tests,
    and which floors a merge has to clear -- or after an inconclusive or block
    answer, to explain it.

    Read-only and fast: it runs no tests and changes nothing. The policy comes
    from the server's environment (ADVERSARY_GATE_POLICY, _BASE_REF, _PYTHON),
    set by whoever configured the server; no tool can change it.

    Returns ``version``, ``operator_flags``, ``defaults``, ``baseline``,
    ``python`` and ``agent_controls`` (the arguments of ``verify_repo`` you
    decide). An invalid operator policy returns ``error`` instead.
    """
    try:
        policy = policy_args()
    except ValueError as exc:
        return {"error": str(exc)}
    return {
        "version": __version__,
        "operator_flags": policy,
        "defaults": "coverage floor 0.80; strength floor 0.75 on the 80% Wilson lower bound; "
                    "baseline oracle on rewritten tests; fail-closed",
        "baseline": os.environ.get("ADVERSARY_GATE_BASE_REF") or (
            "not pinned: verify_repo runs nothing until the operator sets ADVERSARY_GATE_BASE_REF"
            if _pin_required() else "chosen by the agent (not pinned)"),
        "baseline_pin": _pin_kind(os.environ.get("ADVERSARY_GATE_BASE_REF")),
        "baseline_pin_required": _pin_required(),
        "python": os.environ.get("ADVERSARY_GATE_PYTHON") or sys.executable,
        "agent_controls": ["repo", "claims", "pytest_args (paths only)"]
        + ([] if os.environ.get("ADVERSARY_GATE_BASE_REF") or _pin_required() else ["base_ref"]),
    }


def build_server():
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp >= 2
    except ImportError:  # pragma: no cover - mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server
    instructions = (
        "Call verify_repo before reporting a code change as done. merge: a human may "
        "look; block: fix the code, not the tests; inconclusive: say what was not "
        "measured. Follow next_steps (cover lines, kill a named mutant, add a new "
        "test) and call again; never edit existing tests to get there. Policy, "
        "baseline and interpreter are the operator's (gate_policy)."
    )
    try:
        server = Server("adversary-gate", instructions=instructions, version=__version__)
    except TypeError:  # pragma: no cover - mcp 1.x FastMCP has no version argument
        server = Server("adversary-gate", instructions=instructions)
    _register(server, verify_repo, title="Verify a repository change",
              read_only=False, idempotent=False, open_world=True)
    _register(server, gate_policy, title="Show the gate policy",
              read_only=True, idempotent=True, open_world=False)
    return server


def _register(server, fn, *, title: str, read_only: bool, idempotent: bool,
              open_world: bool) -> None:
    """Behaviour hints for MCP clients. verify_repo is open-world: the
    repository's tests run, and an operator policy may add ``--triage``, which
    sends the diff to a service. Neither tool deletes anything of its own."""
    try:
        from mcp.types import ToolAnnotations
        # camelCase validates on mcp 1.x and 2.x alike.
        annotations = ToolAnnotations.model_validate({
            "title": title, "readOnlyHint": read_only, "destructiveHint": False,
            "idempotentHint": idempotent, "openWorldHint": open_world,
        })
    except Exception:  # pragma: no cover - SDKs without ToolAnnotations
        annotations = None
    # Pass only what this SDK's tool() accepts. Never retry on an error: a
    # registration that fails must fail loudly, not leave the tool out.
    accepted = inspect.signature(server.tool).parameters
    kwargs = {k: v for k, v in (("title", title), ("annotations", annotations))
              if k in accepted and v is not None}
    server.tool(**kwargs)(fn)


def _packaged(name: str) -> str:
    root = resources.files("adversary_gate.integrations")
    return root.joinpath("hermes").joinpath(name).read_text(encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="adversary-gate-mcp", description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--print-hermes-skill", action="store_true", help="print the Hermes SKILL.md")
    parser.add_argument("--print-hermes-config", action="store_true", help="print the config.yaml snippet")
    args = parser.parse_args(argv)
    if args.print_hermes_skill:
        print(_packaged("SKILL.md"), end="")
        return 0
    if args.print_hermes_config:
        print(_packaged("config.example.yaml"), end="")
        return 0
    try:
        server = build_server()
    except ImportError:
        print('adversary-gate-mcp needs the MCP SDK: pip install "adversary-gate[mcp]"', file=sys.stderr)
        return 3
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
