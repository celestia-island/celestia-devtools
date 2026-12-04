# Why: agents at scale need mechanical discipline

The Celestia fleet is not developed the way most repositories are. Dozens of AI
agent sessions work **concurrently** on the same machines: one lane drives a
desktop debug build, another rewrites a gate, a third merges a dependency wave,
a fourth dispatches subagents of its own. Each session is competent and each
session is in a hurry, and they all share the same ports, the same working
trees, the same `gh` credentials, the same CI.

In that world, almost every incident is a **concurrency failure**, and none of
them are exotic:

- **Two debug builds, one machine.** The WebView2 CDP port (`9222`) is owned by
  whichever app boots first — the second app's devtools silently die. The vite
  devUrl server (`5173`) is worse: the second app's webview loads the **first**
  app's frontend. Both were seen live between two family apps before `ports`
  existed.
- **A merge path with no validation.** `gh pr merge --squash --subject "…"`
  bypasses every check — the subject typed into the command becomes the merge
  commit on the protected trunk, directly.
- **A PR body overwritten by another lane.** Two recorded incidents
  (2026-11-15 `cherino#42`, 2026-11-27 `hikari#1586`) had a writing session
  replace one PR's body with a different lane's content — and in both, the
  session believed it was following the convention. Compliance that is
  conventional is not compliance.
- **A string that lied.** A 2026-11-24 review asked an implementer to collapse
  runs of spaces in four error strings; the fix inverted into a `\`-continuation
  that became a **real newline plus indentation** inside the runtime string. It
  merged — `cargo fmt` never touches a literal's interior, clippy has no lint
  for it, all 1176 tests stayed green. A delta review found it by comparing
  bytes.
- **A check that verified nothing.** A `verify-versions` regression reported
  `ok: true` against a **null** baseline — passing vacuously on half the fleet,
  through a workflow pin that floated on `@master`, so one bad commit redefined
  gate semantics for every consumer at once.
- **Forty-three gigabytes of residue.** E2E jobs drove Chromium with profiles
  landing in `/tmp`; a killed job leaves them behind forever. In September 2026
  that residue pushed a node's root disk to 97% (`ENOSPC` in production paths).

## The response: rules that run

Every one of those incidents produced the same conclusion. Telling agents — or
humans — to be careful does not survive contact with a dozen concurrent lanes.
So each rule ships as a **mechanism** in this toolkit:

| Incident shape | The mechanism |
| --- | --- |
| Port and frontend cross-wiring | [`ports`](../guides/ports.md) — deterministic per-app allocation with dead-pid garbage collection |
| Unvalidated merge subjects | [commit governance](../discipline/commit-governance.md) — `commit-msg` hook + guarded `gh` proxy + `pr-edit` readback assertions |
| Cross-lane PR body writes | [`pr-edit`](../discipline/commit-governance.md#guarded-pr-body-edits) — repo pinning, file naming, snapshot/readback/head-pin refusals |
| Strings that lie at rest | [`string-lit-gate`](../discipline/string-lit-gate.md) — literal-interior newline and trailing-whitespace classes |
| Vacuous verification | [`gate`](../discipline/local-gate.md) + [pinned workflow refs](../ci/workflows.md) — the CI checklist reproduced locally, pins that freeze both layers |
| E2E residue | [`e2e-sandbox`](../guides/e2e-sandbox.md) — every e2e run gets a disposable sandbox, removed unconditionally on exit |
| Process ownership doubt | [`app-drive`](../guides/app-drive.md) — a close path that only kills a process it can prove it launched |
| Vocabulary leaking into the host | [`domain-leak`](../discipline/domain-leak-gate.md) — "a rule nobody can run is a suggestion", made executable |

The pattern has a name in this repository: **fail closed, print why, and make
the safe path the default path**. A gate refuses rather than guesses; an
auditor reports rather than rewrites; an exemption is a visible marker in the
diff, never a silent skip.

## What the toolkit cannot do for you

Mechanisms cover the *mechanical* half. The other half — deciding what to
build, keeping a lane's narrative coherent, asking instead of guessing when a
decision is not yours — remains the agent's own discipline, and the docs treat
it that way: the [agent workflow convention](../guides/agent-workflow.md) and
the [edition pages](../getting-started/harness-edition.md) tell every session
what to install and what to run **before** it starts work. Under a generic
harness that contract is on you; inside [entelecheia](../getting-started/entelecheia-edition.md)
the platform runtime already enforces large parts of it.
