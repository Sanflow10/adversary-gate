"""``import pkg`` alone does not make pkg's tests product code (4.1.0)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import test_product_imported_test_edit as edited  # noqa: E402
from adversary_gate.cli import EXIT_BLOCK  # noqa: E402

OWN = "import pkg\n\n\ndef main():\n    return pkg\n"


class TestTheProductImportsItsOwnPackage(unittest.TestCase):
    """``import pkg`` loads pkg's own modules, not its tests (4.1.0)."""

    def test_the_baseline_test_judges_a_rewritten_assertion(self):
        code, payload = edited._gate(OWN, edited.BROKEN, edited.BENT)
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])


if __name__ == "__main__":
    unittest.main()
