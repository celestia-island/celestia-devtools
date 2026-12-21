# CLI reference

Every command of the unified `celestia-devtools` CLI, grouped by concern. The
one-liners are the CLI's own help text; **`celestia-devtools <command> --help`
remains authoritative** — this page is a map, not a contract. Commands with a
dedicated page are marked 🔗.

## Build & caches

| Command | Purpose |
| --- | --- |
| `cache-guard` 🔗 | Manage cargo `target/` disk usage (hard floor + soft sweep) |
| `cargo-cache-guard` | Alias of `cache-guard` kept for the standalone console script |
| `format-markdown` 🔗 | Format and lint Markdown files |
| `prefetch` | Pre-stage cargo + node dependencies for offline builds |
| `check-cross-deps` | Check/install cross-compilation prerequisites (zigbuild) |
| `npm-dist` | Stage npx precompiled npm packages for a Rust binary |
| `preflight` | Check that required dev tools are present (node/rust/…) |
| `build-dispatch` | Run pre/dev/release build commands for `_build`-style recipes |
| `protocol-bundle` | Vendor the five org protocol docs from docs.celestia.world into `packages/webui/.generated/protocols` as lazy assets |

## Dev environment

| Command | Purpose |
| --- | --- |
| `wsl-ensure` | Ensure a shared WSL2 dev distro exists (rust/just/docker) |
| `qemu-ensure` | Install a zero-root QEMU for the host platform |
| `db` | `db turso` (a Turso file database) and `db pg` (an embedded real PostgreSQL with pgvector); `start` prints one URL on the last stdout line |
| `serve` | Shared process supervision (ProcessManager) for dev scripts |
| `daemon` | Build/generate/start malkuth-supervised dev services |
| `dev-watch` | Supervise a command with malkuth file watching |
| `vite-build` | One-shot production vite build |
| `vite-serve` | Serve the built `dist/` with `python http.server` |
| `vite-dev` | Build → serve → watch `src/` (malkuth) rebuild loop |
| `devenv` 🔗 | Dev-mode gateway environment: compute the `DEBUG_*` (and per-repo) gateway variables for a run profile and launch commands with them injected (`print` \| `run`) |
| `mock-start` / `mock-stop` / `mock-status` | Start / stop / report the per-repo mock server stack |
| `registry` | Print the mock-service registry as JSON |

## Concurrency & desktop

| Command | Purpose |
| --- | --- |
| `ports` 🔗 | Per-app port allocation for tauri dev stacks: unique vite/CDP ports per app so two debug shells never cross-wire (`acquire` \| `env` \| `list` \| `release`) |
| `app-drive` 🔗 | Drive a Tauri desktop debug build over WebView2 CDP: identity-verified close plus launch/status/eval/shot/click/wait/watch; one ASCII JSON envelope protocol; CDP-only scope; Windows-first with an attach fallback for Chromium/Edge on Linux and macOS |
| `e2e-sandbox` 🔗 | Run e2e/browser jobs in an isolated, always-cleaned TMPDIR sandbox; sweep stale sandbox dirs and orphan chromium profiles from `/tmp` (`run` \| `sweep` \| `sweep-tmp`) |
| `mobile` | Unified mobile-build facility: ASCII-path-safe `CARGO_TARGET_DIR`, toolchain doctor with the tauri-cli NDK newest-wins trap check, per-app build adapters |

## Repo & git

| Command | Purpose |
| --- | --- |
| `locate` | Locate a celestia-island crate checkout |
| `register-patches` | Auto-register local repos as cargo `[patch]` entries |
| `link-npm-siblings` | Symlink local `@celestia-island` sibling checkouts into `node_modules` |
| `init` 🔗 | Stage `common.just` into a repo for justfile import (+ hook, `--with-workflows` for CI) |
| `include-path` | Print the path to the bundled `common.just` |
| `fetch-just` | Stage the bundled `common.just` into `.just/` (`just fetch` core) |
| `toml-sort` | Sort Cargo.toml `[workspace.dependencies]` entries |
| `git-sweep` | Sweep local branches whose work already lives on the base branch |
| `upstream-sync` | Fetch the `upstream` remote (adds it from `$UPSTREAM_URL`) |
| `worktree-create` | Create `../<repo>-<name>` worktree + register cargo patches |
| `worktree-remove` | Remove a worktree and prune stale refs |
| `pages` | Build, verify and publish chest custom pages (`build` \| `verify` \| `publish`) |
| `version-string` | Print the family version line `<base> <branch>:<hash7>` |

## Commit & PR governance

| Command | Purpose |
| --- | --- |
| `commit-msg-lint` 🔗 | Validate commit messages against the org gitmoji convention |
| `hook` | Manage the celestia-devtools commit-msg hook lifecycle |
| `pr-merge` | Validate subject and merge via `gh pr merge` |
| `pr-merge-gate` | Pre-squash gate on the PR title, reviewed head and verify record (checks + guarded squash) |
| `gh` 🔗 | Transparent `gh` proxy — validates subject on `pr merge`, guards `pr edit --body-file`, forwards everything else |
| `pr-edit` 🔗 | Guarded `gh pr edit --body-file`: mandatory `--repo`, a body file that names `<repo>-<pr>`, and a readback assertion (marker / changed body / unchanged title+head) |
| `trunk-protect` 🔗 | Apply the org trunk branch-protection profile to a repo's default branch (idempotent; branches API resolves the branch) |

## Gates & lints

| Command | Purpose |
| --- | --- |
| `gate` 🔗 | Run the local CI gate (modes + DAG ordering + job budget) |
| `p0-gate` 🔗 | Fail a repo covered by an unresolved P0 finding (explicit ack to pass) |
| `domain-leak` 🔗 | Fail host-core code that names industry vocabulary (baseline in git) |
| `lint-comments` | Fail behaviour claims in test-file comments that name no mutation |
| `lint-pr-body` | Fail quantities and behaviour claims in a PR body that name no source |
| `lint-artifact-drift` | Fail a WIT contract that disagrees with its generated bindings |
| `rules-lint` | Lint a split workspace-rules tree (core AGENTS.md + ledgers + skills) |
| `lint-separators` | Lint/fix decorative separator patterns and merge-conflict markers |
| `package-rules` | Check that publishable Cargo package names are kebab-case and that a lockfile resolves each package name from one source (advisory by default; `--strict` exits 1) |
| `string-lit-gate` 🔗 | Fail a Rust source whose runtime string carries a newline the source never wrote (a real newline in a plain string literal, or a trailing space/tab at end of line) |
| `py-style` 🔗 | Check Python sources against the org's custom layout rules (`check` \| `fix` \| `list-rules`) |
| `cpp-style` 🔗 | Check C and C++ sources against the org's custom layout rules (`check` \| `list-rules`) |
| `tool-audit` 🔗 | Report tracked `.sh`/`.ps1` scripts, tracked `.mjs`/`.cjs`/`.jsx` files, and tracked non-build `.js` files that have no registered reason in `_ledger/tool-exemptions.md` |
| `nav-lint` | Gate navigation call sites against poisoned/off-origin targets |

## TypeScript

| Command | Purpose |
| --- | --- |
| `type-escapes` 🔗 | Fail a tree that reintroduces TypeScript type escape hatches (rulesets, profiles, counted-debt ratchet) |
| `ts-policy` 🔗 | Decide and enforce TypeScript strictness; audit which sources never enter the compiler program and cost out flags (`check` \| `probe` \| `coverage` \| `list`) |
| `ts-surface` 🔗 | Audit a package's emitted type surface for escape hatches (`emit-scan`), so a consumer-facing contract cannot go loose |

## CI & audits

| Command | Purpose |
| --- | --- |
| `ci-audit` 🔗 | Fail a workflow file GitHub would silently refuse to run |
| `ci-cache` | Fail a self-hosted actions/cache step that costs more than it saves |
| `workflow-inputs` | Fail a reusable-workflow call whose `with:` keys break the callee's `workflow_call.inputs` contract (undeclared or missing-required — the L157 silent startup-death shape) |
| `job-timeouts` | Audit and bulk-fill `timeout-minutes` on GitHub Actions jobs |
| `fleet-audit` 🔗 | Report canonical-caller adoption across the workspace's git checkouts (`init --check`, applied to the fleet) |
| `verify-versions` 🔗 | Check cargo/npm/python version drift across a repository |
| `family-versions` | Check that the shared family layers are consumed as one identity |
| `depspec-lint` | Check dependency declarations against the two-form ruling (npm `^major`/`^0.minor`, Cargo single-segment, python `~=` padded) |
| `dep-advisories` | Warn about dependencies marked unmaintained (advisory by default) |
| `dependency-radar` | Detect dependency drift on the watch-list repos and report it on the rolling "Dependency radar" issue (report, never propose) |

## Release & publish

| Command | Purpose |
| --- | --- |
| `publish-crates` | Publish workspace crates to crates.io with exit-code triage |
| `release-notes` 🔗 | Generate categorized GitHub release notes from squash PR subjects |
| `release-audit` | Reconcile a repository's release tags against its npm/crates registries: a published version without its tag is drift; a tag below the newest published version is retired as burned (warning - delete the tag, never back-fill); a tag at or above the newest published version is drift; other burned patch numbers only warn |
| `npm-release` | Publish staged npm packages from `./dist` |

## Agent confidence

The confidence kit is runtime-neutral: DSH can paste `agent prompt` into a
subagent brief, and entelecheia can consume the same YAML/JSON contracts from
its prompt and reflection layers.

| Command | Purpose |
| --- | --- |
| `agent brief` | Print the one-page context an agent needs before editing (repo, branch, read-first, verify, do-not-touch, ask-before) |
| `agent doctor` | Pre-flight the repo/worktree and print `READY` / `DEGRADED` / `BLOCKED` with evidence |
| `agent packet` | Create, validate or schema a task packet (`--template`, `--check FILE`, `--schema`; a template still needs goal/scope/acceptance filled before `--check`) |
| `agent handoff` | Produce a handoff block from the current git state (changed / verified / not_verified / assumptions / next / blocked / confidence) |
| `agent confidence` | Validate a confidence block (`high` requires verified evidence; `low` must name what is unverified or assumed) |
| `agent prompt` | Render the lead / implementer / reviewer prompt for a packet |
| `agent fleet` | Read-only readiness table over every sibling repo |

See [Agent workflow convention](../guides/agent-workflow.md) for the five
questions the kit answers.

## Fleet & judgement

| Command | Purpose |
| --- | --- |
| `judge-fleet` 🔗 | Read-only judgement of a malkuth MCP fleet: samples the status/logs/probe read tools over N ticks and reports mechanical verdicts with evidence. Never acts; `judge-fleet act` is the separate executor (one approved action from a handoff bundle) with a `--supervise` demo switch that brings its own fleet |
| `sign-agent` | Keygen/sign/verify Ed25519 signatures for Layer-3 agents |

## Identity fixtures & brand

| Command | Purpose |
| --- | --- |
| `oauth-test-op` | Run a TEST OAuth 2.0 provider (PKCE S256, in-memory codes/tokens, users from a JSON file) as an integration fixture for any repo's OAuth client; never an identity provider |
| `gateway-catalog` | Register and verify releases in the gateway artifact catalog (`register` \| `list`) |
| `brand-stamp` | Wire the family icon into a Rust project's Windows build (build.rs + winresource + icon asset; idempotent) |
| `brand-logos` 🔗 | Resolve the family's project logos at build time (sibling checkout first, network second, fail-closed on a non-WebP body) and lock what was embedded (`fetch` \| `verify`) |

## Deploy

| Command | Purpose |
| --- | --- |
| `deploy` 🔗 | Production-target lifecycle (`doctor` is live; later stages stop loudly until their slices land) |

## Deep dives

The one-liners above are deliberately short. These commands have dedicated
pages with their full contracts:

- [`init` and the shared recipes](../guides/justfile.md) ·
  [devenv](../guides/devenv.md) · [ports](../guides/ports.md) ·
  [app-drive](../guides/app-drive.md) · [e2e-sandbox](../guides/e2e-sandbox.md) ·
  [build tools](../guides/build.md)
- [commit governance](../discipline/commit-governance.md) (`commit-msg-lint`,
  `gh`, `pr-edit`, `trunk-protect`) · [local gate](../discipline/local-gate.md)
  · [style checkers](../discipline/style-checkers.md) ·
  [string-literal gate](../discipline/string-lit-gate.md) ·
  [P0 ledger gate](../discipline/p0-gate.md) ·
  [domain leak gate](../discipline/domain-leak-gate.md) ·
  [type gate](../discipline/type-gate.md)
- [workflows & pins](../ci/workflows.md) · [fleet audits](../ci/fleet-audits.md)
- [judge-fleet](../operations/judge-fleet.md) ·
  [release notes](../operations/release-notes.md) ·
  [brand logos](../operations/brand-logos.md) · [deploy](../operations/deploy.md)
