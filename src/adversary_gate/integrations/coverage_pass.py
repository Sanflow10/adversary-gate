# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""The Action's coverage pass, run inside the gate's execution boundary.

``base-sha`` mode measures coverage by running the patch's tests before the
gate starts. Until 3.0.7 the Action ran ``coverage-command`` as a bare
``bash -c`` in the job: the job's whole environment, outside ``sandbox:
bwrap``, able to write anywhere the runner can -- the baseline the oracle
reads and the gate's own install among it. It now goes through
:func:`adversary_gate.sandbox.runner.run_test`, as the MCP's pass does: the
same sandbox, the same minimal environment plus ``pass-env``/``env``, and one
writable directory outside the repository, the one the report goes into.

This bounds the run; it does not make the report unforgeable. The patch's
code runs inside coverage.py's process, as it must for coverage to be
measured at all.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from adversary_gate.cli import _run_environment
from adversary_gate.sandbox.runner import resolve_sandbox, run_test

#: As in the MCP's pass: a whole suite's data file outgrows the per-test 16 MiB.
_FILE_BYTES = 4 * 1024 * 1024 * 1024

#: Never walked: the evidence was taken from it before the pass.
_WALK_SKIP = frozenset({".git"})
#: Rewritten by pytest itself and never read by the gate's runs: bytecode comes
#: from the gate's own cache, and every copy of a tree skips ``.pytest_cache``.
#: Not ``.mypy_cache`` or ``.ruff_cache``: the copies keep them, and a file a
#: test wrote there reached the gate's runs and MERGE (4.0.0).
_SCRATCH_DIRS = frozenset({"__pycache__", ".pytest_cache"})
#: A new file with one of these names can change what the gate's runs do.
_JUDGED_SUFFIXES = (".py", ".pth", ".cfg", ".ini", ".toml")


def _snapshot(repo: Path) -> Dict[str, str]:
    # The pass runs the patch's tests in the tree the gate then judges as the
    # patch (3.0.18): a test that rewrote a file there made the gate judge
    # bytes no commit holds. Every file and its hash, before and after.
    files: Dict[str, str] = {}
    for top, dirs, names in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in _WALK_SKIP]
        # A link to a directory is listed with the directories and never
        # walked into: recorded as a link, or a new ``golden -> elsewhere``
        # would bring in files no snapshot saw.
        names = names + [d for d in dirs if Path(top, d).is_symlink()]
        for name in names:
            path = Path(top, name)
            rel = path.relative_to(repo).as_posix()
            if path.is_symlink():
                files[rel] = "link:" + os.readlink(path)
            elif path.is_file():
                files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def _rewritten(before: Dict[str, str], after: Dict[str, str]) -> List[str]:
    changed = [rel for rel, digest in before.items() if after.get(rel) != digest]
    added = [rel for rel in after if rel not in before and rel.endswith(_JUDGED_SUFFIXES)]
    return sorted(rel for rel in changed + added if not _SCRATCH_DIRS.intersection(rel.split("/")))


def _folders(repo: Path) -> Set[str]:
    # A test can ask whether a folder exists, and no commit holds an empty one.
    found = set()
    for top, dirs, _ in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in _WALK_SKIP]
        found.update(str(Path(top, d)) for d in dirs)
    return found


def _remove_written(repo: Path, before: Dict[str, str], after: Dict[str, str],
                    folders: Set[str]) -> Tuple[List[str], List[str]]:
    """Delete every file the pass created, and every folder not in ``folders``.

    Returns the files, and those of them that could not be deleted.
    """
    # Until 4.0.0 any other new file stayed in place, and the gate's runs
    # read it as part of the patch although no diff names it. The gate
    # judges the tree as it was before the pass.
    written = sorted(rel for rel in after if rel not in before)
    stuck = []
    for rel in written:
        try:
            (repo / rel).unlink()
        except FileNotFoundError:
            pass  # a process the tests started removed it first
        except OSError:
            stuck.append(rel)
    for folder in sorted(_folders(repo) - folders, reverse=True):  # the inner ones first
        with contextlib.suppress(OSError):  # a socket or a pipe left inside: no run reads those
            os.rmdir(folder)
    return written, stuck


def _warn_unsandboxed(why: str) -> None:
    # Say that the patch's tests run with no sandbox, in the job's log too.
    text = (f"the coverage pass runs the patch's tests with no sandbox ({why}): they can "
            "write anything this user can, the gate's install and its evidence included; "
            "trust the decision only for a trusted patch or inside a sandbox of your own")
    print(f"adversary-gate: warning: {text}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=AdversaryGate::{text}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="adversary_gate.integrations.coverage_pass")
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path,
                        help="created empty; the report is written here as coverage.json")
    parser.add_argument("--command", required=True)
    parser.add_argument("--tools-bin", type=Path, default=None)
    parser.add_argument("--readonly", action="append", type=Path, default=[])
    parser.add_argument("--python", default=None)
    parser.add_argument("--sandbox", default="bwrap")  # the gate's own default
    parser.add_argument("--pass-env", action="append", default=[])
    parser.add_argument("--env", action="append", default=[])
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                        help="a variable the pass itself needs (not the project's)")
    # No wall clock by default: the whole suite runs here, as it did before
    # 3.0.7, and the job's own timeout bounds it. 900 s killed a real suite.
    parser.add_argument("--timeout", type=int, default=None)
    parser.add_argument("--require-network-isolation", action="store_true")
    args = parser.parse_args(argv)

    try:
        env, _ = _run_environment(args)
    except ValueError as exc:
        print(f"adversary-gate: {exc}", file=sys.stderr)
        return 3
    out = args.out_dir.resolve()
    if out.is_relative_to(args.repo.resolve()):
        # Everything the pass finds new in the repository is removed, the
        # report with it (4.0.0).
        print(f"adversary-gate: --out-dir must be outside --repo: {out}", file=sys.stderr)
        return 3
    out.mkdir(parents=True, exist_ok=False)
    report = out / "coverage.json"
    for raw in args.set:
        name, _, value = raw.partition("=")
        env[name] = value
    env["COVERAGE_JSON"] = str(report)
    readonly = list(args.readonly)
    if args.tools_bin is not None:
        env["PATH"] = f"{args.tools_bin}:{env.get('PATH', '/usr/bin:/bin')}"
        readonly.append(args.tools_bin.parent)
    try:
        sandbox, why = resolve_sandbox(args.sandbox, args.python)
    except ValueError as exc:
        print(f"adversary-gate: {exc}", file=sys.stderr)
        return 3
    if sandbox == "none":
        _warn_unsandboxed(why or "no sandbox was asked for")
    git_dir = args.repo.resolve() / ".git"
    if git_dir.exists() and not git_dir.is_symlink():
        # The snapshot skips .git, and git runs what its config and hooks
        # name after the pass, outside any sandbox (4.0.0). Only bwrap reads
        # the read-only list.
        readonly.append(git_dir)

    before, folders = _snapshot(args.repo), _folders(args.repo)
    try:
        run = run_test(args.repo, "", command=args.command, sandbox=sandbox,
                       python=args.python, env=env, timeout_seconds=args.timeout,
                       cpu_seconds=None, mem_bytes=None, file_bytes=_FILE_BYTES,
                       open_files=4096, writable=[out], readonly=readonly,
                       require_network_isolation=args.require_network_isolation)
    except (RuntimeError, ValueError) as exc:
        # run_test raises these only before it starts the command, so there
        # is nothing written to remove.
        print(f"adversary-gate: the coverage pass could not run under the policy: {exc}",
              file=sys.stderr)
        return 4
    sys.stdout.write(run.stdout)
    sys.stderr.write(run.stderr)
    after = _snapshot(args.repo)
    written, stuck = _remove_written(args.repo, before, after, folders)
    if written:
        shown = ", ".join(written[:3]) + (f" (+{len(written) - 3} more)" if len(written) > 3 else "")
        print(f"adversary-gate: removed {len(written)} file(s) coverage-command wrote "
              f"into the repository ({shown})", file=sys.stderr)
    if stuck:
        print(f"adversary-gate: could not remove {', '.join(stuck[:3])}"
              f"{f' (+{len(stuck) - 3} more)' if len(stuck) > 3 else ''}, which coverage-command "
              "wrote into the repository: the gate would judge it as part of the patch", file=sys.stderr)
        return 4
    rewritten = _rewritten(before, after)
    if rewritten:
        shown = ", ".join(rewritten[:3]) + (f" (+{len(rewritten) - 3} more)" if len(rewritten) > 3 else "")
        print(f"adversary-gate: coverage-command changed the tree the gate judges ({shown}); "
              "the diff no longer describes it", file=sys.stderr)
        return 4
    if run.timed_out:
        print(f"adversary-gate: coverage-command ran past {args.timeout} s", file=sys.stderr)
        return 4
    if run.exit_code != 0:
        print(f"adversary-gate: coverage-command failed (exit {run.exit_code})", file=sys.stderr)
        return 4
    if not report.is_file() or report.stat().st_size == 0:
        print(f"adversary-gate: coverage-command did not produce a non-empty file at {report}",
              file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
