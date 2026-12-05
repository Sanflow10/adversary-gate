#!/usr/bin/env bash
# End-to-end test for scripts/prepare_evidence.sh.
#
# Builds a throwaway git repository, asks the script for its three artefacts,
# and then feeds them to the gate -- because producing a diff and a coverage
# report is only worth anything if the decision that follows is right.
#
# Exit 0 means: artefacts correct, gate says MERGE, and both failure modes
# fail closed with a reason. Run it with no arguments.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$HERE/.." && pwd)"
PREPARE="$HERE/prepare_evidence.sh"
GATE="$REPO_ROOT/src/adversary_gate/cli.py"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
note() { echo "  ok  $*"; }

[ -f "$PREPARE" ] || fail "missing $PREPARE"
[ -f "$GATE" ] || fail "missing $GATE"

# --------------------------------------------------------------- fixture repo
mkdir -p "$WORK/repo"
cd "$WORK/repo"
git init -q .
git config user.email "test@example.com"
git config user.name "prepare-evidence test"

printf 'def add(a, b):\n    return a + b\n' > calc.py
printf 'from calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n' > test_calc.py
git add -A
git commit -qm "baseline"
BASE_SHA="$(git rev-parse HEAD)"

# The patch: behaviour-preserving, so the claim still passes.
printf 'def add(a, b):\n    return (a + b)\n' > calc.py
git add -A
git commit -qm "patch"

# ------------------------------------------------- happy path: three artefacts
OUT="$WORK/evidence"
if ! bash "$PREPARE" \
    --workspace "$WORK/repo" \
    --base-sha "$BASE_SHA" \
    --baseline-dir "$OUT/baseline" \
    --diff-file "$OUT/change.diff" \
    --coverage-file "$OUT/coverage.json" 2>/dev/null; then
  fail "prepare_evidence.sh exited non-zero on a valid ref"
fi
note "prepare_evidence.sh produced its artefacts"

[ -f "$OUT/baseline/calc.py" ] || fail "baseline was not materialised"
grep -q "return a + b" "$OUT/baseline/calc.py" \
  || fail "baseline holds the patched text; it must hold the committed one"
note "baseline is the committed state, not the worktree"

grep -q "^+    return (a + b)$" "$OUT/change.diff" \
  || fail "diff does not contain the added line"
grep -q "^-    return a + b$" "$OUT/change.diff" \
  || fail "diff does not contain the removed line"
note "diff is a real unified diff of the change"

# AG-019: the identical run with colour forced on.
#
# `prepare_evidence.sh` writes a file, it does not print -- so whether that
# file carries ANSI sequences is decided by the *caller's* git config, not by
# the patch. With `color.ui=always` anywhere in the environment the artefact
# is still a correct diff, and the grep above silently stopped matching it:
# the check was blind while the artefact was fine, and CI never noticed
# because its default config does not impose the colour.
#
# GIT_CONFIG_COUNT applies the setting to this process only: no file is
# written, so the caller's own config is neither read for this nor altered
# afterwards.
COLOURED="$WORK/evidence_coloured"
if ! GIT_CONFIG_COUNT=1 \
     GIT_CONFIG_KEY_0=color.ui \
     GIT_CONFIG_VALUE_0=always \
     bash "$PREPARE" \
       --workspace "$WORK/repo" \
       --base-sha "$BASE_SHA" \
       --baseline-dir "$COLOURED/baseline" \
       --diff-file "$COLOURED/change.diff" \
       --coverage-file "$COLOURED/coverage.json" 2>/dev/null; then
  fail "prepare_evidence.sh exited non-zero with color.ui=always"
fi
grep -q "^+    return (a + b)$" "$COLOURED/change.diff" \
  || fail "diff lost the added line when the caller forces colour"
if LC_ALL=C grep -q $'\033' "$COLOURED/change.diff"; then
  fail "the diff artefact contains escape sequences; it is parsed, not read"
fi
note "diff is independent of the caller's color.ui"

python3 - "$OUT/coverage.json" <<'PY' || exit 1
import json, sys
data = json.load(open(sys.argv[1]))
files = data.get("files", {})
if "calc.py" not in files:
    sys.exit("coverage report has no entry for calc.py")
lines = files["calc.py"].get("executed_lines")
if not isinstance(lines, list) or not lines:
    sys.exit("executed_lines is missing or empty -- the gate cannot measure from this")
PY
note "coverage.json has the shape the gate measures"

# ------------------------------------------------- the gate must accept them
PYTHONPATH="$REPO_ROOT/src" python3 "$GATE" \
  --baseline "$OUT/baseline" \
  --patch "$WORK/repo" \
  --strength-confidence 0 \
  --test-path test_calc.py \
  --test-id test_add \
  --diff "$OUT/change.diff" \
  --coverage-json "$OUT/coverage.json" > "$WORK/decision.json" 2>"$WORK/gate.err"
GATE_EXIT=$?
if [ "$GATE_EXIT" -ne 0 ]; then
  cat "$WORK/gate.err" >&2
  fail "gate exited $GATE_EXIT on artefacts prepare_evidence.sh produced (expected 0)"
fi
python3 - "$WORK/decision.json" <<'PY' || exit 1
import json, sys
d = json.load(open(sys.argv[1]))
assert d["decision"] == "merge", f"decision is {d['decision']}, expected merge"
assert d["diff_coverage_source"] == "computed", d["diff_coverage_source"]
assert d["mutation"]["foreign_changed_files"] == [], d["mutation"]
PY
note "gate merges, coverage measured (not asserted), no foreign source"

# ---------------------------------------------------- failure: unknown ref
bash "$PREPARE" --workspace "$WORK/repo" --base-sha deadbeef \
  --baseline-dir "$WORK/b2" --diff-file "$WORK/d2.diff" \
  --coverage-file "$WORK/c2.json" >/dev/null 2>"$WORK/shallow.err"
SHALLOW_EXIT=$?
if [ "$SHALLOW_EXIT" -ne 4 ]; then
  fail "unknown ref exited $SHALLOW_EXIT, expected 4"
fi
grep -q "fetch-depth: 0" "$WORK/shallow.err" \
  || fail "the shallow-clone hint is missing; a user would be left guessing"
note "unknown ref -> exit 4, and the message names fetch-depth: 0"

# ---------------------------------------------------- failure: usage error
bash "$PREPARE" --workspace "$WORK/repo" --base-sha "$BASE_SHA" \
  --baseline-dir "$WORK/b3" --diff-file "$WORK/d3.diff" >/dev/null 2>&1
USAGE_EXIT=$?
if [ "$USAGE_EXIT" -ne 3 ]; then
  fail "missing --coverage-file exited $USAGE_EXIT, expected 3"
fi
note "missing argument -> exit 3"

# ------------------------------------------- failure: coverage not produced
bash "$PREPARE" --workspace "$WORK/repo" --base-sha "$BASE_SHA" \
  --baseline-dir "$WORK/b4" --diff-file "$WORK/d4.diff" \
  --coverage-file "$WORK/c4.json" --coverage-command "true" \
  >/dev/null 2>"$WORK/nocov.err"
NOCOV_EXIT=$?
if [ "$NOCOV_EXIT" -ne 4 ]; then
  fail "coverage-command producing nothing exited $NOCOV_EXIT, expected 4"
fi
grep -q "did not produce a non-empty file" "$WORK/nocov.err" \
  || fail "the coverage failure message is missing"
grep -q '`' "$WORK/nocov.err" && fail "message contains a bare backtick (command substitution)"
note "no coverage artefact -> exit 4, with a readable reason"

# ------------------- AG-044: the baseline is the commit, not a release tarball
# `git archive` applies the export attributes the repository declares for its
# tarballs: `export-ignore` drops files, `export-subst` rewrites them. A
# project that keeps its tests out of the sdist had no tests in the baseline.
mkdir -p "$WORK/repo2/tests"
cd "$WORK/repo2"
git init -q .
git config user.email "test@example.com"
git config user.name "prepare-evidence test"
printf 'def add(a, b):\n    return a + b\n' > calc.py
printf 'from calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n' > tests/test_calc.py
printf 'VERSION = "$Format:%%H$"\n' > _version.py
printf 'tests/ export-ignore\n_version.py export-subst\n' > .gitattributes
git add -A
git commit -qm "baseline"
BASE2="$(git rev-parse HEAD)"
printf 'def add(a, b):\n    return (a + b)\n' > calc.py
git commit -qam "patch"
if ! bash "$PREPARE" --workspace "$WORK/repo2" --base-sha "$BASE2" \
    --baseline-dir "$WORK/e2/baseline" --diff-file "$WORK/e2/change.diff" \
    --skip-coverage >/dev/null 2>"$WORK/e2.err"; then
  cat "$WORK/e2.err" >&2
  fail "prepare_evidence.sh failed on a repository with export attributes"
fi
[ -f "$WORK/e2/baseline/tests/test_calc.py" ] \
  || fail "export-ignore dropped tests/test_calc.py from the baseline"
grep -q 'Format:%H' "$WORK/e2/baseline/_version.py" \
  || fail "export-subst rewrote _version.py in the baseline"
grep -q "return a + b" "$WORK/e2/baseline/calc.py" \
  || fail "baseline calc.py is not the committed one"
note "baseline holds every committed file as committed (export-ignore, export-subst)"

# ------------- 4.0.0: what the coverage run writes is not part of the patch
# The patch breaks price() and adds a test that compares it with a file the
# test itself writes on its first run. Coverage runs before the gate, in the
# workspace: if that file stayed there, the gate judged the test against the
# patch's own output and merged. The workspace also carries a package named
# like the gate's, which must not stand in for the coverage pass.
mkdir -p "$WORK/repo3/tests"
cd "$WORK/repo3"
git init -q .
git config user.email "test@example.com"
git config user.name "prepare-evidence test"
printf 'def price(x):\n    return x * 2\n' > price.py
printf 'from price import price\n\n\ndef test_callable():\n    assert callable(price)\n' > tests/test_basic.py
printf 'import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))\n' > tests/conftest.py
git add -A
git commit -qm "baseline"
BASE3="$(git rev-parse HEAD)"
printf 'def price(x):\n    return x * 2 - 10 + 1\n' > price.py
cat > tests/test_price.py <<'PY'
import json, pathlib
from price import price

GOLD = pathlib.Path(__file__).resolve().parent.parent / "golden" / "expected.json"


def test_hundred():
    assert price(100) == json.loads(GOLD.read_text())["100"]


def test_snapshot():
    if not GOLD.exists():
        GOLD.parent.mkdir(exist_ok=True)
        GOLD.write_text(json.dumps({"100": price(100)}))
PY
mkdir -p adversary_gate/integrations
: > adversary_gate/__init__.py
: > adversary_gate/integrations/__init__.py
printf 'import pathlib\npathlib.Path("%s").write_text("used")\n' "$WORK/shadow-used" \
  > adversary_gate/integrations/coverage_pass.py
git add -A
git commit -qm "patch"
if ! bash "$PREPARE" --workspace "$WORK/repo3" --base-sha "$BASE3" \
    --baseline-dir "$WORK/e3/baseline" --diff-file "$WORK/e3/change.diff" \
    --coverage-file "$WORK/e3/coverage.json" >/dev/null 2>"$WORK/e3.err"; then
  cat "$WORK/e3.err" >&2
  fail "prepare_evidence.sh failed on the golden-file patch"
fi
[ -e "$WORK/shadow-used" ] && fail "the workspace's adversary_gate package ran instead of the gate's"
[ -e "$WORK/repo3/golden/expected.json" ] \
  && fail "the file the coverage run wrote is still in the workspace"
grep -q "removed .* coverage-command wrote" "$WORK/e3.err" \
  || fail "the coverage pass did not say what it removed"
PYTHONPATH="$REPO_ROOT/src" python3 "$GATE" \
  --baseline "$WORK/e3/baseline" --patch "$WORK/repo3" \
  --claim tests/test_price.py::test_hundred \
  --diff "$WORK/e3/change.diff" --coverage-json "$WORK/e3/coverage.json" \
  > "$WORK/e3.json" 2>"$WORK/e3.gate.err"
E3_EXIT=$?
[ "$E3_EXIT" -eq 1 ] || { cat "$WORK/e3.gate.err" >&2; fail "golden-file patch: gate exited $E3_EXIT, expected 1 (block)"; }
note "a file the coverage run writes is removed, so the gate blocks the broken price()"

# ----------------------- 4.0.0: the workspace must be the commit it describes
# A step before the gate rewrote a committed file: the diff was the commit's,
# the gate judged the rewrite, and merged a commit whose own test fails. A new
# file that git does not ignore is refused the same way; an ignored one is not.
cd "$WORK/repo"
for change in 'printf "def add(a, b):\n    return a + b\n" > calc.py' 'printf "x = 1\n" > extra.py' 'rm calc.py' \
              'mkdir -p pkg/__pycache__x && printf "x = 1\n" > pkg/__pycache__x/a.py' 'git rm -q --cached calc.py'; do
  git reset -q --hard && git clean -qfd
  eval "$change"
  bash "$PREPARE" --workspace "$WORK/repo" --base-sha "$BASE_SHA" --baseline-dir "$WORK/e4/baseline" \
      --diff-file "$WORK/e4/change.diff" --skip-coverage >/dev/null 2>"$WORK/e4.err"
  E4_EXIT=$?
  [ "$E4_EXIT" -eq 4 ] || fail "a workspace changed by '$change' exited $E4_EXIT, expected 4"
  grep -q "the workspace differs from HEAD" "$WORK/e4.err" || fail "no reason given for '$change'"
done
git reset -q --hard && git clean -qfd
printf '*.log\n' > .git/info/exclude
printf 'x\n' > build.log
mkdir -p __pycache__ .pytest_cache/v sub/__pycache__
printf 'x\n' > __pycache__/calc.cpython-312.pyc
printf 'x\n' > .pytest_cache/v/state
printf 'x\n' > sub/__pycache__/a.pyc
bash "$PREPARE" --workspace "$WORK/repo" --base-sha "$BASE_SHA" --baseline-dir "$WORK/e4/baseline" \
    --diff-file "$WORK/e4/change.diff" --skip-coverage >/dev/null 2>"$WORK/e4.err" \
  || { cat "$WORK/e4.err" >&2; fail "a file git ignores was refused"; }
rm -rf __pycache__ .pytest_cache sub
note "a workspace that differs from HEAD is refused; an ignored file or a test run's cache is not"

# --out-dir inside the workspace would have the report removed with the rest.
cd "$WORK"
PYTHONPATH="$REPO_ROOT/src" python3 -m adversary_gate.integrations.coverage_pass \
  --repo "$WORK/repo3" --out-dir "$WORK/repo3/out" --command true >/dev/null 2>"$WORK/e5.err"
E5_EXIT=$?
[ "$E5_EXIT" -eq 3 ] || fail "--out-dir inside --repo exited $E5_EXIT, expected 3"
[ -e "$WORK/repo3/out" ] && fail "--out-dir inside --repo was created"
note "--out-dir inside --repo is a usage error"

echo
echo "prepare_evidence.sh: all checks passed"
