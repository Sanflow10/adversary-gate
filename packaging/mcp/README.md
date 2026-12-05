# adversary-gate-mcp

<!-- mcp-name: io.github.Sanflow10/adversary-gate -->

The MCP server of [AdversaryGate](https://github.com/Sanflow10/adversary-gate),
packaged so it runs with one command:

```bash
uvx adversary-gate-mcp
```

In an MCP client's configuration, with the baseline it needs:

```json
{
  "mcpServers": {
    "adversary-gate": {
      "command": "uvx",
      "args": ["adversary-gate-mcp"],
      "env": {
        "ADVERSARY_GATE_BASE_REF": "origin/main"
      }
    }
  }
}
```

In 3.x the tests run inside bubblewrap where it can run and with no sandbox
where it cannot (macOS, some containers), and the answer says so. Add
`"ADVERSARY_GATE_REQUIRE_PINNED_BASE": "1"` to `env` so that nothing runs
without the pinned baseline, as 4.0.0 does by default. If the tests import your project's
dependencies, set `ADVERSARY_GATE_PYTHON` to the interpreter that has them, with
pytest and coverage installed.

It is the same server as `pip install "adversary-gate[mcp]"` followed by
`adversary-gate-mcp`; this package ships no code of its own and pins
`adversary-gate[mcp]` at its own version.

AdversaryGate runs your tests on the baseline and on the patch and answers
MERGE, BLOCK or INCONCLUSIVE. The server gives a coding agent two tools,
`verify_repo` and `gate_policy`, so it can check its change before saying it
is done. The agent only names evidence; the operator sets the rest through the
environment:

| Variable | What it sets |
|---|---|
| `ADVERSARY_GATE_BASE_REF` | the baseline: a commit id or a remote-tracking ref (`origin/main`); a local branch, tag or `HEAD` is refused unless `ADVERSARY_GATE_ALLOW_LOCAL_PIN=1`. Unset in 3.x, the agent's `base_ref` names the baseline, and whoever picks the baseline picks the oracle. Pinning names the baseline; it is not a defence against an agent that can write the repository's `.git` (its refs, objects or configuration) — run such an agent where it cannot, as with any code that runs with your privileges. |
| `ADVERSARY_GATE_REQUIRE_PINNED_BASE` | `1` makes the pin mandatory (the default from 4.0.0); without it the agent passes `base_ref`, limited to a remote's default branch or where `HEAD` left it |
| `ADVERSARY_GATE_PYTHON` | the interpreter that runs the tests; one the agent cannot write to |
| `ADVERSARY_GATE_POLICY` | extra gate flags; evidence flags are refused. `--sandbox bwrap` requires bubblewrap; the 3.x default, `auto`, uses it where it can run |

Measurement covers Python/pytest today; other languages get INCONCLUSIVE, not
a false MERGE. Documentation, limits and the bug ledger:
<https://github.com/Sanflow10/adversary-gate>.
