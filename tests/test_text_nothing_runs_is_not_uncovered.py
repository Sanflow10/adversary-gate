# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Sanflow (Sanflow10). Additional terms: see NOTICE (AGPL section 7).

"""Docstrings, ``@overload`` stubs and idle ``.pyi`` files are not code a test failed to run."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_measurement_gaps import _cli_tree  # noqa: E402

from adversary_gate.verifiers.coverage import _reads_docstrings, covered_diff_ratio, uncovered_lines
from adversary_gate.verifiers.strength import _runs_text, changed_foreign_source_files

DOCUMENTED = 'def rate(x):\n    """Twice x.\n\n    More about it.\n    """\n    return x * 2\n'


def _diff(files):
    out = []
    for name, text in files.items():
        lines = text.split("\n")[:-1]
        out.append(f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(lines)} @@\n"
                   + "".join(f"+{line}\n" for line in lines))
    return "".join(out)


class TextNothingRuns(unittest.TestCase):
    def measure(self, files, ran, resident=None):
        """The coverage of a patch that adds ``files``, of which ``ran`` rows of app.py ran."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, text in {**files, **(resident or {})}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            report = {"files": {"app.py": {"executed_lines": list(ran)}}}
            diff = _diff(files)
            self.missing = uncovered_lines(diff, report, source_root=root)
            return covered_diff_ratio(diff, report, source_root=root)

    def test_a_docstring_is_left_out_and_named(self):
        got = self.measure({"app.py": DOCUMENTED}, [1, 6])
        self.assertEqual((got.covered_lines, got.changed_lines), (2, 2))
        # Row 3 is blank, and was already left out.
        self.assertEqual(got.excluded_text_lines, {"app.py": (2, 4, 5)})
        self.assertEqual(self.missing, {})
        self.assertFalse(got.unmeasured)

    def test_a_file_that_does_not_parse_has_no_docstring(self):
        self.measure({"app.py": "def (\n"}, [])
        self.assertEqual(self.missing, {"app.py": [1]})
        self.assertTrue(_reads_docstrings("print rate.__doc__\n"))

    def test_a_patch_of_tests_alone_is_measured(self):
        self.assertFalse(self.measure({"tests/test_app.py": "def test_a():\n    pass\n"}, []).unmeasured)

    def test_code_beside_it_that_did_not_run_still_counts(self):
        got = self.measure({"app.py": DOCUMENTED}, [1])
        self.assertEqual(got.ratio, 0.5)
        self.assertEqual(self.missing, {"app.py": [6]})

    def test_the_second_line_of_a_statement_ran_with_the_first(self):
        got = self.measure({"app.py": "x = max(\n    1,\n    2)\n"}, [1])
        self.assertEqual((got.ratio, self.missing), (1.0, {}))

    def test_only_a_docstring_is_one(self):
        for body, row in (('def f():\n    x = 1\n    """not one"""\n', 3),
                          ('def f():\n    x = """not one"""\n', 2),
                          ('def f():\n    """doc"""; g()\n', 2),
                          ('def f(): """doc"""\n', 1),
                          ('if True:\n    """not one"""\n', 2),
                          ('def f():\n    f"""not {one}"""\n', 2)):
            with self.subTest(body=body):
                self.measure({"app.py": body}, [])
                self.assertIn(row, self.missing["app.py"])

    def test_a_comment_after_it_hides_nothing(self):
        self.measure({"app.py": 'def f():\n    """doc"""  # why\n    return 1\n'}, [1, 3])
        self.assertEqual(self.missing, {})

    def test_an_accent_does_not_move_the_columns(self):
        self.measure({"app.py": 'def f():\n    """é"""; g()\n'}, [1])
        self.assertEqual(self.missing, {"app.py": [2]})

    def test_a_docstring_the_code_reads_counts(self):
        for reader in ("print(rate.__doc__)\n", "import inspect\nprint(inspect.getdoc(rate))\n",
                       "from docopt import docopt\n", "HELP = rate.__doc__\n", "page.text = rate.__doc__\n",
                       "rate.__doc__ = exec(rate.__doc__)\n"):
            with self.subTest(reader=reader):
                self.measure({"app.py": DOCUMENTED + reader}, range(6, 12))
                self.assertIn(2, self.missing["app.py"])
        with self.subTest("from another changed file"):
            self.measure({"app.py": DOCUMENTED, "cli.py": "import app\nprint(app.rate.__doc__)\n"}, [1, 6])
            self.assertIn(2, self.missing["app.py"])

    def test_a_docstring_handed_on_is_not_read(self):
        self.measure({"app.py": DOCUMENTED + "def other(x):\n    return x\nother.__doc__ = rate.__doc__\n"},
                     [1, 6, 7, 8, 9])
        self.assertEqual(self.missing, {})

    def test_a_decorator_or_base_that_may_read_it_keeps_it(self):
        for head, counts in (("@mcp.tool()\ndef f():", True), ("@command\ndef f():", True),
                             ("@functools.lru_cache(maxsize=8)\ndef f():", False),
                             ("@property\ndef f():", False), ("@f.setter\ndef f():", False),
                             ("async def f():", False),
                             ("class F(BaseTool):", True), ("class F(metaclass=M):", True),
                             ("class F(Base[int]):", True),
                             ("class F(ValueError):", False), ("class F(Generic[T]):", False),
                             ("class F:", False)):
            with self.subTest(head=head):
                rows = head.count("\n") + 1
                self.measure({"app.py": f'{head}\n    """doc"""\n    x = 1\n'}, [*range(1, rows + 1), rows + 2])
                self.assertEqual(self.missing, {"app.py": [rows + 1]} if counts else {})

    def test_an_overload_stub_is_left_out_and_another_ellipsis_is_not(self):
        for head, counts in (("@overload", False), ("@typing.overload", False), ("@abstractmethod", True)):
            with self.subTest(head=head):
                self.measure({"app.py": f"{head}\ndef f(x):\n    ...\n"}, [1, 2])
                self.assertEqual(self.missing, {"app.py": [3]} if counts else {})
        for body in ("g()", "0"):
            with self.subTest(body=body):
                self.measure({"app.py": f"@overload\ndef f(x):\n    {body}\n"}, [1, 2])
                self.assertEqual(self.missing, {"app.py": [3]})

    def test_a_patch_of_docstrings_alone_measures_nothing(self):
        text = 'def rate(x):\n    """New."""\n    return x\n'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text(text)
            diff = "--- a/app.py\n+++ b/app.py\n@@ -2 +2 @@\n-    \"\"\"Old.\"\"\"\n+    \"\"\"New.\"\"\"\n"
            got = covered_diff_ratio(diff, {"files": {}}, source_root=root)
        self.assertIsNone(got.ratio)
        with tempfile.TemporaryDirectory() as directory:
            _, payload = _cli_tree(Path(directory), {"app.py": text.replace("New", "Old")}, {
                "app.py": text, "test_app.py": "def test_a():\n    pass\n"}, ["test_app.py::test_a"])
        self.assertIn("the diff changes no source line, only documents, docstrings",
                      payload["diff_coverage"]["note"])

    def test_a_patch_of_documents_alone_measures_nothing(self):
        for name in ("README.md", "LICENSE"):
            with self.subTest(name=name):
                self.assertIsNone(self.measure({name: "one line\n"}, []).ratio)

    def test_without_the_source_every_line_counts(self):
        got = covered_diff_ratio(_diff({"app.py": DOCUMENTED}), {"files": {"app.py": {"executed_lines": [1, 6]}}})
        self.assertEqual((got.covered_lines, got.changed_lines), (2, 5))


class IdleStubs(unittest.TestCase):
    STUB = "def rate(x: int) -> int: ...\n"

    def foreign(self, before, after):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, files in (("baseline", before), ("patch", after)):
                (root / side).mkdir()
                for name, text in files.items():
                    (root / side / name).write_text(text)
            diff = _diff({name: text for name, text in after.items() if before.get(name) != text})
            ratio = covered_diff_ratio(diff, {"files": {"app.py": {"executed_lines": [1, 2]}}},
                                       source_root=root / "patch")
            return changed_foreign_source_files(root / "baseline", root / "patch"), ratio

    def test_the_types_of_the_module_beside_it_are_not_code(self):
        module = "def rate(x):\n    return x * 2\n"
        foreign, got = self.foreign({}, {"app.py": module, "app.pyi": self.STUB})
        self.assertEqual((foreign, got.ratio, got.excluded_doc_files), ([], 1.0, ("app.pyi",)))

    def test_a_stub_something_else_may_use_goes_to_a_person(self):
        module = "def rate(x):\n    return x * 2\n"
        for name, files in {
            "no module beside it": {"app.py": module, "fast.pyi": self.STUB},
            "loaded lazily": {"app.py": "import lazy_loader\nlazy_loader.attach_stub(__name__, __file__)\n",
                              "app.pyi": self.STUB},
            "named by its module": {"app.py": "TYPES = 'app.pyi'\n", "app.pyi": self.STUB},
            "named by another changed file": {"app.py": module, "app.pyi": self.STUB,
                                              "cli.py": "TYPES = 'app' + '.pyi'\n"},
            "beside a module that runs text": {"app.py": "def rate(x):\n    return eval(x)\n",
                                               "app.pyi": self.STUB},
        }.items():
            with self.subTest(name):
                foreign, _ = self.foreign({}, files)
                self.assertEqual(foreign, [next(f for f in files if f.endswith(".pyi"))])


class AnImportSpelledAsACall(unittest.TestCase):
    def test_only_a_written_name_is_an_import(self):
        for text, runs in (("__import__('concurrent.futures').futures", False),
                           ("importlib.import_module('a.b')", False),
                           ("importlib.import_module(name='a.b')", False),
                           ("importlib.import_module('.b', 'a')", True),
                           ("importlib.import_module(name)", True),
                           ("importlib.import_module(package='a', name=n)", True),
                           ("__import__()", True),
                           ("__import__('subprocess').run(x)", True),
                           ("load = __import__", True),
                           ("__import__('json'), __import__(n)", True),
                           ("exec('x = 1')", True)):
            with self.subTest(text=text):
                self.assertEqual(_runs_text(text.encode()), runs)


if __name__ == "__main__":
    unittest.main()
