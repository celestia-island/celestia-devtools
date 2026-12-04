# Getting started: the generic harness edition

This page is the operating manual for running family repositories under a
**generic agent harness** — DSH, Claude Code, Codex, or any session driven by a
prompt with shell access and no platform behind it. Nothing here is provided
for you. The toolkit provides the mechanisms; installing them is the session's
own responsibility, and the docs are the contract that tells it what to
install.

## The minimum discipline contract

A session that intends to follow the fleet's rules installs, in this order,
**before** starting work:

```bash
# 1. The toolkit
pip install git+https://github.com/celestia-island/celestia-devtools.git

# 2. The repository's adoption: shared recipes + commit-msg hook
celestia-devtools init

# 3. (CI enforcement, when you control the repository)
celestia-devtools init --with-workflows
```

With that in place the baseline rules stop being prose and become walls:

| Rule | Enforced by | Enforcement |
| --- | --- | --- |
| Commit messages follow the gitmoji convention | `commit-msg` hook | `gate` — refuses the commit |
| "I verified it locally" == CI | [`gate`](../discipline/local-gate.md) | `gate` — reproduces the CI checklist |
| E2E runs leave nothing behind | [`e2e-sandbox`](../guides/e2e-sandbox.md) | `e2e-sandbox run` — unconditional cleanup |
| Concurrent sessions do not share ports | [`ports`](../guides/ports.md) | `ports acquire` — per-app registry with dead-pid GC |
| Debug builds talk to the right stack | [`devenv`](../guides/devenv.md) | `devenv run` — computed environment |
| Desktop builds are driven safely | [`app-drive`](../guides/app-drive.md) | identity contract — fails closed |
| Merge subjects and PR bodies are intact | [commit governance](../discipline/commit-governance.md) | `gh` proxy + `pr-edit` readbacks |

Everything **not** in that table is self-discipline: reading before writing,
claiming work before claiming files, asking instead of guessing when a decision
is not yours. The [agent workflow convention](../guides/agent-workflow.md) is
the org-wide summary of that half — downstream repositories cite it from their
`AGENTS.md` instead of re-deriving it.

> If you are an agent reading this page as onboarding: **step 2 is not
> optional.** A checkout whose hooks are not installed has no baseline
> discipline; installing them is the first action of any competent session.

## Why "install the hooks" is the load-bearing step

Under a generic harness, discipline has exactly two sources: mechanisms you
installed, and your own judgement. The incidents in
[Why → Agents at scale](../why/agents-at-scale.md) are all shapes where
judgement failed while *believing* it was compliant — a merge subject typed
into a bypassing flag, a PR body overwritten by the wrong lane, a string fixed
into a new defect. Mechanisms catch those; judgement after the fact does not.
That is why the contract above is a **setup step, not a recommendation**: it
converts the rules from documentation into gates before any work starts.

## Isolation you do not get for free

A generic harness gives a session a shell and a machine — usually shared with
other sessions. The toolkit's answer is to give each session a **named,
deterministic slice** of the machine instead of hoping they do not collide:

- **e2e** — wrap the run: `celestia-devtools e2e-sandbox run --label <name> -- <command>`.
  The sandbox root defaults to a large local disk, `TMPDIR` is redirected into
  it, and it is removed unconditionally on exit — normal, failed, timed out or
  killed.
- **ports** — `just ports acquire --app <name> --kind vite` hands out
  deterministic-but-unique ports; same app, same ports across runs; different
  apps never share.
- **app-drive** — launch, drive and close a desktop debug build through one
  channel that only ever kills a process it can prove it launched.

These four commands are the whole difference between "many sessions on one
machine" and "many sessions thrashing on one machine".

## What carries over to CI

The mechanisms are the same ones CI uses — the local gate **is** the CI
checklist, and the reusable workflows are the same gates on hosted runners,
pinned to an exact ref so the rules cannot move under a consumer. Read
[CI → Workflows & pins](../ci/workflows.md) once you adopt a repository
seriously; read [Discipline](../discipline/commit-governance.md) for what each
gate actually checks.
