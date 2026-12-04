# The local gate

A check that verifies nothing — or a verification that never actually runs —
is one of the recorded incident shapes in this family (told in
[why agents at scale need mechanical discipline](../why/agents-at-scale.md)).
The gate exists to make "local verification == CI" a single command instead of
a memory exercise: it reproduces the CI checklist step for step, ending in the
[commit governance](./commit-governance.md) `lint-commits` check.

`celestia-devtools gate` reproduces the CI checklist in one local command, so
"local verification == CI" before opening a PR. It encodes three design
elements: **modes**, **dependency ordering**, and a **concurrency budget**.

```bash
celestia-devtools gate              # auto-detect the repo's mode
celestia-devtools gate rust         # cargo fmt/clippy/test/deny + lint-commits
celestia-devtools gate web          # pnpm install/lint/build/test + lint-commits
celestia-devtools gate python       # ruff check + py-style + pytest + lint-commits
celestia-devtools gate all          # every mode detectable in the repo
celestia-devtools gate rust --list  # print the resolved step graph (dry-run)
celestia-devtools gate web --jobs 2 # cap parallel execution at 2 workers
celestia-devtools gate rust --coverage  # enable cargo tarpaulin coverage
```

- **Modes** — no argument auto-detects from the repo (`Cargo.toml` → rust,
  `package.json`/`pnpm-workspace.yaml` → web, `pyproject.toml` → python).
- **Dependency ordering** — each mode is a DAG (e.g. rust:
  `fmt → clippy → test → deny → coverage → lint-commits`). A step runs only
  after its dependencies pass; a failed step aborts its dependents.
- **Concurrency budget** — `--jobs N` (default: CPU count capped at 4) bounds
  parallel execution of independent steps via a generic topological scheduler.

`gate rust` / `gate web` also run a **credential scan** pre-step: files changed
vs `origin/master` are grepped for `password|secret|token|api_key|BEGIN …
PRIVATE KEY`, failing only on literal non-placeholder values (`CHANGE_ME`,
`<your-password>`, `test-password`, `sk-xxx`, `192.0.2.x`, … are whitelisted).
Two secret shapes carry no credential word and are matched directly: a token
embedded in a URL's userinfo (the `.git/config` remote form
`https://oauth2:gho_…@github.com/org/repo.git`) and a bare provider token
(`gho_…` / `ghp_…` / `github_pat_…`).

`celestia-devtools gate credential-scan` runs that same classifier over the
surfaces no org workflow visits: each checkout's own `.git/config` and the
source trees of the `langyo/*` business repos (`easy-hydro-*`). It reports —
never rewrites a checkout.

```bash
celestia-devtools gate credential-scan --repo arona --repo easy-hydro-erp
celestia-devtools gate credential-scan --all-langyo --scan-root /mnt/codespace
celestia-devtools gate credential-scan --git-config-only   # remotes only
celestia-devtools gate credential-scan --fail-on-skip      # an unreadable path fails
```

Paths the sweep cannot read (a root-owned `lost+found`, a broken symlink, a
socket, a file the user cannot open) are never dropped silently: each is
printed with its reason, and `--fail-on-skip` turns an incomplete sweep into a
failure. `--git-config-only` and `--no-git-config` are mutually exclusive.

A hit is a **violation** only when the value is a literal secret: a provider
token shape (`gho_…`, `github_pat_…`, `glpat-…`, `sk-…`, `xox…`, `AKIA…`,
`AIza…`, `cli_…`), a URL userinfo that is credential-shaped, or a
credential-named key (`*_SECRET` / `*_TOKEN` / `*_PASSWORD` / `api_key` / …)
whose value is a quoted literal, carries a digit, or is a long mixed blob.
Identifiers, call expressions, control words (`write`), dependency names
(`jsonwebtoken = "^10"`) and placeholders are reported, not failed — a scanner
that flags `token = path.strip()` gets ignored, and an ignored scanner protects
nothing.

`celestia-devtools gate precheck` runs the safety diagnostics from the
workspace postmortem follow-ups: NFS mount-point warnings (a `findmnt` scan
for `_worktree` paths at `rm -rf` risk) and a large-download heuristic scan
(`hf_hub_download` / `huggingface_hub` / `modelscope` without
`HF_HUB_DISABLE_XET=1` / `no_proxy` hints). Both are advisory warnings, never
failures.

Exit codes: `0` all steps passed, `1` any step failed, `2` usage error.
