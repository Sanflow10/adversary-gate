# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""``try:`` and a name added to ``__all__`` hold nothing a mutant could break."""

import unittest

from adversary_gate.verifiers.strength import _export_rows, _statement_sites


class ATryHeader(unittest.TestCase):
    SOURCE = "def f(x):\n    try:\n        return x[1:]\n    except TypeError:\n        return None\n    finally:\n        g()\n"

    def test_the_header_is_not_listed_and_the_rest_is_judged(self):
        sites, missing = _statement_sites(self.SOURCE, set(range(2, 8)), set())
        self.assertEqual(missing, [4, 5])
        self.assertEqual(sorted(sites), [3, 7])


class AnExportedName(unittest.TestCase):
    OLD = "__all__ = [\n    'a',\n]\n"

    def test_only_added_names_are_let_through(self):
        for name, old, new, expected in (
            ("one more", self.OLD, "__all__ = [\n    'a',\n    'b',\n]\n", ({1, 2, 3, 4}, ["b"])),
            ("a tuple", "__all__ = ('a',)\n", "__all__ = ('a', 'c', 'b')\n", ({1}, ["b", "c"])),
            ("after an import", "import x\n" + self.OLD, "import x\n__all__ = ['b', 'a']\n", ({2}, ["b"])),
            ("reordered", "__all__ = ['a', 'b']\n", "__all__ = ['b', 'a']\n", ({1}, [])),
            ("one taken out", "__all__ = ['a', 'b']\n", "__all__ = ['b', 'c']\n", (set(), [])),
            ("a new list", "x = 1\n", "__all__ = ['a']\n", (set(), [])),
            ("read by the module", self.OLD, "__all__ = ['a', 'b']\nfor n in __all__:\n    g(n)\n", (set(), [])),
            ("read through another", self.OLD, "__all__ = ['a', 'b']\nprint(m.__all__)\n", (set(), [])),
            ("extended", self.OLD, "__all__ = ['a']\n__all__ += ['b']\n", (set(), [])),
            ("computed", self.OLD, "__all__ = ['a', g()]\n", (set(), [])),
            ("a call", self.OLD, "__all__ = list(g())\n", (set(), [])),
            ("two targets", self.OLD, "__all__ = names = ['a', 'b']\n", (set(), [])),
            ("inside a function", self.OLD, "def f():\n    __all__ = ['a', 'b']\n", (set(), [])),
            ("no Python", self.OLD, "__all__ = [\n", (set(), [])),
        ):
            with self.subTest(name):
                self.assertEqual(_export_rows(old, new), expected)


if __name__ == "__main__":
    unittest.main()
