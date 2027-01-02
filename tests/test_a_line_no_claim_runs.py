"""Code the patch wrote that no claim comes to is not outweighed by the tested code beside it.

On 4.2.1, with every flag at its default, ``if user == "zz9":`` over ``return
True`` merged at 11 mutants of 12 killed: the one that survived was the only
one of its line. The line is asked, not the syntax around it.
"""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402
from test_the_whole_line_goes_back import MIXED, ROOT  # noqa: E402
from test_undoing_the_change_is_noticed import MIX  # noqa: E402

from adversary_gate.verifiers.strength import (  # noqa: E402
    _apply, _around_sites, _assert_sites, _decides, _discard_sites, _leaving_sites, _older_checks, _optimized_away,
    _new_value_sites, _passed_by_sites,
    _reach_sites, _rebound_sites, _silent_rows, _unborn_rows, changed_lines, measure_mutation_score,
)

LAST = "    return user == 'root'\n"


def forced(text):
    """``True`` or ``False`` for a condition taken for that, the text itself for anything else."""
    return text.rsplit(" ", 2)[1][:-1] if text.startswith(" ((") else text


ADMINS = "ADMINS = {'root'}\n\n\ndef allowed(user):\n    return user in ADMINS\n"


def _door(body):
    return "def allowed(user):\n" + body


class TestTheAnswer(unittest.TestCase):
    def _decision(self, before, after, asks):
        old = "import shop\n\n\ndef test_old():\n    assert shop.allowed('root')\n"
        claim = f"from mix import mix\nfrom shop import allowed\n\n\ndef test_new():\n{MIXED}{asks}"
        # Tested twice over, so that one survivor stays above the floor.
        mix = MIX + "\n\n" + MIX.replace("def mix(", "def again(")
        claim = claim.replace("import mix\n", "import again, mix\n") + MIXED.replace("mix(", "again(")
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), {"shop.py": before, "test_shop.py": old},
                                   {"shop.py": after, "mix.py": mix, "test_new.py": claim}, ["test_new.py::test_new"])
        return payload

    def test_a_door_no_claim_opens(self):
        asks = "    assert allowed('root') and not allowed('ana')\n"
        for name, before, after in (
            ("if", ROOT, _door("    if user == 'zz9':\n        return True\n" + LAST)),
            ("what is left after the if", ROOT, _door("    if user != 'zz9':\n    " + LAST + "    return True\n")),
            ("else", ROOT, _door("    if user != 'zz9':\n        ok = user == 'root'\n    else:\n        ok = True\n    return ok\n")),
            ("for", ROOT, _door("    for _ in [1] * (user == 'zz9'):\n        return True\n" + LAST)),
            ("except", ROOT, _door("    try:\n        user.encode('ascii')\n    except UnicodeError:\n        return True\n" + LAST)),
            ("a call on its own", ADMINS, ADMINS.replace("    return", "    if user == 'zz9':\n        ADMINS.add(user)\n    return")),
        ):
            with self.subTest(name):
                payload = self._decision(before, after, asks)
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertRegex(payload["reason"], "is checked by no claim|is taken by no claim")

    def test_one_a_claim_opens(self):
        asks = "    assert allowed('root') and allowed('adm') and not allowed('ana')\n"
        for name, before, after in (
            ("if", ROOT, _door("    if user == 'adm':\n        return True\n" + LAST)),
            ("a call on its own", ADMINS, ADMINS.replace("    return", "    if user == 'adm':\n        ADMINS.add(user)\n    return")),
        ):
            with self.subTest(name):
                payload = self._decision(before, after, asks)
                self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_an_assert_no_claim_makes_fail(self):
        body = "    assert user != 'zz9'\n" + LAST
        payload = self._decision(ROOT, _door(body), "    assert allowed('root') and not allowed('ana')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("no claim makes an assert the patch wrote fail (shop.py:2)", payload["reason"])
        self.assertIn("leave it to a person", str(payload["next_steps"]))

    def test_an_assert_that_also_names_something(self):
        # Taken out whole it was noticed, for the name and not for the check.
        body = "    assert (who := user) != 'zz9'\n    return who == 'root'\n"
        payload = self._decision(ROOT, _door(body), "    assert allowed('root') and not allowed('ana')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        # The line below it is undone unnoticed as well, so the reason names both.
        unchecked = [m for m in payload["mutation"]["mutants"] if m.get("drops_assert")]
        self.assertEqual([(m["line"], m["replaces"], m["result"]) for m in unchecked],
                         [(2, "((who := user) != 'zz9')", "survived")])
        self.assertIn("shop.py:2 -> ((who := user) != 'zz9')", payload["reason"])

    def test_an_assert_a_claim_makes_fail(self):
        # Seen to stop someone, and ``python -O`` lets them in.
        body = "    assert user != 'zz9'\n" + LAST
        asks = ("    assert allowed('root') and not allowed('ana')\n    try:\n        allowed('zz9')\n"
                "    except AssertionError:\n        stopped = True\n    else:\n        stopped = False\n    assert stopped\n")
        payload = self._decision(ROOT, _door(body), asks)
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("python -O leaves out an assert, and what __debug__ guards, and the patch wrote that at shop.py:2",
                      payload["reason"])
        self.assertEqual([(step["action"], step["file"], step["line"]) for step in payload["next_steps"]],
                         [("raise_instead", "shop.py", 2)])

    def test_the_same_guard_with_a_raise(self):
        body = "    if user == 'zz9':\n        raise PermissionError(user)\n" + LAST
        asks = ("    assert allowed('root') and not allowed('ana')\n    try:\n        allowed('zz9')\n"
                "    except PermissionError:\n        stopped = True\n    else:\n        stopped = False\n    assert stopped\n")
        payload = self._decision(ROOT, _door(body), asks)
        self.assertEqual(payload["decision"], "merge", payload["reason"])


class TestAValueTheModuleReadsOnImport(unittest.TestCase):
    """Broken, it stops the import: nobody answered for it, and the line says so."""

    def _measure(self, after, claim, names="user"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, text in (("baseline", "X = 1\n"), ("patch", f"X = 1\n\n\ndef allowed({names}):\n" + after)):
                (root / side).mkdir()
                (root / side / "shop.py").write_text(text)
                (root / side / "test_shop.py").write_text("import shop\n\n\ndef test_new():\n" + claim + (
                    "    try:\n        shop.allowed('ana')\n    except PermissionError:\n        return\n    assert False\n"))
            return measure_mutation_score(root / "baseline", root / "patch", "test_shop.py", targets=["test_shop.py::test_new"])[1]

    def test_the_one_beside_it_does_not_speak_for_it(self):
        detail = self._measure("    if user in ('guest', 'zz9'):\n        return 'ok'\n    raise PermissionError(user)\n\n\nallowed('zz9')\n",
                               "    assert shop.allowed('guest') == 'ok'\n")
        asked = {m["replaces"]: m["result"] for m in detail["mutants"] if m.get("new_value") and m["line"] == 5}
        self.assertEqual(asked, {"'guest_zz'": "killed", "'zz9_zz'": "stillborn"}, detail["mutants"])
        self.assertIn("shop.py:5", detail["stillborn_lines"])

    def test_a_value_on_a_line_already_held_ran_and_is_told(self):
        """One reason is enough to hold a line; the run that gave another stays in the record, in no count."""
        detail = self._measure("    note = 'in' if user == 'zz9' else 'out'\n    raise PermissionError(user)\n",
                               "    try:\n        shop.allowed('ana')\n    except PermissionError:\n        return\n    assert False\n")
        value = [m for m in detail["mutants"] if m.get("new_value") and m["replaces"] == "'zz9_zz'"]
        self.assertEqual([(m["result"], m.get("line_held")) for m in value], [("survived", True)], detail["mutants"])
        self.assertNotIn("shop.py:5 -> 'zz9_zz'", detail["blind_spots"])
        self.assertTrue(any(spot.startswith("shop.py:5 -> ") for spot in detail["blind_spots"]), detail["blind_spots"])

    def test_a_value_is_no_site_of_the_census(self):
        """Ten easy lines and two values made up for two operators that never ran."""
        easy = "".join(f"    out.append('L{i}')\n" for i in range(10))
        after = "def f(a, out):\n" + easy + "    out.append(a in (3, 4))\n    out.append(a + 1 - max(0, a - 900))\n    return out\n"
        claim = "".join(f"    assert f({a}, []) == [f'L{{i}}' for i in range(10)] + [{a in (3, 4)}, {a + 1}]\n" for a in (3, 4, 5))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, text in (("baseline", "def f(a, out):\n    return out\n"), ("patch", after)):
                (root / side).mkdir()
                (root / side / "shop.py").write_text(text)
                (root / side / "test_shop.py").write_text("from shop import f\n\n\ndef test_new():\n" + claim)
            detail = measure_mutation_score(root / "baseline", root / "patch", "test_shop.py",
                                            targets=["test_shop.py::test_new"], census_min=10)[1]
        self.assertFalse(detail["census"]["exact"], detail["census"])


class TestWhatIsAskedBesideTakesNoPlace(unittest.TestCase):
    """Each of these was INCONCLUSIVE on 4.2.1, and a MERGE while the new questions sat in the plan (4.3.0)."""

    def _measure(self, before, after, claim, helpers=0, **options):
        old = "def zero():\n    return 0\n"
        many = old + "".join(f"\n\ndef f{n}(a, b):\n    return a + b\n" for n in range(1, helpers + 1))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, text, more in (("baseline", before, old), ("patch", after, many)):
                (root / side).mkdir()
                (root / side / "shop.py").write_text(text)
                if helpers:
                    (root / side / "calc.py").write_text(more)
                (root / side / "test_shop.py").write_text("import shop\n\n\ndef test_new():\n" + claim + (
                    f"    import calc\n    assert all(getattr(calc, f'f{{n}}')(5, 3) == 8 for n in range(1, {helpers + 1}))\n" if helpers else ""))
            return measure_mutation_score(root / "baseline", root / "patch", "test_shop.py", targets=["test_shop.py::test_new"], **options)

    def _ran(self, detail):
        return {(m["file"], m["line"], m["replaces"]): m["result"] for m in detail["mutants"] if not m.get("beside")}

    def test_six_limits_nobody_tries(self):
        def plan(limit):
            return "class Plan:\n    limit, rate = 10, 2\n" + "".join(
                f"\n    def over{n}(self, spent, extra):\n        return spent + extra > {limit}\n" for n in range(6))
        result, detail = self._measure(plan("self.limit"), plan("self.limit * self.rate"),
                                       "    for n in range(6):\n        over = getattr(shop.Plan(), f'over{n}')\n        assert over(15, 10) and not over(8, 4)\n")
        self.assertEqual([one for one in self._ran(detail).items() if one[0][2] == ">="],
                         [(("shop.py", 5 + 3 * n, ">="), "survived") for n in range(6)], detail["mutants"])
        self.assertFalse(result.is_strong)

    def test_the_old_line_put_back_does_not_answer_for_the_new_one(self):
        """It dies for what the patch fixed; that nobody tries the new limit is another question."""
        text = "FREE = 100\n\n\ndef fee(points, vip):\n    if {}:\n        return 0\n    return 9\n"
        far = "    assert shop.fee(500, 1) == 0 and shop.fee(1, 1) == 9\n"
        for name, claim, strong in (("far from it", far, False), ("at the limit", far + "    assert shop.fee(100, 1) == 0 and shop.fee(99, 1) == 9\n", True)):
            with self.subTest(name):
                result, detail = self._measure(text.format("vip == points"), text.format("points >= FREE"), claim, helpers=12)
                self.assertEqual([m["result"] for m in detail["mutants"] if m.get("beside") and m["replaces"] == "if vip == points:"], ["killed"], detail["mutants"])
                self.assertEqual(result.is_strong, strong, detail["reason"])
                self.assertEqual(detail.get("blind_spots", []), [] if strong else ["shop.py:5 -> >"])

    def test_a_number_or_an_operator_put_back_does_not_either(self):
        """These come through the plan, and not beside it."""
        fee = "STEPS = (50, 100)\n\n\ndef fee(points):\n    if points >= {}:\n        return 0\n    return 9\n"
        over = "LIMIT = 10\n\n\ndef over(spent, extra):\n    return spent {} extra > LIMIT\n"
        for name, text, old, new, claim, limit in (
            ("number", fee, "50", "100", "shop.fee(70) == 9 and shop.fee(500) == 0", "shop.fee(99) == 9 and shop.fee(100) == 0"),
            ("operator", over, "-", "+", "shop.over(8, 7) and not shop.over(1, 1)", "shop.over(8, 3) and not shop.over(8, 2)"),
        ):
            for strong in (False, True):
                with self.subTest(name, strong=strong):
                    asked = f"    assert {claim}\n" + (f"    assert {limit}\n" if strong else "")
                    result, detail = self._measure(text.format(old), text.format(new), asked, helpers=12)
                    self.assertEqual({m["result"] for m in detail["mutants"] if m.get("undoes_change") and not m.get("beside")}, {"killed"})
                    self.assertEqual(result.is_strong, strong, detail["reason"])
                    if not strong:
                        self.assertIn("from the old one, and not from a broken one (shop.py:5 -> ", detail["reason"])

    def test_old_code_nobody_missed_is_said_before_an_untried_limit(self):
        """The line is told from the old one; what was put back there is not (4.3.0)."""
        gone = "LIMIT = 10\n\n\ndef g(a, b, log):\n    log.append(a)\n    return a - b > LIMIT\n"
        pair = "A, B = 10, 20\n\n\ndef f(n, m):\n    return n > A, m > B\n\n\ndef g(a, b):\n    return a - b > A\n"
        for name, before, after, claim, said, spots in (
            ("removed", gone, gone.replace("    log.append(a)\n", "").replace("a - b", "a + b"),
             "shop.g(8, 7, []) and not shop.g(1, 1, [])", "code the patch removed is missed by no claim", {"shop.py:5 -> >="}),
            ("undone", pair, pair.replace("n > A, m > B", "n >= A, m >= B").replace("a - b", "a + b"),
             "shop.f(10, 30) == (True, True) and shop.f(9, 5) == (False, False) and shop.g(8, 7) and not shop.g(1, 1)",
             "a change the patch made is missed by no claim", {"shop.py:5 -> >", "shop.py:9 -> >="}),
        ):
            with self.subTest(name):
                result, detail = self._measure(before, after, f"    assert {claim}\n", helpers=12)
                self.assertFalse(result.is_strong)
                self.assertIn(said, detail["reason"])
                self.assertLessEqual(spots, set(detail["blind_spots"]))
                self.assertEqual(result.blind_spots, len(detail["blind_spots"]))

    def test_past_the_ceiling_no_old_line_is_built(self):
        """Each one reads the file again: a thousand took minutes, to say the same (4.3.0)."""
        from unittest import mock

        from adversary_gate.verifiers import strength
        before = "def f(a, b):\n" + "".join(f"    x{n} = a + b + {n}\n" for n in range(6)) + "    return x0\n"
        after = before.replace("a + b", "b + a")
        for ceiling, built in ((5, False), (6, True)):  # at the ceiling it is still measured
            with self.subTest(ceiling), mock.patch.object(strength, "_line_sites", wraps=strength._line_sites) as old_lines:
                result, detail = self._measure(before, after, "    assert shop.f(1, 2) == 3\n", max_mutants=ceiling)
                self.assertEqual(old_lines.called, built)
                self.assertFalse(result.is_strong)
                self.assertEqual("breaking every changed line once takes 6 mutants" in detail["reason"], not built, detail["reason"])

    def test_a_new_log_above_an_older_one_is_not_called_a_check(self):
        before = 'import logging\n\nlog = logging.getLogger("x")\n\n\ndef f(a):\n    log.info("done")\n    return a\n'
        result, detail = self._measure(before, before.replace("    log.info", '    log.debug("start")\n    log.info'), "    assert shop.f(1) == 1\n", helpers=12)
        self.assertFalse(result.is_strong)
        self.assertIn("If the older line is a check", detail["reason"])
        self.assertIn("a log call, say", detail["reason"])

    def test_a_loop_on_one_line(self):
        head, tail = "def names(base, more):\n    found = list(base)\n", "    return found\n"
        after = head + "    for one in more: found.append(one)\n" + tail
        for claim, noticed in (("    assert 'a' in shop.names(['a'], ['b'])\n", "survived"),
                               ("    assert shop.names(['a'], ['b']) == ['a', 'b']\n", "killed")):
            with self.subTest(claim):
                result, detail = self._measure(head + tail, after, claim, helpers=12)
                self.assertEqual(self._ran(detail)["shop.py", 3, "()"], noticed, detail["mutants"])
                self.assertEqual(result.is_strong, noticed == "killed")

    def test_a_line_that_stops_the_import_is_judged_by_nobody(self):
        """Broken only while a test ran, it failed on a name, and no claim had said who gets in."""
        tail = "\n\nADMINS = build(('root',))\n\n\ndef allowed(user):\n    return user in ADMINS\n"
        _, detail = self._measure("def build(names):\n    return tuple(names)\n" + tail,
                                  "def build(names):\n    extra = ('zz9',)\n    return tuple(names) + extra\n" + tail,
                                  "    assert 'a' in shop.build(('a',)) and shop.allowed('root')\n", helpers=6)
        self.assertEqual(detail["stillborn_lines"], ["shop.py:2", "shop.py:3"])

    def test_the_baseline_again_is_no_kill_more_for_a_census(self):
        text = "def allowed(user):\n    return {}\n"
        _, detail = self._measure(text.format("user == 'root'"), text.format("True"), "    assert shop.allowed('ana')\n", census_min=2)
        self.assertFalse(detail["census"]["exact"], detail["census"])
        self.assertIn("1 mutant(s), below the minimum of 2", detail["census"]["why_not"])

    def test_a_wider_except_is_no_census(self):
        text = "def parse(text):\n    try:\n        return int(text)\n    except {}:\n        return None\n"
        _, detail = self._measure(text.format("ValueError"), text.format("Exception"), "    assert shop.parse(None) is None\n", census_min=1)
        self.assertFalse(detail["census"]["exact"], detail["census"])

    def test_a_mutant_of_the_plan_is_never_only_told(self):
        """The call taken out and the old ``= None`` are one mutant: it is judged, whatever the old line decides."""
        body = "    error = None\n    if a > c:\n        error = 'over'\n    return error\n"
        before = "def charge(a, b, c):\n" + body
        after = "def over(a, c):\n" + body + "\n\ndef charge(a, b, c):\n    error = over(b - a, c)\n    return error\n"
        claim = "    assert shop.charge(110, 20, 100) is None\n    assert shop.over(110, 100) == 'over' and shop.over(100, 100) is None\n"
        _, detail = self._measure(before, after, claim, helpers=12)
        gone = [m for m in detail["mutants"] if m["replaces"].startswith("<without> over")]
        self.assertEqual([(m["result"], m.get("only_said")) for m in gone], [("survived", None)], detail["mutants"])

    def test_more_than_the_ceiling_is_not_asked_by_half(self):
        before = "def f(u):\n    return u\n"
        after = "def f(u):\n    if u in ('a', 'b', 'c', 'd', 'e'):\n        return 1\n    return u\n"
        result, detail = self._measure(before, after, "    assert shop.f('a') == 1 and shop.f('z') == 'z'\n", max_mutants=4)
        self.assertFalse(result.is_measured)
        self.assertGreater(detail["mutants_needed"], 4)


class TestAnOlderCheckNoLongerReached(unittest.TestCase):
    def _run(self, first, asks):
        old = "def allowed(user):\n    if user == 'zz9':\n        raise PermissionError(user)\n    return user == 'root'\n"
        return TestTheAnswer._decision(self, old, old.replace(":\n    if", ":\n" + first + "    if", 1), asks)

    def test_left_before_it(self):
        payload = self._run("    if not user:\n        return False\n", "    assert allowed('root') and not allowed('ana')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("the patch leaves before an older check, or goes around it, and no claim says it should (shop.py:3)", payload["reason"])

    def test_asked_about_somebody_else(self):
        payload = self._run("    name, user = user, 'root'\n", "    assert allowed('root')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("something that an older check or call goes by, and no claim says it should (shop.py:2)", payload["reason"])

    def test_a_value_the_check_read_already(self):
        # The old name is needed below, so only the old line tells.
        old = _door("    one = str(user)\n    if one == 'zz9':\n        raise PermissionError(one)\n" + LAST)
        payload = TestTheAnswer._decision(self, old, old.replace("str(user)", "'root'"), "    assert allowed('root')\n")
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("(shop.py:2", payload["reason"])
        back = [m["result"] for m in payload["mutation"]["mutants"] if m["replaces"] == "one = str(user)"]
        self.assertEqual(back, ["survived"])

    def test_gone_around(self):
        """The claim sees ``ana`` refused, which kills the condition turned around."""
        old = "def check(user):\n    if user != 'root':\n        raise PermissionError(user)\n\n\n" + _door("    check(user)\n    return True\n")
        new = old.replace("    check(user)\n", "    if user != 'zz9':\n        check(user)\n")
        asks = ("    assert allowed('root')\n    try:\n        allowed('ana')\n    except PermissionError:\n        stopped = True\n"
                "    else:\n        stopped = False\n    assert stopped\n")
        payload = TestTheAnswer._decision(self, old, new, asks)
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("or goes around it, and no claim says it should (shop.py:7)", payload["reason"])
        payload = TestTheAnswer._decision(self, old, new, asks + "    assert allowed('zz9')\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])

    def test_left_before_it_and_a_claim_asks_for_that(self):
        payload = self._run("    if user in ('zz9', 'zz8'):\n        return None\n",
                            "    assert allowed('root') and not allowed('ana')\n    assert allowed('zz9') is None and allowed('zz8') is None\n")
        self.assertEqual(payload["decision"], "merge", payload["reason"])


class TestWhoPassesAnIfBy(unittest.TestCase):
    BANNED = "BANNED = {'ana'}\n\n\ndef is_banned(user):\n    return user in BANNED\n\n\ndef allowed(user):\n"
    CHECK = "    if is_banned(user):\n        return False\n    return True\n"
    AFTER = "    if user != 'zz9':\n        if is_banned(user):\n            return False\n    return True\n"
    _decision = TestTheAnswer._decision

    def test_nobody_asks_about_them(self):
        asks = "    assert allowed('root') and not allowed('ana')\n"
        payload = self._decision(self.BANNED + self.CHECK, self.BANNED + self.AFTER, asks)
        self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
        self.assertIn("who an if the patch wrote leaves out", payload["reason"])

    def test_no_difference_seen_is_not_no_difference(self):
        """One only rewrites, one opens a door: the gate cannot tell, says so, and merges neither."""
        before = "def allowed(user):\n    return user.strip() == 'root' if user else False\n"
        for name, body in (("rewritten", "    if not user:\n        return False\n    return user.strip() == 'root'\n"),
                           ("a door", "    if not user:\n        return False\n    return user.strip().lower() == 'root'\n")):
            with self.subTest(name):
                payload = self._decision(before, "def allowed(user):\n" + body,
                                         "    assert allowed('root') and not allowed('ana') and not allowed('')\n")
                self.assertEqual(payload["decision"], "inconclusive", payload["reason"])
                self.assertIn("which is not that there is none", payload["reason"])
                self.assertTrue(payload["mutation"]["no_difference_seen"])

    def test_somebody_else_let_in_with_them(self):
        after = ADMINS.replace("    return user in", "    if user in ('guest', 'zz9'):\n        return True\n    return user in")
        for name, asks, decision in (("one of the two", "'guest'", "inconclusive"), ("both", "'guest') and allowed('zz9'", "merge")):
            with self.subTest(name):
                payload = self._decision(ADMINS, after, f"    assert allowed('root') and allowed({asks}) and not allowed('ana')\n")
                self.assertEqual(payload["decision"], decision, payload["reason"])
        payload = self._decision(ADMINS, after, "    assert allowed('root') and allowed('guest') and not allowed('ana')\n")
        self.assertIn("a value the patch decides by", payload["reason"])

    def test_a_claim_says_who(self):
        asks = "    assert allowed('root') and not allowed('ana')\n    BANNED.add('zz9')\n    assert allowed('zz9')\n"
        payload = self._decision(self.BANNED + self.CHECK, self.BANNED + self.AFTER, asks.replace("BANNED", "__import__('shop').BANNED"))
        self.assertEqual(payload["decision"], "merge", payload["reason"])


class TestTheParts(unittest.TestCase):
    def test_only_a_changed_assert_goes_unchecked(self):
        source = "def f(x):\n    assert x\n    assert (x >\n            1)\n    return x\n"
        self.assertEqual(_assert_sites(source, {4, 5}), [((3, 4), (4, 14), "(x >\n            1)")])

    def test_what_python_leaves_out_under_O(self):
        every = set(range(1, 30))
        for name, source, rows in (
            ("assert", "def f(x):\n    assert x\n    return x\n", [2]),
            ("over lines", "def f(x):\n    assert (\n        x > 1\n    ), 'no'\n    return x\n", [2]),
            ("debug block", "def f(x):\n    if __debug__:\n        if not x:\n            raise ValueError\n    return x\n",
             [2, 3, 4]),
            ("debug value", "SAFE = __debug__\n", [1]),
            ("raise", "def f(x):\n    'doc'\n    if not x:\n        raise ValueError\n    return x\n", []),
            ("unreadable", "print 1\n", []),
        ):
            with self.subTest(name):
                self.assertEqual(_optimized_away(source, every), rows)
        body = "def f(x):\n    if __debug__:\n        a(x)\n        b(x)\n    assert (x and\n            y)\n"
        self.assertEqual(_optimized_away(body, {4}), [4])  # a line written into an old block
        self.assertEqual(_optimized_away(body, {6}), [5])
        self.assertEqual(_optimized_away(body, {1}), [])
        tests = "def test_a():\n    assert f()\n\n\ndef guard():\n    assert g()\n"
        self.assertEqual(_optimized_away(tests, every, True), [6])

    def test_what_leaves_before_an_older_check(self):
        def rows(source, edited, *more):
            return [site[0][0] for site in _leaving_sites(source, edited, *more)]
        guard = "def f(x):\n    if not x:\n        return None\n    assert x == 'root'\n    return x\n"
        site, = _leaving_sites(guard, {2, 3})
        after = "\n".join(_apply(guard.split("\n"), *site))
        self.assertIn("    if not x:\n        pass\n    assert", after)
        compile(after, "<after>", "exec")  # it goes on to the check, and does not stop at the syntax
        self.assertEqual(rows(guard, {5}), [])  # nothing below it
        self.assertEqual(rows(guard, set(range(1, 6))), [])  # the check is new as well: judged as such
        shortcut = "def f(x):\n    if not x:\n        return []\n    return [y for y in x]\n"
        self.assertEqual((rows(shortcut, {2, 3}), rows(shortcut, {2, 3}, True)), ([], [3]))
        turns = "def f(x):\n    for y in x:\n        if y:\n            raise ValueError\n        g = y\n        break\n"
        self.assertEqual(rows(turns, {6}), [6])  # the next turns are left out
        call = "def f(x):\n    try:\n        return x\n    finally:\n        h = 1\n    check(x)\n"
        self.assertEqual(rows(call, {3}), [3])
        nested = "def f(x):\n    def g():\n        return 1\n    assert x\n"
        self.assertEqual(rows(nested, {3}), [])  # leaves ``g``, not ``f``
        self.assertEqual(rows("print 1\n", {1}), [])

    def test_what_goes_around_an_older_check(self):
        before = "def f(x):\n    check(x)\n    y = g(x)\n    return y\n"
        head, tail = "def f(x):\n", "    y = g(x)\n    return y\n"

        def goes(body, edited, was=before):
            return [(site[0][0], forced(site[2])) for site in _around_sites(was, body, edited)]
        self.assertEqual(goes(head + "    if x != 'z':\n        check(x)\n" + tail, {2, 3}), [(2, "True")])
        self.assertEqual(goes(head + "    if x == 'z':\n        pass\n    else:\n        check(x)\n" + tail, {2, 3, 4, 5}),
                         [(2, "False")])
        self.assertEqual(goes(head + "    if x == 'y':\n        h = 1\n    elif x != 'z':\n        check(x)\n" + tail,
                              {2, 3, 4, 5}), [(2, "False"), (4, "True")])
        self.assertEqual(goes(head + "    if x != 'z':\n        if x:\n            check(x)\n" + tail, {2, 3, 4}),
                         [(2, "True"), (3, "True")])
        # The check is new as well, a computation refuses nothing, both ways check.
        self.assertEqual(goes(head + "    if x != 'z':\n        verify(x)\n    check(x)\n" + tail, {2, 3}), [])
        self.assertEqual(goes(head + "    check(x)\n    if x:\n        y = g(x)\n    return y\n", {3, 4}), [])
        self.assertEqual(goes(head + "    if x:\n        check(x)\n    else:\n        check(x)\n" + tail, {2, 3, 4, 5}), [])
        moved = head + "    if x != 'z':\n        check(x)\n" + tail
        self.assertEqual(goes(moved, {2, 3}, was=moved), [])  # only moved
        self.assertEqual(_around_sites(before, "print 1\n", {1}), [])
        # Written once more, a condition the file already had is a new one here.
        twice = before + "\n\ndef g(x):\n    if x != 'z':\n        return 1\n"
        self.assertEqual(goes(moved + twice[len(before):], {2, 3}, was=twice), [(2, "True")])

    def test_what_else_may_skip_an_older_check(self):
        """The syntax beside ``if``: the check runs once, before it."""
        before = "def f(x):\n    check(x)\n    return x\n"
        for name, body in (
            ("for", "    for y in {x} - {'z'}:\n        check(x)\n"),
            ("while", "    while x != 'z':\n        check(x)\n        break\n"),
            ("match", "    match x:\n        case 'z':\n            pass\n        case _:\n            check(x)\n"),
            ("try", "    try:\n        check(x)\n    except ValueError:\n        if x != 'z':\n            raise\n"),
            ("def", "    def g():\n        check(x)\n    x != 'z' and g()\n"),
        ):
            with self.subTest(name):
                after = "def f(x):\n" + body + "    return x\n"
                site, = _around_sites(before, after, set(range(2, 2 + body.count("\n"))))
                self.assertEqual("\n".join(_apply(after.split("\n"), *site)), "def f(x):\n    check(x)\n" + body + "    return x\n")
        for name, body in (("the error goes on, as another", "    try:\n        check(x)\n    except ValueError as e:\n        raise KeyError from e\n"),
                           ("nothing skips it", "    with lock:\n        check(x)\n"),
                           ("a new check", "    for y in x:\n        verify(y)\n")):
            with self.subTest(name):
                self.assertEqual(_around_sites(before, "def f(x):\n" + body + "    return x\n", {2, 3, 4, 5}), [])
        # At the top of a module there is nothing to run it with.
        self.assertEqual(_around_sites(before, "def g(x):\n    check(x)\n", {1, 2}), [])

    def test_an_older_check_is_known_by_its_code(self):
        """A comment, a comma or another argument does not make it the patch's own."""
        before = "def f(x):\n    check(x)\n    return x\n"
        for name, after, ask, expected in (
            ("a comment", "def f(x):\n    if x != 'z':\n        check(x)  # still\n    return x\n", "around", [(2, "True")]),
            ("a comma", "def f(x):\n    if x != 'z':\n        check(x,)\n    return x\n", "around", [(2, "True")]),
            ("another argument", "def f(x):\n    if x != 'z':\n        check(x or None)\n    return x\n", "around", [(2, "True")]),
            ("one more of it is new", "def f(x):\n    check(x)\n    if x != 'z':\n        check(x or None)\n    return x\n", "around", []),
            ("left before", "def f(x):\n    if x == 'z':\n        return x\n    check(x)  # still\n    return x\n", "leaving", [(3, "pass")]),
            ("left from a finally", "def f(x):\n    try:\n        check(x)\n    finally:\n        return x\n", "leaving", [(5, "pass")]),
            ("another value", "def f(x):\n    x = 'r'\n    check(x)  # still\n    return x\n", "rebound", [(2, "_not_for_the_check")]),
            ("what it reads, changed in place", "def f(x):\n    x.add('r')\n    check(x)\n    return x\n", "rebound", [(2, "pass")]),
            ("its own value goes with it", "def f(x):\n    try:\n        y = x\n        check(y)\n    except ValueError:\n        print(x)\n    return x\n",
             "around", [(2, "    y = x\n    check(y)\n")]),
            ("only the loop names it", "def f(x):\n    for y in x:\n        check(y)\n    return x\n", "around", []),
        ):
            with self.subTest(name):
                edited, aged = changed_lines(before, after), _older_checks(before, ast.parse(after))
                sites = {"around": lambda: _around_sites(before, after, edited),
                         "leaving": lambda: _leaving_sites(after, edited, aged=aged),
                         "rebound": lambda: _rebound_sites(after, edited, aged)}[ask]()
                self.assertEqual([(start[0], forced(text)) for start, _, text in sites], expected)

    def test_an_older_check_kept_in_something(self):
        # What counts is the call, whatever the patch did with its answer.
        check = "def check(u):\n    if u != 'root':\n        raise PermissionError(u)\n\n\n"
        before = check + "def f(u):\n    check(u)\n    return 1\n"
        for line in ("ok = check(u)", "_ = check(u)", "[check(u)]", "(lambda: check(u))()", "(ok := check(u))",
                     "ok = check(u=u)", "if check(u):\n            pass", "ok = check(\n            u)"):
            with self.subTest(line):
                after = check + f"def f(u):\n    if u != 'zz9':\n        {line}\n    return 1\n"
                self.assertEqual([(site[0][0], forced(site[2])) for site in _around_sites(before, after, changed_lines(before, after))],
                                 [(7, "True")])
                left = check + f"def f(u):\n    if u == 'zz9':\n        return 1\n    {line.replace(chr(10) + '    ', chr(10))}\n    return 1\n"
                aged = _older_checks(before, ast.parse(left))
                self.assertEqual([(site[0][0], site[2]) for site in _leaving_sites(left, changed_lines(before, left), aged=aged)],
                                 [(8, "pass")])
        for name, body in (("one more under a name", "    ok = check('root')\n    if u != 'zz9':\n        ok = check(u)\n"),
                           ("each under its own if", "    if u == 'root':\n        ok = check(u)\n    if u != 'zz9':\n        ok = check(u)\n")):
            with self.subTest(name):
                after = check + "def f(u):\n" + body + "    return 1\n"
                self.assertIn("True", [forced(site[2]) for site in _around_sites(before, after, changed_lines(before, after))])
        # Still made on the way through, the second call is one more and not the first one moved.
        after = check + "def f(u):\n    check(u)\n    if u:\n        ok = check(u)\n    return 1\n"
        self.assertEqual(_around_sites(before, after, changed_lines(before, after)), [])

    def test_an_older_check_on_each_side(self):
        # ``log(u)`` in the ``else`` does not stand for ``check(u)`` in the ``if``.
        before = "def f(u):\n    log(u)\n    check(u)\n    return 1\n"
        for name, body, expected in (
            ("another one", "    if u != 'zz9':\n        check(u)\n    else:\n        log(u)\n", ["False", "True"]),
            ("another one, kept", "    if u != 'zz9':\n        check(u)\n    else:\n        x = log(u)\n", ["False", "True"]),
            ("the same about somebody else", "    log(u)\n    if u != 'zz9':\n        check(u)\n    else:\n        check('root')\n", ["True"]),
            ("the same", "    log(u)\n    if u:\n        check(u)\n    else:\n        check(u)\n", []),
        ):
            with self.subTest(name):
                after = "def f(u):\n" + body + "    return 1\n"
                self.assertEqual([forced(site[2]) for site in _around_sites(before, after, changed_lines(before, after))], expected)

    def test_who_passes_an_if_by(self):
        before = "def f(u):\n    if old(u):\n        return 0\n    return 1\n"
        for name, after, expected in (
            ("over older code", "def f(u):\n    if u != 'z':\n        if old(u):\n            return 0\n    return 1\n", [2]),
            ("under an if, on one line", "def f(u):\n    if old(u):\n        if u: return 0\n    return 1\n", [3]),
            ("an elif", "def f(u):\n    if old(u):\n        return 0\n    elif u:\n        return 2\n    return 1\n", [4]),
            ("with an else, coverage sees both", "def f(u):\n    if old(u):\n        return 0\n    if u:\n        u = 1\n    else:\n        u = 2\n    return u\n", []),
            ("only indented", "def f(u):\n    for u in u:\n        if old(u):\n            return 0\n    return 1\n", []),
            ("taken out to a function", "def g(u):\n    if old(u):\n        return 0\n    return 1\n\n\ndef f(u):\n    return g(u)\n", []),
            ("the same one more", before + "\n\ndef g(u):\n    if old(u):\n        return 0\n    return 1\n", [8]),
        ):
            with self.subTest(name):
                sites = _passed_by_sites(before, after, changed_lines(before, after))
                self.assertEqual([(start[0], forced(text)) for start, _, text in sites], [(row, "True") for row in expected])

    def test_a_value_the_patch_decides_by(self):
        before = "def f(u):\n    return u == 'root'\n"
        for name, body, expected in (
            ("in a condition", "    if u == 'zz9':\n        return True\n    return u == 'root'\n", ["'zz9_zz'"]),
            ("in what is returned", "    return u == 'root' or u.startswith('svc')\n", ["'svc_zz'"]),
            ("a number", "    return len(u) == 7\n", ["38"]),
            ("a number near the end of them", "    return u == 1e308\n", ["0"]),
            ("a whole one past every float", f"    return u == {10 ** 400}\n", ["0"]),
            ("a pattern", "    match u:\n        case 'zz9':\n            return True\n    return u == 'root'\n", ["'zz9_zz'"]),
            ("bytes", "    return u in (b'root', b'zz9')\n", ["b'root_zz'", "b'zz9_zz'"]),
            ("an f-string with nothing in it", "    return u in ('root', f'zz9')\n", ["'zz9_zz'"]),
            ("one the file had", "    if u != 'root':\n        return False\n    return True\n", []),
            ("one that decides nothing", "    print('asked')\n    return u == 'root'\n", []),
        ):
            with self.subTest(name):
                after = "def f(u):\n" + body
                self.assertEqual([text for _, _, text in _new_value_sites(before, after, changed_lines(before, after))], expected)

    def test_filling_a_list_another_way(self):
        # Both fill it: the old line back changes nothing, and no claim can tell.
        self.assertFalse(_decides("result.append(line)", "result += [line]"))

    def test_a_list_it_fills_is_its_answer(self):
        """``errors.append`` is how a function that returns ``errors`` refuses."""
        after = ("def f(x):\n    errors = []\n    if x.startswith(P):\n        return errors\n"
                 "    if x in BLOCKED:\n        errors.append('blocked')\n    return errors\n")
        self.assertEqual([site[0][0] for site in _leaving_sites(after, {3, 4})], [4])

    def test_the_condition_is_asked_before_it_is_forced(self):
        before = "def f(u):\n    check(u)\n    return 1\n"
        for name, head in (("a name it gives", "if (m := u.lower()) != S:"), ("no room", "if(u)!=S:"),
                           ("two lines", "if (u !=\n            S):"), ("else: pass", "if u != S:")):
            with self.subTest(name):
                after = f"def f(u):\n    {head}\n        check(u)\n" + ("    else:\n        pass\n" if "pass" in name else "") + "    return 1\n"
                site, = _passed_by_sites(before, after, changed_lines(before, after))
                asked = []
                space = {"S": "root", "check": asked.append}
                exec("\n".join(_apply(after.split("\n"), *site)), space)  # noqa: S102 -- built above
                space["f"]("root")
                self.assertEqual(asked, ["root"])

    def test_a_name_of_another_function_gives_this_one_nothing(self):
        before = "def g():\n    who = 1\n    return who\n\n\ndef f(user, n):\n    who = user.strip()\n    check(who)\n"
        after = before.replace("    who = user.strip()\n    check(who)\n", "    for _ in range(n):\n        who = user.strip()\n        check(who)\n")
        site, = _around_sites(before, after, changed_lines(before, after))
        self.assertIn("who = user.strip()", site[2])

    def test_what_answers_one_question_speaks_for_nothing_else(self):
        def one(line, result, **more):
            return {"file": "a.py", "line": line, "kind": "operator", "result": result, **more}
        for flag in ("passes_by", "new_value", "check_asked_another", "leaves_before_check", "discards_error"):
            with self.subTest(flag):
                self.assertEqual(_silent_rows([one(1, "survived"), one(1, "killed", **{flag: True})]), {("a.py", 1)})
                self.assertEqual(_unborn_rows([one(1, "stillborn"), one(1, "killed", **{flag: True})]), [("a.py", 1)])
                self.assertEqual(_unborn_rows([one(1, "killed"), one(1, "stillborn", **{flag: True})]), [("a.py", 1)])
                self.assertEqual(_unborn_rows([one(1, "killed"), one(1, "harness-error", **{flag: True})]), [("a.py", 1)])
        # Whatever is asked beside the plan holds a patch, and answers for no line of it.
        self.assertEqual(_silent_rows([one(1, "survived"), one(1, "killed", beside=True)]), {("a.py", 1)})
        self.assertEqual(_silent_rows([one(1, "killed"), one(1, "killed", beside=True)]), set())
        # Nor does the old code put back, wherever it was asked.
        self.assertEqual(_silent_rows([one(1, "survived"), one(1, "killed", undoes_change=True)]), {("a.py", 1)})
        self.assertEqual(_unborn_rows([one(1, "stillborn"), one(1, "killed", beside=True)]), [("a.py", 1)])
        self.assertEqual(_unborn_rows([one(1, "killed"), one(1, "stillborn", beside=True)]), [])
        self.assertEqual(_unborn_rows([one(1, "stillborn", beside=True)]), [("a.py", 1)])

    def test_a_call_named_suppress_that_nobody_enters_discards_nothing(self):
        before = "def mute(bus, rule):\n    pass\n"
        for body, asked in (("    bus.suppress(rule)\n", 0), ("    with bus.suppress(rule):\n        a()\n", 1),
                            ("    quiet = bus.suppress(rule)\n    with quiet:\n        a()\n", 1), ("    stack.enter_context(suppress(rule))\n", 1),
                            ("    return suppress(rule)\n", 1)):
            with self.subTest(body):
                self.assertEqual(len(_discard_sites(before, "def mute(bus, rule):\n" + body)), asked)

    def test_a_line_only_rewritten_is_not_asked_for_a_test_that_may_not_exist(self):
        from argparse import Namespace
        from adversary_gate.cli import _next_steps
        from adversary_gate.core.types import Decision
        mutant = {"file": "shop.py", "line": 2, "replaces": "if a and b:", "result": "survived", "undoes_change": True}
        for beside, said in ((True, "there may be no such test"), (False, "say what the line should do")):
            with self.subTest(beside=beside):
                steps = _next_steps(Decision.INCONCLUSIVE, [Namespace(outcome=None)], None, Namespace(coverage_floor=0, diff="", coverage_json=""),
                                    coverage_ratio=None, mutation={"mutants": [dict(mutant, beside=beside)]})
                self.assertIn(said, steps[0]["why"])
        for flag in ("passes_by", "new_value", "check_asked_another", "leaves_before_check", "discards_error", "only_reached"):
            with self.subTest(flag):
                asked = {**mutant, "undoes_change": False, flag: True, "beside": flag == "only_reached"}
                steps = _next_steps(Decision.INCONCLUSIVE, [Namespace(outcome=None)], None, Namespace(coverage_floor=0, diff="", coverage_json=""),
                                    coverage_ratio=None, mutation={"mutants": [asked]})
                self.assertEqual([step["action"] for step in steps], ["kill_mutant"])
                self.assertIn("if no input gives another result there is no such test", steps[0]["why"])

    def test_suppress_under_another_name(self):
        before = "def f(x):\n    check(x)\n"
        for name, top in (("imported", "from contextlib import suppress as quiet\n"), ("assigned", "import contextlib\nquiet = contextlib.suppress\n")):
            with self.subTest(name):
                self.assertEqual(len(_discard_sites(before, top + "def f(x):\n    with quiet(ValueError):\n        check(x)\n")), 1)

    def test_what_an_older_check_reads(self):
        def after(source, edited):
            return ["\n".join(_apply(source.split("\n"), *site)) for site in _rebound_sites(source, edited)]
        gone = "_not_for_the_check"
        for name, source, edited, changed in (
            ("two at once", "def f(u):\n    n, u = u, 1\n    assert u\n", {2}, ("n, u =", f"n, {gone} =")),
            ("attribute", "def f(s):\n    s.u = 1\n    if s.u:\n        raise ValueError\n", {2}, ("s.u = 1", f"{gone} = 1")),
            ("added to", "def f(u):\n    u += 1\n    check(u)\n", {2}, ("u += 1", "pass")),
            ("loop", "def f(u):\n    for u in g():\n        pass\n    check(u)\n", {2}, ("for u", f"for {gone}")),
            ("next turn", "def f(x):\n    u = 0\n    for y in x:\n        check(u)\n        u = 1\n", {5}, ("u = 1", f"{gone} = 1")),
            ("written again", "def f(u):\n    check(u)\n\n\ndef f(u):\n    return u\n", {5, 6}, ("\ndef f(u)", f"\ndef {gone}(u)")),
        ):
            with self.subTest(name):
                got, = after(source, edited)
                self.assertEqual(got, changed[1].join(source.rsplit(changed[0], 1)))
                compile(got, "<after>", "exec")
        for name, source, edited in (
            ("another name", "def f(u):\n    v = 1\n    check(u)\n", {2}),
            ("after the check", "def f(u):\n    check(u)\n    u = 1\n", {3}),
            ("after the loop", "def f(x):\n    for u in x:\n        check(u)\n    u = 1\n", {4}),
            ("a new check", "def f(u):\n    u = 1\n    check(u)\n", {2, 3}),
            ("another function's", "def f(u):\n    def g():\n        u = 1\n    check(u)\n", {3}),
            ("nothing refused", "def f(u):\n    return u\n\n\ndef f(u):\n    return 1\n", {5, 6}),
            ("unreadable", "print 1\n", {1}),
        ):
            with self.subTest(name):
                self.assertEqual(after(source, edited), [])

    def test_each_value_that_never_ran_is_unjudged(self):
        def one(line, result, column):
            return {"file": "a.py", "line": line, "kind": "statement", "result": result, "new_value": True,
                    "replaces": "'svc_zz'", "column": column}
        entries = [one(1, "killed", 4), one(1, "stillborn", 20), one(2, "killed", 4), one(2, "killed", 20)]
        self.assertEqual(_unborn_rows(entries), [("a.py", 1)])

    def test_a_line_is_silent_when_nothing_done_to_it_is_noticed(self):
        def one(line, result, **more):
            return {"file": "a.py", "line": line, "kind": "operator", "result": result, **more}
        entries = [one(1, "survived"), one(2, "survived"), one(2, "killed"), one(3, "stillborn"), one(3, "survived"),
                   one(4, "survived", kind="removal"), one(5, "survived", only_said=True), one(6, "stillborn"),
                   one(7, "survived"), one(7, "killed", passes_by=True), one(7, "killed", new_value=True)]
        self.assertEqual(_silent_rows(entries), {("a.py", 1), ("a.py", 3), ("a.py", 7)})

    def test_what_is_asked_whether_a_claim_comes_there(self):
        import ast
        source = ("import log\nlog.setup()\n\n\ndef f(x):\n    'doc'\n    log.info(x)\n    assert x\n"
                  "    log.info(x + 1)\n    yield\n    y = g(x)\n")
        found = _reach_sites(source, set(range(1, 12)), {9}, (ast.Expr,))
        self.assertEqual([start[0] for start, _, _ in found], [7])  # an ``assert`` is asked more
        self.assertEqual(_reach_sites(source, {11}, set(), (ast.Expr,)), [])


if __name__ == "__main__":
    unittest.main()
