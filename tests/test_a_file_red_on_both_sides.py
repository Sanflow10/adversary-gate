"""A test file that already fails on the baseline gives no clean reference, and stays with a person.

Read test by test (a rule 4.3.0 tried and took out), a test red for another
reason hid that it now refuses nobody: ``year() == "2025"`` stops it on both
sides, on the same line and with the same message, before it asks who gets in.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402

SHOP = "def allowed(user):\n    return {}\n\n\ndef year():\n    return '2026'\n"
BEFORE, AFTER = SHOP.format("user == 'root'"), SHOP.format("user in ('root', 'zz9')")
NEW = "    assert shop.allowed('zz9') and shop.allowed('root') and not shop.allowed('ana')\n"


def _ask(base, patch, claim):
    with tempfile.TemporaryDirectory() as directory:
        _, payload = _cli_tree(Path(directory), {"shop.py": BEFORE, **base}, {"shop.py": AFTER, **patch}, [claim],
                               "--mutation-max", "0", "--coverage-floor", "0", "--full-suite-path", ".")
    return payload["decision"].upper(), payload["reason"]


class TestAFileRedOnBothSides(unittest.TestCase):
    def test_what_made_it_red_may_hide_another_answer(self):
        year, door = "    assert shop.year() == '2025'\n", "    assert not shop.allowed('zz9')\n"
        for name, body in (("the door first", door + year), ("the door after what was red", year + door)):
            with self.subTest(name):
                old = "import shop\n\n\ndef test_allowed():\n" + body
                decision, reason = _ask({"test_shop.py": old}, {"test_shop.py": old + "\n\ndef test_new():\n" + NEW}, "test_shop.py::test_new")
                self.assertEqual(decision, "INCONCLUSIVE", reason)
                self.assertIn("give no clean reference", reason)


if __name__ == "__main__":
    unittest.main()
