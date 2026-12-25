# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""What counts as a test file, decided in one place.

Two verifiers need the answer and used to disagree about who owned it:
``strength`` needs it to keep tests out of the mutation targets, and
``coverage`` needs it to keep tests out of the diff-coverage denominator. A
test file is not code under test in either question, so both read this. The
baseline oracle reads it too: every baseline file that is a test file is put
back before the patch's code is judged.

The built-in rules are only the conventions that are never product code. A
helper with an ordinary name -- ``testing_utils.py`` at the root, or a
``testing`` package -- cannot be told apart from code under test by its path:
``numpy.testing`` is public API. Guessing either way is a hole (a helper read
as source is taken from the patch; source read as a helper is taken from the
baseline and never judged), so those are *declared*, with ``--test-support``.
"""

from __future__ import annotations

import ast
import fnmatch
from pathlib import Path, PurePosixPath
from typing import Iterable, List, Optional, Tuple

#: Declared by the caller (``--test-support``). Module state because the CLI
#: is one decision per process; ``declared_test_support`` scopes it for tests.
_EXTRA: Tuple[str, ...] = ()

#: Suffixes that only ever name tests, in the languages ``--test-command``
#: runs. None of them is a Python module, so none changes what coverage or
#: mutation measure for Python.
_FOREIGN_TEST_SUFFIXES = (
    "_test.go",
    "Test.java",
    "Tests.java",
    "Test.kt",
    "Tests.kt",
    "_spec.rb",
    "_test.rb",
)


def _normalize(rel: str) -> str:
    posix = str(rel).replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    return posix


def set_test_support(globs: Iterable[str]) -> None:
    """Declare extra test-support paths.

    ``fnmatch`` globs against the repo-relative path, where ``*`` also crosses
    ``/``: ``testing_utils.py``, ``*/testing/*``, ``helpers/*``.
    """
    global _EXTRA
    _EXTRA = tuple(_normalize(g) for g in globs if str(g).strip())


def declared_globs() -> Tuple[str, ...]:
    return _EXTRA


class declared_test_support:  # noqa: N801 - used as a context manager
    def __init__(self, globs: Iterable[str]) -> None:
        self.globs = tuple(globs)

    def __enter__(self):
        self.previous = _EXTRA
        set_test_support(self.globs)
        return self

    def __exit__(self, *exc) -> None:
        global _EXTRA
        _EXTRA = self.previous


def _declared(posix: str) -> bool:
    return any(fnmatch.fnmatch(posix, glob) for glob in _EXTRA)


def is_test_path(rel: str) -> bool:
    """True for test modules and fixtures, by path alone.

    The name-only answer. Where the tree is on hand, :func:`is_test_file_in`
    refines it for Python modules: one that wears a test's name but is imported
    by the code under test is product code, and judging it as a test would hide
    a change to it.
    """
    posix = _normalize(rel)
    path = PurePosixPath(posix)
    name = path.name
    if _declared(posix):
        return True
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or "tests" in path.parts[:-1]
        or "__tests__" in path.parts[:-1]
        or ".test." in name
        or ".spec." in name
        or name.endswith(_FOREIGN_TEST_SUFFIXES)
    )


def _overridable_test(rel: str) -> bool:
    """A test-pathed Python module whose classification the imports may overturn.

    Never ``conftest.py`` (pytest's own) and never a ``--test-support``
    declaration (the operator's word): only a module that is a test by the weak
    path conventions alone, which product code could wear on purpose.
    """
    posix = _normalize(rel)
    if PurePosixPath(posix).name == "conftest.py" or _declared(posix) or not posix.endswith(".py"):
        return False
    return is_test_path(posix)


def _test_package(package: str) -> bool:
    """A package of tests: under a ``tests`` directory, or named ``test*``."""
    return is_test_path(package + "/__init__.py") or PurePosixPath(package).name.startswith("test")


def _module_path(rel: str) -> str:
    """The module a file is imported as, as a ``/`` path with no ``.py``."""
    if rel.endswith("/__init__.py"):
        return rel[: -len("/__init__.py")]
    return rel[:-3]


def production_imported_tests(root: Optional[Path]) -> "frozenset[str]":
    """Test-pathed Python modules a non-test module imports -- product in disguise.

    A module under a ``tests`` directory, or named ``test_*``/``*_test.py``, that
    the code under test imports runs in production: a change to it changes
    behaviour, so it must be measured, not reverted to the baseline. A test
    *helper*, imported only by other tests, is not here and stays a test;
    ``conftest.py`` and declared support are never reclassified. Read from the
    AST, so a file that will not parse is left as its name says. Followed to a
    fixed point: what such a module imports is reached by production too.
    """
    if root is None:
        return frozenset()
    base = Path(root)
    if not base.is_dir():
        return frozenset()
    rels = [
        p.relative_to(base).as_posix()
        for p in base.rglob("*.py")
        if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts
    ]
    candidates = {rel: _module_path(rel) for rel in rels if _overridable_test(rel)}
    non_tests = [rel for rel in rels if not is_test_path(rel)]
    if not candidates or not non_tests:
        return frozenset()

    # AG-048: pytest puts the directory of each test module and conftest on
    # sys.path, so ``tests/requests.py`` beside ``tests/test_x.py`` is what
    # ``import requests`` gets. Each candidate is also known by its name
    # relative to every such directory above it (3.0.9).
    from adversary_gate.core.path_policy import _import_roots  # noqa: PLC0415 -- one rule

    roots = sorted(r for r in _import_roots(base) if r)
    aliases = {rel: {mod[len(r) + 1:] for r in roots if mod.startswith(r + "/")}
               for rel, mod in candidates.items()}

    imported: set = set()
    # Each package once: an attribute chain names the same ones over and over.
    packages_seen: set = set()

    def record(dotted: str) -> None:
        dotted = dotted.strip("/")
        if not dotted:
            return
        for rel, mod in candidates.items():
            if rel in imported:
                continue
            # Under a src/ layout the module is imported without the "src/".
            if mod == dotted or dotted in aliases[rel] or (
                mod.startswith("src/") and mod[4:] == dotted) or (
                "/" in dotted and (mod.endswith("/" + dotted) or dotted.endswith("/" + mod))
            ):
                imported.add(rel)

    def record_package(dotted: str) -> None:
        """A test package imported as a whole -- ``import tests``, ``from tests
        import *`` -- reaches every module in it once something loads them, by
        an attribute, an alias, ``getattr`` or the star. Following each spelling
        did not converge (3.0.11), so every module under it is product."""
        # Only a test package (4.1.0). ``import sympy`` made all 651 test
        # modules under ``sympy/*/tests`` product, and ``import logging`` the
        # ones under ``testing/logging``, through the alias. A package that is
        # not a test package reaches its tests only where something names
        # them, which the imports and attribute chains read here find.
        dotted = dotted.strip("/")
        if not dotted or dotted in packages_seen:
            return
        packages_seen.add(dotted)
        for rel, mod in candidates.items():
            names = {mod, *aliases[rel]} | ({mod[4:]} if mod.startswith("src/") else set())
            # Each name is a tail of the path: the slice is the package it names.
            if any(name.startswith(dotted + "/")
                   and _test_package(mod[: len(mod) - len(name) + len(dotted)]) for name in names):
                imported.add(rel)

    # To a fixed point: a test-named module the product imports is product,
    # so what it imports is reached by production too. Until 3.0.8 only the
    # non-test modules' imports were read, and the second link of a chain
    # (product -> tests/a.py -> tests/b.py) stayed a test.
    queue = list(non_tests)
    while queue:
        rel = queue.pop()
        before = set(imported)
        try:
            # Bytes, so a "# coding:" line is honoured: read as UTF-8, a latin-1
            # module failed and its imports went unseen (3.0.8).
            tree = ast.parse((base / rel).read_bytes())
        except (OSError, SyntaxError, ValueError, UnicodeDecodeError):
            continue
        pkg = rel.split("/")[:-1]
        # A name an ``import`` bound, and the module it stands for: ``import
        # tests`` binds ``tests``, ``import tests as t`` binds ``t``. An
        # attribute chain from one (``t.rates.X``) reaches a submodule the
        # import itself never named -- loaded by a conftest or another test --
        # and until 3.0.11 that submodule stayed a test.
        bound: dict = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    record(alias.name.replace(".", "/"))
                    record_package(alias.name.replace(".", "/"))
                    if alias.asname:
                        bound[alias.asname] = alias.name.replace(".", "/")
                    else:
                        head = alias.name.split(".")[0]
                        bound[head] = head
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").replace(".", "/")
                if node.level:
                    up = node.level - 1
                    base_parts = pkg[: len(pkg) - up] if up <= len(pkg) else []
                    prefix = "/".join([*base_parts, mod]) if mod else "/".join(base_parts)
                else:
                    prefix = mod
                record(prefix)
                if any(alias.name == "*" for alias in node.names):
                    record_package(prefix)
                for alias in node.names:
                    named = f"{prefix}/{alias.name}".strip("/")
                    record(named)
                    # ``from pkg import tests``: a test package, imported whole.
                    record_package(named)
                    bound[alias.asname or alias.name] = named
        # ``importlib.import_module("tests.rates")``, or a loader given
        # ``"tests/rates.py"``, with the name written out: the AST has it, so
        # it counts. A name built at run time stays the open case SECURITY.md
        # names.
        for target in _loader_targets(tree):
            record(_as_path(_written_out(target)))
            record_package(_as_path(_written_out(target)))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            names = []
            inner = node
            while isinstance(inner, ast.Attribute):
                names.append(inner.attr)
                inner = inner.value
            if isinstance(inner, ast.Name) and inner.id in bound:
                path = bound[inner.id]
                for attr in reversed(names):
                    path = path + "/" + attr
                    record(path)
                    # ``pkg.tests`` reached from ``import pkg``: what follows
                    # can be a ``getattr`` with any name, as after ``import
                    # tests`` (4.1.0, when ``import pkg`` stopped covering it).
                    record_package(path)
        queue.extend(sorted(imported - before))
        if len(imported) == len(candidates):
            break
    return frozenset(imported)


#: Calls that load a module by a name worked out at run time.
#: Each with the place and the keyword of the argument that says which: three
#: of them take a name of the caller's choice first, and the file second.
_LOADERS = {
    "import_module": (0, "name"), "__import__": (0, "name"),
    "run_module": (0, "mod_name"), "run_path": (0, "path_name"),
    "spec_from_file_location": (1, "location"), "load_source": (1, "pathname"),
    "SourceFileLoader": (1, "path"),
}


def _parse(path: Path) -> Optional[ast.AST]:
    try:
        return ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError):
        return None


def _defines_a_test(tree: ast.AST) -> bool:
    return any(
        (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"))
        or (isinstance(node, ast.ClassDef) and node.name.startswith("Test"))
        for node in ast.walk(tree)
    )


def _loader_targets(tree: ast.AST) -> list:
    """What each call in ``tree`` to a loader loads; ``None`` where the call does not show it."""
    targets = []
    for node in ast.walk(tree):
        called = getattr(node, "func", None)
        place = _LOADERS.get(getattr(called, "attr", getattr(called, "id", "")))
        if place:
            given = dict(enumerate(node.args))
            given.update({keyword.arg: keyword.value for keyword in node.keywords})
            targets.append(given.get(place[0], given.get(place[1])))
    return targets


def _as_path(name: str) -> str:
    """``tests.rates`` and ``tests/rates.py`` alike, as ``tests/rates``."""
    return name.removesuffix(".py").strip(".").replace(".", "/")


def _written_out(node: ast.AST) -> str:
    """The string a literal holds, or ``""``: of all nodes, only a literal's ``value`` is a string."""
    value = getattr(node, "value", None)
    # ``".rates"`` with a package beside it does not say which module: not written out.
    return value if isinstance(value, str) and not value.startswith(".") else ""


def _loads_by_computed_name(tree: ast.AST) -> bool:
    return any(not _written_out(target) for target in _loader_targets(tree))


def _names_imported(rel: str, tree: ast.AST) -> set:
    """The modules ``tree`` names, as ``/`` paths: imports and loaders' written-out names."""
    pkg = rel.split("/")[:-1]
    names = {_written_out(target) for target in _loader_targets(tree)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                # An import from above the top package fails: it names nothing there.
                mod = ".".join([*pkg[: max(len(pkg) - node.level + 1, 0)], mod]).strip(".")
            names.add(mod)
            names.update(f"{mod}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Assign) and any(
                getattr(target, "id", "") == "pytest_plugins" for target in node.targets):
            names.update(_written_out(sub) for sub in ast.walk(node.value))
    return {_as_path(name) for name in names}


def _same(one: Path, other: Path) -> bool:
    return one.is_file() and one.read_bytes() == other.read_bytes()


def _collected(name: str) -> bool:
    return name.startswith("test_") or name.endswith("_test.py")


def _defines_something(tree: ast.AST) -> bool:
    return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
               for node in ast.walk(tree))


def added_tests_only_a_loader_reaches(baseline_dir: Path, patch_dir: Path) -> List[str]:
    """Modules the patch added under a test path that only a name built at run time can reach (4.1.0)."""
    # Such a module defines no test and nothing names it -- no import, no
    # written-out loader name, no pytest_plugins -- while a source module the
    # patch changed loads modules by a computed name: the only way to it is
    # that name. It ran as product and was judged as a test file the patch
    # added, which nothing measures. A test's data file (pylint's functional
    # inputs) has no such loader beside it and is left alone.
    from adversary_gate.core.path_policy import _import_roots, in_virtualenv  # noqa: PLC0415 -- one rule

    base, patch = Path(baseline_dir), Path(patch_dir)
    rels = sorted(p.relative_to(patch).as_posix() for p in patch.rglob("*.py")
                  if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts)
    # What a virtualenv in the project holds is not the patch's: its libraries
    # load by computed names and ship test helpers of their own.
    rels = [rel for rel in rels if not in_virtualenv(patch, rel)]
    trees = {rel: _parse(patch / rel) for rel in rels}
    changed_source = [rel for rel in rels if not is_test_path(rel) and trees[rel] is not None
                      and (not (base / rel).is_file() or (base / rel).read_bytes() != (patch / rel).read_bytes())]
    if not any(_loads_by_computed_name(trees[rel]) for rel in changed_source):
        return []
    roots = sorted(r for r in _import_roots(patch) if r)
    named = set()
    for rel, tree in trees.items():
        # A test the patch itself wrote does not speak for the module it brings.
        if tree is not None and (rel in changed_source or not is_test_path(rel)
                                 or _same(base / rel, patch / rel)):
            named |= _names_imported(rel, tree)
    found = []
    for rel in rels:
        name = PurePosixPath(rel).name
        if ((base / rel).exists() or not is_test_path(rel) or name == "conftest.py"
                or _declared(rel) or trees[rel] is None
                # pytest collects a test from these names; in any other file a
                # ``test_`` function is never run.
                or (_collected(name) and _defines_a_test(trees[rel]))
                or (name == "__init__.py" and not _defines_something(trees[rel]))):
            continue
        mod = _module_path(rel)
        # Under a src/ layout the module is imported without the "src/".
        spellings = {mod, mod.removeprefix("src/"),
                     *(mod[len(r) + 1:] for r in roots if mod.startswith(r + "/"))}
        if not spellings & named:
            found.append(rel)
    return found


def is_test_rel(rel: str, production_imported: "frozenset[str]") -> bool:
    """Test file? ``production_imported`` from :func:`production_imported_tests`."""
    return is_test_path(rel) and _normalize(rel) not in production_imported


def is_test_file_in(rel: str, root: Optional[Path]) -> bool:
    """:func:`is_test_path`, overturned when the tree shows a disguised module.

    A test-pathed Python module that the code under test imports is source;
    every other file keeps its name-based answer. ``root is None`` is the
    name-based answer, so a caller without the tree loses nothing. Walking many
    files? Compute :func:`production_imported_tests` once and use
    :func:`is_test_rel`, so the tree is scanned once, not per file.
    """
    if not is_test_path(rel):
        return False
    if not _overridable_test(_normalize(rel)):
        return True
    return is_test_rel(rel, production_imported_tests(root))
