# Justfile integration

Every repo in the Celestia ecosystem gets the same justfile recipes without
committing its own copy of them, so a recipe fix lands everywhere at once
instead of rotting per repo. This page is the wiring contract for that import.

The shared recipes live in `common.just` and are **staged on demand** into
each repo's gitignored `.just/` directory — never committed, so they never
drift or duplicate across repos (no `gradlew`-style per-repo copy).

Run `celestia-devtools init` in a repo. It stages
`.just/celestia-devtools.just`, adds `/.just/` to `.gitignore`, installs the
commit-msg hook, and prints the import line. Add near the top of your
justfile:

```just
set shell := ["bash", "-c"]
set windows-shell := ["bash.exe", "-c"]   # Git Bash; required on Windows
set unstable
set lists

import? "./.just/celestia-devtools.just"   # `?` = optional: parses before staging
```

Then add a `fetch` recipe so anyone can (re)stage the shared file:

```just
[script('bash')]
fetch URL='':
    #!/usr/bin/env bash
    set -euo pipefail
    out=.just/celestia-devtools.just; mkdir -p .just
    if command -v celestia-devtools >/dev/null 2>&1; then cp "$(celestia-devtools include-path)" "$out"
    else curl -fsSL "https://raw.githubusercontent.com/celestia-island/celestia-devtools/dev/src/celestia_devtools/common.just" -o "$out"; fi
```

`import?` (optional import) lets a fresh clone parse the justfile before
staging, so your own recipes always work. Run `just fetch` (or
`celestia-devtools init`) to stage the shared recipes — `cache-guard`,
`fmt-markdown`, `prefetch`, `cross-check`, `locate`, `db`, `pglite`, `wsl-ensure`,
`dev-watch`, [`devenv`](./devenv.md), `agent-brief`, `agent-doctor`,
`agent-packet`, `agent-handoff`, `agent-confidence`, `agent-prompt`,
`agent-fleet`, etc. All recipes are overridable —
redefine any after the `import?` line.

**Windows note:** if `bash` resolves to WSL (`just windows-shell-check`
reports a hijack), prepend Git's `usr/bin` to PATH:

```powershell
[Environment]::SetEnvironmentVariable('PATH','C:\Program Files\Git\usr\bin;' + $env:PATH,'User')
```

What the staged recipes cover is documented across these guides:
[build tools](./build.md), the [dev-mode gateway environment](./devenv.md),
[per-app port allocation](./ports.md), and disposable
[e2e sandboxes](./e2e-sandbox.md). For the first run in a fresh checkout, see
the [quickstart](../getting-started/quickstart.md).
