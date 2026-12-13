# Commit governance

Every commit and PR merge in the org follows the gitmoji convention, and the
rule is enforced mechanically instead of being left to session discipline: this
page documents the `commit-msg` hook, the guarded `gh` proxy and the opt-in CI
layer that keep an unvalidated subject from reaching the trunk.

`celestia-devtools` enforces the org gitmoji convention — every commit and PR
merge must start with a gitmoji, use uppercase English, and end with a period
(`.`). The full rule set is specified in
[commit-message-convention](./commit-message-convention.md); the CLI's
`celestia-devtools commit-msg-lint check --help` remains authoritative.

## Why?

`gh pr merge --squash --subject "..."` bypasses ALL validation — the subject
you type becomes the merge commit directly. Without a gate, bad messages slip
through.

## Local protection (recommended)

After `pip install celestia-devtools`, run `celestia-devtools init` in your
repo. This installs a `commit-msg` hook that rejects bad messages at
`git commit` time.

For PR merge protection, add a shell function to `~/.bashrc`:

```bash
gh() { celestia-devtools gh "$@"; }
```

After `source ~/.bashrc`, `gh pr merge` validates the subject before forwarding
to the real `gh` binary, and `gh pr edit … --body-file` goes through the
guarded editor below. All other commands (`gh pr list`, `gh issue`, `gh repo`,
a title-only `gh pr edit`, etc.) pass through untouched. The real binary at
`/usr/bin/gh` is never modified.

For CI or non-interactive shells (where `.bashrc` is not sourced), use the
proxy directly:

```bash
celestia-devtools gh pr merge --squash --subject "🐛 Fix the bug." --repo owner/repo
```

## Guarded PR body edits

Two recorded incidents (2026-11-15 `cherino#42`, 2026-11-27 `hikari#1586`)
overwrote a PR body with another lane's content, and in both the writing
session believed it was following the convention — compliance was conventional,
never mechanical (the fleet context around both incidents is told in
[why agents at scale need mechanical discipline](../why/agents-at-scale.md)).
`pr-edit` makes the two incident shapes refusals, and the `gh` proxy routes
`gh pr edit … --body-file` into it so an aliased `gh` cannot skip them:

```bash
celestia-devtools pr-edit --repo celestia-island/hikari --pr 1586 \
    --body-file /tmp/hikari-1586-pr-body.md --expect-marker "verify:" --expect-head <sha>
```

1. `--repo OWNER/NAME` is mandatory — there is no cwd/`origin` fallback, so a
   bare PR number can never resolve against a different checkout (the 11-15
   shape).
1. The body file's basename must name `<repo>-<pr>` (e.g.
   `hikari-1586-pr-body.md`, `pr-1586-hikari.md`); a generic scratch name such
   as `/tmp/pr-body.md` is refused (the 11-27 shape). A repo name carrying dots
   or underscores is flattened the same way (`celestia.ac.cn` → `celestia-ac-cn`)
   and then has to sit *next to* the number, in either order (with an optional
   `celestia-island-` owner prefix in front), so one repo's body file cannot
   satisfy another's check through a shared name fragment.
1. The edit is snapshotted, written, read back and asserted: the new body must
   carry `--expect-marker`, differ from the snapshot, and leave `title` +
   `headRefName` unchanged. `--expect-head` pins the reviewed head, and the
   head must not move across the edit. Any mismatch exits non-zero and prints
   both bodies' first lines for recovery.

The target may be a PR number or a pull-request URL (`/pull/<n>` is reduced to
its number); a **branch name** is refused, because gh resolves it against
whatever repository the caller is in and that ambiguity is what `--repo` exists
to remove. Two `--body-file` flags in one call: the last wins, as with gh
itself.

Every spelling `gh` accepts for a body write is intercepted, not just the long
one: `--body-file <p>`, `--body-file=<p>`, `-F <p>`, `-F=<p>` and `-F<p>`. An
inline body (`-b` / `--body`) is **refused** — it has no path to attribute to a
PR, so write the text to an owned file and pass `--body-file` instead of
letting gh take it silently.

`--dry-run` runs every guard and the snapshot without writing; `--selftest`
runs the refusal controls (red) and a fixture edit (green). Break-glass:
`CELESTIA_PR_EDIT_BYPASS=1` forwards the edit unguarded with a loud warning —
for an emergency, not for daily use.

## CI protection (optional, opt-in)

To add automatic PR validation via GitHub Actions:

```bash
celestia-devtools init --with-workflows
```

This generates `.github/workflows/commit-msg-lint.yml`. Commit and push it.

For enforcement, enable branch protection on your default branch via GitHub
Settings → Branches → "Require status checks to pass before merging" → choose
`lint-commits / Lint commit messages`.

> **Note:** private repos need GitHub Team ($4/mo) for branch protection.
> Public repos get it free.

The same protection profile can be applied from the CLI instead of the Settings
UI, and re-asserted idempotently at any time:

```bash
celestia-devtools trunk-protect --repo <name>          # apply (resolves the real default branch)
celestia-devtools trunk-protect --repo <name> --check  # report current state only
```

The command resolves the default branch through the branches API (the repos
API's `default_branch` field can be stale), skips archived repos, and explains
the private-repo plan limitation when the PUT is rejected. Every active public
repo in the org already carries this profile (rolled out 2026-11-21); new
public repos should run this at creation time — the rollout record lives in
the workspace's `_ledger/infra.md`.

The workflows referenced on this page are consumed through pinned refs; the
pin policy and the failure that motivated it are described in
[pinned reusable-workflow refs](../ci/workflows.md).
