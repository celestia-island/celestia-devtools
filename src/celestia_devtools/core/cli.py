# py-style-ok-file: no-dynamic-imports: the dispatcher is a deliberate lazy plugin loader
#
# This is the single documented exception to the static-import rule. Importing
# all ~60 command modules eagerly would make every CLI invocation pay their
# import cost, and several are POSIX-only (they fail at import time on Windows),
# so the module-level import_module(...) call below stays. The one function-scoped
# import (`include-path` -> repo.init) belongs to the same contract and carries a
# line-level exemption rather than widening this file's: that module drags in
# PyYAML through its template machinery, so a module-scope import made `--version`
# pay 42 ms for a command it never runs. Every other import here is static.
"""Unified CLI dispatch for celestia-devtools.

Usage::

    celestia-devtools <command> [args...]
    python -m celestia_devtools <command> [args...]

Commands (this list and the COMMANDS registry below are pinned against each
other by tests/test_cli.py::test_help_covers_the_registry — they drifted twice
before that guard existed, most recently 2026-10-31 with 16 commands missing
from this help)::

    cache-guard        Manage cargo target/ disk usage (hard floor + soft sweep)
    cargo-cache-guard  Alias of cache-guard kept for the standalone console script
    format-markdown    Format and lint Markdown files
    prefetch           Pre-stage cargo + node dependencies for offline builds
    check-cross-deps   Check/install cross-compilation prerequisites (zigbuild)
    npm-dist           Stage npx precompiled npm packages for a Rust binary
    preflight          Check that required dev tools are present (node/rust/...)
    wsl-ensure         Ensure a shared WSL2 dev distro exists (rust/just/docker)
    qemu-ensure        Install a zero-root QEMU for the host platform
    db                 Start/stop a shared temporary database (turso file, embedded pg)
    serve              Shared process-supervision (ProcessManager) for dev scripts
    daemon             Build/generate/start malkuth-supervised dev services
    locate             Locate a celestia-island crate checkout
    register-patches   Auto-register local repos as cargo [patch] entries
    link-npm-siblings  Symlink local @celestia-island sibling checkouts into node_modules
    init               Symlink common.just into a repo for justfile import
    include-path       Print the path to the bundled common.just
    fetch-just         Stage the bundled common.just into .just/ (just fetch core)
    commit-msg-lint    Validate commit messages against the org gitmoji convention
    version-string     Print the family version line `<base> <branch>:<hash7>`
    hook               Manage the celestia-devtools commit-msg hook lifecycle
    pr-merge           Validate subject and merge via gh pr merge
    pr-merge-gate      Pre-squash gate on the PR title, reviewed head and verify record (checks + guarded squash)
    pages              Build, verify and publish chest custom pages (build | verify | publish)
    provenance         Print which build each node's supervised services are running
    gh                 Transparent gh proxy — validates subject on pr merge, guards pr edit
                       --body-file, forwards everything else
    pr-edit            Guarded `gh pr edit --body-file`: mandatory --repo, a body file that
                       names <repo>-<pr>, and a readback assertion (marker / changed
                       body / unchanged title+head)
    git-sweep          Sweep local branches whose work already lives on the base branch
    upstream-sync      Fetch the 'upstream' remote (adds it from $UPSTREAM_URL)
    worktree-create    Create ../<repo>-<name> worktree + register cargo patches
    worktree-remove    Recycle one workspace worktree (<repo> <slug>) behind the ownership gates
    wt-cleanup         Reclaim stale worktrees after the ownership gates, with an audit trail
    toml-sort          Sort Cargo.toml [workspace.dependencies] entries
    nav-lint           Gate navigation call sites against poisoned/off-origin targets
    p0-gate            Fail a repo covered by an unresolved P0 finding (explicit ack to pass)
    domain-leak        Fail host-core code that names industry vocabulary (baseline in git)
    farm-check         Detect main-checkout node_modules links that point into a _worktree tree
    lint-comments      Fail behaviour claims in test-file comments that name no mutation
    test-boundary      Refuse a test-file deletion that eats a neighbouring it( block
    lint-pr-body       Fail quantities and behaviour claims in a PR body that name no source
    lint-artifact-drift  Fail a WIT contract that disagrees with its generated bindings
    derived-artifacts  Fail a committed snapshot whose sources changed without it (L14500)
    secret-leak-scan    Fail files that leak your own registered secrets (fingerprint table, no plaintext)
    rules-lint         Lint a split workspace-rules tree (core AGENTS.md + ledgers + skills)
    lint-separators    Lint/fix decorative separator patterns and merge-conflict markers
    string-lit-gate    Fail a Rust source whose runtime string carries a newline the
                       source never wrote (a real newline in a plain string literal,
                       or a trailing space/tab at end of line)
    native-controls    Fail native HTML5 date/time inputs and HkInput/HInput type passthrough
    type-escapes       Fail a tree that reintroduces TypeScript type escape hatches
                       (rulesets, profiles, counted-debt ratchet)
    ts-policy          Decide and enforce TypeScript strictness; audit which sources
                       never enter the compiler program and cost out flags
                       (check | probe | coverage | list)
    ts-surface         Audit a package's emitted type surface for escape hatches
                       (emit-scan), so a consumer-facing contract cannot go loose
    py-style           Check Python sources against the org's custom layout rules
                       (check | fix | list-rules)
    cpp-style          Check C and C++ sources against the org's custom layout
                       rules (check | list-rules)
    tool-audit         Report tracked .sh/.ps1 scripts and tracked .mjs/.cjs/.jsx/.js
                       module files that have no registered reason in
                       _ledger/tool-exemptions.md
    job-timeouts       Audit and bulk-fill timeout-minutes on GitHub Actions jobs
    ci-audit           Fail a workflow file GitHub would silently refuse to run
    ci-cache           Fail a self-hosted actions/cache step that costs more than it saves
    workflow-inputs    Fail a reusable-workflow call whose with: keys break the
                       callee's workflow_call.inputs contract (undeclared or
                       missing-required — the L157 silent startup-death shape)
    fleet-audit        Report canonical-caller adoption across the workspace's
                       git checkouts (init --check, applied to the fleet)
    trunk-protect      Apply the org trunk branch-protection profile to a repo's
                       default branch (idempotent; branches API resolves the branch)
    sign-agent         Keygen/sign/verify Ed25519 signatures for Layer-3 agents
    agent              Runtime-neutral confidence kit: brief, packet, doctor, handoff,
                       confidence, prompt, fleet
    gate               Run the local CI gate (modes + DAG ordering + job budget)
    verify-versions    Check cargo/npm/python version drift across a repository
    family-versions    Check that the shared family layers are consumed as one identity
    package-rules      Check that publishable Cargo package names are kebab-case and
                       that a lockfile resolves each package name from one source
                       (advisory by default; --strict exits 1)
    depspec-lint       Check dependency declarations against the 2026-11-09 two-form
                       ruling (npm ^major/^0.minor, Cargo single-segment, python ~= padded)
    dep-advisories     Warn about dependencies marked unmaintained (RUSTSEC-2026-0543:
                       chrono — migrate to jiff as soon as possible; advisory by default)
    same-day-pins      Fail when a same-day @celestia-island/* pickup in pnpm-lock.yaml
                       has no exact minimumReleaseAgeExclude pin (the release-age
                       gate refuses the whole install otherwise; L14394)
    protocol-bundle    Vendor the five org protocol docs from docs.celestia.world
                       into packages/webui/.generated/protocols as lazy assets
    build-dispatch     Run pre/dev/release build commands for _build-style recipes
    dev-watch          Supervise a command with malkuth file watching
    vite-build         One-shot production vite build
    vite-serve         Serve the built dist/ with python http.server
    vite-dev           Build → serve → watch src/ (malkuth) rebuild loop
    npm-release        Publish staged npm packages from ./dist
    publish-crates     Publish workspace crates to crates.io with exit-code triage
    release-notes      Generate categorized GitHub release notes from squash PR subjects
    release-audit      Reconcile a repository's release tags against its npm/crates
                       registries: a published version without its tag (or the
                       reverse) is drift; burned patch numbers only warn
    mock-start         Start the per-repo mock server stack
    mock-stop          Stop the per-repo mock server stack
    mock-status        Report the per-repo mock server stack state
    registry           Print the mock-service registry as JSON
    deploy             Production-target lifecycle (doctor is live; later stages
                       stop loudly until their slices land)
    e2e-sandbox        Run e2e/browser jobs in an isolated, always-cleaned TMPDIR
                       sandbox; sweep stale sandbox dirs and orphan chromium
                       profiles from /tmp (run | sweep | sweep-tmp)
    devenv             Dev-mode gateway environment: compute the DEBUG_* (and
                       per-repo) gateway variables for a run profile
                       (native | daemon | mock) and launch commands with them
                       injected (print | run)
    ports              Per-app port allocation for tauri dev stacks: unique
                       vite/CDP ports per app so two debug shells never
                       cross-wire (acquire | env | list | release)
    mobile             Unified mobile-build facility: ASCII path infra
                       (NDK-safe CARGO_TARGET_DIR), toolchain doctor with
                       the tauri-cli NDK newest-wins trap check, and
                       per-app build adapters (wowsp-android wraps its
                       justfile; chest lanes experimental).
    app-drive          Drive a Tauri desktop debug build over WebView2 CDP:
                       identity-verified close plus launch/status/eval/shot/
                       click/wait/watch; one ASCII JSON envelope protocol,
                       CDP-only scope, Windows-first with an attach fallback
                       for Chromium/Edge on Linux and macOS
    brand-stamp        Wire the family icon into a Rust project's Windows
                       build (build.rs + winresource + icon asset; idempotent)
    brand-logos        Resolve the family's project logos at build time (sibling
                       celestia-island.github.io checkout first, network second,
                       fail-closed on a non-WebP body) and lock what was
                       embedded so the shipped artifact never asks again
                       (fetch | verify; exit 0 ok, 1 any slug failed,
                       2 usage, 3 internal)
    dependency-radar   Detect dependency drift on the watch-list repos and
                       report it on the rolling "Dependency radar" issue
                       (actions/cargo/npm probes; report, never propose)
    judge-fleet        Read-only judgement of a malkuth MCP fleet: samples the
                       status/logs/probe read tools over N ticks and reports
                       mechanical verdicts with evidence. Never acts; the
                       `judge-fleet act` subcommand is the separate executor
                       (one approved action from a handoff bundle), with a
                       `--supervise` demo switch that brings its own fleet
    oauth-test-op      Run a TEST OAuth 2.0 provider (PKCE S256, in-memory
                       codes/tokens, users from a JSON file) as an integration
                       fixture for any repo's OAuth client; never an identity
                       plane
    gateway-catalog    Register a release in the gateway's artifact catalog
                       without a browser session (register | list): upsert, then
                       verify the readback and that the public URL answers 200

Each command has its own argparse interface; this dispatcher simply forwards
``argv`` so the individual ``main()`` entry points stay self-contained and
usable as standalone scripts.
"""

from __future__ import annotations
import sys
from importlib import import_module
from typing import Sequence
from celestia_devtools import __version__

# The registry is pinned from both directions in tests/test_cli.py: the explicit
# literal set there guards removals, the console-script cross-check guards
# omissions (four tools shipped unreachable until 2026-09-20), and the
# help-coverage test keeps this map and the docstring above in lockstep.
# Grouped by module domain; `cargo-cache-guard` is the standalone console-script
# spelling of `cache-guard`, and the mock group dispatches on sys.argv[0]
# inside core.mock.
COMMANDS: dict[str, str] = {"native-controls": "celestia_devtools.lint.native_controls", "provenance": "celestia_devtools.deploy.provenance", "cache-guard": "celestia_devtools.build.cache_guard", "format-markdown": "celestia_devtools.doc.markdown", "prefetch": "celestia_devtools.build.prefetch", "check-cross-deps": "celestia_devtools.build.cross_deps", "npm-dist": "celestia_devtools.npm.dist", "preflight": "celestia_devtools.env.preflight", "wsl-ensure": "celestia_devtools.env.wsl", "qemu-ensure": "celestia_devtools.env.qemu", "db": "celestia_devtools.env.db", "serve": "celestia_devtools.env.serve", "locate": "celestia_devtools.repo.locate", "register-patches": "celestia_devtools.repo.register_patches", "link-npm-siblings": "celestia_devtools.npm.link_siblings", "init": "celestia_devtools.repo.init", "commit-msg-lint": "celestia_devtools.vcs.commit_msg", "version-string": "celestia_devtools.vcs.version_string", "hook": "celestia_devtools.vcs.hook", "pr-merge": "celestia_devtools.vcs.pr_merge", "pr-merge-gate": "celestia_devtools.vcs.pr_gate", "pages": "celestia_devtools.pages.cli", "git-sweep": "celestia_devtools.vcs.branch_sweep", "nav-lint": "celestia_devtools.lint.nav_lint", "p0-gate": "celestia_devtools.lint.p0_gate", "domain-leak": "celestia_devtools.lint.domain_leak", "farm-check": "celestia_devtools.lint.farm_check", "secret-leak-scan": "celestia_devtools.lint.secret_leak_scan", "lint-comments": "celestia_devtools.lint.comment_gate", "test-boundary": "celestia_devtools.lint.test_boundary", "lint-pr-body": "celestia_devtools.lint.body_gate", "lint-artifact-drift": "celestia_devtools.lint.artifact_drift", "rules-lint": "celestia_devtools.lint.rules_lint", "package-rules": "celestia_devtools.lint.package_rules", "depspec-lint": "celestia_devtools.lint.depspec", "dep-advisories": "celestia_devtools.lint.dep_advisories", "same-day-pins": "celestia_devtools.lint.same_day_pins", "derived-artifacts": "celestia_devtools.lint.derived_artifacts", "py-style": "celestia_devtools.lint.py_style", "cpp-style": "celestia_devtools.lint.cpp_style", "gh": "celestia_devtools.vcs.gh", "pr-edit": "celestia_devtools.vcs.pr_edit", "publish-crates": "celestia_devtools.publish.crates", "release-notes": "celestia_devtools.publish.release_notes", "release-audit": "celestia_devtools.release.audit", "toml-sort": "celestia_devtools.repo.toml_sort", "daemon": "celestia_devtools.env.daemon", "deploy": "celestia_devtools.deploy.cli", "mock-start": "celestia_devtools.core.mock", "mock-stop": "celestia_devtools.core.mock", "mock-status": "celestia_devtools.core.mock", "registry": "celestia_devtools.core.mock", "sign-agent": "celestia_devtools.agent.sign", "agent": "celestia_devtools.agent.kit", "gate": "celestia_devtools.build.gate", "verify-versions": "celestia_devtools.repo.verify_versions", "family-versions": "celestia_devtools.repo.family_versions", "protocol-bundle": "celestia_devtools.doc.protocol_bundle", "fetch-just": "celestia_devtools.repo.fetch_just", "build-dispatch": "celestia_devtools.build.dispatch", "upstream-sync": "celestia_devtools.vcs.upstream", "worktree-create": "celestia_devtools.vcs.worktree", "worktree-remove": "celestia_devtools.vcs.worktree", "wt-cleanup": "celestia_devtools.vcs.wt_cleanup", "dev-watch": "celestia_devtools.env.dev_watch", "vite-build": "celestia_devtools.env.vite", "vite-serve": "celestia_devtools.env.vite", "vite-dev": "celestia_devtools.env.vite", "npm-release": "celestia_devtools.npm.release", "cargo-cache-guard": "celestia_devtools.build.cache_guard", "lint-separators": "celestia_devtools.lint.separator_lint", "string-lit-gate": "celestia_devtools.lint.string_lit_gate", "type-escapes": "celestia_devtools.lint.type_escapes", "ts-policy": "celestia_devtools.lint.ts_policy", "ts-surface": "celestia_devtools.lint.ts_surface", "job-timeouts": "celestia_devtools.ci.job_timeouts", "tool-audit": "celestia_devtools.lint.tool_audit", "fleet-audit": "celestia_devtools.repo.fleet_audit", "trunk-protect": "celestia_devtools.repo.trunk_protect", "ci-audit": "celestia_devtools.ci.workflow_audit", "ci-cache": "celestia_devtools.ci.cache_policy", "workflow-inputs": "celestia_devtools.lint.workflow_inputs", "e2e-sandbox": "celestia_devtools.env.e2e_sandbox", "devenv": "celestia_devtools.env.devenv", "ports": "celestia_devtools.env.ports", "app-drive": "celestia_devtools.env.app_drive", "brand-stamp": "celestia_devtools.brand.stamp", "brand-logos": "celestia_devtools.brand.logos", "mobile": "celestia_devtools.mobile.cli", "dependency-radar": "celestia_devtools.radar.radar", "judge-fleet": "celestia_devtools.judge.cli", "oauth-test-op": "celestia_devtools.identity.oauth_test_op", "gateway-catalog": "celestia_devtools.identity.gateway_catalog"}

def _print_help(file = None) -> None:
    print(__doc__, file = file or sys.stdout)

def _utf8_stdio() -> None:
    """Make stdout/stderr UTF-8 regardless of the console's code page.

    On a Chinese Windows console (GBK) a single emoji or a non-GBK code point
    in a printed line raised UnicodeEncodeError and killed the command
    mid-report: `pr-merge-gate` printed "⏭️ artifact-drift: no WIT …" and
    died before printing the refusals that followed it. `radar.py` already
    reconfigured its own streams; the shared entry point now does it for every
    command. `errors="replace"` keeps a report readable when a path cannot be
    encoded instead of aborting it.
    """

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)

        if reconfigure is not None:
            try:
                reconfigure(encoding = "utf-8", errors = "replace")
            except (ValueError, OSError):  # a replaced stream without a codec
                pass

def main(argv: Sequence[str] | None = None) -> int:
    _utf8_stdio()
    args = list(argv if argv is not None else sys.argv[1:])

    if not args or (args[0] in ("-h", "--help", "help")):
        _print_help()
        return 0

    cmd, rest = args[0], args[1:]

    if cmd in ("-V", "--version"):
        print(f"celestia-devtools {__version__}")
        return 0

    if cmd == "include-path":
        # Imported here, not at module scope: `repo.init` pulls in PyYAML through
        # its template machinery, which made every invocation (including
        # `--version`) pay 42 ms for a command that is not being run.
        # py-style-ok: no-block-imports: the lazy-dispatch contract, see the file header
        from celestia_devtools.repo.init import common_just_path
        print(common_just_path())
        return 0

    module_path = COMMANDS.get(cmd)

    if module_path is None:
        print(f"error: unknown command '{cmd}'", file = sys.stderr)
        _print_help(file = sys.stderr)
        return 2

    mod = import_module(module_path)
    entry = getattr(mod, "main", None)

    if not callable(entry):
        print(f"error: module '{cmd}' has no main()", file = sys.stderr)
        return 2

    sys.argv = [cmd, *rest]
    return int(entry() or 0)

if __name__ == "__main__":
    # Without this guard `python3 -m celestia_devtools.core.cli …` imports the
    # module, exits 0, and does nothing — the silent no-op that made chest's
    # protocols codegen step produce nothing while staying green
    # (see chest #1028 and the known-env-issues ledger).
    sys.exit(main())
