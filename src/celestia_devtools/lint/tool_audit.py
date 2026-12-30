#!/usr/bin/env python3
"""Audit tracked tool scripts and JS-family module sources against the ledger.

*Why this exists:* two workspace rules share one ledger and had two different
enforcement stories. AGENTS §7 requires every ``.sh`` / ``.ps1`` tool script to
be Python 3 unless a platform need is registered in
``_ledger/tool-exemptions.md``; nothing read that ledger, so the rule was prose
only and unregistered scripts accumulated (the 2026-10-25 structural audit found
22+ of them). The second rule — the 2026-12-16 ruling that a source tree carries
no ``.mjs`` / ``.js``: ``.mjs`` is never used, ``.js`` is only a build output,
and scripts are Python 3 or TypeScript — was enforced by review only, and a
review is not a gate.

*The three rules (the rule id is what a report line is keyed on):*

``script-source``
    A tracked ``.sh`` / ``.ps1`` file needs a reason in ``[exempt]`` (a path;
    ``fnmatch`` globs allowed) or its repository in ``[exempt_repos]``.
    Unchanged since the first version.

``mjs-source``
    A tracked ``.mjs`` / ``.cjs`` / ``.jsx`` file is ALWAYS a violation unless
    ``[module_baseline]`` lists it verbatim. There is no artifact escape for
    these: the ruling bans them outright, so the ``artifact`` classification on
    such a key is a LEDGER ERROR rather than a way through. The baseline is
    temporary — it lets the gate land green while the per-repository migration
    waves are in flight — and every run prints the entries still in it.
    ``.jsx`` joins on the 2026-12-22 ruling: JSX source files are banned
    outright and family frontends are TypeScript only — a tracked ``.jsx`` is
    a violation, never a build output, and registrable only as
    ``source-pending`` (owed the migration decision, never an ``artifact``).

``js-source``
    A tracked ``.js`` file is a violation unless ``[module_baseline]`` lists it
    with a classification. ``source-pending`` means hand-written source, or not
    yet classified and therefore owed a migration decision, and the report
    counts those per repository so a sweep can be tracked against them.
    ``artifact`` means committed build output, which is a claim that needs its
    generator and a drift test (the ruling admits a committed generated file
    only with both), so the tag is never the default.

*The ignore set is not a second policy.* Build output, dependencies and VCS
internals are pruned with the same directory set ``cpp-style`` prunes
(:data:`celestia_devtools.lint.cpp_style.DEFAULT_SKIP_DIRS`, imported rather
than copied), matched as path COMPONENTS: ``node_modules/``, ``dist/``,
``target/``, ``generated/``, ``vendor/``, ``build/`` and friends. That set is the
recorded TRUST BOUNDARY for two file kinds only — the script rules and
``js-source`` — and it is applied uniformly: a tracked script under
``dist/`` is pruned exactly like a tracked ``.js`` there, and the ``_tools/`` /
``_hooks/`` walk prunes both kinds. ``.mjs`` / ``.cjs`` / ``.jsx`` are NEVER pruned — they
are never build output — so a ``mod.mjs`` under ``dist/`` is still an
``mjs-source`` finding. Pruned `.js` files are counted as ``skipped`` so a run
over a pruned tree cannot read as no sources at all.

*Suffix selection is case-insensitive.* A tracked ``U.SH``, ``Rogue.MJS`` or
``Tool.JS`` is judged by the same rule as its lowercase spelling (the rule is
about the FILE KIND). ``[exempt]`` patterns, however, are matched with
:func:`fnmatch.fnmatchcase` and stay case-sensitive: an accepted uppercase
script needs its own pattern (``"*.PS1"``), because ``"*.ps1"`` does not match
``X.PS1``.

*Only TRACKED files are judged in a checkout* (``git ls-files``), so untracked
build output there is invisible by construction. ``_tools/`` and ``_hooks/``
are not checkouts and are read from the filesystem — regular files only, so a
dangling symlink is skipped.

*Baseline keys are exact paths, never globs.* ``[exempt]`` matches with
``fnmatch``; ``[module_baseline]`` deliberately does not, because a glob would
silently absorb the next new ``.mjs`` in the same directory, which is exactly
what the ban exists to stop. ``--selftest`` pins that negative control.

*Ledger:* the machine-readable block between ``<!-- tool-audit:begin -->`` and
``<!-- tool-audit:end -->``, holding one TOML fence::

    [exempt]
    "_hooks/pre-commit" = "git hook"
    "*.ps1" = "Windows-only platform scripts"

    [exempt_repos]
    kei = "frozen repository"

    [module_baseline]
    "hikari/scripts/oracle.mjs" = { classification = "source-pending", reason = "migration wave" }

``[exempt]`` keys are workspace-relative paths matched with
:func:`fnmatch.fnmatchcase` (``*`` also crosses ``/``) and every reason must be
non-empty. ``[exempt_repos]`` exempts every SCRIPT in a repository by name, and
deliberately does NOT reach module files: a frozen repository keeps its shell
scripts (a maintenance-wave debt that a blanket entry can carry) but the ruling
gives `.mjs`/`.cjs`/`.jsx` no such blanket, so those files stay individually named in
the baseline — which is what keeps that list complete and shrinkable. Every
``[module_baseline]`` entry needs a ``classification`` (``artifact`` or
``source-pending``) and a non-empty ``reason``, its key must name a ``.mjs`` /
``.cjs`` / ``.jsx`` / ``.js`` file, and a ``.mjs`` / ``.cjs`` / ``.jsx`` key may
only be ``source-pending``.

*Scan:* every immediate child of the workspace that is a git checkout is asked
for its tracked files (``git ls-files``). The workspace-level ``_tools/`` and
``_hooks/`` directories are scanned from the filesystem (they are not part of a
checkout), which is where the policy's own shims live. That walk descends every
directory and applies the never-source set per FILE, so a ``.mjs`` inside
``node_modules/`` or ``dist/`` is not hidden by a directory prune. An
extensionless script (for example the office-render entry point) is out of
scope by policy.

*Exit codes:* ``0`` clean (or ``--warn-only``), ``1`` unregistered scripts or
module files, ``2`` usage / ledger / scan error. The gate is fail-closed: a
missing ledger, an unparsable machine block, a block that declares no entries
in any of ``[exempt]``, ``[exempt_repos]`` or ``[module_baseline]``, an
unclassifiable baseline entry, and a workspace with no git checkout all exit
``2`` rather than passing (a ``[module_baseline]``-only block is legal).

Usage::

    celestia-devtools tool-audit
    celestia-devtools tool-audit /mnt/codespace --json
    celestia-devtools tool-audit --warn-only
    celestia-devtools tool-audit --selftest
"""

from __future__ import annotations
import argparse
import contextlib
import fnmatch
import json
import io
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Sequence, Tuple
from celestia_devtools.core import envelope
from celestia_devtools.lint.cpp_style import DEFAULT_SKIP_DIRS as NEVER_SOURCE_DIRS

try:  # Python 3.11+
    import tomllib as _toml
except ImportError:  # Python 3.9/3.10
    try:
        import tomli as _toml
    except ImportError:  # pragma: no cover - no TOML parser available
        _toml = None

BEGIN_MARKER = "<!-- tool-audit:begin -->"
END_MARKER = "<!-- tool-audit:end -->"
SCRIPT_SUFFIXES = (".sh", ".ps1")
MODULE_SUFFIXES = (".mjs", ".cjs", ".jsx", ".js")
# `.jsx` joins the banned set (2026-12-22 ruling): JSX source files are
# banned outright — family frontends are TypeScript only (browser frontends
# are Vue via `.tsx`; no React), so a tracked `.jsx` is always a violation,
# never a build output, and registrable only as `source-pending`.
BANNED_MODULE_SUFFIXES = (".mjs", ".cjs", ".jsx")
BASELINE_CLASSIFICATIONS = ("artifact", "source-pending")
RULE_SCRIPT = "script-source"
RULE_MJS = "mjs-source"
RULE_JS = "js-source"
LEDGER_RELATIVE = Path("_ledger") / "tool-exemptions.md"
WORKSPACE_SCRIPT_ROOTS = ("_tools", "_hooks")

class tool_audit_error(Exception):
    """A ledger or scan problem that must fail the gate closed."""

@dataclass(frozen = True)
class baseline_entry:
    """One registered ``.mjs`` / ``.cjs`` / ``.jsx`` / ``.js`` file and why it is still tracked."""

    path: str
    repo: str
    rule: str
    classification: str
    reason: str

    def to_dict(self) -> dict:
        return {"path": self.path, "repo": self.repo, "rule": self.rule, "classification": self.classification, "reason": self.reason}

@dataclass(frozen = True)
class ledger_book:
    """The three tables this gate reads out of the ledger TOML fence."""

    exempt: Dict[str, str]
    exempt_repos: Dict[str, str]
    baseline: Dict[str, baseline_entry]

@dataclass
class finding:
    path: str
    repo: str
    kind: str
    rule: str

    def to_dict(self) -> dict:
        return {"path": self.path, "repo": self.repo, "kind": self.kind, "rule": self.rule}

@dataclass
class report:
    workspace: str
    ledger: str
    repositories: int = 0
    checked: int = 0
    exempted: int = 0
    baselined: int = 0
    skipped: int = 0
    script_files: int = 0
    module_files: int = 0
    findings: List[finding] = field(default_factory = list)
    baseline: List[baseline_entry] = field(default_factory = list)
    baseline_stale: List[baseline_entry] = field(default_factory = list)
    baseline_pruned: List[baseline_entry] = field(default_factory = list)
    errors: List[str] = field(default_factory = list)

    @property
    def ok(self) -> bool:
        return not self.findings and not self.errors

    def source_pending_by_repo(self) -> Dict[str, int]:
        """Per-repository count of source-pending entries still registered."""
        counts: Dict[str, int] = {}

        for entry in self.baseline:
            if entry.classification != "source-pending":
                continue

            counts[entry.repo] = counts.get(entry.repo, 0) + 1

        return counts

    def to_dict(self) -> dict:
        return {"workspace": self.workspace, "ledger": self.ledger, "repositories": self.repositories, "checked": self.checked, "exempted": self.exempted, "baselined": self.baselined, "skipped": self.skipped, "script_files": self.script_files, "module_files": self.module_files, "findings": [item.to_dict() for item in self.findings], "baseline": [entry.to_dict() for entry in self.baseline], "baseline_stale": [entry.to_dict() for entry in self.baseline_stale], "baseline_pruned": [entry.to_dict() for entry in self.baseline_pruned], "source_pending_by_repo": self.source_pending_by_repo(), "errors": list(self.errors), "ok": self.ok}

def ledger_path_for(workspace: Path, override: str | None = None) -> Path:
    """Resolve the ledger: explicit override, then ``<workspace>/_ledger/...``."""

    if override:
        return Path(override).absolute()

    return (workspace / LEDGER_RELATIVE).absolute()

def load_ledger(path: Path) -> ledger_book:
    """Parse ``[exempt]`` / ``[exempt_repos]`` / ``[module_baseline]`` from the fence."""

    if not path.is_file():
        raise tool_audit_error("tool-exemptions ledger not found at %s (pass --ledger)" % path)

    text = path.read_bytes().decode("utf-8", errors = "replace")
    start = text.find(BEGIN_MARKER)
    end = text.find(END_MARKER)

    if (start < 0) or (end < 0) or (end <= start):
        raise tool_audit_error("ledger has no %s ... %s block" % (BEGIN_MARKER, END_MARKER))

    block = text[start + len(BEGIN_MARKER):end]
    toml_text = _extract_toml_fence(block)

    if _toml is None:
        raise tool_audit_error("no TOML parser available (python < 3.11 without tomli)")

    try:
        data = _toml.loads(toml_text)
    except Exception as exc:
        raise tool_audit_error("ledger machine block is not valid TOML: %s: %s" % (type(exc).__name__, exc)) from exc

    exempt = _validate_table(data, "exempt")
    exempt_repos = _validate_table(data, "exempt_repos")
    baseline = _validate_baseline(data)

    if not exempt and not exempt_repos and not baseline:
        raise tool_audit_error("ledger machine block declares nothing: [exempt], [exempt_repos] and [module_baseline] all have zero entries (a module_baseline-only block is legal; the refusal is the all-empty case)")

    return ledger_book(exempt = exempt, exempt_repos = exempt_repos, baseline = baseline)

def _extract_toml_fence(block: str) -> str:
    """Return the text of the first fenced code block."""
    lines = block.splitlines()
    fence_start = None

    for index, line in enumerate(lines):
        if line.strip().startswith("```"):
            fence_start = index
            break

    if fence_start is None:
        raise tool_audit_error("ledger machine block has no fenced TOML block")

    collected: List[str] = []

    for line in lines[fence_start + 1:]:
        if line.strip().startswith("```"):
            return "\n".join(collected)

        collected.append(line)

    raise tool_audit_error("ledger machine block fence is not closed")

def _validate_table(data: dict, key: str) -> dict:
    table = data.get(key, {})

    if table is None:
        return {}

    if not isinstance(table, dict):
        raise tool_audit_error("ledger [%s] must be a table" % key)

    for entry_key, reason in table.items():
        if not isinstance(reason, str) or not reason.strip():
            raise tool_audit_error("ledger [%s] entry %r has no reason" % (key, entry_key))

        if (key == "exempt") and entry_key.lower().endswith(MODULE_SUFFIXES):
            raise tool_audit_error("ledger [exempt] entry %r names a module file; .mjs/.cjs/.jsx/.js files are registered in [module_baseline] with a classification, never in [exempt]" % entry_key)

    return table

def _validate_baseline(data: dict) -> Dict[str, baseline_entry]:
    """Validate ``[module_baseline]``: a classification and a reason per exact path."""
    table = data.get("module_baseline", {})

    if table is None:
        return {}

    if not isinstance(table, dict):
        raise tool_audit_error("ledger [module_baseline] must be a table of exact paths")

    entries: Dict[str, baseline_entry] = {}

    for key, value in table.items():
        if not isinstance(value, dict):
            raise tool_audit_error("ledger [module_baseline] entry %r must be an inline table with classification and reason" % key)

        unknown = sorted(set(value) - {"classification", "reason"})

        if unknown:
            raise tool_audit_error("ledger [module_baseline] entry %r has unknown key(s) %s (only classification and reason are read)" % (key, ", ".join(unknown)))

        if not key.lower().endswith(MODULE_SUFFIXES):
            raise tool_audit_error("ledger [module_baseline] entry %r does not name a .mjs/.cjs/.jsx/.js file; the baseline only registers module files" % key)

        classification = value.get("classification")

        if classification not in BASELINE_CLASSIFICATIONS:
            raise tool_audit_error("ledger [module_baseline] entry %r needs classification = artifact or source-pending (got %r)" % (key, classification))

        if (classification != "source-pending") and key.lower().endswith(BANNED_MODULE_SUFFIXES):
            raise tool_audit_error("ledger [module_baseline] entry %r is a .mjs/.cjs/.jsx file, which is never a build output; classify it source-pending and migrate it to TypeScript or Python" % key)

        reason = value.get("reason")

        if not isinstance(reason, str) or not reason.strip():
            raise tool_audit_error("ledger [module_baseline] entry %r has no reason" % key)

        entries[key] = baseline_entry(path = key, repo = key.split("/")[0], rule = module_rule(key), classification = classification, reason = reason)

    return entries

def module_rule(relative_path: str) -> str:
    """The rule id one tracked module file is judged by (``mjs-source`` / ``js-source``).

    Suffix comparison is case-insensitive: the rule is about the FILE KIND a
    `.JS` / `.MJS` is, and a tracked uppercase spelling would otherwise be
    silently invisible to every rule.
    """

    if relative_path.lower().endswith(BANNED_MODULE_SUFFIXES):
        return RULE_MJS

    return RULE_JS

def module_is_pruned(inside: str) -> bool:
    """True when a path sits under a never-source directory.

    *inside* is the path below the repository (or ``_tools`` / ``_hooks``)
    root; it is matched by path COMPONENT so ``dist/app.js`` is pruned while
    ``distro/app.js`` is not. Callers apply this to ``.js`` and the script
    rules ONLY: ``.mjs`` / ``.cjs`` / ``.jsx`` are never build output and are
    never pruned (see ``mjs-source``).
    """
    return any(part in NEVER_SOURCE_DIRS for part in inside.split("/")[:-1])

def discover_repositories(workspace: Path) -> List[Path]:
    """Immediate git checkouts under *workspace* (``_``-prefixed dirs skipped)."""
    repositories: List[Path] = []

    for child in sorted(workspace.iterdir(), key = lambda item: item.name):
        if child.name.startswith("_"):
            continue

        try:
            is_git = child.is_dir() and (child / ".git").exists()
        except OSError:
            continue

        if is_git:
            repositories.append(child)

    return repositories

def tracked_files(repo: Path, suffixes: Sequence[str]) -> List[str]:
    """Tracked paths in *repo* ending with one of *suffixes* (raises when git fails)."""

    try:
        result = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output = True, timeout = 120)
    except subprocess.TimeoutExpired as exc:
        raise tool_audit_error("git ls-files timed out in %s" % repo) from exc

    if result.returncode != 0:
        raise tool_audit_error("git ls-files failed in %s: %s" % (repo, result.stderr.decode("utf-8", errors = "replace").strip()))

    found: List[str] = []
    lowered = tuple(suffix.lower() for suffix in suffixes)

    for raw in result.stdout.decode("utf-8", errors = "replace").split("\0"):
        if raw and raw.lower().endswith(lowered):
            found.append(raw)

    return sorted(found)

def workspace_files(workspace: Path) -> List[Tuple[str, str, str]]:
    """``(label, workspace path, root-relative path)`` under the workspace roots.

    ``_tools/`` and ``_hooks/`` are not checkouts, so ``git ls-files`` cannot
    see them; the policy still applies to their files (the ledger's own
    ``_tools/*.sh`` rows are the evidence). The walk descends every directory
    and the never-source set is applied per FILE by the caller: a directory
    prune here would hide a ``.mjs`` under ``node_modules/`` or ``dist/``, and
    those are never build output.
    """
    found: List[Tuple[str, str, str]] = []
    suffixes = SCRIPT_SUFFIXES + MODULE_SUFFIXES

    for label in WORKSPACE_SCRIPT_ROOTS:
        root = workspace / label

        if not root.is_dir():
            continue

        for current, directories, filenames in os.walk(root):
            directories[:] = sorted(directories)

            for name in sorted(filenames):
                if not name.lower().endswith(suffixes):
                    continue

                path = Path(current) / name

                if not path.is_file():
                    # A dangling symlink (or any non-regular entry) is not a
                    # script: the filesystem walk only judges real files.
                    continue

                inside = path.relative_to(root).as_posix()
                found.append((label, "%s/%s" % (label, inside), inside))

    return found

def match_exempt(relative_path: str, repo_name: str, exempt: dict, exempt_repos: dict) -> str | None:
    """The registered reason for *relative_path*, or ``None`` when unregistered."""

    if repo_name in exempt_repos:
        return exempt_repos[repo_name]

    for pattern, reason in exempt.items():
        if fnmatch.fnmatchcase(relative_path, pattern):
            return reason

    return None

def audit(workspace: Path, ledger: str | None = None) -> report:
    """Scan the workspace and return a :class:`report` (raises on ledger errors)."""
    workspace = workspace.resolve()
    ledger_file = ledger_path_for(workspace, ledger)
    book = load_ledger(ledger_file)
    repositories = discover_repositories(workspace)
    files = workspace_files(workspace)

    if not repositories and not files:
        raise tool_audit_error("nothing to audit under %s (no git checkouts, no _tools/_hooks scripts)" % workspace)

    result = report(workspace = str(workspace), ledger = str(ledger_file), repositories = len(repositories))
    matched: set = set()

    for repo in repositories:
        for script in tracked_files(repo, SCRIPT_SUFFIXES):
            if module_is_pruned(script):
                # Same never-source boundary as the .js half and the
                # _tools/_hooks walk: build output and dependencies are not
                # audited for scripts either.
                continue

            relative = "%s/%s" % (repo.name, script)
            result.checked += 1
            result.script_files += 1
            _record_script(result, relative, repo.name, Path(script).suffix, match_exempt(relative, repo.name, book.exempt, book.exempt_repos))

        for module in tracked_files(repo, MODULE_SUFFIXES):
            _record_module(result, book, "%s/%s" % (repo.name, module), repo.name, module, matched)

    for label, relative, inside in files:
        suffix = Path(relative).suffix

        if suffix.lower() in MODULE_SUFFIXES:
            _record_module(result, book, relative, label, inside, matched)
            continue

        if module_is_pruned(inside):
            continue

        result.checked += 1
        result.script_files += 1
        _record_script(result, relative, label, suffix, match_exempt(relative, label, book.exempt, book.exempt_repos))

    result.baseline_stale = [book.baseline[key] for key in sorted(book.baseline) if key not in matched]
    return result

def _record_script(result: report, relative: str, repo_name: str, kind: str, reason: str | None) -> None:
    """Fold one tracked script into *result* (the ``script-source`` rule)."""

    if reason is None:
        result.findings.append(finding(path = relative, repo = repo_name, kind = kind, rule = RULE_SCRIPT))
        return

    result.exempted += 1

def _record_module(result: report, book: ledger_book, relative: str, repo_name: str, inside: str, matched: set) -> None:
    """Fold one tracked module file into *result* (``mjs-source`` / ``js-source``)."""

    rule = module_rule(relative)
    entry = book.baseline.get(relative)

    # Prune ONLY a .js: .mjs/.cjs/.jsx is never a build output, so a mod.mjs under
    # dist/ is still an mjs-source finding. The prune set is the recorded
    # trust boundary for the js-source half, and for that half alone.
    if (rule == RULE_JS) and module_is_pruned(inside):
        result.skipped += 1

        if entry is not None:
            # The file EXISTS; the entry is redundant, not stale. Counting it
            # as matched keeps baseline_stale meaning "the file is gone".
            matched.add(relative)
            result.baseline_pruned.append(entry)

        return

    result.checked += 1
    result.module_files += 1

    # NO [exempt_repos] branch here on purpose: a frozen repository keeps its
    # shell scripts (a maintenance-wave debt) but must not keep .mjs/.cjs/.jsx, and
    # a blanket per-repository exemption would hide those files from the one
    # list the ruling says must shrink to empty. The baseline is the only way
    # a module file stays tracked, which is what makes its remainder complete.
    if entry is None:
        result.findings.append(finding(path = relative, repo = repo_name, kind = Path(relative).suffix, rule = rule))
        return

    matched.add(relative)
    result.baselined += 1
    result.baseline.append(entry)

def _error_payload(workspace: Path, message: str, ledger: str | None = None) -> dict:
    """The success payload's key set (see :meth:`report.to_dict`), with the message in ``errors``."""
    return {"workspace": str(workspace.absolute()), "ledger": str(ledger_path_for(workspace, ledger)), "repositories": 0, "checked": 0, "exempted": 0, "baselined": 0, "skipped": 0, "script_files": 0, "module_files": 0, "findings": [], "baseline": [], "baseline_stale": [], "baseline_pruned": [], "source_pending_by_repo": {}, "errors": [message], "ok": False}

def render_finding(item: finding, ledger: str) -> str:
    """One per-file report line; the rule id is what makes it actionable."""

    if item.rule == RULE_MJS:
        return "%s: mjs-source — a tracked %s is never source; migrate it to TypeScript (Node 24 runs .ts directly) or Python, or register the exact path in %s [module_baseline] while its migration wave is in flight" % (item.path, item.kind, ledger)

    if item.rule == RULE_JS:
        return "%s: js-source — a tracked .js outside the build-output set needs a %s [module_baseline] entry: source-pending while it is migrated, or artifact when it is committed build output with a generator and a drift test" % (item.path, ledger)

    return "%s: unregistered %s script — add a reason to %s or rewrite it in Python 3" % (item.path, item.kind, ledger)

def render_baseline(result: report) -> List[str]:
    """The remainder block: the baseline is temporary, so every run prints it whole."""
    lines: List[str] = []

    if not result.baseline and not result.baseline_stale and not result.baseline_pruned:
        lines.append("baseline: empty — no .mjs/.cjs/.jsx/.js entry is registered")
        return lines

    banned = [entry for entry in result.baseline if entry.rule == RULE_MJS]
    modules = [entry for entry in result.baseline if entry.rule == RULE_JS]
    pending = [entry for entry in modules if entry.classification == "source-pending"]
    artifacts = [entry for entry in modules if entry.classification == "artifact"]
    mjs_findings = any(item.rule == RULE_MJS for item in result.findings)

    if result.baseline:
        lines.append("baseline: %d entry(ies) still registered (temporary; the .mjs/.cjs/.jsx list must reach zero)" % len(result.baseline))

    if banned:
        lines.append("  mjs-source %d — migrate each to TypeScript or Python; .mjs/.cjs/.jsx is never a build output:" % len(banned))

        for entry in banned:
            lines.append("    %s" % entry.path)
    elif not mjs_findings:
        # An unregistered .mjs/.cjs/.jsx finding also contradicts the all-clear line.
        lines.append("  mjs-source 0 — no .mjs/.cjs/.jsx entry remains: the ban is fully enforced")

    lines.append("  js-source %d — %d source-pending, %d artifact" % (len(modules), len(pending), len(artifacts)))
    counts = result.source_pending_by_repo()

    if counts:
        lines.append("  source-pending by repository: %s" % ", ".join("%s %d" % (repo, counts[repo]) for repo in sorted(counts)))

    if result.baseline_stale:
        lines.append("  stale: %d entry(ies) match no tracked file (delete them): %s" % (len(result.baseline_stale), ", ".join(entry.path for entry in result.baseline_stale)))

    if result.baseline_pruned:
        lines.append("  pruned: %d entry(ies) name a .js under a never-source directory (those files are never judged, so the entry is redundant — delete it; the file is not gone): %s" % (len(result.baseline_pruned), ", ".join(entry.path for entry in result.baseline_pruned)))

    return lines

def _render_text(result: report) -> str:
    lines: List[str] = [render_finding(item, result.ledger) for item in result.findings]

    if lines:
        lines.append("")

    lines.extend(render_baseline(result))
    lines.append("")
    lines.append("tool-audit: %d file(s) across %d repositories — %d script(s) + %d module(s) in scope, %d module(s) pruned as build output/dependencies; %d exempted, %d baselined, %d unregistered" % (result.checked, result.repositories, result.script_files, result.module_files, result.skipped, result.exempted, result.baselined, len(result.findings)))
    return "\n".join(lines)

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog = "celestia-devtools tool-audit", description = "Report tracked .sh/.ps1 scripts and tracked .mjs/.cjs/.jsx/.js module files that have no registered reason in the tool-exemption ledger.")
    parser.add_argument("workspace", nargs = "?", default = ".", help = "workspace root holding _ledger/tool-exemptions.md (default: current directory)")
    parser.add_argument("--ledger", default = None, help = "override the ledger path, relative to the current directory (default: <workspace>/_ledger/tool-exemptions.md)")
    parser.add_argument("--json", action = "store_true", help = "emit the machine-readable report on stdout")
    parser.add_argument("--warn-only", action = "store_true", help = "report findings without failing the run")
    parser.add_argument("--selftest", action = "store_true", help = "run the scanner against its own controls (known positives, negative controls, ledger refusals, prune set)")
    args = parser.parse_args(argv)

    if args.selftest:
        return selftest()

    workspace = Path(args.workspace)

    try:
        if not workspace.is_dir():
            raise tool_audit_error("not a directory: %s" % workspace)

        result = audit(workspace, args.ledger)
    except (tool_audit_error, OSError) as exc:
        print("tool-audit: %s" % exc, file = sys.stderr)

        if args.json:
            envelope.emit(_error_payload(workspace, str(exc), args.ledger), sort_keys = True)

        return 2

    if args.json:
        envelope.emit(result.to_dict(), sort_keys = True)
    else:
        print(_render_text(result), file = sys.stderr)

    if result.findings and not args.warn_only:
        return 1

    return 0

def _selftest_git(repo: Path) -> None:
    """Initialise *repo* as a git checkout with everything added (not committed)."""
    subprocess.run(["git", "init", "-q"], cwd = repo, check = True, capture_output = True)
    subprocess.run(["git", "add", "-A"], cwd = repo, check = True, capture_output = True)

def _selftest_ledger(root: Path, body: str) -> Path:
    """Write *body* into the marked TOML fence of a ledger under *root*."""
    directory = root / "_ledger"
    directory.mkdir(parents = True, exist_ok = True)
    path = directory / "tool-exemptions.md"
    path.write_text("# Tool exemptions\n\n%s\n```toml\n%s\n```\n%s\n" % (BEGIN_MARKER, body, END_MARKER), encoding = "utf-8")
    return path

def _selftest_repo(root: Path, name: str, files: Sequence[str]) -> Path:
    """Create *root* / *name* with one empty file per entry of *files* and git-add it."""
    repo = root / name

    for relative in files:
        target = repo / relative
        target.parent.mkdir(parents = True, exist_ok = True)
        target.write_text("// fixture\n", encoding = "utf-8")

    repo.mkdir(parents = True, exist_ok = True)
    _selftest_git(repo)
    return repo

def _selftest_audit(root: Path, body: str) -> report:
    """Write the ledger and audit *root* against it."""
    _selftest_ledger(root, body)
    return audit(root)

def _selftest_expect_error(root: Path, body: str, needle: str, failures: List[str], refusals: List[str], label: str) -> None:
    """Require the ledger in *body* to be REFUSED with *needle* in the message."""
    refusals.append(label)

    try:
        _selftest_audit(root, body)
    except tool_audit_error as exc:
        if needle not in str(exc):
            failures.append("%s: refused with the wrong message: %s" % (label, exc))

        return

    failures.append("%s: the ledger was accepted instead of refused" % label)

@dataclass
class selftest_log:
    """Labels of the controls that actually ran: the banner is derived from these, never hand-written."""

    positives: List[str] = field(default_factory = list)
    negatives: List[str] = field(default_factory = list)
    refusals: List[str] = field(default_factory = list)

def selftest() -> int:
    """Run the scanner against its own controls; ``0`` means every one held."""
    failures: List[str] = []
    log = selftest_log()
    root = Path(tempfile.mkdtemp(prefix = "tool-audit-selftest-"))

    try:
        _selftest_controls(root, failures, log)
    finally:
        shutil.rmtree(root, ignore_errors = True)

    if failures:
        for message in failures:
            print("SELFTEST FAIL: %s" % message, file = sys.stderr)

        return 1

    print("selftest OK: %d positive control(s) [%s]; %d negative control(s) [%s]; %d ledger refusal(s) [%s]" % (len(log.positives), ", ".join(log.positives), len(log.negatives), ", ".join(log.negatives), len(log.refusals), ", ".join(log.refusals)))
    return 0

def _selftest_controls(root: Path, failures: List[str], log: selftest_log) -> None:
    """The controls :func:`selftest` runs, split out so the body stays readable."""
    _selftest_repo(root, "app", ["tools/run.sh", "tools/rogue.sh", "tools/legacy.sh.retired-20260101", "scripts/a.sh", "scripts/nested/b.sh", "dist/app.js", "dist/m0d.mjs", "distro/app.js", "src/new.mjs", "src/old.mjs", "src/tool.js", "src/gen.js", "vendor/lib.js"])
    helper = root / "_tools" / "node_modules" / "dep"
    helper.mkdir(parents = True, exist_ok = True)
    (helper / "helper.sh").write_text("#!/bin/sh\n", encoding = "utf-8")
    body = "\n".join(["[exempt]", "\"app/tools/run.sh\" = \"installer\"", "\"app/scripts/*.sh\" = \"registered glob\"", "", "[module_baseline]", "\"app/src/old.mjs\" = { classification = \"source-pending\", reason = \"migration wave\" }", "\"app/src/gen.js\" = { classification = \"artifact\", reason = \"generated bundle + drift test\" }"])
    result = _selftest_audit(root, body)
    by_path = {item.path: item for item in result.findings}

    log.positives.append("mjs-source red")

    if by_path.get("app/src/new.mjs") is None:
        failures.append("positive control: a new .mjs outside the baseline was not reported")
    elif by_path["app/src/new.mjs"].rule != RULE_MJS:
        failures.append("rule id: a .mjs finding was keyed %r, not %r" % (by_path["app/src/new.mjs"].rule, RULE_MJS))

    log.positives.append("js-source red")

    if by_path.get("app/src/tool.js") is None:
        failures.append("positive control: an unregistered .js was not reported")
    elif by_path["app/src/tool.js"].rule != RULE_JS:
        failures.append("rule id: a .js finding was keyed %r, not %r" % (by_path["app/src/tool.js"].rule, RULE_JS))

    log.positives.append("script-source red")

    if by_path.get("app/tools/rogue.sh") is None:
        failures.append("positive control: an unregistered .sh was not reported")
    elif by_path["app/tools/rogue.sh"].rule != RULE_SCRIPT:
        failures.append("rule id: a .sh finding was keyed %r, not %r" % (by_path["app/tools/rogue.sh"].rule, RULE_SCRIPT))

    log.positives.append(".mjs under dist/ red")

    if by_path.get("app/dist/m0d.mjs") is None:
        failures.append("positive control: a .mjs under dist/ was pruned; .mjs/.cjs/.jsx is never build output")

    log.positives.append("distro/ judged")

    if "app/distro/app.js" not in by_path:
        failures.append("ignore set: distro/ was pruned by a substring match instead of a component match")

    log.negatives.append("baseline paths green")

    if ("app/src/old.mjs" in by_path) or ("app/src/gen.js" in by_path):
        failures.append("negative control: a registered baseline path was still reported")

    log.negatives.append("registered .sh green")

    if "app/tools/run.sh" in by_path:
        failures.append("script-source: a registered .sh was still reported")

    # A tracked legacy.sh.retired-<date> is out of scope by suffix selection
    # alone; the ledger deliberately does not list it, so loosening the
    # endswith filter into a substring match would surface it here
    # (MUT:retired-out-of-scope).
    log.negatives.append(".sh.retired-* out of scope")

    if any(".retired-" in item.path for item in result.findings):
        failures.append("script-source: a tracked .sh.retired-* file was reported; the suffix filter must stay endswith (MUT:retired-out-of-scope)")

    # The [exempt] glob keeps registering a whole tree: both scripts sit under
    # one pattern and neither may surface as a finding (MUT:exempt-glob).
    log.negatives.append("[exempt] glob registers")

    for globbed in ("app/scripts/a.sh", "app/scripts/nested/b.sh"):
        if globbed in by_path:
            failures.append("script-source: the [exempt] glob stopped covering %s (MUT:exempt-glob)" % globbed)

    log.negatives.append("build-output .js pruned")

    for pruned in ("app/dist/app.js", "app/vendor/lib.js"):
        if pruned in by_path:
            failures.append("ignore set: %s is build output/dependencies but was reported" % pruned)

    log.negatives.append("_tools never-source script pruned")

    if any(item.path == "_tools/node_modules/dep/helper.sh" for item in result.findings):
        failures.append("ignore set: _tools/node_modules/dep/helper.sh was reported (the walk filter is missing)")

    if result.skipped != 2:
        failures.append("ignore set: expected 2 pruned module files, counted %d" % result.skipped)

    if sorted(result.source_pending_by_repo().items()) != [("app", 1)]:
        failures.append("accounting: source-pending per repository was %r, want [('app', 1)]" % sorted(result.source_pending_by_repo().items()))

    if (result.checked, result.module_files, result.script_files, result.baselined) != (10, 6, 4, 2):
        failures.append("accounting: (checked, module, script, baselined) = %r, want (10, 6, 4, 2)" % ((result.checked, result.module_files, result.script_files, result.baselined),))

    # Negative control: a GLOB entry must never silence a real file, and a
    # bogus exact path must not either. Both are reported stale.
    log.negatives.append("glob entry silences nothing")
    _selftest_ledger(root, "[module_baseline]\n\"app/src/*.mjs\" = { classification = \"source-pending\", reason = \"bogus glob\" }\n")
    globbed = audit(root)

    if not any(item.path == "app/src/new.mjs" for item in globbed.findings):
        failures.append("negative control: a glob baseline entry silenced an unrelated .mjs (baseline keys must be exact paths)")

    if not any(entry.path == "app/src/*.mjs" for entry in globbed.baseline_stale):
        failures.append("negative control: a glob baseline entry was not reported stale")

    log.negatives.append("bogus path silences nothing")
    _selftest_ledger(root, "[module_baseline]\n\"app/src/does-not-exist.mjs\" = { classification = \"source-pending\", reason = \"bogus\" }\n")
    bogus = audit(root)

    if not any(item.path == "app/src/new.mjs" for item in bogus.findings):
        failures.append("negative control: a bogus baseline path silenced an unrelated .mjs")

    if not any(entry.path == "app/src/does-not-exist.mjs" for entry in bogus.baseline_stale):
        failures.append("negative control: a bogus baseline path was not reported stale")

    log.negatives.append("pruned baseline is redundant, not stale")
    _selftest_ledger(root, "[module_baseline]\n\"app/dist/app.js\" = { classification = \"artifact\", reason = \"pruned js entry\" }\n")
    pruned_entry = audit(root)

    if [entry.path for entry in pruned_entry.baseline_pruned] != ["app/dist/app.js"]:
        failures.append("accounting: a baseline entry for a pruned .js was not reported as pruned: %r" % [entry.path for entry in pruned_entry.baseline_pruned])

    if [entry.path for entry in pruned_entry.baseline_stale]:
        failures.append("accounting: a baseline entry for a pruned .js was reported stale: %r" % [entry.path for entry in pruned_entry.baseline_stale])

    log.negatives.append("exempt_repos does not cover modules")
    frozen = _selftest_audit(root, "[exempt_repos]\napp = \"frozen repository\"\n")
    frozen_rules = {item.rule for item in frozen.findings}

    if RULE_SCRIPT in frozen_rules:
        failures.append("exempt_repos: a frozen repository still reported its .sh script")

    if RULE_MJS not in frozen_rules:
        failures.append("exempt_repos: a frozen repository silenced its .mjs files (the baseline must stay the only escape)")

    # Negative control: the artifact tag is not a way out for .mjs, and a
    # module file cannot be parked in the [exempt] script allowlist either.
    _selftest_expect_error(root, "[module_baseline]\n\"app/src/new.mjs\" = { classification = \"artifact\", reason = \"x\" }\n", "never a build output", failures, log.refusals, "artifact-tagged .mjs")
    _selftest_expect_error(root, "[module_baseline]\n\"app/src/tool.js\" = { classification = \"generated\", reason = \"x\" }\n", "needs classification", failures, log.refusals, "unknown classification")
    _selftest_expect_error(root, "[module_baseline]\n\"app/src/tool.js\" = { classification = \"source-pending\", reason = \"  \" }\n", "has no reason", failures, log.refusals, "blank reason")
    _selftest_expect_error(root, "[module_baseline]\n\"app/src/tool.js\" = \"source-pending\"\n", "must be an inline table", failures, log.refusals, "bare-string entry")
    _selftest_expect_error(root, "[module_baseline]\n\"app/src/tool.ts\" = { classification = \"source-pending\", reason = \"x\" }\n", "does not name a .mjs/.cjs/.jsx/.js file", failures, log.refusals, "non-module key")
    _selftest_expect_error(root, "[module_baseline]\n\"app/src/tool.js\" = { classification = \"source-pending\", reason = \"x\", owner = \"y\" }\n", "unknown key(s)", failures, log.refusals, "unexpected entry key")
    _selftest_expect_error(root, "[exempt]\n\"app/src/tool.js\" = \"looks like a script exemption\"\n", "never in [exempt]", failures, log.refusals, "[exempt] naming a module file")
    _selftest_expect_error(root, "", "declares nothing", failures, log.refusals, "blank ledger")

    # The prune set is the cpp-style one, imported rather than copied: if a
    # future edit drops an entry there, this control reds instead of silently
    # widening the gate to node_modules.
    for wanted in ("node_modules", "dist", "target", "generated"):
        if wanted not in NEVER_SOURCE_DIRS:
            failures.append("ignore set: %r is missing from the imported cpp-style skip set" % wanted)

    # The rc contract: findings fail the run, --warn-only does not.
    _selftest_ledger(root, "[module_baseline]\n\"app/src/old.mjs\" = { classification = \"source-pending\", reason = \"x\" }\n")

    if _capture_main([str(root)]) != 1:
        failures.append("rc contract: an unregistered .mjs did not exit 1")

    if _capture_main([str(root), "--warn-only"]) != 0:
        failures.append("rc contract: --warn-only did not exit 0")

    payload = _capture_json([str(root), "--json"])

    if set(payload) != set(_error_payload(root, "x")):
        failures.append("--json shape: the success payload and the error payload disagree: %r" % sorted(set(payload) ^ set(_error_payload(root, "x"))))

    if payload.get("ok") is not False:
        failures.append("--json shape: an unregistered .mjs reported ok=True")

    rules = {item["rule"] for item in payload.get("findings", [])}

    if not {RULE_MJS, RULE_JS, RULE_SCRIPT} <= rules:
        failures.append("--json shape: the findings did not carry all three rule ids: %r" % sorted(rules))

    # The script-side rc contract, isolated: with every module file registered,
    # the only findings left are script-source ones, so rc=1 here is driven by
    # the .sh half alone through the same failing determination the .mjs half
    # rides, not a print-only side channel (MUT:sh-rc-red).
    script_exempt = "\n".join(["[exempt]", "\"app/tools/run.sh\" = \"installer\"", "\"app/scripts/*.sh\" = \"registered glob\""])
    script_modules = "\n".join(["", "[module_baseline]", "\"app/src/old.mjs\" = { classification = \"source-pending\", reason = \"wave\" }", "\"app/src/new.mjs\" = { classification = \"source-pending\", reason = \"wave\" }", "\"app/dist/m0d.mjs\" = { classification = \"source-pending\", reason = \"wave\" }", "\"app/src/tool.js\" = { classification = \"source-pending\", reason = \"wave\" }", "\"app/src/gen.js\" = { classification = \"artifact\", reason = \"generated\" }", "\"app/distro/app.js\" = { classification = \"artifact\", reason = \"generated\" }"])
    _selftest_ledger(root, script_exempt + script_modules)
    isolated = audit(root)
    isolated_rules = {item.rule for item in isolated.findings}

    if not isolated.findings:
        failures.append("rc contract: the script-only state reported no findings; the unregistered .sh vanished (MUT:sh-rc-red)")
    elif isolated_rules != {RULE_SCRIPT}:
        failures.append("rc contract: the script-only state carried non-script findings: %r (MUT:sh-rc-red)" % sorted(isolated_rules))

    if _capture_main([str(root)]) != 1:
        failures.append("rc contract: an unregistered .sh did not exit 1 (MUT:sh-rc-red)")

    if _capture_main([str(root), "--warn-only"]) != 0:
        failures.append("rc contract: --warn-only did not exit 0 for an unregistered .sh")

    log.positives.append("unregistered .sh rc red")

    # Registering the offender returns the same state to green: rc 0 with no
    # findings at all (MUT:sh-rc-green).
    _selftest_ledger(root, script_exempt + "\n\"app/tools/rogue.sh\" = \"registered\"\n" + script_modules)

    if _capture_main([str(root)]) != 0:
        failures.append("rc contract: a registered .sh did not exit 0 (MUT:sh-rc-green)")

    log.negatives.append("registered .sh rc green")

def _capture_main(argv: Sequence[str]) -> int:
    """Run :func:`main` with its streams captured, returning the exit code."""

    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        return main(list(argv))

def _capture_json(argv: Sequence[str]) -> dict:
    """Run :func:`main` with *argv* and parse the JSON document it emitted."""
    out = io.StringIO()

    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(out):
        main(list(argv))

    return json.loads(out.getvalue())

if __name__ == "__main__":
    raise SystemExit(main())
