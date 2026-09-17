# A3 — `mqf` CLI skeleton

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | A — Foundation |
| **Size** | S (half a day) |
| **Depends on** | A1, A2 |
| **Blocks** | every task that ships a command |

## Objective

A typer-based CLI with the full v1 command surface stubbed, so each later task plugs its
implementation into an existing, tested command rather than inventing its own entry point.

## Why it matters

The CLI is the only user interface in v1. Defining the surface up front keeps command naming and
option conventions consistent, and gives every task a clear "where does this get called from".

## Scope

**In:** command groups, shared options, output conventions, exit codes, error handling, `--help`.
**Out:** the behaviour behind each command.

## Command surface (v1)

```
mqf data refresh   [--source all|prices|securities|corp-actions|flows|calendar] [--since DATE] [--dry-run]
mqf data verify    [--report PATH] [--fail-on-severity error|warning]
mqf data snapshot-hash

mqf universe show  --date DATE [--config-name NAME] [--show-rejected]

mqf features compute --feature NAME --date DATE [--symbols S1,S2]
mqf features list
mqf features leakage-test [--feature NAME]

mqf backtest run     --spec PATH [--start DATE] [--end DATE] [--tag TEXT]
mqf backtest compare --runs RUN_A RUN_B

mqf validate gauntlet --spec PATH [--use-holdout]

mqf strategy list
mqf strategy status --id ID
mqf strategy promote --id ID          # refuses unless the gate verdict is PASS

mqf report tearsheet --run RUN_ID [--format md|html|both]
```

## Detailed requirements

1. Global options on every command: `--config PATH`, `--log-level`, `--json` (machine-readable
   output), `--quiet`.
2. **Exit codes:** `0` success · `1` unexpected error · `2` usage error · `3` validation or
   quality failure (so CI and schedulers can distinguish "broken" from "data is bad").
3. Every command prints the `config_hash` and, where a store read occurred, the
   `data_snapshot_hash` — to stderr in human mode, in the payload in `--json` mode.
4. `--dry-run` on any command that writes must print what would be written and exit 0 without
   writing.
5. Unimplemented commands exit 2 with `not implemented in this version`, naming the task ID that
   will implement them. A stub must never silently succeed.
6. Errors are rendered as a single clear line plus a traceback only at `--log-level debug`.
7. `mqf strategy promote` is the only state-changing command outside `data` in v1, and it must
   refuse when the registry verdict is not `PASS` ([G4](G4-strategy-registry-gate.md)).
8. Date options accept `YYYY-MM-DD` only, parsed to `date`, rejecting ambiguous formats.

## Acceptance criteria

- [ ] `mqf --help` lists all groups; each group lists its commands
- [ ] Every stub exits 2 with the owning task ID in the message
- [ ] `--json` output is valid JSON on both success and handled-error paths
- [ ] A usage error (bad date format) exits 2 with a readable message, not a traceback
- [ ] `--dry-run` on `data refresh` writes nothing (assert file mtimes unchanged)

## Tests

`tests/unit/cli/` with typer's `CliRunner`: help output, exit codes per path, JSON validity,
dry-run writes nothing, global option parsing.

## Traps

- Resist adding a command per task later; extend the groups here instead. Command sprawl makes
  the system feel like a pile of scripts, which is what it is trying not to be.
