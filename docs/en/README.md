<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>Mechanical discipline for developing the Celestia fleet with many concurrent AI agents</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](../../LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)

</div>

`celestia-devtools` is the shared build and devtool toolkit of the celestia-island
fleet — and, more importantly, its **discipline layer**. The fleet is developed
by many AI agent sessions running concurrently on shared machines, and most
failures in that world are concurrency failures: two debug builds fighting over
one CDP port, an agent merging a PR with the wrong subject, a session overwriting
another lane's PR body, a "verify" check passing vacuously against half the
fleet. Humans cannot babysit that; the rules therefore ship as **tools** — git
hooks, local gates, auditors, identity-verified process contracts — so a rule
nobody can run is never mistaken for a rule that exists.

It is consumed via justfile by `entelecheia`, `shittim-chest`, `evernight`, and
the rest of the family, and it works in two operating contexts:

| Edition | Who enforces the discipline | Start here |
| --- | --- | --- |
| **Generic harness edition** | The toolkit itself — plus the agent's own discipline. Nothing is free: install the hooks, run the gates. | [Getting started (generic harness)](./getting-started/harness-edition.md) |
| **Entelecheia edition** | The platform runtime already provides container isolation, resource limits, safety depth and audited self-iteration; the toolkit covers what a repo must still answer for. | [Getting started (entelecheia)](./getting-started/entelecheia-edition.md) |

> Still in development; commands and recipes may change in the future.

## Quick start

```bash
# Install (editable, for development)
pip install -e .

# Or install from git
pip install git+https://github.com/celestia-island/celestia-devtools.git

# Stage shared justfile recipes + install the commit-msg hook
celestia-devtools init

# Reproduce the CI checklist locally, in one command
celestia-devtools gate
```

The full walkthrough lives at [Quick start](./getting-started/quickstart.md);
every command is catalogued in the [CLI reference](./reference/cli.md).

## How the docs are organized

- **[Why](./why/agents-at-scale.md)** — the concurrency failure modes that shaped every gate, with the real incidents behind them.
- **[Getting started](./getting-started/quickstart.md)** — install, `init`, hooks, first gate; one page per edition.
- **[Guides](./guides/justfile.md)** — the daily surface: shared justfile recipes, dev gateway environments, per-app port allocation, desktop app driving, disposable e2e sandboxes.
- **[Discipline](./discipline/commit-governance.md)** — the enforcement layer: commit governance, the local gate, style checkers, and the content gates (string literals, P0 ledger, domain leaks, TypeScript escapes).
- **[CI](./ci/workflows.md)** — reusable workflows, supply-chain pins, and fleet audits.
- **[Operations](./operations/judge-fleet.md)** — fleet judgement, release notes, brand logos, production deploy.
- **[Reference](./reference/cli.md)** — every command in one table.

## Languages

**English** is the canonical documentation. Translated landing summaries
exist for 简体中文, 繁體中文, 日本語, 한국어, Français, Español,
Русский and العربية — pick a language with the control in the site header
(the English tree has the full depth). Translations are summaries: they say
so explicitly, and depth lives here.

## License

Licensed under the [Synthetic Source License (SySL), Version 1.0](../../LICENSE).
