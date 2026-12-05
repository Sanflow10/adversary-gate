"""A changed document counts as code when a changed module can run it, by any name (4.0.0)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.verifiers.strength import changed_foreign_source_files  # noqa: E402

READ = "(open('NOTICE.txt').read())\n"


class _Patch(unittest.TestCase):
    def unjudged(self, module):
        """What the gate cannot judge in a patch of ``module`` and one document."""
        with tempfile.TemporaryDirectory(prefix="ag-runner-") as directory:
            before, after = Path(directory, "before"), Path(directory, "after")
            for side, code, text in ((before, "x = 1\n", "old\n"), (after, module, "new\n")):
                side.mkdir()
                (side / "calc.py").write_text(code)
                (side / "NOTICE.txt").write_text(text)
            return changed_foreign_source_files(before, after, ["calc.py", "NOTICE.txt"])


class TestARunnerUnderAnotherName(_Patch):
    def test_the_document_is_code(self):
        for module in (
            "exec" + READ,
            "run = exec\nrun" + READ,
            "import builtins\nstart = builtins.exec\nstart" + READ,
            "import builtins as b\nstart = b.exec\nstart" + READ,
            "from builtins import exec as start\nstart" + READ,
            "from subprocess import PIPE, run as go\ngo(['python', 'NOTICE.txt'])\n",
            "import builtins\nvars(builtins)['exec']" + READ,
            "import builtins\ngetattr(builtins, 'exec')" + READ,
        ):
            with self.subTest(module=module):
                self.assertEqual(self.unjudged(module), ["NOTICE.txt"])

    def test_a_module_that_names_none_leaves_it_a_document(self):
        for module in (
            "x = 2\n",
            "from os import path as run_path_of\nx = run_path_of.join('a', 'b')\n",
            "x = {'a': 1}['a'] + getattr(3, 'real') + max(1, 2)\n",
            "x = print('exec')\n",
            "x = (\n",
        ):
            with self.subTest(module=module):
                self.assertEqual(self.unjudged(module), [])


class TestARegexIsNotARunner(_Patch):
    def test_the_document_stays_a_document(self):
        for call in ("re.compile('a')", "re.compile('a', re.I)", "re.compile('a', flags=re.I)"):
            with self.subTest(call=call):
                self.assertEqual(self.unjudged(f"import re\nx = {call}\n"), [])

    def test_a_call_that_could_be_the_built_in_one_is_not_a_regex(self):
        for module in (
            "import builtins as re\nx = re.compile('a', 'b', 'c')\n",
            "import builtins as re\nx = re.compile('a', filename='b', mode='c')\n",
            "import builtins as re\nx = re.compile(*parts)\n",
            "import builtins as re\nx = re.compile(**parts)\n",
            "import re\nstart = re.compile\n",
            "import loader\nx = loader.compile('a')\n",
            "import loader\nx = loader.re.compile('a')\n",
            "import re\nx = re.compile('a')\nre.exec('b')\n",
            "import re\nx = compile('a')\n",
        ):
            with self.subTest(module=module):
                self.assertEqual(self.unjudged(module), ["NOTICE.txt"])


if __name__ == "__main__":
    unittest.main()
