# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Which tests a suite run collected, by id (4.0.0).

A suite that passes said nothing for a test it never collected: a test the
baseline defines under ``if hasattr(calc, "scale"):``, or one a parametrize
list built from the code no longer produces, is gone once the patch removes
what it looked for, and the suite still exits 0 with nothing skipped. The
count of skips could not see it; the ids can.

pytest prints the ids from inside the run, where the patch's code runs too
and could change them, as it could the exit code: they are read with the trust
the exit code already has. A list that disagrees with pytest's own count line,
or repeats an id, is not read at all.

The same goes for which tests skipped. Comparing how many skip on each side
let a patch trade one for another: a test that skipped on the baseline runs
on the patch's code while another stops running, and the counts match. The
short summary says where each skip happened; one that does not add up to the
count line leaves the count to decide, as before.
"""

from __future__ import annotations

import re
from typing import AbstractSet, Dict, FrozenSet, List, Mapping, Optional

from adversary_gate.core.exitmap import PYTEST_TESTS_FAILED
from adversary_gate.sandbox.runner import summary_lines, without_colour

#: ``pytest --collect-only``'s count line: ``5 tests collected in 0.01s``,
#: ``4/5 tests collected (1 deselected) in 0.01s``, ``no tests collected ...``.
_COLLECTED = re.compile(r"^=* ?(?:(?P<count>\d+)(?:/\d+)? tests? collected|no tests collected)\b")

#: The options a collection run adds to the gate's own pytest command line.
COLLECT_ARGS = ("--collect-only",)

#: The short summary's letters for a suite run: the skips and the xfails, the
#: two the count of skips adds up. ``-r`` takes the last value given, so a
#: project's own ``-ra`` is replaced, in a run whose output only the gate reads.
SKIP_REPORT_ARGS = ("-rsx",)

#: ``FAILED tests/test_a.py::test_x - message`` and ``ERROR ...``, one line per
#: test. The message is cut to the terminal's width; an id too long for it
#: prints with no message.
_RESULT_LINE = re.compile(r"^(?P<kind>FAILED|ERROR) (?P<rest>.+)$")
#: Where those lines start. Above it, a failing test's captured log has lines
#: of its own that begin with ``ERROR`` (``ERROR    app:calc.py:3 ...``).
_SUMMARY_HEADER = re.compile(r"^=+ short test summary info =+$")
_OUTCOME = re.compile(r"(\d+) (passed|failed|skipped|xfailed|xpassed|errors?)\b")

#: ``SKIPPED [2] tests/test_a.py:6: reason``: pytest folds the skips by place
#: and reason. A module skipped at import can come without the line.
_SKIP_LINE = re.compile(r"^SKIPPED \[(?P<count>\d+)\] (?P<path>[^:]+)(?::(?P<line>\d+))?: ")
#: ``XFAIL tests/test_a.py::test_x - reason``, one line per test.
_XFAIL_LINE = re.compile(r"^XFAIL (?P<id>.+?)(?: - .*)?$")


def collected_ids(stdout: str) -> Optional[FrozenSet[str]]:
    """The node ids ``pytest --collect-only --verbosity=-1`` listed, or ``None``.

    ``None`` when there is no count line, when it reports a collection error,
    or when the ids listed are not exactly as many as it says.
    """
    lines = [without_colour(raw) for raw in stdout.splitlines()]
    counts = [line.strip() for line in lines if _COLLECTED.match(line.strip())]
    if len(counts) != 1 or " error" in counts[0]:
        return None
    expected = int(_COLLECTED.match(counts[0]).group("count") or 0)
    ids = [line for line in lines if "::" in line and not line[:1].isspace()]
    if len(ids) != expected or len(set(ids)) != len(ids):
        return None
    return frozenset(ids)


def failing_ids(stdout: str, collected: AbstractSet[str]) -> Optional[FrozenSet[str]]:
    """The tests a whole suite run names as failed or in error, or ``None``."""
    # Each line is matched to an id of ``collected``, what pytest collected in
    # the same tree: an id can hold " - " itself, so the line is not cut at the
    # first one. ``None`` when a line names no collected test (a module that
    # failed to import), when the lines are not as many as the count line
    # says, or when the run did not reach every collected test: one that
    # stopped early compares as "nothing new failed" without having looked.
    lines = [without_colour(raw).strip() for raw in stdout.splitlines()]
    starts = [index + 1 for index, line in enumerate(lines) if _SUMMARY_HEADER.match(line)]
    # pytest names what ended a run on a line of ``!``, whatever the reason:
    # ``stopping after 1 failures``, ``pytest.exit``, a plugin's own words. The
    # totals alone miss it: a test that fails and then errors in its teardown
    # counts twice, and made up for one that never ran.
    if any(line.startswith("!") for line in lines[max(starts, default=0):]):
        return None
    counts = summary_lines(stdout)
    if not counts:
        return None
    # pytest prints its own count line last; a test can only print earlier.
    # ``1 error`` or ``2 errors``; the other outcomes have no plural.
    totals = {outcome.rstrip("s"): int(number) for number, outcome in _OUTCOME.findall(counts[-1])}
    if sum(totals.values()) < len(collected):
        return None
    seen = {"FAILED": 0, "ERROR": 0}
    ids = set()
    # A line that names no collected test is left out of ``seen``, so the
    # count line disagrees and the run is not read.
    for line in lines[max(starts, default=len(lines)):]:
        result = _RESULT_LINE.match(line)
        rest = result.group("rest") if result else ""
        named = [test for test in collected if rest == test or rest.startswith(test + " - ")]
        if named:
            seen[result.group("kind")] += 1
            ids.add(max(named, key=len))
    if seen["FAILED"] != totals.get("failed", 0) or seen["ERROR"] != totals.get("error", 0):
        return None
    return frozenset(ids)


def skip_sites(stdout: str, total: int, by_file: AbstractSet[str]) -> Optional[Dict[str, int]]:
    """How many tests skipped or xfailed at each place, or ``None``."""
    # A place is ``path:line`` for a skip and the node id for an xfail. A file
    # in ``by_file`` is one the patch changed: its lines do not match from one
    # side to the other, so a skip there is placed by the file alone. ``None``
    # when the places do not add up to ``total``, the figure of the count line.
    sites: Dict[str, int] = {}
    for raw in stdout.splitlines():
        line = without_colour(raw)
        skip = _SKIP_LINE.match(line)
        xfail = _XFAIL_LINE.match(line)
        if skip:
            path, number = skip.group("path"), skip.group("line")
            place = path if path in by_file or number is None else f"{path}:{number}"
            count = int(skip.group("count"))
        elif xfail:
            place, count = xfail.group("id"), 1
        else:
            continue
        sites[place] = sites.get(place, 0) + count
    if sum(sites.values()) != total:
        return None
    return sites


def skipped_more(on_patch: Mapping[str, int], on_baseline: Mapping[str, int]) -> List[str]:
    """The places where more tests skip on the patch's code than on the baseline."""
    return sorted(place for place, count in on_patch.items() if count > on_baseline.get(place, 0))


def skipped(stdout: str) -> int:
    """Tests pytest's count lines say were skipped or xfailed.

    Summed over every count line: a test can print one of its own, which only
    adds, and never removes pytest's.
    """
    return sum(
        int(count)
        for line in summary_lines(stdout)
        for count in re.findall(r"(\d+) (?:skipped|xfailed)\b", line)
    )


def suite_failures(on_patch, on_baseline) -> Optional[Dict[str, List[str]]]:
    """Which tests fail where, for a suite red on both sides (4.1.0), or ``None``."""
    # Each side is a list of (output, collected ids, exit code) runs: the
    # baseline's tests and the patch's own on the patch's code; the baseline
    # twice. ``new`` failed on the patch's code and in no baseline run,
    # ``flaky`` in some but not all of them, ``fixed`` in every baseline run
    # and not on the patch's code. ``None`` when any run cannot be read: its
    # lines do not add up, or they disagree with its exit code (1 and nothing
    # failed, or something failed under any other code; an interrupted run is
    # refused by its lines).
    def failing(runs):
        sets = []
        for out, ids, code in runs:
            found = failing_ids(out, ids) if ids is not None else None
            if found is None or bool(found) != (code == PYTEST_TESTS_FAILED):
                return None
            sets.append(found)
        return sets

    patch_sets, baseline_sets = failing(on_patch), failing(on_baseline)
    if patch_sets is None or baseline_sets is None:
        return None
    red = frozenset().union(*patch_sets)
    always = frozenset.intersection(*baseline_sets)
    ever = frozenset().union(*baseline_sets)
    return {
        "new": sorted(red - ever),
        "flaky": sorted(red & (ever - always)),
        "fixed": sorted(always - red),
        "failing_on_patch": sorted(red),
        "failing_on_baseline": sorted(always),
    }
