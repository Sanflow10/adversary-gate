# Changelog

Formato: [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).
Versionado: [SemVer 2.0.0](https://semver.org/lang/pt-BR/).

Duas regras que este arquivo obedece, e que valem mais que o formato:

1. **Uma entrada por mudança que um usuário poderia notar**, escrita quando a
   mudança acontece — não quando ela fica "pronta".
2. **A seção diz a verdade sobre o artefato.** Uma versão sem tag não é uma
   release, e este projeto já sofreu com README dizendo uma coisa e pacote
   dizendo outra (ver [`docs/AUDITORIA_CONFRONTO_v2.0.2.md`](docs/AUDITORIA_CONFRONTO_v2.0.2.md)).

Versions before 4.3.0 are unsupported. 3.0.23 has the security fixes of 4.2.1
with the 3.x defaults, and none of those of 4.3.0. The sections below are history.

Versions before 3.0.4 are no longer distributed: their tags, GitHub Releases
and PyPI files were removed, so the routes the sections below name for them
(`@v2`, `@v2.14.0`, `adversary-gate<3`, `==2.14.0`, a release wheel URL) no
longer resolve. From 3.0.4 on, every release stays published; one superseded
by a security fix is yanked on PyPI, so pip skips it unless it is pinned
exactly, and then warns.

O AG-008 está **fechado** desde 2026-10-04: o Trusted Publisher foi registrado
no pypi.org (`Sanflow10` / `adversary-gate` / `pypi-publish.yml`, sem
environment) e a `2.4.0` subiu por OIDC, com atestados de proveniência. A
`2.2.0` e a `2.3.0` nunca chegaram ao PyPI: lá a sequência é `2.1.0` → `2.4.0`.

From 3.0.4 a release is a signed tag pushed by hand, which publishes both
packages through Trusted Publishing (see the README's release steps). Until
then the routes varied: `2.0.0`, `2.0.1` and `2.1.0` went up by API token, and
the Release workflow uploaded by token whenever `PYPI_API_TOKEN` existed.

---

## [4.3.0] — 2027-01-02

**Before upgrading.** More honest patches stop at `INCONCLUSIVE` than with
4.2.1. The gate now asks for a test in places where it used to say nothing, and
everyday changes run into that when no claim looks at them:

- a new `log.debug(...)` above an older log line, or a new `add_argument` above
  an older one;
- a new call on a line of its own that no claim reaches, such as
  `log.warning(...)` in an `except`;
- a value added to the text of an error, or `encoding=` added to an `open`;
- a new label or title, or a limit tested only far from it;
- an `assert` added or changed in the product, tested or not;
- a large table written inside a `return`, which can need more mutants than
  `--mutation-max` allows. The Action has no input for that: split the change,
  or run the CLI;
- a condition written another way. If it answers the same everywhere, there is
  no test to write, and a person confirms it.

How often, in our own runs on real commits from four small Python libraries:

- with the default settings, 4.2.1 answered `MERGE` to 4 of 74. 4.3.0 ran on
  those 4 and merged them all. That is too few to give a rate;
- 28 of the 70 that 4.2.1 stopped or blocked ran on 4.3.0 too. No decision
  changed, and 9 got at least one more request. In 4 of those 9 the line asked
  about made no difference on any input we tried;
- with `--census-min-mutants 1`, on 18 of the 74 picked because that flag could
  merge them, 4.2.1 merged 14 and 4.3.0 stopped one of those, for a case its
  tests had left out. Both merged one commit that was wrong, and that its
  project reverted a week later. The Action has no input for this flag.

Every one of those commits came with a new test, and 68 of the 74 are from two
of the libraries. We have not measured commits sent without a test, nor a
project where the gate merges more often than this, which has more to lose.

The gate has no place to record that a person confirmed a change: the step
stays red, and someone allowed to bypass the check merges it. If you use `small-change:
review`, a small patch that passed the step with a warning can now fail it.

`INCONCLUSIVE` does not say the patch is wrong. It says the gate could not show
that the tests check the change, and `reason` says why. Whoever uses `@v4` gets
this without choosing it. To wait, install `==4.2.1`, or pin the Action to that
release's commit:
`uses: Sanflow10/adversary-gate@0cd7db2fff36ef9ea4b998b22159f93cd4fddb7a # v4.2.1`.
It still gives the wrong merges listed under Fixed, and gets no more fixes.

The mutation step can take longer: the new questions have a ceiling of
`--mutation-max` of their own, beside the old one. Check the timeout of the job.

For a script that reads the JSON: no field was renamed or taken out, but
`mutation.mutants` and `mutation.survivors` now include questions that
`mutants_counted` leaves out (they carry `beside: true` or `second_try: true`), `mutants_needed`
covers them too, and `fix_proven` can be `false` where it was `true`, when the
new test only stopped on a name the old code did not have.

### Fixed

- **A line no claim notices is not outweighed by the tested code beside it.** A
  special case for one user, written on lines of its own, could merge when the
  rest of the patch was well tested.
- **Three ways of leaving an older `assert`, `raise` or call in the file and
  taking away what it stopped are undone, and a claim has to notice:** returning
  before it, putting a condition around it, and changing the name it reads. There
  are others: read what a patch puts around a check.
- **A line that decides something is put back as it was when it can be.** `return user ==
  "root"` made `return True`, or `is None` made `not n`, needs a claim that tells
  the two apart. Not every shape is: SECURITY.md says which are not.
- **A claim that only stopped on a missing name noticed nothing.** A deleted
  assignment is asked again with its value `None`; a new test that fails on the
  old code only because a name is not there yet no longer proves a fix, in the
  shapes the gate knows.
- **What `python -O` leaves out goes to a person.** An `assert` the patch adds or
  changes in the product, and code under `__debug__`.
- **An error the patch starts to discard usually goes to a person** when no claim asks
  for it.
- **An `if` the patch adds needs a claim for who it leaves out**, when it has no
  `else`. An exception for one user around an older check could merge with that
  user never asked about.
- **A string or number the patch decides by is changed for another, and a claim
  has to notice.** Not in every shape: read new lists and tables too. This
  also stops honest patches that 4.2.1 merged: a new title nobody reads in a
  test, or a limit tested only far from it.
- **The old line put back no longer answers for the new one.** A claim that
  tells the two apart may never have tried the limit the patch wrote. A line
  whose other mutants all stop the import is still not asked about. This also
  stops an honest `>` whose `>=` gives the same answer, which no test tells
  apart: a person confirms it.

### Changed

- **The Action's `small-change: review` warning gives the gate's own reason**,
  with what it could not ask, in place of a fixed "every measurement held".
- **New tests the gate judged that already passed on the old code are listed**
  (`new_tests_true_before`). They may guard, or hold a bug in place; the gate
  cannot tell and does not guess.
- **A `MERGE` says more of what it did not see.** Its reason names the changed
  lines the gate tried and no claim told from the old ones, and an answer to a
  tested value that is written in the code.
- **`next_steps` can say `raise_instead`:** a check written as an `assert` goes
  away under `python -O`, and an `if` with a `raise` does not.

## [4.2.1] — 2026-12-28

One security fix: 4.2.0 can give a wrong `MERGE` when the line a patch changed
also exists somewhere else in the same file.

### Fixed

- **A changed line is compared with its own function or class.** The old line was
  looked for in the whole file. While another function, or a text, still had the
  same line, the gate took it as unchanged and did not undo the change: `x > 0`
  made `x >= 0`, with zero never tried, could merge beside a second `if x > 0:`.
  So could a changed number. The answer is now `INCONCLUSIVE`, as it already was
  when the line appeared once.

### Changed

- **The documents say which changes are undone.** The 4.2.0 notes read as if any
  change were. It is an operator, a number, `True`, `False` or `None`, a compared
  string, or an import. SECURITY.md also names a limit it left out: an error the
  patch discards with `except: pass` is not reported.

## [4.2.0] — 2026-12-27

Several rules that held back honest patches are gone, and several ways to a
wrong `MERGE` are closed.

**Before upgrading.** When a patch changes an operator, a number, a compared
string or an import, and undoing that one change breaks no test, the answer is
`INCONCLUSIVE` where 4.1.1 could say `MERGE`: add a test that tries the value
that changed. A mutant now has to fail the tests twice, so the mutation
step takes longer.


### Added

- **Weaker rules are said in the answer.** A `MERGE` given with a lower floor,
  without the sandbox or without the full suite names each option and its
  default, and `weakened_rules` lists them in every answer.

### Changed

- **Text nothing runs is not a line a test missed.** Every docstring line a
  patch added counted as changed code no test ran, so a pull request with all
  of its 73 executable lines covered measured 0.50. Docstring lines and the
  `...` body of an `@overload` are now left out of diff coverage and listed in
  `diff_coverage.docstring_lines_excluded`. They still count when a changed
  file reads docstrings, or when an unknown decorator or base class may.
  A patch that only edits docstrings has nothing to cover, and stays
  `INCONCLUSIVE`.
- **A `.pyi` beside its module is not code the gate could not judge.** It was
  `INCONCLUSIVE` whatever the rest of the patch showed. One with no `.py`
  beside it, or that a module may load, still goes to a person.
- **A name added to `__all__` needs no test.** Deleting the list changes
  nothing a test calls by name, so a library that exported a new function got
  `INCONCLUSIVE`. The names are in `mutation.exported_names_added`. A name taken
  out of the list, a new list, or a module that uses its `__all__` for anything
  else is judged as before, and so is a name that `import *` would put over one
  another file already has.
- **A test added beside the others is an addition.** Only a test appended at
  the end of an existing file was taken for one; in the middle, or in a class
  already there, it read as "rewrote or deleted tests the baseline shipped" and
  went to a person. Now it does not, when taking the added code away leaves the
  baseline's file and nothing added rebinds a name the old tests use or runs by
  itself (`setUp`, a fixture, a hook, a call made while the file is imported). Of 112 pull requests to four open-source
  projects, 30 pass this check; 4 did. An edit inside an old test, even one more
  case or assert, still goes to a person.
- **A bare `try:` is not a line no mutant broke.** Its body and its `except` are
  judged as before.
- **`__import__("json")` is an import.** With the name written out, it no
  longer makes the README in the same patch count as text the module runs.

### Fixed

- **A mutant is killed when the tests fail on it twice.** One failed run was
  enough, so a claim that fails now and then could count as having noticed a
  mutant it does not look at. The gate now runs the failing test again, and all
  the claims if it passes; a mutant they pass on has survived
  (`first_exit_code` keeps the first answer). A kill costs one more run of one
  test.
- **A change no test notices is not paid for by others.** When undoing what the
  patch changed in an operator broke no test, that mutant counted as one
  survivor among many, so `x > 0` made `x >= 0`, with zero never tried, could
  merge beside enough tested code. So could a changed number (`TTL = 60` made
  `TTL = 6000`), which had no mutant at all. Both are blind spots now, and the
  answer is `INCONCLUSIVE` whatever the ratio. A `MERGE` with a survivor names it.
- **An import that gives a name something else has to be noticed.** `from perm
  import strict as check` made `lax as check` is covered, has no operator, and
  could merge. The import the baseline had is put back, unless the code only
  moved or its module is gone.
- **A document the program reads is not only a document.** A changed `.md`,
  `.rst` or `LICENSE` was passed over even when a module opens it, as a prompt
  or a list of rules. Named by a product module, it goes to a person.
- **A process stopped from outside is not a kill.** A test run ended by
  `SIGKILL`, as Linux does when memory runs out, was counted like one that hit
  `--cpu-seconds`. It is run again, and never counts if it is stopped again.
- **Package metadata in the tree is part of the test harness.** Entry points in
  a `*.dist-info` or `*.egg-info` that the baseline does not have go to a
  person, and the reason names them. What an editable install writes from the
  baseline's own build file does not, and neither do console scripts.
- **A package added beside a module of the same name goes to a person.** Python
  imports the package, so the module the diff leaves untouched is no longer
  used. Turning a module into a package, which removes the module, is judged as
  before.
- **The project's interpreter is asked about its plugins inside the sandbox.**
  The two questions the gate asks it before the runs were asked outside, with
  the gate's whole environment. They now get the same sandbox as the tests and
  the same minimal environment.

## [4.1.1] — 2026-12-26

Security fixes to the way 4.1.0 judges code a patch removed. 3.0.22 has them
for `@v3`.

### Fixed

- **Code put back counts only when it runs as it did.** 4.1.0 puts removed
  code back and asks a claim to notice. A claim could fail because the code put
  back no longer had something the patch took away with it, and that counted as
  noticed. The import it needs now comes back with it. When it still stops on a
  missing name, or uses a definition the patch removed or gave other
  parameters, the removal is `unjudged` and the answer is `INCONCLUSIVE`, with
  the reason. `mutation.mutants` has `put_back` for each.
- **Each function is compared with itself.** The removed lines were looked for
  over the whole file, so the same lines elsewhere could stand for them. Code
  the module runs is not compared with code inside a function either. That
  holds for a function inside another, such as a route in an app factory.
- **Statements that share a line are compared one by one.**
- **Code taken out into a function is asked about through the call.** When the
  function it left now calls the one that holds it, the mutant takes the call
  out (`<without>` in the reason), and a claim has to notice. A call further
  down than the code was does not stand for it.
- **A suite that cannot run says why.** Exit 2, 3 or 4 on both sides was always
  blamed on memory. The reason and `execution.full_suite_error` now quote what
  the test runner said on the baseline, such as `unrecognized arguments:
  --cov`, and name memory only when the output does. The decision is the same.
- **A changed `except` is listed.** No mutant breaks which errors it takes, and
  `mutation.unmutated_lines` did not say so. With `--census-min-mutants` it also
  let a change count as fully broken; now it does not.

> **Before upgrading.** A patch that removes a function and the call to it
> gets `INCONCLUSIVE` where 4.1.0 could answer `MERGE`, and so does one that
> takes code out into a function no claim exercises.

### Docs

- SECURITY.md says that a condition changed on its own line is judged as a
  change, not as a removal, and that `MERGE` says nothing of a check nobody
  wrote.
- HOW_IT_DECIDES.md said a changed `import` is listed in
  `mutation.unmutated_lines`. It is not.

## [4.1.0] — 2026-12-24

Security fixes: patches that got `MERGE` on 4.0.1 without the evidence for it
no longer do. 3.0.21 has the same security fixes for `@v3`. Some honest patches
get `INCONCLUSIVE` where they got `MERGE`: one that changes a configuration or
data file nothing is shown to read, removes code no test depends on, or changes
a line only tests outside the claims run. A workflow on `--mutation-max 0`
loses its diff coverage.

### Changed

- **A full suite that already fails on the baseline is compared test by test.**
  It was `INCONCLUSIVE` whatever the patch did, so a project whose suite always
  has a red test never got an answer from it. Now a test that passes on the
  baseline and fails on the patch's code is a regression: `BLOCK`, naming the
  test. A test that fails in both of two baseline runs says nothing about the
  patch; one that failed in only one of them is flaky, and the answer stays
  `INCONCLUSIVE`. The comparison is made only when pytest ran the suite (not
  under `--full-suite-command`), both sides reached every test they collected,
  and every line of the short summary names a collected test and agrees with
  the count line and the exit code; otherwise nothing changes.
  `execution.full_suite_compared` records the counts and the ids. When the
  patch side is red and nothing new fails, the baseline's suite runs a second
  time.
  > **Before upgrading.** A workflow that lets exit 2 through will see exit 1
  > on some of the patches it used to let pass: the ones that break a test the
  > baseline passes, in a suite that was already red.
- **`import pkg` no longer makes the tests under `pkg/` product code.** Since
  3.0.11 any import of a package made every test module below it count as
  source, so in a layout like sympy's every test module did (651 of them in one
  checkout): they were mutated as product, and since 4.0.1 an edit to any of
  them went to a person. Now only a test package the product reaches as a whole
  (`import tests`, `from pkg import tests`, `pkg.tests` named from `import pkg`)
  does that; a test module the product imports by name still counts, as since
  3.0.6. In those layouts an edited test is judged with the baseline's copy
  again, which can turn an `INCONCLUSIVE` into a `BLOCK`.
- **`suite_strength_shortfall` says why the strength is under the floor.**
  `kind` is `survivors` (a claim missed a mutant), `small_sample` (everything
  was measured, every mutant died, only their number fell short) or
  `unmeasured` (a changed line no mutant broke, such as a `def` line that swaps
  two parameters, a blind spot, a stillborn mutant or a file the gate could not
  judge), with the counts, the lower bound, the floor, the kills the floor takes
  and the changed lines no mutant broke. It is data only: `human_review`
  (`small_change`), which the Action's `small-change: review` passes, is still
  set only when the small sample is the one gap.
- **A claim on a case added to an old parametrize list says what to do.** The
  baseline's copy of the test is the oracle and has no case with that id, so
  pytest exits 4 on both sides; the answer said only that a run that never
  happened proves nothing. It stays `INCONCLUSIVE` and now says why, and that a
  new test function, in a file of its own or appended to this one, proves the
  fix where an edit to an old test's cases cannot.
- **A changed line counts as covered only if the gate saw it run.** The
  probes the neutral copy already puts beside every line the patch wrote now
  also record, once per process, that they ran while the claims ran on that
  copy. A changed line counts as covered only if the coverage report says it
  ran and its probe did: the report is written from inside the run it
  describes, the probe is the gate's own record. The probe shows execution
  during the claims, not that they check the result. A changed line that only
  other tests run, with no mutant on it, now counts as uncovered. With
  `--mutation-max 0` no neutral copy runs, so no Python line is covered; add
  `--coverage-floor 0` to measure neither. A probe that cannot write its
  record fails the neutral copy, and nothing is measured.
  `mutation.canary.witnessed` and `diff_coverage.witnessed_by_probe` record it.
- **A condition that was evaluated and false is a line that ran.** The probe
  for a changed `if`, `while`, `for`, `with` or `match` line sat at the start
  of its block, which runs only when the condition holds; a fix that changed
  `if not equivalent(a, b): raise` to stop raising was covered only by a test
  that went the way the fix stopped. The line now also gets a probe in front
  of it, and a changed `elif` gets one in each later branch and in the `else`
  (one added for the probe alone when the chain has none, which removing the
  probes gives back as no `else` at all). None of them is required: one that
  cannot be placed leaves the line to the probe in its block, as before.
- **The rows the coverage counts are the rows the probes stand for.** The
  probes stood on the rows the gate's own line diff wrote, while the coverage
  ratio counts the rows of `--diff`. A line moved past another is written on
  one row in one and on the next in the other, so a correct move lost its
  coverage. Each row `--diff` names gets a probe too when one fits.
- **Code the patch removed is put back, and a claim has to notice.** A line
  the patch wrote gets a mutant; a line it removed got none, so a removal no
  claim looked at was never judged. Each block of code a patch removes now
  gets a mutant that puts it back where it was (a block the patch moved goes
  back, and the copy it wrote is taken out; a condition traded for one unlike
  it goes back in its place, since beside it the two headers would stop every
  test). When no claim fails, nothing
  showed the removal mattered: like a branch no claim takes, that survivor
  makes the answer `INCONCLUSIVE`, and the reason names it with `<put back>`.
  A line changed in place (alike enough to the one it replaced), a whole
  definition, an import, a `pass`, a docstring, a comment and a blank line
  are not put back, and neither is anything in a file copied from one the
  patch kept. `mutation.mutants` lists these with `kind: "removal"`.
  > **Before upgrading.** A patch that removes code no test depends on, such
  > as an assignment nothing reads any more, now gets `INCONCLUSIVE` where it
  > got `MERGE`.
- **A red suite that could not be compared test by test says why.** The
  reason told the user to point `--full-suite-path` at tests that pass on the
  baseline. When the comparison did not happen, it now says what was short:
  pytest's list of the tests could not be read (pytest before 6.2 prints no
  count line under `--collect-only`, a collection error, ids that do not add
  up), or a run's failures could not be read test by test (it stopped before
  the end, or a failure names no test pytest collected).
  `execution.full_suite_not_compared` records it.
- **A mutant stopped at the CPU-time limit counts as a kill only with proven
  room.** The unmutated claims now run first under a third of `--cpu-seconds`;
  only if they pass there does a mutant run that a signal stopped count as a
  kill. Otherwise the claims run again under the operator's limits and such a
  mutant is not counted. The room was read off the wall clock, and CPU time is
  not a run's own: on a loaded machine the same work costs more of it.
  `mutation.reference_run.signal_counts_as_kill` records which applied.
- **A changed configuration or data file no test can be shown to read goes to
  a person.** It is not executed as Python, so it never has a covered line,
  and a minority of such lines was diluted by the coverage floor: a wrong
  value in one, beside well-tested code, merged. Now an answer that would be
  `MERGE` with such a file in the diff coverage is `INCONCLUSIVE`, and
  `execution.unmeasured_changed_files` lists them. Documents are not counted,
  as before; a Python line no test ran is still the floor's and the mutants'.
- **A module added under a test path that only a computed name reaches goes
  to a person.** When the patch adds a Python module under a test path that
  defines no test and that nothing names (no import, no written-out loader
  name, no `pytest_plugins`), and a source module the patch changed loads
  modules by a name built at run time, a `MERGE` becomes `INCONCLUSIVE` with a
  `human_review_test_edit` step. `execution.added_tests_only_a_loader_reaches`
  lists the files. A test's data file, with no such loader beside it, is left
  alone.
- **A claim a time or CPU limit stopped under contention runs once more,
  alone, as a diagnosis.** The two sides of a claim and the full suite run at
  once, and the same work costs more CPU time under that load: a claim that
  took 7 s of CPU alone was stopped at a 10 s limit every time, and the answer
  said only "unexpected exit code -9". Such a claim now runs again, once, with
  nothing beside it, and `execution.claims_rerun_alone` records both attempts.
  If the patch side was the one stopped, the first stop stands: the answer
  stays `INCONCLUSIVE` and says the result depends on the load; `--serial-sides`
  or a higher limit is the operator's choice, recorded in the policy. If only
  the baseline side was stopped, the run alone decides. A hang on the patch
  side against a baseline that finished is still `BLOCK`; a memory-limit death
  and anything under `--serial-sides` are not run again.
- **A run stopped at its CPU-time limit says so.** The soft and hard limits
  were equal, so the kernel sent SIGKILL and the answer read "unexpected exit
  code -9", the same as the system running out of memory. The hard limit is
  now a second above the soft one: the run gets SIGXCPU and exits -24, the
  reason says "killed at the CPU-time limit" and `next_steps` names
  `--cpu-seconds`. A loaded machine makes the same work cost more CPU time;
  the step says to rerun on a quiet one before raising the limit.
- **The full suite runs to the end.** Its run passes `--maxfail=0` after the
  project's own options, so a project's `-x` or `--maxfail` no longer stops it
  at the first failure.
- **A test that fails quoting the gate's reason is a failure.** The reason
  for a suite that could not run on either side named `MemoryError`, one of
  the texts that mark a run the memory limit killed. A test that failed with
  that reason in its message read as such a run, and in the gate's own
  mutation run a killed mutant counted as stillborn. The reason now says
  "running out of memory".
- **A run that stopped itself is not a run that passed.** A test, or a plugin,
  can end the run before its last test and choose the exit code. Exit 0 from
  such a run is now 2, *interrupted*, wherever the gate runs pytest itself, and
  its failures are not compared. A suite that stops only on the patch's code is
  `BLOCK`, as any suite that passes on the baseline and not on the patch. Under
  `--full-suite-command` the exit code is the operator's command's, as before.
- **A small change has its other gaps named.** `human_review` with
  `small_change` says that everything but the size held, and it was given as
  well when a baseline test had stopped running on the patch's code, or a file
  no test measures had changed. Such a change is now `INCONCLUSIVE` for that
  reason, with no `human_review`.
- **What a loader loads is read where the call says it.** A name given by
  keyword (`import_module(name="tests.rates")`) and a file given to
  `run_path` or `spec_from_file_location` count as named when written out, so
  a module under a test path that the product loads that way is judged as
  product.
- **Removed code, covered lines and added test modules are read more
  strictly.** Code turned into comments or into a string counts as removed, and
  a removed `__double_underscore__` method is judged. A statement on the line of
  its `else`, `elif`, `except` or `finally` counts as run only when that branch
  ran. A data or configuration file that only lost entries goes to a person. A
  module added under a test path is cleared by a name written in a source file
  or in a test that was there before, not by a test the patch brings, so a new
  test helper beside a loader that builds names goes to a person. A claim that
  replaces functions of `os` no longer turns into `INCONCLUSIVE`.

### Docs

- `--diff` and `--coverage-json` are the operator's: the gate parses them and
  records their hashes, but nothing shows the coverage report came from a real
  run. The Action's `base-sha` mode and the MCP server make both files
  themselves (README, SECURITY.md, HOW_IT_DECIDES).

## [4.0.1] — 2026-12-06

A security release; upgrade from 4.0.0. No default changed.

3.0.20, where the floating `v3` tag moves, has the same two fixes with 3.0.19's
defaults. 3.0.19 said no 3.x release would follow; 3.0.20 breaks that promise
once, because leaving `@v3` on a known wrong `MERGE` is worse. It is the last
3.x release: fixes go to 4.x.

### Fixed

- **An edited test module that the product imports goes to a person.** When a
  package's own code imports the package (`import pkg`), the gate judges the
  test modules under `pkg/` as source. An edit to one of them, appended tests
  included, now turns a `MERGE` into `INCONCLUSIVE` with
  `human_review_test_edit`, as an edit to any other baseline test does, and the
  file is listed in `mutation.rewritten_tests_unmeasured`. Projects that keep
  their tests inside the package (sympy's layout) will see this more often
  until the gate tells those modules apart more narrowly.
- **A new test in such a module can prove the fix.** The fail-to-pass run did
  not lay the claim's own file over the baseline when the product imported it:
  the new test was not found (pytest exit 4) and `fix_proven` stayed false on
  honest patches. It is laid over now.

## [4.0.0] — 2026-12-05

A security release: up to 3.0.18 the gate could answer `MERGE` to a patch it
had not judged in full, in several of the cases below. Others are honest
patches that got `INCONCLUSIVE` for no good reason.

> **Before upgrading.** Two defaults changed, and either can stop a setup that
> worked on 3.0.18, which is why this is 4.0.0 and not 3.1.0: the gate needs
> bubblewrap unless you pass another `--sandbox`, and the MCP server needs
> `ADVERSARY_GATE_BASE_REF`. Both are under "Changed". 3.0.19, where the
> floating `v3` tag moves, has the fixes to the answers below with 3.0.18's two
> defaults.

**Keeping honest patches merging.** More of them go to a person now, each
with the reason in the answer. What to do about each:

- *A dependency list, lockfile, `CODEOWNERS`, workflow or editor setting
  changed with the code* (`mutation.changed_outside_tests`): no test shows what
  they do. Send them in a pull request of their own; the code is then judged
  without them, and the other one goes to a person, as it should.
- *A test the baseline had was edited in the same patch as the source*
  (`human_review_test_edit`): put new tests in a new file, or add new test
  functions at the end of the old one without changing what is there.
- *A document changed with a module that runs text or starts a process*
  (`mutation.foreign_changed_files` lists the documents): documents in a pull
  request of their own.
- *The Action stops with exit 4 because the checkout differs from `HEAD`*: a
  step before it wrote files git does not ignore. Add them to `.gitignore`, or
  run the gate before that step.
- *A change too small to measure*: see
  [Small changes](docs/HOW_IT_DECIDES.md#small-changes-why-a-correct-one-line-fix-is-inconclusive);
  in the Action, `small-change: review` sends it to a person instead of a red X.

### Fixed

Wrong answers, each confirmed on a small repository and each with a test
that fails without the fix.

- **A project's `addopts` no longer hides pytest's count line.** pytest reads
  `addopts` before the gate's own options. A `-q` there, added to the gate's
  `-q`, dropped below the level that prints the count line, and `--color=yes`
  put colour codes in front of it: every run read as "nothing ran" and the
  answer was INCONCLUSIVE "no tests collected". The gate now passes
  `--verbosity=-1` and reads the line with colour codes removed (the skip
  count of a `--full-suite-command` included). Tests:
  `test_project_pytest_options.py`.
- **A diff that writes a move as a rename is refused.** git detects moves by
  default and writes a file moved unchanged as `rename from` / `rename to`,
  with no `---`/`+++` pair, so the path it moved to never reached the path
  policy. The Action and the MCP server already diff with `--no-renames`; a
  diff passed with `--diff` that still holds a rename or a copy is now a usage
  error that says how to make it again (the README's recipes already pass
  `--no-renames`). Tests: `test_diff_moves.py`.
- **A baseline test the patch's code no longer collects is not a pass.** A
  test defined under a condition on the code (`if hasattr(calc, "scale"):`, a
  parametrize list built from it) is neither run nor skipped once the patch
  removes what it looks for, and the suite still exits 0. The gate now lists
  the ids pytest collects on both sides, in the full suite and, with the full
  suite off, in the test files the patch changed or deleted. A baseline id
  missing on the patch's side is INCONCLUSIVE and named in the reason
  (`execution.full_suite_collected`, `execution.rewritten_tests_run`). A list
  that does not match pytest's count line is not read: unreadable on the
  patch's side only is INCONCLUSIVE, unreadable on the baseline leaves the
  answer as before. Tests: `test_suite_collected_ids.py`,
  `test_rewritten_collected_ids.py`.
- **Skips are compared place by place, not only counted.** A patch that makes
  one skipped baseline test run and another one skip left the counts equal.
  The full suite and the rewritten-test run now read pytest's short summary
  (`-rsx`): a place where more tests skip or xfail on the patch's code than on
  the baseline is INCONCLUSIVE (`skipped_more_at`). In a file the diff changed
  a skip is placed by the file alone, since its lines move. When the places
  do not add up to the count line, the count decides, as in 3.0.18. Tests:
  `test_suite_skip_sites.py`.
- **A special case kept in a dict is a branch too.** `return {0: 999}.get(x,
  x + 1)` has no conditional for a branch mutant to remove, and it merged with
  no claim passing `0`. A `get`, `setdefault` or `pop` call on a changed line,
  whose value is used, is now replaced by its default (`get(k)` by `None`);
  a survivor is a blind spot and the answer is INCONCLUSIVE, like the other
  branch mutants. Other shapes of the same idea stay open and are listed in
  `docs/EXECUTION_BOUNDARY.md`. Tests: `test_hidden_branches.py`.
- **The coverage pass leaves no new file in the repository.** A file the patch's
  tests created while coverage was measured stayed in the workspace, and the
  gate's runs read it as part of the patch although no diff names it. Every
  file the pass creates is now removed before the gate starts, also when the
  pass fails or is refused, and the log counts them, with the folders it made.
  A file it cannot remove, or one it changed, is not left behind in silence:
  the pass is refused and names it. Tests:
  `test_coverage_pass_cleanup.py`, `test_coverage_pass_refused.py`.
- **`scripts/prepare_evidence.sh` measures coverage through the same pass.**
  It ran the coverage command in the workspace with the caller's whole
  environment and left what the tests wrote in place. It now runs it through
  the gate's coverage pass, as the Action does. Tests:
  `scripts/test_prepare_evidence.sh`.
- **The Action judges the commit it describes.** In `base-sha` mode the diff
  was the commit's and the gate judged the checkout, so a file a step before
  the gate changed or added was judged although no commit holds it. The
  evidence script now stops with exit 4, listing the files, when the checkout
  differs from `HEAD`. Files git ignores and a test run's `__pycache__` and
  `.pytest_cache` do not count. Tests: `scripts/test_prepare_evidence.sh`.
- **AG-048 also covers the modules the tests import from outside the tree.**
  It checked the names of standard-library, runner and pytest-plugin modules
  only. A module the patch adds on pytest's import path is now also harness
  drift when the project's interpreter would otherwise import that name from
  somewhere else: an installed package (asked of that interpreter, with the
  `PYTHONPATH` the runs get, namespace packages included), or the baseline's
  own copy in another directory, when the added one sits where pytest, the
  `pythonpath` setting, a test or conftest that names the directory, or the
  `PYTHONPATH` puts it first. A module installed with the patch's own bytes
  (`pip install .`, an editable install of the tree) is the project's code and
  passes. Measured on the history of five repositories: no change to the
  answer on four; on a fixture-heavy one, 74 of 785 commits that add a module
  reuse a name in such a directory. A copy with the patch's own bytes passes
  too: `pip install .` in the checkout leaves one in `build/lib`, sometimes
  without the package's data files, which it may then lack. Tests that run
  that copy leave the mutants of the real one alive, so the answer is not
  `MERGE` on their word. Tests:
  `test_installed_shadow.py`, `test_pip_build_copy.py`.
- **A Python installed by uv runs inside bwrap.** uv keeps each interpreter
  behind a directory link (`cpython-3.12-linux-…` → `cpython-3.12.12-linux-…`),
  and bwrap bound only the directory the link points at, so the interpreter's
  own path did not exist inside: `--sandbox auto` ran every uv-managed Python
  with no sandbox (said in `sandbox_note`), and `--sandbox bwrap` could not
  start it. The links on the way to the interpreter are now made again inside;
  the directory that holds them is not bound. Tests:
  `test_bwrap_linked_interpreter.py`.
- **Files that act outside the tests go to a person.** A patch that changed a
  dependency list or lockfile, a pre-commit hook, `CODEOWNERS`, a file under
  `.github/` beside the workflows, or editor and agent settings (`.vscode/`,
  `.claude/` and the like), or what a build or another runner starts
  (`setup.py`, `noxfile.py`, Makefiles, `justfile`, other CI services' files,
  `MANIFEST.in`, Sphinx's `docs/conf.py`) merged with nothing said about them:
  no test run shows their effect. They are now listed in `mutation.changed_outside_tests`,
  and a MERGE with any of them is INCONCLUSIVE naming them. Measured on six
  repositories: 0 to 7 of the commits that change Python source also change
  one of these. Tests: `test_changed_outside_tests.py`.
- **Source a traceback quotes is not read as the error that ended the run.**
  A failing test whose code says `except MemoryError:`, or has a comment that
  quotes "No module named pytest", was read as the memory limit or a missing
  pytest: the failure became a harness error and a killed mutant stillborn.
  Lines pytest prints indented or behind `>` are no longer searched. A failing
  test that prints one of those phrases on a line with no indent still reads
  as a harness error, which can make the answer INCONCLUSIVE. Tests:
  `test_quoted_source_is_not_an_error.py`.
- **A new constant imported by name can merge.** A patch that adds
  `TOP = 10` to one file and `from limits import TOP` to another was always
  INCONCLUSIVE, "never judged": the line's only mutant deletes it, the import
  breaks and no test runs. The same happened to
  `DATA = Path(__file__).parent / "data"`, where `*` for `/` breaks the
  import. When every mutant of such a line is stillborn, the line is now
  deleted and, if that breaks the import as well, its value is replaced by
  `None`: a kill answers for the line without entering the ratio, a survivor
  is INCONCLUSIVE. Only for a line that does nothing but name something no
  changed file had; a changed value of an existing name stays INCONCLUSIVE
  when its mutants break the import, as since 3.0.12. Tests:
  `test_second_try.py`.
- **A virtualenv inside the project is not part of the patch.** With `.venv` in
  the checkout, as `uv sync` leaves it, the CLI (the README's first run
  included) and the Action compared its packages with a baseline that has none,
  and a correct patch was INCONCLUSIVE, "added file(s) too large to pair". The
  parts of a virtualenv that git ignores and the diff does not name are now left
  out. A `pyvenv.cfg` alone changes nothing: code git would commit, or that an
  `import` could reach, is judged as before. The MCP server was not affected.
  Tests: `test_virtualenv_in_tree.py`.
- **Text a module runs is judged whatever the module calls the runner.** A
  changed document (`.txt`, `.md`, `.cfg` and the like) counts as code when a
  changed module runs text (3.0.12). Only a direct call was seen, so a runner
  imported or kept under another name left the document unjudged, and the patch
  could reach `MERGE`. Now the module only has to name it. A name built at run
  time is still not seen; `SECURITY.md` says so.
- **A regex is not a module that runs text.** `re.compile("...")` was taken for
  the built-in `compile`, so a fix in a module with a regex plus a line in the
  CHANGELOG was `INCONCLUSIVE`. Tests for both: `test_text_runner_names.py`.

### Changed

- **Upgrading: bwrap is the default sandbox.** `--sandbox` defaults to `bwrap`
  in the CLI, the coverage pass, the MCP server, the Action (`sandbox:` input)
  and `scripts/prepare_evidence.sh`, and the gate refuses to start (exit 3)
  where bubblewrap cannot run the project's interpreter, naming the reason;
  before, `auto` ran the tests with no sandbox there and said so in
  `sandbox_note`. GitHub's hosted Ubuntu runners run it. Where it cannot run,
  install bubblewrap, or pass `--sandbox auto` (the old default) or
  `--sandbox none`, which the answer records. The Action now passes its
  `sandbox:` input to the coverage pass and the gate alike, `none` included.
  The repository's Docker image has no bubblewrap and now sets
  `ADVERSARY_GATE_POLICY="--sandbox none"`, the container being the sandbox; a
  policy passed with `-e` replaces it and needs the flag too.
- **Upgrading: the MCP server needs a pinned baseline.** `verify_repo` now
  runs nothing until the operator sets `ADVERSARY_GATE_BASE_REF` (a commit id
  or `origin/main`), and answers `inconclusive` saying so; before, the pin was
  opt-in and the agent's `base_ref` named the oracle. A server that relies on
  `base_ref` sets `ADVERSARY_GATE_REQUIRE_PINNED_BASE=0`; only `0`, `false` or
  `no` turns the requirement off. With it off, `base_ref` must now be the tip
  of a remote's default branch (`refs/remotes/<remote>/HEAD`, which a clone
  sets) or where `HEAD` left it: the tip of any other pushed branch is refused
  too. An agent that can move `HEAD` still chooses in that mode; the pin is
  what takes the choice away. Tests: `test_agent_baseline_default_branch.py`.
- `verify_repo` answers with `judged_tree`, the git tree id of the files it
  judged. The commit that lands must have it (`git rev-parse <commit>^{tree}`):
  a line edited, a file added or an amend after the answer gives another id.
  Taken with a private index and object directory, so nothing is written to
  the repository, and with no `.gitattributes` applied. Tests:
  `test_judged_tree.py`.
- A new test that fails on the patch (`new_bug`) now asks `see_reason`, not
  `fix_code`: the test is the patch's own, so the error may be in the test.
  Tests: `test_new_test_next_step.py`.
- An honest change that reads a dict key no claim has (an environment
  variable no test sets, a cache no test hits twice) now gets one more
  required mutant, and INCONCLUSIVE when it survives, as an untested arm of a
  conditional expression already does. `next_steps` names the line.
- `scripts/prepare_evidence.sh` runs the coverage command under the gate's
  sandbox (new `--sandbox`, default `bwrap`) and minimal environment, on the
  interpreter `--python` names (default: `python3` on `PATH`). A command that
  relied on the caller's environment, or on the network, needs `--skip-coverage`
  and a report of its own.
- The coverage pass mounts the repository's `.git` read-only under bwrap,
  refuses an `--out-dir` inside `--repo` (exit 3; the report would have been
  removed with the rest), and warns, in the job log too, when it runs with no
  sandbox.
- A patch that changes source and also edits or deletes a test the baseline
  shipped is INCONCLUSIVE, not MERGE, with `human_review_test_edit` naming the
  file. Since 3.0.18 that held only for a patch that changed no source line,
  but the mutants break the source, never the rewritten test, so what the
  patch's copy checks was not measured either way. An honest fix that also
  edits an old test now goes to a person, and so does a new test added to
  an old file with its import line extended: that import can run code
  before the baseline's tests do. A new test file, or new test functions
  added at the end of a baseline test file with nothing else changed, still
  merge, and the reason says so. Tests: `test_rewritten_with_source.py`.

### Documentation

- `docs/EXECUTION_BOUNDARY.md` names a limit no mutation setting closes: a
  patch that changes what an expression already on a line does, only for
  inputs no claim passes (`if n is None:` → `if not n:`), merges when every
  mutant of that line dies, also with `--census-min-mutants`,
  `--mutate-constants` and `--coverage-floor 1.0`. It also says that a `get`
  used as a condition is still out of reach when a stored value is falsy,
  and that `--mutate-constants` does change integer literals.
- `docs/EXECUTION_BOUNDARY.md` says what running with no sandbox costs: the
  patch's tests can rewrite the evidence and the gate's install, so the
  decision is only as trustworthy as the patch. It also says that the gate
  does not look for backdoors, and that `MERGE` does not replace reviewing
  the diff.

## [3.0.18] — 2026-11-21

Holes found by a read-only review of 3.0.17 against the question "what would
a sceptical auditor ask for", by a reader of the code and by the release's own
test runs, each confirmed on a small repository and each with a test that
fails on 3.0.17; the report now says which rules a decision
was made under (a suggestion made in public); and the docs corrected where
they said more, or other, than the code does.

### Security

- **MCP: the coverage pass writes only its own data directory.** It ran the
  patch's tests in the tree the gate then judged, with the whole scratch
  directory writable (under `--sandbox bwrap` too), and the report extractor
  ran from that directory outside the sandbox. The pass now runs on a copy of
  the tree with one empty directory writable; the baseline, the diff and the
  judged tree are written after it, the judged tree is checked against a
  snapshot taken before the diff (a change refuses the run), and the extractor
  runs from a directory made after the pass.
- **Action: the coverage pass may not change the tree it measured.** In
  `base-sha` mode it runs the pull request's tests in the workspace the gate
  then judges as the patch, with the workspace writable. Every file is hashed
  before and after it; a file changed or removed, or a new `.py`, `.pth`,
  `.cfg`, `.ini` or `.toml`, fails the step (exit 4) and names it.
- **Jev: a redirect is refused.** The client followed one with the key in its
  header, to a URL the endpoint check never saw.
- **Jev: the endpoint is checked as urllib reads it.** It is parsed now:
  `https` with no user, password or fragment, or plain `http` to `localhost`,
  `127.0.0.1` or `::1` named exactly. Anything else is refused before a
  request is built.
- **Evidence: a move is a delete and an add.** Both diffs (MCP and Action)
  now pass `--no-renames`, so a moved file reaches the path policy under both
  of its paths. An untracked file whose name holds a control character is
  refused.
- **Action: the setup steps no longer run from the checkout.** Creating the
  gate's venv, installing into it and probing the project's interpreter ran
  `python -m`/`-c` with the pull request's checkout as the working directory,
  which Python searches first. They now run from an empty directory under
  `RUNNER_TEMP`; a relative `python` input is still resolved in the checkout.
- **MCP: a pinned baseline is a commit id or one remote-tracking ref.** A pin
  on a local branch, a tag or `HEAD` moves when the agent commits or tags, and
  a local tag or branch named like the remote ref won git's lookup; such a pin
  now answers `inconclusive` and runs nothing, naming the fix.
  `ADVERSARY_GATE_ALLOW_LOCAL_PIN=1` restores the old behaviour for a server
  whose agent cannot write the repository. **This changes behaviour for a
  server pinned to `HEAD` or a local branch**: it fails closed and says why.
- **A test the full suite skips on the patch is weighed against the baseline.**
  The suite's exit code says nothing for a test it skipped, and a test can
  skip itself over something the patch changed. When the baseline's tests
  skip more on the patch's code than on the baseline, the answer is
  `inconclusive` and `execution.full_suite_skipped` carries both counts. The
  check for rewritten test files has done this since 3.0.14; the full suite,
  on by default, had not. A suite with skips costs one more baseline run.
- **MCP: an agent-chosen baseline is a remote tip or where `HEAD` left one.**
  Any pushed commit was accepted, an older one from before a test existed or
  was tightened included. An agent still chooses among those; pin the
  baseline to take that choice away (README, MCP section).
- **MCP: the operator's policy spells out every flag.** The gate's parser
  accepts an abbreviated flag, the server's own checks read exact names, so
  an abbreviated `--sandbox` reached the gate but not the coverage pass, and an
  abbreviated evidence flag passed the refusal. It is refused now.
- **CLI: a missing network isolation or bwrap is refused before triage.** With
  `--triage jev --require-network-isolation`, the diff was sent to the triage
  endpoint before the run was refused.

- **The whole suite is judged by the baseline's tests alone.** One run of the
  whole suite collects every test module in one process, and the baseline's
  copy of the tests was used only when the patch rewrote one, with the test
  files the patch added kept beside it. That run now uses the baseline's tests
  without the added files whenever the patch changed or added any;
  `full_suite_oracle.added_test_files` lists them. The same holds for the run
  of rewritten tests when the full suite is off. **Cost:** a patch that adds a
  test runs the suite twice, side by side. Reported privately.
- **The claims run in copies of the trees.** Every later measurement read the
  trees the claims had run in. A file the trees shipped that a claim's run
  changed or removed is now recorded (`execution.claims_rewrote`) and keeps
  the answer from `MERGE`; the trees handed to the gate are not written.
- **The neutral copy cannot be told from the mutants.** Its comment and
  assignment are drawn at random for each run, it and every mutant end in a
  comment line of a random length, and every copy keeps the times of the file
  it replaces.
- **MCP: the diff reads the files themselves.** It no longer trusts a copy of
  the index for which files changed.
- **A module imported by a name built at run time is judged as code.**
  `importlib.import_module` and `__import__` with a computed name now count as
  running text, like `exec`: the module they name is code.
- **A patch of tests alone that edits a baseline test goes to a person.** The
  edited copy that would land is not measured, so the answer is
  `INCONCLUSIVE`, with a `human_review_test_edit` step naming the file. New
  test files, and plain new tests appended to a baseline file, still merge.

### Defaults

- **The sandbox is on by default where it can run.** `--sandbox` defaults to
  `auto` in the CLI, the MCP server and the Action: bubblewrap wherever a
  probe shows it can run the project's interpreter, no sandbox elsewhere, and
  the answer says which (`execution.sandbox`, `sandbox_requested`,
  `sandbox_note`). Until now the default was no sandbox. `--sandbox bwrap`
  still refuses to start without it; `--sandbox none` turns it off for tests
  that need the network. **This changes how tests run by default.**
- **A change too small to measure can go to a person instead of failing.**
  A correct one-line fix kills its one mutant, and 1 of 1 cannot clear the
  strength floor, so most small fixes were INCONCLUSIVE and a team's way out
  was `continue-on-error`. The decision is unchanged; when every claim held,
  coverage met the floor and every mutant was killed, the answer now carries
  `human_review` (`kind: small_change`), and the Action's new
  `small-change: review` passes the step for that one case with a warning and
  `review-required: true`. The default (`fail`) behaves as before.
  Suggested in a public review of the README.

### Under which rules (report)

- **Every report records the rules it was judged by.** The decision JSON and
  each decision record in the evidence log carry `coverage_floor` (until now
  it appeared only in a failing reason), `gate_version`, a `policy` block with
  every option that decides an answer as it stood after triage (`--env` by
  name only, never a value) and `policy_sha256`. The MCP answer carries the
  same, and the kind of baseline pin. A test keeps every CLI option classified
  as policy or evidence. Suggested in a public comment on the launch post.

### Fixes

- **Only a change that is small is a small change.** A patch that also
  deleted source, or changed source this engine cannot mutate, could be named
  `human_review: small_change`, which the Action's `small-change: review`
  passes with a warning. Unmeasured source keeps the step red.
- **An appended test that can replace an imported one is reviewed like an
  edit.** A new test function in a baseline test file is no longer taken for
  a plain append when the file imports a name it could replace.
- **A signal death reads the same inside bubblewrap.** bwrap reports a child
  killed by signal N as exit 128 + N where an unsandboxed run reads -N; with
  the sandbox on by default, a mutant the CPU limit killed counted as
  stillborn instead of a hang, and a measured suite lost kills.
- **A `Gate` used again as a library re-checks a file's old tests.** Whether a
  file's baseline tests hold on the patch was cached on the `Gate`, keyed by
  the trees' paths; it is kept for the run now, like the scans of 3.0.17.
  CLI, MCP and Action create one `Gate` per process and were not affected.
- **Jev triage sends a model.** TypeSafe's API requires one and the client
  sent none, so every triage answered an error and changed nothing. It sends
  `jev-latest` unless `TYPESAFE_MODEL` or the new `--triage-model` names one;
  `execution.triage` records the model asked for and the one that answered.
- **A missing tree is a usage error.** A `--baseline` or `--patch` that is not
  a directory read as an empty tree, with a reason that blamed the other one.
  It is exit 3 now, naming the flag.

### Docs

- Corrected against the code: a test that passes on the baseline and hangs on
  the patch is `REFUTED`, not unverified; blank and comment-only lines are out
  of the coverage ratio (AG-040); the `pyvenv.cfg` rule since 3.0.11; the
  operator choices that relax the MERGE conditions, and the limits `next_steps`
  can name; more of the causes of `INCONCLUSIVE`; which resource limits
  apply to which run; a module name written out in `importlib.import_module`
  or `__import__` is read; the evidence log is not tamper-evident (moved from
  the report-worthy list to the known limitations); bwrap drops capabilities
  but keeps the user id; stale links after the README was slimmed; the Action's
  full-suite limit and strength floor; the test-command exit table; the
  performance page's run count; supported Pythons; the findings range on the
  site. Two limits are written down: without the sandbox the gate's runs share
  the machine, and a claim that normalises the code's structure can still
  tell a mutant from the patch (SECURITY.md, Known limitations).
- **No outside code and no CLA.** CONTRIBUTING says the code is written by the
  maintainer alone and lists what is welcome instead: private fail-open
  reports, bug reports with a reproduction, feature requests. `CLA.md` is
  gone, and the release process moved to `docs/RELEASING.md`.
- **Which releases stay published.** The README and this file said only the
  latest release was; every release from 3.0.4 on still is. That stays, and a
  release superseded by a security fix is yanked on PyPI instead of removed.

---

## [3.0.17] — 2026-10-27

A finding of an external audit of 3.0.16 that holds (F-004: a slow scan,
never a wrong verdict), and clearer `next_steps`. No verdict changes.

### Performance

- **The baseline is scanned once per run, not for every claim (F-004).**
  Which baseline files are tests takes parsing every module the baseline
  has, and it ran up to three times per claim; on an installed pandas (1,415
  modules) one scan takes 22.5 s, about 11 minutes for 10 claims. Across the
  claims it now runs once per tree, at the first claim that needs it, and the
  same holds for the patch's test files a new test is checked against on the
  baseline. Which of those files the patch changed is still compared for
  every claim: the runs happen inside the trees, and a file one claim's run
  rewrote is not trusted by the next. The scans belong to the run: a `Gate`
  used from Python without them reads the trees afresh for each claim.

### Clearer answers (no verdict changes)

- **`next_steps` names the real cause, and no loosening flag.** When strength
  was measured but could not count (a changed file the gate cannot judge),
  or nothing else was missing but coverage evidence, the last step repeated
  the census's own status, `off (--census-min-mutants 0)`: not the cause, and
  a flag that loosens how the floor is judged, in a list an agent reads. It
  happened on 3.0.16's run of the gate on itself. The step now says why
  strength fell short, or else the answer's reason, once; the census's status
  appears there only when the operator turned the census on.
- **Ledger: external findings that do not hold.** F-005 (a universal
  Mach-O whose magic is byte-swapped) is recorded in section 23 with why: the
  loader accepts the fat header only big-endian on disk, and both of those
  magics already count as native code since 3.0.16. F-006 (a document run by
  a module the patch left alone) is recorded there too: every module that runs
  text is read, changed or not, and the case described is already judged.

---

## [3.0.16] — 2026-10-25

Holes found by an external audit of 3.0.15 and by a final search on this
release's own changes, each confirmed with a crafted repository; each change
has a test that fails on 3.0.15. Plus clearer answers for a change too small
to measure.

> **Stricter verdicts.** Native libraries in more formats, bytecode under any
> name, and Python text or a formula a module runs from a test folder are now
> judged where they could reach `MERGE`.

### Fixed

- **A universal macOS library is code.** A fat Mach-O (`cafebabe` or
  `cafebabf`, the usual shape of a `.dylib` built for Intel and Apple Silicon)
  was not among the native magics, so one in a test folder, loaded by `ctypes`,
  was skipped unjudged; single-architecture Mach-O, ELF and PE already counted.
  Reported by an external audit of 3.0.15.
- **A Windows library is known by its PE header.** The check took only `MZ`
  followed by `90 00`, the bytes most linkers write; the loader reads `MZ` and
  the `PE` header that offset `0x3C` points to, so a DLL opening `MZP` (as
  Delphi writes it) in a test folder was skipped unjudged.
- **A `.py` name no longer vouches for its content.** A file in a test folder
  named like a Python module was taken as a test and never checked for native
  code, which `ctypes` loads by any name; it is now judged by its content, as
  every other file there is.
- **Python bytecode is code under any name.** A compiled module was known only
  by a `.pyc`/`.pyo` suffix; `SourcelessFileLoader` loads one by any name, so
  bytecode renamed in a test folder was skipped unjudged. It is now known by its
  header.
- **Python text a module runs is code in a test folder too.** Since 3.0.12 a
  document a module runs (`exec`, `subprocess`, a loader) counts as code; a test
  folder was not looked at, so the same text kept there was skipped, and a patch
  that changed only that text, its module already in place, read as a test
  change. There, a changed file counts when it parses as Python and defines
  something and some non-test module runs text, changed or not: a formatter's
  Python samples changed in a project with a module that calls `subprocess.run`
  now read `INCONCLUSIVE`. A `.py` file there counts the same way when such a
  module names it in a string, whole (`"tests/data/rules.py"`) or by its stem
  alone or ending a path; a test it never names stays a test. In the test
  folders of one environment's libraries (numpy, pandas and others), 23 of
  1,375 test modules are named so (pandas' `common.py`); a change to one now
  reads `INCONCLUSIVE`. A test-folder helper the code imports is no test
  here, so text it runs counts too. A formula defines nothing (`a * 3`, read
  by `eval`), so it counts when such a module names its file and it computes
  (an operator, a comparison, a call); a named table or JSON stays data.
  Environment and VCS trees (`.venv`, `node_modules`, `.git`) are not looked
  at, as the scan never did.

### Clearer answers (no verdict changes)

Found by running 3.0.15 as a first-time user would, on a correct one-line fix.

- **A change too small to measure now says so.** Every mutant killed, too few
  of them to clear the strength floor (1/1 bounds it at 0.38; 0.75 takes 5):
  the decision stays `INCONCLUSIVE`, but the `reason` now says *"the change is
  too small to measure at this floor, which takes at least N killed mutants"*,
  and `next_steps` explains it instead of `off (--census-min-mutants 0)`. The
  step names no flag: how the floor is judged is the operator's decision, and
  an agent reads that list. A survivor still reads as weak tests. When the
  operator turned the census on, its own reason (for example *"1 mutant(s),
  below the minimum of 3 for a census"*) is kept in that step.
- **README: "First run, in one minute"**, a copy-paste script from a git
  repository, showing the answer a one-line fix gets and why, and a "Small
  changes" section with the operator's options.
- **Ledger: external findings that do not hold.** A new section 23 in
  `ERRORS_AND_INCONSISTENCIES.md` records F-003 ("a race between mutation
  lanes"), checked against the code: one lane by default, and each opt-in
  lane on its own copy. The real risk of that family stays AG-043.
- **Ledger: external findings that hold in part.** A new section 24 records
  F-004 (the rewritten-test scan repeats for every claim, uncached). Measured
  at about 0.3 s per call on this repository: a slowdown on very large trees
  that ends at most in a timeout `INCONCLUSIVE`, never a wrong `MERGE`. The
  fix is planned for the release after this one.

---

## [3.0.15] — 2026-10-22

Holes found by an audit of 3.0.14 and confirmed with crafted repositories,
plus one found by running the gate on this release's own branch. Each change
has a test that fails on 3.0.14.

> **Stricter verdicts.** With the full suite off, a patch that deletes or
> changes a baseline test file now has that file's baseline tests run on its
> code; a file hidden from git by an index flag, a test helper kept in `.tox`
> or `.nox`, and a module named like an installed pytest plugin are now
> judged where they could reach `MERGE`.

### Security

- **A deleted baseline test is run even with the full suite off.** The
  claims run the baseline's version of their own test only, so with
  `--full-suite-path ''` every other test in a baseline test file the patch
  deleted or changed was judged by nothing. A patch could break code and
  delete the one test that said so, and merge. Those files now run, any
  Python file whatever its name, the baseline's version on the patch's code:
  failing there while passing on the baseline (claims deselected) is `BLOCK`;
  any other failure, or more tests skipped or xfailed than on the baseline
  (a test that skips itself once the patch drops what it looks for), is
  `INCONCLUSIVE`. The run is recorded as `execution.rewritten_tests_run`.
- **A file hidden from git is in the diff.** `verify_repo` read the change
  with `git diff`, which obeys `git update-index --assume-unchanged` and
  `--skip-worktree`, while the patch tree copied the working tree as it was.
  A data file a module reads, changed and marked so, ran in every test yet was
  in no diff, and the patch merged. The diff now reads a private copy of the
  index without either mark; the repository's own index is left as it was.
- **A test helper in `.tox` or `.nox` comes back from the baseline.** The
  baseline oracle puts every baseline test file back over the patch, but it
  skipped those two directories by name, so a helper a repository kept in
  `tests/.nox/` stayed the patch's, and a patch that loosened it merged with
  the bug in place. The environments tox and nox build there are still
  skipped, by their `pyvenv.cfg`.
- **A module named like an installed pytest plugin is the harness.** pytest
  imports every `pytest11` plugin by name, and `python -m pytest` puts the
  tree first on `sys.path`, so a `pytest_ordering.py` the patch added at the
  root ran in place of the installed plugin: three lines cleared the one
  failure that showed the bug, and the patch merged. The plugins installed for
  the interpreter that runs the tests (`--python`) now join the standard
  library and the runner's modules in the shadowing check.

### Fixed

- **A run nested in a tighter limit starts.** Each limit the runner sets was
  asked for as is, and an unprivileged process cannot raise its hard limit:
  `verify_repo`'s coverage pass asks for 4096 open files, and run inside a
  test the gate was judging (256) it died in `preexec_fn` before pytest
  started. Each limit is now capped at the inherited hard one, which is the
  stricter value. Found by running the gate on its own 3.0.15 branch.

---

## [3.0.14] — 2026-10-19

Holes found by a read-only audit of 3.0.12 and confirmed with crafted
repositories. Each change has a test that fails on 3.0.12. There is no 3.0.13.

> **Stricter verdicts.** A claim whose run passed nothing (every test skipped
> or xfailed), a changed native library or compiled module in any directory, a
> changed document next to a module that starts a child process, and a changed
> data file a test names are now `INCONCLUSIVE` where they could be `MERGE`.

### Security

- **A claim that skipped itself is not a pass.** pytest exits 0 when every
  selected test is skipped or xfailed. A baseline test marked
  `skipif(not hasattr(pay, "LEGACY"))` skipped once the patch dropped the
  flag and counted as passing on both sides, so the guarantee it held
  vanished. A pytest run with no count line that says `passed` is now
  "nothing ran".
- **Native code in a test or build directory is code.** A `.so` under
  `tests/_bin/` behind `sys.path.insert` held the logic and, test-pathed, was
  never judged. Compiled modules and native libraries (by name or by their
  ELF, PE or Mach-O header) now count as unjudged source wherever they sit.
- **A document a child process runs is code.** `subprocess.run([sys.executable,
  "rules.conf"])` ran a file of plain assignments, which is not counted as
  Python. A module that starts a process now makes changed documents count,
  as one that calls `exec` already did.
- **A data file a test names is judged.** The code and `golden/expected.json`
  rewritten together kept the old test passing and merged. A changed data
  file (JSON, YAML, CSV, text and the like; not a document such as a README)
  that the diff names and whose name, stem or folder a test mentions now
  counts as unjudged source.

## [3.0.12] — 2026-10-18

Holes found by a read-only audit of 3.0.11 and confirmed with crafted
repositories. Each change has a test that fails on 3.0.11.

> **Stricter verdicts.** A patch that changes a document or data file and also
> runs source text (`exec`, `compile`, `runpy`, a file loader), or adds a zip
> that holds a module, or writes a line whose every mutant stops the tests
> from collecting, is now `INCONCLUSIVE` where it could be `MERGE`.

### Security

- **The MCP server no longer runs the checkout's modules inside the gate.** It
  started the gate with `python -m`, which puts the working directory first on
  `sys.path`; an MCP client starts the server in the checkout the agent
  writes, so a `json.py` there ran in the judge. The Action already ran with
  `python -I`.
- **A claim cannot count its runs.** The mutants ran in one tree and only the
  mutated file was put back, so a test that kept a counter in a file there
  passed the unmutated run and the canary and failed every mutant: a test
  asserting `is not None` scored 12/12 and merged. Every run now starts from a
  fresh copy, and the claims run once more, unmutated, after the mutants; if
  they fail then, the score is not measured.
- **A zip that holds a module is code.** `sys.path.insert(0, "deps.zip")`
  imports from it whatever the file is called (`logo.png` works too), and as a
  non-source suffix or a test fixture it was never judged: the logic sat
  inside it behind one covered import line. Decided by content now, and
  reported as unjudged source.
- **A document Python runs is code.** `exec(open("NOTICE.txt").read())` made a
  text file the logic, and documents are not counted. A changed document or
  data file now counts as unjudged source when it parses as Python and
  defines something, or when a changed module runs source text.

### Fixed

- **A passing run is never rewritten to a harness error.** A run that exited 0
  but printed `pytest: error:` became "stillborn", so a surviving mutant left
  the score instead of lowering it.
- **The "turns the patch back into the baseline" skip is for one-file patches
  only.** In a patch of two files, a `>` flipped in the second one was skipped
  as the baseline, though the claim failed on the baseline because of the
  first; that line went unbroken.
- **A line whose every mutant is stillborn is a blind spot.** A mutant that
  breaks the import (`HOSTS = ["a"] + ["0.0.0.0/0"]`, `+` to `-`) stops
  collection; such a line was left out of the ratio with a note, and the
  other lines' kills merged a change no claim had been tried against.

## [3.0.11] — 2026-10-18

Holes and false verdicts found by reading the code and by crafted repositories
run through the MCP server. Each change has a test that fails on 3.0.10.

> **Breaking for MCP callers.** `verify_repo` now refuses an agent-chosen
> `base_ref` that is not on a remote-tracking branch (a local `HEAD` or an
> unpushed commit) and answers `inconclusive` without running anything. Pass a
> pushed ref such as `origin/main`, or have the operator set
> `ADVERSARY_GATE_BASE_REF`. A repository with no remote cannot be judged from
> an agent-chosen base. The patch side is also no longer the working tree but a
> copy of what a commit would hold: files git ignores are not in it.

### Security

- **The MCP server judges what a commit would hold.** The patch side was the
  working tree itself, so a file kept out by `.gitignore` or
  `.git/info/exclude` ran in every test while appearing in no diff, no
  coverage and no denylist check, and a `MERGE` described code that would not
  be committed. It is now a copy of the tracked files plus the untracked ones
  git does not ignore; the coverage pass runs there too.
- **A `pyvenv.cfg` hides only a virtualenv's own parts.** The harness check
  skipped any directory holding one, so an empty `tests/pyvenv.cfg` (left out
  of the diff) made a `tests/conftest.py` beside it invisible, and that
  conftest could make every mutant pass. Only `bin`, `lib`, `Scripts`,
  `include` and the like are skipped now, and a claim inside them is refused.
- **`.gitattributes` no longer hides a file's lines.** The MCP server and the
  Action diff with an empty tree as the attribute source (git 2.40+), so
  `-diff` or `binary` on a `settings.json` cannot turn its hunks into "Binary
  files differ". The gate also refuses a caller's diff that calls a file
  binary when it is text on the patch side, or was text on the baseline (a
  text file rewritten with one NUL byte).
- **A new file in another encoding stays in the MCP diff.** An untracked file
  that was not UTF-8 counted as binary and left the diff, so its lines were
  never counted (a latin-1 `settings.json` measured 1.0 coverage). Only a NUL
  byte makes a file binary now.
- **Git-quoted paths are unquoted.** A path outside ASCII came through as
  `"b/caf\303\251.py"`, which no path check recognised. The diff is written
  with `core.quotepath=false` and the parser undoes git's quoting.
- **A hunk shorter than its header is refused.** It swallowed the next file's
  header and lines, which then vanished from coverage and the path checks.
- **AG-047: more ways the product reaches a test-pathed module.** Attribute
  chains from an imported name, a test package imported whole, and
  `importlib.import_module` / `__import__` with a literal name.
- **The Action runs its own gate** with `python -I`, not a copy the PR could
  put on `PYTHONPATH`.
- **MCP `mergeable` needs the gate's own `merge`.** Exit 0 with no parsable
  payload, or next to another decision, was reported as mergeable.
- **`--aggression paranoid` is refused.** It was never implemented and ran as
  `normal`. The unused quarantine store is removed.

### Changed

- **The full suite gets a second run before it blocks.** The patch side runs
  alongside the mutants; when it failed there and the baseline passed alone,
  the result was `BLOCK`. It now runs again alone: still failing is `BLOCK`,
  passing is `INCONCLUSIVE` (a time limit under load, or a flaky test).
- **A suite red on both sides says so** in the reason and in `next_steps`,
  instead of quoting a claim that held.
- **A mutant that rebuilds the baseline is not counted,** and the reason says
  when that left a changed line with no mutant (`baseline_mutants_skipped`).
- **`--mutate-constants`** adds integer mutants (`n` → `n+1`); off by default.
- **The MCP coverage pass uses `timeout_seconds`**, not a fixed 600 s.
- **Changed rows are counted at newlines only,** as Python counts them.
- **A low coverage names the configuration and data files** it counted.
- **`--aggression` and `--rounds-used` help** says the rounds are the
  caller's count, never measured; with the defaults `nuclear` decides as
  `normal`.

---

## [3.0.10] — 2026-10-17

Two fixes, both found by reading the code. Each has a test that fails on 3.0.9.

### Security

- **AG-049: a recursive deny glob now matches at the root.** The fallback
  that lets `**/X` match a root-level path stripped `**/` with `str.lstrip`,
  which removes a set of characters, not a prefix. `**/*.env` became the
  literal `.env`, so a root-level `app.env` produced no violation while
  `sub/app.env` did, and nothing said the rule had not applied. It now uses
  `removeprefix`. The other recursive globs only matched at the root because
  a root-level twin was also in the list; a test now checks every one.
- **The bwrap sandbox no longer exposes the whole user base.** To keep pytest
  importable with `HOME=/tmp`, the runner bound `site.USER_BASE` (usually
  `~/.local`) read-only. That also exposed `share/` and `state/`, where other
  tools keep credentials, and since the repository bind is writable a test
  could copy them into the tree. Only the user site-packages and `bin/` are
  bound now. The README sentence on what the guest sees was wrong and is
  corrected.

---

## [3.0.9] — 2026-10-15

One hole in the harness check, found by reading the code, and three gaps
where the gate said too little. Each change has a test that fails on 3.0.8.

### Security

- **AG-048: a module that can shadow a real one is the harness.** `python -m
  pytest` searches the tree's root first, pytest adds the directory of every
  test module and conftest that is not a package, and a `pythonpath` setting
  or a test's own `sys.path.insert` can add more. An `inspect.py`, `json.py`
  or `pytest/` package the patch added in any such directory ran in place of
  the real module, on the patch side only (measured with a harmless marker
  module on pytest 9.1.1), and no harness check named it. The tree comparison
  now checks every directory that is not a package and treats a module or
  package there with a standard-library name, or the name of a module pytest
  loads, as a harness change when the patch adds or changes it. A directory
  without `__init__.py` is not counted (a namespace never wins over a real
  module), virtualenvs are skipped, and a file the baseline already had is
  compared, not refused. The AG-047 resolver also knows a module on pytest's
  path by its bare name, so a `tests/requests.py` the product imports as
  `requests` is product code, measured and mutated. Not reproduced as an
  attack; the decision now names the file. Tests:
  `TestAModuleTheRunnerWouldImportIsTheHarness`,
  `test_a_standard_module_name_on_the_import_path_is_not_a_merge`,
  `test_a_module_on_pytests_path_is_matched_by_its_bare_name`.
- **Claims cut by `--max-claims` with the full suite off are not a `MERGE`.**
  The tests discovery cut were judged by nothing, and the kept claims could
  merge. That is now `INCONCLUSIVE`, with a `raise_limit` step.

### Changed

- **A file the patch only shortened is named.** Nothing in it is left to
  mutate, and the other files' score stood for the patch without a word. It is
  listed as `mutation.removal_only_files` and named in the reason; it does not
  block, since removing an unused import is the common case.
- **Stillborn mutants are named in the reason,** not only counted in the
  artefact.
- **A reason no longer invents stillborn mutants.** When the changed lines
  held only statement-level mutants, none counted, and the reason said "every
  mutant was stillborn (exit codes [])" with none stillborn. It now says that
  no mutant could be counted, and why.

---

## [3.0.8] — 2026-10-15

The low-severity items of the same internal audit as 3.0.7. Each code change
has a test that fails on 3.0.7 and passes here. None was reported from outside.

### Security

- **AG-047 reads more of what the product imports.** The resolver that tells a
  product module wearing a test's name from a real test now follows a chain
  (product -> `tests/a.py` -> `tests/b.py` makes both product), matches a
  top-level module under `src/` by its import name (`src/test_util.py` as
  `test_util`), and reads a module in another encoding (`# coding: latin-1`),
  which it used to skip. Tests: `test_testpaths_content.py`.
- **MCP: an untracked symlink is its target, and a FIFO is not opened.** The
  diff of untracked files followed symlinks, so a link put a file from outside
  the repository into the diff, and read anything, so a FIFO hung the server.
  A symlink is now one line with its target, as git stores it; anything that
  is not a regular file is left out. Tests: `TestAnUntrackedFileIsReadAsGitWould`.
- **MCP: `@file` in `pytest_args` is refused like any option.** pytest 8.2+
  reads further arguments from it.
- **CI's token reads the repository and nothing else** (`permissions:
  contents: read`); every workflow must declare its permissions.
- **Third-party actions are pinned by commit,** the PyPI publisher among them,
  and the tools that build, test and scan releases are exact versions.
- **The floating `v3` tag follows signed tags only.** An unsigned `v3.9.9`
  counted as the newest 3.x and kept `v3` from moving again.

### Fixed

- **A failing `--report` no longer changes the exit code.** The decision was
  printed, then the metrics report raised, and the exit code became a usage
  error under a JSON that said `BLOCK` or `MERGE`. The report's failure is now
  a warning on stderr.

---

## [3.0.7] — 2026-10-15

Fixes from an internal read-only audit of 3.0.6. Each one has a test that
fails on 3.0.6 and passes here. None was reported from outside.

### Security

- **The MCP tool's coverage pass runs inside the operator's boundary.**
  `verify_repo` ran the patch's tests for coverage as a bare subprocess with
  the server's whole environment, outside `--sandbox bwrap` and every resource
  limit, before the gate started. It now goes through the gate's runner: the
  policy's sandbox and network-isolation requirement, the minimal environment,
  and the coverage data directory as the one extra writable path. The report
  is no longer extracted from inside the repository, where a `json.py` the
  patch added would have run. Tests: `test_integrations.py`.
- **The Action's `base-sha` coverage pass runs inside the gate's boundary.**
  `coverage-command` ran as a plain shell step with the job's whole
  environment, outside `sandbox: bwrap`, able to write the baseline the oracle
  reads and the gate's own install. It now runs through the gate's runner
  (`adversary_gate.integrations.coverage_pass`): the `sandbox` input, the
  minimal environment plus `pass-env`/`env`, and one fresh writable directory
  for the report. This bounds the run; the report itself is still produced by
  the patch's code running inside coverage.py, as it must be for coverage to
  be measured. Tests: `test_coverage_pass.py`.
- **Compiled modules are code.** `.so`, `.pyd`, `.pyc` and other files a
  runtime loads were on the not-code list, and Python imports `rules.so`
  before `rules.py`: a change shipped as a compiled file beside the source was
  never judged. They now count as source the gate cannot judge
  (`INCONCLUSIVE`), and the tests never read bytecode from the tree's
  `__pycache__`.
- **Changed decorators, default values and base classes are broken.** These
  lines run on import, so coverage counted them as run with no test looking,
  and they had no mutant. A decorator is now replaced by `lambda f: f`, a
  default by `None`, a base class by `object`. Lines that still get no mutant
  are listed in `mutation.unmutated_lines`; the README says plainly that a
  listed line does not stop a `MERGE`.
- **The diff is read by its hunk counts.** An added line whose text starts
  with `++` (spelled `+++ y` in the diff) was read as a file header and
  dropped, and a removed `-- x` followed by an added `++ y` looked like a new
  file; the diff was also split with `str.splitlines`, which breaks on
  characters such as a form feed that end a line neither in a diff nor in
  Python. Each moved later changed lines onto other rows, where a line that
  ran could cover one that did not. Tests: `test_diff_parsing.py`.
- **The canary does not retry a failure.** A claim that failed on the neutral
  copy was run again and the second run decided, so a claim that read the
  code and failed only the first time passed as one that runs it. Only a run
  a limit stopped is retried now. Tests: `TestTheCanaryDoesNotRetryAFailure`.
- **A patch may not write `pyvenv.cfg`.** The harness check skips a
  virtualenv inside the checkout, recognised by its `pyvenv.cfg`, so a patch
  that wrote one hid every `conftest.py`, `.pth` or pytest config beside it. A
  `pyvenv.cfg` in the diff is now a protected path; a virtualenv CI creates is
  not in the diff and stays skipped. Tests:
  `TestAPatchCannotWriteAVirtualenvMarker`.
- **A release tag's signature is checked, not assumed.** "A person pushes a
  signed tag" was a convention: `pypi-publish.yml` checked the tag's name and
  version and nothing else, so a lightweight or unsigned `vX.Y.Z` tag went to
  PyPI with full attestations, and `release.yml` refused a lightweight tag but
  passed an annotated one with no signature (`git tag -a`). Both now run
  `git verify-tag` against the key in the repository variable
  `RELEASE_ALLOWED_SIGNERS`, kept outside the tree so a push cannot bring its
  own key; with no variable, nothing is published. SECURITY.md carries the
  release key. Tests: `TestOneRouteToPyPI` (static) and
  `TestTheTagSignatureStepRuns`, which runs the publisher's step as written
  against tags signed by the release key, by another key, unsigned and
  lightweight.

### Added

- **MCP: a pinned baseline can be made mandatory.** Unpinned, `verify_repo`
  judged against the `base_ref` the agent passed and only labelled the answer
  `"baseline_chosen_by": "agent"`, and whoever picks the baseline picks the
  oracle. With `ADVERSARY_GATE_REQUIRE_PINNED_BASE=1` and no
  `ADVERSARY_GATE_BASE_REF`, it answers `inconclusive` and runs nothing;
  `gate_policy` reports `baseline_pin_required` and stops listing `base_ref`
  among the agent's controls. Off by default: a server that relies on
  `base_ref` keeps working. Tests: three in `TestVerifyRepoTool`.

### Changed

- **The Docker image runs as an unprivileged user.** It ran as root, so the
  tests it ran -- the patch's code -- ran as root inside the container. It now
  runs as uid 10001, and CI fails if the image ever runs as root again. git's
  ownership check is switched off inside the image, because a mounted
  repository belongs to another uid. The README's *Execution boundary* gains
  a recipe for running a hostile patch: no network, no capabilities, a
  read-only root, a throwaway copy of the repository.

### Tests

- **The 3.0.6 fail-open, end to end.** 3.0.6 was verified at the mechanism
  level only. Now reproduced through the CLI: `calc.py` imports `rate` from
  `test_rules.py`, and the patch changes `rate()` from 2 to 3 next to an
  honest, covered edit. Measured on 3.0.5: the claim was judged with the
  baseline's `test_rules.py` put back and read `no_regression`; the
  collateral suite still caught it (BLOCK), and with it off
  (`--full-suite-path ""`) the answer was **MERGE, exit 0**. On 3.0.6 the
  claim itself fails on the patch (`regression`, oracle `patch`): BLOCK with
  or without the suite. Tests: `TestTheDisguisedModuleEndToEnd` in
  `test_testpaths_content.py`.

---

## [3.0.6] — 2026-10-14

A fail-open an audit raised against the test-file classification: a product
module that wears a test's name was judged as a test and never measured. It is
not reproduced here as an end-to-end attack; the fix is verified by tests at the
mechanism level.

### Security

- **A test file's name is confirmed against who imports it.** The gate decided a
  file was a test by its path alone -- a `test_*`/`*_test.py` name or a `tests`
  directory. A product module wearing one of those names, imported by the code
  under test, was kept out of coverage and mutation and reverted to the baseline
  by the oracle, so a change to it was never judged -- a route, the audit noted,
  to `MERGE` behind a bent assertion. Now a test-pathed Python module that a
  non-test module imports is treated as source: measured, mutated and judged,
  not reverted. A helper imported only by other tests stays a test;
  `conftest.py` and `--test-support` are never reclassified. The detection reads
  imports from the AST, so a module reached only through a path the resolver
  does not match, or through a dynamic import, is not caught; SECURITY.md says
  so. Tests: `test_testpaths_content.py`.

---

## [3.0.5] — 2026-10-14

Two false `INCONCLUSIVE`s and one Android default. Nothing here lets a patch
reach `MERGE` on less evidence than before. Each change has a test that fails
on 3.0.4.

### Fixed

- **`\ No newline at end of file` is not a line.** The diff parser counted
  git's marker as a context line, so every line the patch added after it was
  numbered one row too far down. When the old file ended without a newline, a
  patch that rewrote its last line and added more measured 1/2 although every
  new line ran — `INCONCLUSIVE` — and `next_steps` named a line past the end
  of the file. The marker is skipped. Tests: `TestNoNewlineMarkerIsNotALine`
  in `test_gate.py`.
- **The MCP tool's time limit leaves room for the gate it runs.**
  `verify_repo` defaulted to 900 s, the gate's own limit for one full-suite
  run alone, before the claims and up to 60 mutants; a run past it came back
  `inconclusive` with only the exception's text. The default is 3600 s. A run
  past the limit says so, with a `raise_limit` next step naming
  `timeout_seconds`, and the Hermes example's client timeout (3700 s) no
  longer cuts the gate short. Tests: `TestVerifyRepoTimeLimit` in
  `test_integrations.py`.

### Changed

- **Android: no address-space limit by default (#4).** `RLIMIT_AS` aborts
  every test process on Android, so with the defaults every run there was
  unrunnable until the operator passed `--memory none --full-suite-memory
  none`. On Android (`sys.platform == "android"`, or `sys.getandroidapilevel`
  present) both now default to none; a limit that is asked for still applies,
  and the artefact records `execution.android`. Elsewhere the defaults stay
  512M and 4G. Tests: `TestAndroidHasNoAddressSpaceLimitByDefault` in
  `test_execution_and_claims.py`.

---

## [3.0.4] — 2026-10-13

From here on this file is written in English.

Closes six ways to get a `MERGE` the evidence did not earn and two false
`INCONCLUSIVE`s, found by an audit of 3.0.3, and the release route that left
`uvx adversary-gate-mcp` on 3.0.0. Each code fix has a test that fails on
3.0.3.

### Changed

- Documents and comments no longer carry local paths (`/home/...`); MCP
  client lists read "any MCP client", and test fixtures use neutral model
  labels.

### Fixed

- **A branch that shares its line with its guard is measured.** On 3.0.3, with
  default flags, a patch that turned `return x + 1` into
  `return 999 if x == 0 else x + 1`, next to two honest and tested refactors,
  reached `MERGE` — 5/5 mutants killed, lower bound 0.753, diff coverage 1.0 —
  while `value(0)` went from 1 to 999. Coverage is per line and the line ran,
  through the `else`; the guard's only operator mutant (`==` → `!=`) sends the
  tested input into the hidden arm, so the test killed it and the kill counted
  as strength. The same held for `x == 0 and 999 or x + 1`, for the ternary
  split over two lines, and for `if x == 0: return 999` with the body on the
  header's line. A conditional expression is now also replaced by each of its
  arms, an `and`/`or` loses its last operand, and an `if` or `case` whose body
  sits on the header's line is switched off (`kind: "branch"`, first on its
  line). A survivor means a branch on a changed line that no claim takes: it is
  listed in `mutation.blind_spots`, `suite_strength_unverified` is `true` and
  the decision is INCONCLUSIVE, whatever the other mutants scored (the ratio
  stays what the operator mutants measured); `next_steps` names the line.
  Killed, these mutants stay out of the ratio, so they cannot pad it. Two shapes stay open and are written down in the README:
  a special case kept in data (`{0: 999}.get(x, x + 1)`), and a body on its own
  line with an operator on it, inside the coverage floor's tolerance and
  outnumbered by honest kills. Tests: `test_hidden_branches.py`;
  each fails on 3.0.3.
- **Every changed line is broken at least once.** The 12 mutants were the
  first 12 changed lines in file order, and nothing said which lines were left
  out: twelve whitespace-only, tested changes followed by three untested
  boundary changes (`>=` → `>`) merged at 12/12. A line no operator reaches
  was never broken either: `return a` → `return b` merged beside a tested
  line, with `fix_proven`. Now each changed line gets its first operator site
  or a statement-level mutant (a call on its own line and an `assert` are
  listed in `mutation.unmutated_lines` instead), the sample is filled to 12,
  and `--mutation-max` (default 60, was 12) is a ceiling: a change that needs
  more to break every line once is not measured, and the reason says how far
  to raise it (`mutation.mutants_needed`). A statement-level survivor is a
  blind spot too, like a branch one.
- **A rewritten claim test meets the mutants as it was judged.** The verdict
  read a test the patch rewrote from the baseline's copy, but the mutants ran
  the patch's: asserts the patch added to `test_total` killed 6/6 while the
  baseline's copy called none of the changed functions -> `MERGE`. Claims
  judged with the baseline's copy now run in the oracle tree (the patch's code,
  the baseline's tests), the rest in the patch's tree; a mutant is killed when
  either side fails.
- **A changed file that is not UTF-8 is not skipped.** A
  `# -*- coding: latin-1 -*-` module changing `>=` to `>` was never read by the
  mutation engine, and the other files' 6/6 stood for the patch -> `MERGE`. The
  strength is now not measured, and the reason names the file.
- **The canary breaks a piece of the changed line, too.** It only appended a
  comment, so a new test asserting `"return a + b * a - b + a * b" in source`
  passed it and "killed" every mutant -> `MERGE` with `fix_proven`. The copy
  now also puts a space after each token a mutant would swap. A claim that
  normalizes the text before comparing can still pass; README says so.
- **The canary's probe no longer shows in `locals()`.** 3.0.1's
  `__adversary_probe__ = 0` stayed bound, so an honest test of
  `return locals()` failed on the copy and the patch was INCONCLUSIVE as
  "reading the code". The probe is deleted on the same line.
- **The coverage report reads the project's config again.** 3.0.3 reported
  through the Action's rcfile (or a report-only one in
  `prepare_evidence.sh`), which replaces the project's config: with
  `[tool.coverage.run] data_file = "cov/data.db"` the run wrote one file and
  the report looked for another, "No data to report", INCONCLUSIVE. The
  default commands use `coverage json --ignore-errors`; the discover path,
  whose run also uses the Action's rcfile, is unchanged.
- **One route to PyPI, from a signed tag.** 3.0.2 and 3.0.3 were released by
  the Release workflow, which created the tag itself with the workflow token
  and uploaded the core alone with an API token. Events from that token start
  no other workflow, so Publish to PyPI — the only workflow that builds the
  MCP package — never ran: `uvx adversary-gate-mcp` and the MCP registry kept
  serving 3.0.0, pinned to the core 3.0.0 and missing every fix of 3.0.1. The
  core files of 3.0.1–3.0.3 carry no provenance attestation, and the tags
  `v3.0.2` and `v3.0.3` are not signed. Now a person pushes a signed tag, the
  push publishes both packages through Trusted Publishing, and the Release
  workflow refuses to run without that annotated tag or while PyPI lacks
  either package; neither workflow reads an API token, and Publish to PyPI
  runs the suite before it builds. SECURITY.md states the
  attestation gap. Tests: `TestOneRouteToPyPI` in
  `test_release_consistency.py`; five of its six fail on 3.0.3.

---

## [3.0.3] — 2026-10-12

Um frame compilado sem arquivo atrás não mata mais o relatório de coverage.
Os testes de canário deste repositório executam
`compile(..., "m.py", "exec")` — o nome é rótulo, não arquivo — e o coverage
registrava esses frames como `m.py` na raiz do workspace; o `coverage json`
se recusava a escrever o relatório inteiro por causa deles, e o job
"Composite action discovers claims" do CI morria sem gravar evidência alguma
desde o 3.0.1 (runs 89–91 e o push da correção de versão). A Action e o
`prepare_evidence.sh` passam a gerar o relatório com `ignore_errors = True`:
o arquivo sem origem vira aviso, e o relatório sai. O contrato fica em
`test_execution_and_claims.py`; a prova de execução é o próprio job dogfood,
que roda a ação sobre esta suíte envenenada.

Leva adiante o conteúdo da `3.0.2` (uma versão em todo lugar). O CLI no PyPI
não era afetado — ele só lê o JSON que o usuário gera —, mas a Action em
`@v3` e o caminho do MCP passavam pelos comandos default corrigidos aqui.

---

## [3.0.2] — 2026-10-12

Consistência de versão. A `3.0.1` foi publicada com o bump só no `pyproject.toml`:
`__init__.py`, `README.md`, `demo/demo.py`, `site/index.html`,
`packaging/mcp/pyproject.toml` e `server.json` seguiam dizendo `3.0.0`. A
`tests/test_release_consistency.py` — escrita para pegar exatamente esse defeito —
acusava 8 testes em todas as versões do CI (runs 89, 90 e 91), e o wheel no PyPI se
reporta como `3.0.0` pelo `__version__`: o `METADATA` diz `3.0.1`, e os dois valores
convivem no mesmo install. O PyPI não substitui arquivo de versão publicada, daí
esta versão existir.

O comportamento do gate não estava entre os 8: 396 testes de lógica passavam em
todas as versões. O que faltava era o artefato dizer a mesma versão em todos os
lugares — o defeito que a própria suíte de consistência foi escrita para impedir
(ver o cabeçalho de `test_release_consistency.py` e o AG-026). O release da `3.0.1`
no GitHub recebeu a nota de correção no corpo.

### Alterado

- Versão para `3.0.2` nos sete lugares que a suíte de consistência mede, mais os
  pins de instalação do README e do site.
- A seção da `3.0.1` abaixo ganhou data e a nota do drift: o corpo já estava escrito
  sob `[Unreleased]`, com "Nenhuma foi publicada", enquanto a tag e o pacote já
  existiam havia horas.

---

## [3.0.1] — 2026-10-12

Fecha 7 formas de enganar o gate que a `3.0.0` não pegava. A tag saiu às 18:45 UTC.

### Corrigido

Estas correções valem a partir da 3.0.0 e não reeditam a tag `v3.0.0`. Cada conserto
de código tem teste que falha na 3.0.0 (conferido rodando os testes novos contra ela);
os textos de ajuda, a nota do Android e o CI não têm teste. O bump de versão saiu
incompleto — o drift está na `3.0.2` acima.

- **Arquivo novo que não pode ser pareado deixa a força não medida** (B). Acima de 400
  arquivos `.py` ou 5000 linhas na baseline, um módulo que o patch cria não era mutado,
  e a força saía medida sobre o resto. Um patch misto chegou a MERGE com o código novo
  sem julgamento.
- **A referência precisa passar, com ou sem limite de tempo** (D, UX-4). Se as claims
  falham sem mutação, a força não é medida: um mutante que falha do mesmo jeito não é
  morte. Sem `--timeout`, a referência era pulada e o canário marcava claims que já
  falhavam como sensíveis ao texto.
- **Claim que lê o arquivo, a árvore inteira ou o bytecode da função alterada não passa
  no canário** (A). O canário agora também acrescenta, no bloco de cada instrução que o
  patch escreveu, uma atribuição sem efeito, que muda a árvore e o bytecode. Uma claim
  que compara o hash da AST passava com o canário de comentário e dava MERGE com força
  1,0. O conserto é parcial: uma claim que lê um pedaço menor da árvore, como uma
  expressão só, ainda passa. A atribuição nunca vai antes de uma docstring nem dos
  `from __future__`; uma linha como `if x: return y` a recebe antes do `if`, e uma
  linha `case`, no bloco dela. Se a cópia neutra não puder ser montada para um
  arquivo alterado, a força não é medida (antes o arquivo era pulado em silêncio).
- **O MCP não para mais com um arquivo binário alterado** (achado ao conferir o C). Na
  3.0.0 o MCP passava `--text` a todo arquivo e lia a saída do git como texto estrito:
  um PR que alterava uma imagem parava com `UnicodeDecodeError`, e um `.py` em outra
  codificação também. Agora o `--text` vai só aos `.py`, e a saída é lida em bytes.
- **Arquivo Python que o git mostra como binário é recusado** (C). Com `-diff` ou
  `binary` no `.gitattributes`, o `git diff` escreve `Binary files ... differ`, e as
  linhas alteradas somem da diff de cobertura: um PR que mudava `calc.py` oculto e
  tinha cobertura em outro arquivo dava MERGE. Agora `validate_diff` recusa (exit 3), e o
  `prepare_evidence.sh` usa `--no-textconv` e passa `--text` só aos arquivos `.py`: num
  binário, como uma imagem, `--text` escreve os bytes como linhas que nenhum teste roda.
- **A segunda linha de uma instrução conta como coberta quando a instrução rodou** (E).
  O coverage.py marca uma instrução só pela primeira linha, então a segunda contava
  sempre como não coberta. O gate agora lê o arquivo do patch para saber a que instrução
  a linha pertence. Se a instrução não rodou, a linha continua contando contra o patch.
  Docstring continua contando e nunca é coberta.
- **Documento não é código, e patch sem linha de código não mede cobertura** (E, e um buraco achado ao conferir). README, LICENSE, CHANGELOG e afins saem do cálculo. Um patch que muda documentação ou configuração e nenhuma linha de código não tem o que cobrir: a razão de cobertura fica *não medida* e a decisão não pode ser MERGE por cobertura. Um PR só com testes continua como na 3.0.0, com 1,0 por vacuidade: teste alterado é julgado pela cópia da baseline, e `conftest.py` novo é caminho protegido. Na 3.0.0, apagar uma linha do README dava cobertura 1,0, e uma claim que lia o README passava: MERGE.
- **Rótulo FIXED confirmado sem o lado do patch** (#4 do relatório de validação, resíduo do AG-043). Os dois lados de uma claim rodam ao mesmo tempo; quando a baseline falha assim, o gate agora reexecuta a baseline sem o lado do patch antes de aceitar o rótulo. A suíte completa ainda pode rodar ao lado; `--serial-sides` tira isso também. A decisão não dependia do rótulo; `fix_proven` dependia.
- **Próximos passos nomeiam o limite que matou a claim** (#1, issue #4). SIGABRT ou SIGSEGV indica `--memory` (no Android, `--memory none`); SIGKILL ou SIGXCPU indica `--timeout` e `--cpu-seconds`.
- **Mensagem de sinal correta** (F). Um processo morto por SIGABRT ou SIGSEGV é, em geral,
  o limite de memória, e a mensagem agora diz isso, em vez de mandar aumentar o timeout.
- **`--test-path .` tem mensagem própria** (G): pede um arquivo de teste, não "escapes
  repository".
- **Textos de ajuda** de `--test-path`, `--memory` e `--full-suite-memory` dizem qual
  limite cada um governa e que, no Android, `--memory none` é o caminho.
- **Android/Termux documentado** (PF-1): `RLIMIT_AS` aborta processos lá; use
  `--memory none` e `--full-suite-memory none`.
- **CI** passa a testar Python 3.13 e 3.14.

---

## [3.0.0] — 2026-10-11

A primeira versão sob AGPL-3.0-only. Traz as correções do AG-045 e do AG-046 —
as mesmas que a `2.14.2` leva para a linha MIT — e a nova licença. A tag
flutuante `v3` nasce aqui; a `v2` continua na linha 2.x.

### Corrigido

- **AG-046 — um teste que lê o código não mede nada.** Os claims passam a rodar
  também numa cópia do patch com um comentário ao fim de cada linha que ele
  escreveu; se falham ali, leem o texto do código (hash, `inspect.getsource`) e
  não o comportamento: a força fica não medida e `fix_proven` vira `false`.
  Antes, esse teste chegava a MERGE com força 1,0. A linha de decisão do
  registro de evidências (`--evidence-log`) segue a mesma regra: as contagens da
  resposta e do registro saem de um lugar só.
- **Arquivos novos recebem mutantes.** Antes, um módulo que o patch cria nunca
  era mutado. Agora é mutado nas linhas que o patch escreveu, quando dá para
  compará-lo com o baseline; renomeado ou copiado, é comparado com o arquivo do
  baseline de que veio. `mutation.added_files` diz o pareamento e se cada
  arquivo foi mutado.
- **AG-045 — o baseline do MCP é o que o id do commit contém.** O baseline passa
  a ser lido objeto a objeto (`ls-tree` + `cat-file`), com a substituição de
  objetos desligada, e cada blob é conferido contra o id que a árvore cita; o
  `ref` é resolvido uma vez por execução e o diff roda contra esse id, sempre
  como texto. `verify_repo` devolve `baseline_sha`, e `gate_policy` diz se o pin
  do operador é um id de commit (que não se move) ou um nome de ref. Limite
  mantido: um agente que executa código com o mesmo usuário ainda alcança a
  pasta temporária do gate (a fronteira já documentada).

### Alterado

- **Licença: AGPL-3.0-only, com termos adicionais.** Qualquer cópia
  modificada, inclusive oferecida como serviço, tem que publicar o código. O
  `NOTICE` traz os termos que a seção 7 da AGPL permite: manter os avisos de
  autoria, marcar a versão modificada, não usar os nomes Sanflow/Sanflow10 para
  promover derivados e nenhum direito à marca AdversaryGate. A linha 2.x, até a
  `2.14.2`, foi publicada sob MIT e continua sob MIT para quem a obteve. Licença comercial, sem as obrigações da AGPL, sob consulta.
- **Versão major por causa da licença.** Nenhum contrato da ferramenta mudou;
  o número muda para que a troca de licença não chegue em silêncio a quem segue
  `@v2` ou instala `adversary-gate` sem limite de versão. Para ficar no MIT:
  `@v2` ou `adversary-gate<3`, que recebem as mesmas correções na `2.14.2`.
  (Essas rotas não existem mais: ver o topo deste arquivo.)

---

## [2.14.1] — 2026-10-09

Corrige dois fail-open achados na revisão da `2.14.0` (ledger, seção 18). A tag
flutuante `v2` passa para a `2.14.1` sozinha quando o Release roda; quem fixou
uma versão anterior (`@v2.14.0`, `==2.14.0` ou mais antiga) deve atualizar. O
padrão da `2.14.0` podia dar `MERGE` para um teste que não confere nada.

### Corrigido

- **AG-043 — uma execução que outra execução fez falhar contava como mutante
  morto (só na `2.14.0`).** Os mutantes rodavam em paralelo e a suíte completa
  junto com eles, e só a morte por limite de tempo era refeita sozinha. Uma
  execução que falha porque outra mexeu na mesma coisa fora do repositório (um
  caminho fixo em `/tmp`, uma porta, um banco de teste) sai com exit 1, igual a
  uma detecção. Medido: um teste que não confere nenhum valor foi de 0/8 mortos
  (`INCONCLUSIVE`) para 8/8 e `MERGE`; só a suíte ao lado, com os mutantes um
  por vez, já levava 0/8 a 4/8. Agora a mutação espera a suíte terminar e roda
  um mutante por vez. Custo no caso real que mais ganhava com o paralelo
  (more-itertools d992be0, 12 mutantes): a parte do gate foi de 126,5 s para
  153,6 s, com a mesma decisão e os mesmos 12/12 mortos. As claims continuam
  rodando com os lados juntos e com a suíte ao lado: ali a interferência pode inflar o rótulo
  `fixed` (`fix_proven`), nunca a decisão; `--serial-sides` evita.
- **AG-044 — o baseline perdia o que o `.gitattributes` do projeto tira do
  pacote.** O baseline era montado com `git archive`, que aplica os atributos
  de exportação: `export-ignore` tira arquivos e `export-subst` os reescreve.
  Num projeto com `tests/ export-ignore` (prática comum para deixar os testes
  fora do sdist), o baseline saía sem os testes, um teste reescrito pelo patch
  era julgado como novo e o oráculo do baseline (AG-021) não se aplicava. Na
  Action e no servidor MCP, o baseline agora é a árvore do commit escrita por
  um índice temporário (`read-tree` + `checkout-index`): todo arquivo como foi
  commitado, como o checkout do workspace o escreveu, sem tocar no índice nem
  na árvore de trabalho.

### Adicionado

- **`--mutation-workers N`** (padrão 1): mutantes ao mesmo tempo, cada um na
  sua cópia da árvore. Só para testes que não dividem nada fora do
  repositório; recusado junto com `--census-min-mutants`, porque uma contagem
  completa exige todos mortos e lê a razão exata. `--serial-sides` força 1.

### Alterado

- **A documentação do servidor MCP diz o limite do baseline fixado:** fixar a
  ref nomeia o baseline; não é defesa contra um agente que pode escrever no
  `.git` do repositório (refs, objetos, configuração) — esse agente tem que
  rodar onde não pode, como qualquer código que roda com os seus privilégios.
- **`TestWholeFileRunsHaveSuiteLimits` deixou de depender da máquina:** usava
  `--timeout 1` fixo e falhava onde o pytest leva mais que isso só para subir
  (1,8 s com alguns plugins). O limite sai de uma execução medida na hora.

---

## [2.14.0] — 2026-10-08

**Errata (2.14.1).** Duas afirmações desta seção não valem para os mutantes.
"Cada um desses derruba um lado, o que termina em BLOCK ou INCONCLUSIVE, nunca
em MERGE" vale para os lados de uma checagem; uma execução de mutante que
outra execução fez falhar contava como **morta**, a direção do `MERGE`
(AG-043). E "a decisão ... saíram idênticos" foi medido numa matriz cujos
testes não dividem nada fora do repositório, onde isso não aparece. Use a
`2.14.1`.

O gate ficou mais rápido sem mudar o que decide. Os lados baseline e patch, a
suíte completa e os mutantes passam a rodar ao mesmo tempo. Na matriz de
cinco casos reais do more-itertools, a parte do gate em relação à `2.13.0`
caiu de 319→127 s, 177→101 s, 285→109 s e 285→108 s (a reversão 6b1907d, que
não tem nada para sobrepor, ficou em ~90 s). A decisão, `fix_proven`, as
claims e o morto/sobrevivente de cada mutante saíram idênticos. `--serial-sides`
volta tudo ao modo um-depois-do-outro.

### Alterado

- **Os dois lados de cada verificação rodam ao mesmo tempo.** A claim no
  baseline e no patch, o arquivo de testes do baseline nos dois lados (AG-021)
  e, quando o patch reescreveu testes, a suíte completa no patch e no
  transplante. As execuções são as mesmas, na mesma quantidade e em diretórios
  diferentes. Em cinco casos reais do more-itertools (reversão, correção e
  correção com asserções esvaziadas), a decisão, `fix_proven` e a
  classificação de cada claim saíram idênticas, e a parte do gate caiu
  de 285→156 s, 319→199 s, 177→119 s e 286→171 s (a reversão 6b1907d, sem par
  a sobrepor, ficou em ~90 s). O que a sobreposição pode mudar é o que a
  disputa por máquina causa: um limite de tempo de relógio estourado, memória
  para dois processos, estado que os lados dividem fora do repositório (um
  caminho fixo em `/tmp`, uma porta, um `HOME` passado com `--pass-env`).
  Cada um desses derruba um lado, o que termina em BLOCK ou INCONCLUSIVE,
  nunca em MERGE; um lado que estourou o tempo não é repetido, porque uma
  segunda chance também seria uma segunda chance para um teste que só trava
  às vezes. `--serial-sides` volta ao modo um-depois-do-outro, e o artefato
  registra o modo em `execution.serial_sides`. Quando a suíte completa passa
  no baseline e estoura o tempo só no patch, `next_steps` sugere subir o
  limite ou `--serial-sides` em vez de "corrigir o código".
- **A suíte completa roda junto com as claims e os mutantes**, não depois
  deles. Ela não depende de nada que eles encontram, então começa antes da
  primeira claim, numa cópia do patch feita nesse momento (com `.git`, para
  uma suíte que consulta o git não falhar só na cópia e virar "regressão
  colateral"), e o baseline continua rodando só se o patch falhar. A disputa
  por máquina abria um caminho para fail-open: um mutante que estoura o tempo
  conta como morto (AG-042), e um estouro causado pela suíte ao lado inflaria
  o score. Por isso um mutante que estoura o tempo enquanto a suíte ainda roda
  é repetido depois que ela termina, sozinho, e a repetição decide
  (`rerun_alone` no artefato traz o código da primeira); a repetição só pode
  trocar morto por sobrevivente ou natimorto. A execução de referência é
  repetida do mesmo jeito quando saiu lenta demais sob carga. Na matriz dos
  cinco casos do more-itertools, a decisão, `fix_proven`, as claims e o
  morto/sobrevivente de cada mutante saíram idênticos, e a parte do gate caiu
  de 192→145 s, 120→100 s, 158→106 s e 153→103 s (a reversão 6b1907d ficou
  em ~93 s). `--serial-sides` também desliga isto (suíte depois, no próprio
  diretório do patch), e o artefato registra o modo em
  `execution.full_suite_alongside`.
- **Mutantes rodam em paralelo**, metade das CPUs e no máximo 4 ao mesmo
  tempo, cada worker na sua própria cópia da árvore; o artefato traz a
  quantidade em `execution.mutation_workers` e as entradas saem na ordem do
  plano, seja qual for o worker que terminar primeiro. Toda execução teve
  vizinhas, então a mesma regra de cima vale: um mutante morto pelo relógio é
  repetido sozinho, depois que todos terminam, e a repetição decide. Um morto
  pelo limite de **CPU** não é repetido, porque tempo de CPU é do próprio
  processo e não cresce com a disputa, a não ser que a referência sem
  mutação tenha usado um terço desse limite (aí ele também é repetido). Na
  matriz do more-itertools, o morto/sobrevivente de cada mutante, as claims e
  a decisão saíram idênticos ao modo um-por-vez, sem nenhuma repetição; o
  ganho aparece onde há mutantes em número (d992be0, 12 mutantes: 145→127 s),
  e com 3 mutantes é nulo. `--serial-sides` volta a um por vez.
- **O transplante da suíte completa é copiado antes de a suíte do patch
  rodar** (antes, depois). Arquivos que a suíte do patch gerava dentro do
  repositório não entram mais na cópia que o oráculo do baseline julga.
- **A criação de cada processo de teste é serializada** (só o `fork`; a espera
  pelo processo continua em paralelo): `preexec_fn`, que aplica os limites, é
  documentado como inseguro com outras threads rodando.

---

## [2.13.0] — 2026-10-07

A Action expõe o código de saída do gate, para que um workflow possa separar
`BLOCK`, `INCONCLUSIVE` e erro sem `continue-on-error` às cegas.

### Adicionado

- **Saída `exit-code` na Action** (0 merge, 1 block, 2 inconclusive, 3/4 erro
  de uso ou do harness; vazia se a Action parou antes do gate). Um workflow que
  quer deixar `INCONCLUSIVE` passar onde a medição é impossível (C++, SQL)
  precisava de `continue-on-error`, que deixa passar `BLOCK` junto; e
  `decision` não serve para separar, porque uma execução sem veredito (exit
  3/4) também lê `inconclusive`. Receita no README. Apontado por um leitor do
  artigo no dev.to.

---

## [2.12.0] — 2026-10-07

O gate operado como agente até o `MERGE`. Mutantes rodam só as claims (AG-039);
`next_steps` diz o que transformaria cada resultado em `MERGE`; mutante que trava
os testes conta como morto (AG-042); comentário deixou de contar como linha sem
teste (AG-040); contagem completa experimental, desligada por padrão. Validação
de 06/out, 40 execuções reais do `more-itertools` (padrão e
`--census-min-mutants 1`): nenhum bug reintroduzido chegou a `MERGE`, e 7 de 8
correções reais foram provadas (`fix_proven`). Detalhes no ledger, seções 16 e 17.

### Desempenho

- A checagem de que os testes antigos de um arquivo ainda passam roda **uma vez
  por arquivo**, não uma vez por teste novo nele: ela depende do baseline, do
  patch e do arquivo, não de qual teste perguntou. `def2dab` real (três testes
  novos num arquivo): 782 → 477 s, mesma decisão.

### Corrigido

- **AG-039** — mutantes rodam os node ids das claims, não seus arquivos de
  teste inteiros: a força não pode mais ser inflada por um teste fora das
  claims que falha de qualquer jeito, e arquivos grandes não deixam todo
  mutante "natimorto". O `reason` separa mutante morto por limite.
- **AG-040** — linhas adicionadas em branco ou só de comentário (em `.py`) não
  contam mais como linhas alteradas sem teste na cobertura de diff.
- **AG-042** — mutante que faz os testes nunca terminarem conta como morto,
  desde que as claims sem mutação terminem em menos de 1/3 do limite
  (`reference_run` no artefato); senão continua natimorto.

### Adicionado

- **`next_steps`** no artefato e no `verify_repo` (MCP): o que transformaria
  um resultado em `MERGE`, em ações que um agente executa — cobrir linhas,
  matar um mutante nomeado, adicionar um teste novo, corrigir o código, pedir
  revisão humana de um teste do baseline alterado, subir um limite. Nunca
  sugere editar teste do baseline, harness, piso ou política.
- **`--census-min-mutants N` (experimental, padrão 0 = desligado):** quando a
  mutação cobriu todos os pontos da mudança e todos morreram, julga a razão
  exata em vez do limite de Wilson. Detalhes e a validação em 24 execuções
  reais no ledger, seção 16.

---

## [2.11.0] — 2026-10-05

O gate usado como agente: o servidor MCP ligado a um agente de código e chamado sobre
oito correções reais do `more-itertools`, nos dois sentidos. Antes: 4 de 8 bugs
reintroduzidos bloqueados, 0 de 8 correções provadas. Agora: 7 de 8 e 6 de 8,
nenhum `MERGE` errado em 16 execuções. Detalhes no ledger, seções 14 e 15.

```bash
uvx adversary-gate-mcp
```

### Corrigido

- **AG-033** — a suíte colateral rodava sob os limites de um teste
  (`--timeout 30`, `--cpu-seconds 10`) e morria dos dois lados em qualquer
  suíte de tamanho real; patches que só removem código voltavam `INCONCLUSIVE`
  em vez de `BLOCK`; e sob 512M de memória o pytest de uma suíte real morre
  com `MemoryError`. Novos `--full-suite-timeout` (900),
  `--full-suite-cpu-seconds` (nenhum) e `--full-suite-memory` (4G).
- **AG-034** — o `reason` explica a decisão quando ela veio da suíte colateral
  (regressão fora das claims, ou suíte morta pelo limite).
- **AG-035** — o arquivo `.git` de uma worktree ou submódulo não conta mais como
  código estrangeiro alterado.

### Adicionado

- **Teste adicionado pode provar a correção (FAIL_TO_PASS).** Um teste que o
  patch acrescenta roda contra o código do baseline; falhando lá (exit 1, em
  todas as execuções) e passando no patch, vira `fixed` e `fix_proven: true`.
  Medido: 6 de 8 correções reais do `more-itertools` (antes 0).

### Corrigido (cont.)

- **AG-036** — a rodada do arquivo de teste inteiro (teste novo num arquivo
  existente) usa os limites da suíte colateral.
- **AG-037** — teste definido numa mixin vira os nós das classes que o
  executam.
- **AG-038** — `BLOCK` pelo oráculo do baseline diz que mudança de
  comportamento intencional precisa de revisão humana do teste alterado.
- O `reason` de um `INCONCLUSIVE` com todas as claims verificadas nomeia o
  piso que faltou.

### Desempenho

- **`verify_repo` (MCP) não gera mais `coverage json --show-contexts`.** Ele
  escrevia toda linha de todo arquivo medido com todo teste que a executou —
  no `more-itertools`, 193 s e 312 MB — para um relatório do qual descoberta
  e cobertura de diff só leem as linhas alteradas. Agora lê o banco do
  coverage direto, só para os arquivos e linhas do diff (0,3 s). Medido em
  duas reversões reais: 411 → 278 s e 412 → 332 s, mesmas decisões.

---

## [2.10.0] — 2026-10-05

As ferramentas MCP dizem a quem chama quando chamar e o que acontece; o extra
`[mcp]` passa a exigir um SDK que de fato sobe o servidor.

```bash
uvx adversary-gate-mcp
```

### Adicionado

- **Título e dicas de comportamento nas ferramentas MCP** (`annotations`):
  `gate_policy` é somente leitura, idempotente e não sai da máquina;
  `verify_repo` não é somente leitura e é *open-world* — os testes do
  repositório rodam, e um `--triage` do operador manda o diff para fora.
- **Descrições das ferramentas reescritas** para quem chama: quando chamar,
  o que acontece, efeitos colaterais (os testes do repositório executam; a
  rodada de cobertura usa o repositório como diretório de trabalho), timeout
  vira inconclusive, e o que volta. `tests/test_integrations.py`
  (`TestToolMetadata`) trava as dicas.

### Corrigido

- **Piso do extra `[mcp]`: `mcp>=1.9` → `mcp>=1.14`.** Medido em 1.9.4, 1.12 e 1.13:
  o `tool()` do SDK falha ao registrar `verify_repo`
  (`issubclass() arg 1 must be a class`) e o servidor não sobe; 1.14, 1.30 e
  2.3 registram as duas ferramentas. Quem tinha um SDK antigo fixado recebia um
  servidor quebrado.
- O registro das ferramentas passa ao SDK só os argumentos que o `tool()`
  dele aceita, e nunca tenta de novo após um erro: um registro que falha
  estoura, em vez de deixar a ferramenta de fora em silêncio.

---

## [2.9.0] — 2026-10-05

O servidor MCP com um comando só, do jeito que os registros de MCP instalam
servidores Python.

```bash
uvx adversary-gate-mcp
```

### Adicionado

- **Pacote `adversary-gate-mcp`** (`packaging/mcp/`) — não traz código: fixa
  `adversary-gate[mcp]` na mesma versão e declara o executável
  `adversary-gate-mcp`. Registros de MCP iniciam servidores Python com
  `uvx <pacote>`, e `uvx adversary-gate` abre a CLI sem o SDK MCP (que é
  extra). O núcleo continua dependendo só do pytest.
- **`server.json`** — a entrada do servidor para o registro oficial de MCP
  (`io.github.Sanflow10/adversary-gate`); a linha `mcp-name` no README do
  pacote novo é o que prova a posse no PyPI.
- `pypi-publish.yml` constrói e envia os dois pacotes da mesma tag.
  `tests/test_release_consistency.py` trava a versão do pacote novo, o pino da
  dependência e as versões do `server.json` na versão do núcleo.

## [2.8.0] — 2026-10-04

Integrações com agentes: o gate como servidor MCP (Hermes, qualquer cliente MCP) e
triagem de risco com o Jev (TypeSafe AI). Nenhuma das duas pode afrouxar uma
decisão.

```bash
pip install "adversary-gate[mcp]==2.8.0"
```

### Adicionado

- **`adversary-gate-mcp`** (extra `[mcp]`) — servidor MCP stdio com
  `verify_repo` e `gate_policy`. Julga a árvore de trabalho de um repositório
  git contra um baseline: `git archive` do baseline, diff com arquivos não
  rastreados, coverage.py com contextos por teste fora do repo, descoberta de
  claims. **O agente só nomeia evidência**; política
  (`ADVERSARY_GATE_POLICY`), baseline (`ADVERSARY_GATE_BASE_REF`) e
  interpretador (`ADVERSARY_GATE_PYTHON`) são do operador. Opções em
  `pytest_args` e flags de evidência na política são recusadas.
- **Skill do Hermes** e bloco de `config.yaml`, empacotados:
  `adversary-gate-mcp --print-hermes-skill` / `--print-hermes-config`.
- **`--triage jev`** (`--triage-endpoint`, `--triage-threshold`): pergunta ao
  Jev o risco do diff. `high` confiante sobe os pisos desta execução
  (confiança 0.95, cobertura 0.90); qualquer outra resposta, erro ou timeout
  não muda nada. Registrado em `execution.triage`. O diff sai da máquina
  (64 KiB, só https) — por isso é opt-in. Cliente testado contra servidor local
  no formato publicado pela TypeSafe, não contra a API real.

---

## [2.7.0] — 2026-10-04

Fecha o AG-023 e o AG-030.

```bash
pip install adversary-gate==2.7.0
```

### Alterado — **muda decisões**

- **AG-023 — o piso de força lê um intervalo de confiança.** O piso
  (`--suite-strength-floor`, 0.75) é aplicado ao **limite inferior de um
  intervalo de Wilson a 80 %** em volta de `mortos / contados`, não à razão.
  1 de 1 morto era `1.0` e passava; agora é `INCONCLUSIVE`. **Patches com
  menos de 5 operadores mutáveis nas linhas alteradas não chegam a `MERGE`**
  no padrão. `--strength-confidence 0` (Action: `strength-confidence: '0'`)
  restaura o comportamento anterior. Artefato: `suite_strength_lower`,
  `suite_strength_confidence`, `mutation.interval`, `mutation.confidence`.
- Sítios de mutação espalhados (um por linha alterada antes de repetir), não
  mais em ordem de arquivo; `--mutation-max` padrão 6 → 12.

### Adicionado

- **AG-030 — `fixed` × `no_regression`.** `FAIL→PASS` é `fixed`, `PASS→PASS` é
  `no_regression` (`discarded` fica para teste novo). Saída: `claims_fixed`,
  `fix_proven`. Relatório de métricas separa os dois.

---

## [2.6.0] — 2026-10-04

Fecha o que o oráculo do baseline tinha deixado aberto.

```bash
pip install adversary-gate==2.6.0
```

### Adicionado

- **`--test-support GLOB`** (Action: `test-support`) — declara helpers cujo
  caminho não diz que são de teste (`testing_utils.py`, `helpers/*`). Contam
  como teste em todo lugar: fora da cobertura e da mutação, e restaurados do
  baseline pelo oráculo. Registrado em `execution.test_support`.
- **A suíte colateral também roda os testes do baseline** contra o código do
  patch quando o patch mudou testes que o baseline tinha
  (`full_suite_oracle`). Teste fora de qualquer claim, entortado para
  concordar com o bug → `BLOCK`.

### Alterado

- Claims de `--test-command` com `test-id` passam pelo oráculo (antes:
  `UNVERIFIED`).
- `is_test_path` reconhece `__tests__/`, `*.test.*`, `*.spec.*`, `*_test.go`,
  `*Test.java`/`*Tests.java`, `*Test.kt`, `*_spec.rb`, `*_test.rb`. Nenhum é
  módulo Python, então cobertura e mutação de Python não mudam.

---

## [2.5.0] — 2026-10-04

O oráculo do baseline — o item aberto do AG-021.

```bash
pip install adversary-gate==2.5.0
```

### Alterado

- **Um teste reescrito é julgado pela cópia do baseline.** Se o patch mudou o
  arquivo de teste da claim (ou qualquer arquivo de teste que o baseline já
  tinha — helpers incluídos), o gate copia a árvore do patch, devolve os
  arquivos de teste do baseline e roda a claim ali. O ataque do AG-021 (bug +
  teste reescrito) passa de `INCONCLUSIVE` (exit 2) a **`BLOCK` (exit 1)**; a
  refatoração honesta do arquivo de teste passa de `INCONCLUSIVE` a `VERIFIED`.
  Um helper entortado para concordar com o bug também é pego.
- **Teste novo num arquivo existente** — o formato mais comum de um agente, e
  até aqui sempre `INCONCLUSIVE` — é julgado como teste adicionado, depois que
  todos os testes que o baseline tinha naquele arquivo passam no código do
  patch. Se o patch entortou um deles: `REFUTED`.
- O artefato ganha `"oracle"` por veredito: `patch`, `baseline` ou
  `baseline-file`.
- `--discover-claims` não exclui mais arquivos de teste reescritos; o detalhe
  passa de `excluded_rewritten_test_files` a
  `rewritten_test_files_judged_by_baseline`.

---

## [2.4.0] — 2026-10-04

Fecha o AG-032 (fail-open) e o AG-027; AG-023 parcial; AG-029 mitigado.

```bash
pip install https://github.com/Sanflow10/adversary-gate/releases/download/v2.4.0/adversary_gate-2.4.0-py3-none-any.whl
```

**Quebra para quem importa como biblioteca:** `core.*`, `verifiers.*`,
`sandbox.*` e `cli` passam a ser `adversary_gate.core.*` etc. A CLI e a Action
não mudam.

### Segurança

- **AG-032 — o patch não configura mais o runner que o julga.** Um patch com
  bug + `.pytest.ini` (`addopts = -p plugin`) + um plugin que só mente para os
  bytes exatos do bug chegava a `MERGE`, exit 0, `suite_strength: 1.0`. Agora
  os arquivos de harness são comparados **árvore contra árvore** com o
  baseline, não pela lista de caminhos declarados: qualquer diferença deixa a
  claim `UNVERIFIED`. O denylist passou a cobrir `.pytest.ini`, `pytest.toml`,
  `.pytest.toml`, `sitecustomize.py`, `usercustomize.py` e `*.pth`.

### Alterado

- **AG-027 — um só pacote.** O código foi para `src/adversary_gate/`; o wheel
  instala `adversary_gate` e mais nada no topo (antes: `cli`, `core`,
  `sandbox`, `verifiers`, que colidiam com pacotes do projeto testado). Quem
  importava `core.gate` passa a importar `adversary_gate.core.gate`. O console
  script `adversary-gate` não muda; sem instalar,
  `PYTHONPATH=src python3 -m adversary_gate`. Novo `--version`.
- **AG-023 (operadores)** — a mutação passa a quebrar `*` `/` `//` `%` `**`,
  `+=` `-=` `*=` `/=` e `True`/`False`. Um patch `a + b` → `a * b` deixava de
  ser medido ("no mutable operator"); agora tem mutante. `*` e `/` em posição
  de sintaxe (`*args`, `import *`, marcadores de assinatura) não são tocados.
  Tamanho de amostra e intervalo de confiança continuam abertos.

### Documentação

- README: a tese está em inglês; o `self_deception_index` saiu do pitch,
  porque é 0 por construção nos logs do próprio gate (AG-029); nova seção
  *What a test cannot see, by construction* (código no mesmo processo do
  pytest, código que detecta que está sob teste).

---

## [2.3.0] — 2026-10-04

Fecha AG-024, AG-025 e AG-031: **como** os testes rodam, **em qual** Python, e
**quais** testes. Até aqui um run verificava um único teste, escolhido à mão,
no interpretador do gate, sob limites gravados no código — e a Action trocava o
Python do job inteiro para conseguir um.

```bash
pip install https://github.com/Sanflow10/adversary-gate/releases/download/v2.3.0/adversary_gate-2.3.0-py3-none-any.whl
```

### Adicionado

- **AG-031 — várias claims por run, e descoberta automática.** `--test-id`
  repete, `--claim PATH::ID` repete, e `--claim-json` aceita qualquer número de
  claims (antes: exatamente uma). A decisão é sobre todas: um `REFUTED`
  bloqueia, um `UNVERIFIED` deixa `INCONCLUSIVE`. `--discover-claims` verifica
  os testes que **executaram uma linha de código-fonte alterada**, lidos dos
  contextos por teste do coverage.py (`dynamic_context = test_function` +
  `coverage json --show-contexts`) — não adivinhados. Só linhas de código
  contam (um teste sempre executa as próprias linhas); um arquivo de teste que
  o patch **reescreveu** nunca é escolhido, porque o veredito dele seria o
  patch se corrigindo (AG-021), e aparece nomeado em `discovery`. Relatório sem
  contextos é erro de uso (exit 3), não "nenhum teste". `--max-claims`
  (padrão 10) limita o custo e o artefato diz quantas foram cortadas.
- **AG-024 — limites e ambiente configuráveis.** `--timeout`, `--cpu-seconds`
  e `--memory` (`512M`, `4G`…, ou `none` — a JVM e o Node não sobem sob limite
  de espaço de endereçamento); `--pass-env NOME` e `--env NOME=VALOR`. Valem
  para todas as execuções — claims, mutantes e suíte completa — e o artefato
  registra tudo em `execution`, com os **nomes** das variáveis e nunca os
  valores.
- **AG-025 — `--python`.** O interpretador que roda o pytest: o do projeto,
  onde as dependências estão. Validado antes de qualquer execução (um caminho
  errado é exit 3) e registrado no artefato. Com `--sandbox bwrap`, o venv e a
  instalação dele são montados somente leitura.
- **Action:** entradas `python`, `claims`, `discover-claims` (`auto` por
  padrão: liga quando nenhum teste é nomeado), `max-claims`, `timeout`,
  `cpu-seconds`, `memory`, `pass-env`, `env`; saídas `claims-total` e
  `python`. `test-path` deixou de ser obrigatório.

### Corrigido

- **AG-024 — morte por limite deixou de ser evidência contra o patch.**
  Executado: sob 512 MiB, alocar 4 GiB num teste gera `MemoryError`, o pytest
  sai com 1, e o mapa de saída lia isso como teste falhando — `BLOCK` por algo
  que o patch não fez. Exit 1 com `MemoryError`, `Fatal process out of memory`,
  `Could not reserve enough space` e afins agora é morte do harness (exit 3 →
  `UNVERIFIED` → `INCONCLUSIVE`). O erro vai no sentido seguro: uma falha real
  que imprima um desses textos vira `INCONCLUSIVE`, nunca `MERGE`.
- **AG-025 — a Action não troca mais o Python do job.** Ela fazia
  `setup-python 3.12` no `PATH`: os testes rodavam num interpretador sem as
  dependências do projeto, e todo passo depois dela herdava esse Python. Agora
  o gate vive num venv privado (`update-environment: false`), os testes rodam
  no primeiro `python`/`python3` do `PATH` que importa pytest — o do
  `setup-python` do próprio usuário — ou no indicado em `python:`, e o
  coverage.py roda nesse mesmo interpretador (instalado ao lado dele, em
  diretório próprio, quando falta — nunca dentro do ambiente do projeto).
- **Os mutantes ignoravam `--sandbox bwrap`.** A medição de força rodava cada
  mutante sem o sandbox pedido, sempre no Python do gate e sem o ambiente do
  chamador. Agora recebe as mesmas opções das claims.
- **Ícone da Action.** `shield-check` não está no conjunto do Feather que o
  branding de Actions aceita; virou `shield`.

### Alterado

- Cada execução recebe um `HOME` privado, criado para ela e apagado depois
  (a menos que `--env HOME=…` diga outro). Ferramentas que insistem em gravar
  no home (npm, cargo, caches do pip) não escrevem no repositório nem no home
  real. Os pacotes do *user site* continuam visíveis via `PYTHONUSERBASE`.
- A saída JSON ganhou `claims_total`, `claims` (um registro por claim),
  `execution` e, quando há descoberta, `discovery`. Os campos de topo
  (`outcome`, `classification`, `reason`, `evidence`) descrevem o veredito que
  **explica** a decisão — o primeiro `REFUTED`, senão o primeiro
  `UNVERIFIED` — e com uma claim só são os mesmos de antes. O mesmo vale para a
  saída `outcome` da Action.
- A mesma claim nomeada duas vezes roda uma vez só.
- **Publicar no PyPI uma release que já existe.** O `pypi-publish.yml` ganhou
  *Run workflow* com a tag como entrada. A `2.2.0` saiu como GitHub Release, mas
  a tag foi criada pelo token do próprio workflow Release, e eventos desse
  token não disparam outros workflows. Sem este caminho, a única saída era
  refazer a Release, o que o Release recusa. O workflow constrói a partir da
  árvore da tag, recusa uma tag cujo `pyproject.toml` diga outra versão, e
  autentica com `PYPI_API_TOKEN` quando o segredo existe ou por Trusted
  Publishing quando não existe.
- O aviso do Release quando falta o token deixou de mandar "rodar este workflow
  de novo", o que falharia. Agora aponta para o *Publish to PyPI*.

### Comportamento que muda

- **Um teste morto pelo limite de memória era `BLOCK` e agora é
  `INCONCLUSIVE`.** Se o limite padrão não cabe na sua suíte, aumente-o com
  `--memory` (Action: `memory`) em vez de ler o bloqueio como regressão.
- **Passos depois da Action veem o Python que *você* configurou**, não mais o
  3.12 dela. Um workflow que, sem perceber, dependia desse 3.12 (ou do
  `coverage` que ela instalava) precisa do próprio `setup-python`.
- **Sem nenhum teste nomeado, a Action agora descobre os testes** em vez de
  falhar com exit 3. Se a descoberta não encontra nenhum teste que execute uma
  linha alterada, a decisão é `INCONCLUSIVE` — nunca `MERGE` por falta de
  claims.
- `--claim-json` com mais de uma claim deixou de ser erro de uso.

---

## [2.2.0] — 2026-10-03

Tudo o que saiu de `v2.1.0`: os achados da
[auditoria de produto de 2026-10-03](docs/AUDITORIA_PRODUTO_v2.1.1.md) e as
correções que estavam na seção `[2.1.1]`. Aquela seção foi fundida aqui porque
descrevia uma GitHub Release que nunca foi publicada — não há tag `v2.1.1` — e
este arquivo não pode descrever versões que nunca existiram.

**Minor, e não patch:** o artefato ganhou campos (`test_lines_excluded`,
`test_files_excluded`) e três situações mudam de decisão — ver *Comportamento
que muda*, abaixo, antes de atualizar.

```bash
pip install https://github.com/Sanflow10/adversary-gate/releases/download/v2.2.0/adversary_gate-2.2.0-py3-none-any.whl
```

### Corrigido

- **AG-021 (correção mínima) — um patch que reescreve o teste da claim já não
  chega a `MERGE`.** O teste era lido da árvore do *patch*: trocar `a - b` por
  `a + b` e `== 2` por `== 8` dava baseline verde, patch verde, mutante morto —
  `exit 0`, `suite_strength: 1.0`. Agora, se o arquivo de teste da claim já
  existia no baseline e seus bytes diferem no patch, um `VERIFIED` vira
  `UNVERIFIED` (`INCONCLUSIVE`) com o motivo escrito. `REFUTED` não é rebaixado:
  um teste reescrito que ainda falha continua sendo evidência contra o patch.
  Um teste que o patch *adiciona* não é reescrita e segue como antes.
  **Continua aberto** o oráculo do baseline (rodar a versão *original* do teste
  contra o código do patch) — ver §4.1 da auditoria.
- **AG-021 — os caminhos do `--diff` passam a alimentar a policy de caminhos
  protegidos.** `PathPolicy` já recusava `conftest.py`, `pytest.ini`,
  `pyproject.toml` etc., mas só enxergava `--changed-path`, que a Action nunca
  passa. O `--diff` é a declaração autoritativa do que mudou; é *unido* a
  `--changed-path`, não o substitui.
- **AG-022 — linhas de teste não entram mais na cobertura do diff.** Um teste
  executa por construção; contá-lo deixava 10 linhas de código novo sem executar
  passarem no piso de 0,80 com 40 linhas de teste (`0.8`). Agora o ratio é sobre
  arquivos-fonte, e o artefato grava `test_lines_excluded` e
  `test_files_excluded` ao lado de `changed_lines`. Um diff só com testes não tem
  linha de fonte a cobrir: ratio `1.0` por vacuidade, com `note` dizendo isso.
- **AG-028 — `SECURITY.md` já não manda o repórter a um e-mail inexistente.** A
  rota de fallback era "o endereço em `pyproject.toml`", que não tem endereço.
  Agora a rota primária é um link direto para o advisory e o fallback é uma issue
  pública *sem nenhum detalhe técnico*, que só pede um canal privado. Não há
  e-mail na política de propósito, e um teste impede que ela volte a apontar para
  um que não existe.
- **AG-018 — patch misto modificado+deletado já não chega a `MERGE`.** Um
  arquivo deletado não tem linhas para mutar, não gerava mutante e não baixava
  a força de teste — então passava em silêncio por baixo da nota do arquivo que
  sobrou. Reproduzido por terceiro e confirmado aqui (`exit 0` / `merge` com
  `deleted_files: ["gone.py"]` gravado no próprio artefato), agora
  `deleted_files` não-vazio levanta `suite_strength_unverified` e a decisão é
  `INCONCLUSIVE`. O `suite_strength` segue sendo reportado: o número continua
  verdadeiro sobre o que mediu, só deixa de autorizar o patch inteiro. É a
  terceira instância da mesma classe de AG-001 (deleção fora de `changed_files`)
  e AG-012/AG-013 (fonte fora do motor de mutação).
- **AG-019 — o artefato de diff não depende mais da cor do git de quem chama.**
  `prepare_evidence.sh` gravava `git diff` sem `--no-color`, e o teste o lê com
  `grep`: com `color.ui = always` no ambiente o diff continuava correto, mas o
  teste deixava de enxergar a linha adicionada e falhava (`exit 1`). A CI verde
  não desmentia, porque o runner não impõe a cor — o teste passava por acidente
  de ambiente. Corrigido, com regressão no próprio script que força a cor via
  `GIT_CONFIG_COUNT`.

### Adicionado

- **Site do produto** em `site/index.html`, uma página estática em inglês
  publicada no GitHub Pages pelo workflow `Site` (`.github/workflows/pages.yml`)
  a cada push em `main` que mude `site/`. O Pages precisa ser ligado uma vez em
  *Settings → Pages → Source: GitHub Actions*. O teste de consistência de versão
  passa a cobrir também a versão que o site manda instalar.

### Alterado

- **Release:** o workflow passa a mover a tag flutuante `vN` (só para frente: não
  arrasta `v2` para trás ao refazer uma versão antiga) e, havendo o segredo
  `PYPI_API_TOKEN`, também envia ao PyPI por token. Sem o segredo ele **avisa**
  que o PyPI não foi atualizado em vez de deixá-lo atrás em silêncio (AG-026).
  O `pypi-publish.yml` agora só dispara em `vX.Y.Z`, para a tag `v2` não iniciar
  uma publicação.

### Comportamento que muda — leia antes de atualizar

Três situações que antes davam `MERGE` (ou um ratio diferente) agora dão
`INCONCLUSIVE`, e é intencional:

1. o patch altera o arquivo de teste da claim que já existia no baseline;
2. o `--diff` nomeia um arquivo da policy (`conftest.py`, `pytest.ini`,
   `tox.ini`, `setup.cfg`, `pyproject.toml`, `.github/workflows/*`,
   `**/fixtures/**`, `**/Dockerfile*`, `**/docker-compose*.yml`, `**/*.env` —
   a lista é `DEFAULT_DENYLIST`, sem mudança nesta versão);
3. `diff_coverage.changed_lines` conta só linhas de fonte — o número é menor, e
   o ratio, que antes era inflado por testes, pode cair abaixo do piso.

`INCONCLUSIVE` não é erro: é o gate dizendo que a revisão humana decide.

---

## [2.1.0] — 2026-09-29

Tudo o que saiu de `v2.0.1`. As três seções que estavam empilhadas em `main`
(`[Unreleased]`, `[2.1.0]` e `[2.0.2]`) foram fundidas aqui, porque nenhuma
delas houve de virar artefato — e este arquivo não pode descrever versões que
nunca existiram.

```bash
pip install adversary-gate==2.1.0
```

### Adicionado

- **`base-sha`** — um ref entra, três artefatos saem: o baseline é materializado
  daquele commit, o checkout vira o patch, e o diff são `base-sha...HEAD`.
  Sem ele, cada usuário montava os três artefatos à mão e errava algum.
- **Demo de aceitação** (`demo/demo.py`) exercitando as três decisões.
- **Input `full-suite-path` no `action.yml`** — escopo da checagem colateral de
  regressão. Por padrão ela roda a árvore inteira, que num repositório que
  hospeda outro projeto como fixture é a suíte *do próprio repositório*, não a
  do que foi corrigido. Sem este input era impossível apontá-la: o CLI já tinha
  `--full-suite-path`, a Action não o repassava.
- **`--test-command CMD`** — executa um comando arbitrário no lugar do pytest,
  nos dois lados (baseline e patch). Convenção: `0` passou, `1` falhou,
  `2`/`3`/`4` o próprio harness quebrou → `UNVERIFIED`, timeout → `UNVERIFIED`.
  Antes disso, um repositório não-pytest saía com `exit 5 / no tests collected`
  e **nunca** chegava a `MERGE`; agora é possível `BLOCK` real.
- **`--full-suite-command CMD`** — comando da checagem colateral de regressão.
  Padrão: herda de `--test-command`, então declarar uma suíte não-pytest não
  custa silenciosamente a checagem colateral.
- **`--sandbox {none,bwrap}`** — envolve toda execução em bubblewrap: sem rede,
  PID e `/tmp` próprios, sistema somente-leitura, e só o repositório gravável.
  **Opcional e explicitamente limitado**: não há seccomp nem drop de privilégio,
  e não substitui container/VM. Se `bwrap` não existir a porta **recusa a
  partida** (exit 3) em vez de rodar sem isolamento.
- **Inputs novos no `action.yml`**: `test-command`, `full-suite-command`,
  `sandbox`. `test-id` deixou de ser obrigatório (ele nunca precisou existir
  para uma suíte que é um comando).
- **CI com análise estática**: jobs `static-analysis` (bandit em severidade
  MEDIUM+, semgrep `p/security-audit`) — era o único item da checklist de
  maturidade que faltava de verdade.
- **CI com piso de cobertura**: job `coverage` com `--fail-under=87`, para que
  o número da suíte própria não caia em silêncio.
- **`tests/test_runner.py`** — 52 testes para o módulo que mais executa código
  alheio e era o menos coberto do projeto.
- **`SECURITY.md`** — política de divulgação responsável, escopo, limitações
  conhecidas e tempos de resposta.
- **`CHANGELOG.md`** — este arquivo.
- **`scripts/benchmark.py`** — mede a latência de decisão (uma invocação
  completa) e imprime junto o CPU, o Python, o modo de sandbox **e o custo de
  carregamento dos plugins do pytest**. Fica fora do CI de propósito: tempo em
  runner compartilhado é barulhento demais para ser um gate, e um threshold
  frouxo não testa nada enquanto um apertado fica vermelho com a carga de
  outra pessoa.
  - **Medido:** 20,7 s de mediana numa máquina com **9 plugins do pytest**
    auto-carregados. A decisão são **8 execuções** de pytest (baseline, patch,
    4 rodadas de estabilidade, ≥1 mutante, suíte colateral) × 2,29 s de
    startup cada = 18,3 s de ambiente; ≈2,4 s é o gate. O teste em si roda em
    0,01 s.
  - **Limitação operacional registrada:** o runner entrega ao filho um
    ambiente mínimo por design, então `PYTEST_DISABLE_PLUGIN_AUTOLOAD` **não
    chega a ele** — numa máquina com plugins pesados o gate herda o custo oito
    vezes sem como optar out. É a consequência honesta de "isolamento é o filho
    ver só o que eu passo", não um defeito, mas é por que o ambiente precisa
    ser impresso ao lado do número.
- **README**: seção *"What this decision is, and what it is not"* — o
  `MERGE` é permissão para *olhar*, não instrução para mesclar; a decisão
  pertence a quem assina o PR. Antes o disclaimer de revisão humana não
  existia.

### Corrigido

Cada um abaixo foi **reproduzido por exit code real** antes da correção.

- **AG-001..AG-011** — a auditoria sênior de `v2.0.1` foi confrontada com o
  código *executado*, não lido. Cada achado foi reproduzido por exit code e
  corrigido, com teste de regressão explícito.
  A cobertura da suíte própria passou a ser **evidência** medida, não afirmação.
  Ver [`docs/AUDITORIA_CONFRONTO_v2.0.2.md`](docs/AUDITORIA_CONFRONTO_v2.0.2.md)
  para a reprodução de cada um.
- **AG-012** — um patch alterando **apenas** código não-Python não podia chegar
  a `MERGE`. Caso puro e caso misto (`calc.py` + `calculator.cpp`) fechados.
- **A Action escrevia outputs vazios em toda saída não-zero.** O step roda sob
  `bash -e`, e `JSON_OUT=$(…cli.py)` é um comando que falha quando o gate
  termina com `1` (BLOCK) ou `2` (INCONCLUSIVE) — então `-e` abortava o step
  **antes** de escrever `decision` e `outcome`. O resultado: um workflow com
  `if: steps.gate.outputs.decision == 'block'` **nunca disparava**, e a única
  saída que algum dia funcionou foi `exit 0`. `cmd || var=$?` é falha tratada,
  então o `-e` não aborta. Presente na `v2.0.1`, reproduzido com
  `bash --noprofile --norc -eo pipefail`.

Os AG-013 a seguir eram *fail-open*: produziam `MERGE` que a evidência não
sustentava.

- **AG-013 — allowlist de sufixos de origem.** `FOREIGN_SOURCE_SUFFIXES` era
  uma lista de linguagens que alguém se lembrou de digitar; qualquer sufixo
  fora dela era invisível. Um patch cujo único efeito era `schema.sql` saía
  com `decision: merge` e `mutation.reason: "no source file changed between
  baseline and patch"` — a frase falsa que o AG-012 existia para eliminar.
  Virou **denylist** (`NON_SOURCE_SUFFIXES`), e `changed_foreign_source_files`
  agora **une** o scan de diretório com os caminhos que o `--diff` do chamador
  nomeia: nenhuma das duas fontes sozinha fecha o buraco. `.proto`, `.pyi`,
  `.vue`, `.sol`, `.tf`, `.r` e `.sql` passaram a contar.
- **AG-014 — o guard do AG-012 vivia dentro do ramo de mutação.**
  `--mutation-max 0` pulava a checagem inteira: patch só-C++ saía com
  `exit 0 MERGE` e um artefato **sem** `changed_files` / `foreign_changed_files`
  / `deleted_files`, com `unverified: false`. Zero testes cobriam
  `mutation_max=0`. Agora `classify_changes()` calcula o que mudou **antes**
  do teste de orçamento e alimenta os dois ramos, mantendo a *fixed shape* do
  artefato em todo caminho de retorno.
- **AG-015 — o parser de diff só reconhecia o prefixo `+++ b/`.** Um `diff -u`
  padrão parseava para **zero** arquivos → `DiffCoverage(0, 0).ratio == 1.0` →
  piso de cobertura limpo com **zero** linhas medidas. Aceita `+++ ` com e sem
  `b/`, e um diff com hunks sem cabeçalho atribuível agora levanta
  `UnparseableDiff` → `exit 3`, em vez de medir perfeição a partir do nada.
- **AG-016 — `--test-id` obrigatório para suíte que não tem node id.** Impossível
  declarar `--test-command` sem inventar um identificador que não existe
  naquela stack. A claim recebe o rótulo `(test-command)` no lugar.
- **AG-017 — deleção de arquivo inteiro era recusada como "unparseable".**
  `+++ /dev/null` é a grafia de um arquivo removido, e o lado `--- ` era
  descartado, deixando o hunk sem arquivo a que pertencer — o gate acusando o
  *seu input* de malformado quando ele estava perfeitamente válido. O caminho
  antigo virou o fallback de atribuição. Um diff misto (um deletado + um
  modificado) agora atribui os dois.

### Documentado

- `--mutation-max 0` desliga a **medição** (como `--coverage-floor 0` desliga o
  piso), **não** desliga a guarda de origem estrangeira — que é propriedade do
  patch, não do seu orçamento.
- `README.md` passou a descrever a **denylist** em vez da allowlist antiga.
- Seção *"Execution boundary"* reescrita em torno do `--sandbox bwrap`, com a
  tabela do que ele contém e a lista explícita do que ainda não contém.
- **Correção de um item da auditoria anterior**: ela listava *"Ausência de CI
  verificado"* como o bloqueador mais grave. Não era — `.github/workflows/ci.yml`
  existia desde AG-006 com `push` + `pull_request` e matriz 3.10/3.11/3.12. O
  que faltava era análise estática, e agora existe.

### Desempenho da suíte

| | antes | depois |
| --- | --- | --- |
| testes | 122 | 170 + 1 skip |
| cobertura total de `src` | 86,9 % | 89,8 % — medida no CI por `coverage run --source=src`, piso `--fail-under=87` |
| `src/sandbox/runner.py` | 63,4 % | 96,7 % |

A queda de 90,0 % para 89,8 % no CI é o probe de `bubblewrap`: onde ele não
consegue criar um namespace de rede, os 7 testes e2e **pulam** em vez de falhar
e as linhas que cobriam saem da conta. O probe executa `bwrap` cru, sem nenhum
argumento nosso, para que "o ambiente não sabe rodar bwrap" e "nosso prefixo
está quebrado" não virem a mesma coisa: a primeira nomeia o erro do kernel e
vira skip, a segunda continua sendo um teste que falha.

---

## [2.0.1] — tag `v2.0.1`

### Corrigido

- Mutation score passou a ser **verificado**, não apenas coletado; `suite_strength`
  usa regra estrita.
- Atribuição da suíte completa passou a ser estrita — `full_suite_ran` separa
  "passou" de "nunca rodou", que em `2.0.1` eram indistinguíveis no artefato.
- `exit 3` de uso, outputs da Action, detecção de harness e inputs do piso de
  força passaram a se comportar como documentam.
- Publish deixou de publicar artefatos `dist/` velhos; URLs de projeto
  corrigidas.

---

## [2.0.0] — tag `v2.0.0`

### Adicionado

- Primeiro release: gate de verificação baseado em evidência com rigor de
  filtro duplo — `diff_coverage`, `suite_strength`, estabilidade e a cadeia de
  saída `MERGE` / `BLOCK` / `INCONCLUSIVE`.

---

## Como cortar uma release

Porque a disciplina semver só vale se o procedimento for explícito:

1. Mover as entradas de `[Unreleased]` para uma seção com a versão e a data.
2. `pyproject.toml` → a mesma versão. Se mudou `Added`, bump de **minor**; se
   mudou apenas `Fixed`, bump de **patch**; se quebrou um contrato documentado,
   bump de **major**.
3. A linha `pip install adversary-gate==X` do `README.md` e o banner do `demo/demo.py` → a mesma versão. Um destes
   divergindo é o defeito que a auditoria já apontou.
4. Abrir PR, CI verde (suíte, análise estática, cobertura, build, demo).
5. Só então tag `vX.Y.Z`.
6. Verificar se o `pypi-publish.yml` está saudável (AG-008) **antes** de taggar
   à mão — uma tag com publish quebrado deixa uma run vermelha a cada release.
   Foi por isso que `2.0.2` nunca foi taggeada. `2.1.0` ignorou a regra e o
   registro do publisher não foi feito: as três runs de publish falharam e ela
   subiu por token — é assim que fica registrada, e não como uma release
   publicada pelo workflow.

   **A rota do workflow Release não tem este custo.** O
   `release.yml` é `workflow_dispatch`: a tag é criada pelo `GITHUB_TOKEN` do
   próprio workflow, e eventos que esse token produz **não** disparam outros
   workflows, então `pypi-publish.yml` não roda e nenhuma run vermelha nasce.
   Por isso os passos 5 e 6 valem para tag empurrada à mão; no fluxo do Release
   a tag é *consequência* do Run, não pré-requisito dele.
   Com o segredo `PYPI_API_TOKEN` configurado, o mesmo Run também envia ao
   PyPI; sem ele, a run termina com um aviso dizendo que o PyPI não foi
   atualizado. Para mandar ao PyPI uma release que já existe: *Actions →
   Publish to PyPI → Run workflow*, com a tag.

**Não** bumpar a versão com mudanças soltas em `main`: uma versão no
`pyproject.toml` sem tag correspondente é uma promessa de artefato que não
existe. É por isso que esta seção `[Unreleased]` não tem número.
