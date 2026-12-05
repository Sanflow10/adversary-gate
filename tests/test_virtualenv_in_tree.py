"""A virtualenv git ignores is not code the patch wrote (4.0.0)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from adversary_gate.core.path_policy import changed_outside_tests  # noqa: E402
from adversary_gate.verifiers.strength import classify_changes  # noqa: E402

SITE = "lib/python3.12/site-packages/"
ELF = "\x7fELF\x02\x01\x01"


class _Checkout(unittest.TestCase):
    def setUp(self):
        top = Path(tempfile.mkdtemp(prefix="ag-venv-"))
        self.addCleanup(shutil.rmtree, top, True)
        self.before, self.after = top / "before", top / "after"
        for side in (self.before, self.after):
            self.write(side, {"calc.py": "x = 1\n", "same.py": "x = 1\n"})
        self.write(self.after, {"calc.py": "x = 2\n"})

    def write(self, root, files):
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def changed(self, files, ignore="", diff=("calc.py",), key="changed_files"):
        self.write(self.after, files)
        subprocess.run(["git", "init", "-q", str(self.after)], check=True, capture_output=True)
        self.write(self.after, {".gitignore": ignore})
        return classify_changes(self.before, self.after, diff)[key]


class TestAnIgnoredVirtualenvIsLeftOut(_Checkout):
    def test_each_usual_folder(self):
        for name in (".venv", "venv", "env", "tools/.venv", ".tox/py312"):
            with self.subTest(name):
                files = {f"{name}/pyvenv.cfg": "home = /usr\n", f"{name}/{SITE}six.py": "y = 1\n"}
                self.assertEqual(self.changed(files, ignore=f"/{name}/\n"), ["calc.py"])
                shutil.rmtree(self.after / name)

    def test_a_script_beside_the_interpreter(self):
        for name in (".venv", "venv"):
            with self.subTest(name):
                files = {f"{name}/pyvenv.cfg": "", f"{name}/bin/activate_this.py": "y = 1\n"}
                self.assertEqual(self.changed(files, ignore=f"{name}/\n"), ["calc.py"])
                shutil.rmtree(self.after / name)

    def test_its_interpreter_and_compiled_modules(self):
        files = {".venv/pyvenv.cfg": "", ".venv/bin/python": ELF, f".venv/{SITE}fast.so": ELF}
        self.assertEqual(self.changed(files, ignore=".venv/\n", key="foreign_changed_files"), [])

    def test_the_ignore_file_uv_writes_inside(self):
        files = {".venv/pyvenv.cfg": "", ".venv/.gitignore": "*\n", f".venv/{SITE}six.py": "y = 1\n"}
        self.assertEqual(self.changed(files), ["calc.py"])


class TestTheLockUvHolds(_Checkout):
    def test_it_is_not_a_list_of_dependencies(self):
        self.write(self.after, {".venv/pyvenv.cfg": "", ".venv/.lock": "", "uv.lock": "", "app/uv.lock": ""})
        self.assertEqual(changed_outside_tests(self.before, self.after), ["app/uv.lock", "uv.lock"])


class TestWhatThePatchCouldWriteStillCounts(_Checkout):
    """Each of these folders claims to be a virtualenv and holds code that could land or be imported."""

    def test_code_git_would_commit(self):
        files = {".venv/pyvenv.cfg": "", f".venv/{SITE}six.py": "y = 1\n"}
        self.assertEqual(self.changed(files), [f".venv/{SITE}six.py", "calc.py"])

    def test_code_the_diff_names(self):
        files = {".venv/pyvenv.cfg": "", f".venv/{SITE}six.py": "y = 1\n", f".venv/{SITE}seven.py": "y = 1\n"}
        self.assertEqual(self.changed(files, ignore=".venv/\n", diff=("calc.py", f".venv/{SITE}six.py")),
                         [f".venv/{SITE}six.py", "calc.py"])

    def test_compiled_code_the_diff_names_or_git_would_commit(self):
        so = f".venv/{SITE}fast.so"
        files = {".venv/pyvenv.cfg": "", so: ELF}
        self.assertEqual(self.changed(files, key="foreign_changed_files"), [so])
        self.assertEqual(self.changed(files, ignore=".venv/\n", diff=None, key="foreign_changed_files"), [so])
        self.assertEqual(self.changed(files, ignore=".venv/\n", diff=("calc.py", so), key="foreign_changed_files"),
                         [so])

    def test_a_package_named_like_a_part_of_one(self):
        # ``from lib import impl``, ``from env.bin import impl``: an ignored
        # ``pyvenv.cfg`` does not turn the project's own package into one.
        for cfg, rel in (("pyvenv.cfg", "lib/impl.py"), ("env/pyvenv.cfg", "env/bin/impl.py"),
                         ("env/pyvenv.cfg", "env/lib/impl.py")):
            with self.subTest(rel):
                self.assertEqual(self.changed({cfg: "", rel: "y = 1\n"}, ignore="pyvenv.cfg\nlib/\nenv/\n"),
                                 ["calc.py", rel])
                (self.after / rel).unlink()

    def test_a_venv_an_import_reaches(self):
        # ``from tools.venv.lib import impl``; and a package shadows the standard library's ``venv``.
        for files in ({"tools/venv/pyvenv.cfg": "", "tools/venv/lib/impl.py": "y = 1\n"},
                      {"venv/pyvenv.cfg": "", "venv/__init__.py": "", "venv/lib/impl.py": "y = 1\n"}):
            with self.subTest(sorted(files)[0]):
                self.assertIn(next(rel for rel in files if rel.endswith("impl.py")),
                              self.changed(files, ignore="venv/\n"))

    def test_code_in_a_checkout_whose_own_folder_has_a_dot(self):
        top = self.after.with_name(".after")
        self.after.rename(top)
        self.after = top
        self.assertEqual(self.changed({"pyvenv.cfg": "", "lib/impl.py": "y = 1\n"}, ignore="lib/\n"),
                         ["calc.py", "lib/impl.py"])

    def test_code_beside_the_parts(self):
        files = {".venv/pyvenv.cfg": "", ".venv/impl.py": "y = 1\n"}
        self.assertEqual(self.changed(files, ignore=".venv/\n"), [".venv/impl.py", "calc.py"])

    def test_a_folder_with_no_pyvenv_cfg(self):
        self.assertEqual(self.changed({f".venv/{SITE}six.py": "y = 1\n"}, ignore=".venv/\n"),
                         [f".venv/{SITE}six.py", "calc.py"])

    def test_with_nothing_to_say_what_git_ignores(self):
        files = {".venv/pyvenv.cfg": "", f".venv/{SITE}six.py": "y = 1\n"}
        both = [f".venv/{SITE}six.py", "calc.py"]
        with self.subTest("no diff"):
            self.assertEqual(self.changed(files, ignore=".venv/\n", diff=None), both)
        with self.subTest("git not installed"), mock.patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(classify_changes(self.before, self.after, ("calc.py",))["changed_files"], both)
        shutil.rmtree(self.after / ".git")
        with self.subTest("not a checkout"):
            self.assertEqual(classify_changes(self.before, self.after, ("calc.py",))["changed_files"], both)


if __name__ == "__main__":
    unittest.main()
