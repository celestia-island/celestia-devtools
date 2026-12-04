# Style checkers

Layout conventions that popular tooling encodes in the opposite direction
cannot survive as a style agreement; they survive only as a checker. This page
records the division of labour between the handwritten checkers and `ruff`,
and how a repository adopts either.

`py-style` and `cpp-style` enforce the org's custom Python and C/C++ layout
rules (keyword-argument spacing, single-line statements, block blank lines,
import layout, naming, ...). Each module ships its rule catalog as data —
`py-style list-rules` / `cpp-style list-rules` is the authoritative spec
(id, source clause, severity, auto-fixability, judgment and exceptions).

```bash
celestia-devtools py-style check src tests     # report violations (exit 1)
celestia-devtools py-style fix src tests       # safe auto-fixes, AST-verified
celestia-devtools py-style list-rules          # the rule catalog
celestia-devtools cpp-style check src          # C and C++ lexical subset
```

The division of labour is deliberate:

- **The handwritten stdlib checker is the authority for layout.** ruff's
  formatter and its preview-only whitespace rules (`E251`, `E3xx`, `W391`,
  ...) encode the opposite conventions, so `ruff format` is not part of a
  repo's style gate once it adopts these rules.
- **ruff keeps the stable semantic checks** (`F`, `E7`, `W1`, `E4`, ...) with
  an explicit, commented `ignore` list for anything that contradicts the
  style. Preview rules are never enabled: they drift between releases, and the
  one that covers keyword `=` spacing (`E251`) argues for the opposite of this
  style.
- **Auto-fix is conservative**: only `autofix` rules run, every rewrite is
  checked for AST equality and unchanged string tokens, and `check` never
  writes.

This repository itself is fully migrated to these conventions: `gate python`
runs `ruff check → py-style → pytest → lint-commits`, CI runs the same
blocking `py-style` step, and `ruff format` is deliberately absent (see the
style-policy block in `pyproject.toml`). File-level exemptions stay
exceptional and every one carries a reason: the CLI's lazy command dispatcher
(`core/cli.py`) is the only code exemption, and seven test modules exempt
`imports-at-top` because `sys.path.insert` must precede the package import
when tests run against a source checkout.

Both checkers are **opt-in**: no repository calls `style-lint.yml` yet — this
repository's CI runs `py-style check` directly instead. `py-style` is the
primary checker. `cpp-style` is **active but secondary** (2026-10-31 ruling,
superseding the 2026-10-30 freeze): the family writes Rust, and this checker
is the fallback layer for the native C/C++ pieces a service grows when it
needs a lower-level high-performance path — not a first-class investment
target, but no longer frozen either. It also checks **C** sources (`.c` is
scanned): the rules are lexical and apply to C as-is apart from C++-only
sugar. Adopting either is one `uses:` line on `style-lint.yml@<pin>` (the pin
policy is described in
[pinned reusable-workflow refs](../ci/workflows.md)) with
`tool: py-style` / `tool: cpp-style`.

Repos that adopt the conventions opt in with the reusable workflow
(sub-minute, stdlib-only, safe on hosted runners):

```yaml
jobs:
  py-style:
    uses: celestia-island/celestia-devtools/.github/workflows/style-lint.yml@v2026.10
    with:
      tool: py-style          # or cpp-style
      paths: .
      devtools-ref: v2026.10  # pin the runtime fetch with the workflow file
```

The Markdown tooling carries a style gate too: `format-markdown --check`
fails on box-drawing frame glyphs outside Mermaid and terminal-output fences,
so an ASCII frame diagram cannot enter the tree — structural diagrams are
fenced Mermaid blocks (see
[the diagram policy](../diagram-policy.md)). Directory trees and
console/terminal/text output depictions stay legal.
