# The P0 ledger gate

A finding that lives only in a report nobody is obliged to read costs nothing
to bypass. `celestia-devtools p0-gate` turns unresolved P0 findings into a red
check: the ledger (`src/celestia_devtools/lint/p0_ledger.toml`, shipped with
the package) lists each finding with an `id`, `title`, `severity`, `scope`
(the repos it covers), `status`, `opened_at`, `closed_by`, and a one-line
`evidence` for the current status.

```bash
celestia-devtools p0-gate --repo entelecheia   # exit 1 while an open P0 covers it
celestia-devtools p0-gate --list               # whole ledger, grouped by status
celestia-devtools p0-gate --repo entelecheia --ack P0-A
celestia-devtools p0-gate --repo arona --pr-body-file pr-body.md
```

- **Blocking** — any entry with `status = "open"` whose `scope` matches the
  repo (fnmatch patterns such as `easy-hydro-*` are supported) exits non-zero
  and prints `id` + `title` + `evidence`. Repo names are normalized, so
  `owner/repo`, a full URL, `repo.git` or different casing all resolve to the
  same check.
- **Escape hatch** — an acknowledgment has to be written by someone:
  `--ack ID`, `$CELESTIA_P0_ACK`, or a `P0-ACK: <id> [reason]` line in the PR
  body (`--pr-body` / `--pr-body-file` / `$CELESTIA_P0_PR_BODY`).
  Acknowledged entries are echoed to stderr with their source and stop
  blocking; unacknowledged ones still fail. The gate never guesses, and never
  passes silently.
- **Closing** — a `closed` entry must name the PR that closed it
  (`closed_by`); an open entry must leave it empty.
- **Fail-closed** — a missing, unreadable, unparsable, schema-invalid, or
  empty ledger exits `2` instead of passing. Exit codes: `0` clear, `1`
  blocked by an open P0, `2` usage/ledger error.

The ledger ships inside the package, so any repo can adopt the check by adding
a workflow step. Override it per checkout with `--ledger`,
`$CELESTIA_P0_LEDGER`, or a `p0-ledger.toml` at the repo root.

## Adopting the gate in a repo

Call the org reusable workflow (pinned like every caller — see
[pinned reusable-workflow refs](../ci/workflows.md)). The ledger read stays on
`@master` **by design**: the P0 ledger is live policy state, so a pin that
froze it would gate against an outdated list of open findings.

```yaml
name: P0 Ledger Gate
on:
  pull_request:
    types: [opened, edited, reopened, ready_for_review]
concurrency:
  group: p0-gate-${{ github.ref }}
  cancel-in-progress: true
jobs:
  p0-gate:
    uses: celestia-island/celestia-devtools/.github/workflows/p0-gate.yml@v2026.10
```

`edited` is required: adding a `P0-ACK:` line to the PR body has to re-run the
check. An open P0 then blocks the repo's PRs until someone closes the ledger
entry or writes the acknowledgment.
