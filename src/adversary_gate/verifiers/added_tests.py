# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""What a test added to a file does before any test runs. (3.0.23)"""

from __future__ import annotations

import ast
from typing import Dict, Iterable, List

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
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


def _dotted(node: ast.AST, names: Dict[str, str]) -> str:
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([names.get(node.id, node.id), *reversed(parts)])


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
