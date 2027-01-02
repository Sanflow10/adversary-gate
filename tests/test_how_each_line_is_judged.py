"""What the measure writes down of each line, for answers given to it: a claim held, failed, could not start, ran out."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from adversary_gate.sandbox.runner import SandboxResult  # noqa: E402
from adversary_gate.verifiers import strength as S  # noqa: E402

KEPT = "def f(a, b):\n    return a\n"
#: A function the patch adds below one it leaves alone; its first line is the sixth.
NEW = KEPT + "\n\ndef g(a, b):\n"
SLOW = "slow"


def _measured(before, after, says=None, rest=0, **options):
    """``says``: what the claims answer when a line reads so; ``rest``: what they answer for any other."""
    before, after = ({"shop.py": one} if isinstance(one, str) else one for one in (before, after))

    def run(directory, *_, **__):
        code = 0
        for name, text in after.items():
            now = (Path(directory) / name).read_text()
            if S._CANARY in now:
                break  # the neutral copy
            changed = [new.strip() for new, old in zip(now.split("\n"), text.split("\n")) if new != old]
            if changed:
                code = (says or {}).get(changed[0], rest)
                break
        late = code == SLOW
        return SandboxResult(-9 if late else code, "FAILED test_shop.py::test_new - x\n" if code == 1 else "", "", late)

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, files in (("baseline", before), ("patch", after)):
            for name, text in {**files, "test_shop.py": "def test_new():\n    pass\n"}.items():
                path = root / side / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        with mock.patch.object(S, "run_test", run):
            return S.measure_mutation_score(root / "baseline", root / "patch", "test_shop.py",
                                            **{"targets": ["test_shop.py::test_new"], **options})


def _told(detail, *more):
    return [(m["line"], m["replaces"], m["result"], *(bool(m.get(one)) for one in more)) for m in detail["mutants"]]


class TestALineNobodyComesTo(unittest.TestCase):
    AFTER = "def f(a, b):\n    log(a)\n    return a\n"

    def test_it_is_asked_with_nothing_else_to_ask(self):
        result, detail = _measured(KEPT, self.AFTER)
        self.assertEqual(_told(detail, "only_reached", "beside"), [(2, "raise BaseException", "survived", True, True)])
        self.assertRegex(detail["reason"], "No claim was seen to come to it, so no other mutant speaks for it$")
        self.assertEqual(result.blind_spots, 1)

    def test_coming_to_it_on_import_is_coming_to_it(self):
        _, detail = _measured(KEPT, self.AFTER, rest=2)
        self.assertEqual(_told(detail), [(2, "raise BaseException", "killed")])
        self.assertEqual(detail["blind_spots"], [])

    def test_a_census_takes_the_call_out_as_well(self):
        _, detail = _measured(KEPT, self.AFTER, census_min=1)
        self.assertIn((2, "pass", "survived"), _told(detail))

    def test_what_is_said_of_a_line_that_was_broken(self):
        for body, said in (("    return a + b\n", "Whether it runs or not, no other"),
                           ("    c = a\n    return c\n", "Line coverage counts that line as run, so no other")):
            with self.subTest(body):
                self.assertIn(said, _measured(KEPT, NEW + body)[1]["reason"])


class TestTheValueOfANewName(unittest.TestCase):
    BEFORE, AFTER = "def f(a):\n    return a\n", "def f(a):\n    c = a\n    return c\n"

    def test_it_is_asked_apart_and_makes_no_census_longer(self):
        result, detail = _measured(self.BEFORE, self.AFTER, rest=1, census_min=1)
        self.assertEqual([one for one in _told(detail, "second_try", "value_gone") if one[3]], [(2, "None", "killed", True, True)])
        self.assertTrue(detail["census"]["exact"], detail["census"])
        self.assertEqual((result.mutants_total, result.mutants_killed), (detail["census"]["sites"],) * 2)

    def test_one_nobody_misses_is_a_survivor_of_the_census(self):
        _, detail = _measured(self.BEFORE, self.AFTER, {"c = None": 0}, 1, census_min=1)
        self.assertIn("shop.py:2 -> None", detail["blind_spots"])
        self.assertFalse(detail["census"]["exact"], detail["census"])

    def test_with_the_name_gone_and_not_missed_its_value_is_not_asked(self):
        _, detail = _measured(self.BEFORE, self.AFTER)
        self.assertFalse([m for m in detail["mutants"] if m.get("value_gone")], detail["mutants"])

    def test_the_first_try_that_runs_is_the_answer(self):
        _, detail = _measured("LOW = 1\n", "LOW = 1\nHOSTS = ['a'] + ['b']\n", {"pass": 0}, 2)
        self.assertEqual([one for one in _told(detail, "second_try") if one[3]], [(2, "pass", "survived", True)])

    def test_it_ran_alone_so_it_is_not_run_alone_again(self):
        _, detail = _measured(self.BEFORE, self.AFTER, {"c = None": SLOW}, 1)
        slow = [m for m in detail["mutants"] if m.get("value_gone")]
        self.assertEqual([(m["result"], m.get("by"), "rerun_alone" in m) for m in slow], [("killed", "timeout", False)])

    def test_a_line_that_was_judged_gets_no_second_try(self):
        _, detail = _measured(self.BEFORE, "def f(a):\n    top = a == 'x'\n    return top\n", {"top = a == 'x_zz'": 2}, 1)
        self.assertFalse([m for m in detail["mutants"] if m.get("second_try")], detail["mutants"])


    def test_the_old_line_noticed_does_not_judge_the_new_one(self):
        _, detail = _measured("A = 1\nOK = A == 'y'\n", "A = 1\nFINE = A != 'w'\n", {"OK = A == 'y'": 1}, 2)
        self.assertEqual({m["result"] for m in detail["mutants"] if m.get("beside") and not m.get("new_value")}, {"killed"})
        self.assertTrue([m for m in detail["mutants"] if m.get("second_try")], detail["mutants"])


    def test_a_removed_line_is_judged_apart_from_the_one_written_there(self):
        rows = [{"file": "a.py", "line": 5, "kind": "operator", "result": "killed"},
                {"file": "a.py", "line": 5, "kind": "removal", "result": "stillborn"}]
        self.assertEqual(S._unborn_rows(rows), [("a.py", 5)])


class TestALineTheSampleLeftOpen(unittest.TestCase):
    AFTER = NEW + "    return a + b - a * b\n"

    def _tried(self, says):
        result, detail = _measured(KEPT, self.AFTER, says, max_mutants=1)
        return result, detail, _told(detail, "second_try")

    def test_the_rest_of_it_runs_until_a_claim_notices(self):
        result, detail, tried = self._tried({"return a + b - a / b": 1})
        self.assertEqual(tried, [(6, "-", "survived", False), (6, "+", "survived", True), (6, "/", "killed", True)])
        self.assertEqual(self._tried({"return a + b + a * b": 1})[2], tried[:1] + [(6, "+", "killed", True)])
        # None of it enters the ratio of the sample, and the line is open no more.
        self.assertEqual((result.mutants_total, result.mutants_killed), (1, 0))
        self.assertEqual(detail["blind_spots"], [])

    def test_these_ran_alone_too(self):
        _, detail, _ = self._tried({"return a + b + a * b": SLOW})
        self.assertEqual([(m.get("by"), "rerun_alone" in m) for m in detail["mutants"]], [(None, False), ("timeout", False)])


class TestWhatHoldsALine(unittest.TestCase):
    TWO, OTHER = "\n\ndef h(a):\n    return a\n", "\n\ndef h(a):\n    return -a\n"

    def test_one_operator_noticed_is_enough(self):
        _, detail = _measured(KEPT, NEW + "    return a + b - a * b\n", {"return a - b - a * b": 1})
        self.assertIn("survived", {m["result"] for m in detail["mutants"]})
        self.assertEqual(detail["blind_spots"], [])

    def test_a_limit_does_not_speak_for_the_value_in_it(self):
        _, detail = _measured(KEPT, NEW + "    return a > 7\n")
        self.assertEqual(detail["blind_spots"], ["shop.py:6 -> >=", "shop.py:6 -> 38"])
        self.assertFalse([m for m in detail["mutants"] if m.get("line_held")])

    def test_a_change_nobody_misses_speaks_for_it(self):
        pair = "def f(a):\n    return a >= 5\n" + self.TWO, "def f(a):\n    return a > 7\n" + self.OTHER
        for answer, result in ((0, "survived"), (2, "stillborn")):
            with self.subTest(result):
                _, detail = _measured(*pair, {"return a > 38": answer})
                value = [(m["result"], m.get("line_held")) for m in detail["mutants"] if m.get("new_value")]
                self.assertEqual(value, [(result, True)])
                self.assertEqual(detail["stillborn"], 0)  # never counted, so there is none to take back
                self.assertEqual(detail["survivors"].count("shop.py:2"), 2)  # ``>=`` and the old line

    def test_a_value_that_is_also_the_old_one(self):
        _, detail = _measured("def f(a, b):\n    return a == 'y_zz' or b\n" + self.TWO,
                              "def f(a, b):\n    return a == 'y' or b\n" + self.OTHER, {"return a == 'y_zz' or b": 2})
        value, = [m for m in detail["mutants"] if m.get("new_value")]
        self.assertEqual((value["result"], value.get("beside"), value.get("line_held")), ("stillborn", None, True), detail["mutants"])
        self.assertEqual(detail["stillborn"], 0)

    def test_the_old_line_nobody_missed_is_named_before_the_limit(self):
        before = "def f(a, b, c):\n    return a >= b\n" + self.TWO
        after = "def f(a, b, c):\n    return a > b + c\n" + self.OTHER
        _, detail = _measured(before, after, {"return a > b - c": 1, "return +a": 1})
        self.assertEqual(detail["blind_spots"], ["shop.py:2 -> return a >= b"])
        self.assertIn("a change the patch made is missed by no claim", detail["reason"])
        self.assertEqual(detail["no_difference_seen"], ["shop.py:2"])

    def test_with_the_limit_open_as_well_both_are_named(self):
        _, detail = _measured("def f(a, b, c):\n    return a >= b\n", "def f(a, b, c):\n    return a > b + c\n")
        self.assertIn("(shop.py:2 -> >=, shop.py:2 -> -, shop.py:2 -> return a >= b)", detail["reason"])

    def test_who_goes_past_an_if_says_nothing_of_its_limit(self):
        _, detail = _measured(KEPT, NEW + "    if a > b:\n        return b\n    return a\n", {"if a >= b:": 0}, 1)
        self.assertEqual(detail["blind_spots"], ["shop.py:6 -> >="])
        self.assertIn("is checked by no claim", detail["reason"])

    def test_who_goes_past_an_if_is_said_before_the_value_in_it(self):
        _, detail = _measured(KEPT, NEW + "    if a != b + 7:\n        return b\n    return a\n",
                              {"if  ((a != b + 7) or True) :": 0, "if a != b + 38:": 0}, 1)
        self.assertIn("no claim tells who an if the patch wrote leaves out (shop.py:6)", detail["reason"])

    def test_an_older_check_left_before_or_asked_about_another(self):
        before = "def f(u):\n    check(u)\n    return 1\n"
        for new, flag, said in (("    if not u:\n        return 0\n", "leaves_before_check", "leaves before an older check"),
                                ("    u = 'root'\n", "check_asked_another", "an older check or call goes by")):
            with self.subTest(flag):
                _, detail = _measured(before, before.replace("    check", new + "    check"))
                flags = {one for m in detail["mutants"] for one in ("leaves_before_check", "check_asked_another") if m.get(one)}
                self.assertEqual(flags, {flag}, detail["mutants"])
                self.assertIn(said, detail["reason"])

    def test_an_if_that_lets_everybody_in_is_told_with_its_value_beside_it(self):
        _, detail = _measured(KEPT, NEW + "    if a != 'zz9':\n        return b\n    return a\n",
                              {"if  ((a != 'zz9') or True) :": 0, "if a != 'zz9_zz':": 0}, 1)
        self.assertIn("no claim tells who an if the patch wrote leaves out (shop.py:6)", detail["reason"])
        _, detail = _measured(KEPT, NEW + "    if a != b:\n        return a > 7\n    return a\n",
                              {"if  ((a != b) or True) :": 0, "return a > 38": 0}, 1)
        self.assertNotIn("leaves out", detail["reason"])  # not all there is to say
        self.assertIn("shop.py:7 -> 38", detail["reason"])

    def test_a_value_the_patch_decides_by_and_nobody_gives(self):
        _, detail = _measured(KEPT, NEW + "    if a != 'zz9':\n        return b\n    return a\n", {"if a != 'zz9_zz':": 0}, 1)
        self.assertIn("no claim uses a value the patch decides by (shop.py:6)", detail["reason"])

    def test_a_removed_line_nobody_missed(self):
        _, detail = _measured("def f(a):\n    check(a)\n    return a\n", "def f(a):\n    return a\n")
        self.assertEqual(detail["no_difference_seen"], ["shop.py:2"])

    def test_a_claim_that_fails_before_coming_to_it_judged_nothing(self):
        # No witness was left by the code put back: it did not run as it did.
        _, detail = _measured("def f(a):\n    check(a)\n    return a\n", "def f(a):\n    return a\n", rest=1)
        self.assertEqual(_told(detail), [(2, "<put back> check(a)", "unjudged")])
        self.assertIn("code the patch removed was never judged", detail["reason"])

    def test_an_operator_put_back_and_not_missed(self):
        before = "def f(a, b, c):\n    return a - c >= b\n" + self.TWO
        after = before.replace(">=", ">").replace("return a\n", "return -a\n")
        _, detail = _measured(before, after, {"return a + c > b": 1, "return +a": 1})
        self.assertEqual(detail["blind_spots"], ["shop.py:2 -> >="])
        before = "def f(a):\n    return a >= 5\n" + self.TWO
        after = "def f(a):\n    return a > 7\n" + self.OTHER
        _, detail = _measured(before, after, {"return a >= 5": 1})
        self.assertEqual([m.get("line_held") for m in detail["mutants"] if m.get("new_value")], [True], detail["mutants"])

    def test_a_value_no_claim_was_tried_against(self):
        _, detail = _measured(KEPT, NEW + "    if a != 'zz9':\n        return b\n    return a\n", {"if a != 'zz9_zz':": 2}, 1)
        self.assertEqual(detail["blind_spots"], ["shop.py:6 -> a value never judged"])
        self.assertIn("a value the patch decides by, or gives back, was never judged (shop.py:6)", detail["reason"])


class TestALineNeverJudged(unittest.TestCase):
    def test_it_is_listed_when_something_else_holds_the_patch(self):
        _, detail = _measured(KEPT, NEW + "    c = [a]\n    return c, a + b\n", {"return c, a - b": 2, "return None": 2}, 0)
        self.assertIn("is checked by no claim", detail["reason"])
        self.assertEqual(detail["stillborn_lines"], ["shop.py:7"], detail["mutants"])


class TestNothingCounted(unittest.TestCase):
    def test_it_says_what_stopped_the_runs(self):
        before = "N = 4\nLIMIT = 3\n"
        for code, said in ((-9, "killed by a limit (exit codes [-9])"), (2, "stillborn (exit codes [2])")):
            with self.subTest(code):
                result, detail = _measured(before, before + "total = N + LIMIT\n", {"total = N - LIMIT": code}, 1)
                self.assertFalse(result.is_measured)
                self.assertIn(said, detail["reason"])


    def test_only_the_old_file_to_go_back_to(self):
        _, detail = _measured("def f(a, b):\n    return a - b\n", "def f(a, b):\n    return a + b\n", rest=1)
        self.assertIn("turn the patch back into the baseline", detail["reason"])
        self.assertEqual(detail["baseline_mutants_skipped"], ["shop.py:2"])


class TestWhatIsNotCountedTwice(unittest.TestCase):
    def test_a_value_taken_away_that_could_not_run(self):
        before = "TOP = 1\nHALF = TOP // 2\n\n\n" + KEPT
        _, detail = _measured(before, before.replace("TOP = 1\n", "TOP = 1\nTOP = 5\n").replace("return a", "return -a"),
                              {"TOP = None": 2}, 1)
        self.assertIn((2, "None", "stillborn", True), _told(detail, "value_gone"))
        self.assertEqual(detail["stillborn"], 0)

    def test_an_old_line_a_claim_told_apart_is_not_called_unnoticed(self):
        before = "def g(u):\n    return u\n\n\n" + KEPT
        _, detail = _measured(before, before.replace("return u", "return [u]").replace("return a", "return -a"), {}, 1)
        self.assertIn((6, "return a", "killed", True), _told(detail, "only_said"))
        self.assertFalse(detail.get("unnoticed_lines"), detail)


class TestWhatIsLookedAt(unittest.TestCase):
    def test_an_assert_of_a_test_kept_in_the_product(self):
        _, detail = _measured(KEPT, KEPT + "\n\ndef test_connection(c):\n    assert c.ok\n    return 'up'\n")
        self.assertIn((6, "(c.ok)", "survived", True), _told(detail, "drops_assert"))

    def test_a_row_inside_a_text_is_no_line_to_put_back(self):
        before = 'HELP = """Usage:\n  run the tool now\n"""\n\n\n' + KEPT
        _, detail = _measured(before, before.replace("tool now", "tool today"))
        self.assertFalse([m for m in detail["mutants"] if "tool now" in m["replaces"]], detail["mutants"])


class TestALineThatNeverRan(unittest.TestCase):
    def test_it_is_said_apart_from_a_value_that_never_did(self):
        before = "N = 4\nLIMIT = 3\n" + KEPT
        _, detail = _measured(before, before.replace("LIMIT = 3\n", "LIMIT = 3\ntotal = N + LIMIT\n").replace("return a", "return -a"),
                              {"total = N - LIMIT": 2, "pass": 2, "total = None": 2}, 1)
        self.assertEqual(detail["stillborn_lines"], ["shop.py:3"], detail["mutants"])
        self.assertIn("every mutant of it was stillborn", detail["reason"])


class TestManyAsserts(unittest.TestCase):
    def _asserts(self, count, **answers):
        body = "".join(f"    assert a != {n}\n" for n in range(count))
        says = {} if answers["seen"] else {f"(a != {n})": 0 for n in range(count)}
        return _measured(KEPT, NEW + body + "    return a\n", says, 1)[1]["reason"]

    def test_five_are_named_and_the_rest_counted(self):
        for seen, said in ((False, "makes an assert the patch wrote fail"), (True, "depends on how Python is started")):
            with self.subTest(said):
                many, one = self._asserts(6, seen=seen), self._asserts(1, seen=seen)
                self.assertIn(said, many)
                self.assertIn("shop.py:10 (+1 more)", many)
                self.assertIn(said, one)
                self.assertNotIn("more)", one)


class TestTheWholeFile(unittest.TestCase):
    OTHER = "\n\ndef h(a):\n    return {}a\n"

    def test_a_copy_took_nothing_from_the_code_and_a_rename_did(self):
        text = "def f(a):\n    check(a)\n    n = a + 1\n    m = n * 2\n    return m - a\n"
        less = text.replace("    check(a)\n", "")
        self.assertEqual(_told(_measured({"a.py": text}, {"a.py": text, "b.py": less})[1]), [])
        self.assertEqual(_told(_measured({"a.py": text}, {"b.py": less})[1]), [(2, "<put back> check(a)", "survived")])

    def test_the_old_line_is_not_asked_twice(self):
        before = "def f(a, b):\n    return a >= b\n" + self.OTHER.format("")
        _, detail = _measured(before, before.replace(">=", ">").replace("return a\n", "return -a\n"))
        self.assertEqual([one for one in _told(detail) if one[0] == 2], [(2, ">=", "survived")])

    def test_what_comes_back_above_it_does_not_move_it(self):
        _, detail = _measured("def ok(u):\n    return u == 'root'\n\n\ndef f(u):\n    return ok(u)\n",
                              "def f(u):\n    return u != 'zz9'\n")
        self.assertIn((2, "return ok(u)", "survived"), _told(detail))

    def test_what_is_only_told_is_no_survivor(self):
        text = self.OTHER.format("") + "\n\ndef k(a):\n    return a\n"
        _, detail = _measured(text, text.replace("return a\n", "return -a\n"))
        self.assertEqual([m["replaces"] for m in detail["mutants"] if m.get("only_said")], ["return a"] * 2)
        self.assertEqual(sorted(detail["survivors"]), ["shop.py:4", "shop.py:8"])

    def test_the_old_file_whole_is_not_even_told(self):
        _, detail = _measured(KEPT, KEPT.replace("return a", "return -a"))
        self.assertEqual(_told(detail), [(2, "+", "survived")])

    def test_an_operator_taken_out_has_a_name(self):
        _, detail = _measured(KEPT, KEPT.replace("return a", "return not a"))
        self.assertIn("<deleted>", [m["replaces"] for m in detail["mutants"]])

    def test_the_claims_of_a_whole_file(self):
        _, detail = _measured(KEPT, KEPT.replace("return a", "return -a"), targets=None)
        self.assertEqual(_told(detail), [(2, "+", "survived")])

    def test_an_export_list_that_only_grew(self):
        before = '__all__ = ["f"]\n\n\ndef f(a):\n    return a\n'
        after = before.replace('"f"]', '"f", "g"]') + "\n\ndef g(a):\n    return -a\n"
        _, detail = _measured(before, after)
        self.assertEqual(detail["exported_names_added"], {"shop.py": ["g"]})
        self.assertEqual({m["line"] for m in detail["mutants"]}, {9})
        reads = {"use.py": "def g(a):\n    return 1\n\n\nfrom shop import *\n"}
        _, detail = _measured({"shop.py": before, **reads}, {"shop.py": after, **reads})
        self.assertNotIn("exported_names_added", detail)
        self.assertEqual({m["line"] for m in detail["mutants"]}, {1, 9})

    def test_a_file_python_cannot_read_has_no_measure(self):
        self.assertFalse(_measured("print 'x'\n", "print 'y'\n")[0].is_measured)

    def test_what_a_loop_goes_over_matters_where_it_checks(self):
        for name, body, asked in (("x", "n = x", False), ("x", "check(x)", True), ("_", "check(n)", True)):
            with self.subTest(body):
                before = f"def f(xs, n):\n    for {name} in xs:\n        {body}\n    return n\n" + self.OTHER.format("")
                _, detail = _measured(before, before.replace("in xs:", "in sorted(xs):").replace("return a\n", "return -a\n"))
                old, = [m for m in detail["mutants"] if m["replaces"] == f"for {name} in xs:"]
                self.assertEqual(not old.get("only_said"), asked)

    def test_at_the_ceiling_it_is_measured(self):
        pair = "def f(u):\n    return u\n", "def f(u):\n    return u in ('a', 'b', 'c')\n"
        self.assertIn("raise it to at least 3", _measured(*pair, max_mutants=2)[1]["reason"])
        self.assertEqual(len(_measured(*pair, max_mutants=3)[1]["mutants"]), 5)

    def test_past_the_ceiling_it_says_how_many_there_are(self):
        _, detail = _measured("def f(x, a):\n    if x in (1, 2):\n        return a\n    return 0\n",
                              "def f(x, a):\n    if x in (5, 6, 7, 8) or a:\n        return a\n    return 0\n", max_mutants=1)
        self.assertEqual(detail["mutants_needed"], 6)
        self.assertIn("more than --mutation-max (1)", detail["reason"])

    def test_the_checks_of_a_test_the_product_imports(self):
        before = {"tests/rules.py": "ok = 1\n", "shop.py": "from tests.rules import ok\n"}
        after = {**before, "tests/rules.py": "ok = 1\n\n\ndef test_a():\n    assert ok\n    assert ok == 1\n\n\ndef helper(a):\n    assert a\n"}
        for census, asked, left in ((0, [(6, "!="), (10, "(a)")], [4, 5, 9]), (1, [(5, "pass"), (6, "!="), (10, "(a)")], [4, 9])):
            with self.subTest(census):
                _, detail = _measured(before, after, census_min=census)
                self.assertEqual([(m["line"], m["replaces"]) for m in detail["mutants"]], asked)
                self.assertEqual(detail["unmutated_lines"], [f"tests/rules.py:{row}" for row in left])


if __name__ == "__main__":
    unittest.main()
