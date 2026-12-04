# Getting started: the entelecheia edition

This page is the operating manual for family repositories developed **inside
[entelecheia](https://github.com/celestia-island/entelecheia)** — the fleet's
multi-agent platform, where agent work runs through skill chains in containers
rather than as bare shells on a shared machine.

The short version: **the framework already answers the questions the generic
harness edition has to answer for itself.** There is no separate toolkit
artifact to install; it is the same `celestia-devtools`, consumed through the
same justfile recipes and the same reusable workflows, with the platform
runtime standing behind it.

## What the runtime already provides

Entelecheia is an exec-only microkernel platform built for safety-critical
industrial control, and its runtime properties map directly onto the concerns
in [Why → Agents at scale](../why/agents-at-scale.md):

| Concern | The platform's answer |
| --- | --- |
| Process isolation | Two-tier container runtime: Docker/Podman outer orchestration + a Youki/libcontainer inner sandbox; each skill chain runs in its own container |
| Resource discipline | Per-container resource limits, seccomp profiles, network egress control |
| Dangerous operations | Layered safety depth: instruction review → sandboxed execution → policy validation → human confirmation → audit trail; the OreXis sentinel guards every call that touches physical devices |
| Unattended self-modification | The cruise-control daemon runs periodic skill chains (code analysis, lint fixes, security audits) over git checkpoint/rollback safety nets |
| Observability | Full-chain audit logging of tool calls |

For a devtools consumer that means: an agent operating inside entelecheia does
not hand-roll sandboxing for its e2e runs, does not improvise resource
discipline for its builds, and does not have to invent an audit trail — the
framework's answer is structural, not behavioral. Process-level trust (what may
execute, what gets audited, what happens on failure) is decided by the runtime
before this toolkit is ever consulted.

## What still belongs to the repository

Isolation is not the whole contract. The part of the discipline that lives in a
**repository** — and therefore still needs the toolkit in both editions — is:

- **[Commit governance](../discipline/commit-governance.md)** — the gitmoji
  convention, the guarded `gh` merge path, `pr-edit`'s readback assertions.
  Entelecheia's self-iteration merges PRs; unvalidated merge subjects and
  cross-lane PR-body writes are exactly as possible inside the platform as
  outside it, so the hooks and the guarded proxy apply unchanged.
- **[The local gate](../discipline/local-gate.md)** and the content gates
  ([string literals](../discipline/string-lit-gate.md),
  [P0 ledger](../discipline/p0-gate.md),
  [domain leaks](../discipline/domain-leak-gate.md),
  [type escapes](../discipline/type-gate.md)) — these judge the tree, and a
  container is not a substitute for a judge.
- **[Pinned reusable workflows](../ci/workflows.md)** — CI enforcement is a
  property of the repository's workflows; entelecheia's repository adopts the
  same `uses:` lines as every other family repo.

In other words: the platform removes the *environment* half of the discipline
contract and leaves the *repository* half — which is precisely the half this
toolkit is good at.

## Practical differences, day to day

- **Setup**: `celestia-devtools init` inside an entelecheia checkout behaves
  exactly as documented in [Quick start](./quickstart.md) — the justfile import
  is already wired in the platform's own justfile, and the generated workflows
  are already part of the repository.
- **E2E and builds**: prefer the platform's container lanes over host-side
  improvisation. `e2e-sandbox` remains the answer on hosts *outside* the
  platform (CI runners, developer machines, edge boxes).
- **Self-iteration waves**: the cruise-control daemon's git checkpoint/rollback
  nets pair with the commit governance hooks — a wave that cannot produce a
  well-formed commit cannot land it.

## Reading order for a new session inside entelecheia

1. [Quick start](./quickstart.md) — install and `init`.
1. This page — what you may assume from the runtime, and what you may not.
1. [Discipline](../discipline/commit-governance.md) — the repository half,
   which is yours.
