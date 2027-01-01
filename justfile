# celestia-devtools — shared build/devtool scripts for celestia-island.
# This justfile self-hosts: it imports its own common.just to demonstrate
# the pattern that consumer repos follow.

set shell := ["bash", "-c"]
# Windows: PowerShell (the 5.1 floor ships with every Windows; pwsh 7 is
# NOT assumed). Linewise recipes must stay PS-5.1-safe: no `&&` chains,
# no `> /dev/null` (PowerShell would write a literal file), one command
# per line. No script-interpreter / [script] bodies — bash is banned.
set windows-shell := ["powershell.exe", "-NoLogo", "-NoProfile", "-Command", "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; $PSDefaultParameterValues['*:Encoding']='utf8';"]
set unstable
set lists

# Repo recipes may override the shared template's (imported above). The
# variables directive itself lives in common.just since #304 - one home, no
# re-set here: just rejects a directive set twice across the import.
set allow-duplicate-recipes

import "./src/celestia_devtools/common.just"

default:
    @just --list

# Optional: install the CLI entry point (pip install -e .) for convenience.
install:
    {{python_cmd}} -m pip install -e .

# Verify all modules import and CLI responds, then run pytest.
test:
    {{python_cmd}} -c "from celestia_devtools import devguard; from celestia_devtools.core import cli, logger, scheduler; from celestia_devtools.build import cache_guard, cross_deps, prefetch, gate, dispatch; from celestia_devtools.repo import locate, init, fetch_just; from celestia_devtools.doc import markdown; from celestia_devtools.doc.linter import fence, i18n, tabs, external; from celestia_devtools.lint import nav_lint, p0_gate, rules_lint; from celestia_devtools.vcs import upstream, worktree; from celestia_devtools.env import dev_watch, vite; from celestia_devtools.npm import release; from celestia_devtools.release import audit; print('imports ok')"
    {{ _devtools }} --help
    {{ _devtools }} --version
    {{ _devtools }} include-path
    {{ _devtools }} gate --list
    {{ _devtools }} p0-gate --list
    {{python_cmd}} -m pytest tests/ -v

# Lint with ruff, plus the self-test of every scanner this package ships.
lint:
    {{python_cmd}} -m ruff check src/ tests/
    @# This repository has no TypeScript of its own, so the escape-hatch gate can
    @# only be exercised through its controls here: the ten positive shapes, the
    @# false-positive corpus, the allowlist scoping and the known-positive file.
    {{python_cmd}} -m celestia_devtools type-escapes --selftest
    @# Native HTML5 control self-service gate: built-in controls cover native/wrapper
    @# markup, calls, comments, inventory, the hikari allowlist, and baseline ratchets.
    {{python_cmd}} -m celestia_devtools native-controls --selftest
    @# Same reason for the strictness probes: their controls build throwaway
    @# tsconfigs and fake checkers, so the policies stay honest without a node
    @# toolchain in this package's own CI.
    {{python_cmd}} -m celestia_devtools ts-policy --selftest
    {{python_cmd}} -m celestia_devtools ts-surface --selftest
    @# The domain-leak gate scans other checkouts, so its controls here are its own
    @# 34 assertions (patterns, hook modes, origin fallback, prune, detached-root
    @# fail-closed) over a throwaway workspace and a real git repository - no
    @# workspace needed.
    {{python_cmd}} -m celestia_devtools domain-leak --selftest
    @# This repository holds no Rust of its own, so the literal gate runs through its
    @# controls here: both defect classes, the legitimate multi-line shapes, the
    @# waiver anchor and the empty-scan refusal.
    {{python_cmd}} -m celestia_devtools string-lit-gate --selftest
    @# The JSX/Vue rendered-comment gate parses synthetic diffs only, so its
    @# controls here need neither a node toolchain nor a git checkout.
    {{python_cmd}} -m celestia_devtools.lint.jsx_text_gate
    @# release-audit's reconciliation is proven offline here: the command itself
    @# reads a git checkout and talks to npm/crates.io, neither of which a lint
    @# gate may depend on.
    {{python_cmd}} -m celestia_devtools release-audit --selftest

# Format Markdown + verify the bundled common.just is valid just syntax.
fmt:
    {{ _devtools }} format-markdown .
    just --evaluate _devtools

clean:
    {{python_cmd}} -c "import shutil, pathlib; targets = [pathlib.Path('build'), pathlib.Path('dist'), *pathlib.Path('.').glob('*.egg-info'), *pathlib.Path('src').glob('*.egg-info')]; [shutil.rmtree(p, ignore_errors=True) for p in targets]; [shutil.rmtree(p, ignore_errors=True) for p in pathlib.Path('.').rglob('__pycache__')]"
