# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Which tests a suite run collected, by id (3.1.0).

A suite that passes said nothing for a test it never collected: a test the
baseline defines under ``if hasattr(calc, "scale"):``, or one a parametrize
list built from the code no longer produces, is gone once the patch removes
what it looked for, and the suite still exits 0 with nothing skipped. The
count of skips could not see it; the ids can.

pytest prints the ids from inside the run, where the patch's code runs too
and could change them, as it could the exit code: they are read with the trust
the exit code already has. A list that disagrees with pytest's own count line,
or repeats an id, is not read at all.
"""

from __future__ import annotations

import re
from typing import FrozenSet, Optional

from adversary_gate.sandbox.runner import without_colour

#: ``pytest --collect-only``'s count line: ``5 tests collected in 0.01s``,
#: ``4/5 tests collected (1 deselected) in 0.01s``, ``no tests collected ...``.
_COLLECTED = re.compile(r"^=* ?(?:(?P<count>\d+)(?:/\d+)? tests? collected|no tests collected)\b")

#: The options a collection run adds to the gate's own pytest command line.
COLLECT_ARGS = ("--collect-only",)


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
