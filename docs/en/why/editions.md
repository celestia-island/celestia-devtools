# The two editions

`celestia-devtools` is one toolkit, but it operates in two contexts, and the
difference between them is **who does the enforcing**.

```mermaid
flowchart LR
    subgraph GH["Generic harness edition"]
        A1["Any agent harness<br/>(DSH, Claude Code, Codex, …)"] --> A2["celestia-devtools<br/>hooks + gates"]
        A2 --> A3["Agent self-discipline<br/>guided by docs"]
    end
    subgraph EE["Entelecheia edition"]
        B1["Entelecheia runtime"] --> B2["Container isolation<br/>resource limits · seccomp<br/>egress control"]
        B1 --> B3["Safety depth<br/>review · approval · audit"]
        B1 --> B4["celestia-devtools<br/>hooks + gates"]
    end
```

## Generic harness edition

Under a generic harness — DSH, Claude Code, Codex, or any coding agent driven
from a prompt — **nothing is free**. The platform does not isolate your e2e
run, does not resource-limit your build, does not audit your merge. The
toolkit provides the mechanisms, but every one of them has to be **installed
by the session that wants to be bound by it**:

- `celestia-devtools init` stages the shared justfile recipes and the
  `commit-msg` hook; `init --with-workflows` adds CI enforcement.
- `celestia-devtools gate` reproduces the CI checklist locally, so "I verified
  it" has one meaning everywhere.
- `e2e-sandbox`, `ports`, `devenv` and `app-drive` give concurrent sessions
  isolated, deterministic slices of a shared machine.

Everything that is not a mechanism is self-discipline, and the docs are honest
about which is which. The operating manual for this edition is
[Getting started (generic harness)](../getting-started/harness-edition.md). The short version,
addressed to any agent reading it: **install the hooks first.** That single
step converts the baseline rules from "things the docs say" into "things that
physically cannot be violated quietly".

## Entelecheia edition

Inside [entelecheia](https://github.com/celestia-island/entelecheia) — the
fleet's multi-agent platform — large parts of that contract are already
**structural**. The runtime ships:

- **Container isolation**: a two-tier runtime (Docker/Podman outer
  orchestration + a Youki/libcontainer inner sandbox); each skill chain runs in
  an isolated container with resource limits, seccomp profiles and network
  egress control.
- **Safety depth**: instruction review → sandboxed execution → policy
  validation → human confirmation → audit trail, with the OreXis sentinel
  guarding every call that touches physical devices.
- **Audited self-iteration**: a cruise-control daemon runs periodic skill
  chains (code analysis, lint fixes, security audits) over git
  checkpoint/rollback safety nets.

The consequences for devtools consumers are concrete: an agent operating inside
entelecheia does not need to hand-roll sandboxing or resource discipline for
its work, and process-level trust questions (what may execute, what gets
audited, what happens on failure) are answered by the framework before devtools
is ever consulted. What remains is exactly the part that belongs to a
**repository** — and it is the same part in both editions:

- the repository's [commit governance](../discipline/commit-governance.md)
  (subjects, merge paths, PR-body integrity),
- its [local gate](../discipline/local-gate.md) and content gates,
- the [pinned reusable workflows](../ci/workflows.md) that make CI enforce the
  same rules.

That is why there is no separate artifact to install: the entelecheia edition
is the same toolkit, consumed through the same `just` recipes and the same
reusable workflows — with the platform runtime standing behind it. The
operating manual is [Getting started (entelecheia)](../getting-started/entelecheia-edition.md).

## Choosing between them

| If your session runs… | You are in… | Read first |
| --- | --- | --- |
| a standalone agent harness pointed at a checkout | the generic harness edition | [harness-edition](../getting-started/harness-edition.md) |
| inside entelecheia's runtime (scepter/skill chains/containers) | the entelecheia edition | [entelecheia-edition](../getting-started/entelecheia-edition.md) |

Both editions share one rule of thumb: **a discipline you have not installed is
a discipline you do not have.** The difference is only how much of it the
environment installs for you.
