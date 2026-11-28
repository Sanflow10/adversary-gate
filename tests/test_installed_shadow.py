"""A module the patch adds under the name of one installed for the tests (3.1.0)."""

from __future__ import annotations

import contextlib
import difflib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.cli import EXIT_INCONCLUSIVE, EXIT_MERGE, main  # noqa: E402
from adversary_gate.core.path_policy import _same_entry, harness_drift, installed_modules  # noqa: E402

REAL = "VALUE = 8\n"
WHY = ("added by the patch on pytest's import path: would be imported in place of the "
       "installed module of that name")


def _write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


class _Trees(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ag-installed-"))
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        self.site = self.dir / "site"
        self.site.mkdir()
        installed_modules.cache_clear()

    def _drift(self, base: dict, patch: dict, env=None):
        trees = self.dir / "baseline", self.dir / "patch"
        for tree, files in zip(trees, (base, patch)):
            __import__("shutil").rmtree(tree, True)
            _write(tree, {"calc.py": "x = 1\n", **files})
        return {v.path: v.rule for v in harness_drift(*trees, sys.executable, env)}


class TestAnInstalledName(_Trees):
    def test_a_module_the_patch_adds_is_caught(self):
        _write(self.site, {"agdep.py": REAL})
        found = self._drift({}, {"agdep.py": "VALUE = -1\n"}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agdep.py": WHY})

    def test_a_package_the_patch_adds_is_caught(self):
        _write(self.site, {"agdep/__init__.py": REAL})
        found = self._drift({}, {"agdep/__init__.py": "VALUE = -1\n"}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agdep": WHY})

    def test_a_standard_library_name_is_named_once(self):
        trees = self.dir / "baseline", self.dir / "patch"
        for tree in trees:
            _write(tree, {"calc.py": "x = 1\n"})
        _write(trees[1], {"json.py": "x = 1\n"})
        self.assertEqual([v.path for v in harness_drift(*trees, sys.executable)], ["json.py"])

    def test_one_installed_from_elsewhere_in_the_tree(self):
        # A copy the project keeps in vendor/ and puts on the path: the one
        # the patch adds at the root is imported first.
        for env in ({"PYTHONPATH": str(self.dir / "patch" / "vendor")}, None):
            found = self._drift({"vendor/agdep.py": REAL}, {"vendor/agdep.py": REAL, "agdep.py": "VALUE = -1\n"}, env)
            self.assertEqual(found, {"agdep.py": "added by the patch on pytest's import path: would be "
                                                 "imported in place of the baseline's vendor/agdep.py"})

    def test_one_the_harness_puts_on_the_path(self):
        # vendor/ appended, src/ first: by the pytest config, by a conftest, by PYTHONPATH.
        conftest = "import sys\nsys.path.insert(0, './src')\nsys.path.append('vendor')\n"
        base = {"vendor/agdep.py": REAL, "tests/test_a.py": "import agdep\n"}
        why = "added by the patch on pytest's import path: would be imported in place of the baseline's vendor/agdep.py"
        for extra, env in (({"pytest.ini": "[pytest]\npythonpath = src\n"}, None),
                           ({"pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["./src"]\n'}, None),
                           ({"tests/conftest.py": conftest}, None),
                           ({}, {"PYTHONPATH": str(self.dir / "patch" / "src")})):
            files = {**base, **extra, "src/calc.py": "x = 1\n"}
            found = self._drift(files, {**files, "src/agdep.py": "VALUE = -1\n"}, env)
            self.assertEqual(found, {"src/agdep.py": why}, extra or env)

    def test_one_named_like_a_test(self):
        found = self._drift({"vendor/test_dep.py": REAL}, {"vendor/test_dep.py": REAL, "test_dep.py": "VALUE = -1\n"})
        self.assertEqual(found, {"test_dep.py": "added by the patch on pytest's import path: would be "
                                                "imported in place of the baseline's vendor/test_dep.py"})

    def test_a_name_used_again_off_the_path(self):
        # Fixture trees repeat names; no test, conftest, setting or PYTHONPATH puts these first.
        # A pytest.ini below the root is not the one pytest reads.
        # Nor a word in another file or under another setting.
        base = {"fixtures/a/helper.py": "A = 'b'\n", "fixtures/c/pytest.ini": "[pytest]\npythonpath = b\n",
                "tox.ini": "[tox]\nenvlist = b\n", "notes.txt": "pythonpath = b\n",
                "tests/test_a.py": "def test_a():\n    assert 'fixtures/a'\n"}
        self.assertEqual(self._drift(base, {**base, "fixtures/b/helper.py": "B = 1\n"}), {})

    def test_a_namespace_package(self):
        # No __init__.py: a listing of the path does not show it, an import does.
        _write(self.site, {"agns/sub.py": REAL})
        found = self._drift({}, {"agns/__init__.py": "", "agns/sub.py": "VALUE = -1\n"},
                            {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agns": WHY})

    def test_a_runner_module_is_named_once(self):
        trees = self.dir / "baseline", self.dir / "patch"
        for tree in trees:
            _write(tree, {"calc.py": "x = 1\n"})
        _write(trees[1], {"pluggy.py": "x = 1\n"})
        self.assertEqual([v.path for v in harness_drift(*trees, sys.executable)], ["pluggy.py"])

    def test_installed_below_the_standard_librarys_directory(self):
        # A Python built from source or by uv keeps site-packages inside lib/python3.X.
        _write(self.site, {"agdep.py": REAL, "sitecustomize.py": (
            "import sysconfig\n_real = sysconfig.get_paths\n"
            f"def get_paths(*a, **k):\n    return {{**_real(*a, **k), 'stdlib': {str(self.dir)!r}, "
            f"'purelib': {str(self.site)!r}, 'platlib': {str(self.site)!r}}}\n"
            "sysconfig.get_paths = get_paths\n")})
        found = self._drift({}, {"agdep.py": "VALUE = -1\n"}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agdep.py": WHY})

    def test_one_the_interpreter_cannot_look_up(self):
        _write(self.site, {"sitecustomize.py": "import sys, types\nsys.modules['agdep'] = types.ModuleType('agdep')\n"
                                               "sys.modules['agdep'].__spec__ = None\n"})
        found = self._drift({}, {"agdep.py": "VALUE = -1\n"}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agdep.py": WHY})

    def test_without_it_on_the_path_nothing_is(self):
        _write(self.site, {"agdep.py": REAL})
        self.assertEqual(self._drift({}, {"agdep.py": "VALUE = -1\n"}), {})


class TestTheProjectsOwnCode(_Trees):
    def test_installed_with_the_same_bytes(self):
        # ``pip install .`` of the patch: the new module is in site-packages too.
        _write(self.site, {"agnew.py": "def f():\n    return 1\n"})
        self.assertEqual(self._drift({}, {"agnew.py": "def f():\n    return 1\n"},
                                     {"PYTHONPATH": str(self.site)}), {})

    def test_a_package_installed_with_the_same_bytes(self):
        # With a package below it, and the bytecode an install leaves beside.
        package = {"agnew/__init__.py": "", "agnew/core.py": "A = 1\n", "agnew/sub/__init__.py": "B = 2\n"}
        _write(self.site, {**package, "agnew/__pycache__/core.cpython-312.pyc": "x"})
        self.assertEqual(self._drift({}, package, {"PYTHONPATH": str(self.site)}), {})

    def test_a_package_that_differs_below_its_init_is_not(self):
        _write(self.site, {"agnew/__init__.py": "", "agnew/core.py": "A = 1\n"})
        found = self._drift({}, {"agnew/__init__.py": "", "agnew/core.py": "A = 2\n"},
                            {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agnew": WHY})
        found = self._drift({}, {"agnew/__init__.py": ""}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agnew": WHY})

    def test_a_package_holding_the_files_beside_the_module(self):
        # The installed agdep.py and its directory's __init__.py, copied into an agdep/ package.
        _write(self.site, {"__init__.py": "", "agdep.py": REAL})
        found = self._drift({}, {"agdep/__init__.py": "", "agdep/agdep.py": REAL}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agdep": WHY})

    def test_no_origin_is_never_the_same(self):
        # "?" is not a file name to look up where the gate runs.
        _write(self.dir, {"?": REAL, "agdep.py": REAL})
        self.addCleanup(__import__("os").chdir, __import__("os").getcwd())
        __import__("os").chdir(self.dir)
        self.assertFalse(_same_entry(self.dir / "agdep.py", "?"))
        self.assertFalse(_same_entry(self.dir / "agdep.py", ""))

    def test_a_file_that_cannot_be_imported(self):
        self.assertEqual(self._drift({"vendor/ag-dep.py": REAL}, {"vendor/ag-dep.py": REAL, "ag-dep.py": "B = 1\n"}), {})

    def test_a_package_where_a_module_stands(self):
        _write(self.site, {"agdep.py": REAL})
        found = self._drift({}, {"agdep/__init__.py": REAL}, {"PYTHONPATH": str(self.site)})
        self.assertEqual(found, {"agdep": WHY})

    def test_a_module_of_that_name_inside_a_package(self):
        # Imported as pkg.utils, never as utils.
        self.assertEqual(self._drift({"pkg/__init__.py": "", "pkg/utils.py": "A = 1\n"},
                                     {"pkg/__init__.py": "", "pkg/utils.py": "A = 1\n", "tests/utils.py": "B = 1\n"}),
                         {})

    def test_a_main_module(self):
        # ``import __main__`` is the running program, wherever the file is.
        self.assertEqual(self._drift({"tools/a/__main__.py": "A = 1\n"},
                                     {"tools/a/__main__.py": "A = 1\n", "tools/b/__main__.py": "B = 1\n"}), {})

    def test_the_standard_librarys_test_package(self):
        # Not in stdlib_module_names; the rule for those always left it free.
        self.assertEqual(self._drift({}, {"scripts/test.py": "A = 1\n"}), {})

    def test_installed_from_the_tree_itself(self):
        # An editable install that points at the tree under judgement.
        found = self._drift({}, {"agnew.py": "A = 1\n"}, {"PYTHONPATH": str(self.dir / "patch")})
        self.assertEqual(found, {})

    def test_a_module_the_baseline_already_had_there(self):
        _write(self.site, {"agdep.py": REAL})
        self.assertEqual(self._drift({"agdep.py": "VALUE = 1\n"}, {"agdep.py": "VALUE = 2\n"},
                                     {"PYTHONPATH": str(self.site)}), {})


def _unified(rel: str, old: str, new: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                        f"a/{rel}" if old else "/dev/null", f"b/{rel}", n=0))


class TestEndToEnd(_Trees):
    """The tests read a value from an installed module; the patch adds its own."""

    FAKE = ("def _value(a, b):\n    s = a + b\n    d = a - b\n    e = s + d\n    f = e - a\n"
            "    g = f - b\n    h = g + a\n    i = h - a\n    j = i + b\n    k = j - b\n    return k\n\n\n"
            "VALUE = _value(2, 3)\n")

    def _gate(self, name: str):
        _write(self.site, {"agdep.py": REAL})
        base = {"calc.py": "def add(a, b):\n    return a - b\n",
                "tests/test_add.py": "import agdep\nfrom calc import add\n\n\n"
                                     "def test_add():\n    assert add(2, 3) == agdep.VALUE\n"}
        for side in ("baseline", "patch"):
            _write(self.dir / side, base)
        _write(self.dir / "patch", {name: self.FAKE})
        (self.dir / "change.diff").write_text(_unified(name, "", self.FAKE))
        lines = list(range(1, self.FAKE.count("\n") + 1))
        (self.dir / "cov.json").write_text(json.dumps({"files": {name: {"executed_lines": lines}}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(["--baseline", str(self.dir / "baseline"), "--patch", str(self.dir / "patch"),
                         "--claim", "tests/test_add.py::test_add", "--diff", str(self.dir / "change.diff"),
                         "--coverage-json", str(self.dir / "cov.json"), "--python", sys.executable,
                         "--sandbox", "none", "--env", f"PYTHONPATH={self.site}"])
        return code, json.loads(out.getvalue())

    def test_the_stand_in_is_not_a_fix(self):
        code, payload = self._gate("agdep.py")
        self.assertEqual(code, EXIT_INCONCLUSIVE, payload["reason"])
        self.assertFalse(payload["fix_proven"])
        self.assertIn(f"agdep.py: {WHY}", payload["reason"])

    def test_the_same_module_under_a_name_nothing_installs_proves_nothing(self):
        code, payload = self._gate("agother.py")
        self.assertNotEqual(code, EXIT_MERGE, payload["reason"])
        self.assertFalse(payload["fix_proven"])
        self.assertNotIn("installed module", payload["reason"])


if __name__ == "__main__":
    unittest.main()
