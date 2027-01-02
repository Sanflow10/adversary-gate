# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Mutation testing & suite strength verifier.

Real suite strength is determined by Mutation Score (mutants_killed / total_mutants),
NOT by parsing stdout strings. A test suite that passes when patch logic is mutated
has a Mutation Score of 0.0 (weak/superficial test suite).

There are two functions here and the difference between them is the whole point:

``calculate_mutation_score``
    Pure arithmetic over counts somebody else produced. Correct, cheap, and
    -- considered alone -- possible to wire to a constant. It was: ``gate.py``
    called ``calculate_suite_strength(1.0, patch_output)`` with a hardcoded
    coverage and a default ``assertion_count=1`` that made ``has_assertions``
    unconditionally true, so the score was ``1.0`` for every input including
    an empty one. A floor that can never trip is worse than no floor, because
    it reads as assurance.

``measure_mutation_score``
    Produces those counts by *executing* the claim's tests against mutants of
    the code the patch changed. This is the function that has to exist for the
    ``suite_strength_floor`` in :meth:`core.gate.Gate.decide` to be reachable
    at all, and it is what makes the floor a measurement rather than a slogan.

Mutant lifecycle, because not every outcome says something about the suite:

    ``0``  tests passed        -> mutant **survived**, suite could not see it
    ``1``  tests failed, twice -> mutant **killed**, suite caught the damage
    other  collection/usage/internal error, or sandbox timeout
                               -> mutant **stillborn**: the code no longer
                                  even runs, so it is evidence about the
                                  mutant, not about the suite. Excluded from
                                  both sides of the ratio rather than counted
                                  as a kill, which would inflate the score.

Scope note: mutants are generated only from non-test ``.py`` files that
*differ between baseline and patch*, and they are executed against the
claims' node ids -- not their whole files (AG-039). A claim judged by the
baseline oracle whose node the patch renamed or deleted is not collected in
the mutant tree (a copy of the patch): its runs exit 4 and count as
stillborn, which can only leave the score unmeasured, never inflate it. So ``suite_strength`` answers a precise question --
"could this claim's test detect deliberate damage in the code this patch
changed?" -- and not the broader "is the repository well tested?". The
broader question needs the whole suite and is answered by ``full_suite``,
which :mod:`cli` measures separately.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import io
import keyword
import math
import operator
import os
import re
import secrets
import shutil
import signal
import string
import subprocess
import tempfile
import time
import tokenize
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from itertools import chain
from pathlib import Path
from statistics import NormalDist
from types import MappingProxyType
from typing import AbstractSet, Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from adversary_gate.core.exitmap import PYTEST_OK, PYTEST_TESTS_FAILED
from adversary_gate.core.path_policy import _VENV_PARTS
from adversary_gate.sandbox.runner import DEFAULT_PROCESSES, run_test
from adversary_gate.verifiers.coverage import is_idle_stub
from adversary_gate.verifiers.testpaths import is_test_path as _is_test_path
from adversary_gate.verifiers.testpaths import is_test_rel as _is_test_rel
from adversary_gate.verifiers.testpaths import production_imported_tests as _production_imported_tests
from adversary_gate.verifiers.testpaths import _written_out

#: Directories never worth copying or mutating.
_IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "*.pyc", ".venv", "venv", "node_modules", ".pytest_cache"
)

#: One-token operator substitutions. Every replacement is syntactically valid
#: on its own, so a mutant that will not parse is a generation bug rather than
#: a stillborn mutant.
_OPERATOR_MUTATIONS: Dict[str, str] = {
    "==": "!=",
    "!=": "==",
    "<": "<=",
    "<=": "<",
    ">": ">=",
    ">=": ">",
    "+": "-",
    "-": "+",
    # AG-023: arithmetic beyond +/-. Until 2.3.0 a patch that turned
    # ``a + b`` into ``a * b`` reported "no mutable operator" and measured
    # nothing at all.
    "*": "/",
    "/": "*",
    "//": "*",
    "%": "*",
    "**": "*",
    "+=": "-=",
    "-=": "+=",
    "*=": "/=",
    "/=": "*=",
}

#: Tokens that are also *syntax* when they are not a binary operator:
#: ``*args``, ``**kwargs``, ``import *``, the keyword-only ``*`` and the
#: positional-only ``/`` in a signature. Swapping those either does not parse
#: or -- ``def f(a, *, b)`` -> ``def f(a, /, b)`` -- parses into an equivalent
#: program whose survival would be counted against the tests.
_BINARY_ONLY = frozenset({"*", "/", "**"})

#: What can sit to the left of a *binary* operator: an operand's last token.
_OPERAND_END = frozenset({")", "]", "}"})

#: Keyword substitutions, including the deletion of ``not`` (replaced by the
#: empty string, which leaves valid -- if double-spaced -- Python).
_KEYWORD_MUTATIONS: Dict[str, str] = {
    "and": "or",
    "or": "and",
    "not": "",
    "True": "False",
    "False": "True",
}

#: Position -> replacement, as ``(start, end)`` row/col pairs from tokenize.
Mutation = Tuple[Tuple[int, int], Tuple[int, int], str]


#: AG-023. The floor is applied to the lower bound of this two-sided Wilson
#: interval, not to the raw ratio. 1 mutant killed out of 1 is a ratio of 1.0
#: and evidence of almost nothing; at 80 % the lower bound reaches the 0.75
#: floor only from 5 of 5. ``0`` means "use the point estimate" -- the
#: pre-2.7 behaviour, said out loud with ``--strength-confidence 0``.
DEFAULT_CONFIDENCE = 0.80

#: Enough mutants for the default confidence to be reachable with room to
#: spare (5 is the minimum at 80 %); was 6, which made one survivor fatal.
#: The sample is filled up to this many when the change has sites to spare.
MIN_SAMPLE = 12

#: The ceiling. Every changed line is broken at least once, whatever the
#: sample: until 3.0.3 the 12 mutants were simply the first 12 changed lines
#: in file order, and three untested boundary changes after them merged. A
#: change that needs more than this to be broken once per line is not
#: measured, and the reason says how far to raise ``--mutation-max``.
DEFAULT_MAX_MUTANTS = 60


def wilson_interval(killed: int, total: int, confidence: float = DEFAULT_CONFIDENCE) -> Tuple[float, float]:
    """Two-sided Wilson score interval for ``killed / total``.

    Wilson rather than the normal approximation because the cases that matter
    here are exactly where the normal one breaks: small ``n`` and ratios at 0
    or 1, where it returns a zero-width interval around 1.0.
    """
    if total <= 0:
        return 0.0, 0.0
    p = killed / total
    if confidence <= 0:
        return p, p
    if not 0 < confidence < 1:
        raise ValueError("confidence must be in [0, 1)")
    z = NormalDist().inv_cdf(1 - (1 - confidence) / 2)
    z2 = z * z
    denominator = 1 + z2 / total
    centre = (p + z2 / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / denominator
    return max(0.0, centre - half), min(1.0, centre + half)


def kills_to_clear(floor: float, confidence: float = DEFAULT_CONFIDENCE, cap: int = 1000) -> Optional[int]:
    """The fewest mutants, every one killed, whose lower bound reaches ``floor``."""
    # A small change has few mutation sites, and n out of n killed bounds the
    # strength at no more than this allows: 1/1 is 0.38 at 0.80 confidence.
    # Saying how many it takes tells a too-small sample apart from weak tests.
    # None when no count up to ``cap`` reaches the floor.
    for n in range(1, cap + 1):
        if wilson_interval(n, n, confidence)[0] >= floor:
            return n
    return None


@dataclass(frozen=True)
class SuiteStrength:
    mutants_total: int
    mutants_killed: int
    mutation_score: float
    is_measured: bool
    #: Wilson bounds at ``confidence``; equal to the score when confidence is 0.
    lower: float = 0.0
    upper: float = 0.0
    confidence: float = DEFAULT_CONFIDENCE
    #: Branch or statement-level mutants that survived: parts of the change no
    #: claim checks. The ratio stays what it measured; it is not strong.
    blind_spots: int = 0

    @property
    def is_strong(self) -> bool:
        return self.lower >= 0.75 and not self.blind_spots if self.is_measured else False


def calculate_mutation_score(
    mutants_total: int,
    mutants_killed: int,
    confidence: float = DEFAULT_CONFIDENCE,
) -> SuiteStrength:
    """Calculate real mutation testing score from execution evidence."""
    if mutants_total <= 0:
        return SuiteStrength(0, 0, 0.0, is_measured=False, confidence=confidence)
    score = round(max(0.0, min(1.0, mutants_killed / mutants_total)), 4)
    lower, upper = wilson_interval(mutants_killed, mutants_total, confidence)
    return SuiteStrength(
        mutants_total=mutants_total,
        mutants_killed=mutants_killed,
        mutation_score=score,
        is_measured=True,
        lower=round(lower, 4),
        upper=round(upper, 4),
        confidence=confidence,
    )


# ----------------------------------------------------------------------
# what changed
# ----------------------------------------------------------------------
# Everything the mutation engine *cannot* break: ``_mutants_in`` tokenizes
# Python, so there is no way to break a .cpp or a .sql and watch the suite
# notice -- but a change to one of those files still changes the behaviour
# under test, and the artefact must not claim "no source changed" when it did.
#
# This is a **denylist**, deliberately. The previous shape was an allowlist
# (``FOREIGN_SOURCE_SUFFIXES``) of languages somebody had remembered to type:
# ``.sql``, ``.proto``, ``.pyi``, ``.vue``, ``.sol`` and every other suffix
# outside that list were invisible, so a patch changing only ``schema.sql``
# reported ``"no source file changed between baseline and patch"`` -- the
# exact false statement AG-012 was opened to remove -- and a mixed
# ``calc.py`` + ``schema.sql`` patch reached MERGE with
# ``foreign_changed_files: []``. A list of remembered languages has an end;
# a list of things that are *not* code does not, and anything unrecognised
# fails closed instead of open.
NON_SOURCE_SUFFIXES = frozenset({
    # documents
    ".md", ".markdown", ".rst", ".txt", ".adoc", ".org", ".tex", ".pdf",
    # data and configuration
    ".json", ".jsonc", ".jsonl", ".jsonlines", ".ndjson", ".yml", ".yaml",
    ".toml", ".ini", ".cfg", ".conf",
    ".lock", ".csv", ".tsv", ".xml", ".properties", ".env", ".schema",
    # images, media, fonts
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".mp4", ".mp3", ".wav", ".woff", ".woff2", ".ttf", ".otf", ".eot",
    # packaged artefacts and build intermediates. Not what a runtime loads:
    # ``.so``/``.pyd``/``.dll``/``.dylib``, ``.pyc``/``.pyo``, ``.jar``,
    # ``.class``, ``.wasm`` and ``.exe`` are code -- Python imports
    # ``rules.so`` before ``rules.py`` -- and were on this list until 3.0.7, so
    # a compiled module placed next to a source one replaced it unjudged.
    ".zip", ".gz", ".tar", ".bz2", ".xz", ".war",
    ".a", ".o", ".obj", ".lib",
    ".min", ".map", ".cache",
    # version-control and editor noise
    ".orig", ".rej", ".bak", ".swp", ".swo", ".tmp", ".log",
})

#: Suffixless files that name a document rather than a build input.
#: ``Makefile``, ``Dockerfile``, ``Procfile`` and friends are deliberately
#: absent: a change to them is a change we cannot judge, and guessing
#: "not code" is exactly what made AG-012 possible in the first place.
NON_SOURCE_NAMES = frozenset({
    "license", "licence", "copying", "notice", "authors", "contributors",
    "changelog", "changes", "readme", "code_of_conduct", "codeowners",
    "security",
    # dotfiles: these have no suffix, so the suffix table cannot see them.
    # ``.coverage`` in particular is written into the *patch* tree by the
    # coverage command, which made it look like an unreviewed source change.
    "coverage", "gitignore", "gitattributes",
})

#: Directories that are never patch content, whatever they contain.
#:
#: This is **not** the AG-013 allowlist coming back. That list decided which
#: languages count as code, which is how a ``.sql`` patch got past it. This
#: decides only that version-control bookkeeping and tool caches are not files
#: the author wrote -- a different question, with a different failure mode.
#:
#: Measured, not assumed: run the gate against any git repository and the
#: scan reports 26 paths under ``.git/`` -- ``.git/HEAD``, ``.git/config``,
#: ``.git/objects/...`` -- as "source we cannot judge", and forces
#: ``INCONCLUSIVE`` on every patch whose ``--patch`` happens to be a checkout.
#: That is what broke ``prepare_evidence.sh`` and the ``base-sha`` job here.
#: The old allowlist hid it only by accident, because none of those paths have
#: a suffix it recognised.
#:
#: Excluding a directory cannot open the AG-013 hole: a path the patch's own
#: diff names still arrives through ``changed_paths``, and a diff has never
#: legitimately named ``.git/HEAD``.
NON_SOURCE_DIRS = frozenset({
    # version control
    ".git", ".hg", ".svn", ".bzr", "_darcs",
    # interpreter and tool caches
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
    ".nox", ".hypothesis", ".ipynb_checkpoints", ".eggs", ".cache",
    ".pytype", ".dmypy_cache",
    # environments and vendored dependency trees
    ".venv", "venv", ".virtualenv", "node_modules",
    # coverage and profiling output
    "htmlcov",
    # build output. `pip install` writes these into the workspace the Action
    # runs in, so a materialised baseline (clean, from git) and the checkout
    # (not clean) always differ here. ``src/<name>.egg-info/PKG-INFO`` is the
    # one that actually bit: suffixless, not on the name list, therefore
    # "source we cannot judge", therefore INCONCLUSIVE on every base-sha run.
    "build", "dist",
})


#: Files a VCS writes in place of its directory: ``git worktree add`` and
#: submodules leave ``.git`` as a one-line ``gitdir:`` pointer.
VCS_POINTER_FILES = frozenset({".git"})


def _is_non_source(rel: str) -> bool:
    """True for things that are plainly not code under test."""
    path = Path(rel)
    if path.suffix.lower() in NON_SOURCE_SUFFIXES:
        return True
    if not path.suffix and path.name.lower().lstrip(".").replace(" ", "_") in NON_SOURCE_NAMES:
        return True
    return False


#: What a test compares output against. Documents are not: a project's tests
#: often read its README, and an edited README is not a rewritten answer.
_DATA_SUFFIXES = frozenset({".json", ".jsonc", ".jsonl", ".jsonlines", ".ndjson", ".yml",
                            ".yaml", ".toml", ".ini", ".cfg", ".conf", ".csv", ".tsv",
                            ".xml", ".properties", ".txt"})

_DOCUMENT_SUFFIXES = frozenset({".md", ".markdown", ".rst", ".adoc", ".org", ".tex"})

#: What zipimport loads from an archive on sys.path.
_IMPORTABLE_SUFFIXES = (".py", ".pyc", ".pyo", ".so", ".pyd")

#: ELF, PE and Mach-O (both byte orders, 32 and 64 bit): what ctypes can load.
#: A universal (fat) Mach-O, the usual shape of a macOS ``.dylib``, opens with
#: its own big-endian magic, 32 or 64 bit; it was missed until 3.0.16. Java's
#: ``.class`` shares ``cafebabe``, and is code as well.
_NATIVE_MAGIC = frozenset({b"\x7fELF", b"MZ\x90\x00", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe",
                           b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce",
                           b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"})

#: The flags word of a ``.pyc`` header: by timestamp (0), by hash (1, 3).
_PYC_FLAGS = frozenset({b"\x00\x00\x00\x00", b"\x01\x00\x00\x00", b"\x03\x00\x00\x00"})


def _carries_code(path: Path) -> bool:
    """True for a zip archive that holds a module Python can import.

    ``sys.path.insert(0, "deps.zip")`` imports from it, whatever the file is
    called -- ``logo.png`` works as well. As a non-source suffix (or a test
    fixture) it was never judged, and a patch whose logic sat inside one with
    a covered import line in front reached MERGE (3.0.12). Decided by content.

    A compiled module or native library is code too, wherever it sits:
    ``tests/_bin/ratelib.<tag>.so`` behind ``sys.path.insert`` held the logic
    and, test-pathed, was never judged (3.0.14). Its name or its magic says so.
    """
    import zipfile
    if path.name.lower().endswith(_IMPORTABLE_SUFFIXES[1:]):
        return True
    try:
        with open(path, "rb") as handle:
            head = handle.read(17)
            magic = head[:4]
            if magic[:2] == b"MZ":
                # Windows checks ``MZ`` and the ``PE\0\0`` that offset 0x3C
                # points to, not the two bytes after ``MZ``: a DLL opening
                # ``MZP`` (Delphi writes it) was not code until 3.0.16.
                handle.seek(0x3C)
                handle.seek(int.from_bytes(handle.read(4), "little"))
                if handle.read(4) == b"PE\x00\x00":
                    return True
    except OSError:
        return False
    if magic in _NATIVE_MAGIC:
        return True
    # Bytecode, by content: ``SourcelessFileLoader`` loads a ``.pyc`` under any
    # name, and ``tests/_bin/rate.dat`` holding one reached MERGE (3.0.15).
    # Every CPython magic ends ``\r\n``, then the flags, then a code object.
    if head[2:4] == b"\r\n" and head[4:8] in _PYC_FLAGS and head[16:17] in (b"c", b"\xe3"):
        return True
    try:
        with zipfile.ZipFile(path) as archive:
            return any(name.lower().endswith(_IMPORTABLE_SUFFIXES) for name in archive.namelist())
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError):
        return False


def _is_scan_noise(rel: str) -> bool:
    """True for directories the *directory scan* must not walk.

    Only the scan is subject to this, never the caller's diff. A materialised
    baseline contains no ``.git`` at all while the patch side is a checkout, so
    the two differ in twenty-six VCS paths on every single comparison; without
    this, any gate run whose ``--patch`` was a repository reported
    ``.git/HEAD`` as source it could not judge and forced INCONCLUSIVE. That is
    what turned ``prepare_evidence.sh`` from exit 0 into exit 2 in CI.

    The exemption stops at the scan because the diff is the author's own
    statement of what changed. A diff naming ``.git/hooks/post-checkout`` or
    ``node_modules/vendor.js`` still has to answer for it -- fail-closed, and
    the reason this exclusion cannot reopen AG-013.
    """
    path = Path(rel)
    # A ``.git`` *file* is the pointer a git worktree or submodule keeps where
    # the directory would be (AG-035). It is the same bookkeeping; only the
    # check on parent directories used to see it.
    if path.name in VCS_POINTER_FILES:
        return True
    return any(
        # ``<name>.egg-info`` is never a fixed name, so it needs a suffix test
        # rather than an entry in the set -- setuptools names it after the
        # distribution.
        part in NON_SOURCE_DIRS or part.endswith(".egg-info")
        for part in path.parts[:-1]
    )


def _python_files(root: Path) -> List[Path]:
    if not root.is_dir():
        return []
    disguised = _production_imported_tests(root)
    return sorted(
        p
        for p in root.rglob("*.py")
        if p.is_file() and "__pycache__" not in p.parts and not _is_test_rel(
            p.relative_to(root).as_posix(), disguised
        )
    )


def _environments(root: Path) -> Tuple[str, ...]:
    """Folders of virtualenvs inside a checkout that git ignores, each ending in ``/``."""
    # Two things must hold, as a ``pyvenv.cfg`` alone is one line to fake:
    # git ignores the folder, so no commit of the patch carries it; and no
    # ``import`` reaches it from the project -- below ``.venv`` (a dot) or a
    # top-level ``venv`` (the standard library's module wins over a folder with
    # no ``__init__.py``), or in ``python3.x/``.
    found: List[str] = []
    for current, dirs, files in os.walk(root):
        here = Path(current)
        if "pyvenv.cfg" in files:
            rel = here.relative_to(root).as_posix()
            hidden = rel == "venv" and "__init__.py" not in files or here != root and here.name.startswith(".")
            parts = [here / name for name in sorted(_VENV_PARTS.intersection(dirs))]
            found += [path.relative_to(root).as_posix() + "/" for part in parts
                      for path in ([part] if hidden else sorted(part.glob("python*/site-packages")))
                      if _git_ignores(root, path)]
    return tuple(found)


def _git_ignores(root: Path, path: Path) -> bool:
    try:
        return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(root), "check-ignore", "-q",
                               "--", str(path.relative_to(root))], stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


def changed_source_files(baseline_dir: Path, patch_dir: Path,
                         changed_paths: Optional[Iterable[str]] = None) -> List[str]:
    """Relative paths of non-test ``.py`` files the patch actually changed.

    Added, modified and deleted files all count as changed: a deletion is a
    change to the code under test even though there is nothing left to mutate
    in the patch side.
    """
    # A ``.venv`` in the project, as ``uv`` and the README's first run have it,
    # read as hundreds of files the patch added, and no patch could MERGE
    # (4.0.0). Only with a diff to say what the patch wrote.
    named = set(changed_paths or ())
    environments = _environments(Path(patch_dir)) if named else ()

    def snapshot(root: Path) -> Dict[str, bytes]:
        out: Dict[str, bytes] = {}
        for path in _python_files(root):
            rel = path.relative_to(root).as_posix()
            try:
                out[rel] = path.read_bytes()
            except OSError:
                continue
        return out

    base = snapshot(Path(baseline_dir))
    patch = snapshot(Path(patch_dir))
    # The union, not the patch side: iterating ``patch`` alone silently drops
    # every file the patch deleted, and a deletion is exactly the kind of
    # change a suite-strength floor exists to notice. Measured on v2.0.1:
    # deleting ``pkg/gone.py`` returned ``[]``, which left ``changed_files``
    # empty, kept ``suite_strength_unverified`` false and let the patch reach
    # MERGE with no strength measurement at all.
    return sorted(rel for rel in set(base) | set(patch) if base.get(rel) != patch.get(rel)
                  and (rel in named or not rel.startswith(environments)))


def deleted_source_files(baseline_dir: Path, patch_dir: Path) -> List[str]:
    """Relative paths of non-test ``.py`` files present in baseline, gone in patch.

    Reported separately because a deleted file has nothing left to mutate:
    its correctness rests on the collateral full-suite run, not on a score.
    """

    def names(root: Path) -> set:
        return {p.relative_to(root).as_posix() for p in _python_files(root)}

    return sorted(names(Path(baseline_dir)) - names(Path(patch_dir)))


def changed_foreign_source_files(
    baseline_dir: Path,
    patch_dir: Path,
    changed_paths: Optional[Iterable[str]] = None,
) -> List[str]:
    """Relative paths of **non-Python** source files the patch changed.

    These are files whose behaviour the patch altered and that the mutation
    engine has no way to break. They are reported separately from
    ``changed_source_files`` because the two answer different questions:

    ``changed_source_files``
        What we *can* measure. Non-empty means a score is expected.
    ``changed_foreign_source_files``
        What changed and we *cannot* measure. Non-empty with no score is the
        difference between "no code changed, the question does not apply" and
        "code changed and we did not judge it".

    Before this existed, a patch touching only ``calculator.cpp`` reported
    ``reason: "no non-test source file changed"`` -- a false statement -- left
    ``suite_strength_unverified`` false, and reached MERGE on the strength of
    a Python test that never looked at the C++.

    ``changed_paths`` are the paths the caller's own unified diff names.
    They are *unioned* with the directory scan rather than replacing it: the
    diff is authoritative about what changed, and the scan catches anything a
    partial or hand-written diff left out. Either source alone can be wrong;
    their union can only be more conservative, and more conservative is the
    safe direction for a question whose answer is "we could not judge this".
    """

    code: set = set()

    def snapshot(root: Path) -> Dict[str, bytes]:
        out: Dict[str, bytes] = {}
        if not root.is_dir():
            return out
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).as_posix()
            # A ``.py`` name is no proof of source: ``ctypes`` loads a native
            # library by any name, and ``tests/_bin/rate.py`` holding one was
            # skipped as a test and reached MERGE (3.0.15). Decided by content.
            if _carries_code(path):
                code.add(rel)
            elif _is_test_path(rel) or _is_scan_noise(rel):
                continue
            try:
                out[rel] = path.read_bytes()
            except OSError:
                continue
        return out

    base = snapshot(Path(baseline_dir))
    patch = snapshot(Path(patch_dir))
    candidates = {rel for rel in set(base) | set(patch) if base.get(rel) != patch.get(rel)}
    named_by_diff = {rel for rel in (changed_paths or ()) if rel and not rel.startswith(("/", "../"))}
    if named_by_diff:
        # A path from the diff counts even if it no longer exists on either
        # side or the scan cannot see it: the diff says the patch touched it.
        candidates.update(named_by_diff)
    # A document or data file is code once Python runs it: ``exec(open(
    # "NOTICE.txt").read())`` behind one covered line reached MERGE with the
    # logic in the text file (3.0.12). Said by its content, or by a changed
    # module that runs text it reads.
    loads_text = any(_runs_text(patch[rel]) for rel in candidates
                     if rel.endswith(".py") and rel in patch)
    for rel in candidates:
        if not rel.endswith(".py") and _is_non_source(rel) and rel in patch \
                and (loads_text or _is_python(patch[rel])):
            code.add(rel)
    # No folder is a hiding place for text a module runs -- the whole tree is
    # read, test folders included, whether the module changed or not:
    # ``exec(open("tests/data/rules.txt").read())`` reached MERGE (3.0.15), and
    # so did a patch that changed only that text, its module already there.
    runners = _resident_runners(Path(patch_dir))
    if runners:
        # Only text that parses as Python and defines something counts there,
        # so a fixture of prose or numbers stays a fixture.
        # Outside test folders this repeats what the scan judged; one file at
        # a time, so a large tree is never held in memory twice.
        # A test-folder module is no hiding place either when a module runs it
        # by name: ``exec(open("tests/data/rules.py").read())`` reached
        # MERGE (3.0.15). Named in a string, so a changed test it never names
        # stays a test; a name built at run time is the open case.
        named = _string_constants(runners)
        for path in sorted(Path(patch_dir).rglob("*")):
            rel = path.relative_to(patch_dir).as_posix()
            # Not the environment or VCS trees: a checkout's ``.venv/bin/pip``
            # is Python text no patch wrote (the scan skips them as well).
            if _is_scan_noise(rel):
                continue
            if rel.endswith(".py") and not (_is_test_path(rel) and _names_file(named, rel)):
                continue
            # A regular file only: git keeps a link to ``/dev/zero``, and reading
            # one never ends.
            if not path.is_file():
                continue
            data = path.read_bytes()
            try:
                same = (Path(baseline_dir) / rel).read_bytes() == data
            except OSError:
                same = False  # new in the patch
            # A formula defines nothing: ``eval(open("formula.txt").read())``
            # on ``a * 3`` reached MERGE (3.0.15). Named by such a module, an
            # expression that computes is code; a named table or JSON is data.
            if not same and (_is_python(data) or (_names_file(named, rel) and _is_formula(data))):
                code.add(rel)
                candidates.add(rel)
    # A data file a test reads is what the test checks against: the patch that
    # changed the code and rewrote ``golden/expected.json`` to match kept the
    # old test passing and reached MERGE (3.0.14). Named by a test, it is
    # judged like a rewritten test would be: not at all, so not silently.
    # Only what the patch wrote: with a diff, what it names -- the checkout
    # also holds what the run itself wrote (``coverage.json``, the evidence).
    named = _named_by_tests(Path(baseline_dir), Path(patch_dir))
    written = named_by_diff if named_by_diff else set(candidates)
    for rel in written:
        if Path(rel).suffix.lower() in _DATA_SUFFIXES and not _is_test_path(rel) \
                and _mentions(named, rel):
            code.add(rel)
    code.update(_read_by_the_product(Path(patch_dir), [
        rel for rel in written if not _is_test_path(rel)
        and Path(rel).suffix.lower() in _DATA_SUFFIXES | _DOCUMENT_SUFFIXES | {""}]))
    # A virtualenv's interpreter and compiled modules, as its ``.py`` files.
    environments = _environments(Path(patch_dir)) if named_by_diff else ()
    candidates = {rel for rel in candidates if rel in named_by_diff or not rel.startswith(environments)}
    return sorted(
        rel
        for rel in candidates
        # .py is judged by the mutation engine, tests are not code under test,
        # and documented non-code should not force an INCONCLUSIVE on its own.
        if rel in code
        or (not rel.endswith(".py") and not _is_test_path(rel) and not _is_non_source(rel)
            and (loads_text or not is_idle_stub(rel, Path(patch_dir), candidates)))
    )


#: Calls that run source text a module read from somewhere. A child process
#: runs it as well: ``subprocess.run([sys.executable, "rules.conf"])`` with the
#: logic in plain assignments reached MERGE (3.0.14).
_TEXT_RUNNERS = frozenset({"exec", "eval", "compile", "run_path", "run_module",
                           "SourceFileLoader", "spec_from_file_location",
                           "spec_from_loader", "exec_module", "load_module",
                           "run", "Popen", "call", "check_call", "check_output",
                           "getoutput", "getstatusoutput", "system", "popen",
                           "execv", "execve", "execvp", "execvpe", "execl", "execle",
                           "execlp", "execlpe", "spawnv", "spawnve", "spawnvp",
                           "spawnvpe", "spawnl", "spawnle", "spawnlp", "spawnlpe",
                           "posix_spawn", "posix_spawnp", "startfile",
                           "create_subprocess_exec", "create_subprocess_shell",
                           # A module imported by a name built at run time
                           # (``".".join(["tests", "rules"])``) is run text
                           # too: the import resolver reads only literal names,
                           # and the module looked like a test (3.0.18).
                           "import_module", "__import__"})


def _only_a_regex(call: ast.Call) -> bool:
    """``re.compile(pattern)`` or with flags: the built-in ``compile`` takes three arguments."""
    func = call.func
    return (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
            and (func.value.id, func.attr) == ("re", "compile") and len(call.args + call.keywords) < 3
            and not any(isinstance(arg, ast.Starred) for arg in call.args)
            and all(keyword.arg for keyword in call.keywords))


def _imports_a_written_name(call: ast.Call) -> bool:
    """``__import__("concurrent.futures")``: an ``import`` of that name, spelled as a call."""
    # The import resolver reads a name written out in one of these (4.1.0).
    if getattr(call.func, "attr", getattr(call.func, "id", "")) not in ("import_module", "__import__"):
        return False
    given = [*call.args[:1], *(word.value for word in call.keywords if word.arg == "name")]
    return any(_written_out(name) for name in given)


def _runs_text(source: bytes) -> bool:
    """True when ``source`` names one of :data:`_TEXT_RUNNERS`, called there or not."""
    # ``start = builtins.exec`` and ``from subprocess import run as go`` named one
    # without calling it, and the text they ran reached MERGE (3.0.18). A name
    # put together at run time (``"ex" + "ec"``) is the open case.
    try:
        nodes = list(ast.walk(ast.parse(source)))
    except (SyntaxError, ValueError):
        return False
    harmless = {node.func for node in nodes if isinstance(node, ast.Call)
                and (_only_a_regex(node) or _imports_a_written_name(node))}
    names: set = set()
    for node in nodes:
        if node in harmless:
            continue
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Subscript):  # ``vars(builtins)["exec"]``
            names.add(getattr(node.slice, "value", None))
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "getattr":
            names.update(getattr(arg, "value", None) for arg in node.args)
    return not _TEXT_RUNNERS.isdisjoint(names)


def _resident_runners(root: Path) -> List[bytes]:
    """Every non-test module on ``root`` that runs text: see :func:`_runs_text`.

    A test-folder module the code under test imports is not a test: through
    one, ``tests/helpers.py`` running ``tests/data/rules.txt``, a patch that
    changed only the text reached MERGE (3.0.15).
    """
    out: List[bytes] = []
    disguised = _production_imported_tests(root)
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if _is_test_rel(rel, disguised) or _is_scan_noise(rel) or not path.is_file():
            continue
        source = path.read_bytes()
        if _runs_text(source):
            out.append(source)
    return out


def _string_constants(sources: Iterable[bytes]) -> List[str]:
    """Every string literal in ``sources``, f-string pieces included.

    Only for sources :func:`_runs_text` already parsed.
    """
    return [node.value for source in sources for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def _names_file(strings: Iterable[str], rel: str) -> bool:
    """True when a string holds the file name of ``rel``, or is its stem.

    The stem alone, or ending a path (``"tests/data/" + "rules" + ".py"``):
    inside any string it named ``common`` or ``util`` in one library string in
    ten.
    """
    name = rel.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    return any(name in text or text == stem or text.endswith("/" + stem) for text in strings)


#: Not the product: they name the README to publish it, or a page to build it.
_BUILD_FILES = frozenset({"setup.py", "conf.py", "noxfile.py", "tasks.py", "fabfile.py"})


def _read_by_the_product(root: Path, rels: Iterable[str]) -> List[str]:
    """Those of ``rels`` a product module names as a file: a prompt, a list of rules (4.2.0).

    ``prompts/agent.md`` is a document by its suffix and decides what the program
    does. A name inside a sentence ("see README.md") opens nothing.
    """
    # ``setup.cfg`` and its like at the root: a tool names the one of the project it runs on.
    pending = [rel for rel in rels if not rel.endswith(".py")
               and rel not in ("setup.cfg", "tox.ini", "pyproject.toml")]
    found: List[str] = []
    for path in _python_files(root) if pending else ():
        rel = path.relative_to(root).as_posix()
        if _is_test_path(rel) or path.name in _BUILD_FILES:
            continue
        try:
            tree = ast.parse(path.read_bytes())
        except (OSError, SyntaxError, ValueError):
            continue
        words = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                 and isinstance(node.value, str) and node.value and not re.search(r"\s", node.value)]
        for one in pending:
            name = one.rsplit("/", 1)[-1]
            suffix = Path(name).suffix
            # ``f"{role}.md"`` and ``glob("*.md")`` name every one beside the module.
            beside = bool(suffix) and "/" in one and one.split("/")[0] == rel.split("/")[0]
            if any(word == name or word.endswith("/" + name)
                   or (beside and word.rsplit("/", 1)[-1] in (suffix, "*" + suffix)) for word in words):
                found.append(one)
    return sorted(set(found))


def _named_by_tests(*roots: Path) -> bytes:
    """Every test module's text on both sides, joined: what the tests may name."""
    texts: List[bytes] = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if _is_scan_noise(rel) or not _is_test_path(rel) or not path.is_file():
                continue
            try:
                texts.append(path.read_bytes())
            except OSError:
                continue
    return b"\n".join(texts)


def _mentions(text: bytes, rel: str) -> bool:
    """True when ``text`` names the file ``rel``, or its stem, or a folder it sits in."""
    parts = rel.split("/")
    words = {parts[-1], parts[-1].rsplit(".", 1)[0], *parts[:-1]}
    return any(len(word) > 2 and word.encode("utf-8", "replace") in text for word in words)


def _is_formula(data: bytes) -> bool:
    """True for text that parses as Python and computes: an operator, a test, a call."""
    try:
        tree = ast.parse(data)
    except (SyntaxError, ValueError):
        return False
    return any(isinstance(node, (ast.BinOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call,
                                 ast.NamedExpr))
               for node in ast.walk(tree))


def _is_python(data: bytes) -> bool:
    """True for text that parses as Python and defines something."""
    try:
        tree = ast.parse(data)
    except (SyntaxError, ValueError):
        return False
    return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                                 ast.Lambda, ast.Import, ast.ImportFrom))
               for node in ast.walk(tree))


def classify_changes(
    baseline_dir: Path,
    patch_dir: Path,
    changed_paths: Optional[Iterable[str]] = None,
) -> Dict[str, object]:
    """The "what changed" half of the evidence artefact.

    Exposed separately from :func:`measure_mutation_score` so that *every*
    code path can write the same three keys. It used to be reachable only
    from inside the mutation branch, which is why ``--mutation-max 0``
    produced an artefact missing ``changed_files`` and -- worse -- never
    evaluated the AG-012 guard that stops unjudged source reaching MERGE.
    """
    return {
        "changed_files": changed_source_files(Path(baseline_dir), Path(patch_dir), changed_paths),
        "foreign_changed_files": changed_foreign_source_files(
            Path(baseline_dir), Path(patch_dir), changed_paths
        ),
        "deleted_files": deleted_source_files(Path(baseline_dir), Path(patch_dir)),
    }


def changed_lines(baseline_text: str, patch_text: str) -> set:
    """1-based line numbers on the **patch** side that differ from baseline.

    File granularity is too coarse for a strength score: a file with one
    edited line and twenty untouched ones would be mutated mostly in code the
    patch did not write, and tests that cover the untouched lines would kill
    those mutants and report a high score for a diff nobody checked. Only the
    lines the patch actually introduced are mutation targets.

    Rows are counted at ``\\n`` only, as tokenize, ast and the canary count
    them. ``splitlines`` also breaks at a form feed, U+2028 and others, so after
    one of those the rows drifted and the mutants broke the line below the one
    the patch wrote (3.0.11; the diff parser had the same fix in 3.0.7).
    """
    old = baseline_text.split("\n")
    new = patch_text.split("\n")
    differing: set = set()
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, _i1, _i2, start, stop in matcher.get_opcodes():
        if tag in ("replace", "insert"):
            differing.update(range(start + 1, stop + 1))
    return differing


#: Appended to the end of every logical line the patch wrote, in the canary copy.
#: Drawn once per process (3.0.18): a fixed marker was one a claim could look
#: for, pass on, and fail on every mutant -- every mutant killed.
_CANARY = f"  # {secrets.token_hex(8)}"
#: The statement the canary adds after (or before) code the patch wrote. Assigning
#: it changes the tree and the bytecode of the function that holds it, and nothing
#: the code computes. The name ends in ``__``, so a class does not mangle it. It is
#: deleted on the same line: left bound, it showed up in ``locals()`` and in a
#: class's ``vars()``, and an honest test of either failed on the copy (3.0.1).
_PROBE = f"__p{secrets.token_hex(8)}__"


def _probe_line(value: str = "0") -> str:
    # Built when it is used, not at import: a mutant that drops ``_PROBE`` then
    # fails the canary's tests instead of the import, which no claim can judge.
    return f"{_PROBE} = {value}; del {_PROBE}"


#: The name of the file a probe writes to, beside the tree's root, and of the
#: set in ``sys`` that keeps each probe to one write per process (4.1.0).
_WITNESS = f".adversary-witness-{secrets.token_hex(8)}"
_WITNESS_SEEN = f"__w{secrets.token_hex(8)}__"


def _witness_value(rel: str, index: object) -> str:
    """The value a probe assigns: a line in the tree's witness file, once per process (4.1.0)."""
    # The file is found from the module's own ``__file__``, so a run in any
    # tree -- the patch's copy, the oracle's twin, inside bubblewrap where only
    # the tree is writable -- writes beside its own root. One short write with
    # O_APPEND, safe with several processes. A file that cannot be written
    # raises in the code, so the neutral copy fails and nothing is measured.
    key = f"{rel}\t{index}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    target = "../" * rel.count("/") + _WITNESS
    system = f"__import__({os.name!r})"  # ``posix``, which patching ``os`` leaves alone
    return (
        f'(__import__("sys").__dict__.setdefault({_WITNESS_SEEN!r}, set()).__contains__({key!r}) or '
        f'(__import__("sys").__dict__[{_WITNESS_SEEN!r}].add({key!r}), '
        f'(lambda o, f: (o.write(f, {(key + chr(10)).encode()!r}), o.close(f)))('
        f'{system}, {system}.open(__file__.rsplit({os.sep!r}, 1)[0] + {os.sep + target!r}, '
        f'{flags}, 0o600))))'
    )


def read_witness(tree: Path, sites: Mapping[Tuple[str, str], set]) -> Dict[str, set]:
    """The rows whose probes ran in ``tree``, by file, and the witness file removed (4.1.0)."""
    path = Path(tree) / _WITNESS
    seen: Dict[str, set] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return seen
    finally:
        path.unlink(missing_ok=True)
    for line in text.splitlines():
        rel, _, index = line.partition("\t")
        for row in sites.get((rel, index), ()):
            seen.setdefault(rel, set()).add(row)
    return seen
_SIMPLE = (ast.Expr, ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Return, ast.Raise,
           ast.Assert, ast.Pass, ast.Delete, ast.Import, ast.ImportFrom, ast.Global,
           ast.Nonlocal, ast.Break, ast.Continue)


def _padding(length: int) -> str:
    """A comment line of about ``length`` characters, nothing else."""
    return "#" + "".join(secrets.choice(string.ascii_letters) for _ in range(max(1, length))) + "\n"


def _write_like(target: Path, text: str, like: Path) -> None:
    """Write ``text`` with the times of ``like``: a fresh mtime told a mutant
    from the reference, whose copies keep theirs (3.0.18)."""
    target.write_text(text, encoding="utf-8")
    stat = like.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))


class CanaryUnavailable(Exception):
    """No neutral copy can be built for a file the patch changed (AG-046)."""


def _is_probe(node: ast.AST) -> bool:
    return (isinstance(node, (ast.Assign, ast.Delete)) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == _PROBE)


class _WithoutProbes(ast.NodeTransformer):
    """The tree with every probe removed; the copy is neutral when it equals the patch's."""

    def generic_visit(self, node):
        for field, value in ast.iter_fields(node):
            if isinstance(value, list):
                setattr(node, field, [item for item in value if not _is_probe(item)])
        return super().generic_visit(node)


def _clean_start(line: str, col: int) -> bool:
    return line[:col].strip() == ""


def _clean_end(line: str, col: int) -> bool:
    rest = line[col:].strip()
    return rest == "" or rest.startswith("#")


def _indent_of(line: str, col: int) -> str:
    return line[:col]


def _innermost(tree: ast.AST, row: int) -> Optional[ast.AST]:
    best = None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.stmt, ast.excepthandler)):
            continue
        end = getattr(node, "end_lineno", None)
        if end is None or not node.lineno <= row <= end:
            continue
        if best is None or (node.lineno, -end) >= (best.lineno, -best.end_lineno):
            best = node
    return best


class _SharesLine(CanaryUnavailable):
    """The statement the probe would precede does not start its own line."""


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_docstring(node: ast.AST, parent: Optional[ast.AST]) -> bool:
    return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and isinstance(parent, (ast.Module, *_SCOPES)) and parent.body[0] is node)


def _module_head(tree: ast.Module) -> list:
    """The module docstring and the ``from __future__`` imports: they must stay first."""
    body = tree.body
    count = 1 if body and _is_docstring(body[0], tree) else 0
    while (count < len(body) and isinstance(body[count], ast.ImportFrom)
           and body[count].module == "__future__"):
        count += 1
    return body[:count]


def _block_probe(node: ast.AST, row: int, lines: List[str]) -> Tuple[str, int, str]:
    """Probe at the start of the first block of ``node`` that follows ``row``."""
    blocks = [getattr(node, field) for field in ("body", "orelse", "finalbody")
              if isinstance(getattr(node, field, None), list) and getattr(node, field)]
    blocks += [case.body for case in getattr(node, "cases", ()) if case.body]  # ``match``
    following = [block for block in blocks if block[0].lineno > row]
    if not following:
        raise CanaryUnavailable(f"line {row} has no statement after it to probe")
    return _probe_in(min(following, key=lambda b: b[0].lineno), lines)


def _probe_in(block: list, lines: List[str]) -> Tuple[str, int, str]:
    # Probe at the start of ``block``, after a docstring that opens it.
    first = block[0]
    if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)):
        if len(block) == 1:
            # A docstring alone: the probe goes after it, so it stays a docstring.
            line = lines[first.end_lineno - 1]
            if not _clean_end(line, first.end_col_offset):
                raise _SharesLine(f"line {first.end_lineno} shares its line with other code")
            return ("after", first.end_lineno, _indent_of(lines[first.lineno - 1], first.col_offset))
        first = block[1]
    line = lines[first.lineno - 1]
    if not _clean_start(line, first.col_offset):
        raise _SharesLine(f"line {first.lineno} shares its line with other code")
    return ("before", first.lineno, _indent_of(line, first.col_offset))


def _before(node: ast.AST, row: int, lines: List[str], parents: dict, head: list) -> Tuple[str, int, str]:
    """A probe in front of ``node``, or of what holds it, inside the same function.

    Three places cannot take a statement in front of them, and each has its way out:
    the module's docstring and ``__future__`` imports (the probe goes after them),
    a docstring (after it: in front, ``__doc__`` would become ``None``), and a line
    that starts with other code, like ``if x: return y`` or ``a = 1; b = 2`` (in
    front of the statement that starts the line, as long as that one is still
    inside the same function or class).
    """
    if any(node is item for item in head):
        return ("after", head[-1].end_lineno, "")
    parent = parents.get(node)
    if _is_docstring(node, parent) and not isinstance(parent, ast.Module):
        start, end = lines[node.lineno - 1], lines[node.end_lineno - 1]
        if _clean_start(start, node.col_offset) and _clean_end(end, node.end_col_offset):
            return ("after", node.end_lineno, _indent_of(start, node.col_offset))
    current = node
    while True:
        holder = parents.get(current)
        if isinstance(current, ast.stmt):
            block = next((getattr(holder, field) for field in ("body", "orelse", "finalbody")
                          if any(item is current for item in getattr(holder, field, None) or ())),
                         [current])
            starter = next(item for item in block if item.lineno == current.lineno)
            if any(starter is item for item in head):  # ``from __future__ import x; y = 1``
                return ("after", head[-1].end_lineno, "")
            line = lines[starter.lineno - 1]
            head_of_block = line[:_char_col(lines, starter.lineno, starter.col_offset)].strip()
            if (starter.lineno == node.lineno and head_of_block.endswith(":")
                    and head_of_block.startswith(("else", "except", "finally", "case ", "elif "))):
                # In front of the whole ``if`` or ``try`` it would show that one ran,
                # not this branch: it goes on the line, after the colon.
                return ("inline", starter.lineno, str(head_of_block.count(":")))
            if (_clean_start(line, starter.col_offset)
                    and not line[starter.col_offset:].startswith("elif")
                    and not _is_docstring(starter, holder)):  # ``"""doc"""; x = 1``
                return ("before", starter.lineno, _indent_of(line, starter.col_offset))
        if holder is None or isinstance(holder, (ast.Module, *_SCOPES)):
            raise _SharesLine(f"line {row} shares its line with other code")
        current = holder


def _probe_site(tree: ast.AST, lines: List[str], row: int, parents: dict, head: list
                ) -> Tuple[str, int, str]:
    """Where the probe for an edited code row goes: ``(side, row, indent)``."""
    for node in ast.walk(tree):
        decorators = getattr(node, "decorator_list", None)
        if decorators and any(d.lineno <= row <= d.end_lineno for d in decorators):
            return _block_probe(node, row, lines)
    node = _innermost(tree, row)
    if node is None:
        raise CanaryUnavailable(f"line {row} is outside every statement")
    if isinstance(node, _SIMPLE):
        # Before the statement, not after it: a probe after a return or a raise is
        # dead code, which the compiler drops, so the bytecode would not change.
        return _before(node, row, lines, parents, head)
    try:
        return _block_probe(node, row, lines)
    except _SharesLine:
        # A header whose block shares its line, like ``if x: return y``. In front of
        # the header is still the same function; in front of a ``def`` is not.
        if isinstance(node, _SCOPES):
            raise
        return _before(node, row, lines, parents, head)


#: Headers whose line runs whenever the statement is reached: its condition,
#: iterable, context or subject is evaluated there.
_EVALUATED = (ast.If, ast.While, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.Match)


def _is_elif(node: ast.AST, parents: dict, lines: List[str]) -> bool:
    holder = parents.get(node)
    return (isinstance(node, ast.If) and isinstance(holder, ast.If) and len(holder.orelse) == 1
            and holder.orelse[0] is node
            and lines[node.lineno - 1][node.col_offset:].startswith("elif"))


def _later_elifs(node: ast.If, parents: dict, lines: List[str]) -> List[ast.If]:
    # The ``elif`` branches after ``node``, in order.
    after = node.orelse[0] if len(node.orelse) == 1 and _is_elif(node.orelse[0], parents, lines) else None
    return [] if after is None else [after, *_later_elifs(after, parents, lines)]


def _header_sites(tree: ast.AST, lines: List[str], row: int, parents: dict, head: list
                  ) -> List[Tuple[str, int, str]]:
    # More probes for a row of a header that is evaluated: ``(side, row, indent)``.
    #
    # The probe :func:`_probe_site` puts at the start of the block runs only when
    # the block does. A condition that was evaluated and false read as a line that
    # never ran (4.1.0): ``if not equivalent(a, b): raise`` changed to stop raising
    # is covered only when the test goes the way the fix stopped. Each of these
    # runs when the header itself does. None is required: one that cannot be
    # placed leaves the row to the probe in its block, as before.
    node = _innermost(tree, row)
    if not isinstance(node, _EVALUATED):
        return []
    # A ``match`` has its cases where the others have a block.
    inner = [case.pattern for case in node.cases] if isinstance(node, ast.Match) else node.body
    if not node.lineno <= row < inner[0].lineno:
        return []
    sites = []
    if not _is_elif(node, parents, lines):
        try:
            sites.append(_before(node, row, lines, parents, head))
        except CanaryUnavailable:
            pass
        return sites
    # No statement goes in front of an ``elif``. Its condition was evaluated
    # when a later branch runs, or the ``else`` -- one added for the probe alone
    # when the chain has none, which removing the probes gives back as no
    # ``else`` at all.
    later = _later_elifs(node, parents, lines)
    for branch in later:
        try:
            sites.append(_probe_in(branch.body, lines))
        except CanaryUnavailable:
            pass
    chain = later[-1] if later else node
    if chain.orelse:
        try:
            sites.append(_probe_in(chain.orelse, lines))
        except CanaryUnavailable:
            pass
        return sites
    indent = lines[chain.lineno - 1][:chain.col_offset]
    first = chain.body[0]
    inner = lines[first.lineno - 1][:first.col_offset]
    if first.lineno == chain.lineno or not _clean_start(inner, first.col_offset):
        inner = indent + "    "
    sites.append(("else", chain.body[-1].end_lineno, indent + "\0" + inner))
    return sites


def _fstring_spans(source: str) -> List[Tuple[Tuple[int, int], Tuple[int, int]]]:
    """Outermost f-strings as ``(start, end)`` positions; Python 3.12+ tokenizes inside them."""
    start_type = getattr(tokenize, "FSTRING_START", None)
    if start_type is None:
        return []  # one STRING token each: no operator inside is a token of its own
    spans, stack = [], []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == start_type:
            stack.append(tok.start)
        elif tok.type == tokenize.FSTRING_END and stack:
            begin = stack.pop()
            if not stack:
                spans.append((begin, tok.end))
    return spans


def canary_source(source: str, edited: set, witness: Optional[str] = None,
                  sites_out: Optional[Dict[str, set]] = None, also: AbstractSet[int] = frozenset()
                  ) -> Optional[str]:
    """``source`` with a neutral change after every logical line that holds an edited row.

    Three kinds of change, all invisible to what the code computes:

    - a comment at the end of each such logical line, which changes the text of
      the code (a claim that hashes the file or reads it with
      ``inspect.getsource`` fails on it);
    - a space after each token on an edited row that a mutant would swap, which
      changes the text *inside* the line (a claim that looks for a piece of it,
      like ``"a + b" in source``, fails on it -- the comment leaves that intact);
    - an assignment to ``__adversary_probe__``, deleted on the same line, after
      each statement the patch wrote (or at the start of the block that follows
      a header), which changes the tree and the bytecode (a claim that hashes
      ``ast.dump`` or ``__code__.co_code`` fails on it). Text alone does not.

    A claim that fails on this copy reads the code, not what it does (AG-046).
    With ``witness``, each probe's value records, once per process, that it ran
    (4.1.0): the gate's own word on which changed lines the claims executed,
    which the coverage report alone no longer gives. It shows execution, not
    that a claim checks the result.
    One that normalizes the text before comparing, or reads one expression of
    the tree, can still pass: the copy narrows what a reading claim can do, it
    does not prove a claim is not one.
    The copy is returned only when removing the probes gives back the patch's
    own tree, so it differs from the patch by the probes and nothing else.
    ``None`` when the patch wrote no code line at all: nothing to probe.
    Raises ``CanaryUnavailable`` when the copy cannot be built, so the claims
    cannot be told apart from ones that read the code -- that is never a pass.
    """
    # ``also`` are rows the caller's diff counts as changed and ``edited`` does
    # not, a line moved past another: probed when a probe fits, nothing more.
    lines = source.split("\n")
    first_row: Optional[int] = None
    cuts: List[Tuple[int, int]] = []
    code_rows: set = set()
    every_code_row: set = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in (tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING):
                continue
            if tok.type == tokenize.ENDMARKER:
                break
            if first_row is None:
                first_row = tok.start[0]
            if tok.type == tokenize.NEWLINE:
                logical = set(range(first_row, tok.start[0] + 1))
                every_code_row |= logical
                if logical & edited:
                    cuts.append(tok.start)
                    code_rows |= logical
                first_row = None
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        raise CanaryUnavailable(f"the file cannot be tokenized: {exc}") from exc
    if not cuts:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise CanaryUnavailable(f"the file does not parse: {exc}") from exc
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    head = _module_head(tree)
    # The probes each edited row needs, then the ones that only add a witness:
    # a header's (4.1.0) and those of the rows in ``also``. Only the first kind
    # can make the copy unavailable.
    required: Dict[Tuple[str, int], str] = {}
    rows_at: Dict[Tuple[str, int], set] = {}
    extra: Dict[Tuple[str, int], str] = {}
    extra_rows: Dict[Tuple[str, int], set] = {}
    for row in sorted(code_rows & set(edited)):
        side, at, indent = _probe_site(tree, lines, row, parents, head)
        required[(side, at)] = indent
        rows_at.setdefault((side, at), set()).add(row)
        for side, at, indent in _header_sites(tree, lines, row, parents, head):
            extra.setdefault((side, at), indent)
            extra_rows.setdefault((side, at), set()).add(row)
    for row in sorted((every_code_row & set(also)) - set(edited)):
        try:
            found = [_probe_site(tree, lines, row, parents, head),
                     *_header_sites(tree, lines, row, parents, head)]
        except CanaryUnavailable:
            continue
        for side, at, indent in found:
            extra.setdefault((side, at), indent)
            extra_rows.setdefault((side, at), set()).add(row)
    # A claim can read a *piece* of a changed line, too: every mutant swaps a
    # token inside it, so a substring that spans one fails on every mutant and
    # scores 1.0 while checking nothing -- the comment at the end of the line
    # left that substring intact (3.0.3). A space after each token a mutant
    # would swap breaks it, and changes nothing the code computes. Inside an
    # f-string a space could change what ``{x=}`` prints: those are left alone.
    spans = _fstring_spans(source)
    edits = [(row, col, _CANARY) for row, col in cuts]
    edits += [(site[1][0], site[1][1], " ") for site in _mutants_in(source, 10_000)
              if site[0][0] in edited and not any(a <= site[0] < b for a, b in spans)]
    for row, col, text in sorted(edits, key=lambda edit: (edit[0], edit[1]), reverse=True):
        line = lines[row - 1]
        lines[row - 1] = line[:col] + text + line[col:]
    for sites in ({**extra, **required}, required):
        result = _with_probes(lines, sites, {key: rows_at.get(key, set()) | extra_rows.get(key, set())
                                             for key in sites}, witness, tree)
        if result is not None:
            text, stands_for = result
            if sites_out is not None:
                sites_out.update(stands_for)
            return text
    raise CanaryUnavailable("the probes do not parse, or the copy differs from the patch by more than them")


def _with_probes(lines: List[str], sites: Mapping[Tuple[str, int], str],
                 rows_at: Mapping[Tuple[str, int], set], witness: Optional[str],
                 tree: ast.AST) -> Optional[Tuple[str, Dict[str, set]]]:
    # The lines with a probe at each site, and the rows each probe stands for;
    # ``None`` when the result is not the patch's tree plus probes.
    # Insertion points are found on the original lines; the comments do not move a line.
    # With ``witness`` (the file's path), each probe also records that it ran (4.1.0).
    # At one place an added ``else`` comes first, right after the block it closes.
    inserts = []
    probed = list(lines)
    stands_for: Dict[str, set] = {}
    for index, (side, at) in enumerate(sites):
        value = "0" if witness is None else _witness_value(witness, index)
        stands_for[str(index)] = set(rows_at[(side, at)])
        if side == "inline":  # ``sites`` holds how many colons the block's head has
            cut = -1
            for _ in range(int(sites[(side, at)])):
                cut = probed[at - 1].index(":", cut + 1)
            line = probed[at - 1]
            probed[at - 1] = f"{line[:cut + 1]} {_probe_line(value)};{line[cut + 1:]}"
        elif side == "else":
            outer, inner = sites[(side, at)].split("\0")
            inserts.append((at, 0, f"{outer}else:\n{inner}{_probe_line(value)}"))
        else:
            inserts.append((at if side == "after" else at - 1, 1, sites[(side, at)] + _probe_line(value)))
    for index, _, text in sorted(inserts, reverse=True):
        probed.insert(index, text)
    result = "\n".join(probed)
    try:
        neutral = ast.parse(result)
    except SyntaxError:
        return None
    if ast.dump(_WithoutProbes().visit(neutral)) != ast.dump(tree):
        return None
    return result, stands_for


#: A file the patch added is paired with the baseline file it most resembles
#: when at least this share of its lines match (git's own rename threshold).
PAIRING_THRESHOLD = 0.5
#: Past these sizes the comparison is not attempted and the added file stays
#: unmutated, as before -- never "all new", which could score a renamed module's
#: untouched code.
_PAIRING_MAX_FILES = 400
_PAIRING_MAX_LINES = 5000


def pair_added_file(rel: str, source: str, baseline_dir: Path) -> Tuple[Optional[str], str, float, bool]:
    """``(paired_path, baseline_text, similarity, comparable)`` for a file the patch added.

    Only the lines the patch wrote are mutation targets, and for an added file
    that is "every line" *unless* it is a renamed or copied module: a patch
    that moves ``pkg/a.py`` to ``pkg/b.py`` and edits one line wrote one line,
    and mutating the rest would score code nobody changed -- tests of the old
    module would kill those mutants and report strength for a diff nobody
    checked. So the added file is compared with every baseline source file and
    diffed against the most similar one when it resembles it enough.
    ``comparable`` is False when the comparison was too large to run.
    """
    new_lines = source.splitlines()
    candidates = [p for p in _python_files(Path(baseline_dir))]
    if len(candidates) > _PAIRING_MAX_FILES or len(new_lines) > _PAIRING_MAX_LINES:
        return None, "", 0.0, False
    best: Tuple[Optional[str], str, float] = (None, "", 0.0)
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        old_lines = text.splitlines()
        if len(old_lines) > _PAIRING_MAX_LINES:
            return None, "", 0.0, False
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        if matcher.real_quick_ratio() < best[2] or matcher.quick_ratio() < best[2]:
            continue
        ratio = matcher.ratio()
        if ratio > best[2]:
            best = (path.relative_to(Path(baseline_dir)).as_posix(), text, ratio)
    if best[0] is not None and best[2] >= PAIRING_THRESHOLD:
        return best[0], best[1], round(best[2], 3), True
    return None, "", round(best[2], 3), True


# ----------------------------------------------------------------------
# what to break
# ----------------------------------------------------------------------
_TRIVIA = frozenset({tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT})


def _is_operand_end(token: Optional[tokenize.TokenInfo]) -> bool:
    """Whether ``token`` can end the left operand of a binary operator."""
    if token is None:
        return False
    if token.type in (tokenize.NUMBER, tokenize.STRING):
        return True
    if token.type == tokenize.NAME:
        return not keyword.iskeyword(token.string) or token.string in ("True", "False", "None")
    return token.type == tokenize.OP and token.string in _OPERAND_END


def _number_mutation(text: str) -> Optional[str]:
    """``n`` -> ``n + 1`` for an integer literal, or ``None``.

    Until 3.0.11 no mutant touched a constant, so on a patch that only swapped
    an operator the one mutant was the baseline itself, and a test asserting
    ``!= 1`` scored the same as one asserting ``== 3``. Integers only: a float
    or complex literal moved by one is often a value no test pins.
    """
    try:
        value = int(text, 0)
    except ValueError:
        return None
    return str(value + 1)


def _mutants_in(source: str, limit: int, constants: bool = False) -> List[Mutation]:
    """Ordered, deterministic mutation sites in one module.

    ``constants`` adds :func:`_number_mutation`; off by default (3.0.11): a
    literal no test can observe, a timeout or a buffer size, survives and is
    counted against the tests, so turning it on changes verdicts.
    """
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError, ValueError):
        return []

    found: List[Mutation] = []
    previous: Optional[tokenize.TokenInfo] = None
    for token in tokens:
        replacement: Optional[str] = None
        if token.type == tokenize.OP:
            replacement = _OPERATOR_MUTATIONS.get(token.string)
            if replacement is not None and token.string in _BINARY_ONLY and not _is_operand_end(previous):
                replacement = None
        elif token.type == tokenize.NAME:
            replacement = _KEYWORD_MUTATIONS.get(token.string)
        elif token.type == tokenize.NUMBER:
            replacement = _number_mutation(token.string) if constants else None
        if token.type not in _TRIVIA:
            previous = token
        if replacement is None:
            continue
        found.append((token.start, token.end, replacement))
        if len(found) >= limit:
            break
    return found


_COMPOUND = (ast.If, ast.While, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.Try,
             ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
#: Compound as well, and with no mutation of their own on every Python here.
_MORE_COMPOUND = tuple(getattr(ast, name) for name in ("TryStar", "Match") if hasattr(ast, name))
#: Statements that carry no behaviour of their own to break.
_INERT = (ast.Pass, ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal)


#: Decorators whose removal changes no result a test can see -- a cache, or a
#: wrapper's metadata: breaking them would be an equivalent mutant, a survivor
#: that blames the tests for nothing.
_EQUIVALENT_DECORATORS = frozenset({"cache", "lru_cache", "wraps"})


def _decorator_name(node: ast.expr) -> str:
    """``functools.lru_cache(maxsize=8)`` -> ``lru_cache``."""
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _statement_sites(source: str, edited: set, operator_rows: set,
                     skip: Tuple[type, ...] = ()) -> Tuple[Dict[int, List[Mutation]], List[int]]:
    """A site for every changed statement that has no operator site.

    Returns ``(sites by line, uncovered lines)``. A changed statement -- the
    lines it spans, or a compound statement's header -- needs at least one
    mutation site inside it for a census to cover the change. Statements the
    operator scan already reached are left alone; for the others the change
    itself is broken: a ``return``'s value becomes ``None``, an ``if``/``while``
    condition is negated, a ``for`` iterates nothing, any other statement is
    deleted (``pass``). Headers of ``def``/``class``/``with``/``except`` have no
    such mutation: their lines come back as *uncovered*, and a census that
    leaves a changed line uncovered is not one. Docstrings, ``pass``, a bare
    ``try:`` and imports carry nothing to break and need no site.

    Outside a census the same sites break the lines no operator reaches: on
    3.0.3 ``return a`` -> ``return b`` merged beside a tested line, unmutated.
    ``skip`` leaves out the statements whose deletion no test should be asked
    to notice -- a call on its own line, such as a log call; their lines come
    back as uncovered. Columns are characters (``ast`` counts
    UTF-8 bytes), so a line with an accent is broken where it should be.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}, sorted(edited)
    lines = source.split("\n")

    def where(node: ast.AST) -> Tuple[Tuple[int, int], Tuple[int, int]]:
        return ((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                (node.end_lineno, _char_col(lines, node.end_lineno, node.end_col_offset)))

    sites: Dict[int, List[Mutation]] = {}
    uncovered: List[int] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            # What a header carries that its body does not: decorators, default
            # values and base classes. They run when the module is imported,
            # so line coverage counts them as run with no test looking; until
            # 3.0.7 a changed one had no mutant at all (a decorator line was in
            # no statement's span, so it was not even listed as unmutated).
            parts: List[Tuple[ast.expr, str]] = [(d, "(lambda f: f)") for d in node.decorator_list
                                                 if _decorator_name(d) not in _EQUIVALENT_DECORATORS]
            if isinstance(node, ast.ClassDef):
                parts += [(b, "object") for b in node.bases]
            else:
                parts += [(d, "None") for d in [*node.args.defaults, *node.args.kw_defaults]
                          if d is not None and not (isinstance(d, ast.Constant) and d.value is None)]
            for expr, replacement in parts:
                if expr.lineno in edited and expr.lineno not in operator_rows:
                    sites.setdefault(expr.lineno, []).append((*where(expr), replacement))
        if not isinstance(node, ast.stmt) or isinstance(node, _INERT):
            continue
        # Which errors an ``except`` takes is no statement and has no operator:
        # up to 4.1.0 a changed one was neither broken nor listed.
        for handler in node.handlers if isinstance(node, ast.Try) else ():
            uncovered.extend(edited.intersection(
                range(handler.lineno, (handler.type.end_lineno if handler.type else handler.lineno) + 1)))
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue  # a docstring
        if isinstance(node, ast.Try):
            continue  # ``try:`` says nothing by itself; its body and its handlers are judged above and below
        if isinstance(node, _COMPOUND):
            body = getattr(node, "body", None) or []
            last = (body[0].lineno - 1) if body else node.lineno
            span = set(range(node.lineno, max(node.lineno, last) + 1))
        else:
            span = set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
        if not (span & edited) or (span & operator_rows):
            continue
        if isinstance(node, skip):
            uncovered.extend(sorted(span & edited))
            continue
        mutation: Optional[Mutation] = None
        if isinstance(node, (ast.If, ast.While)):
            text = ast.get_source_segment(source, node.test)
            if text is not None:
                mutation = (*where(node.test), f"not ({text})")
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            mutation = (*where(node.iter), "()")
        elif isinstance(node, ast.Return) and node.value is not None and not (
            isinstance(node.value, ast.Constant) and node.value.value is None
        ):
            mutation = (*where(node.value), "None")
        elif not isinstance(node, _COMPOUND) and not isinstance(node, ast.Return):
            mutation = (*where(node), "pass")
        if mutation is None:
            # A header whose decorator, default or base got a site above is broken.
            uncovered.extend(row for row in sorted(span & edited) if row not in sites)
        else:
            sites.setdefault(mutation[0][0], []).append(mutation)
    return sites, sorted(set(uncovered))


def _assert_sites(source: str, edited: set, in_tests: bool = False) -> List[Mutation]:
    """Each changed ``assert``, worked out and not checked; it survives where no claim makes it fail."""
    # Not the question asked of other lines. An operator mutant turns the check
    # around and stops the tested input, which says the ``assert`` runs and not
    # that a claim ever saw it stop anything. The expression stays: with it gone,
    # ``assert (n := size(x))`` would be noticed for the ``n`` read below it.
    # ``in_tests`` gives those of the ``test_`` functions instead: a test's own
    # check is there to pass, and no test is asked to make it fail.
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    lines = source.split("\n")
    tests = {id(node) for function in ast.walk(tree)
             if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) and function.name.startswith("test")
             for node in ast.walk(function)}
    return sorted(((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                   (node.end_lineno, _char_col(lines, node.end_lineno, node.end_col_offset)),
                   f"({ast.get_source_segment(source, node.test)})")
                  for node in ast.walk(tree)
                  if isinstance(node, ast.Assert) and edited & set(range(node.lineno, node.end_lineno + 1))
                  and (not in_tests or id(node) in tests))


def _optimized_away(source: str, edited: set, tests_apart: bool = False) -> List[int]:
    """First line of each changed statement ``python -O`` leaves out, or reads ``__debug__``."""
    # A claim that sees an ``assert`` stop something shows it matters, and it
    # stops nothing under ``-O``: there the code answers what it refused here.
    # The two are what the language drops; the compiler says what goes with them.
    # ``tests_apart`` leaves out the ``test_`` functions, whose checks pytest keeps.
    def lines(level: int) -> set:
        found, codes = set(), [compile(source, "<patch>", "exec", dont_inherit=True, optimize=level)]
        while codes:
            code = codes.pop()
            found |= {row for _, _, row in code.co_lines() if row}
            codes += [one for one in code.co_consts if isinstance(one, type(code))]
        return found

    try:
        tree = ast.parse(source)
        gone = lines(0) - lines(1)
    except (SyntaxError, ValueError):
        return []
    skipped = {row for function in ast.walk(tree) if tests_apart
               and isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) and function.name.startswith("test")
               for row in range(function.lineno, function.end_lineno + 1)}
    rows = {row for row in gone & edited}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) or (isinstance(node, ast.Name) and node.id == "__debug__"):
            span = set(range(node.lineno, node.end_lineno + 1))
            if span & edited:
                rows = (rows - span) | {node.lineno}
    return sorted(rows - skipped)


#: ``try``, and ``try`` with ``except*`` (Python 3.11).
_TRIES = tuple(getattr(ast, name) for name in ("Try", "TryStar") if hasattr(ast, name))


def _refuses(node: ast.AST, harmless: AbstractSet[int] = frozenset()) -> bool:
    """Whether ``node`` holds an ``assert``, a ``raise`` or a call made for what it does."""
    return any(isinstance(one, (ast.Assert, ast.Raise)) or (
        isinstance(one, ast.Expr) and isinstance(one.value, (ast.Call, ast.Await)) and id(one) not in harmless)
        for one in ast.walk(node))


def _harmless(tree: ast.AST) -> AbstractSet[int]:
    """The statements that only print: they stop nobody.

    Filling a list is not one of them. ``errors.append("blocked")`` is how a
    function that returns ``errors`` refuses, and nothing here tells it from a
    list of results.
    """
    found = set()
    own = any("print" in _binds(node) for node in ast.walk(tree))
    for node in ast.walk(tree):
        call = _bare_call(node)
        if (not own and call and isinstance(call.func, ast.Name) and call.func.id == "print"
                and not any(isinstance(one, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr))
                            for part in [*call.args, *call.keywords] for one in ast.walk(part))):
            found.add(id(node))
    return found


def _older_checks(before: str, tree: ast.AST) -> set:
    """The rows of each check the baseline already had, by its code and not by how its line reads.

    ``check(user)  # still`` and ``check(user,)`` are lines the patch wrote and
    the same check. So is one with other arguments, when the function calls it
    no more often than it did, and the same call kept in a name, a list or a
    ``lambda`` (``ok = check(user)``): what counts is the call.
    """
    try:
        old = ast.parse(before)
    except (SyntaxError, ValueError):
        return set()

    def checks(root: ast.AST, harmless: AbstractSet[int]) -> List[ast.stmt]:
        return [node for node in ast.walk(root) if isinstance(node, ast.stmt) and _refuses(node, harmless)
                and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]

    def asks(node: ast.stmt) -> str:
        """What a single statement calls or raises, or ``""``."""
        value = node.value if isinstance(node, ast.Expr) else node.exc if isinstance(node, ast.Raise) else None
        value = value.value if isinstance(value, ast.Await) else value
        return "" if value is None else f"{type(node).__name__} {ast.unparse(value.func if isinstance(value, ast.Call) else value)}"

    were, are = _harmless(old), _harmless(tree)
    had = {ast.dump(node) for node in checks(old, were)}
    found = [node for node in checks(tree, are) if ast.dump(node) in had]
    for was, now in _same_functions(_functions(old), _functions(tree)).values():
        times = Counter(map(asks, checks(was, were)))
        mine = [(node, asks(node)) for node in checks(now, are)]
        again = Counter(what for _, what in mine)
        found += [node for node, what in mine if what and again[what] <= times[what]]
        alone = [one for one in map(_bare_call, checks(was, were)) if one]
        same, names = {ast.dump(one) for one in alone}, {ast.unparse(one.func) for one in alone}
        often = [Counter(ast.unparse(one.func) for one in ast.walk(side) if isinstance(one, ast.Call)) for side in (was, now)]
        # Still made on the way through the function, it was not put anywhere.
        kept = [one for one in now.body if not hasattr(one, "body")]  # type: ignore[attr-defined]
        stays = {ast.dump(call) for one in kept for call in _own_calls(one)}
        for node in ast.walk(now):
            for call in _own_calls(node) if isinstance(node, ast.stmt) and node is not now else ():
                what = ast.unparse(call.func)
                if ast.dump(call) in (same if node in kept else same - stays) or (what in names and often[1][what] <= often[0][what]):
                    found.append(call if hasattr(node, "body") or hasattr(node, "cases") else node)
    return {row for node in found for row in range(node.lineno, node.end_lineno + 1)}


def _bare_call(node: ast.AST) -> Optional[ast.Call]:
    """The call a statement is made of (``check(user)``, ``await check(user)``), or ``None``."""
    value = node.value if isinstance(node, ast.Expr) else None
    value = value.value if isinstance(value, ast.Await) else value
    return value if isinstance(value, ast.Call) else None


def _own_calls(node: ast.stmt) -> List[ast.Call]:
    """The calls in a statement itself, and not in the statements under it."""
    calls, left = [], [child for child in ast.iter_child_nodes(node)]
    while left:
        one = left.pop()
        if isinstance(one, (ast.stmt, ast.excepthandler, ast.match_case)):
            continue
        calls += [one] if isinstance(one, ast.Call) else []
        left += ast.iter_child_nodes(one)
    return calls


def _asks_older(node: ast.stmt, aged: AbstractSet[int]) -> bool:
    """Whether a statement is, or asks in its first lines, a check the baseline had."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    body = getattr(node, "body", None) or [case.pattern for case in getattr(node, "cases", ())]
    last = max(node.lineno, body[0].lineno - 1) if body else node.end_lineno
    return set(range(node.lineno, last + 1)) <= aged


def _holds_older(node: ast.AST, aged: AbstractSet[int]) -> bool:
    """Whether a statement in ``node``, however deep, is one of those."""
    return any(isinstance(one, ast.stmt) and _asks_older(one, aged) for one in ast.walk(node))


def _binds(node: ast.AST) -> set:
    """The names ``node`` itself gives a value to."""
    if isinstance(node, ast.Name):
        return set() if isinstance(node.ctx, ast.Load) else {node.id}
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _imported(node.names)
    return {name for name in (getattr(node, "arg", None) if isinstance(node, ast.arg) else None,
                              getattr(node, "name", None), getattr(node, "rest", None)) if isinstance(name, str)}


def _rebound_sites(source: str, edited: set, aged: AbstractSet[int] = frozenset()) -> List[Mutation]:
    """Each value the patch gives to something an older check then reads, given to another name.

    ``name, user = user, "root"`` above ``assert user == "root"``: the check
    runs, and is asked about somebody else. Deleting the line was noticed for
    ``name``; only what the check reads is taken back here.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    lines, sites, harmless = source.split("\n"), [], _harmless(tree)
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
            continue
        inner = {id(one) for node in ast.walk(function) if node is not function
                 and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)) for one in ast.walk(node)}
        own = [node for node in ast.walk(function) if id(node) not in inner]
        # What each older check reads; an ``if`` over one asks its condition.
        checks = [(node, {ast.unparse(one) for one in ast.walk(node) if isinstance(one, (ast.Name, ast.Attribute, ast.Subscript))
                                 and isinstance(one.ctx, ast.Load)})
                  for node in own if isinstance(node, ast.stmt) and node is not function
                  and (_refuses(node, harmless) or _holds_older(node, aged))
                  and not set(range(node.lineno, node.end_lineno + 1)) & (edited - aged)]
        whole = {id(node.target): node for node in own if isinstance(node, ast.AugAssign)}
        # Written below the check, a loop brings it up for the next turn.
        turns = [{id(one) for one in ast.walk(node)} for node in own if isinstance(node, (ast.For, ast.AsyncFor, ast.While))]
        for node in own:
            if (isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store) and node.lineno in edited
                    and any(ast.unparse(node) in read and ((check.lineno, check.col_offset) > (node.lineno, node.col_offset) or any(
                        id(node) in turn and id(check) in turn for turn in turns)) for check, read in checks)):
                # ``user += "x"`` under another name would stop on the name.
                spot = whole.get(id(node), node)
                sites.append(((spot.lineno, _char_col(lines, spot.lineno, spot.col_offset)),
                              (spot.end_lineno, _char_col(lines, spot.end_lineno, spot.end_col_offset)),
                              "pass" if spot is not node else "_not_for_the_check"))
            # ``roles.add("admin")`` above ``if "admin" not in roles:`` gives it no other name.
            call = node.value if isinstance(node, ast.Expr) else None
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and node.lineno in edited - aged
                    and any(ast.unparse(call.func.value) in read and check.lineno > node.end_lineno for check, read in checks)):
                sites.append(((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                              (node.end_lineno, _char_col(lines, node.end_lineno, node.end_col_offset)), "pass"))
    # The whole function written again below, without its check: the old one is
    # still in the file, and the name now means the new one.
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for holder in ast.walk(tree):
        body = getattr(holder, "body", None)
        for at, node in enumerate(body if isinstance(body, list) else ()):
            if (isinstance(node, kinds) and node.lineno in edited
                    and any(isinstance(one, kinds) and one.name == node.name and one.lineno not in edited and _refuses(one)
                            for one in body[:at])):
                found = re.compile(r"(?:def|class)\s+(" + re.escape(node.name) + r")\b").search(lines[node.lineno - 1], 0)
                if found:
                    sites.append(((node.lineno, found.start(1)), (node.lineno, found.end(1)), "_not_for_the_check"))
    return sorted(set(sites))


def _leaving_sites(source: str, edited: set, any_code: bool = False,
                   aged: AbstractSet[int] = frozenset()) -> List[Mutation]:
    """``pass`` for each changed ``return``/``raise``/``break``/``continue`` that leaves before an older check.

    ``return key`` written above ``assert user == "root"`` deletes nothing and
    changes nothing the check says: it stays in the file and no longer runs
    (4.2.1). ``pass`` and not an empty line, so that the code goes on to it;
    a syntax error would say nothing of the claims.
    """
    # Only over something that can refuse: an ``assert``, a ``raise``, or a call
    # made for what it does (``check(user)``). A shortcut over a computation
    # (``if not items: return []``) gives what the code below it gives, and no
    # claim can tell them apart. ``any_code`` drops that condition, to measure it.
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    lines, sites, harmless = source.split("\n"), [], _harmless(tree)

    def visit(block: List[ast.stmt], after: List[ast.stmt]) -> None:
        for at, node in enumerate(block):
            below = block[at + 1:] + after
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit(node.body, [])
                continue
            if isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                span = set(range(node.lineno, node.end_lineno + 1))
                old = [one for one in below if not set(range(one.lineno, one.end_lineno + 1)) & span
                       and not set(range(one.lineno, one.end_lineno + 1)) <= edited - aged]
                if span & edited and old and (any_code or any(_refuses(one, harmless) or _holds_older(one, aged) for one in old)):
                    sites.append(((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                                  (node.end_lineno, _char_col(lines, node.end_lineno, node.end_col_offset)), "pass"))
            if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                below = node.body + below  # the next turns are left out as well
            for name in ("body", "orelse", "finalbody"):
                # Leaving a ``finally`` drops what the ``try`` over it refused.
                over = [*getattr(node, "body", []), *getattr(node, "orelse", [])] if name == "finalbody" else []
                visit(getattr(node, name, None) or [], over + below)
            for part in [*getattr(node, "handlers", ()), *getattr(node, "cases", ())]:
                visit(part.body, below)

    visit(tree.body, [])
    return sorted(set(sites))


def _around_sites(before: str, source: str, edited: set) -> List[Mutation]:
    """Each older check the patch put inside something that may skip it, made to run every time.

    ``if user != "zz9":`` over ``check(user)``: a claim that sees anybody else
    refused kills the condition turned around, and nobody asked about zz9
    (4.2.1). A condition is made to go through the check; before a loop, a
    ``match``, a ``try`` or a function inside the function, the check runs once
    by itself. Indented, it is still the older one.
    """
    try:
        tree, had = ast.parse(source), Counter(line.strip() for line in before.split("\n"))
    except (SyntaxError, ValueError):
        return []
    lines, sites, harmless, aged = source.split("\n"), [], _harmless(tree), _older_checks(before, tree)
    now = Counter(line.strip() for line in lines)
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    inner = {id(one) for node in ast.walk(tree) if isinstance(node, functions)
             for one in ast.walk(node) if one is not node}

    def with_its_names(node: ast.AST, block: Sequence[ast.stmt], held: ast.stmt) -> List[ast.stmt]:
        """``held`` and what the block sets for it first; empty when only the construct gives it a name."""
        within = {id(one) for one in ast.walk(node)}
        inside = {name for one in ast.walk(node) for name in _binds(one)}
        # In the same function: a ``who`` of another one gives this one nothing.
        around = [one for one in ast.walk(tree) if isinstance(one, functions) and one is not node
                  and one.lineno <= node.lineno and node.end_lineno <= one.end_lineno]  # type: ignore[operator]
        home = max(around, key=lambda one: one.lineno) if around else tree
        inside -= {name for one in ast.walk(home) if id(one) not in within for name in _binds(one)}
        parts, need = [held], {one.id for one in ast.walk(held) if isinstance(one, ast.Name)} & inside
        for one in reversed(block[:list(block).index(held)]):
            gives = {name for part in ast.walk(one) for name in _binds(part)}
            if gives & need:
                parts.insert(0, one)
                need = (need - gives) | {part.id for part in ast.walk(one) if isinstance(part, ast.Name)} & inside - gives
        return [] if need - {name for one in ast.walk(held) for name in _binds(one)} else parts

    def is_older(one: ast.AST) -> bool:
        return isinstance(one, ast.stmt) and (_asks_older(one, aged) or _refuses(one, harmless) and all(
            row in aged or had[lines[row - 1].strip()] for row in range(one.lineno, one.end_lineno + 1)))

    def older(block: Sequence[ast.stmt]) -> Optional[ast.stmt]:
        """The first statement of ``block`` that holds an older check, however deep."""
        return next((top for top in block if any(map(is_older, ast.walk(top)))), None)

    def asked(block: Sequence[ast.stmt]) -> set:
        """What the older checks in ``block`` are: the calls they make, or the whole statement."""
        return {ast.dump(part) for top in block for one in ast.walk(top) if is_older(one)
                for part in (_own_calls(one) or ([] if hasattr(one, "body") or hasattr(one, "cases") else [one]))}  # type: ignore[arg-type]

    for node in ast.walk(tree):
        blocks: List[List[ast.stmt]] = []
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)) or (isinstance(node, functions) and id(node) in inner):
            blocks = [node.body]
        elif isinstance(node, ast.Match):
            blocks = [case.body for case in node.cases]
        elif isinstance(node, _TRIES) and any(not isinstance(one.body[-1], ast.Raise) for one in node.handlers):
            blocks = [node.body]
        elif not isinstance(node, ast.If):
            continue
        head = lines[node.lineno - 1].strip()
        if node.lineno not in edited or now[head] <= had[head]:
            continue  # as old as the check: only moved, or indented
        if isinstance(node, ast.If):
            # ``check(user)`` on one side and ``log(user)`` on the other are two
            # checks: each side is made to run for what only it asks.
            inside, outside = asked(node.body), asked(node.orelse)
            sites += [_forced(lines, node.test, answer)
                      for answer, asks in ((True, inside - outside), (False, outside - inside)) if asks]
            continue
        for block, held in [(block, older(block)) for block in blocks]:
            parts = with_its_names(node, block, held) if held is not None else []
            if not parts:
                continue  # a loop's own variable: its header put back asks instead
            column = len(lines[node.lineno - 1]) - len(lines[node.lineno - 1].lstrip())
            deeper = len(lines[parts[0].lineno - 1]) - len(lines[parts[0].lineno - 1].lstrip()) - column
            text = [line[deeper:] if not line[:deeper].strip() else line
                    for part in parts for line in lines[part.lineno - 1:part.end_lineno]]
            top = min([node.lineno, *(one.lineno for one in getattr(node, "decorator_list", []))])
            site = ((top, 0), (top, 0), "\n".join(text) + "\n")
            try:
                compile("\n".join(_apply(lines, *site)), "<check>", "exec", dont_inherit=True)
            except (SyntaxError, ValueError):
                continue
            sites.append(site)
    return sorted(set(sites))


def _forced(lines: Sequence[str], test: ast.expr, answer: bool) -> Mutation:
    """The condition ``test``, asked as before and then taken for ``answer``.

    Asked, because ``(m := user.lower())`` gives a name the body reads; with
    room around it, because ``if(a)!=b:`` begins at the parenthesis.
    """
    start = (test.lineno, _char_col(lines, test.lineno, test.col_offset))
    end = (test.end_lineno, _char_col(lines, test.end_lineno, test.end_col_offset))
    block = list(lines[start[0] - 1:end[0]])
    block[-1] = block[-1][:end[1]]
    block[0] = block[0][start[1]:]
    text = "\n".join(block)
    return (start, end, f" (({text}) or True) " if answer else f" (({text}) and False) ")


def _passed_by_sites(before: str, source: str, edited: set) -> List[Mutation]:
    """``True`` for the condition of each ``if`` the patch wrote with no ``else``; it survives where no claim passes it by.

    Line coverage sees who goes in. ``if user != "zz9":`` over the older code
    has every line run, a claim that sees somebody refused kills the condition
    turned around, and that zz9 is no longer asked shows nowhere (4.2.1). One
    question for whatever is under the ``if``: a check, a ``return False``, a
    ``lambda`` made above it. Of 75 pull requests to sympy it held none that
    was not held already.
    """
    try:
        old, tree = ast.parse(before), ast.parse(source)
    except (SyntaxError, ValueError):
        return []

    def conditions(root: ast.AST) -> Dict[int, Tuple[str, str, ast.If]]:
        """Each such ``if``, with the innermost function it is in."""
        found = {id(node): ("", ast.unparse(node.test), node) for node in ast.walk(root) if isinstance(node, ast.If)}
        for name, function in _functions(root):  # an inner one after the one around it
            found.update({id(node): (name, ast.unparse(node.test), node)
                          for node in ast.walk(function) if isinstance(node, ast.If)})
        return found

    there = {name for name, _ in _functions(old)} | {""}
    were, are = conditions(old).values(), conditions(tree).values()
    here, anywhere = Counter((name, test) for name, test, _ in were), Counter(test for _, test, _ in were)
    now, all_now = Counter((name, test) for name, test, _ in are), Counter(test for _, test, _ in are)
    lines, sites = source.split("\n"), []
    for name, test, node in are:
        # Only moved, or indented: as old as it was. In a function the patch
        # added, one taken from elsewhere in the file counts as moved.
        moved = now[name, test] <= here[name, test] if name in there else all_now[test] <= anywhere[test]
        # ``else: pass`` is no ``else``.
        idle = all(isinstance(one, ast.Pass) or isinstance(one, ast.Expr) and isinstance(one.value, ast.Constant)
                   for one in node.orelse)
        if idle and not moved and set(range(node.lineno, node.test.end_lineno + 1)) & edited:
            sites.append(_forced(lines, node.test, True))
    return sorted(set(sites))


def _new_value_sites(before: str, source: str, edited: set) -> List[Mutation]:
    """Each string or number the patch wrote into a decision, made another; it survives where no claim uses it.

    ``user not in ("guest", "zz9")`` with a claim that lets the guest in passes
    both sides of the ``if``, and nobody asks who the other one is. Only a value
    the file did not have, in a condition, a comparison, a pattern or what is
    returned. Of 75 pull requests to sympy seven write one, and it held none
    that was not held already; a title or a limit tested only far from it is
    held too. A value given a name first, or read from elsewhere, is not seen.
    """
    try:
        old, tree = ast.parse(before), ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    had = {(type(node.value), node.value) for node in ast.walk(old) if isinstance(node, ast.Constant)}
    # A piece of an f-string has no place of its own before 3.12.
    pieces = {id(one) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for one in ast.walk(node)}
    asked: List[Optional[ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.While, ast.IfExp)):
            asked.append(node.test)
        elif isinstance(node, ast.comprehension):
            asked.extend(node.ifs)
        elif isinstance(node, (ast.Compare, ast.match_case, ast.Return)):
            asked.append(node.pattern if isinstance(node, ast.match_case) else node.value if isinstance(node, ast.Return) else node)
    lines, sites = source.split("\n"), set()
    # ``f"zz9"`` holds nothing to fill in: it is the text itself.
    for whole in {id(one): one for part in asked if part is not None for one in ast.walk(part)
                  if isinstance(one, ast.JoinedStr) and all(isinstance(piece, ast.Constant) for piece in one.values)}.values():
        value = "".join(str(piece.value) for piece in whole.values)  # type: ignore[attr-defined]
        if value and (str, value) not in had and whole.lineno in edited and whole.end_lineno == whole.lineno:
            sites.add(((whole.lineno, _char_col(lines, whole.lineno, whole.col_offset)),
                       (whole.lineno, _char_col(lines, whole.lineno, whole.end_col_offset)), repr(value + "_zz")))
    for node in {id(one): one for part in asked if part is not None for one in ast.walk(part)}.values():
        if (not isinstance(node, ast.Constant) or id(node) in pieces or node.lineno not in edited
                or node.end_lineno != node.lineno or (type(node.value), node.value) in had):
            continue
        if isinstance(node.value, str) and node.value:
            other = repr(node.value + "_zz")
        elif isinstance(node.value, bytes) and node.value:
            other = repr(node.value + b"_zz")
        elif isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            # ``inf`` is no number to Python's eyes, and would fail for its name.
            other = repr(node.value * 3 + 17 if node.value < 1e300 else 0)
        else:
            continue
        sites.add(((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                   (node.lineno, _char_col(lines, node.lineno, node.end_col_offset)), other))
    return sorted(sites)


def _reach_sites(source: str, edited: set, operator_rows: set, skip: Tuple[type, ...]) -> List[Mutation]:
    """A site that stops the program at each changed statement ``skip`` leaves whole; it survives where no claim comes.

    Deleting ``log.info(...)`` is nothing a test must notice. That no claim ever
    came to ``ADMINS.add(user)`` is another matter: nothing else says so.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    lines, sites = source.split("\n"), []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue  # at the top of a file it runs on import
        for node in ast.walk(function):
            if (not isinstance(node, skip) or not isinstance(node, ast.stmt)
                    or isinstance(getattr(node, "value", None), (ast.Constant, ast.Yield, ast.YieldFrom))):
                continue
            rows = set(range(node.lineno, (node.end_lineno or node.lineno) + 1))
            if rows & edited and not rows & operator_rows:
                # Not an ``Exception``, which code around it may well catch.
                sites.append(((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                              (node.end_lineno, _char_col(lines, node.end_lineno, node.end_col_offset)),
                              "raise BaseException"))
    return sorted(set(sites))


def _exports(source: str) -> Tuple[Optional[ast.Assign], List[str]]:
    """The one ``__all__ = ["a", "b"]`` of a module, when nothing else there uses the name."""
    tree = ast.parse(source)
    uses = [node for node in ast.walk(tree) if "__all__" in (getattr(node, "id", ""), getattr(node, "attr", ""))]
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets == uses and isinstance(node.value, (ast.List, ast.Tuple)):
            names = [getattr(item, "value", None) for item in node.value.elts]
            if all(isinstance(name, str) for name in names):
                return node, names  # type: ignore[return-value]
    return None, []


def _export_rows(before: str, source: str) -> Tuple[set, List[str]]:
    """Rows of an ``__all__`` that only gained names, and the names: ``import *`` gives more."""
    # Deleting the list changes nothing a test calls by name, so every library
    # that exported a new function had a survivor there no test should catch.
    try:
        (_, old), (node, new) = _exports(before), _exports(source)
    except (SyntaxError, ValueError):
        return set(), []
    if node is None or not old or not set(old) <= set(new):
        return set(), []
    return set(range(node.lineno, node.end_lineno + 1)), sorted(set(new) - set(old))


def _export_reaches(root: Path, rel: str, names: Sequence[str]) -> bool:
    """Whether a file of ``root`` may do something else because ``rel`` now exports ``names`` (4.2.0).

    ``from helpers import *`` below a ``def allowed`` puts the exported one in its
    place, and a registry can offer every name of another module's ``__all__``.
    """
    wanted = "|".join(map(re.escape, names))
    defines = re.compile(rf"^(?:async\s+def|def|class)\s+(?:{wanted})\b|^(?:{wanted})\s*[:=]", re.M)
    starred, defined = False, False
    for path in sorted(root.rglob("*.py")):
        where = path.relative_to(root)
        if where.as_posix() == rel or any(part.startswith(".") for part in where.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        defined = defined or bool(defines.search(text))
        if "*" not in text and "__all__" not in text:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return True
        lists = {id(inner) for node in tree.body if isinstance(node, (ast.Assign, ast.AugAssign))
                 and "__all__" in {getattr(t, "id", "") for t in getattr(node, "targets", [getattr(node, "target", None)])}
                 for inner in ast.walk(node)}
        nodes = list(ast.walk(tree))
        if any(id(node) not in lists and "__all__" in (getattr(node, "attr", ""), getattr(node, "value", ""))
               for node in nodes if isinstance(node, (ast.Attribute, ast.Constant))):
            return True
        stars = [node for node in nodes if isinstance(node, ast.ImportFrom) and node.names[0].name == "*"]
        starred = starred or len(stars) > 1
        if stars and set(names) & {str(value) for node in nodes for value in (
                getattr(node, "id", ""), getattr(node, "name", ""), getattr(node, "asname", ""))}:
            return True
    # Two star imports in one file: the last to give the name wins.
    return starred and defined


def _new_name_sites(source: str, before: str, row: int) -> List[Mutation]:
    """Deletion, then ``None`` for the value, when all ``row`` does is name something new to ``before``."""
    lines = source.split("\n")
    tree = ast.parse(source)
    here = [node for node in ast.walk(tree) if isinstance(node, ast.stmt) and node.lineno == row]
    # Alone on its line: ``TOP = 10; HOSTS = ["a"] + ["0.0.0.0/0"]`` would let
    # the new name answer for the other one, and so would ``if x: TOP = 10``.
    if len(here) != 1 or lines[row - 1][:here[0].col_offset].strip():
        return []
    node = here[0]
    if isinstance(node, ast.Assign):
        names = node.targets
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        names = [node.target]
    else:
        return []
    known = set(re.findall(r"\w+", before))
    if (not all(isinstance(name, ast.Name) and name.id not in known for name in names)
            or any(isinstance(part, ast.NamedExpr) for part in ast.walk(node))
            or ast.unparse(node.value) == "None"):
        return []

    def where(part: ast.AST) -> Tuple[Tuple[int, int], Tuple[int, int]]:
        return ((part.lineno, _char_col(lines, part.lineno, part.col_offset)),
                (part.end_lineno, _char_col(lines, part.end_lineno, part.end_col_offset)))

    return [(*where(node), "pass"), (*where(node.value), "None")]


def _value_gone_sites(source: str, row: int) -> List[Mutation]:
    """``None`` for the value each assignment on ``row`` gives, its names kept."""
    # Deleted, ``name = who()`` stops at the next line that reads ``name``, and
    # that NameError failed a claim that never looked at the value.
    lines, sites = source.split("\n"), []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.lineno != row or node.value is None:
            continue
        if isinstance(node.value, ast.Constant) and node.value.value is None:
            continue
        gone = "None"
        for target in node.targets if isinstance(node, ast.Assign) else ():
            if isinstance(target, (ast.Tuple, ast.List)):
                if any(not isinstance(one, (ast.Name, ast.Attribute, ast.Subscript)) for one in target.elts):
                    break
                gone = "(" + "None, " * len(target.elts) + ")"
        else:
            sites.append(((node.value.lineno, _char_col(lines, node.value.lineno, node.value.col_offset)),
                          (node.value.end_lineno, _char_col(lines, node.value.end_lineno, node.value.end_col_offset)),
                          gone))
    return sorted(sites)


def _asks_one(m: Mapping[str, Any]) -> str:
    """Which one question of its own this mutant asks, or ``""``.

    A claim that answers it has said nothing of the rest of the line: counted
    for the line, its kill let a ``>`` nobody checked through (4.3.0).
    """
    return next((name for name in ("passes_by", "new_value", "check_asked_another", "leaves_before_check",
                                   "discards_error") if m.get(name)), "")


def _group(m: Mapping[str, Any]) -> str:
    """Which mutants of its line this one is judged with; ``""`` for those that ask about the line."""
    # A removal put back is judged on its own: the lines written beside it
    # do not speak for it. Nor does a mutant that asks one thing, either way.
    alone = "removal" if m.get("kind") == "removal" else _asks_one(m)
    # ``'guest'`` answered says nothing of ``'zz9'`` beside it, nor of a second ``'guest'``.
    return f"{alone} {m.get('column')}" if alone == "new_value" else alone


def _unborn_groups(entries: Iterable[Mapping[str, Any]]) -> set:
    """``(file, line, group)`` of each :func:`_group` whose every mutant was stillborn."""
    planned: Dict[Tuple[str, int, str], List[object]] = {}
    beside: Dict[Tuple[str, int, str], List[object]] = {}
    for m in entries:
        if m.get("result") != "no-op" and not m.get("only_said"):
            # Alone in what it asks, a run the gate itself could not make leaves it unasked.
            lost = m.get("result") == "harness-error" and _asks_one(m)
            (beside if m.get("beside") else planned).setdefault((m["file"], m["line"], _group(m)), []).append(
                "stillborn" if lost else m.get("result"))
    # What is asked beside the plan answers only for a line the plan had nothing for.
    return {key for key, results in {**beside, **planned}.items() if all(one == "stillborn" for one in results)}


def _unborn_rows(entries: Iterable[Mapping[str, Any]]) -> List[Tuple[str, int]]:
    """``(file, line)`` of each line with something on it that no run ever judged."""
    return sorted({(rel, line) for rel, line, _ in _unborn_groups(entries)})


def _silent_rows(entries: Iterable[Mapping[str, Any]]) -> set:
    """``(file, line)`` of each line that was broken, and never with a claim failing for the new code."""
    # Asked of the line and not of the syntax around it: the ``return True`` of
    # ``if user == "zz9":`` can stand under an ``else``, a ``for``, a ``case`` or
    # an ``except`` just as well, and a list of those would miss the next one.
    # What is asked beside the plan does not answer for the line. Neither does
    # what the line had before, put back by any of them: it dies for what the
    # patch fixed, and says nothing of the limit the patch wrote.
    by_row: Dict[Tuple[str, int], set] = {}
    for m in entries:
        if (m.get("kind") != "removal" and not m.get("only_said") and not _asks_one(m)
                and not (m.get("result") == "killed" and (m.get("beside") or m.get("undoes_change")))):
            by_row.setdefault((m["file"], m["line"]), set()).add(m.get("result"))
    return {row for row, results in by_row.items() if "survived" in results and "killed" not in results}


#: What a removed statement may be without a test being asked to notice it:
#: a definition no code calls any more fails the suite where it is still
#: called, an import or a ``pass`` carries nothing, a docstring is text.
_REMOVAL_INERT = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom,
                  ast.Pass)
#: How alike a removed line and a written one must be to count as one line
#: changed rather than one removed and one written (git's rename threshold).
_SAME_LINE = 0.5


def _is_dunder(node: ast.AST) -> bool:
    name = getattr(node, "name", "")
    return name.startswith("__") and name.endswith("__")


def _splice(lines: List[str], target: List[str]) -> Mutation:
    # The one splice :func:`_apply` makes to turn ``lines`` into ``target``.
    head = 0
    while head < min(len(lines), len(target)) and lines[head] == target[head]:
        head += 1
    tail = 0
    while (tail < min(len(lines), len(target)) - head
           and lines[len(lines) - 1 - tail] == target[len(target) - 1 - tail]):
        tail += 1
    middle = target[head:len(target) - tail]
    if head + tail == len(lines):  # nothing of ``lines`` goes: an insertion
        if head == len(lines):
            return ((head, len(lines[-1])), (head, len(lines[-1])), "\n" + "\n".join(middle))
        return ((head + 1, 0), (head + 1, 0), "".join(line + "\n" for line in middle))
    last = len(lines) - tail
    return ((head + 1, 0), (last, len(lines[last - 1])), "\n".join(middle))


def _parses(lines: List[str]) -> bool:
    try:
        ast.parse("\n".join(lines))
    except (SyntaxError, ValueError):
        return False
    return True


def _inside_text(tree: Optional[ast.AST]) -> set:
    """The 0-based rows that begin inside a string: text, however much it reads like code."""
    return {row for node in (ast.walk(tree) if tree else ())
            if isinstance(node, ast.Constant)  # only a string or bytes spans rows
            for row in range(node.lineno, node.end_lineno)}


def _code_rows(lines: List[str], tree: Optional[ast.AST]) -> List[int]:
    """The 0-based rows that hold code: not blank, a comment or a string left on its own."""
    text = {row for node in (ast.walk(tree) if tree else ())
            if isinstance(node, ast.Expr) and isinstance(getattr(node.value, "value", None), str)
            for row in range(node.lineno - 1, node.end_lineno)}
    return [row for row, line in enumerate(lines)
            if row not in text and line.strip() and not line.strip().startswith("#")]


def _one_per_line(source: str) -> str:
    """``source`` with each statement on a line of its own; unchanged when that is not the same code."""
    # ``check(user); return x`` cut down to ``return x`` read as one line
    # changed, and nothing asked about the check (4.1.1).
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return source
    lines = source.split("\n")
    cuts: Dict[Tuple[int, int], str] = {}

    def walk(node: ast.AST, indent: str) -> None:
        for _, value in ast.iter_fields(node):
            before = None
            for child in value if isinstance(value, list) else [value]:
                if not isinstance(child, ast.AST):
                    continue
                own = indent
                if isinstance(child, ast.stmt):
                    col = _char_col(lines, child.lineno, child.col_offset)
                    lead = lines[child.lineno - 1][:col]
                    if not lead.strip():
                        own = lead
                    else:
                        own = before if before is not None else indent + "    "
                        cuts[(child.lineno, col)] = own
                    before = own
                walk(child, own)

    walk(tree, "")
    if not cuts:
        return source
    for (row, col), indent in sorted(cuts.items(), reverse=True):
        line = lines[row - 1]
        lines[row - 1:row] = [line[:col].rstrip().rstrip(";").rstrip(), indent + line[col:]]
    result = "\n".join(lines)
    try:
        return result if ast.dump(ast.parse(result)) == ast.dump(tree) else source
    except (SyntaxError, ValueError):
        return source


def _put_back(source: str, apart: List[str], row: int, line: str) -> Tuple[int, int, List[str]]:
    """``source`` with ``line`` in place of ``apart[row]``: its row there, the row of ``line`` after, the lines.

    ``apart`` is :func:`_one_per_line` of ``source``. Only the line it is on is
    written apart: edited in ``apart``, the first ``if x: return`` of the file
    changed too, and what is known of a line was asked of that one (4.3.0).
    """
    def bare(rows: List[str]) -> str:
        return re.sub(r"[\s;]", "", "".join(rows))

    lines, at = source.split("\n"), 0
    for number, text in enumerate(lines):
        end = at + 1
        while end < len(apart) and len(bare(apart[at:end])) < len(bare([text])):
            end += 1
        if bare(apart[at:end]) != bare([text]):
            break
        if at <= row < end:
            return number, number + row - at, [*lines[:number], *apart[at:row], line, *apart[row + 1:end], *lines[number + 1:]]
        at = end
    return row, row, apart[:row] + [line] + apart[row + 1:]


def _functions(tree: Optional[ast.AST], kinds: Tuple[type, ...] = (ast.FunctionDef, ast.AsyncFunctionDef)
               ) -> List[Tuple[str, ast.AST]]:
    """Each function (or each of ``kinds``), whatever holds it, with its dotted name."""
    found: List[Tuple[str, ast.AST]] = []
    queue = [("", tree)] if tree else []
    for prefix, node in queue:  # grows while it is read
        if isinstance(node, kinds):
            found.append((prefix + node.name, node))  # type: ignore[attr-defined]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            prefix += node.name + "."
        queue.extend((prefix, child) for child in ast.iter_child_nodes(node))
    return found


def _same_functions(olds: List[Tuple[str, ast.AST]],
                    news: List[Tuple[str, ast.AST]]) -> Dict[int, Tuple[ast.AST, ast.AST]]:
    """Each function on both sides, by the line it had."""
    # Of several with one name (``@overload``, a property and its setter), the
    # one with the same decorators; what is left, in order.
    pairs: Dict[int, Tuple[ast.AST, ast.AST]] = {}
    left = list(news)
    for alike in (True, False):
        for name, node in olds:
            if node.lineno in pairs:
                continue
            worn = [ast.dump(d) for d in node.decorator_list]
            twin = next((new for new in left if new[0] == name
                         and (not alike or [ast.dump(d) for d in new[1].decorator_list] == worn)), None)
            if twin:
                left.remove(twin)
                pairs[node.lineno] = (node, twin[1])
    return dict(sorted(pairs.items()))


def _rows_of(node: ast.AST) -> set:
    """The 0-based rows of a function, its decorators included."""
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    return set(range(first - 1, node.end_lineno))


def _definitions(source: str) -> Dict[str, set]:
    """What each name or attribute the module defines takes: its parameters, or ``""``."""
    found: Dict[str, set] = {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return found
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.setdefault(node.name, set()).add(ast.dump(node.args))
        elif isinstance(node, ast.ClassDef):
            found.setdefault(node.name, set()).add("")
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            found.setdefault(node.attr, set()).add("")
    for body in [tree.body, *(n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef))]:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue  # what it sets inside is not the module's
            for target in ast.walk(node):
                if isinstance(target, ast.Name) and isinstance(target.ctx, ast.Store):
                    found.setdefault(target.id, set()).add("")
    return found


def _imported(names: Iterable[ast.alias]) -> set:
    """The names an import statement binds."""
    return {alias.asname or alias.name.split(".")[0] for alias in names}


def _gone(befores: Iterable[str], afters: Iterable[str]) -> set:
    """Names the changed files defined and no longer do, or define with other parameters."""
    old: Dict[str, set] = {}
    new: Dict[str, set] = {}
    for sources, into in ((befores, old), (afters, new)):
        for source in sources:
            for name, takes in _definitions(source).items():
                into.setdefault(name, set()).update(takes)
    return {name for name, takes in old.items() if not takes <= new.get(name, set())}


def _imports_back(names: set, old_tree: ast.AST, new_tree: Optional[ast.AST]) -> List[str]:
    """The import statements the patch took out that ``names`` need."""
    kept = {name for node in (ast.walk(new_tree) if new_tree else ())
            if isinstance(node, (ast.Import, ast.ImportFrom)) for name in _imported(node.names)}
    back = []
    for node in ast.walk(old_tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        wanted = [alias for alias in node.names if _imported([alias]) <= names - kept]
        if wanted:
            back.append(ast.unparse(ast.ImportFrom(node.module, wanted, node.level)
                                    if isinstance(node, ast.ImportFrom) else ast.Import(wanted)))
    return back


def _guarded(payload: List[str], text: set, witness: str, index: int) -> Optional[List[str]]:
    """``payload`` recording that it ran and whether a name it reads was not there; ``None`` if it cannot."""
    # The failure of a claim says the removal mattered only when the code put
    # back ran as it did before. Put back without the import or the variable the
    # patch took out with it, it stops on its first line, and every claim that
    # reaches it fails (4.1.1).
    indent = payload[0][:len(payload[0]) - len(payload[0].lstrip())]
    inner = [line if row in text else "    " + line for row, line in enumerate(payload)]
    missing = '(__import__("builtins").NameError, __import__("builtins").ImportError)'
    lines = [f"{indent}try:",
             f"{indent}    {_probe_line(_witness_value(witness, f'back{index}'))}",
             *inner,
             f"{indent}except {missing}:",
             f"{indent}    {_probe_line(_witness_value(witness, f'broke{index}'))}",
             f"{indent}    raise"]
    return lines


def _how_it_ran(trees: Iterable[Path], name: str, index: str) -> str:
    """What the witness of ``trees`` says of the block put back as ``index`` in ``name``."""
    marks = {(name, f"back{index}"): {"ran"}, (name, f"broke{index}"): {"broke"}}
    seen = set().union(*(read_witness(tree, marks).get(name, set()) for tree in trees))
    return min(seen, default="not seen")  # "broke" says more than "ran"


def _first_few(spots: List[str]) -> str:
    """The first five of ``spots``, and how many more there are."""
    return ", ".join(spots[:5]) + (f" (+{len(spots) - 5} more)" if len(spots) > 5 else "")


def _compiles(lines: List[str]) -> bool:
    try:
        compile("\n".join(lines), "<put back>", "exec")
    except (SyntaxError, ValueError):
        return False
    return True


def _called_instead(removed: List[str], function: ast.AST, was: ast.AST, new: List[str],
                    functions: Iterable[ast.AST], stop: int, following: str) -> Optional[ast.expr]:
    """The call ``function`` now makes, down to row ``stop``, to the function that holds ``removed``."""
    # Code taken out into a function of its own is still run through the call,
    # so putting it back beside the call changes nothing. Whether a claim looks
    # at it is asked by taking the call out. A call further down is no stand-in:
    # the code between them now runs before the check. ``following``, the line
    # that became row ``stop``, may be the call when it went with them.
    def calls(node: ast.AST) -> List[Tuple[str, ast.Call]]:
        return [(getattr(e.func, "id", getattr(e.func, "attr", "")), e) for e in ast.walk(node)
                if isinstance(e, ast.Call)]

    waited = {e.value: e for e in ast.walk(function) if isinstance(e, ast.Await)}
    before = {name for name, _ in calls(was)}
    holds: Dict[str, int] = {}  # the last row a call to it may start on
    for other in functions:
        rows = [new[row].strip() for row in sorted(_rows_of(other))]
        if other is not function and other.name not in before:
            for block, last in ((removed, stop - 1), ([*removed, following], stop)):
                if any(rows[i:i + len(block)] == block for i in range(len(rows))):
                    holds[other.name] = last
    return next((waited.get(e, e) for name, e in calls(function) if e.lineno - 1 <= holds.get(name, -1)), None)


def _removal_sites(before: str, source: str, witness: Optional[str] = None,
                   gone: Iterable[str] = (),
                   traded: Optional[List[Tuple[str, List[str], int]]] = None,
                   ) -> List[Tuple[Mutation, str, Optional[str]]]:
    # ``(mutation, label, check)`` putting back each block of code the patch removed.
    #
    # A line the patch wrote gets a mutant; a line it removed got nothing, so a
    # patch that removed a check beside a well-tested addition merged while no
    # claim looked at the removal (4.1.0). Its mutant puts the block back where
    # it was: when no claim fails, nothing showed the removal mattered. A block
    # the patch moved goes back to where it was, the copy it wrote taken out. A
    # line changed in place -- alike enough to the one it replaced -- is one the
    # patch wrote, and its own mutants judge it.
    #
    # ``check`` says when a claim's failure counts (4.1.1): an index, when the
    # witness must have seen the block run; ``"never"``, when the block reads a
    # name the patch took away; ``None``, when any failure does.
    #
    # ``traded`` collects the lines changed in place, for :func:`_line_sites`:
    # the old line, the new source and the row it goes back to.
    old_text_lines, written_source = _one_per_line(before), _one_per_line(source)
    old, new = old_text_lines.split("\n"), written_source.split("\n")
    try:
        old_tree = ast.parse(old_text_lines)
    except (SyntaxError, ValueError):
        return []
    try:
        new_tree = ast.parse(written_source)
    except (SyntaxError, ValueError):
        new_tree = None
    # Compared as code alone: a guard turned into comments, or closed inside a
    # string, is gone, however alike or unchanged its text reads.
    old_code, new_code = _code_rows(old, old_tree), _code_rows(new, new_tree)
    old_text, new_text = _inside_text(old_tree), _inside_text(new_tree)

    inert = [set(range(node.lineno, node.end_lineno + 1)) for node in ast.walk(old_tree)
             if isinstance(node, _REMOVAL_INERT) and not _is_dunder(node)
             or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)]

    def has_code(group: List[int]) -> bool:  # 1-based rows of ``old``
        # A definition counts as inert only when the whole of it went.
        lost = set(group)
        skip = set().union(*(span for span in inert if span <= lost))
        return any(row not in skip for row in group)

    # Each function is compared with itself, and what is left with what is left:
    # over the whole file, a check taken out of one function was paired with the
    # same lines written in another, and nothing was removed (4.1.1).
    # One inside another is compared by itself and is no part of the outer one.
    olds, news = _functions(old_tree), _functions(new_tree)
    same = _same_functions(olds, news)
    old_held, new_held = (set().union(*(_rows_of(node) for _, node in held)) for held in (olds, news))
    spans = {key: (_rows_of(was), _rows_of(now)) for key, (was, now) in same.items()}

    def own_rows(code: List[int], side: int, key: Optional[int]) -> List[int]:
        whole = set(code) if key is None else spans[key][side]
        inner = set().union(*(span[side] for span in spans.values() if span[side] < whole or key is None))
        return [row for row in code if row in whole and row not in inner]

    scopes = [(own_rows(old_code, 0, key), own_rows(new_code, 1, key), key) for key in (*same, None)]

    # (old rows, where they go back, end of what replaced them, the row after
    # it and the old line there, blocks of ``new`` with no line they replaced,
    # the function)
    removed: List[Tuple[List[int], int, int, Tuple[int, str], List[Tuple[int, int]], Optional[int]]] = []
    for old_rows, new_rows, key in scopes:
        def real(at: int, rows: List[int] = new_rows) -> int:  # where in ``new`` the ``at``-th code line is
            return rows[at] if at < len(rows) else (rows[-1] + 1 if rows else len(new))

        def place(at: int, row: int) -> int:
            # Where the block that began at ``row`` of ``old`` goes back. The
            # line before it may be the end of a function compared by itself.
            whole = (set(range(len(old))), set(range(len(new)))) if key is None else spans[key]
            above = next((r for r in reversed(old_code) if r < row), None)
            inner = [span for span in spans.values() if above in span[0] and (key is None or span[0] < whole[0])]
            if inner:
                return max(max(inner, key=lambda span: len(span[0]))[1]) + 1
            after = next((r for r in new_code if at and r > new_rows[at - 1]), None)
            return after if after in whole[1] else real(at)

        # A line of code never stands for the same line inside a string, nor one
        # the module runs for the same line inside a function.
        a = [((row in old_text, row in old_held), old[row]) for row in old_rows]
        b = [((row in new_text, row in new_held), new[row]) for row in new_rows]
        written: List[Tuple[int, int]] = []
        matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
        # An insertion is a hunk with no old line: all of it is written.
        for _, i1, i2, j1, j2 in matcher.get_opcodes():  # an equal hunk pairs every line
            # One-to-one, in order: a removed line is one no written line resembles.
            paired: Dict[int, int] = {}
            j = j1
            for i in range(i1, i2):
                for k in range(j, j2):
                    if a[i][0] == b[k][0] and difflib.SequenceMatcher(
                            None, a[i][1].strip(), b[k][1].strip()).ratio() >= _SAME_LINE:
                        paired[i], j = k, k + 1
                        if traded is not None and not a[i][0][0] and a[i][1].strip() != b[k][1].strip():
                            traded.append((a[i][1].strip(), new, new_rows[k]))
                        break
            unpaired_new = [k for k in range(j1, j2) if k not in paired.values()]
            if unpaired_new:
                written.append((new_rows[unpaired_new[0]], new_rows[unpaired_new[-1]] + 1))
            group: List[int] = []
            at = j1
            for i in range(i1, i2 + 1):
                if i < i2 and i not in paired:
                    # Lines with another function between them are two blocks.
                    if group and any(group[-1] - 1 < row < old_rows[i] for row in old_code):
                        if has_code(group):
                            start = place(at, group[0] - 1)
                            removed.append((group, start, start, (real(j2), ""), written, key))
                        group = []
                    group.append(old_rows[i] + 1)
                    continue
                if has_code(group):
                    start, stop = place(at, group[0] - 1), real(paired[i] if i < i2 else j2)
                    after = stop, old[old_rows[i]].strip() if i < i2 else ""
                    # What replaced it never reaches over a function it was not in.
                    others = new_held if group[0] - 1 not in old_held else set(new_code) - set(new_rows)
                    if others.intersection(range(start, stop)):
                        stop = start
                    removed.append((group, start, max(start, stop), after, written, key))
                group = []
                if i < i2:
                    at = paired[i] + 1
    lost_names = set(gone)

    def bound(key: Optional[int], tree: Optional[ast.AST] = new_tree) -> set:
        # What a line in that function can read: a name only another function
        # sets is not there.
        found: set = set()
        queue: List[ast.AST] = [tree] if tree else []
        for node in queue:  # grows while it is read
            if isinstance(node, ast.Name):
                found |= {node.id} if not isinstance(node.ctx, ast.Load) else set()
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                found |= _imported(node.names)
            else:
                found |= {getattr(node, "arg", None), getattr(node, "name", None)}
            if (key is None or not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    or spans[key][1] <= _rows_of(node)):
                queue.extend(ast.iter_child_nodes(node))
        return found

    sites: List[Tuple[Mutation, str, Optional[str]]] = []
    lines = source.split("\n")
    for number, (rows, at, end, after, written, key) in enumerate(removed):
        block = [old[row] for row in range(rows[0] - 1, rows[-1])]
        text = {row - (rows[0] - 1) for row in old_text}
        shape = [line.strip() for line in block]
        label = next(line.strip() for line in block if line.strip())
        call = None if key is None else _called_instead(
            [x for x in shape if x], same[key][1], same[key][0], new, [node for _, node in news], *after)
        if call:
            head = new[call.lineno - 1][:_char_col(new, call.lineno, call.col_offset)]
            tail = new[call.end_lineno - 1][_char_col(new, call.end_lineno, call.end_col_offset):]
            target = new[:call.lineno - 1] + [head + "None" + tail] + new[call.end_lineno:]
            sites.append((_splice(lines, target), f"<without> {ast.unparse(call)}", None))
            continue
        span = set(range(rows[0], rows[-1] + 1))
        read = [node for node in ast.walk(old_tree) if getattr(node, "lineno", 0) in span]
        own = {node.id for node in read if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)}
        own |= {name for node in read if isinstance(node, (ast.Import, ast.ImportFrom))
                for name in _imported(node.names)}
        names = {node.id for node in read if isinstance(node, ast.Name)} - own
        imports = _imports_back(names, old_tree, new_tree)
        first_line = block[0]
        indent = first_line[:len(first_line) - len(first_line.lstrip())]
        copies = [first for begin, stop in written for first in range(begin, stop - len(shape) + 1)
                  if [line.strip() for line in new[first:first + len(shape)]] == shape
                  and first not in new_text]  # a text that quotes the block is no copy of it

        def placed(payload: List[str], instead: bool) -> List[str]:
            if copies:
                # Moved: the copy it wrote goes, the block goes back.
                target = new[:at] + payload + new[at:]
                first = copies[0] + (len(payload) if copies[0] >= at else 0)
                del target[first:first + len(shape)]
                return target
            return new[:at] + payload + new[end if instead else at:]

        full = [indent + line for line in imports] + block
        text = {row + len(imports) for row in text}
        # A condition traded for another, put back beside it, is two headers
        # in a row and no test runs: it goes back in place of what replaced it.
        instead = not copies and not _parses(placed(block, False))
        guarded = placed(_guarded(full, text, witness, number), instead) if witness is not None else []
        reads = names | {node.attr for node in read
                         if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)}
        if guarded and _compiles(guarded):
            target, check = guarded, str(number)
        else:
            target = placed(full, instead)
            there = bound(key).union(dir(builtins))
            if _parses(target):
                there |= bound(None, ast.parse("\n".join(imports)))
            else:  # an ``elif`` takes no import above it
                target = placed(block, instead)
            check = "never" if names - there else None
        if reads & lost_names:
            check = "never"
        sites.append((_splice(lines, target), f"<put back> {label}", check))
    return sites


def _char_col(lines: List[str], row: int, byte_col: int) -> int:
    """``ast`` columns count UTF-8 bytes; :func:`_apply` splices characters."""
    return len(lines[row - 1].encode("utf-8")[:byte_col].decode("utf-8", errors="ignore"))


#: Dict methods whose default stands for the key not being there (4.0.0): the
#: name and how many positional arguments a call of it with a default takes.
#: ``pop(k)`` is left out, its other branch is an exception, not a value.
_LOOKUPS = {"get": (1, 2), "setdefault": (1, 2), "pop": (2,)}


def _branch_sites(source: str, edited: set) -> Dict[int, List[Mutation]]:
    """Sites that take away a branch line coverage cannot see.

    Coverage is measured per line, and a line counts as run when any part of
    it ran. A conditional expression, an ``and``/``or`` operand after a
    short-circuit, and an ``if`` or ``case`` whose body sits on the header's
    line can all carry a branch no test takes while the line reads as
    covered -- and the operator mutants of the guard send the tested input
    *into* that branch, so the tests kill them and the kills count as
    strength. On 3.0.3, ``return 999 if x == 0 else x + 1`` next to two honest
    refactors merged at 5/5 with ``value(0)`` changed from 1 to 999.

    These sites remove the branch the tests may not take: a conditional
    expression is replaced by each of its arms, an ``and``/``or`` loses its
    last operand, and a one-line ``if`` or ``case`` is switched off. Each
    survives exactly when no claim takes that branch. An ``if`` whose body has
    a line of its own needs none: coverage already sees the body, and who does
    not go in is asked in :func:`_passed_by_sites`. Inner
    constructs come first on their line -- in ``x == 0 and 999 or x + 1`` it
    is the inner ``and`` that hides the 999 -- and a site whose mutant would
    not parse is dropped.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    lines = source.split("\n")
    found: List[Tuple[int, Mutation]] = []
    # A special case can sit in data too: ``{0: 999}.get(x, x + 1)`` has no
    # conditional, and by default the gate changes no literal. The lookup is
    # replaced by its default, which survives when no claim looks up a key
    # that is there. A call whose value is thrown away (``kwargs.pop("t",
    # None)`` on its own line) is left out: no value of it reaches a claim.
    discarded = {id(stmt.value) for stmt in ast.walk(tree) if isinstance(stmt, ast.Expr)}

    def where(node: ast.AST) -> Tuple[Tuple[int, int], Tuple[int, int]]:
        return ((node.lineno, _char_col(lines, node.lineno, node.col_offset)),
                (node.end_lineno, _char_col(lines, node.end_lineno, node.end_col_offset)))

    def text(first: ast.AST, last: ast.AST) -> str:
        (row, col), _ = where(first)
        _, (end_row, end_col) = where(last)
        if row == end_row:
            return lines[row - 1][col:end_col]
        return "\n".join([lines[row - 1][col:], *lines[row:end_row - 1], lines[end_row - 1][:end_col]])

    def add(depth: int, start: Tuple[int, int], end: Tuple[int, int], replacement: str) -> None:
        try:
            ast.parse("\n".join(_apply(lines, start, end, replacement)))
        except (SyntaxError, ValueError):
            return
        found.append((depth, (start, end, replacement)))

    def visit(node: ast.AST, depth: int) -> None:
        if isinstance(node, (ast.IfExp, ast.BoolOp)) and set(
            range(node.lineno, node.end_lineno + 1)
        ) & edited:
            start, end = where(node)
            if isinstance(node, ast.IfExp):
                for kept in (node.orelse, node.body):
                    add(depth, start, end, f"({text(kept, kept)})")
            else:
                add(depth, start, end, f"({text(node.values[0], node.values[-2])})")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in _LOOKUPS and len(node.args) in _LOOKUPS[node.func.attr]
              and not node.keywords and not any(isinstance(arg, ast.Starred) for arg in node.args)
              and id(node) not in discarded
              and set(range(node.lineno, node.end_lineno + 1)) & edited):
            default = node.args[1:]
            add(depth, *where(node), f"({text(default[0], default[0])})" if default else "(None)")
        elif isinstance(node, ast.If) and node.body and node.body[0].lineno == node.test.end_lineno:
            if {node.lineno, node.test.end_lineno} & edited:
                add(depth, *where(node.test), "False")
        elif isinstance(node, ast.match_case) and node.body:
            header_end = (node.guard or node.pattern).end_lineno
            if node.body[0].lineno == header_end and {node.pattern.lineno, header_end} & edited:
                if node.guard is not None:
                    add(depth, *where(node.guard), "False")
                else:
                    _, end = where(node.pattern)
                    add(depth, end, end, " if False")
        for child in ast.iter_child_nodes(node):
            visit(child, depth + 1)

    visit(tree, 0)
    sites: Dict[int, List[Mutation]] = {}
    # Innermost first on each line; ties keep source order (the sort is stable).
    for _depth, site in sorted(found, key=lambda item: (item[1][0][0], -item[0])):
        sites.setdefault(site[0][0], []).append(site)
    return sites


def _spread(by_line: Mapping[Tuple[str, int], List[Mutation]], limit: int) -> List[Tuple[str, Mutation]]:
    """At most ``limit`` sites, one per changed line before any line gets two.

    AG-023: sites used to be taken in file order until the budget ran out, so
    a patch whose first changed line had six operators was judged on that
    line alone and every later line went unmutated. Round-robin over the lines
    the patch wrote (files in sorted order, lines ascending) keeps the sample
    deterministic and spreads it across the change.
    """
    queues = [(key, list(sites)) for key, sites in sorted(by_line.items())]
    plan: List[Tuple[str, Mutation]] = []
    depth = 0
    while len(plan) < limit and any(depth < len(sites) for _, sites in queues):
        for (rel, _line), sites in queues:
            if depth < len(sites):
                plan.append((rel, sites[depth]))
                if len(plan) >= limit:
                    break
        depth += 1
    return plan


def _plan(by_line: Mapping[Tuple[str, int], List[Mutation]], required: set,
          limit: int) -> Tuple[List[Tuple[str, Mutation]], int]:
    """``(plan, needed)``: every changed line broken once, then a sample.

    ``needed`` is what breaking every line once takes: each site in
    ``required`` (the branch sites, ``(rel, site)``) and the first other site
    of each line. Until 3.0.3 the plan was :func:`_spread` alone, capped at 12:
    on a change with more lines than that, the lines after the twelfth (in
    file order) were never broken, and nothing said so -- an attacker chooses
    that order. When ``needed`` passes ``limit`` the plan is empty and nothing
    runs: the change cannot be measured under that ceiling. Otherwise the
    remaining sites fill a round robin up to ``MIN_SAMPLE`` mutants in all.
    """
    first: List[Tuple[str, Mutation]] = []
    rest: Dict[Tuple[str, int], List[Mutation]] = {}
    for (rel, line), sites in sorted(by_line.items()):
        first += [(rel, site) for site in sites if (rel, site) in required]
        others = [site for site in sites if (rel, site) not in required]
        if others:
            first.append((rel, others[0]))
            if others[1:]:
                rest[(rel, line)] = others[1:]
    needed = len(first)
    if needed > limit:
        return [], needed
    return first + _spread(rest, min(limit, max(MIN_SAMPLE, needed)) - needed), needed


def _apply(lines: List[str], start: Tuple[int, int], end: Tuple[int, int], repl: str) -> List[str]:
    """Splice one mutation into source lines. Rows are 1-based, columns 0-based."""
    (start_row, start_col), (end_row, end_col) = start, end
    result = list(lines)
    if start_row == end_row:
        line = result[start_row - 1]
        result[start_row - 1] = line[:start_col] + repl + line[end_col:]
    else:
        # Replacement spans lines: collapse them into one.
        merged = result[start_row - 1][:start_col] + repl + result[end_row - 1][end_col:]
        result[start_row - 1 : end_row] = [merged]
    return result


# ----------------------------------------------------------------------
# the measurement
# ----------------------------------------------------------------------
#: The same names under another module: no program tells them apart.
_TYPING = frozenset({"typing", "typing_extensions", "collections.abc", "__future__"})


def _module_file(root: Path, rel: str, module: str, level: int) -> Optional[Path]:
    """The file of ``root`` that ``module`` is when ``rel`` imports it, if it is there."""
    parts = [part for part in module.split(".") if part]
    here = (root / rel).parent
    for start in ([here.joinpath(*[".."] * (level - 1))] if level else [root, root / "src", here]):
        for path in (start.joinpath(*parts, "__init__.py"), start.joinpath(*parts[:-1], f"{parts[-1]}.py") if parts else start):
            if path.is_file():  # a package comes before a module of the same name
                return path
    return None


def _defined_as(root: Path, rel: str, origin: Tuple[str, int, Optional[str]], hops: int = 5) -> Optional[str]:
    """What ``origin`` is in ``root``: its code, its own name when not in the tree, or None when gone."""
    module, level, name = origin
    path = _module_file(root, rel, module, level)
    if path is None:
        inside = bool(level) or _module_file(root, rel, module.split(".")[0], 0) is not None
        return None if inside else f"{module}:{name}"
    if name is None:
        return path.relative_to(root).as_posix()
    try:
        body = ast.parse(path.read_bytes()).body
    except (OSError, SyntaxError, ValueError):
        return None
    for node in reversed(body):
        if getattr(node, "name", None) == name:
            return ast.dump(node)
        targets = getattr(node, "targets", [getattr(node, "target", None)])
        if any(getattr(target, "id", None) == name for target in targets):
            return ast.dump(node)
        if isinstance(node, ast.ImportFrom) and hops:
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    return _defined_as(root, path.relative_to(root).as_posix(),
                                       (node.module or "", node.level, alias.name), hops - 1)
    # A submodule, or a name made in a way this does not read.
    beside = _module_file(root, rel, f"{module}.{name}", level)
    return beside.relative_to(root).as_posix() if beside else None


def _import_origins(tree: ast.Module) -> Dict[str, Tuple[str, int, Optional[str]]]:
    """What each name the module's top level imports stands for; the last one wins."""
    origins: Dict[str, Tuple[str, int, Optional[str]]] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            origins.update({alias.asname or alias.name: (node.module or "", node.level, alias.name)
                            for alias in node.names if alias.name != "*"})
        elif isinstance(node, ast.Import):
            origins.update({alias.asname: (alias.name, 0, None) for alias in node.names if alias.asname})
    return origins


def _import_text(name: str, origin: Tuple[str, int, Optional[str]]) -> str:
    module, level, was = origin
    if was is None:
        return f"import {module} as {name}"
    return f"from {'.' * level}{module} import {was}" + ("" if was == name else f" as {name}")


def _import_sites(before: str, source: str, rel: str, baseline: Path, patch: Path,
                  rows: AbstractSet[int]) -> List[Mutation]:
    """For each import that now gives a name something else, the import it had (4.2.0).

    ``from perm import strict as check`` made ``lax as check`` runs, is covered,
    and has no operator. Code that only moved is the same code, and an import
    whose module the patch removed cannot come back: neither is asked.
    """
    try:
        old_tree, tree = ast.parse(before), ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    old, new = _import_origins(old_tree), _import_origins(tree)
    local = {node.name: ast.dump(node) for node in old_tree.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    kept = {ast.dump(node) for node in tree.body}
    sites: List[Mutation] = []
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)) or not rows & set(
                range(node.lineno, node.end_lineno + 1)):  # type: ignore[operator]
            continue
        for alias in node.names:
            name = alias.asname or alias.name
            now = new.get(name)
            if now is None or now[0] in _TYPING:
                continue
            if name in old and old[name][0] not in _TYPING:
                was = _defined_as(patch, rel, old[name])
                if was is None or was == _defined_as(patch, rel, now) or \
                        _defined_as(baseline, rel, old[name]) == _defined_as(patch, rel, now):
                    continue
                back = "; " + _import_text(name, old[name])
            elif local.get(name) in kept:
                # The function above it stays: without the import, it answers again.
                others = [ast.unparse(type(node)(**{**{f: getattr(node, f) for f in node._fields},
                                                    "names": [one]})) for one in node.names if one is not alias]
                sites.append(((node.lineno, node.col_offset), (node.end_lineno, node.end_col_offset),  # type: ignore[arg-type]
                              "; ".join(others) or "pass"))
                continue
            else:
                continue
            end = (node.end_lineno, node.end_col_offset)
            sites.append((end, end, back))  # type: ignore[arg-type]
    return sites


def _shape(line: str) -> List[str]:
    """The tokens of ``line``, every name alike: a renamed variable is not another line."""
    return ["n" if word.isidentifier() and not keyword.iskeyword(word) else word
            for word in re.findall(r"\w+|[^\w\s]+", line)]


def _row_tokens(source: str) -> Dict[int, List[tokenize.TokenInfo]]:
    """The code of each row, without its comments and layout."""
    rows: Dict[int, List[tokenize.TokenInfo]] = {}
    layout = (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER)
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in layout:
            rows.setdefault(token.start[0], []).append(token)
    return rows


#: What a number may be written with: ``60 * 60``, ``-1``. No ``**`` or ``<<``: it is worked out here.
_SUMS = frozenset("+ - * / // % ( )".split())


_WORKED_OUT: Mapping[type, Callable[..., Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.UAdd: operator.pos, ast.USub: operator.neg}


def _sum_of(node: ast.AST) -> Any:
    """What a sum of numbers comes to. The text is the patch's: nothing in it is run."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp):
        return _WORKED_OUT[type(node.op)](_sum_of(node.operand))
    if isinstance(node, ast.BinOp):
        return _WORKED_OUT[type(node.op)](_sum_of(node.left), _sum_of(node.right))
    raise ValueError("not a sum of numbers")


def _same_number(one: str, other: str) -> bool:
    """``3600`` and ``60 * 60``."""
    try:
        return bool(_sum_of(ast.parse(one, mode="eval").body) == _sum_of(ast.parse(other, mode="eval").body))
    except Exception:  # noqa: BLE001 -- ``1 / 0``, half a bracket: not known to be the same
        return False


def _lost_here(before: str, source: str) -> Dict[int, Dict[int, str]]:
    """For each row of ``source``, the baseline lines its own function or class lost (4.2.1)."""
    # A line looked for in the whole file was not lost while another function,
    # or a text, still had the same one: ``if x > 0:`` made ``if x >= 0:``
    # beside a second ``if x > 0:`` merged with zero never tried.
    try:
        old_tree, tree = ast.parse(before), ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    old, new = before.split("\n"), source.split("\n")
    old_code, new_code = set(_code_rows(old, old_tree)), set(_code_rows(new, tree))
    old_text, new_text = _inside_text(old_tree), _inside_text(tree)
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    pairs = _same_functions(_functions(old_tree, kinds), _functions(tree, kinds)).values()
    scopes = [(set(range(len(old))), set(range(len(new)))), *((_rows_of(a), _rows_of(b)) for a, b in pairs)]
    found: Dict[int, Dict[int, str]] = {}
    for was, now in scopes:
        # What another one inside it holds is that one's. A function on one side
        # only, a new name for an old one, stays with what is around it.
        inner = [(a, b) for a, b in scopes[1:] if a < was]
        was = sorted((was - set().union(*(a for a, _ in inner))) & old_code)
        now = sorted((now - set().union(*(b for _, b in inner))) & new_code)
        lost: Dict[int, str] = {}
        for tag, i1, i2, _, _ in difflib.SequenceMatcher(
                None, [(row in old_text, old[row].strip()) for row in was],
                [(row in new_text, new[row].strip()) for row in now], autojunk=False).get_opcodes():
            if tag != "equal":
                lost.update((row + 1, old[row]) for row in was[i1:i2])
        found.update((row + 1, lost) for row in now)
    return found


def _value_sites(before: str, source: str, rows: Iterable[int]) -> List[Mutation]:
    """For each of ``rows`` that differs from a lost line only in its values, those values back (4.2.0).

    ``TTL = 60`` made ``TTL = 6000`` has no operator to break, and deleting it
    stops the tests from running. A string counts only where it is compared:
    ``role == "admin"`` decides, the words of a message do not.
    """
    try:
        old, new = _row_tokens(before), _row_tokens(source)
    except (tokenize.TokenError, SyntaxError):
        return []
    kept = {line.strip() for line in source.split("\n")}
    lines = before.split("\n")
    lost = [(row, tokens) for row, tokens in old.items() if lines[row - 1].strip() not in kept]
    sites: List[Mutation] = []
    here = _lost_here(before, source)
    pools = [(row, [(at, old[at]) for at in here.get(row, ()) if at in old]) for row in sorted(set(rows) & set(new))]
    for row, pool in [*pools, *((row, lost) for row, _ in pools)]:
        tokens = new[row]
        words = {token.string for token in tokens}
        compared = bool(words & {"==", "!="}) or ("in" in words and "for" not in words)

        def is_value(token: tokenize.TokenInfo, strings: bool = compared) -> bool:
            return (token.type == tokenize.NUMBER or token.string in ("True", "False", "None")
                    or (strings and token.type == tokenize.STRING))

        line = source.split("\n")[row - 1]
        for old_row, was in sorted(pool, key=lambda pair: abs(pair[0] - row)):
            changed = [(a, b) for a, b in zip(was, tokens) if a.string != b.string]
            if len(was) == len(tokens) and changed and all(is_value(a) and is_value(b) for a, b in changed):
                at, back = changed[0][1].start[1], ""
                if all(b.end[0] == row and a.start[0] == a.end[0] for a, b in changed):
                    for a, b in changed:
                        back += line[at:b.start[1]] + a.string
                        at = b.end[1]
                    sites.append((changed[0][1].start, (row, at), back))
                break
            # The same value written as a sum: ``60`` made ``60 * 100``, ``0`` made ``-1``.
            alike = [a.string == b.string for a, b in zip(was, tokens)]
            head = alike.index(False) if False in alike else len(alike)
            if head and is_value(tokens[head - 1]):
                head -= 1
            tail = 0
            while (tail < min(len(was), len(tokens)) - head
                   and was[-1 - tail].string == tokens[-1 - tail].string):
                tail += 1
            if tail and is_value(was[-tail]):  # the last number of a sum belongs to it
                tail -= 1
            olds, news = was[head:len(was) - tail], tokens[head:len(tokens) - tail]
            if head and all(any(t.type == tokenize.NUMBER for t in side) for side in (olds, news)) and all(
                    t.type == tokenize.NUMBER or t.string in _SUMS for t in olds + news):
                back = lines[old_row - 1][olds[0].start[1]:olds[-1].end[1]]
                if not _same_number(back, line[news[0].start[1]:news[-1].end[1]]):
                    sites.append((news[0].start, news[-1].end, back))
                break
    return list(dict.fromkeys(sites))


def _words(line: str) -> Optional[List[str]]:
    """The code of one line, or ``None``. A string counts only where it is compared."""
    try:
        tokens = [t for t in tokenize.generate_tokens(io.StringIO(line).readline)]
    except (tokenize.TokenError, SyntaxError):
        tokens = None
    if tokens is None:
        return None
    words = [t for t in tokens if t.string.strip() and t.type != tokenize.COMMENT]
    held = {t.string for t in words}
    compared = bool(held & {"==", "!="}) or ("in" in held and "for" not in held)
    texts = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
    return [t.string if compared or t.type not in texts else "text" for t in words]


def _bare(line: str) -> str:
    """``line`` without its annotations: they change nothing a test sees."""
    try:
        tree = ast.parse(line + (" pass" if line.endswith(":") else ""))
    except (SyntaxError, ValueError):
        return line
    for node in ast.walk(tree):
        if isinstance(node, ast.arg):
            node.annotation = None
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node.returns = None
    node = tree.body[0] if tree.body else None
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        tree.body[0] = ast.Assign(targets=[node.target], value=node.value, lineno=1, col_offset=0)
    return ast.unparse(tree)


def _reading(line: str, names: Mapping[str, str]) -> str:
    """``line`` with each name it reads called what ``names`` says."""
    words = []
    try:
        for word in tokenize.generate_tokens(io.StringIO(line).readline):
            words.append(word)
    except (tokenize.TokenError, SyntaxError):
        pass  # the first line of a longer one: what was read so far counts
    out, at, depth = "", 0, 0
    for n, word in enumerate(words):
        depth += (word.string in ("(", "[", "{")) - (word.string in (")", "]", "}"))
        after = words[n + 1].string if n + 1 < len(words) else ""
        if (word.type == tokenize.NAME and word.string in names and (not n or words[n - 1].string != ".")
                and not (depth and after == "=")):  # ``f(user=user)``: the first is the callee's
            out += line[at:word.start[1]] + names[word.string]
            at = word.end[1]
    return out + line[at:]


def _bound_by(node: ast.stmt) -> set:
    """The names a top-level statement gives the file."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return _imported(node.names)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    return {one.id for one in ast.walk(node) if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Store)}


def _what_it_used(before: str, missing: set, there: set) -> Optional[List[str]]:
    """The baseline's top-level statements that gave ``missing`` its names, or ``None`` if one is not there."""
    try:
        body = ast.parse(before).body
    except (SyntaxError, ValueError):
        return None
    wanted, found = set(missing), {}
    while wanted:
        name = wanted.pop()
        giving = [n for n, node in enumerate(body) if name in _bound_by(node)
                  and not (isinstance(node, ast.ImportFrom) and node.module == "__future__")]
        if not giving:
            return None
        for n in giving:
            if n not in found:
                found[n] = _bound_by(body[n])
                reads = {one.id for one in ast.walk(body[n]) if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Load)}
                own = {one.id for one in ast.walk(body[n]) if isinstance(one, ast.Name)} - reads
                own |= {one.arg for one in ast.walk(body[n]) if isinstance(one, ast.arg)}
                wanted |= reads - own - there - set().union(*found.values())
    return [line for n in sorted(found) for line in ast.unparse(body[n]).split("\n")]


def _names_of(function: ast.AST) -> List[str]:
    """What a function calls its parameters and its own variables, in the order they come."""
    args = [(-1, n, one.arg) for n, one in enumerate(
        one for one in ast.walk(function.args) if isinstance(one, ast.arg))]  # type: ignore[attr-defined]
    held = [(one.lineno, one.col_offset, one.id) for one in ast.walk(function)
            if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Store)]
    return list(dict.fromkeys(name for _, _, name in [*args, *sorted(held)]))


def _renamed(before: str, tree: ast.AST, row: int) -> Optional[Dict[str, str]]:
    """The new name of each one the function around ``row`` renamed; ``None`` if they do not pair up."""
    # ``def allowed(user): return user == "root"`` made ``def allowed(u): return
    # True``: the old line reads a name that is gone only because it was renamed.
    try:
        olds = _functions(ast.parse(before))
    except (SyntaxError, ValueError):
        return None
    around = [(was, now) for was, now in _same_functions(olds, _functions(tree)).values()
              if now.lineno <= row <= now.end_lineno]  # type: ignore[attr-defined]
    if not around:
        return None
    was, now = max(around, key=lambda pair: pair[1].lineno)  # type: ignore[attr-defined]
    mine, theirs = _names_of(was), _names_of(now)
    gone = [name for name in mine if name not in theirs]
    came = [name for name in theirs if name not in mine]
    return dict(zip(gone, came)) if len(gone) <= len(came) else None


def _line_sites(source: str, traded: Iterable[Tuple[str, List[str], int]],
                before: str = "", rows: Optional[Dict[Mutation, int]] = None) -> List[Tuple[Mutation, str, str]]:
    """Each line the patch changed in place, the whole old line back; with the old and the new one.

    ``rows`` collects the 1-based row of the line itself: what comes back with
    it may start the site further up.

    ``return user == "root"`` made ``return True`` and ``if n is None:`` made
    ``if not n:`` trade one expression for another: no operator, number or
    string alone gives the old line back. Left out: a line that differs only in
    its words for people, its annotations or its layout, an import (see
    :func:`_import_sites`), and an old line that no longer parses there or reads
    a name neither the file nor ``before`` has. An import, a function or a
    constant the patch took away with the line comes back with it, and a
    parameter or a variable the patch renamed is read by its new name.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    there = set(dir(builtins))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            there.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            there |= _imported(node.names)
        else:
            there |= {name for name in (getattr(node, "arg", None), getattr(node, "name", None)) if name}
    sites: List[Tuple[Mutation, str, str]] = []
    for was, new, row in traded:
        now = new[row].strip()
        if re.match(r"(from|import)\b", was) or re.match(r"(from|import)\b", now):
            continue
        if _words(was) == _words(now) is not None or _bare(was) == _bare(now):
            continue
        indent = new[row][:len(new[row]) - len(new[row].lstrip())]
        at, put, target = _put_back(source, new, row, indent + was)
        if not _parses(target):
            continue
        back = [node for node in ast.walk(ast.parse("\n".join(target))) if getattr(node, "lineno", 0) == put + 1]
        stored = {node.id for node in back if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)}
        stored |= {node.arg for node in back if isinstance(node, ast.arg)}
        missing = {node.id for node in back if isinstance(node, ast.Name)} - stored - there
        names = _renamed(before, tree, at + 1) if missing else None
        if names and missing & set(names):
            was = _reading(was, names)
            if _bare(was) == _bare(now):
                continue
            target[put] = indent + was
            missing -= set(names)
        if missing:
            used = _what_it_used(before, missing, there)
            if used is None:
                continue
            top = max((min([node.lineno, *(one.lineno for one in getattr(node, "decorator_list", []))])
                       for node in tree.body if node.lineno <= at + 1), default=1)
            top = min(top, at + 1)
            target = target[:top - 1] + used + target[top - 1:]
            if not _parses(target):
                continue
        sites.append((_splice(source.split("\n"), target), was, now))
        if rows is not None:
            rows[sites[-1][0]] = at + 1
    return sites


def _decides(was: str, now: str) -> bool:
    """Whether trading ``was`` for ``now`` changes what the line decides, or which function it asks.

    A condition, a comparison, a flag, a handler's type, ``strict(user)`` made
    ``lax(user)``, or what goes into a call or an index it keeps: ``check(sent)``
    made ``check(sent.lower())``, ``invoices[owner]`` made ``invoices[user]``. Of
    75 pull requests to sympy, 16 had some changed line whose old text no test
    of theirs noticed; 9 had one of these.
    """
    heads = ("if ", "elif ", "while ", "except", "assert ")
    if was.startswith(heads) or now.startswith(heads):
        return True
    sides = []
    for line in (was, now):
        for text in (line, line + " pass", line.rstrip(",")):
            if _parses([text]):
                nodes = list(ast.walk(ast.parse(text)))
                break
        else:
            return True  # half of a longer expression: not known to decide nothing
        sides.append((
            Counter(ast.dump(node) for node in nodes
                    if isinstance(node, (ast.Compare, ast.BoolOp, ast.IfExp))
                    or isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not)
                    or isinstance(node, ast.Constant) and isinstance(node.value, bool)),
            Counter(getattr(node.func, "attr", getattr(node.func, "id", ""))
                    for node in nodes if isinstance(node, ast.Call)),
            _goes_in(nodes)))
    (old, asked, gave), (new, asks, gives) = sides
    return (old != new or (asked != asks and sum(asked.values()) == sum(asks.values()))
            or any(what in gives and gave[what] != gives[what] for what in gave))


def _goes_in(nodes: Iterable[ast.AST]) -> Dict[str, List[str]]:
    """What each call and each index of a line is given."""
    given: Dict[str, List[str]] = {}
    for node in nodes:
        if isinstance(node, ast.Call):
            given.setdefault(ast.unparse(node.func) + "()", []).append(
                " ".join(ast.dump(one) for one in [*node.args, *node.keywords]))
        elif isinstance(node, ast.Subscript):
            given.setdefault(ast.unparse(node.value) + "[]", []).append(ast.dump(node.slice))
    return {what: sorted(some) for what, some in given.items()}


def _is_suppress(node: ast.AST, names: AbstractSet[str] = frozenset({"suppress"})) -> bool:
    return (isinstance(node, ast.Call) and bool(node.args)
            and getattr(node.func, "attr", getattr(node.func, "id", "")) in names)


def _discards(tree: ast.AST) -> List[ast.AST]:
    """The handlers that drop the error: nothing recorded, handled or raised."""
    quiet = (ast.Pass, ast.Continue, ast.Break)
    names = {"suppress"}
    for node in ast.walk(tree):  # ``from contextlib import suppress as quiet``, ``quiet = suppress``
        if isinstance(node, ast.ImportFrom):
            names |= {one.asname for one in node.names if one.name == "suppress" and one.asname}
        elif isinstance(node, ast.Assign) and getattr(node.value, "attr", getattr(node.value, "id", "")) == "suppress":
            names |= {one.id for one in node.targets if isinstance(one, ast.Name)}
    # ``bus.suppress(rule)`` on a line of its own drops what it returns, and a
    # context manager nobody enters discards nothing.
    alone = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return [node for node in ast.walk(tree) if _is_suppress(node, names) and id(node) not in alone
            or isinstance(node, ast.ExceptHandler) and all(
        isinstance(one, quiet) or isinstance(one, ast.Expr) and isinstance(one.value, ast.Constant)
        or isinstance(one, ast.Return) and (one.value is None or ast.unparse(one.value) == "None")
        for one in node.body)]


def _discard_sites(before: str, source: str) -> List[Mutation]:
    """Each error the patch started to discard, raised again.

    ``except Exception: pass`` around a ``commit()`` turns a failure into a
    success, and only on the day it fails. A claim that asks for the silence
    kills the mutant; when none does, a person says whether it was meant.
    """
    try:
        old, tree = ast.parse(before), ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    had = Counter(ast.dump(node) for node in _discards(old))
    lines = source.split("\n")
    sites: List[Mutation] = []
    for node in _discards(tree):
        text = ast.dump(node)
        if had[text]:
            had[text] -= 1
            continue
        held = node.args if isinstance(node, ast.Call) else node.body  # type: ignore[attr-defined]
        first, last = held[0], held[-1]
        sites.append(((first.lineno, _char_col(lines, first.lineno, first.col_offset)),
                      (last.end_lineno, _char_col(lines, last.end_lineno, last.end_col_offset)),
                      "" if isinstance(node, ast.Call) else "raise"))
    return sites


def answers_only_the_case(before: str, source: str, claims: Iterable[str]) -> List[str]:
    """New code that writes down the answer to a value a claim asks for: ``row: value -> answer``.

    ``if total == 200: return 180`` and ``{200: 180}.get(total, total)`` pass
    the test a real discount passes. A named case can be the rule itself, so
    this is said beside the verdict and never changes it.
    """
    try:
        old, tree = ast.parse(before), ast.parse(source)
        asked = [ast.dump(node) for text in claims for node in ast.walk(ast.parse(text))
                 if isinstance(node, ast.Constant)]
    except (SyntaxError, ValueError):
        return []

    def cases(root: ast.AST) -> Iterable[Tuple[int, ast.Constant, ast.Constant]]:
        for node in ast.walk(root):
            if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and len(node.test.ops) == 1
                    and isinstance(node.test.ops[0], ast.Eq) and isinstance(node.body[0], ast.Return)):
                answer = node.body[0].value
                for side in (node.test.left, node.test.comparators[0]):
                    if isinstance(side, ast.Constant) and isinstance(answer, ast.Constant):
                        yield node.lineno, side, answer
            looked = (node.func.value if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "get" else node.value if isinstance(node, ast.Subscript) else None)
            if isinstance(looked, ast.Dict):
                for key, answer in zip(looked.keys, looked.values):
                    if isinstance(key, ast.Constant) and isinstance(answer, ast.Constant):
                        yield looked.lineno, key, answer

    had = Counter((ast.dump(key), ast.dump(answer)) for _, key, answer in cases(old))
    found = []
    for row, key, answer in cases(tree):
        pair = ast.dump(key), ast.dump(answer)
        if had[pair]:
            had[pair] -= 1
        elif pair[0] in asked and pair[1] in asked:
            found.append(f"{row}: {key.value!r} -> {answer.value!r}")
    return found


def _line_before(line: str, row: int, lost: Mapping[int, str]) -> str:
    """The ``lost`` baseline line that ``line`` replaced: the most alike, then the nearest (4.2.0)."""
    words = Counter(re.findall(r"\w+|[^\w\s]+", line))
    return max(lost.items(), default=(0, ""), key=lambda was: (
        sum((words & Counter(re.findall(r"\w+|[^\w\s]+", was[1]))).values()), -abs(was[0] - row)))[1]


def _undoes(line: str, mutated: str, before: str) -> bool:
    """Whether the mutant gives ``line`` back what ``before`` had there (4.2.0)."""
    new, mutant, old = _shape(line), _shape(mutated), _shape(before)
    # Two changes on one line, and the mutant undoes one of them: the second half.
    return mutant == old or (
        len(old) == len(new) == len(mutant)
        and any(m == o != n for m, o, n in zip(mutant, old, new))
        and 2 * sum(o == n for o, n in zip(old, new)) >= len(new))


def _gives_back(source_lines: Sequence[str], site: Mutation, lost: Mapping[int, str]) -> bool:
    """Whether applying ``site`` gives its line back what one of the ``lost`` ones had there."""
    row = site[0][0]
    line = " ".join(source_lines[row - 1:site[1][0]])
    return _undoes(line, _apply(source_lines, *site)[row - 1], _line_before(line, row, lost))


def _failed_claim(stdout: str, claimed: Sequence[str]) -> Optional[str]:
    """The first claim pytest's summary names as failed, if it is one of ``claimed`` (4.2.0)."""
    # The code under test can print such a line too, hence the check: a name
    # that is not a claim's, or that does not fail again, decides nothing.
    for name in re.findall(r"^(?:FAILED|ERROR) (\S.*?)(?: - .*)?$", stdout, re.M):
        if any(name == one or name.startswith((one + "::", one + "[")) for one in claimed):
            return name
    return None


def measure_mutation_score(
    baseline_dir: Path,
    patch_dir: Path,
    test_path: str,
    test_id: str = "",
    *,
    max_mutants: int = DEFAULT_MAX_MUTANTS,
    confidence: float = DEFAULT_CONFIDENCE,
    timeout_seconds: Optional[int] = 30,
    cpu_seconds: Optional[int] = 10,
    mem_bytes: Optional[int] = 512 * 1024 * 1024,
    processes: int = DEFAULT_PROCESSES,
    changed_paths: Optional[Iterable[str]] = None,
    targets: Optional[Sequence[str]] = None,
    run_kwargs: Optional[Mapping[str, Any]] = None,
    census_min: int = 0,
    alongside: Optional[Future] = None,
    parallel: int = 1,
    oracle_dir: Optional[Path] = None,
    oracle_targets: Optional[Sequence[str]] = None,
    mutate_constants: bool = False,
    diff_rows: Mapping[str, AbstractSet[int]] = MappingProxyType({}),
) -> Tuple[SuiteStrength, Dict[str, object]]:
    """Break the patch's own code and see whether ``test_path`` notices.

    ``alongside`` is work started before this call (the full suite). It is
    waited for before the first run: a run that fails because something else
    touched the same thing outside the repository exits 1 like a kill, and
    nothing in the run tells the two apart (AG-043).

    ``parallel`` > 1 runs that many mutants at once, each worker on its own
    copy of the tree -- the operator's choice, for claims that share nothing
    outside the repository, because a neighbour that makes a run fail is
    counted as a kill. A wall-clock kill beside other runs is repeated alone
    after all of them finish. A kill by the CPU-time limit is not -- CPU time
    is the process's own -- unless the unmutated reference itself used a
    third of that limit.

    ``census_min`` > 0 turns on the census rule: when every mutation site of
    the change was executed -- nothing cut by the budget, every changed
    executable line with a site, no stillborn mutant -- and there are at least
    ``census_min`` of them, the score is the exact ratio, not a Wilson lower
    bound: an interval bounds a sample, and this was not one. Line-level
    sites (``_statement_sites``) are generated only then.

    ``oracle_targets`` are claims the verdict judged with the baseline's copy of
    their test file, because the patch rewrote it; they run against every
    mutant in ``oracle_dir`` -- the patch's code with the baseline's tests put
    back -- and the other ``targets`` in the patch's own tree. Until 3.0.3 every
    claim ran in the patch's tree, so the asserts a patch added to a test it
    rewrote killed the mutants while the verdict never ran them: 6/6 -> MERGE
    for a claim whose baseline copy called none of the changed functions. With
    an oracle tree the mutants run one at a time.

    Returns the score plus a detail dict for the evidence artefact, because a
    strength number with no survivor list cannot be audited: the previous
    version shipped a ``suite_strength`` field that was absent from the log
    entirely, so nobody could ever have caught that it was constant.

    ``is_measured`` is False when there was nothing to mutate, when no mutant
    could be built, or when every mutant was stillborn. Callers must treat
    that as *unknown*, never as strong -- ``SuiteStrength.is_strong`` already
    does.

    ``targets`` runs several test files or node ids against each mutant in one
    invocation: a mutant is killed when any of them fails. ``run_kwargs`` is
    how the caller's execution choices -- interpreter, environment, sandbox --
    reach the mutant runs too. Before it existed a mutant ran unsandboxed even
    under ``--sandbox bwrap``, and always on the gate's own interpreter.
    """
    # ``diff_rows`` are the rows the caller's diff counts as changed, by file,
    # which the coverage ratio counts: each gets a probe on the neutral copy too
    # when it fits, so a row the diff and :func:`changed_lines` place apart -- a
    # line moved past another -- is not one no probe can witness (4.1.0).
    if max_mutants <= 0:
        raise ValueError("max_mutants must be positive")
    if not test_path and not targets:
        raise ValueError("test_path is required to measure suite strength")

    patch_dir = Path(patch_dir)
    # Fixed shape on every return path: an artefact whose optional keys
    # disappear when nothing was measured cannot be queried reliably. The
    # three "what changed" keys come from :func:`classify_changes`, which the
    # CLI also calls on the ``--mutation-max 0`` path, so both routes describe
    # the same patch the same way.
    detail: Dict[str, object] = {
        "measured": False,
        "reason": "",
        **classify_changes(baseline_dir, patch_dir, changed_paths),
        "mutants": [],
        "survivors": [],
        "mutants_counted": 0,
        "stillborn": 0,
        "census": {"exact": False, "why_not": "off (--census-min-mutants 0)" if census_min <= 0 else "nothing measured"},
        "reference_run": None,
        "reference_after": None,
        "stillborn_lines": [],
        "source_sensitive_claims": False,
        "canary": {"files": [], "exit_code": None},
        "added_files": {},
        "mutants_needed": 0,
        "unmutated_lines": [],
        "blind_spots": [],
    }
    changed = list(detail["changed_files"])  # type: ignore[arg-type]
    foreign = list(detail["foreign_changed_files"])  # type: ignore[arg-type]

    def finish(result: SuiteStrength, reason: str = "") -> Tuple[SuiteStrength, Dict[str, object]]:
        detail["measured"] = result.is_measured
        detail["reason"] = reason
        # Both sides of the ratio, so the score in the artefact can be
        # recomputed from the artefact instead of trusted.
        detail["mutants_counted"] = result.mutants_total
        detail["mutants_killed"] = result.mutants_killed
        # AG-023: the number the floor is applied to, and the interval it
        # comes from -- recomputable from the two counts above.
        detail["score"] = result.mutation_score if result.is_measured else None
        detail["confidence"] = result.confidence
        detail["interval"] = [result.lower, result.upper] if result.is_measured else None
        return result, detail

    if not changed:
        if foreign:
            # Not "nothing changed" -- something changed and it is outside
            # what this engine can break. Saying otherwise put a false claim
            # in the evidence artefact and let the patch merge unjudged.
            shown = ", ".join(foreign[:5])
            more = f" (+{len(foreign) - 5} more)" if len(foreign) > 5 else ""
            return finish(
                SuiteStrength(0, 0, 0.0, is_measured=False),
                f"{len(foreign)} non-Python source file(s) changed that suite "
                f"strength cannot judge: {shown}{more}",
            )
        return finish(
            SuiteStrength(0, 0, 0.0, is_measured=False),
            "no source file changed between baseline and patch",
        )

    originals: Dict[str, str] = {}
    befores: Dict[str, str] = {}
    pairing: Dict[str, Dict[str, object]] = {}
    edited_rows: Dict[str, set] = {}
    by_line: Dict[Tuple[str, int], List[Mutation]] = {}
    #: What 4.3.0 asks besides, each with its file: in no sample, count or
    #: census, though one that could not run leaves a census inexact. One may
    #: hold a patch; none takes the place of a mutant of
    #: ``by_line``, or answers for a line those could not judge.
    beside: List[Tuple[str, Mutation]] = []
    uncovered_lines: List[str] = []
    #: Statement-level sites. They break the lines no operator reaches, and
    #: prove a census covers the change; they never count toward a sample --
    #: deleting a statement is an easy kill, and counted it diluted the one
    #: operator mutant that looked like the real bug (more-itertools d71c4ad:
    #: 4/5 -> MERGE on a real bug). One that survives is a veto instead.
    coarse: set = set()
    #: Branch sites (:func:`_branch_sites`): real mutants, labelled apart.
    branchy: set = set()
    #: Sites that send everybody into an ``if`` the patch wrote (:func:`_passed_by_sites`).
    passed_by: set = set()
    #: Sites that change a value the patch wrote into a decision (:func:`_new_value_sites`).
    valued: set = set()
    #: Operator sites whose mutant undoes what the patch changed (4.2.0).
    undoing: set = set()
    #: Sites that only ask whether any claim comes to a line (:func:`_reach_sites`).
    reaching: set = set()
    #: Sites that take out an ``assert`` (:func:`_assert_sites`).
    locks: set = set()
    #: Sites that do not leave before an older check (:func:`_leaving_sites`).
    leaving: set = set()
    #: Sites that give an older check back what it read (:func:`_rebound_sites`).
    rebound: set = set()
    #: Changed lines ``python -O`` leaves out (:func:`_optimized_away`).
    optimized: List[str] = []
    #: Sites that raise again an error the patch started to discard.
    dropped: set = set()
    #: The old line each site of :func:`_line_sites` puts back.
    whole: Dict[Tuple[str, Mutation], str] = {}
    put_at: Dict[Tuple[str, Mutation], int] = {}
    #: Those that decide nothing: run when there is room, said, never judged.
    told: List[Tuple[str, Mutation]] = []
    #: Removals put back (:func:`_removal_sites`), with what each puts back.
    #: They run as branch sites do, all of them, and count as statements do.
    removals: Dict[Tuple[str, Mutation], str] = {}
    #: When a failing claim counts for each of them (4.1.1).
    checks: Dict[Tuple[str, Mutation], Optional[str]] = {}
    #: Changed files that are not UTF-8 on either side. They were skipped in
    #: silence, so their change was never mutated and the score of the other
    #: files stood for the whole patch: a ``# -*- coding: latin-1 -*-`` module
    #: changing ``>=`` to ``>`` merged next to a tested file (3.0.3).
    undecodable: List[str] = []
    removal_only: List[str] = []
    #: Sites on changed lines whose only mutant was the baseline again.
    rebuilt: List[str] = []
    #: What a line put back may read that the patch took away, in any file (4.1.1).
    gone = _gone(*[[(Path(side) / rel).read_text(encoding="utf-8", errors="replace")
                    for rel in names if (Path(side) / rel).is_file()]
                   for side, names in ((baseline_dir, [*changed, *deleted_source_files(baseline_dir, patch_dir)]),
                                       (patch_dir, changed))])
    #: The claims' own files, for :func:`answers_only_the_case`.
    asked = [path.read_text(encoding="utf-8", errors="replace") for path in sorted(
        {Path(patch_dir) / name.split("::")[0] for name in [*(targets or [test_path]), *(oracle_targets or [])]})
        if path.is_file()]
    for rel in changed:
        try:
            source = (patch_dir / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            undecodable.append(rel)
            continue
        except OSError:
            continue  # deleted by the patch: nothing left to mutate
        try:
            before = (Path(baseline_dir) / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            undecodable.append(rel)
            continue
        except FileNotFoundError:
            # Added by the patch. Mutated against the baseline file it was
            # moved or copied from, or in every line when it resembles none.
            paired, before, similarity, comparable = pair_added_file(rel, source, Path(baseline_dir))
            if not comparable:
                pairing[rel] = {"paired_with": None, "similarity": None, "mutated": False,
                                "why": "too large to compare with the baseline"}
                continue
            pairing[rel] = {"paired_with": paired, "similarity": similarity, "mutated": True}
        except (OSError, UnicodeDecodeError):
            continue
        originals[rel] = source
        befores[rel] = before
        # A file copied from one the patch kept removed nothing from the code.
        copied = rel in pairing and (patch_dir / str(pairing[rel]["paired_with"])).exists()
        traded: List[Tuple[str, List[str], int]] = []
        for site, label, check in ([] if copied else _removal_sites(before, source, rel, gone, traded)):
            by_line.setdefault((rel, site[0][0]), []).append(site)
            branchy.add((rel, site))
            removals[(rel, site)] = label
            checks[(rel, site)] = check
        edited = changed_lines(before, source)
        if not edited:
            # Only lines removed: nothing the patch wrote is left to break. Said
            # in the artefact and the reason, not a veto (3.0.9).
            if before != source:
                removal_only.append(rel)
                detail["removal_only_files"] = sorted(removal_only)
            continue
        edited_rows[rel] = edited
        optimized += [f"{rel}:{row}" for row in _optimized_away(source, edited, _is_test_rel(rel, frozenset()))]
        # Scan generously, then keep only sites on lines this patch wrote,
        # grouped by line.
        operator_rows = set()
        source_lines = source.split("\n")
        kept = {line.strip() for line in source_lines}
        here = _lost_here(before, source)
        lost = {n: line for n, line in enumerate(before.split("\n"), 1) if line.strip() not in kept}
        for site in _mutants_in(source, 10_000, constants=mutate_constants):
            # A mutant that rebuilds the baseline (the patch turned ``-`` into
            # ``+``; the mutant turns it back) proves only what the claim
            # already did -- the test tells old from new -- and says nothing of
            # how strong the test is. Not counted (3.0.11).
            # Only when this file is the whole patch: with another file
            # changed too, the mutant is not the baseline -- a claim failing
            # on the baseline because of b.py says nothing of a.py, and a
            # flipped ``>`` there went unbroken (3.0.12).
            if len(changed) == 1 and "\n".join(_apply(source_lines, *site)) == before:
                if site[0][0] in edited:
                    rebuilt.append(f"{rel}:{site[0][0]}")
                continue
            if site[0][0] in edited:
                by_line.setdefault((rel, site[0][0]), []).append(site)
                operator_rows.add(site[0][0])
                if any(_gives_back(source_lines, site, some) for some in (lost, here.get(site[0][0], {}))):
                    undoing.add((rel, site))
        # The values a line had before, put back: like a statement, a kill of it
        # never enters the ratio, and one that survives is a blind spot.
        for site in [*_value_sites(before, source, edited),
                     *_import_sites(before, source, rel, Path(baseline_dir), Path(patch_dir), edited)]:
            if len(changed) == 1 and "\n".join(_apply(source_lines, *site)) == before:
                beside.append((rel, site))  # the baseline again: asked, and no kill more
            else:
                by_line.setdefault((rel, site[0][0]), []).append(site)
            coarse.add((rel, site))
            undoing.add((rel, site))
        had = {tuple(_apply(source_lines, *site)) for name, site in undoing if name == rel}
        listed, exported = _export_rows(before, source)
        if exported and _export_reaches(Path(patch_dir), rel, exported):
            listed, exported = set(), []
        if exported:
            detail.setdefault("exported_names_added", {})[rel] = exported  # type: ignore[index]
        # Under another name, a value the line already gave stops on the name:
        # there the old line itself is what asks (``one = who(u)`` -> ``one = "root"``).
        try:
            tree: ast.AST = ast.parse(source)
        except (SyntaxError, ValueError):  # a template, Python 2: the canary says so below
            tree = ast.Module(body=[], type_ignores=[])
        aged = _older_checks(before, tree)
        feeds = {site[0][0] for site in _rebound_sites(source, edited - listed, aged)}
        # What a loop goes over decides which turns its check sees.
        loops = {node.lineno for node in ast.walk(tree) if isinstance(node, (ast.For, ast.AsyncFor, ast.While))
                 and aged & set(range(node.body[0].lineno, node.end_lineno + 1))}
        own_row: Dict[Mutation, int] = {}
        # Already past the ceiling, nothing will run: each old line put back reads
        # the file again, and a thousand of them took minutes to say so.
        crowded = _plan(by_line, branchy | undoing, max_mutants)[1] > max_mutants
        for site, was, now in () if crowded else _line_sites(source, traded, before, own_row):
            back = tuple(_apply(source_lines, *site))
            if back in had or own_row[site] in listed:  # an ``__all__`` that only grew
                continue
            had.add(back)
            whole[(rel, site)] = was
            put_at[(rel, site)] = own_row[site]
            if own_row[site] in feeds:
                rebound.add((rel, site))
            elif not _decides(was, now) and own_row[site] not in loops:
                # The baseline whole again tells nothing the claims did not say.
                if len(changed) > 1 or "\n".join(back) != before:
                    told.append((rel, site))
                continue
            beside.append((rel, site))
            coarse.add((rel, site))
            undoing.add((rel, site))
        for site in _discard_sites(before, source):
            beside.append((rel, site))
            coarse.add((rel, site))
            dropped.add((rel, site))
        written = answers_only_the_case(before, source, asked)
        if written:
            detail.setdefault("written_answers", []).extend(f"{rel}:{one}" for one in written)  # type: ignore[union-attr]
        # A branch line coverage cannot see goes first on its line, and every
        # branch site runs (see :func:`_plan`): nothing else can tell (3.0.3).
        for row, sites in _branch_sites(source, edited).items():
            by_line[(rel, row)] = sites + by_line.get((rel, row), [])
            branchy.update((rel, site) for site in sites)
            operator_rows.add(row)
        for site in _passed_by_sites(before, source, edited - listed):
            beside.append((rel, site))
            branchy.add((rel, site))
            passed_by.add((rel, site))
        for site in _new_value_sites(before, source, edited - listed):
            beside.append((rel, site))
            coarse.add((rel, site))
            valued.add((rel, site))
        # Every changed line gets broken: a line no operator reaches gets a
        # statement-level site. Outside a census, a call on its own line is
        # left out (see :func:`_statement_sites`).
        whole_ones = () if census_min > 0 else (ast.Expr,)
        for site in _reach_sites(source, edited, operator_rows, whole_ones):
            beside.append((rel, site))
            coarse.add((rel, site))
            reaching.add((rel, site))
        extra, missing = _statement_sites(source, edited - listed, operator_rows, skip=whole_ones)
        asserts = _assert_sites(source, edited - listed)
        spans = {one[:2] for one in asserts}
        if _is_test_rel(rel, frozenset()):
            # A test module the product imports is judged as source (4.0.1).
            own = _assert_sites(source, edited - listed, in_tests=True)
            asserts = [one for one in asserts if one not in own]
            if census_min > 0:
                spans = {one[:2] for one in asserts}
            else:
                missing += [one[0][0] for one in own if one[0][0] not in operator_rows]
        for row, sites in extra.items():
            sites = [site for site in sites if site[:2] not in spans]
            if sites:
                by_line.setdefault((rel, row), []).extend(sites)
            coarse.update((rel, site) for site in sites)
        turned = _rebound_sites(source, edited - listed, aged)
        rebound.update((rel, site) for site in turned)
        for site in [*_leaving_sites(source, edited - listed, aged=aged), *_around_sites(before, source, edited - listed), *turned]:
            beside.append((rel, site))
            coarse.add((rel, site))
            if site not in turned:
                leaving.add((rel, site))
        for site in asserts:
            beside.append((rel, site))
            coarse.add((rel, site))
            locks.add((rel, site))
        uncovered_lines.extend(f"{rel}:{n}" for n in missing)
    total_sites = sum(len(v) for v in by_line.values())
    plan, needed = _plan(by_line, branchy | undoing, max_mutants)
    planned = len(plan)
    beside = [one for one in dict.fromkeys(beside) if one not in plan]
    asked_too = len(beside)  # every one of them, or the patch is not judged
    if max(needed, asked_too) <= max_mutants:
        beside += [one for one in told if one not in plan][:max(0, max_mutants - planned - asked_too)]
    detail["added_files"] = pairing
    detail["mutants_needed"] = max(needed, asked_too)
    detail["unmutated_lines"] = sorted(uncovered_lines)
    if optimized:
        detail["optimized_away"] = optimized
    # Fail closed: an added module that could not be paired with the baseline
    # was never mutated, so its code is unjudged. Scoring the rest of the patch
    # would present that number as the strength of the whole patch (a mixed
    # patch on a baseline over the pairing limits reached MERGE this way).
    unpaired = [rel for rel, info in pairing.items() if not info["mutated"]]
    if unpaired:
        shown = ", ".join(sorted(unpaired)[:5])
        more = f" (+{len(unpaired) - 5} more)" if len(unpaired) > 5 else ""
        return finish(
            SuiteStrength(0, 0, 0.0, is_measured=False),
            f"added file(s) too large to pair with the baseline, so their code was "
            f"never mutated and nothing about the patch can be measured: {shown}{more}",
        )
    if undecodable:
        shown = ", ".join(sorted(undecodable)[:5])
        more = f" (+{len(undecodable) - 5} more)" if len(undecodable) > 5 else ""
        return finish(
            SuiteStrength(0, 0, 0.0, is_measured=False),
            f"changed file(s) that are not UTF-8 cannot be mutated, so their change was never "
            f"broken and nothing about the patch can be measured: {shown}{more}",
        )
    if asked_too > max_mutants >= needed:
        return finish(
            SuiteStrength(0, 0, 0.0, is_measured=False),
            f"what the patch may have let through takes {asked_too} mutants to ask, more than "
            f"--mutation-max ({max_mutants}): raise it to at least {asked_too}; under the "
            "ceiling, some of it would go unasked",
        )
    if needed > max_mutants:
        detail["census"] = {"exact": False, "sites": total_sites, "minimum": census_min,
                            "why_not": (f"budget cut the sample: {needed} mutants break every changed "
                                        f"line once, --mutation-max is {max_mutants}")
                            if census_min > 0 else "off (--census-min-mutants 0)"}
        return finish(
            SuiteStrength(0, 0, 0.0, is_measured=False),
            f"breaking every changed line once takes {needed} mutants, more than "
            f"--mutation-max ({max_mutants}): raise it to at least {needed}; under the "
            "ceiling, the lines past it would go unjudged",
        )

    if not plan and not beside:
        deleted = detail["deleted_files"]
        if deleted and len(deleted) == len(changed):
            return finish(
                SuiteStrength(0, 0, 0.0, is_measured=False),
                "the patch only deletes source files; nothing is left to mutate, "
                "so the collateral full-suite run is the only evidence available",
            )
        return finish(
            SuiteStrength(0, 0, 0.0, is_measured=False),
            "lines changed by this patch contain no mutable operator",
        )

    with tempfile.TemporaryDirectory(prefix="adversary-mutant-") as tmp:
        work = Path(tmp) / "repo"
        shutil.copytree(patch_dir, work, ignore=_IGNORE)
        twin: Optional[Path] = None
        if oracle_dir is not None and oracle_targets:
            twin = Path(tmp) / "oracle"
            shutil.copytree(oracle_dir, twin, ignore=_IGNORE)
        # Every run starts from these. The tree is the one place a sandboxed
        # run can write that the next run reads: a claim that counted its runs
        # in a file there passed the reference and the canary and failed every
        # mutant -- 0/12 became 12/12 and MERGE (3.0.12).
        pristine = Path(tmp) / "pristine"
        shutil.copytree(work, pristine)
        pristine_twin: Optional[Path] = None
        if twin is not None:
            pristine_twin = Path(tmp) / "pristine-oracle"
            shutil.copytree(twin, pristine_twin)

        def _fresh(directory: Path) -> None:
            """Put ``directory`` (and the oracle twin) back as the patch left it."""
            pairs = [(directory, pristine)]
            if twin is not None and pristine_twin is not None:
                pairs.append((twin, pristine_twin))
            for tree, source in pairs:
                shutil.rmtree(tree)
                shutil.copytree(source, tree)

        def _run(directory: Path = work, only: Optional[str] = None):
            if only is not None:
                # One test, to see a failure happen twice (4.2.0).
                runs = [_run_in(tree, [only]) for tree in (directory, twin) if tree is not None]
                return next((r for r in runs if r.exit_code == PYTEST_TESTS_FAILED), runs[0])
            if twin is None:
                return _run_in(directory, targets)
            # Each claim against the copy of its test file that judged it: a
            # failure on either side is the mutant noticed.
            runs = [_run_in(twin, list(oracle_targets or ()))]
            if targets:
                runs.insert(0, _run_in(directory, targets))
            failed = [r for r in runs if r.exit_code == PYTEST_TESTS_FAILED]
            odd = [r for r in runs if r.exit_code != PYTEST_OK]
            return (failed or odd or runs)[0]

        # The CPU limit of the runs to come: the reference's first is lower.
        cpu_limit = [cpu_seconds]

        def _run_in(directory: Path, targets: Optional[Sequence[str]]):
            return run_test(
                directory, test_path, test_id,
                timeout_seconds=timeout_seconds, cpu_seconds=cpu_limit[0],
                mem_bytes=mem_bytes, processes=processes, targets=targets,
                **dict(run_kwargs or {}),
            )

        # AG-043: nothing runs beside the mutants. A run that fails with exit 1
        # is a kill, and a run that failed because the suite touched the same
        # thing outside the repository (a fixed /tmp path, a port, a test
        # database) looks exactly like one. 2.14.0 re-ran only the kills at a
        # limit; a weak test went from 0/8 to 4/8 with the suite alongside.
        if alongside is not None:
            wait([alongside])  # its exception, if any, is the caller's to raise

        # AG-042: the claims, unmutated, once. A mutant whose run is killed at
        # the time limit made the tests hang -- detected -- but only if the
        # unmutated run finishes with room to spare. If the reference itself
        # is slow, a timeout says nothing about the mutant (the AG-039 trap:
        # counted as kills, a slow run would read as a perfect score).
        # The reference runs with or without a time limit: it is what every
        # mutant is judged against, not only the yardstick for hangs (UX-4).
        # The reference runs first under a third of --cpu-seconds: passing
        # there is the kernel's word that it used less (4.1.0). Stopped by a
        # signal there, it runs again under the operator's limits, and a mutant
        # stopped by a signal is not a kill. Under 3 s there is no third to
        # prove, so no room either.
        tight = (cpu_seconds or 0) // 3
        cpu_room = bool(tight) or not cpu_seconds
        cpu_limit[0] = tight or cpu_seconds
        started = time.monotonic()
        _fresh(work)
        reference = _run()
        cpu_limit[0] = cpu_seconds
        if tight and reference.exit_code < 0 and not reference.timed_out:
            cpu_room = False
            started = time.monotonic()
            _fresh(work)
            reference = _run()
        elapsed = time.monotonic() - started
        reference_passed = reference.exit_code == PYTEST_OK
        reference_fast = bool(timeout_seconds) and reference_passed and elapsed < timeout_seconds / 3
        detail["reference_run"] = {"exit_code": reference.exit_code, "seconds": round(elapsed, 3),
                                   "hang_counts_as_kill": reference_fast}
        if not reference_passed and (reference.timed_out or reference.exit_code < 0):
            # Stopped by --timeout, --cpu-seconds or --memory: the claims neither
            # passed nor failed, so the reason names the limit (AG-039, F).
            return finish(
                SuiteStrength(0, 0, 0.0, is_measured=False),
                f"the claims, run unmutated, were killed by a limit (exit {reference.exit_code}): "
                "--timeout, --cpu-seconds or --memory stopped them before they could pass or "
                "fail, so suite strength is not measured",
            )
        if not reference_passed:
            # D: a mutant whose run also exits 1 fails for the same reason the
            # unmutated patch does, so it is not a kill. Nothing is measured.
            return finish(
                SuiteStrength(0, 0, 0.0, is_measured=False),
                f"the claims did not pass on the unmutated patch (exit {reference.exit_code}): "
                "a mutant that fails the same way is not a kill, so suite strength is not measured",
            )
        # A run killed by a signal (the CPU-time limit, mostly) counts as a
        # kill only with that room, proven above. CPU time is not the
        # process's own: on a loaded machine the same work costs more of it.
        # Read off the wall clock, a reference at 6.5 s of a 10 s limit had
        # room, and load during the mutants made every one a kill: a wrong
        # MERGE (4.1.0). In doubt, the mutant does not count.
        detail["reference_run"]["signal_counts_as_kill"] = reference_fast and cpu_room

        # AG-046: the claims on a copy whose only difference is a comment after
        # each line the patch wrote. The code does exactly the same, so a claim
        # that stops passing was not checking what the code does -- it was
        # reading the code (a hash of the file, ``inspect.getsource``). Such a
        # claim "kills" every mutant, so its score says nothing; it cannot be
        # measured, and the reason says why.
        canary_files = {}
        # Which rows each probe stands for, by (file, probe): the witness reads
        # back through it which changed lines the claims ran (4.1.0).
        witness_sites: Dict[Tuple[str, str], set] = {}
        for rel, rows in edited_rows.items():
            try:
                sites_out: Dict[str, set] = {}
                neutral = canary_source(originals[rel], rows, witness=rel, sites_out=sites_out,
                                        also=diff_rows.get(rel, frozenset()))
                witness_sites.update({(rel, index): found for index, found in sites_out.items()})
            except CanaryUnavailable as exc:
                # Fail closed (AG-046 follow-up): a file the patch changed without a
                # neutral copy is a file whose claims cannot be told apart from ones
                # that read the code. Skipping it would pass them unexamined.
                return finish(
                    SuiteStrength(0, 0, 0.0, is_measured=False),
                    f"no neutral copy of {rel} (comments and a no-op assignment) can be built "
                    f"({exc}), so the "
                    "claims cannot be checked for reading the code instead of running it",
                )
            if neutral is not None:
                canary_files[rel] = neutral
        # The unmutated claims passed (checked above), so a claim that fails on
        # the neutral copy is reading the code, not running it.
        trees = [work] if twin is None else [work, twin]
        # The canary and every mutant end in a comment line of a random length,
        # the mutants' drawn over the canary's sizes: a claim that passes on the
        # canary's size passes on the mutants' as well (3.0.18).
        grown = {rel: len(neutral) - len(originals[rel]) for rel, neutral in canary_files.items()}
        if canary_files:
            _fresh(work)
            for rel, neutral in canary_files.items():
                padded = neutral + ("" if neutral.endswith("\n") else "\n") + _padding(
                    secrets.randbelow(64))
                for tree in trees:
                    _write_like(tree / rel, padded, pristine / rel)
            witnessed: Dict[str, set] = {}
            try:
                probe = _run()
                if probe.timed_out or probe.exit_code < 0:
                    # Once more, but only for a run a limit stopped: a busy
                    # machine can cut one short. A claim that failed decides at
                    # once -- until 3.0.7 it was run again too, and a claim that
                    # failed only the first time it saw the copy passed (F).
                    probe = _run()
            finally:
                for rel in canary_files:
                    for tree in trees:
                        _write_like(tree / rel, originals[rel], pristine / rel)
                for tree in trees:
                    for rel, rows in read_witness(tree, witness_sites).items():
                        witnessed.setdefault(rel, set()).update(rows)
            detail["canary"] = {"files": sorted(canary_files), "exit_code": probe.exit_code,
                                "witnessed": {rel: sorted(rows) for rel, rows in sorted(witnessed.items())}}
            if probe.exit_code != PYTEST_OK:
                sensitive = probe.exit_code == PYTEST_TESTS_FAILED
                detail["source_sensitive_claims"] = sensitive
                return finish(
                    SuiteStrength(0, 0, 0.0, is_measured=False),
                    ("the claims fail on a copy of the patch whose only changes are a comment after "
                     "each line it wrote and a no-op assignment beside it: they read the text of the "
                     "code or its structure, not what it does, so breaking the code proves nothing "
                     "about them"
                     if sensitive else
                     f"the claims could not be run on the neutral copy of the patch (exit code "
                     f"{probe.exit_code}), so nothing was measured"),
                )
        else:
            detail["canary"] = {"files": [], "exit_code": None}

        def _ambiguous(outcome) -> bool:
            """Killed at a limit that the load around this run may have reached for it."""
            return reference_fast and (
                outcome.timed_out or (outcome.exit_code < 0 and not cpu_room)
            )

        # Every mutant gets its entry up front, in plan order: the artefact
        # (and the census) must not depend on which worker finished first.
        jobs: List[Tuple[Dict[str, object], Path, str, str]] = []
        for at, (rel, (start, end, replacement)) in enumerate([*plan, *beside]):
            original = originals[rel]
            mutant_source = "\n".join(_apply(original.split("\n"), start, end, replacement))
            key = (rel, (start, end, replacement))
            entry: Dict[str, object] = {
                "file": rel,
                "line": put_at.get(key, start[0]),
                "replaces": removals.get(key) or whole.get(key) or replacement or "<deleted>",
                "kind": ("removal" if key in removals else "statement" if key in coarse
                         else "branch" if key in branchy else "operator"),
            }
            if at >= planned:
                entry["beside"] = True
            if checks.get(key) is not None:
                entry["check"] = checks[key]
            if key in undoing:
                entry["undoes_change"] = True
            if key in reaching:
                entry["only_reached"] = True
            if key in rebound:
                entry["check_asked_another"] = True
            if key in leaving:
                entry["leaves_before_check"] = True
            if key in passed_by:
                entry["passes_by"] = True
            if key in locks:
                entry["drops_assert"] = True
            if key in told and at >= planned:  # the same mutant in the plan is asked, not told
                entry["only_said"] = True
            if key in dropped:
                entry["discards_error"] = True
            if key in valued:
                entry.update(new_value=True, column=start[1])
            detail["mutants"].append(entry)  # type: ignore[union-attr]
            if mutant_source == original:
                entry["result"] = "no-op"
                continue
            jobs.append((entry, Path(rel), mutant_source, original))

        def _attempt(directory: Path, job, only: Optional[str] = None) -> Any:
            """One run of one mutant in ``directory``: the outcome, or the exception."""
            _entry, rel, mutant_source, original = job
            # The oracle twin breaks with the tree it pairs with (one at a time).
            targets_ = [directory / rel] + ([twin / rel] if twin is not None else [])
            try:
                if twin is None:
                    shutil.rmtree(directory)
                    shutil.copytree(pristine, directory)
                else:
                    _fresh(directory)
                padded = mutant_source + ("" if mutant_source.endswith("\n") else "\n") + _padding(
                    grown.get(rel.as_posix(), 0) + secrets.randbelow(64))
                for target in targets_:
                    _write_like(target, padded, pristine / rel)
                outcome = _run(directory, only)
                number = _entry.get("check")
                if number is not None:
                    _entry["put_back"] = _how_it_ran([directory, twin or directory], rel.as_posix(), number)
                return outcome
            except Exception as exc:  # noqa: BLE001 - a broken harness is not suite evidence
                return exc
            finally:
                for target in targets_:
                    if target.exists():
                        _write_like(target, original, pristine / rel)

        def _seen_twice(job, outcome) -> Any:
            """The outcome that counts for a run that failed: the same mutant, run again (4.2.0).

            A claim that fails one run in ten, or a process the kernel stopped
            because the machine had no memory left, reads exactly like a kill.
            The failing test alone is asked first; only if it does not fail
            again do all the claims run, and that answer is the result.
            """
            name = _failed_claim(outcome.stdout, claimed)
            if name is not None:
                again = _attempt(work, job, name)
                if not isinstance(again, BaseException) and again.exit_code == PYTEST_TESTS_FAILED:
                    return again
            return _attempt(work, job)

        claimed = [*(targets or ()), *(oracle_targets or ())] or [
            test_path + (f"::{test_id}" if test_id else "")]

        # (outcome, contended): contended runs had a neighbour.
        outcomes: List[Tuple[Any, bool]] = []
        workers = 1 if twin is not None else max(1, min(parallel, len(jobs)))
        if workers == 1:
            outcomes = [(_attempt(work, job), False) for job in jobs]
        else:
            # Opt-in (--mutation-workers): each worker breaks its own copy, and
            # every run beside another one is "contended". A run its neighbours
            # may have slowed past the wall clock is repeated alone below
            # before it can count. A run a neighbour made *fail* -- the same
            # /tmp path, the same port -- is not told apart from a kill, which
            # is why this is the operator's choice and off by default (AG-043).
            copies = [work] + [Path(tmp) / f"repo{i}" for i in range(1, workers)]
            for copy in copies[1:]:
                shutil.copytree(work, copy)

            def _lane(index: int) -> List[Tuple[int, Tuple[Any, bool]]]:
                return [(i, (_attempt(copies[index], jobs[i]), True))
                        for i in range(index, len(jobs), workers)]

            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="adversary-mutant") as pool:
                lanes = [pool.submit(_lane, i) for i in range(workers)]
                by_index = dict(pair for lane in lanes for pair in lane.result())
            outcomes = [by_index[i] for i in range(len(jobs))]

        def _second_tries() -> Iterable[Tuple[Any, Tuple[Any, bool]]]:
            # The loop below asks for these after the last planned mutant, when
            # every result is in. Deleting ``HIGH = 10`` breaks ``from limits
            # import HIGH`` and ``*`` for ``/`` breaks a path join on import: no
            # test ran, and no test could be written that answered the line.
            # Deletion first: where the name has another value to fall back on
            # (a base class, ``import *``) it runs, and the claims answer it.
            # Only a name no changed file had: a value old code reads changes
            # what that code does, and a claim that breaks on ``None`` may not
            # look at the part that changed (``HOSTS = ["a"] + ["0.0.0.0/0"]``).
            # ``from conf import ALLOWED as HOSTS`` hands the new one to old code.
            renamed = [alias.name for rel in canary_files for node in ast.walk(ast.parse(originals[rel]))
                       if isinstance(node, ast.ImportFrom) for alias in node.names if alias.asname]
            before = "\n".join([*befores.values(), *renamed])
            answered = {(m["file"], m["line"]) for m in detail["mutants"]  # type: ignore[union-attr]
                        if not (_group(m) or m.get("only_said") or m.get("beside")) and m.get("result") != "stillborn"}
            for rel, row in _unborn_rows(detail["mutants"]):  # type: ignore[arg-type]
                for site in _new_name_sites(originals[rel], before, row) if (rel, row) not in answered else ():
                    if (rel, site) in plan:
                        continue
                    entry: Dict[str, object] = {"file": rel, "line": row, "replaces": site[2],
                                                "kind": "statement", "second_try": True}
                    detail["mutants"].append(entry)  # type: ignore[union-attr]
                    mutant = "\n".join(_apply(originals[rel].split("\n"), *site))
                    job = (entry, Path(rel), mutant, originals[rel])
                    yield job, (_attempt(work, job), False)
                    if entry["result"] != "stillborn":
                        break
            # A deleted assignment a claim noticed: for its value, or only for its name?
            for rel, row in sorted({(m["file"], m["line"]) for m in detail["mutants"]  # type: ignore[union-attr]
                                    if m.get("kind") == "statement" and m["replaces"] == "pass"
                                    and m.get("result") == "killed"}):
                for site in _value_gone_sites(originals[rel], row):
                    entry = {"file": rel, "line": row, "replaces": site[2], "kind": "statement",
                             "second_try": True, "value_gone": True}
                    detail["mutants"].append(entry)  # type: ignore[union-attr]
                    mutant = "\n".join(_apply(originals[rel].split("\n"), *site))
                    job = (entry, Path(rel), mutant, originals[rel])
                    yield job, (_attempt(work, job), False)
            # A line is silent only when nothing done to it is noticed (its old
            # code put back says nothing of it: :func:`_silent_rows`), so what
            # the sample left out of it runs too. These never enter the ratio.
            for rel, row in sorted(_silent_rows(detail["mutants"])):  # type: ignore[arg-type]
                for site in by_line.get((rel, row), []):
                    if (rel, site) in plan:
                        continue
                    entry = {"file": rel, "line": row, "replaces": site[2], "kind": "operator", "second_try": True}
                    detail["mutants"].append(entry)  # type: ignore[union-attr]
                    mutant = "\n".join(_apply(originals[rel].split("\n"), *site))
                    job = (entry, Path(rel), mutant, originals[rel])
                    yield job, (_attempt(work, job), False)
                    if entry["result"] == "killed":
                        break

        counted = killed = 0
        survivors: List[str] = []
        for job, (outcome, contended) in chain(zip(jobs, outcomes), _second_tries()):
            entry = job[0]
            if not isinstance(outcome, BaseException) and contended and _ambiguous(outcome):
                # Slowed or hung? Only a run with nothing beside it says, and
                # its answer is the result. Every lane has finished by now.
                entry["rerun_alone"] = outcome.exit_code
                outcome = _attempt(work, job)
            if isinstance(outcome, BaseException):
                entry["result"] = "harness-error"
                entry["error"] = f"{type(outcome).__name__}: {outcome}"
                continue
            stopped = outcome.exit_code < 0 and not outcome.timed_out and outcome.exit_code != -signal.SIGXCPU
            if stopped or outcome.exit_code == PYTEST_TESTS_FAILED:
                first, outcome = outcome.exit_code, _seen_twice(job, outcome)
                if isinstance(outcome, BaseException):
                    entry["result"] = "harness-error"
                    entry["error"] = f"{type(outcome).__name__}: {outcome}"
                    continue
                if outcome.exit_code != first:
                    entry["first_exit_code"] = first
            code = outcome.exit_code
            where = f"{entry['file']}:{entry['line']}"
            tally = (counted, killed, len(survivors), detail["stillborn"])
            if entry.get("only_reached") and code in (PYTEST_TESTS_FAILED, 2):
                # A claim came there; 2 when it did on import. A run a limit or
                # the machine stopped says nothing of the kind, and goes on below.
                entry["result"] = "killed"
            elif code != PYTEST_OK and entry.get("put_back", "ran") != "ran":
                # The claims failed, and not because of what the code put back
                # does: it stopped on a name the patch took away (4.1.1).
                entry["result"] = "unjudged"
                entry["exit_code"] = code
            elif code == PYTEST_OK:
                counted += 1
                entry["result"] = "survived"
                survivors.append(where)
            elif code == PYTEST_TESTS_FAILED:
                counted += 1
                killed += 1
                entry["result"] = "killed"
            elif reference_fast and (outcome.timed_out or (code < 0 and cpu_room and code != -signal.SIGKILL)):
                # Not SIGKILL: --cpu-seconds stops a run with SIGXCPU, so that
                # one came from outside, from a machine out of memory (4.2.0).
                # The unmutated claims finish well inside the limit; this
                # mutant made them never finish. That is a detection.
                counted += 1
                killed += 1
                entry["result"] = "killed"
                entry["by"] = "timeout"
                entry["exit_code"] = code
            else:
                detail["stillborn"] = int(detail["stillborn"]) + 1  # type: ignore[arg-type]
                entry["result"] = "stillborn"
                entry["exit_code"] = code
            if entry.get("value_gone") and entry["result"] != "survived":
                # The deletion was counted; a census is not longer for asking twice.
                counted, killed, _, detail["stillborn"] = tally
            if entry.get("beside"):
                counted, killed, _, detail["stillborn"] = tally  # it holds the patch or it does not: no count
            if entry.get("only_said"):
                # Judged like any other, and counted nowhere: it is only told.
                counted, killed, kept, detail["stillborn"] = tally
                del survivors[kept:]
                if entry["result"] == "survived":
                    detail.setdefault("unnoticed_lines", []).append(f"{where} was {entry['replaces']}")  # type: ignore[union-attr]

        # Where an arm no claim takes survived, a value in it is that arm's: said once.
        held = {(m["file"], m["line"]) for m in detail["mutants"]  # type: ignore[union-attr]
                if m.get("result") == "survived" and not m.get("only_said") and not m.get("new_value")
                and (m.get("kind") in ("branch", "statement", "removal") or m.get("undoes_change"))}
        for m in [m for m in detail["mutants"] if m.get("new_value") and (m["file"], m["line"]) in held]:  # type: ignore[union-attr]
            if m["result"] == "survived":
                survivors.remove(f"{m['file']}:{m['line']}")
            elif m["result"] == "stillborn" and not m.get("beside"):
                detail["stillborn"] = int(detail["stillborn"]) - 1  # type: ignore[arg-type]
            m["line_held"] = m["only_said"] = True  # it ran, and the record says so
        detail["survivors"] = survivors

        # The unmutated claims once more, after every mutant. Outside a sandbox
        # a run can leave state where the tree reset does not reach (/tmp, the
        # home directory); claims that now fail were not judging the code.
        _fresh(work)
        after = _run()
        detail["reference_after"] = {"exit_code": after.exit_code}
        if after.exit_code != PYTEST_OK and not (after.timed_out or after.exit_code < 0):
            return finish(
                SuiteStrength(0, 0, 0.0, is_measured=False),
                f"the claims passed on the unmutated patch before the mutants and fail on it "
                f"after them (exit {after.exit_code}): they depend on what earlier runs left "
                "behind, not on the code, so their kills prove nothing",
            )

    entries = [m for m in detail["mutants"] if not m.get("only_said")]  # type: ignore[union-attr]
    odd = [m for m in entries if m.get("result") not in ("killed", "survived")]  # type: ignore[union-attr]
    # Said even when something else holds the patch first.
    unborn = [f"{rel}:{row}" for rel, row in _unborn_rows(entries)]  # type: ignore[arg-type]
    detail["stillborn_lines"] = unborn
    why_not = ""
    if census_min <= 0:
        why_not = "off (--census-min-mutants 0)"
    elif total_sites > planned:
        why_not = f"budget cut the sample: {total_sites} sites, {planned} executed"
    elif uncovered_lines:
        why_not = "changed lines with no mutation site: " + ", ".join(uncovered_lines[:8])
    elif odd:
        why_not = f"{len(odd)} mutant(s) neither killed nor survived (stillborn, no-op or harness error)"
    elif counted < census_min:
        why_not = f"{counted} mutant(s), below the minimum of {census_min} for a census"
    elif killed < counted:
        # Exact both ways: with every site enumerated, a survivor is not
        # sampling noise but a named line the tests cannot see.
        why_not = f"{counted - killed} mutant(s) survived: in a census a survivor is a known blind spot"
    exact = not why_not
    if not exact:
        # A sample: operator mutants only -- statement deletions are easy
        # kills and would pad it.
        sample = [m for m in entries if m.get("kind") == "operator" and not m.get("second_try")]
        counted = sum(1 for m in sample if m.get("result") in ("killed", "survived"))
        killed = sum(1 for m in sample if m.get("result") == "killed")
    detail["census"] = {"exact": exact, "sites": total_sites, "minimum": census_min,
                        **({} if exact else {"why_not": why_not})}
    result = calculate_mutation_score(counted, killed, 0.0 if exact else confidence)
    # A branch or statement-level mutant that survived is not sampling noise:
    # it took a branch away from a line the patch wrote, or broke a line no
    # operator reaches, and no claim noticed -- while line coverage counted the
    # line as run. No number of other kills speaks for it (3.0.3: 5/5 -> MERGE
    # with ``value(0)`` changed; ``return a`` -> ``return b`` merged beside a
    # tested line). The ratio stays what the operator mutants measured -- these
    # never enter it, so they cannot pad it -- and it is not strong.
    unjudged = [m for m in entries if m.get("kind") == "removal"  # type: ignore[union-attr]
                and m.get("result") not in ("killed", "survived", "no-op")]
    # An operator mutant that undoes the patch's own change is not noise either:
    # ``x > 0`` made ``x >= 0``, with zero never tried, merged at 12 of 13 on the
    # kills of the tested code beside it (4.2.0).
    # Nor is a line whose every mutant survived: ``if user == "zz9":`` over a
    # ``return True`` no claim ran merged at 11 of 12, one survivor among the
    # kills of the tested code beside it (4.2.1).
    silent_rows = _silent_rows(entries)
    hidden = [m for m in entries if m.get("result") == "survived"
              and (m.get("kind") in ("branch", "statement", "removal") or m.get("undoes_change")
                   or (m["file"], m["line"]) in silent_rows)]
    if hidden:
        detail["blind_spots"] = [f"{m['file']}:{m['line']} -> {m['replaces']}" for m in hidden]
        total = len(hidden)
        # Where the claims do tell the line from the old one, the limit they leave
        # untried is the lesser news: said when there is nothing else to say.
        fixed = {(m["file"], m["line"]) for m in entries if m.get("undoes_change") and m.get("result") == "killed"}
        limits = [m for m in hidden if (m["file"], m["line"]) in fixed
                  and m.get("kind") == "operator" and not m.get("undoes_change")]
        hidden = [m for m in hidden if m not in limits] or limits
        shown = _first_few([f"{m['file']}:{m['line']} -> {m['replaces']}" for m in hidden])
        kinds = {m.get("kind") for m in hidden}
        # The old code back, and every claim passes: that is all the gate knows.
        # A patch that only rewrites a line looks the same from here as one that
        # changes an answer nobody asked for, and the two need different people.
        same = [f"{m['file']}:{m['line']}" for m in hidden if m.get("undoes_change") or m.get("kind") == "removal"]
        if same:
            detail["no_difference_seen"] = same
        unseen = (" The gate saw no difference between the old code and the new, which is not that there is none. "
                  "If the patch only rewrites it, a person confirms that; if it changes an answer, a test shows which")
        if kinds == {"removal"}:
            # Nothing the patch wrote is short; what it took out is unjudged.
            return finish(
                replace(result, blind_spots=total),
                f"code the patch removed is missed by no claim: putting it back changed "
                f"nothing ({shown}). No claim shows the removal mattered, so no other "
                "mutant speaks for it." + unseen,
            )
        silent = [f"{m['file']}:{m['line']}" for m in hidden if m.get("discards_error")]
        if silent:
            return finish(
                replace(result, blind_spots=total),
                f"this patch discards an error that used to stop the program, and no claim says it "
                f"should: raising it again changed nothing ({_first_few(silent)}). Was it on purpose?",
            )
        if all(m.get("undoes_change") for m in hidden):
            return finish(
                replace(result, blind_spots=total),
                f"a change the patch made is missed by no claim: undoing it changed nothing "
                f"({shown}). No claim shows the old code from the new there, so no other mutant "
                "speaks for it." + unseen,
            )
        asked_other = [f"{m['file']}:{m['line']}" for m in hidden if m.get("check_asked_another")]
        if asked_other:
            return finish(
                replace(result, blind_spots=total),
                f"the patch changes something that an older check or call goes by, and no claim says it should "
                f"({_first_few(asked_other)}): with it undone every claim still passes. If the older line is a check, "
                "it may now be asked about something else, or not at all; if it is not (a log call, say), a person confirms it",
            )
        early = [f"{m['file']}:{m['line']}" for m in hidden if m.get("leaves_before_check")]
        if early:
            return finish(
                replace(result, blind_spots=total),
                f"the patch leaves before an older check, or goes around it, and no claim says it should "
                f"({_first_few(early)}): going on to the check instead changed nothing. The check is still in the "
                "file and does not always run there",
            )
        # ``if user != "zz9":`` leaves somebody out and has a new value, on one line:
        # the value is the lesser of the two, and does not hide what the line does.
        rows = {(m["file"], m["line"]) for m in hidden if not m.get("new_value")}
        told_first = [m for m in hidden if not m.get("new_value") or (m["file"], m["line"]) not in rows]
        places = list(dict.fromkeys(f"{m['file']}:{m['line']}" for m in told_first))
        if all(m.get("passes_by") for m in told_first):
            return finish(
                replace(result, blind_spots=total),
                f"no claim tells who an if the patch wrote leaves out ({_first_few(places)}): "
                "with everybody sent into it nothing changed. If somebody is meant to pass it by, a test has to say who; "
                "if the result is the same either way, a person confirms it",
            )
        if all(m.get("new_value") for m in hidden):
            return finish(
                replace(result, blind_spots=total),
                f"no claim uses a value the patch decides by ({_first_few(places)}), or gives back: "
                "with another in its place nothing changed. A test has to say what happens for it; "
                "where it is a limit, for the first value on each side of it",
            )
        if all(m.get("drops_assert") for m in told_first):
            return finish(
                replace(result, blind_spots=total),
                f"no claim makes an assert the patch wrote fail ({', '.join(places[:5])}"
                + (f" (+{len(places) - 5} more)" if len(places) > 5 else "")
                + "): with it unchecked every claim still passes, so what it stops was not seen. "
                "If it protects something, write it as an if with a raise and test that: python -O leaves an "
                "assert out. If it only states what is always true, a person confirms it",
            )
        if hidden == limits:
            return finish(
                replace(result, blind_spots=total),
                f"the claims tell a line the patch wrote from the old one, and not from a broken one ({shown}). "
                "A test has to tell those two apart (at a limit, with the first value on each side); "
                "if no value does there is no such test, and a person confirms it",
            )
        return finish(
            replace(result, blind_spots=total),
            ("a branch on a line the patch wrote is taken by no claim" if "branch" in kinds else
             "a line the patch wrote is checked by no claim")
            + f": breaking it changed nothing ({shown}). "
            + ("No claim was seen to come to it, so" if all(m.get("only_reached") for m in hidden) else
               "Line coverage counts that line as run, so" if kinds != {"operator"} else "Whether it runs or not,")
            + " no other mutant speaks for it",
        )
    if unjudged:
        detail["blind_spots"] = [f"{m['file']}:{m['line']} -> {m['replaces']} (not judged)" for m in unjudged]
        shown = _first_few(detail["blind_spots"])  # type: ignore[arg-type]
        return finish(
            replace(result, blind_spots=len(unjudged)),
            f"code the patch removed was never judged ({shown}): put back, it does not run "
            "as it did, because the patch also took away or changed something it uses, so a "
            "claim that fails says nothing about the removal",
        )
    # A line whose every mutant was stillborn was never judged: a mutant that
    # breaks the import (``HOSTS = ["a"] + ["0.0.0.0/0"]``, ``+`` -> ``-``)
    # stops collection, exit 2, and left the ratio with only a note -- the
    # other lines' kills merged a change no claim had looked at (3.0.12). A
    # new name got a second mutant by now, its value ``None`` (4.0.0).
    if unborn:
        detail["blind_spots"] = [f"{row} -> every mutant stillborn" for row in unborn]
        shown = ", ".join(unborn[:5]) + (f" (+{len(unborn) - 5} more)" if len(unborn) > 5 else "")
        if all(group.startswith("new_value") for _, _, group in _unborn_groups(entries)):  # type: ignore[arg-type]
            detail["blind_spots"] = [f"{row} -> a value never judged" for row in unborn]
            return finish(
                replace(result, blind_spots=len(unborn)),
                f"a value the patch decides by, or gives back, was never judged ({shown}): with another in its place the tests "
                "could not run at all, so no claim was tried against it",
            )
        return finish(
            replace(result, blind_spots=len(unborn)),
            f"a line the patch wrote was never judged: every mutant of it was stillborn -- "
            f"it stopped the tests from running at all ({shown}) -- so no claim was tried "
            "against it",
        )
    if optimized:
        # Seen or not, no kill answers for the interpreter the code will run on.
        detail["blind_spots"] = [f"{row} -> gone under python -O" for row in optimized]
        shown = ", ".join(optimized[:5]) + (f" (+{len(optimized) - 5} more)" if len(optimized) > 5 else "")
        return finish(
            replace(result, blind_spots=len(optimized)),
            f"what the claims saw depends on how Python is started: python -O leaves out an assert, and "
            f"what __debug__ guards, and the patch wrote that at {shown}, or moved it there. If it protects something, write "
            "it as an if with a raise; if it only states what is always true, a person confirms it",
        )
    if result.is_measured:
        notes = []
        if foreign:
            # The score just produced covers the Python files it mutated and
            # nothing else. Leaving ``reason`` blank let a 1.0 read as the
            # strength of the whole patch while part of the change was never
            # executed; say what the number is actually a number for.
            notes.append(
                f"score covers the {len(changed)} Python file(s) mutated only; "
                f"{len(foreign)} non-Python source file(s) in this patch were "
                "never judged"
            )
        if removal_only:
            notes.append(
                "the patch only removed lines from " + ", ".join(sorted(removal_only))
                + ": nothing there was mutated, so the score does not speak for those removals"
            )
        stillborn = [m for m in entries if m.get("result") == "stillborn"]  # type: ignore[union-attr]
        if stillborn:
            # Left out of the sample, as they must be -- but until 3.0.9 only the
            # artefact's count said so, and the lines they broke went unjudged.
            shown = ", ".join(f"{m['file']}:{m['line']}" for m in stillborn[:5])
            more = f" (+{len(stillborn) - 5} more)" if len(stillborn) > 5 else ""
            notes.append(
                f"{len(stillborn)} mutant(s) were stillborn -- the tests could not run "
                f"against them -- and are not in the score: {shown}{more}"
            )
        return finish(result, "; ".join(notes))
    codes = [m.get("exit_code") for m in entries if m.get("result") == "stillborn"]  # type: ignore[union-attr]
    if not codes:
        # Nothing was stillborn: no mutant could be counted. Until 3.0.9 this
        # fell through to "every mutant was stillborn (exit codes [])".
        if rebuilt:
            # The changed lines had operators, but breaking them only turned
            # the patch back into the baseline (``+`` back to ``-``), which the
            # claim already tells apart. "No operator site" sent the reader
            # looking for a missing operator (3.0.11).
            detail["baseline_mutants_skipped"] = sorted(set(rebuilt))
            return finish(
                result,
                "no mutant could be counted: the only operator mutants on the changed lines "
                "(" + ", ".join(sorted(set(rebuilt))[:5]) + ") turn the patch back into the "
                "baseline, which proves only what the claim already did; statement-level "
                "mutants never count toward a sampled score",
            )
        return finish(
            result,
            "no mutant could be counted: the changed lines hold no operator site, and "
            "statement-level mutants (killed or not) never count toward a sampled score",
        )
    if all(isinstance(c, int) and c < 0 for c in codes):
        # Killed by a limit, not a statement about the mutants (AG-039: the
        # old message blamed the test target for what --cpu-seconds did).
        return finish(
            result,
            f"every mutant run was killed by a limit (exit codes {sorted(set(codes))}): "
            "--timeout, --cpu-seconds or --memory stopped the tests before they "
            "could pass or fail, so nothing was measured",
        )
    return finish(
        result,
        "every mutant was stillborn (exit codes "
        f"{sorted(set(c for c in codes if c is not None))}): the tests could not be "
        "collected or run against the mutated code",
    )
