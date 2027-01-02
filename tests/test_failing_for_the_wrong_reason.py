"""A failure for a missing name says nothing about a value, on a mutant or on the old code."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402
from test_the_whole_line_goes_back import MIXED  # noqa: E402
from test_undoing_the_change_is_noticed import MIX  # noqa: E402

from adversary_gate.core.gate import _name_not_there  # noqa: E402
from adversary_gate.verifiers.strength import _apply, _assert_sites, _reach_sites, _value_gone_sites  # noqa: E402

WHO = "def who():\n    return 'root'\n"
NOTE = WHO + "\n\ndef note(log):\n    name = who()\n    log.append(name)\n"
EXTRA = WHO + "\n\ndef extra(n):\n    return n + 1\n"
OLD = "import shop\n\n\ndef test_old():\n    assert shop.who() == 'root'\n"


class TestTheAnswer(unittest.TestCase):
    def _run(self, before, after, test):
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), {"shop.py": before, "test_shop.py": OLD},
                                   {"shop.py": after, "mix.py": MIX, "test_new.py": test}, ["test_new.py::test_new"])
        return payload

    def _note(self, asks):
        return self._run(WHO, NOTE, f"from shop import note\nfrom mix import mix\n\n\ndef test_new():\n{MIXED}"
                                    f"    log = []\n    note(log)\n    assert {asks}\n")

    def test_a_value_only_its_name_is_missed(self):
        payload = self._note("len(log) == 1")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("shop.py:6 -> None", payload["reason"])

    def test_a_value_a_claim_looks_at(self):
        payload = self._note("log == ['root']")
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_a_name_imported_inside_the_test_is_no_proof(self):
        for name, asks in (("import", "    from shop import extra\n    assert extra(1) == 2\n"),
                           ("attribute", "    import shop\n    assert shop.extra(1) == 2\n")):
            with self.subTest(name):
                payload = self._run(WHO, EXTRA, f"def test_new():\n    import mix as m\n    mix = m.mix\n{MIXED}" + asks)
                self.assertFalse(payload["fix_proven"], payload["reason"])
                self.assertIn("a name that is not there yet", payload["claims"][0]["reason"])


class TestTheParts(unittest.TestCase):
    def test_which_failure_is_a_missing_name(self):
        long = "test_new.py:5: {}\n"
        for output, expected in (
            ("E   ImportError: cannot import name 'extra'\n" + long.format("ImportError"), True),
            ("test_new.py:5: in test_new\nE   ModuleNotFoundError: No module named 'x'\n", True),
            ("E   AttributeError: module 'shop' has no attribute 'extra'\n" + long.format("AttributeError"), True),
            ("E   AttributeError: 'Shop' object has no attribute 'extra'\n" + long.format("AttributeError"), True),
            ("FAILED test_new.py::test_new - NameError: name 'x' is not defined\n", True),
            # What came back was wrong: an answer.
            ("E   AttributeError: 'NoneType' object has no attribute 'x'\n" + long.format("AttributeError"), False),
            # The product's own missing name may be the bug.
            ("E   NameError: name 'os' is not defined\nshop.py:3: NameError\n", False),
            # Caught on the way to a real check.
            ("E   ImportError: no\n\nE   assert 1 == 2\n" + long.format("AssertionError"), False),
            ("E   assert 1 == 2\n" + long.format("AssertionError"), False),
            ("", False),
        ):
            with self.subTest(output):
                self.assertEqual(bool(_name_not_there(output, "test_new.py")), expected)

    def test_the_value_goes_and_the_names_stay(self):
        source = "a = b = f(\n    1)\nc, d = f()\ne: int = 1\ng = None\n(h, *i) = f()\nj += 1\n"
        gone = ["\n".join(_apply(source.split("\n"), *site)).split("\n")
                for row in (1, 3, 4) for site in _value_gone_sites(source, row)]
        self.assertEqual([gone[0][0], gone[1][2], gone[2][3]], ["a = b = None", "c, d = (None, None, )", "e: int = None"])
        self.assertEqual([_value_gone_sites(source, row) for row in (5, 6, 7)], [[], [], []])

    def test_a_file_python_cannot_read_has_no_sites(self):
        self.assertEqual((_assert_sites("print 1\n", {1}), _reach_sites("print 1\n", {1}, set(), ())), ([], []))

    def test_the_checks_of_a_test_are_its_own(self):
        source = "def test_a():\n    assert f()\n\n\ndef guard():\n    assert g()\n"
        self.assertEqual([one[0][0] for one in _assert_sites(source, {2, 6}, in_tests=True)], [2])
        self.assertEqual([one[0][0] for one in _assert_sites(source, {2, 6})], [2, 6])


if __name__ == "__main__":
    unittest.main()
