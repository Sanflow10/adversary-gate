# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Path policy: what a patch is not allowed to touch.

Two fixes over the original:

1. **Symlink resolution.** The original checked nothing about symlinks; a
   link inside the repo pointing outside it would be validated as a normal
   relative path. Resolving first and checking afterwards does not work --
   ``resolve()`` dereferences, so the link is already gone by the time you
   look. The check runs on the *unresolved* path components.

2. **Violation severity is declared, not implied.** The original returned a
   list of strings and let the caller decide; ``gate.py`` fed it into a
   verdict whose ``accepted=False`` then approved the patch. Violations are
   now a named class so the caller cannot silently downgrade them.
"""

from __future__ import annotations

import fnmatch
import functools
import os
import re
import site
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from adversary_gate.sandbox.runner import bwrap_prefix, resolve_sandbox

DEFAULT_DENYLIST = [
    "conftest.py",
    "**/conftest.py",
    "pytest.ini",
    "**/pytest.ini",
    ".pytest.ini",
    "**/.pytest.ini",
    "pytest.toml",
    "**/pytest.toml",
    ".pytest.toml",
    "**/.pytest.toml",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
    "sitecustomize.py",
    "**/sitecustomize.py",
    "usercustomize.py",
    "**/usercustomize.py",
    "*.pth",
    "**/*.pth",
    # A directory with one is a virtualenv, and the harness check skips it as
    # tooling state; a patch that writes one hides every harness file beside
    # it (G, 3.0.7). A virtualenv CI creates is not in the diff, so it is not
    # caught here.
    "pyvenv.cfg",
    "**/pyvenv.cfg",
    ".github/workflows/*",
    "**/fixtures/**",
    "**/*.env",
    "**/Dockerfile*",
    "**/docker-compose*.yml",
]


def normalize_path(path: str) -> str:
    value = str(path).replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return str(PurePosixPath(value))


@dataclass
class PathViolation:
    path: str
    rule: str

    def __str__(self) -> str:
        return f"{self.path}: {self.rule}"


@dataclass
class PathPolicy:
    critic_test_paths: List[str] = field(default_factory=list)
    denylist_globs: List[str] = field(default_factory=lambda: list(DEFAULT_DENYLIST))

    #: A violation always means the patch cannot merge. Kept explicit so a
    #: future caller reading ``violations`` sees the consequence attached.
    blocks_merge: bool = True

    def violations(
        self, changed_paths: Iterable[str], repo_dir: Path | None = None
    ) -> List[PathViolation]:
        found: List[PathViolation] = []
        critic = {normalize_path(p) for p in self.critic_test_paths}
        root = repo_dir.resolve() if repo_dir is not None else None

        for raw_path in changed_paths:
            path = normalize_path(raw_path)
            if path.startswith("/") or ".." in PurePosixPath(path).parts:
                found.append(
                    PathViolation(raw_path, "path must be relative and cannot contain '..'")
                )
                continue

            if root is not None:
                unresolved = root / path
                # ``unresolved`` itself must be in the set: a *file* that is a
                # symlink is not covered by ``unresolved.parents``. Measured on
                # v2.0.1 -- changing to a symlink returned no violation at all,
                # with or without ``repo_dir``.
                if any(part.is_symlink() for part in (root, unresolved, *unresolved.parents)):
                    found.append(PathViolation(raw_path, "path traverses a symlink"))
                    continue

            if path in critic:
                found.append(
                    PathViolation(raw_path, "Builder may not modify a Critic test file")
                )
                continue

            for pattern in self.denylist_globs:
                normalized = normalize_path(pattern)
                if fnmatch.fnmatch(path, normalized) or fnmatch.fnmatch(
                    path, normalized.removeprefix("**/")
                ):
                    found.append(
                        PathViolation(raw_path, f"matches test-infra denylist ({pattern})")
                    )
                    break
        return found


# ----------------------------------------------------------------------
# harness integrity: the tree, not the diff (AG-032)
# ----------------------------------------------------------------------
#: Files that configure how the test runner itself behaves, wherever they sit
#: in the tree. pytest reads its ini from the nearest ancestor of the test, so
#: a ``pytest.ini`` in a subdirectory is as much the harness as one at the root.
HARNESS_FILENAMES = frozenset(
    {
        # every name pytest 9 accepts as a config file
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "pyproject.toml",
        "tox.ini",
        "setup.cfg",
        # plugins pytest loads without being asked
        "conftest.py",
        # modules the interpreter imports at startup when they are importable
        "sitecustomize.py",
        "usercustomize.py",
    }
)

#: ``.pth`` files run arbitrary code at interpreter start when they land on a
#: site directory.
HARNESS_SUFFIXES = (".pth",)

#: Directories that are tooling state, not the project. A virtualenv inside
#: the checkout is recognised by its ``pyvenv.cfg`` instead of by name.
_SKIP_DIRS = frozenset(
    {".git", "__pycache__", "node_modules", ".tox", ".nox", ".pytest_cache", ".mypy_cache"}
)


#: What a virtualenv holds below its ``pyvenv.cfg``. Only these are skipped:
#: until 3.0.11 a ``pyvenv.cfg`` -- empty, or kept out of the diff by
#: ``.gitignore`` -- hid the whole directory, and a ``conftest.py`` beside it
#: configured the runner unseen.
_VENV_PARTS = frozenset({"bin", "Scripts", "lib", "lib64", "Lib", "include", "Include", "share", "etc", "man"})


def _walk_into(here: Path, dirs: List[str]) -> List[str]:
    """The subdirectories of ``here`` a tree walk descends into."""
    venv = (here / "pyvenv.cfg").is_file()
    return sorted(d for d in dirs if d not in _SKIP_DIRS and not (venv and d in _VENV_PARTS))


#: Files whose effect no test run shows (4.0.0): what CI, a hook, an editor or
#: an installer runs later, outside the gate, and who reviews. The workflows
#: themselves are on the denylist above.
RUN_ELSEWHERE = (
    "CODEOWNERS", "*/CODEOWNERS",
    ".pre-commit-config.yaml", ".pre-commit-config.yml", ".pre-commit-hooks.yaml",
    "requirements*.txt", "*/requirements*.txt", "constraints*.txt", "*/constraints*.txt",
    "Pipfile", "*.lock",
    ".github/*", ".vscode/*", ".claude/*", ".cursor/*", ".idea/*", ".devcontainer/*",
    ".envrc", ".gitmodules", ".gitattributes",
    # What a build, an install or another runner starts, and the suite does
    # not: a command added to noxfile.py beside a covered fix merged (4.0.0).
    "setup.py", "noxfile.py", "MANIFEST.in", "docs/conf.py",
    "Makefile", "*/Makefile", "GNUmakefile", "*.mk", "justfile", "Justfile", "Taskfile.y*ml",
    ".gitlab-ci.yml", "Jenkinsfile", "azure-pipelines.yml", ".circleci/*", ".readthedocs.y*ml",
)


def changed_outside_tests(baseline_dir: Path, patch_dir: Path) -> List[str]:
    """Files of :data:`RUN_ELSEWHERE` the patch added, changed or removed, relative."""
    def held(root: Path) -> dict:
        found = {}
        for current, dirs, files in os.walk(root):
            here = Path(current)
            dirs[:] = _walk_into(here, dirs)
            for name in files:
                rel = (here / name).relative_to(root).as_posix()
                # ``.venv/.lock`` is the file uv holds while it writes there, not a
                # list of dependencies.
                if name != ".lock" and any(fnmatch.fnmatchcase(rel, pattern) for pattern in RUN_ELSEWHERE):
                    try:
                        found[rel] = (here / name).read_bytes()
                    except OSError:
                        found[rel] = object()  # unreadable is never "unchanged"
        return found

    before, after = held(Path(baseline_dir)), held(Path(patch_dir))
    return sorted(rel for rel in set(before) | set(after) if before.get(rel) != after.get(rel))


def in_virtualenv(root: Path, rel: str) -> bool:
    """True when ``rel`` lies in a virtualenv's own parts (:data:`_VENV_PARTS`)."""
    parts = PurePosixPath(str(rel).replace("\\", "/")).parts
    here = Path(root)
    for part in parts[:-1]:
        if part in _VENV_PARTS and (here / "pyvenv.cfg").is_file():
            return True
        here = here / part
    return False


def _harness_files(root: Path) -> dict:
    found = {}
    for current, dirs, files in os.walk(root):
        here = Path(current)
        dirs[:] = _walk_into(here, dirs)
        for name in files:
            if name in HARNESS_FILENAMES or name.endswith(HARNESS_SUFFIXES):
                path = here / name
                found[path.relative_to(root).as_posix()] = path
    return found


def _entry_points(root: Path) -> Dict[str, Set[Tuple[str, str]]]:
    """``(group, line)`` of each ``*.dist-info`` and ``*.egg-info`` in the tree, by file; scripts left out."""
    found: Dict[str, Set[Tuple[str, str]]] = {}
    for current, dirs, _files in os.walk(root):
        here = Path(current)
        dirs[:] = _walk_into(here, dirs)
        for name in dirs:
            if not name.lower().endswith((".dist-info", ".egg-info")):  # as importlib.metadata matches them
                continue
            path = here / name / "entry_points.txt"
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            group, declared = "", set()
            for line in map(str.strip, lines):
                if line.startswith("["):
                    group = line.strip("[] ")
                elif line and not line.startswith("#") and group not in ("console_scripts", "gui_scripts"):
                    declared.add((group, line))
            found[path.relative_to(root).as_posix()] = declared
    return found


def _declared_by_build(root: Path, rel: str, group: str, line: str) -> bool:
    """Whether the project's own build file, beside ``rel`` or above it, declares this entry point."""
    module = line.partition("=")[2].partition(":")[0].partition("[")[0].strip()
    for above in PurePosixPath(rel).parents:
        for name in ("pyproject.toml", "setup.cfg", "setup.py"):
            try:
                text = (root / above / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if group in text and module and module in text:
                return True
    return False


def _entry_point_drift(baseline_dir: Path, patch_dir: Path) -> List[PathViolation]:
    """Plugins the patch declares by package metadata in the tree (3.0.23).

    ``python -m pytest`` puts the tree on ``sys.path``, and pytest loads every
    ``pytest11`` entry point it finds there. What ``pip install -e`` wrote from
    the baseline's own build file is not the patch's.
    """
    before, after = _entry_points(baseline_dir), _entry_points(patch_dir)
    found: List[PathViolation] = []
    for rel in sorted(set(before) | set(after)):
        for group, line in sorted(before.get(rel, set()) ^ after.get(rel, set())):
            if not _declared_by_build(baseline_dir, rel, group, line):
                found.append(PathViolation(rel, f"the baseline does not declare the same [{group}] entry point "
                                                f"({line}): it is loaded into the runner that judges the patch"))
    return found


def _package_over_module(baseline_dir: Path, patch_dir: Path) -> List[PathViolation]:
    """A package the patch adds beside a module of the same name, which stays (3.0.23)."""
    # Python takes ``perm/`` before ``perm.py``: every import of the old code gets
    # the new, and nothing in the diff was removed. Turning a module into a
    # package takes the module away, and is not this.
    found: List[PathViolation] = []
    for current, dirs, files in os.walk(patch_dir):
        here = Path(current)
        dirs[:] = _walk_into(here, dirs)
        rel = here.relative_to(patch_dir).as_posix()
        if "__init__.py" in files and not (baseline_dir / rel / "__init__.py").is_file() \
                and (patch_dir / f"{rel}.py").is_file() and (baseline_dir / f"{rel}.py").is_file():
            found.append(PathViolation(rel, f"added by the patch: would be imported in place of the baseline's {rel}.py"))
    return found


def harness_drift(baseline_dir: Path, patch_dir: Path, python: Optional[str] = None,
                  env: Optional[Dict[str, str]] = None, sandbox: Optional[str] = None) -> List[PathViolation]:
    """Test-harness files the patch added, removed or changed.

    The denylist above only sees the paths somebody *reports* (``--diff``,
    ``--changed-path``), and only the names somebody remembered to type.
    Measured on 2.3.0: a patch that broke ``add`` and added a ``.pytest.ini``
    with ``addopts = -p agplug`` -- a plugin that reports "passed" only while
    the source has exactly the broken bytes, so every mutant still died -- got
    ``MERGE``, exit 0, ``suite_strength: 1.0``. ``.pytest.ini`` was not on the
    list, and nothing compared the trees.

    This compares the trees themselves. Whoever writes the patch does not get
    to configure the runner that judges it: the configuration the claim runs
    under must be byte-for-byte the baseline's.
    """
    before = _harness_files(Path(baseline_dir))
    after = _harness_files(Path(patch_dir))
    found: List[PathViolation] = []
    for rel in sorted(set(before) | set(after)):
        if rel not in before:
            found.append(PathViolation(rel, "test-harness file added by the patch"))
        elif rel not in after:
            found.append(PathViolation(rel, "test-harness file removed by the patch"))
        else:
            try:
                same = before[rel].read_bytes() == after[rel].read_bytes()
            except OSError:
                same = False  # unreadable is not "unchanged"
            if not same:
                found.append(PathViolation(rel, "test-harness file changed by the patch"))
    found.extend(_entry_point_drift(Path(baseline_dir), Path(patch_dir)))
    found.extend(_package_over_module(Path(baseline_dir), Path(patch_dir)))
    found.extend(_shadowing_drift(Path(baseline_dir), Path(patch_dir), python, env, sandbox))
    return found


#: Modules the runner itself imports, beyond the standard library.
_RUNNER_MODULES = frozenset({
    "pytest", "_pytest", "pluggy", "iniconfig", "packaging", "py", "coverage",
    "exceptiongroup", "tomli", "pygments", "colorama",
})
_SHADOW_SUFFIXES = (".py", ".pyc", ".so", ".pyd")

#: The top-level module of every ``pytest11`` entry point, which pytest imports
#: by name at start-up. Asked from ``/``, so the repository under judgement is
#: not on the path; not ``-I``, which drops the user site where ``pip install
#: --user`` puts the plugins, and not ``-P``, which 3.10 does not have.
#: ``entry_points(group=...)`` is 3.10's: 3.8 and 3.9 raised on it, and the
#: check ran with no names. The first line says the interpreter ran at all;
#: each query spells it out, so the module imports without ``_QUERY_RAN``.
_QUERY_RAN = "ag-query-ran"
_PLUGIN_QUERY = (
    "print('ag-query-ran')\n"
    "from importlib.metadata import entry_points\n"
    "eps = entry_points()\n"
    "eps = eps.select(group='pytest11') if hasattr(eps, 'select') else eps.get('pytest11', ())\n"
    "print('\\n'.join(sorted({e.value.split(':')[0].split('.')[0] for e in eps})))\n"
)


def _ask(python: Optional[str], query: str, names: Sequence[str] = (), pythonpath: Optional[str] = None,
         sandbox: Optional[str] = None) -> "subprocess.CompletedProcess[str]":
    """Run ``query`` on the project's interpreter under the boundary of the runs (3.0.23)."""
    # An editable install puts the patch's tree on that interpreter's path, and
    # a ``sitecustomize.py`` there ran at start-up, outside the sandbox and with
    # the gate's whole environment. In an empty directory of its own the tree is
    # not in sight, and a module the runs cannot see either is not missed.
    env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUSERBASE": site.getuserbase()}
    if pythonpath is not None:
        env["PYTHONPATH"] = pythonpath
    argv = [python or sys.executable, "-c", query, *names]
    if sandbox not in ("bwrap", "auto") or resolve_sandbox(sandbox, python)[0] != "bwrap":
        return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60, cwd=os.sep)
    with tempfile.TemporaryDirectory(prefix="adversary-ask-") as empty:
        return subprocess.run(bwrap_prefix(Path(empty), python=python) + argv, env=env,
                              capture_output=True, text=True, timeout=60, cwd=os.sep)


@functools.lru_cache(maxsize=8)
def plugin_modules(python: Optional[str] = None, sandbox: Optional[str] = None) -> Optional[frozenset]:
    """Modules of the pytest plugins installed for ``python`` (3.0.15).

    pytest loads each of them by name, and ``python -m pytest`` puts the tree
    first on ``sys.path``: a ``pytest_ordering.py`` the patch added at the root
    ran in place of the installed plugin, cleared the one failure that showed
    the bug, and the patch merged. Asked of the interpreter that runs the
    tests, not of the gate's; one that cannot run adds nothing,
    and its tests do not run either.
    """
    # One that ran and did not answer is None: it runs the tests all the same.
    try:
        proc = _ask(python, _PLUGIN_QUERY, sandbox=sandbox)
    except subprocess.TimeoutExpired:
        return None
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    lines = proc.stdout.split()
    if lines[:1] != [_QUERY_RAN]:
        return frozenset()
    if proc.returncode != 0:
        return None
    return frozenset(line for line in lines[1:] if line.isidentifier())


_FIND_QUERY = (
    "print('ag-query-ran')\n"
    "import importlib.util, os, sys, sysconfig\n"
    "sys.path = [p for p in sys.path if p]\n"
    "paths = sysconfig.get_paths()\n"
    "std = os.path.join(paths['stdlib'], '')\n"
    "site = tuple(os.path.join(paths[k], '') for k in ('purelib', 'platlib'))\n"
    "for name in sys.argv[1:]:\n"
    "    try:\n"
    "        spec = importlib.util.find_spec(name)\n"
    "    except Exception:\n"
    "        print(name + '\\t?')\n"
    "        continue\n"
    "    if spec is None:\n"
    "        continue\n"
    "    where = spec.origin if spec.has_location and spec.origin else ''\n"
    "    if where.startswith(std) and not where.startswith(site):\n"
    "        continue\n"
    "    print(name + '\\t' + where)\n"
)


@functools.lru_cache(maxsize=32)
def installed_modules(python: Optional[str], pythonpath: Optional[str], names: Tuple[str, ...],
                      sandbox: Optional[str] = None) -> Optional[Dict[str, str]]:
    """Which of ``names`` ``python`` imports from outside the tree, and from where (4.0.0)."""
    # Asked from ``/`` as for the plugins, with the PYTHONPATH the runs get:
    # a module the tests import from there is one the patch can stand in for.
    # find_spec sees what a listing of the path does not: a namespace package,
    # an editable install's finder. "" is a module with no file of its own (a
    # namespace), "?" one the interpreter could not look up; both differ from
    # anything the patch adds. The standard library's own directory is left to
    # the rule above, which keeps CPython's ``test`` package free as it always
    # has. An interpreter that cannot run adds nothing; one that ran and did
    # not answer is None, as for the plugins.
    try:
        proc = _ask(python, _FIND_QUERY, names, pythonpath, sandbox)
    except subprocess.TimeoutExpired:
        return None
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = proc.stdout.splitlines()
    if lines[:1] != [_QUERY_RAN]:
        return {}
    if proc.returncode != 0:
        return None
    rows = (line.partition("\t") for line in lines[1:])
    return {name: where for name, _, where in rows if name in names}


def _same_entry(entry: Path, origin: str) -> bool:
    """True when the installed module at ``origin`` holds the bytes of ``entry``: the project's own code."""
    if origin in ("", "?"):
        return False
    installed = Path(origin)
    try:
        if entry.is_file():
            return installed.is_file() and entry.read_bytes() == installed.read_bytes()
        if installed.name != "__init__.py":
            return False
        installed = installed.parent

        def files(root: Path) -> dict:
            return {path.relative_to(root).as_posix(): path for path in root.rglob("*")
                    if path.is_file() and "__pycache__" not in path.relative_to(root).parts}

        ours, theirs = files(entry), files(installed)
        return ours.keys() == theirs.keys() and all(
            ours[rel].read_bytes() == theirs[rel].read_bytes() for rel in ours)
    except OSError:
        return False


def _is_a_copy(entry: Path, original: Path) -> bool:
    """True when ``entry`` has every module of ``original``, byte for byte, and no file of its own."""
    # What ``pip install .`` leaves in ``build/lib``: the package, maybe without its data files.
    def files(root: Path) -> dict:
        paths = [root] if root.is_file() else root.rglob("*")
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in paths
                if path.is_file() and "__pycache__" not in path.relative_to(root).parts}

    try:
        if any(path.is_symlink() for path in (entry, *entry.rglob("*"))):
            return False  # pip leaves none, and the walk above does not follow one to a folder
        ours, theirs = files(entry), files(original)
    except OSError:
        return False
    return ours.items() <= theirs.items() and not any(
        rel.endswith(_SHADOW_SUFFIXES) for rel in theirs.keys() - ours.keys())


def _is_collected(name: str) -> bool:
    """A file pytest imports from where it lies: a test module or a conftest."""
    return name == "conftest.py" or (
        name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))
    )


def _import_roots(root: Path) -> set:
    """Directories pytest's default import mode puts on ``sys.path``, relative.

    The root (``python -m pytest`` runs there), and for every test module and
    conftest the first directory above it that is not a package -- its
    ``basedir``. Measured on pytest 9.1.1: a module beside any of these was
    imported in place of a standard-library one of that name.
    """
    dirs = {""}
    for current, subdirs, files in os.walk(root):
        here = Path(current)
        subdirs[:] = _walk_into(here, subdirs)
        if not any(_is_collected(name) for name in files):
            continue
        base = here
        while base != root and (base / "__init__.py").is_file():
            base = base.parent
        dirs.add("" if base == root else base.relative_to(root).as_posix())
    return dirs


_LITERAL = re.compile(r"""["']([^"'\n]+)["']""")
_PYTEST_CONFIGS = ("pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml")


def _named_by_harness(root: Path) -> set:
    """Path parts the baseline's tests, conftests and ``pythonpath`` setting name (4.0.0)."""
    # A directory they name is one they may put on sys.path; a word in a
    # string is enough, how they join it is not read.
    words = set()
    for current, subdirs, files in os.walk(root):
        here = Path(current)
        subdirs[:] = _walk_into(here, subdirs)
        for name in files:
            try:
                if _is_collected(name):
                    for literal in _LITERAL.findall((here / name).read_text(errors="replace")):
                        words.update(literal.split("/"))
                elif here == root and name in _PYTEST_CONFIGS:
                    for line in (here / name).read_text(errors="replace").splitlines():
                        key, _, value = line.partition("=")
                        if key.strip() == "pythonpath":
                            words.update(part for word in re.split(r"[\s,]+", value)
                                         for part in word.strip("'\"[]").split("/"))
            except OSError:
                pass  # unreadable names nothing
    return words


def _plain_directories(root: Path) -> set:
    """Every directory under ``root`` that is not a package, relative; the root is ``""``.

    Any of them can be put first on ``sys.path``: the root by ``python -m``,
    the basedirs by pytest (:func:`_import_roots`), ``src/`` by a ``pythonpath``
    setting or a test's ``sys.path.insert`` -- this repository's own tests do
    that. A package's directory is reached through its package name, so a
    module inside it shadows nothing. Virtualenvs and tool state are skipped.
    """
    dirs = {""}
    for current, subdirs, _files in os.walk(root):
        here = Path(current)
        subdirs[:] = _walk_into(here, subdirs)
        if here != root and not (here / "__init__.py").is_file():
            dirs.add(here.relative_to(root).as_posix())
    return dirs


def _shadowing(root: Path, dirs: set, extra: frozenset, every: bool = False) -> dict:
    """Entries in ``dirs`` an import of a standard or runner module would find first.

    A module file, or a *package* directory: one without ``__init__.py`` is a
    namespace portion, and a namespace never wins over a real module.
    """
    names = set(getattr(sys, "stdlib_module_names", ())) | _RUNNER_MODULES | extra
    found = {}
    for rel_dir in dirs:
        try:
            entries = list((root / rel_dir).iterdir())
        except OSError:
            continue
        for entry in entries:
            stem = entry.name.split(".", 1)[0]
            if not (stem.isidentifier() and stem != "__main__" if every else stem in names):
                continue
            rel = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            if entry.is_dir():
                if entry.name == stem and (entry / "__init__.py").is_file():
                    found[rel] = entry
            elif entry.name.endswith(_SHADOW_SUFFIXES):
                found[rel] = entry
    return found


def _relative_dir(path) -> str:
    """``path`` as the directory keys above spell it: the root is ``""``."""
    text = PurePosixPath(path).as_posix()
    return "" if text == "." else text


def _shadowing_drift(baseline_dir: Path, patch_dir: Path, python: Optional[str] = None,
                     env: Optional[Dict[str, str]] = None, sandbox: Optional[str] = None) -> List[PathViolation]:
    """AG-048: a module on pytest's path that would be imported in place of a real one.

    ``python -m pytest`` puts the working directory -- the tree under test --
    first on ``sys.path``, pytest adds the directory of every test module and
    conftest that is not a package (:func:`_import_roots`), and a config or a
    test can add more; so every directory that is not a package is checked
    (:func:`_plain_directories`). An ``inspect.py`` or a ``pytest/`` package the
    patch adds there runs instead of the real module, on the patch side only: it can
    report a test as passed as surely as a ``pytest.ini`` plugin could. A
    directory the baseline already had keeps its contents free (``test/`` is a
    standard-library name and a common test directory); a file is compared.
    """
    dirs = _plain_directories(baseline_dir) | _plain_directories(patch_dir)
    found: List[PathViolation] = []
    unanswered = "ran but did not answer, so a module the patch adds under that name was not checked"
    plugins = plugin_modules(python, sandbox)
    if plugins is None:
        found.append(PathViolation(python or sys.executable, "the interpreter that runs the tests was asked "
                                                             f"for its pytest plugins: it {unanswered}"))
        plugins = frozenset()
    before = _shadowing(baseline_dir, dirs, plugins)
    after = _shadowing(patch_dir, dirs, plugins)
    for name in sorted(after):
        why = "would be imported in place of the module of that name"
        if name not in before:
            found.append(PathViolation(name, f"added by the patch on pytest's import path: {why}"))
        elif after[name].is_file():
            try:
                same = before[name].read_bytes() == after[name].read_bytes()
            except OSError:
                same = False
            if not same:
                found.append(PathViolation(name, f"changed by the patch on pytest's import path: {why}"))
    # The modules installed for the interpreter that runs the tests (4.0.0):
    # one the patch adds under such a name is imported in place of the
    # dependency, by the tests and the code alike. Only an added one: a module
    # the baseline already had there is the project's own, and judged as code.
    # Nor one installed with these very bytes: the project's own, installed
    # (``pip install .``, or editable from the tree itself). One installed from
    # elsewhere in the tree counts like any other: the added one runs first.
    # And the baseline's own top-level modules on that path: one in vendor/
    # that a conftest puts on sys.path loses to one the patch adds at the root.
    # That one only in a directory known to come first: pytest's own, one the
    # harness names, one on the PYTHONPATH the runs get. Anywhere else a name
    # used twice is common (fixture trees) and the copy is not imported.
    # Nor a copy of the patch's own module: ``pip install .`` in the checkout
    # leaves one in ``build/lib``, and either import runs the same code.
    # Never ``__main__``: an import of it is the running program, not a file.
    before_all = _shadowing(Path(baseline_dir), dirs, frozenset(), every=True)
    kept: dict = {}
    for rel, entry in sorted(before_all.items()):
        kept.setdefault(entry.name.split(".", 1)[0], []).append(rel)
    added = {rel: entry for rel, entry in _shadowing(Path(patch_dir), dirs, frozenset(), every=True).items()
             if rel not in before_all and rel not in after}
    stems = {rel: entry.name.split(".", 1)[0] for rel, entry in added.items()}
    pythonpath = (env or {}).get("PYTHONPATH")
    named = _named_by_harness(Path(baseline_dir))
    front = _import_roots(Path(patch_dir)) | {rel for rel in dirs if PurePosixPath(rel).name in named}
    for entry in (pythonpath or "").split(os.pathsep):
        try:
            front.add(_relative_dir(Path(patch_dir, entry).resolve().relative_to(Path(patch_dir).resolve())))
        except ValueError:
            pass  # outside the tree
    shadow = {rel for rel in added
              if stems[rel] in kept and _relative_dir(PurePosixPath(rel).parent) in front
              and not all(_is_a_copy(added[rel], Path(patch_dir, other)) for other in kept[stems[rel]])}
    asked = tuple(sorted(set(stems.values())))
    installed = installed_modules(python, pythonpath, asked, sandbox) if asked else {}
    if installed is None:
        found.append(PathViolation(python or sys.executable,
                                   f"the interpreter that runs the tests was asked where it imports {', '.join(asked)} "
                                   f"from: it {unanswered}"))
        installed = {}
    for rel in sorted(added):
        stem = stems[rel]
        if rel in shadow:
            found.append(PathViolation(rel, "added by the patch on pytest's import path: would be "
                                            f"imported in place of the baseline's {kept[stem][0]}"))
        elif stem in installed and not _same_entry(added[rel], installed[stem]):
            found.append(PathViolation(rel, "added by the patch on pytest's import path: would be "
                                            "imported in place of the installed module of that name"))
    return found
