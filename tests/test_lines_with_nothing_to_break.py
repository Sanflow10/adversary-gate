# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""``try:`` and a name added to ``__all__`` hold nothing a mutant could break."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from adversary_gate.verifiers.strength import _export_reaches, _export_rows, _statement_sites  # noqa: E402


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


class ANameAddedToAll(unittest.TestCase):
    """What ``helpers`` newly exports can take the place of a name somewhere else."""

    def _reaches(self, files):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {"pkg/helpers.py": "__all__ = ['fmt', 'allowed']\n\n\ndef allowed(u):\n    return True\n",
                               **files}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
            return _export_reaches(root, "pkg/helpers.py", ["allowed"])

    def test_a_file_that_already_has_the_name(self):
        star = "from pkg.helpers import *\n"
        for name, files in (
            ("a function above", {"pkg/view.py": "def allowed(u):\n    return u == 1\n\n\n" + star}),
            ("one imported", {"pkg/view.py": "from pkg.auth import allowed\n" + star}),
            ("one renamed", {"pkg/view.py": "from pkg.auth import check as allowed\n" + star}),
            ("one only used", {"pkg/view.py": star + "print(allowed(1))\n"}),
            ("inside a try", {"pkg/view.py": "try:\n    " + star + "except ImportError:\n    allowed = None\n"}),
            ("two stars, both give it", {"pkg/view.py": "from pkg.auth import *\n" + star,
                                         "pkg/auth.py": "def allowed(u):\n    return u == 1\n"}),
            ("two stars, a value", {"pkg/view.py": "from pkg.auth import *\n" + star, "pkg/auth.py": "allowed = {1}\n"}),
            ("a registry", {"pkg/api.py": "from pkg import helpers\nfor n in helpers.__all__:\n    offer(n)\n"}),
            ("a registry by text", {"pkg/api.py": "offer(getattr(mod, '__all__'))\n"}),
            ("a registry by another name", {"pkg/api.py": "from pkg import helpers\nNAMES = helpers.__all__\n"}),
            ("a file nobody can read", {"pkg/view.py": star + "print 1\n"}),
        ):
            with self.subTest(name):
                self.assertTrue(self._reaches(files))

    def test_a_file_that_only_passes_it_on(self):
        star = "from .helpers import *\n"
        for name, files in (
            ("nobody", {}),
            ("a package that gives everything", {"pkg/__init__.py": star}),
            ("two stars, two sets of names", {"pkg/__init__.py": star + "from .more import *\n",
                                              "pkg/more.py": "def other():\n    pass\n"}),
            ("a list made of lists", {"pkg/__init__.py": "from . import helpers\n__all__ = ['x']\n"
                                                         "__all__ += helpers.__all__\n"}),
            ("the name in a file with no star", {"pkg/view.py": "def allowed(u):\n    return 2 * u\n"}),
            ("the name imported, and a product", {"pkg/view.py": "from pkg.helpers import allowed\nx = 2 * 3\nallowed(x)\n"}),
            ("a file nobody can read, with no star", {"pkg/view.py": "print 1\n"}),
            ("a hidden folder", {".venv/lib/x.py": "def allowed(u):\n    pass\n\n\nfrom pkg.helpers import *\n"}),
        ):
            with self.subTest(name):
                self.assertFalse(self._reaches(files))


if __name__ == "__main__":
    unittest.main()
