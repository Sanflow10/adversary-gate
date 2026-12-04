"""A new name whose deletion breaks the import is broken another way (3.1.0)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.verifiers import strength  # noqa: E402
from adversary_gate.verifiers.strength import (  # noqa: E402
    _apply,
    _new_name_sites,
    _unborn_rows,
    measure_mutation_score,
)


def _broken(source: str, before: str = "", row: int = 1):
    """The source with the row deleted, then with its value ``None``."""
    return ["\n".join(_apply(source.split("\n"), *site)) for site in _new_name_sites(source, before, row)]


class TestWhichValues(unittest.TestCase):
    def test_a_new_name_alone_on_its_line(self):
        for source, broken in (
            ("TOP = 10\n", ["pass\n", "TOP = None\n"]),
            ("TOP: int = 10  # max\n", ["pass  # max\n", "TOP: int = None  # max\n"]),
            ("TOP = MAX = 10\n", ["pass\n", "TOP = MAX = None\n"]),
            ("TOP = 'é' + x\n", ["pass\n", "TOP = None\n"]),
            ("TOP = [\n    1,\n]\nx = 1\n", ["pass\nx = 1\n", "TOP = None\nx = 1\n"]),
        ):
            with self.subTest(source):
                self.assertEqual(_broken(source, "LOW = 1\n"), broken)
        self.assertEqual(_broken("class A:\n    é = 'é'; \n", "", 2),
                         ["class A:\n    pass; \n", "class A:\n    é = None; \n"])

    def test_a_name_the_file_had(self):
        for source in ("HOSTS = ['a'] + ['b']\n", "TOP = HOSTS = ['b']\n", "HOSTS: list = ['b']\n"):
            with self.subTest(source):
                self.assertEqual([], _broken(source, "HOSTS = ['a']\n"))

    def test_a_line_that_does_more(self):
        for source in ("TOP = 10; HOSTS = ['b']\n", "if x: TOP = 10\n", "TOP = len(HOSTS := ['b'])\n",
                       "cfg.TOP = 10\n", "TOP, cfg.x = 1, 2\n", "cfg.TOP: int = 10\n"):
            with self.subTest(source):
                self.assertEqual([], _broken(source, "HOSTS = ['a']\n"))
        self.assertEqual([], _broken("HOSTS = ['a'\n ] + ['b']; TOP = 10\n", "HOSTS = ['a']\n", 2))

    def test_nothing_to_break(self):
        for source in ("TOP = None\n", "TOP: int\n", "TOP += 1\n", "print(1)\n", "\n"):
            with self.subTest(source):
                self.assertEqual([], _broken(source))


class TestWhichLines(unittest.TestCase):
    def test_only_a_line_with_nothing_but_stillborn_mutants(self):
        def entry(file, line, result):
            return {"file": file, "line": line, "result": result}
        self.assertEqual(_unborn_rows([
            entry("b.py", 10, "stillborn"), entry("b.py", 9, "stillborn"), entry("b.py", 9, "no-op"),
            entry("a.py", 1, "stillborn"), entry("a.py", 1, "killed"),
            entry("a.py", 2, "no-op"), entry("a.py", 3, "survived"),
        ]), [("b.py", 9), ("b.py", 10)])


class TestTheMeasure(unittest.TestCase):
    """``limits.py`` gains a name ``calc.py`` imports: ``pass`` in its place stops every test."""

    def _measure(self, limits: str, use: str = "TOP", before: str = "LOW = 1\n",
                 first: str = "", also=None, **limits_of_the_run):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, low, calc in (
                ("baseline", before, "from limits import LOW\n\n\ndef total(n):\n    return n\n"),
                ("patch", limits, "from limits import LOW, TOP\n\n\ndef total(n):\n"
                                  f"    return n + {use}\n"),
            ):
                (root / side).mkdir()
                (root / side / "limits.py").write_text(low)
                for name, texts in (also or {}).items():
                    (root / side / name).write_text(texts[side == "patch"])
                (root / side / "calc.py").write_text(calc)
                (root / side / "test_calc.py").write_text(
                    "import limits\nfrom calc import total\n\n\ndef test_total():\n"
                    f"{first}    assert total(2) == 12\n")
            return measure_mutation_score(root / "baseline", root / "patch", "test_calc.py",
                                          targets=["test_calc.py::test_total"], **limits_of_the_run)

    def _on_limits(self, detail):
        return [(m["replaces"], m["result"], m.get("second_try", False), m["kind"])
                for m in detail["mutants"] if m["file"] == "limits.py"]

    def test_a_value_the_claims_need_is_judged(self):
        result, detail = self._measure("LOW = 1\nTOP = 10\n")
        self.assertEqual(self._on_limits(detail), [("pass", "stillborn", False, "statement"),
                                                   ("None", "killed", True, "statement")])
        self.assertEqual((detail["stillborn_lines"], detail["blind_spots"]), ([], []))
        # It answers for its line and never enters the ratio.
        self.assertEqual((result.mutants_killed, result.mutants_total), (1, 1), detail["mutants"])

    def test_a_file_python_cannot_read_does_not_stop_it(self):
        # Only a comment changed there: nothing to break, and nothing to parse.
        result, detail = self._measure("LOW = 1\nTOP = 10\n", also={"old.py": ("print 1\n", "print 1\n# two\n")})
        self.assertEqual(detail["mutants"][-1]["replaces"], "None")
        self.assertEqual((result.mutants_killed, result.mutants_total), (1, 1), detail["mutants"])

    def test_a_value_no_claim_needs_is_a_blind_spot(self):
        result, detail = self._measure("LOW = 1\nTOP = 10\n", use="10")
        self.assertEqual(self._on_limits(detail)[-1], ("None", "survived", True, "statement"))
        self.assertIn("limits.py:2 -> None", detail["blind_spots"])
        self.assertIn("limits.py:2", detail["survivors"])
        self.assertEqual((result.blind_spots, result.is_strong), (1, False))

    def test_a_value_that_makes_the_claims_hang_is_judged_once(self):
        # Nothing runs beside it, so there is no slow neighbour to rule out.
        # The clock stands still: a hang counts only when the unmutated run took
        # under a third of the limit, and on a cold or slow machine it may not.
        with mock.patch.object(strength, "time", SimpleNamespace(monotonic=lambda: 0.0)):
            _result, detail = self._measure("LOW = 1\nTOP = 10\n", timeout_seconds=20, cpu_seconds=None,
                                            first="    while limits.TOP is None:\n        pass\n")
        last = detail["mutants"][-1]
        self.assertEqual((last["replaces"], last["result"], last.get("by")), ("None", "killed", "timeout"), last)
        self.assertNotIn("rerun_alone", last)

    def test_a_line_with_a_name_the_file_had_stays_unjudged(self):
        result, detail = self._measure("LOW = 1; TOP = [10][0]\n", before="LOW = 1; TOP = 9\n")
        self.assertEqual([m[2] for m in self._on_limits(detail)], [False] * len(self._on_limits(detail)))
        self.assertEqual(detail["stillborn_lines"], ["limits.py:1"], detail["mutants"])
        self.assertEqual((result.blind_spots, result.is_strong), (1, False))


class TestANameOldCodeCanRead(unittest.TestCase):
    """``HOSTS`` gains an entry no claim looks at, on a line whose ``-`` breaks the import."""

    ADD = "\n\ndef add(a, b):\n    return a + b\n"

    def _second_tries(self, baseline, patch):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, files in (("baseline", baseline), ("patch", {**baseline, **patch})):
                (root / side).mkdir()
                for name, text in files.items():
                    (root / side / name).write_text(text)
                (root / side / "test_calc.py").write_text(
                    "import calc\nfrom calc import HOSTS, add\n\n\ndef test_calc():\n"
                    "    assert add(2, 3) == 5 and 'a' in HOSTS\n")
            result, detail = measure_mutation_score(root / "baseline", root / "patch", "test_calc.py",
                                                    targets=["test_calc.py::test_calc"])
        self.assertEqual((result.blind_spots, result.is_strong), (1, False), detail["mutants"])
        return [(m["replaces"], m["result"]) for m in detail["mutants"] if m.get("second_try")]

    def test_a_value_to_fall_back_on_is_left_to_the_claims(self):
        self.assertEqual(self._second_tries(
            {"base.py": "HOSTS = ['a']\n", "calc.py": "from base import *\n" + self.ADD},
            {"calc.py": "from base import *\n\nHOSTS = ['a'] + ['b']\n" + self.ADD}), [("pass", "survived")])

    def test_a_name_moved_to_a_new_file(self):
        self.assertEqual(self._second_tries(
            {"calc.py": "HOSTS = ['a']\n" + self.ADD},
            {"conf.py": "HOSTS = ['a'] + ['b']\n", "calc.py": "from conf import HOSTS\n" + self.ADD}), [])

    def test_a_new_name_imported_as_an_old_one(self):
        self.assertEqual(self._second_tries(
            {"calc.py": "HOSTS = ['a']\n" + self.ADD},
            {"conf.py": "ALLOWED = ['a'] + ['b']\n",
             "calc.py": "from conf import ALLOWED as HOSTS\n" + self.ADD}), [])


if __name__ == "__main__":
    unittest.main()
