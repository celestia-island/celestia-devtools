# Quick start

Everything below assumes a checkout of a family repository and a working
Python 3.11+. Commands and recipes are still moving — pin what you rely on.

## Install

```bash
# Editable, for development of the toolkit itself
pip install -e .

# Or from git
pip install git+https://github.com/celestia-island/celestia-devtools.git
```

Boxes whose Python is older than 3.11 are rescued by `pyshim` (shipped in the
package, used by the deploy lane): it installs a newer Python and re-execs the
original command. See [Operations → Deploy](../operations/deploy.md).

## Adopt it in a repository

```bash
cd <your-repo>
celestia-devtools init
```

`init` stages `.just/celestia-devtools.just` into the gitignored `.just/`
directory, adds `/.just/` to `.gitignore`, installs the `commit-msg` hook, and
prints the import line for your justfile. From this moment:

- `just <recipe>` reaches the shared recipes (`cache-guard`, `fmt-markdown`,
  `prefetch`, `cross-check`, `locate`, `db`, `pglite`, `wsl-ensure`, `dev-watch`,
  `devenv`, `ports`, …) — see [Guides → Justfile](../guides/justfile.md);
- a commit whose message violates the [gitmoji convention](../discipline/commit-governance.md)
  is rejected **at `git commit` time**;
- `celestia-devtools gate` runs the repo's full CI checklist locally —
  see [Discipline → Local gate](../discipline/local-gate.md).

## Add CI enforcement (optional, recommended)

```bash
celestia-devtools init --with-workflows
```

This generates `.github/workflows/commit-msg-lint.yml` and friends, pinned to a
fixed ref of the reusable workflows (never floating `@master`) — the supply
chain story is on [CI → Workflows & pins](../ci/workflows.md).

## Verify something, end to end

```bash
# A disposable sandbox for any e2e command; removed unconditionally on exit
celestia-devtools e2e-sandbox run --label my-e2e -- node script.cjs

# A deterministic dev gateway environment for a debug build
just devenv run -- cargo tauri dev

# Drive the desktop build through one identity-verified channel
celestia-devtools app-drive launch target/debug/<app> --app <name>
```

## Which edition are you in?

- Running a standalone agent harness against a checkout →
  [generic harness edition](./harness-edition.md).
- Working inside the entelecheia platform runtime →
  [entelecheia edition](./entelecheia-edition.md).

If you are an **agent** reading this page as part of repository onboarding:
`init` and the hook install are part of setup, not an optional extra. Do them
first.
