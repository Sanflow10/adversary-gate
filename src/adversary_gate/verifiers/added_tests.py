"""Did a patch only add tests to a test file the baseline shipped? (4.2.0)

People add a test next to the ones it resembles: in the middle of the file, or
in a class that is already there. Only bytes appended at the end were taken for
an addition, so most pull requests read as "rewrote the baseline's tests".

The answer is yes when taking the added nodes away leaves the baseline's tree,
and nothing added can change what the tests already there do: no name they use
or define is bound again, and nothing pytest or unittest runs by itself comes
in. What the new code does when it runs is not asked. A test file of its own
can do all of that, and merges.
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
#: Called by pytest or unittest without a test asking for it.
_RUN_BY_ITSELF = ("setup", "teardown", "pytest_", "pytestmark", "load_tests", "__", "addmodulecleanup", "addclasscleanup")
#: What may decorate an added test: none of these reaches another one.
_DECORATORS = ("pytest.mark.", "unittest.mock.patch", "unittest.skip", "unittest.expectedFailure",
               "hypothesis.given", "hypothesis.settings", "hypothesis.example")
#: Bases with no ``test*`` attribute an added method could hide.
_PLAIN_BASES = frozenset({
    "object", "unittest.TestCase", "unittest.IsolatedAsyncioTestCase", "django.test.TestCase",
    "django.test.SimpleTestCase", "django.test.TransactionTestCase"})
#: Tests made from the names in the module: one more name is one more of them.
_READS_NAMES = frozenset({"globals", "locals", "vars", "dir", "eval", "exec", "getmembers"})


#: What an added test may call while its file is being imported: these build a value.
_BUILDS_A_VALUE = ("pytest.", "unittest.mock.", "hypothesis.", "datetime.", "decimal.", "fractions.",
                   "pathlib.", "uuid.", "collections.", "re.compile", "math.")
_BUILTIN_VALUES = frozenset({"range", "dict", "list", "tuple", "set", "frozenset", "str", "int", "float",
                             "complex", "bool", "bytes", "bytearray", "object", "slice", "len"})


def _on_import(node: ast.stmt) -> Iterable[ast.AST]:
    """The parts of an added definition Python runs when it reads the file, not when the test runs."""
    yield from node.decorator_list  # type: ignore[attr-defined]
    if isinstance(node, _DEFS):
        yield node.args  # defaults and annotations
        if node.returns:
            yield node.returns
        return
    yield from node.bases  # type: ignore[attr-defined]
    for inner in node.body:  # type: ignore[attr-defined]
        if isinstance(inner, (*_DEFS, ast.ClassDef)):
            yield from _on_import(inner)
        else:
            yield inner


def acts_on_import(node: ast.stmt, names: Dict[str, str]) -> bool:
    """Whether an added test does more than build values before any test runs.

    ``def test_n(_=setattr(shop, "allowed", ...))`` changed what every test
    already in the file checks.
    """
    for part in _on_import(node):
        for inner in ast.walk(part):
            if isinstance(inner, (ast.Attribute, ast.Subscript)) and not isinstance(inner.ctx, ast.Load):
                return True
            if isinstance(inner, (ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Import,
                                  ast.ImportFrom, ast.Delete, ast.Await)):
                return True
            if isinstance(inner, ast.Call):
                what = _dotted(inner.func, names)
                if what not in _BUILTIN_VALUES and not what.startswith(_BUILDS_A_VALUE):
                    return True
    return False


def _same(one: ast.AST, other: ast.AST) -> bool:
    return ast.dump(one) == ast.dump(other)


def _header(node: ast.ClassDef) -> str:
    return ast.dump(ast.ClassDef(**{**{f: getattr(node, f) for f in node._fields}, "body": []}))


def _aliases(node: ast.stmt) -> Set[Tuple[str, Optional[str]]]:
    return {(alias.name, alias.asname) for alias in node.names}  # type: ignore[attr-defined]


def _import_grew(old: ast.stmt, new: ast.stmt) -> bool:
    return (isinstance(old, ast.ImportFrom) and isinstance(new, ast.ImportFrom)
            and (old.module, old.level) == (new.module, new.level) and _aliases(old) < _aliases(new))


def _bound(node: ast.stmt) -> List[str]:
    """The names an import statement binds."""
    return [(alias.asname or alias.name).split(".")[0] for alias in node.names]  # type: ignore[attr-defined]


def _imported(tree: ast.Module) -> Dict[str, str]:
    """Full dotted name of what each imported name stands for."""
    names: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _dotted(node: ast.AST, names: Dict[str, str]) -> str:
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([names.get(node.id, node.id), *reversed(parts)])


def _names_used(nodes: Iterable[ast.AST]) -> Set[str]:
    """Every name, attribute, definition and plain string in ``nodes``."""
    found: Set[str] = set()
    for top in nodes:
        for node in ast.walk(top):
            if isinstance(node, ast.Name):
                found.add(node.id)
            elif isinstance(node, ast.Attribute):
                found.add(node.attr)
            elif isinstance(node, (*_DEFS, ast.ClassDef)):
                found.add(node.name)
            elif isinstance(node, ast.arg):  # the fixtures a test asks for
                found.add(node.arg)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                found.update(_bound(node))
            elif isinstance(node, ast.Constant):
                found.add(str(node.value))
    return found


def _reads_names_on_import(body: Iterable[ast.AST]) -> bool:
    """Whether code outside every function looks at which names there are."""
    for node in body:
        if isinstance(node, (*_DEFS, ast.Lambda)):
            continue
        if {getattr(node, "id", None), getattr(node, "attr", None)} & _READS_NAMES:
            return True
        if _reads_names_on_import(ast.iter_child_nodes(node)):
            return True
    return False


class _File:
    """A baseline test file, and what an addition to it may not touch."""

    def __init__(self, tree: ast.Module, patched: ast.Module) -> None:
        self.classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
        self.names = _imported(patched)
        # What a call reaches: a ``def list`` of the file is not the builtin.
        self.called = {**self.names, **{name: f"here.{name}" for name in (
            getattr(node, "name", None) or getattr(node, "id", "") for node in ast.walk(patched)
            if isinstance(node, (*_DEFS, ast.ClassDef)) or (
                isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)))}}
        # A method's name is its class's business, not the module's.
        self.used = _names_used([tree]) - {
            method.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
            for method in node.body if isinstance(method, _DEFS)}
        self.used |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        self.imports = {name.split(".")[0] for name in _imported(tree).values()}
        # Imported here and bound by nothing else: importing it again changes nothing.
        made = {node.name for node in ast.walk(tree) if isinstance(node, (*_DEFS, ast.ClassDef))} | {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
        self.again = {name: what for name, what in _imported(tree).items() if name not in made}

    def _parents(self, node: ast.ClassDef, below: Tuple[ast.ClassDef, ...] = ()) -> Optional[List[ast.ClassDef]]:
        """The class's bases in this file, or None when one is not known."""
        if node in below:
            return None  # ``class A(B)`` above a second ``class B(A)``: which one is not read
        found: List[ast.ClassDef] = []
        for base in node.bases:
            name = _dotted(base, self.names)
            if name in self.classes:
                above = self._parents(self.classes[name], (*below, node))
                if above is None:
                    return None
                found += [self.classes[name], *above]
            elif name not in _PLAIN_BASES:
                return None
        return None if node.keywords else found

    def taken(self, node: ast.ClassDef) -> Optional[Set[str]]:
        """Names a method added to ``node`` may not have, or None when they cannot be known."""
        family: List[ast.ClassDef] = [node]
        for one in self.classes.values():
            above = self._parents(one)
            named = {_dotted(base, self.names) for base in one.bases}
            if one is node:
                if above is None:
                    return None
                family += above
            elif above is None and named & set(self.classes):
                return None  # it may inherit from ``node``, beside a base nobody here can read
            elif above is not None and node in above:
                family += [one, *above]
        return _names_used(family)

    def harmless(self, node: ast.AST) -> bool:
        """No name from outside ``node`` is bound again by it, nothing acts on import, no odd decorator."""
        if acts_on_import(node, self.called):  # type: ignore[arg-type]
            return False
        for inner in ast.walk(node):
            if isinstance(inner, ast.Global):
                return False
            if isinstance(inner, ast.NamedExpr) and inner.target.id in self.used:
                return False
        for decorator in node.decorator_list:  # type: ignore[attr-defined]
            call = decorator.func if isinstance(decorator, ast.Call) else decorator
            if not _dotted(call, self.names).startswith(_DECORATORS):
                return False
        return True


def _reserved(name: str) -> bool:
    return name.lower().startswith(_RUN_BY_ITSELF)


def _may_hold_a_fixture(source: Path, was: Path) -> bool:
    """A fixture applies by itself only with ``autouse``; in a file the patch wrote, any may."""
    text = source.read_bytes()
    return b"autouse" in text or (b"fixture" in text and not (was.is_file() and was.read_bytes() == text))


def _leaves_fixtures_out(baseline: Path, patch: Path, rel: str, node: ast.stmt, file: _File) -> bool:
    """An import that cannot bring in a fixture pytest would apply to every test."""
    for name in ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                 else [node.module or ""]):  # type: ignore[attr-defined]
        top = name.split(".")[0]
        level = getattr(node, "level", 0)
        if not level and top in sys.stdlib_module_names | {"pytest"}:
            continue
        here = (patch / rel).parent
        if level:
            places = [here.joinpath(*[".."] * (level - 1))]
        else:
            places = [root / part for root in (patch, patch / "src", here) for part in (top, top + ".py")]
        found = [place for place in places if place.exists()]
        if not found and top not in file.imports:
            return False
        for place in found:
            for source in ([place] if place.is_file() else sorted(place.rglob("*.py"))):
                try:
                    if _may_hold_a_fixture(source, baseline / os.path.relpath(source, patch)):
                        return False
                except OSError:
                    return False
    return True


def _added(old: Sequence[ast.stmt], new: Sequence[ast.stmt]) -> Optional[List[Tuple[Optional[ast.stmt], ast.stmt]]]:
    """``(old, new)`` for each statement that is new or grew; None when an old one is gone."""
    changes: List[Tuple[Optional[ast.stmt], ast.stmt]] = []
    at = 0
    for node in new:
        if at < len(old) and _same(old[at], node):
            at += 1
        elif at < len(old) and (_import_grew(old[at], node) or (
                isinstance(old[at], ast.ClassDef) and isinstance(node, ast.ClassDef)
                and _header(old[at]) == _header(node))):  # type: ignore[arg-type]
            changes.append((old[at], node))
            at += 1
        else:
            changes.append((None, node))
    return changes if at == len(old) else None


def only_adds_tests(baseline: Path, patch: Path, rel: str) -> bool:
    """True when the patch's copy of ``rel`` is the baseline's plus tests that touch no other."""
    if not rel.endswith(".py"):
        return False
    try:
        # Bytes, so the file's own encoding line is read as Python reads it.
        before = ast.parse((baseline / rel).read_bytes())
        after = ast.parse((patch / rel).read_bytes())
    except (OSError, SyntaxError, ValueError):
        return False
    if _reads_names_on_import(before.body) or any(
            alias.name == "*" for tree in (before, after) for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names):
        return False
    changes = _added(before.body, after.body)
    if not changes:
        return False
    file = _File(before, after)
    bound: List[str] = []
    for old, node in changes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if not _leaves_fixtures_out(baseline, patch, rel, node, file):
                return False
            what = _imported(ast.Module(body=[node], type_ignores=[]))
            bound += sorted(name for name in set(_bound(node)) - set(_bound(old) if old is not None else ())
                            if file.again.get(name, "") != what.get(name))
        elif isinstance(old, ast.ClassDef):
            if not _adds_methods(old, node, file):  # type: ignore[arg-type]
                return False
        elif isinstance(node, (*_DEFS, ast.ClassDef)):
            if not file.harmless(node) or getattr(node, "keywords", None):
                return False
            bound.append(node.name)
        else:
            return False
    return len(set(bound)) == len(bound) and not any(
        name in file.used or _reserved(name) for name in bound)


def _adds_methods(old: ast.ClassDef, new: ast.ClassDef, file: _File) -> bool:
    changes, taken = _added(old.body, new.body), file.taken(old)
    if changes is None or taken is None:
        return False
    names = [getattr(node, "name", "") for _, node in changes]
    return len(set(names)) == len(names) and all(
        was is None and isinstance(node, _DEFS) and node.name.startswith("test")
        and node.name not in taken and file.harmless(node)
        for was, node in changes)
