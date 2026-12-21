# Fleet audits

These commands audit the fleet of repositories instead of any single tree:
who carries the canonical gates, which workflows GitHub would silently refuse,
which timeouts, caches and versions drifted. Each subsection below leads with
the `--help` one-liner from the CLI; the old README documents some of them
further, and each subsection says where its documented surface ends.

## `fleet-audit`

`celestia-devtools fleet-audit` — "Report canonical-caller adoption across the
workspace's git checkouts (`init --check`, applied to the fleet)."

**Migration status is auditable, and enforceable.** `celestia-ci-audit`
reports every `@master` caller as a `devtools-ref-not-pinned` warning (not an
error, while the fleet migrates), and `celestia-devtools fleet-audit` prints a
census plus the offending repository list:
`devtools refs (pin @v2026.10): pinned=N master=M stale=K none=J`.

`fleet-audit --strict-pins` fails on the **floating** half of that census (a
tag or a SHA is a pin — older or newer pins stay warnings, never a
downgrade), which is what a migration wave (or a future required check) runs:
the pin buys nothing until something enforces it. It also fails a caller whose
`uses:` ref is pinned while its `devtools-ref` input still floats, because the
pin only freezes both layers when both move together. (See
[Reusable workflows and pins](workflows.md) for the pin semantics these
census lines measure.)

`fleet-audit` labels every SHA pin with its nearest containing tag + commit
date (resolved against the local devtools checkout), so the cohort census
stays readable without tag ceremony.

## `ci-audit`

`celestia-devtools ci-audit` — "Fail a workflow file GitHub would silently
refuse to run." The old README documents one finding class beyond the help
text: `celestia-ci-audit` reports every `@master` caller as a
`devtools-ref-not-pinned` warning (not an error, while the fleet migrates).
In this repository the same audit runs on the devtools workflows themselves
through `audit.yml`, because a workflow template that GitHub would silently
refuse breaks every dependent repository at once.

## `tool-audit`

`celestia-devtools tool-audit` — "Report tracked `.sh`/`.ps1` scripts and
tracked `.mjs`/`.cjs`/`.jsx`/`.js` module files that have no registered reason in
`_ledger/tool-exemptions.md`." Three rule ids key the report: `script-source`
(`.sh`/`.ps1`), `mjs-source` (`.mjs`/`.cjs`/`.jsx`, never a build output) and
`js-source` (`.js` outside the build-output set). Scripts are registered in
`[exempt]` / `[exempt_repos]`; for MODULE files the only escape is
`[module_baseline]` — exact paths with a `classification` of `artifact` or
`source-pending` and a reason — and every run prints how many entries remain,
per repository for `source-pending`, so the list cannot be quietly forgotten.
The never-source directory set (`node_modules/`, `dist/`, `target/`,
`generated/`, `vendor/` …) is the trust boundary for the script rules and
`js-source` ONLY, applied uniformly: a tracked script under `dist/` is pruned
like a tracked `.js` there, and the `_tools/`/`_hooks/` walk prunes both kinds.
`.mjs`/`.cjs`/`.jsx` is never build output and is never pruned, so a `mod.mjs` under
`dist/` is still an `mjs-source` finding. Suffix selection is case-insensitive
(`U.SH`, `Rogue.MJS` and `Tool.JS` are judged by the same rule as their
lowercase spellings), while `[exempt]` patterns are matched with
`fnmatch.fnmatchcase` and stay case-sensitive — an accepted uppercase script
needs its own pattern (`"*.PS1"`). Documented surface continues in the module
docstring; `--help` is authoritative.

## `job-timeouts`

`celestia-devtools job-timeouts` — "Audit and bulk-fill `timeout-minutes` on
GitHub Actions jobs." Documented surface ends here; `--help` is authoritative.

## `ci-cache`

`celestia-devtools ci-cache` — "Fail a self-hosted `actions/cache` step that
costs more than it saves." The reusable-workflow form of the same rule runs as
`ci-cache.yml` (see the catalog in
[Reusable workflows and pins](workflows.md)). Documented surface ends here;
`--help` is authoritative.

## `workflow-inputs`

`celestia-devtools workflow-inputs` — "Fail a reusable-workflow call whose
`with:` keys break the callee's `workflow_call.inputs` contract (undeclared or
missing-required — the L157 silent startup-death shape)." Documented surface
ends here; `--help` is authoritative.

## `dep-advisories`

`celestia-devtools dep-advisories` — "Warn about dependencies marked
unmaintained (RUSTSEC-2026-0543: chrono — migrate to jiff as soon as possible;
advisory by default)." Documented surface ends here; `--help` is authoritative.

## `dependency-radar`

`celestia-devtools dependency-radar` — "Detect dependency drift on the
watch-list repos and report it on the rolling 'Dependency radar' issue
(actions/cargo/npm probes; report, never propose)." Documented surface ends
here; `--help` is authoritative.

## `verify-versions`

`celestia-devtools verify-versions` — "Check cargo/npm/python version drift
across a repository." The old README mentions the command only as the incident
behind the pin — a verify-versions regression once reported `ok:true` against
a null baseline, running vacuously on half the fleet, which is one reason
caller refs are pinned (see
[Reusable workflows and pins](workflows.md)). Beyond that its documented
surface ends here; `--help` is authoritative.

## `family-versions`

`celestia-devtools family-versions` — "Check that the shared family layers are
consumed as one identity." The reusable-workflow form runs it, plus
`package-rules`, as `family-versions.yml` (see the catalog in
[Reusable workflows and pins](workflows.md)). Documented surface ends here;
`--help` is authoritative.

Every command's full flag surface lives in the
[CLI reference](../reference/cli.md) and, authoritatively, in the command's
own `--help`.
