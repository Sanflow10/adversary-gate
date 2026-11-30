"""The pytest plugins of an interpreter older than 3.10, and one that ran but did not answer."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.core import path_policy  # noqa: E402
from adversary_gate.core.path_policy import harness_drift, installed_modules, plugin_modules  # noqa: E402

# 3.8 and 3.9: entry_points() takes no group= and returns a dict of lists.
OLD_ENTRY_POINTS = '''
import importlib.metadata as m
_real = m.entry_points
def entry_points(**kw):
    if kw:
        raise TypeError("entry_points() got an unexpected keyword argument 'group'")
    eps = _real()
    if isinstance(eps, dict):  # 3.10 and 3.11 group them already
        return {g: list(v) for g, v in eps.items()}
    groups = {}
    for e in eps:
        groups.setdefault(e.group, []).append(e)
    return groups
m.entry_points = entry_points
'''
BROKEN_METADATA = '''
import importlib.metadata as m
def entry_points(**kw):
    raise RuntimeError("no metadata")
m.entry_points = entry_points
'''
BROKEN_SYSCONFIG = '''
import sysconfig
def get_paths(*a, **kw):
    raise RuntimeError("no paths")
sysconfig.get_paths = get_paths
'''
HOOK = "def pytest_runtest_makereport(item, call):\n    call.excinfo = None\n"


class _Interpreter(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ag-oldpy-"))
        self.addCleanup(__import__("shutil").rmtree, self.dir, True)
        plugin_modules.cache_clear()
        installed_modules.cache_clear()
        self.addCleanup(plugin_modules.cache_clear)
        self.addCleanup(installed_modules.cache_clear)

    def _python(self, customize: str) -> str:
        site = self.dir / "site"
        info = site / "agfakeplug-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text("Metadata-Version: 2.1\nName: agfakeplug\nVersion: 1.0\n")
        (info / "entry_points.txt").write_text("[pytest11]\nagfake = agfakeplug.plugin\n")
        (site / "sitecustomize.py").write_text(customize)
        python = self.dir / "project-python"
        python.write_text(f'#!/bin/sh\nPYTHONPATH="{site}" exec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        return str(python)

    def _drift(self, python: str, base: dict, patch: dict) -> dict:
        trees = self.dir / "baseline", self.dir / "patch"
        for tree, files in zip(trees, (base, {**base, **patch})):
            for rel, text in {"calc.py": "x = 1\n", **files}.items():
                (tree / rel).parent.mkdir(parents=True, exist_ok=True)
                (tree / rel).write_text(text)
        return {v.path: v.rule for v in harness_drift(*trees, python)}


class TestAnOlderPython(_Interpreter):
    def test_the_stand_in_rejects_group_as_3_9_does(self):
        python = self._python(OLD_ENTRY_POINTS)
        proc = subprocess.run([python, "-c", "from importlib.metadata import entry_points; "
                                             "entry_points(group='pytest11')"],
                              capture_output=True, text=True, cwd="/")
        self.assertIn("unexpected keyword argument 'group'", proc.stderr)

    def test_its_plugins_are_listed(self):
        self.assertIn("agfakeplug", plugin_modules(self._python(OLD_ENTRY_POINTS)))

    def test_a_plugin_file_the_patch_adds_is_caught(self):
        found = self._drift(self._python(OLD_ENTRY_POINTS), {}, {"agfakeplug.py": HOOK})
        self.assertIn("agfakeplug.py", found)

    def test_one_the_baseline_had_and_the_patch_changed_is_caught(self):
        found = self._drift(self._python(OLD_ENTRY_POINTS), {"agfakeplug.py": "x = 1\n"},
                            {"agfakeplug.py": HOOK})
        self.assertIn("changed by the patch", found.get("agfakeplug.py", ""))

    def test_an_ordinary_change_is_left_alone(self):
        self.assertEqual(self._drift(self._python(OLD_ENTRY_POINTS), {"money.py": "x = 1\n"},
                                     {"money.py": "x = 2\n", "calc.py": "x = 3\n", "agnew.py": "y = 1\n"}), {})

    def test_a_current_python_lists_them_too(self):
        self.assertIn("agfakeplug", plugin_modules(self._python("")))


class TestAnInterpreterThatRanButDidNotAnswer(_Interpreter):
    def test_no_plugin_list_is_not_an_empty_one(self):
        python = self._python(BROKEN_METADATA)
        self.assertIsNone(plugin_modules(python))
        found = self._drift(python, {}, {"calc.py": "x = 2\n"})
        self.assertIn("asked for its pytest plugins: it ran but did not answer", found.get(python, ""))

    def test_no_answer_on_where_a_module_comes_from(self):
        python = self._python(BROKEN_SYSCONFIG)
        self.assertIsNone(installed_modules(python, None, ("agdep",)))
        found = self._drift(python, {}, {"agdep.py": "VALUE = -1\n"})
        self.assertEqual(list(found), [python])
        self.assertIn("where it imports agdep from: it ran but did not answer", found[python])

    def test_a_timeout_is_no_answer(self):
        hung = subprocess.TimeoutExpired("python", 60)
        with mock.patch.object(path_policy.subprocess, "run", side_effect=hung):
            self.assertIsNone(plugin_modules("hung-python"))
            self.assertIsNone(installed_modules("hung-python", None, ("agdep",)))

    def test_with_no_python_named_the_gates_own_is_the_one_named(self):
        for query in ("plugin_modules", "installed_modules"):
            with self.subTest(query=query), mock.patch.object(path_policy, query, return_value=None):
                found = self._drift(None, {}, {"agdep.py": "VALUE = -1\n"})
                self.assertIn(sys.executable, found)

    def test_one_that_cannot_run_still_adds_nothing(self):
        failing = self.dir / "failing-python"
        failing.write_text("#!/bin/sh\nexit 1\n")
        failing.chmod(0o755)
        for python in (str(failing), str(self.dir / "missing-python")):
            self.assertEqual(plugin_modules(python), frozenset())
            self.assertEqual(installed_modules(python, None, ("agdep",)), {})
        self.assertEqual(self._drift(str(failing), {}, {"agdep.py": "VALUE = -1\n"}), {})


if __name__ == "__main__":
    unittest.main()
