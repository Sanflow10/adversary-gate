"""Ways a patch got a more favourable answer than it earned, each with its counterpart."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.verifiers.coverage import uncovered_lines  # noqa: E402
from adversary_gate.verifiers.strength import (  # noqa: E402
    _WITNESS_SEEN,
    _removal_sites,
    canary_source,
    read_witness,
)
from adversary_gate.verifiers.testpaths import added_tests_only_a_loader_reaches  # noqa: E402

GUARD = "    if not user.admin:\n        raise PermissionError('admin only')\n"
AUTH = "def delete(user, item):\n" + GUARD + "    return item\n"


def _labels(before: str, after: str) -> list:
    return [label for _, label in _removal_sites(before, after)]


class TestARemovalThatDoesNotLookLikeOne(unittest.TestCase):
    PUT_BACK = ["<put back> if not user.admin:"]

    def test_a_guard_turned_into_comments(self):
        commented = AUTH.replace(GUARD, "    # if not user.admin:\n    #     raise PermissionError('admin only')\n")
        self.assertEqual(_labels(AUTH, commented), self.PUT_BACK)

    def test_a_guard_closed_inside_a_string(self):
        quoted = AUTH.replace(GUARD, '    """\n' + GUARD + '    """\n')
        self.assertEqual(_labels(AUTH, quoted), self.PUT_BACK)

    def test_a_comment_added_beside_the_guard_removes_nothing(self):
        for after in (AUTH.replace(GUARD, "    # only an admin\n" + GUARD), AUTH + "\n\n# end\n",
                      AUTH.replace(GUARD, '    """Only an admin."""\n' + GUARD)):
            with self.subTest(after=after):
                self.assertEqual(_labels(AUTH, after), [])

    def test_a_method_the_language_calls_by_itself(self):
        before = "class Item:\n    def __setattr__(self, k, v):\n        raise AttributeError(k)\n\n    name = 1\n"
        self.assertEqual(_labels(before, "class Item:\n    name = 1\n"), ["<put back> def __setattr__(self, k, v):"])

    def test_a_named_method_or_a_whole_class_stays_inert(self):
        named = "class Item:\n    def check(self):\n        return 1\n\n    name = 1\n"
        self.assertEqual(_labels(named, "class Item:\n    name = 1\n"), [])
        whole = "x = 1\n\n\nclass Item:\n    def __len__(self):\n        return 0\n"
        self.assertEqual(_labels(whole, "x = 1\n"), [])


class TestAProbeOnTheLineOfAnElse(unittest.TestCase):
    def _ran(self, source: str, row: int, call: str, patched=None) -> set:
        with tempfile.TemporaryDirectory() as directory:
            sites: dict = {}
            text = canary_source(source, {row}, witness="m.py", sites_out=sites)
            (Path(directory) / "m.py").write_text(text)
            names = {"__file__": str(Path(directory) / "m.py")}
            sys.__dict__.pop(_WITNESS_SEEN, None)  # one write per process
            exec(compile(text, names["__file__"], "exec"), names)
            with (patched or mock.patch.object(os, "sep", os.sep)):
                eval(call, names)
            seen = read_witness(Path(directory), {("m.py", key): rows for key, rows in sites.items()})
        return seen.get("m.py", set())

    def test_only_the_branch_that_ran_is_seen(self):
        cases = (
            ("def f(x):\n    if x:\n        pass\n    else: x = 2\n    return x\n", 4, "f(1)", "f(0)"),
            ("def f(d):\n    try:\n        d['k']\n    except KeyError: d = {}\n    return d\n", 4,
             "f({'k': 1})", "f({})"),
            ("def f(x):\n    for _ in x:\n        pass\n    else: x = {':': 1}\n    return x\n", 4, "iter([])", "f([])"),
            ("def f(a):\n    if a == 1:\n        return 1\n    elif a == 2: return 2\n    return 0\n", 4,
             "f(1)", "f(2)"),
        )
        for source, row, other, this in cases:
            with self.subTest(source=source):
                self.assertNotIn(row, self._ran(source, row, other))
                self.assertIn(row, self._ran(source, row, this))

    def test_a_test_that_patches_os_does_not_break_the_probe(self):
        seen = self._ran("def f():\n    return 1\n", 2, "f()", mock.patch.object(os, "open", None))
        self.assertEqual(seen, {2})


if __name__ == "__main__":
    unittest.main()
