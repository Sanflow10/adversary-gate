# Security Policy

## Read this first: a bug here is a security bug

AdversaryGate exists to stop a patch from being merged on bad evidence. Its
failure mode is not "a crash" — it is a **`MERGE` that should have been a
`BLOCK`**. Any defect that can produce that is in scope, and is treated as
higher severity than the same defect in an ordinary application, because the
whole value of the tool is the guarantee.

Concretely, the report-worthy class includes:

- any path where a patch reaches `MERGE` while its evidence does not support it
  (this is exactly how AG-012, AG-013, AG-014 and AG-015 were found);
- a way to make `UNVERIFIED` or `INCONCLUSIVE` render as `verified`;
- a `diff` or coverage input that parses into a *different* file set than the
  patch actually contains (parser confusion is fail-open by construction);
- code execution, file write or network access **outside** the boundary
  described in [Execution boundary](docs/EXECUTION_BOUNDARY.md),
  reached by a test the gate ran;
- a way to bypass `--require-network-isolation` or `--sandbox bwrap` such that
  the run proceeds while the property does not hold.

## Supported versions

Only the newest release gets fixes. 4.2.1 has the wrong `MERGE`s the CHANGELOG
lists under 4.3.0. 3.0.23, the newest 3.x release, where the floating `v3` tag
moves, has them too: it stops at the 4.2.1 security fixes to the answers, with the 3.0.18
defaults: with `--sandbox auto` the tests run with no sandbox where bubblewrap
cannot run, and the MCP server lets the agent name the baseline unless the
operator pins one. 4.2.0 also has the one listed under 4.2.1;
4.1.1, 3.0.22 and earlier also have the wrong `MERGE`s listed under 4.2.0; 4.1.0, 3.0.21 and
earlier also have the ones under 4.1.1; 4.0.1, 3.0.20 and earlier also have the ones
under 4.1.0; 4.0.0, 3.0.19 and earlier also have the one
under 4.0.1, and 3.0.18 and earlier the ones under 4.0.0.

## Scope

**In scope:** `src/`, `action.yml`, `.github/workflows/`, `tests/`, packaging
(`pyproject.toml`), and anything published from this repository.

**Out of scope (by design, and documented as such):**

- code the patch itself contains doing what it likes *inside* the runner's
  privileges. That is the [Execution boundary](docs/EXECUTION_BOUNDARY.md),
  not a vulnerability — see "Known limitations" below.
- `--require-network-isolation` being set without an actual isolated
  environment. It is a declaration by you about your environment; the tool
  cannot verify it about itself.
- an `INCONCLUSIVE` result you consider too strict. Ambiguity is the product.
- vulnerabilities in dependencies — report them upstream, and tell us here only
  if we ship a version that is affected.

## Known limitations

A `MERGE` says the claims notice when the changed code breaks. It does not say
they ask every question that matters, and no tool can infer an intention nobody
wrote down.

These are open, deliberate, and are **not** reports unless you can show one of
them produces a `MERGE` it should not:

- **The test code runs with your privileges.** The sandbox (bubblewrap, required
  by default since 4.0.0; `--sandbox none` turns it off) adds no
  network, a private PID namespace, a private `/tmp`, a read-only system tree
  and a repository that is the only writable path (the coverage pass of the
  MCP tool and of the Action's `base-sha` mode also writes one fresh directory
  outside it, for the coverage data). It drops every capability
  (`--cap-drop ALL`, in a user namespace when the kernel allows one) but keeps
  your user id, and has no seccomp profile. It is containment for opportunistic code, not
  for code written to escape. For hostile input, run the whole gate in a
  container or VM.
- **Installing the patch runs it, before the gate does.** `pip install -e .` on
  the patch's checkout runs its build outside the sandbox, and leaves the
  checkout on that interpreter's path, so any later start of it can run code
  from there. The Action starts it once or twice to find pytest and coverage.
  Keep secrets out of the job that judges a pull request you do not trust.
- **`self_deception_index` measures decisions, not correctness** — and on logs
  this gate wrote it is `0` by construction (AG-029). A gate that is
  confidently wrong in both directions looks identical to one that is not.
- **Code under test shares the runner's process.** The patch can no longer
  configure pytest (AG-032), but a source module the tests import can still
  tamper with pytest in-process, or behave differently when it detects a test
  run. That is out of reach of any test-based gate; see
  [What a test cannot see](docs/EXECUTION_BOUNDARY.md#what-a-test-cannot-see-by-construction).
- **Without the sandbox, the gate's runs share your machine.** The claims and
  the measurement run in copies of the trees (3.0.18), but a test can still
  write outside them -- a file in `/tmp`, the bytecode cache the runs share --
  and a later run can read it. With bubblewrap each run has its own `/tmp` and
  the cache is read-only. When `--sandbox auto` falls back to none, the answer
  says so (`sandbox_note`); for untrusted patches keep the default, `bwrap`.
- **A claim written to recognise the measurement can still pass it.** The
  neutral copy that catches a claim reading the code has markers drawn at
  random, a random size and the file's own times (3.0.18), but a claim that
  normalises the code's structure before comparing it can tell a mutant from
  the patch without running either. Mutation testing assumes the claims test
  behaviour; the copy narrows how far a claim that does not can go.
- **A claim can special-case the patch's own output.** A test that returns
  early when it sees the value the patched code gives
  (`if total(20, 3) == 115: return`) passes on the patch and on the baseline
  and fails on every mutant, since each gives another value: the score reads
  as a strong test. Printing a pytest summary line and ending the process is
  the same thing in more steps. No runner can tell a test from one that only
  looks like it; review new tests that branch on the value they assert.
- **The claims run on Python started the default way.** `python -O` leaves out
  every `assert` and what `__debug__` guards. One the patch adds or changes
  goes to a person, and one it deletes is put back to see whether a claim
  notices; one it leaves as it was is not looked for, so a program run with `-O` can let through what a claim
  saw refused.
- **An unstable test can still pass for a strong one, less often.** A mutant is
  killed when the claims fail on it twice (4.2.0), which makes a chance failure
  rare, not impossible. A claim that fails now and then is worth fixing before
  its score is read.
- **A test that already failed can hide what the patch broke.** When the full
  suite fails on both sides, the gate looks for tests that fail now and did not
  before (4.1.0). One that failed before is not among them, and the patch can
  still merge. `execution.full_suite_compared` counts those tests; the reason
  does not mention them. Repair them, or have a person read what they test,
  before relying on a `MERGE`.
- **Only pytest and `--test-command` are executed.** There is no mutation
  adapter yet, so non-Python stacks cannot reach `MERGE` at all — that is a
  missing feature, not a bypass.
- **`--diff` and `--coverage-json` are the operator's.** The gate parses them
  and records their SHA-256; the coverage report is written from inside the
  run it describes. From 4.1.0 a changed Python line counts as covered only if
  the gate's own probe, in the neutral copy, also saw it run while the claims
  ran, so the report alone covers nothing. The probe shows that a line ran
  during the claims, not that they check its result: a claim that runs the
  line and decides by reading the code is the case of the claim that
  recognises the measurement, above.
- **A product module disguised under a test path is caught by its imports.**
  From `3.0.6`, a Python module that wears a test's name (`test_*`/`*_test.py`,
  or a `tests` directory) but that the code under test imports is judged as
  source, not reverted to the baseline as a test (before `3.0.6` it was not, a
  fail-open an audit raised). The detection reads imports from the AST, and a
  name or a path written out as a string in a call to a loader
  (`importlib.import_module`, `__import__`, `runpy.run_path`,
  `spec_from_file_location` and the like) is read too: a module reached only through a name built at run time, or an
  import path the resolver does not match, is not caught. A test package the
  product reaches as a whole (`import tests`, `from pkg import tests`,
  `pkg.tests` from `import pkg`) makes every module in it source. Importing a
  package that is not a test package does not (4.1.0): `import pkg` reaches
  `pkg/tests` only where something names it, and a name built at run time from
  `pkg` alone is the case above. Declare a real test helper with
  `--test-support`; do not place product code under a test path.
- **A document can hold code.** A changed document counts as code when a
  changed module names something that runs text (`exec`, `subprocess.run`, a
  loader). A module that builds that name at run time, or runs the text through
  a library the gate does not know, is not caught. Look twice at a patch whose
  code opens a document the same patch changed.
- **A docstring is read as text.** Its lines are left out of diff coverage
  (4.2.0) and listed in `diff_coverage.docstring_lines_excluded`. A library that
  finds docstrings by itself, or an unchanged module that reads them, can still
  use one: read the docstrings a patch changes where help text or a prompt is
  built from them.
- **A check nobody wrote is not missed.** The gate judges the code a patch has.
  A new function that should ask whether this user may see this record, and does
  not, passes with a test of the allowed case. `MERGE` does not mean the access
  rules are right: ask for a test in which the wrong user is refused.
- **Removing a whole definition is not judged.** The gate asks whether the
  tests notice a removed statement. A function, class or method removed as a
  whole (other than a `__double_underscore__` one) is read as cleanup, even
  when a framework would have called it by itself. Have a person read every
  definition a patch deletes.
- **A line changed in place is judged as a change.** Trading one condition for
  another, or cutting part of one out, is a line the patch wrote: the claims
  have to check what it does now. The old line is usually put back. If
  it decides something (a condition, a comparison, a call traded for another
  function, or an argument added or traded on the same line as its call) and no
  claim notices, the patch is held (4.3.0; an operator, a number or a compared
  string since 4.2.0). Other lines can still merge:
  `mutation.unnoticed_lines` lists the ones the gate tried, and not every one
  of them is tried. Among those are a call dropped from a line, another name
  returned, and an argument on a line of its own, as code formatters write
  them: one traded there may only be listed, and one added there may not be
  named at all. Text changed inside
  quotes is asked about in some places, such as a comparison (4.2.0), and not
  in others: there the patch can merge with no claim noticing the new words,
  and the answer may not name the line. Read every string a patch changes, and
  the rest of the diff.
- **Text another file reads is not followed.** A docstring the patch changed is
  left out of coverage unless the changed files read docstrings (4.2.0). When a
  file the patch did not touch takes a rule from it, a role or a command line,
  nothing says so.
- **Code that answers only the case tested can pass.** An `if total == 200:
  return 180` the patch adds needs a claim that does not go into it (4.3.0). The
  same answer written in another shape can earn the `MERGE` the real discount
  does. Test more than one value, and the ones beside it.
- **Who goes past a check is asked only where the patch wrote an `if`.** One
  with no `else` needs a claim that is not let in (4.3.0). The same exception
  written another way can merge. Read whatever a patch puts around a check, and
  the data the check reads.
- **An error the patch discards passes when a test accepts it.** `try:
  store.commit()` with `except Exception: pass` around it usually goes to a
  person when no claim makes the commit fail (4.3.0). When one does and only checks that
  nothing was raised, it merges. Read every new `except`, and test what the
  caller sees when the call fails.
- **A value returned as a whole is judged as a whole.** A new
  `return {"id": ..., "role": ...}` is broken by returning `None`, which a test
  of `id` alone notices. A string or number the file did not have, a new key
  included, is changed as well (4.3.0). Under a key that was already there, a
  value computed or taken from a name is not, and that nothing checks it is not
  reported. Compare whole results in tests of what a user may see.
- **Code put back can fail for a reason the gate does not see.** When the
  patch removed the code, a missing name or import is told apart from a claim
  that noticed (4.1.1); a dictionary key or a value that changed shape in the
  same patch is not. When an old line goes back over a new one (4.3.0), a name
  it no longer has there can count as noticed, and the patch can merge. Where a
  patch renames or deletes something and changes a line that used it, read the
  line.
- **Code moved inside a file can read as unchanged.** What the patch wrote is
  read from a line diff. A block taken out of one function and put in another
  can be matched with itself there, and no question is asked of it where it is
  now. Read a diff that moves code for what each function does after it.
- **What a copy leaves behind is not judged.** Code copied to a new file is
  judged as new code: the gate does not compare it with the file it came from.
  Read a moved or copied module against its original.
- **The evidence log is not tamper-evident.** `evidence.jsonl` is plain JSON
  lines, rotated at 20 MiB with the oldest file dropped; whoever can write it
  can edit it, and nothing in it shows that. Each decision record carries
  `policy_sha256` (3.0.18), so a record's rules can be compared; to keep a
  record as evidence, hash or sign it outside the run.
- **Releases are not signed with a project key.** PyPI uploads go through
  Trusted Publishing (AG-008 closed), and every file published today (3.0.4
  onward; earlier versions are no longer distributed) carries a PyPI
  provenance attestation tying it to `pypi-publish.yml` in this repository.
  The GitHub Release artefacts carry no signature; verify them against the
  signed tag.
  Release tags are SSH-signed, and both release workflows refuse a tag that is
  not signed by the key in the repository variable `RELEASE_ALLOWED_SIGNERS`
  (before this, a tag's name was all `pypi-publish.yml` checked). The release
  key is:

  ```
  ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIM9vCvqwQR4opVWnagKysacyO0pWZFt5Qk4b+HcV30jq
  ```

  To check a tag yourself: put `release <that line>` in a file and run
  `git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile=<file> verify-tag vX.Y.Z`.

## Reporting a vulnerability

Open a **GitHub Security Advisory** on this repository:
<https://github.com/Sanflow10/adversary-gate/security/advisories/new>
(or *Security* → *Report a vulnerability*). That route is private — the report
reaches the maintainers and nobody else, which is what you want for something
that could be exploited before a fix exists.

**If that page is unavailable to you**, open a public issue titled
`[SECURITY] please contact me` with **no technical detail** — no commands, no
inputs, no description of the flaw, not even which component. Say only that you
have a report and how a maintainer can reach you privately. A maintainer will
move the conversation to a private channel before anything technical is said,
and the issue is closed once that has happened.

**Or email** <sanflow086@gmail.com> with `[SECURITY] adversary-gate` in the
subject. The address is monitored, and it is the same one in the package
metadata (`pyproject.toml`). Email is not encrypted end to end: for a
fail-open, prefer the advisory above, or send only a first message asking for a
private channel.

Please include:

1. what you did, exactly — commands, inputs, and the artefact you got;
2. what you expected, and why the difference is a fail-open;
3. the exit code and the `decision`/`outcome` fields, if a run is involved;
4. the commit SHA you ran;
5. whether you have disclosed it anywhere else.

A minimal reproducer is worth more than a description. If it is a fail-open,
the single most useful artifact is a pair: *this input → `MERGE`*, and *what
the evidence inside that artefact says*.

## Response commitments

Be realistic about who maintains this: the target is honest, not impressive.

| Stage | Target |
| --- | --- |
| Acknowledge | 5 working days |
| Severity triage | 10 working days |
| Fix or workaround for a confirmed fail-open | 30 days, faster if trivially exploitable |
| Public disclosure | after a fix ships, or 90 days after report, whichever is first |

If a target will be missed, you will be told so, with a reason and a new date.
Silence is the one response that is off the table.

There is **no bug bounty**. This is an open-source project with no revenue
program; offering money we cannot pay would be a lie. Credit is offered
instead: your handle in `ERRORS_AND_INCONSISTENCIES.md` and the release notes,
unless you ask not to be named.

## Coordinated disclosure

- Report privately first. Public issues about an unpatched fail-open are
  handled by triage, not by debate.
- If you intend to publish after 90 days regardless of response, say so in the
  report. That is acceptable; it is also a fair thing to tell us up front.
- We will credit reports that were actionable, that we could reproduce, and
  that were disclosed to us first.

## Testing the policy itself

A policy nobody has exercised is a document, not a process. This one has been
walked through as a tabletop exercise — a synthetic fail-open (AG-013's
allowlist gap) was replayed against the steps above to confirm the routing,
the information requested and the response targets are each specific enough to
act on. It has **not** yet been exercised by an external reporter, because
there have not been any. Treat the first real report as the actual test, and
expect the policy to be revised afterwards.
