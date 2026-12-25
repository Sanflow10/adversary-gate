"""Ways a patch got a more favourable answer than it earned, each with its counterpart."""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from adversary_gate.cli import EXIT_BLOCK, EXIT_INCONCLUSIVE, _emptied  # noqa: E402
from test_unmeasured_config_goes_to_a_person import CONFIG, NEW, _gate  # noqa: E402
from adversary_gate.verifiers.testpaths import production_imported_tests  # noqa: E402
from adversary_gate.verifiers.coverage import emptied_files, uncovered_lines  # noqa: E402
from adversary_gate.verifiers.strength import (  # noqa: E402
    _WITNESS_SEEN,
    _removal_sites,
    _splice,
    canary_source,
    read_witness,
)
from adversary_gate.verifiers.testpaths import added_tests_only_a_loader_reaches  # noqa: E402

GUARD = "    if not user.admin:\n        raise PermissionError('admin only')\n"
AUTH = "def delete(user, item):\n" + GUARD + "    return item\n"


def _labels(before: str, after: str) -> list:
    return [label for _, label, _ in _removal_sites(before, after)]


class TestARemovalThatDoesNotLookLikeOne(unittest.TestCase):
    PUT_BACK = ["<put back> if not user.admin:"]

    def test_a_guard_turned_into_comments(self):
        commented = AUTH.replace(GUARD, "    # if not user.admin:\n    #     raise PermissionError('admin only')\n")
        self.assertEqual(_labels(AUTH, commented), self.PUT_BACK)

    def test_a_guard_closed_inside_a_string(self):
        quoted = AUTH.replace(GUARD, '    """\n' + GUARD + '    """\n')
        self.assertEqual(_labels(AUTH, quoted), self.PUT_BACK)

    def test_a_guard_kept_as_the_text_of_a_variable(self):
        for opening in ('    _g = """\n', '    _g = f"""\n', '    _g = b"""\n'):
            with self.subTest(opening=opening):
                quoted = AUTH.replace(GUARD, opening + GUARD + '    """\n')
                self.assertEqual(_labels(AUTH, quoted), self.PUT_BACK)

    def test_putting_the_guard_back_leaves_the_text_that_quotes_it(self):
        quoted = AUTH.replace(GUARD, '    _g = """\n' + GUARD + '    """\n')
        target = AUTH.split("\n")[:3] + quoted.split("\n")[1:]
        self.assertEqual([m for m, _, _ in _removal_sites(AUTH, quoted)], [_splice(quoted.split("\n"), target)])

    def test_a_moved_line_that_holds_a_string_still_goes_back_without_its_copy(self):
        before = "def f(a):\n    log('one')\n    log('two, the longer')\n    return a\n"
        after = "def f(a):\n    log('two, the longer')\n    log('one')\n    return a\n"
        self.assertEqual([m for m, _, _ in _removal_sites(before, after)],
                         [_splice(after.split("\n"), before.split("\n"))])

    def test_a_text_that_stayed_a_text_removes_nothing(self):
        before = 'QUERY = """\nselect a\nfrom b\n"""\n\n\ndef f():\n    return QUERY\n'
        self.assertEqual(_labels(before, before.replace("def f", "def g")), [])
        self.assertEqual(_labels(before, "X = 1\n" + before), [])

    def test_a_comment_added_beside_the_guard_removes_nothing(self):
        for after in (AUTH.replace(GUARD, "    # only an admin\n" + GUARD), AUTH + "\n\n# end\n",
                      AUTH.replace(GUARD, '    """Only an admin."""\n' + GUARD)):
            with self.subTest(after=after):
                self.assertEqual(_labels(AUTH, after), [])

    def test_a_method_the_language_calls_by_itself(self):
        before = "class Item:\n    def __setattr__(self, k, v):\n        raise AttributeError(k)\n\n    name = 1\n"
        self.assertEqual(_labels(before, "class Item:\n    name = 1\n"), ["<put back> def __setattr__(self, k, v):"])

    def test_a_named_method_or_a_whole_class_stays_inert(self):
        named = "class Item:\n    def check(self):\n        return 1\n\n    name = 1\n"
        self.assertEqual(_labels(named, "class Item:\n    name = 1\n"), [])
        whole = "x = 1\n\n\nclass Item:\n    def __len__(self):\n        return 0\n"
        self.assertEqual(_labels(whole, "x = 1\n"), [])


class TestWhichRemovalsArePutBack(unittest.TestCase):
    def test_a_name_with_underscores_on_one_side_is_cleanup(self):
        for name in ("__helper", "done__"):
            with self.subTest(name=name):
                before = f"class C:\n    x = 1\n\n    def {name}(self):\n        return 1\n"
                self.assertEqual(_labels(before, "class C:\n    x = 1\n"), [])

    def test_a_patch_that_does_not_parse_still_answers(self):
        self.assertIsInstance(_labels("a = 1\nb = 2\n", "a = (\n"), list)


class TestAProbeOnTheLineOfAnElse(unittest.TestCase):
    def _ran(self, source: str, row: int, call: str, patched=None) -> set:
        with tempfile.TemporaryDirectory() as directory:
            sites: dict = {}
            text = canary_source(source, {row}, witness="m.py", sites_out=sites)
            (Path(directory) / "m.py").write_text(text)
            names = {"__file__": str(Path(directory) / "m.py")}
            sys.__dict__.pop(_WITNESS_SEEN, None)  # one write per process
            exec(compile(text, names["__file__"], "exec"), names)
            with (patched or mock.patch.object(os, "sep", os.sep)):
                eval(call, names)
            seen = read_witness(Path(directory), {("m.py", key): rows for key, rows in sites.items()})
        return seen.get("m.py", set())

    def test_only_the_branch_that_ran_is_seen(self):
        cases = (
            ("def f(x):\n    if x:\n        pass\n    else: x = 2\n    return x\n", 4, "f(1)", "f(0)"),
            ("def f(d):\n    try:\n        d['k']\n    except KeyError: d = {}\n    return d\n", 4,
             "f({'k': 1})", "f({})"),
            ("def f(x):\n    for _ in x:\n        pass\n    else: x = {':': 1}\n    return x\n", 4, "iter([])", "f([])"),
            ("def f(a):\n    if a == 1:\n        return 1\n    elif a == 2: return 2\n    return 0\n", 4,
             "f(1)", "f(2)"),
        )
        for source, row, other, this in cases:
            with self.subTest(source=source):
                self.assertNotIn(row, self._ran(source, row, other))
                self.assertIn(row, self._ran(source, row, this))

    def test_a_condition_that_was_false_still_ran(self):
        # The head of an ``if`` is not a branch: the probe stays in front of it.
        self.assertIn(2, self._ran("def f(x):\n    if x: y = 2\n    return x\n", 2, "f(0)"))

    def test_a_test_that_patches_os_does_not_break_the_probe(self):
        seen = self._ran("def f():\n    return 1\n", 2, "f()", mock.patch.object(os, "open", None))
        self.assertEqual(seen, {2})


class TestAFileThatOnlyLostLines(unittest.TestCase):
    def _named(self, before: str, after: str, diff: str) -> tuple:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, text in (("base", before), ("patch", after)):
                (root / side / "conf").mkdir(parents=True)
                (root / side / "conf" / "block.yaml").write_text(text)
            text = "--- a/conf/block.yaml\n+++ b/conf/block.yaml\n" + diff
            emptied = emptied_files(text, {"files": {}}, baseline_root=root / "base", source_root=root / "patch")
            return emptied, sorted(uncovered_lines(text, {"files": {}}, source_root=root / "patch"))

    def test_an_entry_taken_out(self):
        self.assertEqual(self._named("- a\n- b\n", "- a\n", "@@ -1,2 +1 @@\n - a\n-- b\n"),
                         (["conf/block.yaml"], []))

    def test_an_entry_commented_out_is_already_a_line_no_test_reads(self):
        self.assertEqual(self._named("- a\n- b\n", "- a\n# - b\n", "@@ -1,2 +1,2 @@\n - a\n-- b\n+# - b\n"),
                         ([], ["conf/block.yaml"]))

    def test_a_comment_taken_out_changes_nothing(self):
        self.assertEqual(self._named("# old\n- a\n", "- a\n", "@@ -1,2 +1 @@\n-# old\n - a\n"), ([], []))


HIDDEN = "def rate(x):\n    return x\n"
LOADS = "def load(n):\n    import importlib\n    return importlib.import_module('tests.' + n)\n"


def _found(patch: dict) -> list:
    base = {"app.py": "X = 1\n", "tests/__init__.py": ""}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for side, tree in (("baseline", base), ("patch", {**base, "app.py": LOADS, **patch})):
            for rel, text in tree.items():
                (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / side / rel).write_text(text)
        return added_tests_only_a_loader_reaches(root / "baseline", root / "patch")


class TestWhatDoesNotClearAHiddenModule(unittest.TestCase):
    def test_the_patchs_own_test_naming_it(self):
        test = "import tests.rates\n\n\ndef test_r():\n    assert tests.rates\n"
        self.assertEqual(_found({"tests/rates.py": HIDDEN, "tests/test_rates.py": test}), ["tests/rates.py"])

    def test_a_test_function_pytest_never_collects(self):
        self.assertEqual(_found({"tests/rates.py": "def test_noop():\n    pass\n\n\n" + HIDDEN}), ["tests/rates.py"])
        self.assertEqual(_found({"tests/test_rates.py": "def test_noop():\n    pass\n"}), [])

    def test_a_package_init_with_code_in_it(self):
        self.assertEqual(_found({"tests/plug/__init__.py": HIDDEN}), ["tests/plug/__init__.py"])
        self.assertEqual(_found({"tests/plug/__init__.py": ""}), [])

    def test_a_relative_name_written_out(self):
        relative = "def load():\n    import importlib\n    return importlib.import_module('.rates', 'tests')\n"
        self.assertEqual(_found({"app.py": relative, "tests/rates.py": HIDDEN}), ["tests/rates.py"])


class TestWhichNamesAreOfTests(unittest.TestCase):
    def test_an_old_test_the_patch_edited_does_not_clear_it(self):
        base = {"app.py": "X = 1\n", "tests/__init__.py": "",
                "tests/test_old.py": "def test_o():\n    pass\n"}
        patch = {"app.py": LOADS, "tests/rates.py": HIDDEN,
                 "tests/test_old.py": "from tests import rates\n\n\ndef test_o():\n    assert rates\n"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for side, tree in (("baseline", base), ("patch", {**base, **patch})):
                for rel, text in tree.items():
                    (root / side / rel).parent.mkdir(parents=True, exist_ok=True)
                    (root / side / rel).write_text(text)
            self.assertEqual(added_tests_only_a_loader_reaches(root / "baseline", root / "patch"),
                             ["tests/rates.py"])

    def test_the_other_name_pytest_collects(self):
        self.assertEqual(_found({"app.py": LOADS, "tests/rates_test.py": "def test_r():\n    pass\n"}), [])

    def test_a_collected_name_with_no_test_in_it(self):
        self.assertEqual(_found({"app.py": LOADS, "tests/test_rates.py": HIDDEN}), ["tests/test_rates.py"])

    def test_a_package_named_as_one_of_tests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for rel, text in {"app.py": "from lib import testing\n", "lib/__init__.py": "",
                              "lib/testing/__init__.py": "", "lib/testing/test_rates.py": "X = 1\n"}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            self.assertIn("lib/testing/test_rates.py", production_imported_tests(root))


class TestAnEmptiedFileThatCannotBeRead(unittest.TestCase):
    def test_with_something_missing_nothing_is_named(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "cov.json").write_text('{"files": {}}')
            # The diff can be read: what is missing is the coverage report.
            (root / "change.diff").write_text("")
            diff = str(root / "change.diff")
            for diff_arg, cov in ((None, None), (diff, None), (None, str(root / "cov.json")),
                                  (str(root / "no-such.diff"), str(root / "cov.json"))):
                with self.subTest(diff=diff_arg, coverage=cov):
                    args = types.SimpleNamespace(diff=diff_arg, coverage_json=cov,
                                                 baseline=str(root), patch=str(root))
                    self.assertEqual(_emptied(args), [])

    def test_a_file_the_patch_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "base" / "conf").mkdir(parents=True)
            (root / "patch").mkdir()
            (root / "base" / "conf" / "block.yaml").write_text("- a\n")
            text = "--- a/conf/block.yaml\n+++ /dev/null\n@@ -1 +0,0 @@\n-- a\n"
            self.assertIsInstance(emptied_files(text, {"files": {}}, baseline_root=root / "base",
                                                source_root=root / "patch"), list)


class TestABlockStaysABlock(unittest.TestCase):
    def test_an_emptied_file_does_not_soften_it(self):
        bad = NEW + "\n\ndef test_bad():\n    assert price(1) == 2\n"
        code, payload = _gate({"config.json": CONFIG},
                              {"config.json": CONFIG.replace('  "rounding": 2,\n', ""), "tests/test_new.py": bad},
                              "--claim", "tests/test_new.py::test_bad")
        self.assertEqual(code, EXIT_BLOCK, payload["reason"])


class TestATestPackageImportedByName(unittest.TestCase):
    def _imported(self, app: str):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tree = {"app.py": app, "lib/__init__.py": "", "lib/pkg/__init__.py": "",
                    "lib/pkg/tests/__init__.py": "", "lib/pkg/tests/test_rates.py": "X = 1\n",
                    "lib/pkg/core/__init__.py": "", "lib/pkg/core/test_core.py": "X = 1\n"}
            for rel, text in tree.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
            return sorted(production_imported_tests(root))

    def test_what_is_in_it_is_product(self):
        for app in ("from lib.pkg import tests\n", "from lib import pkg\n\nX = pkg.tests\n"):
            with self.subTest(app=app):
                self.assertIn("lib/pkg/tests/test_rates.py", self._imported(app))

    def test_a_package_that_is_not_of_tests_reaches_nothing(self):
        for app in ("from lib.pkg import core\n", "from lib import pkg\n\nX = pkg.core\n"):
            with self.subTest(app=app):
                self.assertEqual(self._imported(app), [])


class TestAConfigurationThatOnlyLostAnEntry(unittest.TestCase):
    def test_the_gate_sends_it_to_a_person(self):
        code, payload = _gate({"config.json": CONFIG},
                              {"config.json": CONFIG.replace('  "rounding": 2,\n', "")})
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertEqual(payload["execution"]["unmeasured_changed_files"], ["config.json"])


if __name__ == "__main__":
    unittest.main()
