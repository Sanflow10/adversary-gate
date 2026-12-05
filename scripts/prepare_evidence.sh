#!/usr/bin/env bash
# Prepare the three artefacts AdversaryGate measures, from a single git ref.
#
# The gate itself only ever consumes files and directories: it does not know
# about git, PRs or GitHub. Everything about turning "here is a base commit"
# into `baseline/`, `change.diff` and `coverage.json` lives here so it can be
# run -- and tested -- outside a runner.
#
# Exit codes mirror the product's habit of failing closed with a reason:
#   0  artefacts written
#   3  usage error (missing/unknown argument)
#   4  environment cannot answer (not a git repo, ref not fetched, no coverage)
#
# Usage:
#   scripts/prepare_evidence.sh --base-sha <ref> \
#       --baseline-dir <dir> --diff-file <file> \
#       [--coverage-file <file>] [--coverage-command <cmd>] \
#       [--workspace <dir>] [--skip-coverage] \
#       [--python <interpreter>] [--sandbox auto|bwrap|none]
#
# The coverage command runs the patch's tests through the gate's coverage
# pass, as the Action does: --sandbox (default bwrap), a minimal environment,
# and every file the run leaves in the workspace removed. --python is the
# interpreter that runs them (default: python3 on PATH); the gate itself is
# imported from this checkout's src/ or, failing that, from python3.
set -euo pipefail

readonly EXIT_USAGE=3
readonly EXIT_ENV=4

die() { # $1=exit code, rest=message
  local code="$1"; shift
  echo "adversary-gate: $*" >&2
  exit "$code"
}

BASE_SHA=""
BASELINE_DIR=""
DIFF_FILE=""
COVERAGE_FILE=""
COVERAGE_CMD=""
WORKSPACE="$PWD"
SKIP_COVERAGE=0
PROJECT_PYTHON=""
SANDBOX="bwrap"

while [ $# -gt 0 ]; do
  case "$1" in
    --base-sha)        BASE_SHA="${2:?--base-sha needs a value}"; shift 2 ;;
    --baseline-dir)    BASELINE_DIR="${2:?--baseline-dir needs a value}"; shift 2 ;;
    --diff-file)       DIFF_FILE="${2:?--diff-file needs a value}"; shift 2 ;;
    --coverage-file)   COVERAGE_FILE="${2:?--coverage-file needs a value}"; shift 2 ;;
    --coverage-command) COVERAGE_CMD="${2:?--coverage-command needs a value}"; shift 2 ;;
    --workspace)       WORKSPACE="${2:?--workspace needs a value}"; shift 2 ;;
    --skip-coverage)   SKIP_COVERAGE=1; shift ;;
    --python)          PROJECT_PYTHON="${2:?--python needs a value}"; shift 2 ;;
    --sandbox)         SANDBOX="${2:?--sandbox needs a value}"; shift 2 ;;
    -h|--help)         sed -n '2,27p' "$0"; exit 0 ;;
    *)                 die "$EXIT_USAGE" "unknown argument: $1" ;;
  esac
done

[ -n "$BASE_SHA" ]     || die "$EXIT_USAGE" "--base-sha is required"
[ -n "$BASELINE_DIR" ] || die "$EXIT_USAGE" "--baseline-dir is required"
[ -n "$DIFF_FILE" ]    || die "$EXIT_USAGE" "--diff-file is required"
if [ "$SKIP_COVERAGE" -eq 0 ]; then
  [ -n "$COVERAGE_FILE" ] || die "$EXIT_USAGE" \
    "--coverage-file is required unless --skip-coverage is given"
fi

[ -d "$WORKSPACE" ] || die "$EXIT_ENV" "--workspace is not a directory: $WORKSPACE"
if ! git -C "$WORKSPACE" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  die "$EXIT_ENV" "$WORKSPACE is not a git repository; --base-sha needs one"
fi

# ---------------------------------------------------------------- ref exists
# actions/checkout defaults to fetch-depth: 1, so the base commit simply is
# not there. That is the most likely failure by a wide margin, so it gets the
# most specific message instead of git's "unknown revision".
if ! git -C "$WORKSPACE" rev-parse --verify --quiet "$BASE_SHA^{commit}" >/dev/null 2>&1; then
  die "$EXIT_ENV" \
"base-sha '$BASE_SHA' is not in the local history.
The usual cause is a shallow clone: actions/checkout defaults to fetch-depth: 1,
which fetches only the tip commit. Add this to the workflow:

    - uses: actions/checkout@v4
      with:
        fetch-depth: 0

Refusing to continue: guessing at a baseline would put a number in the
evidence artefact that no one actually measured."
fi

HEAD_SHA="$(git -C "$WORKSPACE" rev-parse HEAD)"

# ------------------------------------------------------------ clean checkout
# The gate judges the workspace and the diff describes the commit. A file a
# step before this one changed or added (a build, an install that runs the
# project's setup.py) was judged although no commit holds it, and the commit
# that landed was not the one the tests passed on (4.0.0). Files git ignores
# are not the commit's either way and stay out of this check, and so does
# what a test run writes by itself: the gate's runs read bytecode from a cache
# of their own, never from __pycache__, and skip .pytest_cache.
STATUS="$(git --no-optional-locks -c core.fsmonitor=false -C "$WORKSPACE" status --porcelain=v1 \
            --untracked-files=all --ignore-submodules=none)" \
  || die "$EXIT_ENV" "git status failed in $WORKSPACE"
DIRTY="$(printf '%s\n' "$STATUS" | grep -Ev '^\?\? "?(.*/)?(__pycache__|\.pytest_cache)/' || true)"
if [ -n "$DIRTY" ]; then
  printf '%s\n' "$DIRTY" | head -n 20 >&2
  die "$EXIT_ENV" "the workspace differs from HEAD (above): the gate would judge files no commit holds. Commit them, add them to .gitignore, or run the gate before the step that writes them"
fi
if [ "$HEAD_SHA" = "$(git -C "$WORKSPACE" rev-parse "$BASE_SHA^{commit}")" ]; then
  echo "adversary-gate: warning: base-sha is HEAD; the diff will be empty" >&2
fi

# ------------------------------------------------------------------ baseline
# The committed tree and nothing else: no build output, no untracked files, no
# worktree state that a previous step may have left behind -- and every file
# as committed. Not `git archive`: it builds a release tarball, so it applies
# the export attributes the repository declares. `export-ignore` drops files
# (a project that keeps its tests out of the sdist had no tests in the
# baseline, and the baseline oracle had nothing to judge with -- AG-044) and
# `export-subst` rewrites them. A private index and `checkout-index` write the
# tree the way the workspace's own checkout was written (line endings,
# filters); the workspace and its index are not touched.
rm -rf "$BASELINE_DIR"
mkdir -p "$BASELINE_DIR"
BASELINE_ABS="$(cd "$BASELINE_DIR" && pwd)"
BASE_INDEX_DIR="$(mktemp -d)"
if ! GIT_INDEX_FILE="$BASE_INDEX_DIR/index" git -C "$WORKSPACE" read-tree "$BASE_SHA" \
   || ! GIT_INDEX_FILE="$BASE_INDEX_DIR/index" git -C "$WORKSPACE" \
          checkout-index --all --force --prefix="$BASELINE_ABS/"; then
  rm -rf "$BASE_INDEX_DIR" "$BASELINE_DIR"
  die "$EXIT_ENV" "could not materialise '$BASE_SHA' into $BASELINE_DIR"
fi
rm -rf "$BASE_INDEX_DIR"
[ -e "$BASELINE_DIR" ] || die "$EXIT_ENV" "baseline ended up empty: $BASELINE_DIR"

# ---------------------------------------------------------------------- diff
# Three-dot, so it is the merge-base against HEAD rather than a diff against a
# base branch that may have moved -- the same range a pull request shows.
#
# --no-renames: a move written as "rename from/to" has no ---/+++ pair, so
# the parser saw neither path and the path policy never ran on it (3.0.18).
#
# --no-color is not cosmetic: this file is parsed, not read. With
# `color.ui=always` set anywhere in the caller's config, git pastes ANSI codes
# into it and the test's grep for the added line stops matching -- the artefact
# was correct and the check against it was blind. CI never noticed because the
# runner's default config does not impose the colour; the failure belonged to
# the environment, not to the patch.
# --text and --no-textconv: .gitattributes is the PR's to write. `-diff` or
# `binary` on a Python file turns its hunks into "Binary files differ", and then
# its changed lines are missing from the diff the coverage is judged on (C).
# --text goes to the Python files only: on an image it writes the bytes out as
# lines no test can run, and a patch whose code was all covered fell to 0.25.
# The MCP server's evidence code splits the files the same way.
# --attr-source on an empty tree (git 2.40+): `-diff` hid any file's lines, not
# only a Python file's (3.0.11). With no attributes, git's own content test is
# left: binary only with a NUL byte. Older git keeps the split alone.
ATTRS=()
if [ "$(git -C "$WORKSPACE" rev-parse --show-object-format 2>/dev/null)" = "sha256" ]; then
  EMPTY_TREE=6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321
else
  EMPTY_TREE=4b825dc642cb6eb9a060e54bf8d69288fbee4904
fi
if git --attr-source="$EMPTY_TREE" version >/dev/null 2>&1; then
  ATTRS=(--attr-source="$EMPTY_TREE")
fi
git ${ATTRS[@]+"${ATTRS[@]}"} -C "$WORKSPACE" diff --no-ext-diff --no-renames --no-textconv --no-color "$BASE_SHA...HEAD" \
  -- ':(exclude,glob)**/*.py' > "$DIFF_FILE"
git ${ATTRS[@]+"${ATTRS[@]}"} -C "$WORKSPACE" diff --no-ext-diff --no-renames --no-textconv --text --no-color "$BASE_SHA...HEAD" \
  -- ':(glob)**/*.py' >> "$DIFF_FILE"
if [ ! -s "$DIFF_FILE" ]; then
  echo "adversary-gate: warning: the diff is empty; the gate will see no changed lines" >&2
fi

# ------------------------------------------------------------------ coverage
# Coverage describes the PATCH side: which lines of the changed files ran in
# the patched code. So this runs in the workspace, not in the baseline.
if [ "$SKIP_COVERAGE" -eq 0 ]; then
  if [ -z "$COVERAGE_CMD" ]; then
    # coverage.py writes its data file even when the suite fails; the gate runs
    # the tests itself and reads their real exit codes, so a failure here must
    # not suppress the measurement it just produced.
    # --ignore-errors: a suite that execs compile()d code (doctest runners,
    # exec-based plugins) leaves frames whose filename names no file on disk,
    # and `coverage json` refuses to write the whole report over one such
    # frame; this makes it a warning about that file. A flag, not an rcfile:
    # an --rcfile replaces the project's config for the report, so a project
    # with its own [tool.coverage.run] data_file had `coverage run` write one
    # file and the report read another -- "No data to report" (3.0.3).
    COVERAGE_CMD='coverage run -m pytest || true; coverage json --ignore-errors -o "$COVERAGE_JSON"'
  fi
  # Through the gate's coverage pass, not a bare `bash -c` in the workspace
  # with the caller's whole environment (until 4.0.0): a file a test wrote
  # into the workspace stayed there for the gate to judge as the patch. The
  # pass starts from a directory of its own, so a package in the workspace
  # cannot stand in for it, and writes the report outside the workspace.
  case "$COVERAGE_FILE" in /*) ;; *) COVERAGE_FILE="$PWD/$COVERAGE_FILE" ;; esac
  WORKSPACE_ABS="$(cd "$WORKSPACE" && pwd)"
  if [ -z "$PROJECT_PYTHON" ]; then
    PROJECT_PYTHON="$(command -v python3 || true)"
  fi
  [ -n "$PROJECT_PYTHON" ] || die "$EXIT_ENV" "no python3 on PATH to run the tests; pass --python"
  case "$PROJECT_PYTHON" in /*) ;; */*) PROJECT_PYTHON="$PWD/$PROJECT_PYTHON" ;; esac
  GATE_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/src"
  PASS_DIR="$(mktemp -d)"
  mkdir -p "$PASS_DIR/cwd" "$PASS_DIR/tools/bin"
  printf '#!/usr/bin/env bash\nexec %q -m coverage "$@"\n' "$PROJECT_PYTHON" > "$PASS_DIR/tools/bin/coverage"
  chmod +x "$PASS_DIR/tools/bin/coverage"
  PASS_PATH="${PYTHONPATH:-}"
  if [ -d "$GATE_SRC/adversary_gate" ]; then
    PASS_PATH="$GATE_SRC${PASS_PATH:+:$PASS_PATH}"
  fi
  PASS_EXIT=0
  ( cd "$PASS_DIR/cwd" && PYTHONPATH="$PASS_PATH" python3 -m adversary_gate.integrations.coverage_pass \
      --repo "$WORKSPACE_ABS" --out-dir "$PASS_DIR/out" --command "$COVERAGE_CMD" \
      --tools-bin "$PASS_DIR/tools/bin" --python "$PROJECT_PYTHON" \
      --set "ADVERSARY_PYTHON=$PROJECT_PYTHON" --sandbox "$SANDBOX" ) || PASS_EXIT=$?
  REPORTED=0
  if [ -s "$PASS_DIR/out/coverage.json" ]; then REPORTED=1; fi
  if [ "$REPORTED" -eq 1 ] && [ "$PASS_EXIT" -eq 0 ]; then
    mkdir -p "$(dirname "$COVERAGE_FILE")"
    cp "$PASS_DIR/out/coverage.json" "$COVERAGE_FILE"
  fi
  rm -rf "$PASS_DIR"
  if [ "$PASS_EXIT" -ne 0 ] && [ "$REPORTED" -eq 1 ]; then
    die "$EXIT_ENV" "coverage-command failed in $WORKSPACE"
  fi
  if [ "$PASS_EXIT" -ne 0 ]; then
    die "$EXIT_ENV" \
"coverage-command did not produce a non-empty file at:
  $COVERAGE_FILE

The gate needs a coverage.py JSON report -- the shape 'coverage json' writes:
a mapping of {path: {executed_lines: [...]}}. Without it there is no diff
coverage to measure and the decision would be INCONCLUSIVE for a reason that
has nothing to do with the patch. Pass --coverage-file/--coverage-command, or
--skip-coverage and hand the artefacts to the gate yourself. The coverage
pass's own message, above, says what went wrong."
  fi
fi

echo "adversary-gate: baseline -> $BASELINE_DIR" >&2
echo "adversary-gate: diff     -> $DIFF_FILE ($(wc -l < "$DIFF_FILE") lines)" >&2
if [ "$SKIP_COVERAGE" -eq 0 ]; then
  echo "adversary-gate: coverage -> $COVERAGE_FILE" >&2
fi
