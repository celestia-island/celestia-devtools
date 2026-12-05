<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">celestia-devtools</h1>

<p align="center"><strong>Mechanical discipline for developing the Celestia fleet with many concurrent AI agents</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](./LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)
[![Docs](https://img.shields.io/badge/docs-dev.docs.celestia.world-blue)](https://dev.docs.celestia.world)

</div>

<div align="center">

**English** ·
[简体中文](./docs/zh-Hans/README.md) ·
[繁體中文](./docs/zh-Hant/README.md) ·
[日本語](./docs/ja/README.md) ·
[한국어](./docs/ko/README.md) ·
[Français](./docs/fr/README.md) ·
[Español](./docs/es/README.md) ·
[Русский](./docs/ru/README.md) ·
[العربية](./docs/ar/README.md)

</div>

## What this is

`celestia-devtools` is the shared build and devtool toolkit of the celestia-island
fleet — and, more importantly, its **discipline layer**. The fleet is developed
by many AI agent sessions running concurrently on shared machines, and most
failures in that world are concurrency failures: two debug builds fighting over
one CDP port, an agent merging a PR with the wrong subject, a session overwriting
another lane's PR body, a "verify" check passing vacuously against half the
fleet. Humans cannot babysit that; the rules therefore ship as **tools** — git
hooks, local gates, auditors, identity-verified process contracts.

It is consumed via justfile by `entelecheia`, `shittim-chest`, `evernight`, and
the rest of the family, and it works in two operating contexts:

| Edition | Who enforces the discipline | Documentation |
| --- | --- | --- |
| **Generic harness edition** | The toolkit itself — plus the agent's own discipline. Nothing is free: install the hooks, run the gates. | [Generic harness getting started](./docs/en/getting-started/harness-edition.md) |
| **Entelecheia edition** | The platform runtime already provides container isolation, resource limits, safety depth and audited self-iteration; the toolkit covers what a repo must still answer for. | [Entelecheia getting started](./docs/en/getting-started/entelecheia-edition.md) |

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

## Documentation

The full documentation site is **[dev.docs.celestia.world](https://dev.docs.celestia.world)**,
built with [lagrange](https://github.com/celestia-island/lagrange) from
[`docs/`](./docs/). The same tree is readable here on GitHub:

- **[Why](./docs/en/why/agents-at-scale.md)** — the concurrency failure modes behind every gate, with the real incidents.
- **[Getting started](./docs/en/getting-started/quickstart.md)** — install, `init`, hooks, first gate; one page per edition.
- **[Guides](./docs/en/guides/justfile.md)** — shared justfile recipes, dev gateway environments, per-app ports, desktop app driving, disposable e2e sandboxes.
- **[Discipline](./docs/en/discipline/commit-governance.md)** — commit governance, the local gate, style checkers, and the content gates (string literals, P0 ledger, domain leaks, TypeScript escapes).
- **[CI](./docs/en/ci/workflows.md)** — reusable workflows, supply-chain pins, fleet audits.
- **[Operations](./docs/en/operations/judge-fleet.md)** — fleet judgement, release notes, brand logos, production deploy.
- **[CLI reference](./docs/en/reference/cli.md)** — every command in one table.
- **[Agent workflow convention](./docs/en/guides/agent-workflow.md)** — the org-wide rules every downstream `AGENTS.md` cites.

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md). Security policy: [SECURITY.md](./SECURITY.md).

## License

Licensed under the [Synthetic Source License (SySL), Version 1.0](./LICENSE).
