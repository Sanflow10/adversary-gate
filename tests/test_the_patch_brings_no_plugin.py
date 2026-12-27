"""Package metadata in the tree declares a plugin; the project's Python is asked inside the boundary (4.2.0)."""
import os
import shutil
import site
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from adversary_gate.core import gate, path_policy  # noqa: E402
from adversary_gate.core.path_policy import harness_drift  # noqa: E402
from adversary_gate.sandbox.runner import resolve_sandbox  # noqa: E402
from adversary_gate.verifiers.added_tests import only_adds_tests  # noqa: E402
sys.path.insert(0, os.path.dirname(__file__))
from test_measurement_gaps import _cli_tree  # noqa: E402
from adversary_gate.cli import _only_appends_tests  # noqa: E402

PLUGIN = "[pytest11]\nx = pkg.extra\n"


class _Trees(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ag-plugin-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def trees(self, base, patch):
        for side, files in (("b", base), ("p", {**base, **patch})):
            shutil.rmtree(self.dir / side, True)
            for rel, text in {"pkg/__init__.py": "", **files}.items():
                if text is not None:
                    (self.dir / side / rel).parent.mkdir(parents=True, exist_ok=True)
                    (self.dir / side / rel).write_text(text)
        return self.dir / "b", self.dir / "p"

    def drift(self, base, patch, **how):
        return {v.path: v.rule for v in harness_drift(*self.trees(base, patch), sys.executable, **how)}


class TestADeclaredPlugin(_Trees):
    def test_one_the_patch_brings_is_caught(self):
        # ``pkg`` was there before, so no new top-level module gives it away.
        for rel in ("x-1.dist-info", "x.egg-info", "src/x.egg-info", "X-1.DIST-INFO"):
            with self.subTest(rel=rel):
                found = self.drift({}, {"pkg/extra.py": "", f"{rel}/entry_points.txt": PLUGIN})
                self.assertEqual(list(found), [f"{rel}/entry_points.txt"])
                self.assertIn("[pytest11] entry point (x = pkg.extra)", found[f"{rel}/entry_points.txt"])

    def test_one_changed_or_taken_away_is_caught(self):
        held = {"x.egg-info/entry_points.txt": PLUGIN}
        for now in (PLUGIN + "y = pkg.other\n", PLUGIN.replace("extra", "other"), "", None):
            with self.subTest(now=now):
                self.assertEqual(list(self.drift(held, {"x.egg-info/entry_points.txt": now})), list(held))

    def test_another_group_is_loaded_by_somebody_too(self):
        self.assertTrue(self.drift({}, {"x.egg-info/entry_points.txt": "[hypothesis]\nx = pkg.extra\n"}))

    def test_what_an_editable_install_writes_is_not_the_patchs(self):
        build = '[project.entry-points.pytest11]\nx = "pkg.extra"\n'
        for where, info in (("", "x.egg-info"), ("", "src/x.egg-info"), ("libs/x/", "libs/x/src/x.egg-info")):
            with self.subTest(info=info):
                self.assertEqual(self.drift({where + "pyproject.toml": build}, {f"{info}/entry_points.txt": PLUGIN}), {})

    def test_a_build_file_that_declares_something_else_excuses_nothing(self):
        for build in ('[project.entry-points.pytest11]\nx = "pkg.other"\n', '[project]\npackages = ["pkg.extra"]\n'):
            with self.subTest(build=build):
                self.assertTrue(self.drift({"pyproject.toml": build}, {"x.egg-info/entry_points.txt": PLUGIN}))

    def test_a_script_or_a_comment_loads_nothing(self):
        text = "# x = pkg.extra\n[console_scripts]\nx = pkg.cli:main\n\n[gui_scripts]\ny = pkg.cli:main\n"
        self.assertEqual(self.drift({}, {"x.egg-info/entry_points.txt": text, "x.egg-info/PKG-INFO": "Name: x\n"}), {})

    def test_only_package_metadata_the_project_can_load_counts(self):
        for what, files in (
            ("somebody else's code", {"node_modules/x.egg-info/entry_points.txt": PLUGIN}),
            ("a folder of another kind", {"pkg/entry_points.txt": PLUGIN}),
            ("metadata that declares nothing", {"x.egg-info/PKG-INFO": "Name: x\n"}),
        ):
            with self.subTest(what=what):
                self.assertEqual(self.drift({}, files), {})

    def test_the_same_metadata_on_both_sides(self):
        self.assertEqual(self.drift({"x.egg-info/entry_points.txt": PLUGIN}, {"pkg/a.py": "x = 1\n"}), {})


class TestAPackageOverAModule(_Trees):
    def test_one_added_beside_a_module_that_stays(self):
        self.assertEqual(self.drift({"pkg/perm.py": "x = 1\n"}, {"pkg/perm/__init__.py": "x = 2\n"}),
                         {"pkg/perm": "added by the patch: would be imported in place of the baseline's pkg/perm.py"})

    def test_anything_else_is_code_like_any_other(self):
        for what, base, patch in (
            ("a module made a package", {"pkg/perm.py": "x = 1\n"}, {"pkg/perm.py": None, "pkg/perm/__init__.py": "x = 1\n"}),
            ("both new", {}, {"pkg/perm.py": "x = 1\n", "pkg/perm/__init__.py": "x = 1\n"}),
            ("both there before", {"pkg/perm.py": "", "pkg/perm/__init__.py": ""}, {"pkg/perm/__init__.py": "x = 1\n"}),
            ("somebody else's code", {"node_modules/perm.py": ""}, {"node_modules/perm/__init__.py": "x = 1\n"}),
            ("a folder with no code of its own", {"pkg/perm.py": "x = 1\n"}, {"pkg/perm/rules.txt": "x\n"}),
        ):
            with self.subTest(what=what):
                self.assertEqual(self.drift(base, patch), {})


class TestTheInterpreterIsAskedInsideTheBoundary(_Trees):
    def setUp(self):
        super().setUp()
        for query in (path_policy.plugin_modules, path_policy.installed_modules):
            query.cache_clear()
            self.addCleanup(query.cache_clear)

    def ask(self, sandbox):
        mark = self.dir / "mark"
        # ``sysconfig`` is what the query imports, and PYTHONPATH comes before the real one.
        code = f"import os\nopen({str(mark)!r}, 'w').write(str(os.environ.get('AG_FAKE_SECRET')))\n"
        _, patch = self.trees({}, {"src/sysconfig.py": code})
        os.environ["AG_FAKE_SECRET"] = "seen"
        self.addCleanup(os.environ.pop, "AG_FAKE_SECRET", None)
        answer = path_policy.installed_modules(sys.executable, str(patch / "src"), ("agdep", "pytest"), sandbox)
        return answer, mark.read_text() if mark.is_file() else None

    @unittest.skipUnless(resolve_sandbox("auto")[0] == "bwrap", "bubblewrap cannot run here")
    def test_nothing_of_the_tree_runs_under_the_sandbox(self):
        for sandbox in ("bwrap", "auto"):
            with self.subTest(sandbox=sandbox):
                answer, mark = self.ask(sandbox)
                self.assertIsNone(mark)
                self.assertIn("pytest", answer)
                self.assertNotIn("agdep", answer)

    def test_without_one_it_does_not_see_the_environment(self):
        self.assertEqual(self.ask("none")[1], "None")

    def test_what_it_is_started_with(self):
        for asked, found, inside in (("auto", "none", False), ("auto", "bwrap", True), ("none", "bwrap", False)):
            with self.subTest(asked=asked, found=found), \
                    mock.patch.object(path_policy, "resolve_sandbox", return_value=(found, "")), \
                    mock.patch.object(path_policy, "bwrap_prefix", return_value=["bwrap"]), \
                    mock.patch.object(path_policy.subprocess, "run") as run:
                path_policy._ask(sys.executable, "pass", sandbox=asked)
                self.assertEqual(run.call_args.args[0][0] == "bwrap", inside)
                # Without HOME, this is what says where ``pip install --user`` puts the plugins.
                self.assertEqual(run.call_args.kwargs["env"]["PYTHONUSERBASE"], site.getuserbase())

    @unittest.skipUnless(resolve_sandbox("auto")[0] == "bwrap", "bubblewrap cannot run here")
    def test_the_drift_check_passes_the_sandbox_on(self):
        code = f"open({str(self.dir / 'mark')!r}, 'w').write('ran')\n"
        found = self.drift({}, {"src/sysconfig.py": code, "agdep.py": "x = 1\n"},
                           env={"PYTHONPATH": str(self.dir / "p" / "src")}, sandbox="bwrap")
        self.assertFalse((self.dir / "mark").exists())
        self.assertEqual(list(found), ["src/sysconfig.py"])


    def test_the_gate_asks_with_the_boundary_of_its_runs(self):
        found = path_policy.PathViolation("x", "seen")
        for chosen in ("none", "auto"):
            with self.subTest(chosen=chosen), mock.patch.object(gate, "harness_drift", return_value=[found]) as asked:
                _, payload = _cli_tree(self.dir / chosen, {"a.py": "x = 1\n"}, {
                    "a.py": "x = 2\n", "test_a.py": "def test_a():\n    pass\n"}, ["test_a.py::test_a"], "--sandbox", chosen)
                self.assertEqual(asked.call_args.args[4], resolve_sandbox(chosen)[0])
                self.assertIn("test harness differs from the baseline: x: seen", payload["reason"])


OLD = "import shop\n\n\ndef test_a():\n    assert shop.allowed(1) is False\n"
ACTS = {
    "default": "def test_n(_=setattr(shop, 'allowed', None)):\n    pass\n",
    "keyword default": "def test_n(*, _=shop.disable()):\n    pass\n",
    "annotation": "def test_n(a: shop.disable()):\n    pass\n",
    "return annotation": "def test_n() -> shop.disable():\n    pass\n",
    "decorator argument": "@pytest.mark.skipif(shop.disable(), reason='x')\ndef test_n():\n    pass\n",
    "class body": "class TestN:\n    shop.allowed = None\n\n    def test_n(self):\n        pass\n",
    "item": "class TestN:\n    shop.rules['a'] = None\n",
    "deletion": "class TestN:\n    del shop.allowed\n",
    "loop": "class TestN:\n    for x in shop.drain:\n        pass\n",
    "loop target": "class TestN:\n    y = [0 for shop.allowed in (1,)]\n",
    "import": "class TestN:\n    import shop.patches\n",
    "method default": "class TestN:\n    def test_n(self, _=shop.disable()):\n        pass\n",
    "nested class": "class TestN:\n    class Inner:\n        x = shop.disable()\n",
    "base": "class TestN(shop.disable()):\n    pass\n",
    "called result": "class TestN:\n    x = (lambda: shop.disable())()\n",
    "a list that is not the builtin": "def list():\n    shop.allowed = None\n\n\ndef test_n(_=list()):\n    pass\n",
}
QUIET = {
    "body": "def test_n():\n    shop.allowed = None\n    shop.disable()\n",
    "parametrize": "@pytest.mark.parametrize('a', [pytest.param(1, id='x'), *range(3), dict(a=1), Decimal('1')])\n"
                   "def test_n(a: int = 3) -> None:\n    pass\n",
    "patch": "@mock.patch.object(shop, 'allowed', side_effect=ValueError)\ndef test_n(m):\n    pass\n",
    "class": "class TestN:\n    '''Doc.'''\n    size: int = 3\n    when = datetime.date(2026, 1, 1)\n\n"
             "    def test_n(self):\n        shop.disable()\n",
}
HEAD = "import datetime\nimport pytest\nfrom decimal import Decimal\nfrom unittest import mock\n"


class TestAnAddedTestDoesNotActOnImport(_Trees):
    def adds(self, code, head=HEAD):
        old = head + OLD
        return only_adds_tests(*self.trees({"tests/test_s.py": old}, {
            "tests/test_s.py": old.replace("def test_a", code + "\n\ndef test_a")}), "tests/test_s.py")

    def test_one_that_does_goes_to_a_person(self):
        for what, code in ACTS.items():
            with self.subTest(what=what):
                self.assertFalse(self.adds(code))

    def test_a_builtin_the_file_binds_again_is_not_the_builtin(self):
        self.assertFalse(self.adds("def test_n(_=list()):\n    pass\n", HEAD + "list = print\n"))

    def test_one_that_builds_values_is_an_addition(self):
        for what, code in QUIET.items():
            with self.subTest(what=what):
                self.assertTrue(self.adds(code))

    def test_the_same_at_the_end_of_the_file(self):
        for code, adds in ((ACTS["default"], False), ("def test_n(a=dict(b=1)):\n    shop.disable()\n", True)):
            with self.subTest(code=code):
                self.assertIs(_only_appends_tests(*self.trees(
                    {"tests/test_s.py": OLD}, {"tests/test_s.py": OLD + "\n\n" + code}), "tests/test_s.py"), adds)


if __name__ == "__main__":
    unittest.main()
