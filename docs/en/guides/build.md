# Build tools

These helpers are the toolkit's smallest unit of sharing: one single-purpose
CLI per recurring chore, runnable directly or through the staged justfile
recipes (see [Justfile integration](./justfile.md)).

`celestia-devtools` is a shared Python toolkit of build and devtool scripts
for the Celestia ecosystem. It decouples devtooling from individual crates and
is consumed by `entelecheia`, `shittim-chest`, `evernight`, and other repos via
justfile.

It provides cargo cache management (`cache-guard`), Markdown formatting
(`format-markdown`), offline-build dependency pre-staging (`prefetch`),
cross-compilation prerequisite checks (`check-cross-deps`), and generic
sibling-crate location utilities (`locate`).

> Still in development; commands and recipes may change in the future.

## `cache-guard`

Manages the cargo `target/` of the repo it is pointed at (one repo per
invocation). Two budgets, cheapest check first:

1. **Hard limit — free-disk floor (default 10 GiB).** `shutil.disk_usage` is
   O(1), so this runs on every invocation; below the floor it goes straight to
   `cargo clean`. This is the safety net that originally forced disabling
   incremental compilation, after a single workspace's `target/` ballooned to
   ~300 GiB and exhausted the disk — with this floor in place, incremental can
   stay on.
1. **Soft threshold — target size (default 40 GiB).** At or above the
   threshold it runs `cargo sweep --time <days>` (default 7), which reclaims
   artifacts in `target/` older than N days that are NOT part of the current
   build graph. This is the only safe way to trim a deps-heavy `target/`
   (compiled `.rlib`/`.rmeta` in `deps/` is typically 80%+ of the size and is
   the irreducible active build set — removing `incremental/` alone barely
   dents it AND throws away the incremental speedup). Requires
   `cargo install cargo-sweep`; if absent, the soft step is skipped with a
   warning (incremental is preserved).

Size measurement is the slow part (a 300 GiB `target/` defeats a full `du`),
so it is cached in a sidecar (`target/.cache_guard.json`) and recomputed only
every `recheck_interval` (default 6 h). The free-space check is instant and
runs every invocation. If `du` cannot finish within `du_timeout`, the target
is assumed over threshold.

```bash
celestia-devtools cache-guard .        # manage cargo target/ disk usage
cargo-cache-guard <repo_root> [options]
cargo-cache-guard <repo_root> --clean-incremental   # manual
```

## `format-markdown`

Format + lint Markdown files — the org's Markdown gate:

```bash
celestia-devtools format-markdown .    # format + lint Markdown files
```

It also flags box-frame glyphs outside Mermaid and terminal-output fences, the
enforcement behind the [diagram policy](../diagram-policy.md). See
`celestia-devtools format-markdown --help` for the full option set.

## `prefetch`

Offline build pre-staging — downloads all referenced dependencies so later
builds can run with no network. Resolves cargo and node dependencies for a
repo:

- cargo: `cargo fetch` (crates.io + git deps into the cargo registry/git
  cache) for every `Cargo.toml` at or just under the repo root.
- node: `pnpm install` / `npm install` / `yarn install` (whichever the
  lockfile implies) for the repo root and any pnpm workspace packages.

Each step is best-effort and reported via the shared logger; a missing
toolchain is skipped with a warning rather than failing the whole install.

```bash
celestia-devtools prefetch .           # pre-stage deps for offline builds
celestia-prefetch <repo_root>
```

## `check-cross-deps`

Cross-compilation prerequisite checker: checks and auto-installs the tools
needed for `cargo zigbuild` cross-compilation:

- rustup target (e.g. `aarch64-unknown-linux-gnu`)
- ziglang pip package (provides the zig C cross-compiler)
- cargo-zigbuild pip package (cargo subcommand wrapping zig cc)

Missing components are installed automatically when possible. The rustup
mirror is auto-selected: TUNA for CN locale, official otherwise; override with
the `RUSTUP_MIRROR` environment variable. Exit codes: `0` — all prerequisites
satisfied; `1` — one or more prerequisites could not be auto-installed.

```bash
celestia-devtools check-cross-deps     # check cross-compilation prerequisites
check-cross-deps --target aarch64-unknown-linux-gnu --features full
```

## `locate`

Generic sibling-crate location utilities — locate a celestia-island crate
checkout:

```bash
celestia-devtools locate               # locate a celestia-island crate checkout
```

The old README documents this tool by that one line only; see
`celestia-devtools locate --help` for the full option set.
