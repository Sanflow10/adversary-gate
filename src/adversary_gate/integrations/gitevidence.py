# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""The three artefacts the gate measures, from a git working tree and a ref.

``scripts/prepare_evidence.sh`` does this for CI, where the patch is a commit
(``base...HEAD``). An agent's patch usually is not: it is whatever the working
tree holds right now, committed or not. So here

* **baseline** is the committed tree of ``<base_ref>``, every file as committed.
  The ref is resolved once to a commit id; the tree is read object by object
  (``ls-tree`` and ``cat-file``) with object substitution switched off, and every
  blob is checked against the id the tree names. No archive, no checkout, so no
  attribute, filter or export rule of the repository can change what is written
  (AG-044, AG-045);
* **patch** is the working tree itself, untracked files included;
* **diff** is ``git diff <base_ref>`` (tracked changes, staged or not) plus a
  new-file hunk for every untracked, non-ignored file -- ``git diff`` alone
  would leave a brand-new module out of the coverage denominator;
* **coverage** is coverage.py run on the working tree with per-test contexts,
  so claims can be discovered. Its data file goes to a scratch directory, never
  into the repository.

Nothing in the working tree is modified, staged or committed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import shlex
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

from adversary_gate.sandbox.runner import run_test
from adversary_gate.verifiers.coverage import validate_diff

#: The coverage data file of a whole suite, with per-test contexts, outgrows the
#: runner's 16 MiB per-file default on a real project.
_COVERAGE_FILE_BYTES = 4 * 1024 * 1024 * 1024


class EvidenceError(RuntimeError):
    """The repository cannot answer: not a git tree, unknown ref, no coverage."""


#: Runs under the project's interpreter, which has coverage.py but not
#: necessarily this package: self-contained on purpose. Writes the subset of
#: ``coverage json --show-contexts`` that the gate reads, for the files and
#: lines the diff names, plus a marker that contexts were recorded at all --
#: without it, a change no test executes would look like a report recorded
#: without per-test contexts.
_EXTRACT = r"""
import json, os, sys
import coverage
data_file, wanted_file, repo, out = sys.argv[1:5]
data = coverage.CoverageData(basename=data_file)
data.read()
wanted = json.load(open(wanted_file, encoding="utf-8"))
by_rel = {os.path.relpath(f, repo).replace(os.sep, "/"): f for f in data.measured_files()}
files = {}
for rel, lines in wanted.items():
    path = by_rel.get(rel)
    if path is None:
        continue
    per_line = data.contexts_by_lineno(path)
    files[rel] = {
        "executed_lines": sorted(data.lines(path) or []),
        "contexts": {str(n): sorted(per_line.get(n, [])) for n in lines if per_line.get(n)},
    }
recorded = any(c for c in data.measured_contexts())
json.dump({"meta": {"format": 3, "show_contexts": True,
                    "adversary_gate_contexts_recorded": recorded,
                    "adversary_gate_extract": "changed lines only"},
           "files": files}, open(out, "w", encoding="utf-8"))
"""


@dataclass
class Evidence:
    baseline: Path
    patch: Path
    diff: Path
    coverage: Optional[Path]
    untracked: List[str]
    #: The commit the baseline was read from, as an object id: what ``base_ref``
    #: resolved to when this run started.
    baseline_sha: str = ""
    #: The git tree id of what was judged (3.1.0): equal to ``<commit>^{tree}``
    #: of a commit that holds exactly these files, so the commit that lands can
    #: be checked against the verdict.
    patch_tree: str = ""


#: Settings every git call of the gate carries. Object substitution
#: (``refs/replace``, grafts) would let the repository answer for a commit with
#: another one's content; the gate reads the objects the ids name.
_GIT_FIXED = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_PAGER": "cat", "GIT_NO_REPLACE_OBJECTS": "1"}
# core.quotepath=false: a path outside ASCII is written as itself, not as
# "b/caf\303\251.py" -- the parser undoes the quoting git still applies to a
# quote, a backslash or a control character (3.0.11).
_GIT_CONFIG = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
               "-c", "core.quotepath=false")


def _git_env(extra: Optional[dict] = None) -> dict:
    return {**os.environ, **(extra or {}), **_GIT_FIXED}


def _git(repo: Path, *args: str, binary: bool = False, env: Optional[dict] = None,
         input: Optional[str] = None):
    proc = subprocess.run(
        ["git", *_GIT_CONFIG, "-C", str(repo), *args],
        input=input,
        capture_output=True,
        text=not binary,
        env=_git_env(env),
    )
    if proc.returncode != 0:
        err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode(errors="replace")
        raise EvidenceError(f"git {' '.join(args)} failed: {err.strip()}")
    return proc.stdout


def _empty_tree(object_format: str) -> str:
    if object_format == "sha256":
        return "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321"
    return "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _attr_source_works(repo: Path) -> bool:
    """``--attr-source`` exists from git 2.40; older git keeps the per-file split."""
    try:
        _git(repo, "--attr-source=" + _empty_tree("sha1"), "version")
        return True
    except EvidenceError:
        return False


def _new_file_hunk(rel: str, path: Path) -> str:
    """An untracked file as ``git diff`` would show it once added.

    A symlink is its target's path, one line, as git stores it: until 3.0.8 it
    was followed, so a link put a file from outside the repository into the
    diff, and a FIFO or device hung the server on read. Anything that is not a
    regular file is left out. Lines end at ``\\n`` only, as in the diff parser.

    Binary is what git calls binary: a NUL in the first 8000 bytes. Until
    3.0.11 a file that was not UTF-8 counted as binary and left the diff, so a
    new ``# coding: latin-1`` module had no line in the coverage ratio and its
    path reached no path check, while the same file tracked was in the diff --
    those are read as bytes and decoded with replacement, and so is this.
    """
    try:
        if path.is_symlink():
            text = os.readlink(path)
        elif not path.is_file():
            return ""
        else:
            data = path.read_bytes()
            if b"\0" in data[:8000]:
                return ""  # binary: nothing line-based to cover
            text = data.decode("utf-8", "replace")
    except OSError:
        return ""  # unreadable
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return ""
    body = "".join(f"+{line}\n" for line in lines)
    mode = "120000" if path.is_symlink() else "100644"
    return f"diff --git a/{rel} b/{rel}\nnew file mode {mode}\n--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@\n{body}"


_MODES = {"100644": 0o644, "100755": 0o755}


def _blob_hasher(object_format: str):
    return hashlib.sha256 if object_format == "sha256" else hashlib.sha1


def _read_blobs(repo: Path, oids: Sequence[str], hasher) -> dict:
    """``{oid: bytes}`` through one ``git cat-file --batch``, each blob checked
    against its own id: the content hashed as git hashes it must give the id
    the tree names."""
    if not oids:
        return {}
    proc = subprocess.Popen(
        ["git", *_GIT_CONFIG, "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_git_env(),
    )

    def feed() -> None:
        try:
            proc.stdin.write("".join(f"{oid}\n" for oid in oids).encode())
        finally:
            proc.stdin.close()

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    blobs: dict = {}
    failed = True
    try:
        for oid in oids:
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[0].decode() != oid or header[1] != b"blob":
                raise EvidenceError(f"git could not read blob {oid}")
            size = int(header[2])
            data = proc.stdout.read(size)
            proc.stdout.read(1)  # the newline that follows each object
            if len(data) != size:
                raise EvidenceError(f"blob {oid} was cut short")
            if hasher(b"blob %d\0" % size + data).hexdigest() != oid:
                raise EvidenceError(f"blob {oid} does not match its own id")
            blobs[oid] = data
        failed = False
    finally:
        if failed:
            proc.kill()
        writer.join()
        proc.stdout.close()
        proc.wait()
    return blobs


def _write_tree(repo: Path, commit: str, dest: Path, object_format: str) -> None:
    """Write the tree of ``commit`` under ``dest``, byte for byte as committed."""
    listing = _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True)
    entries = []
    for record in listing.split(b"\0"):
        if not record:
            continue
        meta, _, raw = record.partition(b"\t")
        mode, kind, oid = meta.decode().split()
        if kind != "blob":
            continue  # submodule commits are not part of the repository's own files
        rel = raw.decode("utf-8", errors="surrogateescape")
        parts = rel.split("/")
        if rel.startswith("/") or ".." in parts or ".git" in (p.lower() for p in parts):
            raise EvidenceError(f"refusing to write {rel!r} from the baseline tree")
        entries.append((mode, oid, rel))
    blobs = _read_blobs(repo, sorted({oid for _, oid, _ in entries}), _blob_hasher(object_format))
    for mode, oid, rel in entries:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == "120000":
            os.symlink(blobs[oid].decode("utf-8", errors="surrogateescape"), target)
        elif mode in _MODES:
            target.write_bytes(blobs[oid])
            target.chmod(_MODES[mode])
        else:
            raise EvidenceError(f"unexpected mode {mode} for {rel!r} in the baseline tree")


def _judged_tree(repo: Path, rels: Sequence[str], workdir: Path) -> str:
    """The git tree id of ``rels`` as they are in the working tree now (3.1.0)."""
    # Built by hand, not with ``git add``: that runs the clean filters the
    # repository's config names, even with ``--attr-source``. A fresh index and
    # an object directory of the run's own, so nothing is written to the
    # repository; what a commit would hold: a path gone is left out, a link is
    # its target, a submodule its checked-out commit.
    env = {"GIT_INDEX_FILE": str(workdir / "tree-index"), "GIT_OBJECT_DIRECTORY": str(workdir / "tree-objects")}
    (workdir / "tree-objects").mkdir()
    files, entries = [], []
    for rel in rels:
        path = repo / rel
        if path.is_symlink():
            sha = _git(repo, "hash-object", "-w", "--stdin", env=env, input=os.readlink(path)).strip()
            entries.append(("120000", sha, rel))
        elif path.is_dir():
            entries.append(("160000", _git(path, "rev-parse", "HEAD").strip(), rel))
        elif path.is_file():
            files.append(rel)
    if any("\n" in rel for rel in files):
        raise EvidenceError("a file name holds a newline: no tree id can be taken for it")
    if files:
        shas = _git(repo, "hash-object", "--no-filters", "-w", "--stdin-paths", env=env,
                    input="".join(f"{rel}\n" for rel in files)).split()
        entries += [("100755" if os.stat(repo / rel).st_mode & 0o111 else "100644", sha, rel)
                    for rel, sha in zip(files, shas)]
    if entries:
        _git(repo, "update-index", "-z", "--add", "--index-info", env=env,
             input="".join(f"{mode} {sha}\t{rel}\0" for mode, sha, rel in entries))
    return _git(repo, "write-tree", env=env).strip()


def _copy_files(repo: Path, dest: Path, rels: Sequence[str]) -> None:
    """Copy ``rels`` from the working tree, symlinks as symlinks.

    A path listed but gone (a deletion not yet staged) is left out, as a
    commit would leave it; a directory (a submodule) is not the repository's
    own file, as for the baseline.
    """
    for rel in rels:
        parts = rel.split("/")
        if rel.startswith("/") or ".." in parts or ".git" in (p.lower() for p in parts):
            raise EvidenceError(f"refusing to copy {rel!r} into the patch tree")
        source = repo / rel
        target = dest / rel
        if source.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(source), target)
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def _fresh(path: Path) -> Path:
    # ``path``, which nothing may have made yet: the coverage pass ran before it.
    if os.path.lexists(path):
        raise EvidenceError(f"{path.name} already exists in the scratch directory: something "
                            "wrote there while the patch's tests ran")
    return path


def _snapshot(root: Path, rels: Sequence[str]) -> dict:
    # What each of ``rels`` holds under ``root``: content hash, link target, or absent.
    held = {}
    for rel in rels:
        path = root / rel
        if path.is_symlink():
            held[rel] = ("link", os.readlink(path))
        elif path.is_file():
            held[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
    return held


def _private_index(repo: Path, workdir: Path) -> dict:
    """``GIT_INDEX_FILE`` for a copy of the index with no file hidden from git.

    ``git update-index --assume-unchanged`` and ``--skip-worktree`` are the
    working tree's owner's to set, and ``git diff`` obeys them: a changed file
    marked so is in no diff, yet the patch tree below copies it as it is. A
    data file a module reads changed that way, and the gate merged code that
    ran with it (3.0.15). The copy drops both marks; a skip-worktree file that
    is not on disk (a sparse checkout) keeps its mark, or it would read as
    deleted.
    """
    index = workdir / "index"
    shutil.copyfile(Path(_git(repo, "rev-parse", "--absolute-git-dir").strip()) / "index", index)
    env = {"GIT_INDEX_FILE": str(index)}
    hidden = []
    for record in _git(repo, "ls-files", "-v", "-z", env=env).split("\0"):
        tag, _, rel = record.partition(" ")
        if rel and (tag.islower() or (tag == "S" and (repo / rel).exists())):
            hidden.append(rel)
    if hidden:
        # One mark per call: given both, ``update-index`` applies only one.
        for flag in ("--no-assume-unchanged", "--no-skip-worktree"):
            _git(repo, "update-index", flag, "--", *hidden, env=env)
    # git trusts a file whose size and times match its index entry, and checks
    # its bytes only when the file is not older than the index itself. The
    # copy is newer than the index git wrote, so a file rewritten in the same
    # clock tick as ``git add``, at the same size, was in no diff -- one run
    # in a hundred (3.0.18). Dated 1970, every entry the stat check passes is
    # compared by content.
    os.utime(index, (1, 1))
    return env


def prepare(
    repo: Path,
    base_ref: str,
    workdir: Path,
    *,
    python: str,
    coverage: bool = True,
    pytest_args: Sequence[str] = (),
    timeout: int = 600,
    sandbox: Optional[str] = "bwrap",
    require_network_isolation: bool = False,
) -> Evidence:
    repo = Path(repo).resolve()
    workdir = Path(workdir)
    if _git(repo, "rev-parse", "--is-inside-work-tree").strip() != "true":
        raise EvidenceError(f"{repo} is not a git working tree")
    top = Path(_git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    if top != repo:
        raise EvidenceError(f"pass the repository root ({top}), not a subdirectory")
    # Resolved once; everything below uses the id, so a ref that moves while the
    # run is under way changes nothing.
    commit = _git(repo, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}").strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
        raise EvidenceError(f"{base_ref!r} does not name a commit")
    object_format = _git(repo, "rev-parse", "--show-object-format").strip()

    workdir.mkdir(parents=True, exist_ok=True)
    # --text only for Python files: `-diff` or `binary` in .gitattributes must not
    # hide their lines (C), but on an image --text writes bytes that are not text,
    # and decoding them stopped the run (a UnicodeDecodeError in 3.0.0). Read as
    # bytes, so a source in another encoding does not stop it either.
    # .gitattributes is the patch's to write, and ``-diff`` hides any file's
    # lines, not only a Python file's (3.0.11). An empty tree as the attribute
    # source leaves git's own content test: binary only with a NUL byte.
    attrs = ("--attr-source=" + _empty_tree(object_format),) if _attr_source_works(repo) else ()
    index = _private_index(repo, workdir)
    untracked = [
        line for line in _git(repo, "ls-files", "--others", "--exclude-standard", "-z", env=index).split("\0")
        if line and "__pycache__" not in line.split("/")
    ]
    tracked = [
        rel for rel in _git(repo, "ls-files", "--cached", "-z", env=index).split("\0") if rel
    ]
    # An untracked file's hunk is written here, not by git, so its name is not
    # quoted: a newline in it wrote a second header line, and every line of a
    # .py file was credited to the .md path before it (3.0.18).
    odd = [rel for rel in untracked if any(ch < " " or ch == "\x7f" for ch in rel)]
    if odd:
        raise EvidenceError(f"an untracked file name holds a control character: {odd[0]!r}")
    # The patch side is what a commit would hold: the tracked files as they
    # are now and the untracked ones git does not ignore. Until 3.0.11 it was
    # the working tree itself, so a file kept out by .gitignore or
    # .git/info/exclude ran in every test yet was in no diff, no coverage and
    # no denylist -- and a MERGE judged code that would never be committed.
    rels = sorted(set(tracked) | set(untracked))
    # Taken before the diff: the tree the gate judges must be the one the diff
    # describes, so every file is checked against this after it is copied.
    snapshot = _snapshot(repo, rels)
    patch_tree = _judged_tree(repo, rels, workdir)
    diff_text = "".join(
        # --no-renames: a move written as "rename from/to" has no ---/+++ pair,
        # so the parser saw neither path and the path policy never ran on it.
        _git(repo, *attrs, "-c", "color.ui=never", "diff", "--no-ext-diff", "--no-renames", "--no-textconv", *text,
             "--no-color", commit, "--", pathspec, binary=True, env=index).decode("utf-8", "replace")
        for text, pathspec in (((), ":(exclude,glob)**/*.py"), (("--text",), ":(glob)**/*.py"))
    )
    diff_text += "".join(_new_file_hunk(rel, repo / rel) for rel in sorted(untracked))

    coverage_path: Optional[Path] = None
    measured: Optional[Path] = None
    if coverage:
        # The patch's tests run here, before the gate does, so under the same
        # boundary as the gate's own runs: the operator's sandbox, the runner's
        # resource limits and its scrubbed environment. Until 3.0.7 this was a
        # bare subprocess with the server's whole environment, outside
        # ``--sandbox bwrap``. CPU time and memory are not capped, as for the
        # gate's full-suite run.
        # What this run can write is suspect afterwards. Until 3.0.18 it ran in
        # the tree the gate then judged, with the whole scratch directory
        # writable -- the baseline and the diff included, under bwrap too -- so
        # a test could rewrite the oracle or the code before the gate read
        # them. It gets a copy of the tree and one empty directory for its
        # data; the baseline, the diff and the judged tree are written after it.
        measured = workdir / "coverage-run" / "tree"
        out = workdir / "coverage-run" / "out"
        measured.mkdir(parents=True)
        out.mkdir()
        _copy_files(repo, measured, rels)
        rc = out / "coveragerc"
        rc.write_text("[run]\ndynamic_context = test_function\n")
        env = {
            "COVERAGE_FILE": str(out / ".coverage"),
            "COVERAGE_RCFILE": str(rc),
            # No __pycache__ left behind in somebody else's working tree.
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        command = shlex.join([python, "-m", "coverage", "run", "--rcfile", str(rc), "-m", "pytest",
                              "-q", "-p", "no:cacheprovider", *pytest_args])
        try:
            run = run_test(measured, "", command=command, sandbox=sandbox, python=python, env=env,
                           timeout_seconds=timeout, cpu_seconds=None, mem_bytes=None,
                           file_bytes=_COVERAGE_FILE_BYTES, open_files=4096,
                           require_network_isolation=require_network_isolation,
                           writable=[out])
        except (RuntimeError, ValueError) as exc:
            raise EvidenceError(f"the coverage pass could not run under the policy: {exc}") from exc
        if run.timed_out:
            raise EvidenceError(f"the coverage pass ran past {timeout} s")
        if "No module named coverage" in run.stderr:
            raise EvidenceError(f"coverage.py is not installed for {python}")

    baseline, diff, patch, extract = (_fresh(workdir / name)
                                      for name in ("baseline", "change.diff", "patch", "extract"))
    baseline.mkdir()
    _write_tree(repo, commit, baseline, object_format)
    diff.write_text(diff_text, encoding="utf-8")
    patch.mkdir()
    _copy_files(repo, patch, rels)
    if _snapshot(patch, rels) != snapshot:
        raise EvidenceError("the working tree changed while the evidence was taken (a test of the "
                            "coverage pass, or another writer): the diff no longer describes it")

    if measured is not None:
        # Not ``coverage json --show-contexts``: it writes every line of every
        # measured file with every test that ran it -- on more-itertools 193 s
        # and 312 MB, for a report of which discovery and diff coverage read
        # the changed lines only. Read those from the database instead.
        extract.mkdir()
        wanted = extract / "changed-lines.json"
        wanted.write_text(json.dumps({
            path: sorted(lines) for path, lines in validate_diff(diff_text).items()
            if path.endswith(".py")
        }), encoding="utf-8")
        coverage_path = workdir / "coverage.json"
        report = subprocess.run(
            [python, "-c", _EXTRACT, str(out / ".coverage"), str(wanted),
             str(measured), str(coverage_path)],
            # Not from the repository, nor from a directory the coverage pass
            # could write: ``-c`` puts the working directory first on sys.path,
            # and a ``json.py`` planted there would run here, in the gate's own
            # process, outside any sandbox. A directory made after the pass.
            cwd=extract, capture_output=True, text=True, timeout=timeout,
        )
        if report.returncode != 0 or not coverage_path.is_file():
            raise EvidenceError(
                "coverage produced no report: " + (report.stderr or run.stderr)[-500:].strip()
            )
    return Evidence(baseline, patch, diff, coverage_path, sorted(untracked), commit, patch_tree)
