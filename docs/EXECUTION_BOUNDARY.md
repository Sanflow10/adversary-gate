# Execution boundary

Read this before trusting the gate with untrusted code. Back to the [README](../README.md).

## 🛡️ Execution boundary (read this before trusting it with untrusted code)

`src/adversary_gate/sandbox/runner.py` applies POSIX resource limits on every run: `RLIMIT_FSIZE`, `RLIMIT_NOFILE`, `RLIMIT_NPROC`, plus a timeout that kills the process group; and `RLIMIT_CPU` and `RLIMIT_AS` unless the limit is `none` — which is the default for the full-suite CPU limit (`--full-suite-cpu-seconds`), for both limits in the coverage pass (MCP and Action), and for memory on Android. A limit above what the process inherited is lowered to the inherited hard limit. `RLIMIT_CPU` has its hard limit a second above the soft one (4.1.0): a run stopped there gets `SIGXCPU` and exits -24, which the answer names as the CPU-time limit. A mutant run stopped by a signal counts as a kill only when the unmutated claims, run first under a third of `--cpu-seconds`, passed there; otherwise it is not counted, because the same work costs more CPU time on a loaded machine. By itself that is a **resource-limited runner, not a security sandbox** — it bounds how *much* a test can do, not *what*.

**Android / Termux.** On Android, `RLIMIT_AS` (`--memory`, `--full-suite-memory`) aborts some processes at start, because of how the runtime reserves address space; in the runs reported in issue #4, no finite address-space limit worked there. Since 3.0.5 neither limit is set on Android unless you pass one: the gate recognises it (`sys.platform == "android"`, or `sys.getandroidapilevel` present) and the artefact records `execution.android`. The other limits still apply.

### `--sandbox` — on by default, and what it honestly buys

```bash
adversary-gate ...                  # 'bwrap' (the default since 4.0.0): refuse to start without it
adversary-gate ... --sandbox auto   # use it where it can run, say so where it could not
adversary-gate ... --sandbox none   # off: tests that need the network
```

The gate probes once whether bubblewrap can run the project's interpreter.
Under `bwrap` a failed probe -- no `bwrap` on the machine, a kernel that
refuses user namespaces -- stops the run before anything executes (exit 3),
naming the reason. Under `auto` the runs go without it and the answer says so:
`execution.sandbox` is `none`, `execution.sandbox_requested` is `auto`, and
`execution.sandbox_note` says why. The default was no sandbox until 3.0.18 and
`auto` until 4.0.0; a `uv`-managed Python under `~/.local/share` ran with none
under `auto` until 4.0.0, which now makes the links uv keeps it behind inside
the sandbox.

Wraps every claim run and the collateral suite in [bubblewrap](https://github.com/containers/bubblewrap):

| Property | Effect |
| --- | --- |
| `--unshare-net` | no network at all — exfiltration has nowhere to go |
| `--unshare-pid` | the guest cannot see or signal host processes |
| `--unshare-ipc`, `--unshare-uts` | no shared memory or message queues with the host, its own hostname |
| `--unshare-user-try`, `--cap-drop ALL` | a user namespace where the kernel allows one, and no capability inside it |
| `--tmpfs /tmp` + `HOME=/tmp` | nothing persists between runs, nothing lands in the repo |
| system tree read-only | `/usr`, `/bin`, `/lib`, `/etc` cannot be written |
| only the repo is writable | a test cannot touch anything outside the patch |

If `bwrap` is missing the gate **refuses to start** (exit 3) rather than quietly running unsandboxed — asking for isolation and not getting it is the failure mode the flag exists to prevent.

**What it is still not.** There is no seccomp profile, the repository itself is writable, and the kernel is the host's: a kernel bug is reachable from inside. Outside the repository, the guest sees only the read-only system tree, the interpreter's prefix, and the user site-packages and scripts directory (not the rest of `~/.local`). It contains casual and opportunistic damage; it is not a defence against code whose purpose is to escape. For that, and for anything where a compromise would matter, use the outer sandbox below — this flag is for the case where you *have no infrastructure and the patch is probably fine*, not the case where the patch is known hostile.

**With no sandbox, the evidence is the patch's to write.** Under `--sandbox none`, and under `auto` where bubblewrap cannot run, the patch's tests run as the user that runs the gate. In the Action's coverage pass that means they can rewrite the baseline, the diff and the coverage report the gate is about to read, and the gate's own install. The decision is then only as trustworthy as the patch: use it for a patch you already trust, or inside a sandbox of your own (below). The coverage pass prints a warning when it runs this way. On GitHub's hosted Ubuntu runners `auto` finds bubblewrap and runs under it. That includes the repository's own `.git`: a test can write `.git/config` (a filter, an `fsmonitor` command) or a hook, which git then runs outside any sandbox, and the coverage pass, which compares every other file before and after, does not look there. Under bwrap the coverage pass mounts `.git` read-only.

Under bwrap the coverage pass also mounts the repository's `.git` read-only: the patch's tests have no business there, and a hook or a `core.fsmonitor` written into it would run the next time anything calls git on the workspace, outside the sandbox.

`--require-network-isolation` now has something real to point at: under `--sandbox bwrap` the network genuinely is gone, so `ADVERSARY_NETWORK_ISOLATED=1` becomes a statement you can make honestly instead of a wish. Outside bwrap it remains a **declaration, not a mechanism** — an assertion by *you* about *your* environment, which the tool cannot verify about itself.

### What no mode of this tool provides

Network namespaces beyond bwrap, seccomp, chroot, containers, an unprivileged user, or any restriction on what the test code may do *by design*. The test code runs arbitrary code from the repository, with whatever privileges you gave the process.

**Run hostile patches inside an outer sandbox you control** — rootless container, VM, or an ephemeral isolated runner. AdversaryGate verifies test outcomes; it does not contain hostile code.

The GitHub Action already runs on an ephemeral runner: the job's VM is thrown away when it ends, which is that outer sandbox, as long as the job holds no secret the patch could read. Off GitHub, the repository's image is a starting point. It runs as an unprivileged user (uid 10001), never as root, and tells git to trust any repository mounted into it (`safe.directory '*'`), so mount only a throwaway copy. Your project's dependencies are not in it, so extend it:

```dockerfile
FROM adversary-gate-mcp            # docker build -t adversary-gate-mcp .
USER root
COPY requirements.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt
USER 10001
```

Then run the gate with no network, no capabilities, a read-only root and a **throwaway copy** of the repository (a fresh clone, never your working tree: the tests write into it):

```bash
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --read-only --tmpfs /tmp:rw,exec --tmpfs /home/gate:rw \
  --pids-limit 512 --memory 4g \
  -v "$PWD/throwaway":/work --entrypoint adversary-gate my-project-gate \
  --sandbox none --baseline /work/baseline --patch /work/patch \
  --diff /work/changes.diff --coverage-json /work/coverage.json --discover-claims
```

`--sandbox none` is there because the image has no bubblewrap: the container is the sandbox here, and without the flag the gate refuses to start (4.0.0). `--network none` is the boundary `--require-network-isolation` asks you to vouch for; inside it the declaration is true. A container shares the host's kernel: for code known to be hostile, a VM is the stronger boundary.

### What a test cannot see, by construction

Two limits that no runner setting closes, written down so nobody has to discover them:

- **The code under test runs in the same process as the test runner.** A source module the tests import can reach into pytest itself — rewrite a report, patch `assert`'s helpers, swap a fixture — and nothing in the evidence would show it. AG-032 takes the *configuration* away from the patch; it cannot take the interpreter away from the code being tested.
- **Code can detect that it is under test.** `if "pytest" in sys.modules:` (or a check on the environment, the call stack, the clock) lets a module behave in the test run and misbehave in production. Mutation testing does not help when the branch that matters is the one the tests never take.

Both are deliberate deception, not accidents, and both are reasons `MERGE` means *"permission for a human to look"*, never *"ship it"*.

- **Code no claim exercises is not judged.** The gate checks what the claims and the mutants show about the changed lines. It does not look for a backdoor, a trojan or a dependency that does something else on install; one inside the lines the coverage floor tolerates as unrun, or behind an input no claim passes (above), can still be `MERGE`. Review the diff.

Two more that the branch mutants narrow but do not close, measured on the case they were built for:

- **A special case kept in data, not in syntax.** `return {0: 999}.get(x, x + 1)` has no conditional for a branch mutant to remove, and no question by default about every literal; up to 3.0.18 it merged with every flag at its default. `--mutate-constants` does change the `0` and the `999`, but those mutants only count toward the ratio with the others, so their survival is not enough on its own. Since 4.0.0 a `get`, `setdefault` or `pop` call on a changed line, whose value is used, is a branch site: it is replaced by its default (`get(k)` by `None`), and that mutant survives when no claim looks up a key that is there. Used as a condition, the call gets the same mutant, but a claim that finds a key kills it. What stops `if d.get(k):` in place of `if k in d:`, when no claim tries a key whose stored value is falsy (`0`, `""`), is the old line: put back, nobody notices it. The gate goes by the method's name and does not know the object: `client.get(url)` gets the same mutant, and a claim that uses the answer kills it. Only those three names are covered. The same data in another shape is still out of reach: a subscript inside `try`/`except KeyError` and `getattr(obj, name, default)` can merge. A tuple or list indexed by a condition (`(999, x + 1)[x != 0]`) merged up to 4.2.1; from 4.3.0, in place of an older line, it stops when no claim tries the special case. A patch that only adds an entry to a table (`{1: 2}` → `{1: 2, 0: 999}`) and leaves the lookup line alone gets one statement-level mutant, which any test that uses the table kills.
- **A hidden branch whose body has its own line, with an operator on it.** Coverage sees that body — it counts against the ratio — and the default floor (`--coverage-floor 0.80`) tolerates up to one changed line in five that no claim executed. A body with no operator (`return 999`) leaves a statement-level mutant that survives, a blind spot, so the answer is not `MERGE`; up to 4.2.1 one with an operator (`return x + 998`) was a single surviving operator mutant in the ratio, which enough honest kills elsewhere could outweigh. Since 4.3.0 a line whose every mutant survives is a blind spot too. `--coverage-floor 1.0` refuses any changed line that never ran.

One that no mutation setting closes, because it is outside what a mutant asks:

- **A changed meaning on an input no claim passes.** Written in place, it is asked since 4.3.0 when the line decides something (SECURITY.md says what does not): `if n is None:` made `if not n:` gets its old line back, and with no claim passing `0`, `""` or `False` the answer is `INCONCLUSIVE`. In code with no old line to put back (a function written anew, an answer written for the one case the claim tries), with every claim passing, every mutant killed and every changed line run, the answer is `MERGE`, also with `--census-min-mutants 1`, `--mutate-constants` and `--coverage-floor 1.0`: a change whose effect shows only on inputs no claim passes, on a line whose mutants all die, merges the same way. The answer says what was checked: `classification: no_regression` and `fix_proven: false`, meaning nothing the claims check regressed, which is not the same as the code doing what it did before. A claim that passes the input turns it into `BLOCK`.
