#!/usr/bin/env python3
"""Detect main-checkout ``node_modules`` links that point into ``_worktree`` trees.

*Why this exists:* the recurring accident is an install run **inside** a worktree.
A pnpm workspace worktree links its ``node_modules`` back to the main checkout, so
``pnpm install`` / ``pnpm run`` / ``pnpm exec`` from inside the worktree write
THROUGH that link and re-point the main farm at the store of the worktree
(``_ledger/known-env-issues.md``: easy-hydro-erp 2026-12-04, shittim-chest
2026-12-12, malkuth 2026-12-16, shittim-chest 2026-12-17, shittim-chest 2026-12-19
x4 trees). Every gate of every session in that repository then reads the wrong
dependencies; when the worktree is removed the whole farm dangles and everything
fails with ``MODULE_NOT_FOUND``. Each of those incidents was found **hours late**,
by a human who happened to run a test — nothing watched the signature, which is
exactly one shape:

    <main>/<repo>/**/node_modules/<package> -> .../_worktree/<repo>/<slug>/...

*What this module judges:* every ``node_modules`` directory of a main checkout
(the repository root and its workspace packages). Two layers are read, and only
one of them gates:

* **package-level links** — the top level, ``@scope/*`` (the packages themselves)
  and ``.bin``. These are the links every tool resolves; a hit here is a finding
  and decides the exit code. Whether the target still exists is reported (``live``
  = the accident in progress, ``dangling`` = the dead farm after the worktree was
  removed) but does not change the verdict.
* **hoisted ``.pnpm/node_modules`` links** — pnpm's flat directory, read one
  level deep as an advisory residue. This layer does **not** gate: the 2026-12-17
  shittim-chest repair entry records 343 dangling links under
  ``.pnpm/node_modules`` that date from 2026-12-12 and were deliberately left as
  found, and ``wt_link.py`` documents the same directory as a shallow-check blind
  spot because its dangling entries are orphans of packages already removed from
  the store. A live accident re-points the package-level links too; gating on the
  hoisted orphans would keep the hourly alert permanently red on healthy farms.

A link is matched when its resolved target names a ``_worktree`` path component.
``os.path.realpath`` still resolves the missing suffix of a dangling link
lexically, so a worktree that was already removed is matched exactly like a live
one; matching a component (never a substring) keeps a package called
``my_worktree`` from being reported.

*Report-only, by design.* The repair is a human/lane decision: re-point the farm
with a frozen install in the **main checkout** —
``cd <repo> && CI=true pnpm install --frozen-lockfile --prefer-offline`` — never a
deletion here. The links are load-bearing for every worktree of the repository;
re-pointing them by hand races whatever install is in progress, and removing them
is exactly the state that makes every gate fail. This module therefore only
reports, and it prints the sanctioned command for each polluted repository.

*Shallow on purpose:* the tree walk never follows a symlink and never descends into
a ``node_modules`` (that tree is the farm, not repository structure — reading it is
what turns a scan into minutes on a real checkout). A node_modules nested inside
another one, or reached through a symlinked directory, is not judged; the walk is
capped at ``MAX_TREE_DEPTH`` levels below the repository root (a ``node_modules``
four directories down is judged, five down is not). Store-internal peer
links (``.pnpm/<pkg>@<ver>/node_modules/<dep>``) are likewise not read: there can
be thousands, and every incident re-pointed the package-level links first.

*Nothing scanned is an error, not a clean report* (exit 2): an empty or mistyped
workspace must never read as "no pollution". A scan that could not list part of
the workspace is not clean either: the report carries an ``error`` field and
``ok`` is false, so a consumer that only reads ``findings`` cannot mistake that
state for a clean farm.

*Exit codes:* ``0`` clean (residue alone is still clean), ``1`` package-level
pollution found **or** part of the workspace could not be read (``error`` names
the unreadable paths; ``findings`` may be empty), ``2`` usage / nothing judged
(missing workspace, unknown repo, no git checkout under it), ``3`` unexpected
failure. ``exit_code`` is the one mapping the CLI uses, so the contract is
testable without a subprocess.

Usage::

    celestia-devtools farm-check [--workspace /mnt/codespace] [--repo <name>] [--json]
    python3 _tools/farm_check.py --repo shittim-chest
    celestia-devtools farm-check --selftest
"""

from __future__ import annotations
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

#: The component that marks a worktree tree. Checked per path component, never as
#: a substring: a package called ``my_worktree`` is not pollution.
WORKTREE_MARK = "_worktree"
NODE_MODULES = "node_modules"
DEFAULT_WORKSPACE = Path("/mnt/codespace")
#: Below the repository root; ``packages/ide/vscode/node_modules`` sits at 3.
MAX_TREE_DEPTH = 4
REPAIR_TEMPLATE = "cd {root} && CI=true pnpm install --frozen-lockfile --prefer-offline"
#: Repository-internal trees that are not workspace packages and are expensive to
#: walk. ``_worktree`` is here too: a checkout never nests one.
PRUNE_DIRS = {".git", "_worktree", "target", "dist", "build", "vendor", ".venv", "__pycache__", ".pnpm-store", ".turbo", ".next", "coverage"}

@dataclass(frozen = True)
class finding:
    """One node_modules symlink whose target lands in a worktree tree."""

    repo: str
    path: str
    target: str
    resolved: str
    present: bool

    def to_dict(self) -> dict[str, object]:
        """The ``--json`` shape of one finding (one entry per polluted link)."""

        return {"repo": self.repo, "path": self.path, "target": self.target, "resolved": self.resolved, "present": self.present}

class farm_error(Exception):
    """A run that could not judge anything (usage, unreadable root, empty scan)."""

@dataclass
class scan_result:
    """Everything one run judged: gating findings, advisory residue, unreadable paths."""

    workspace: Path
    repos_scanned: int
    findings: list[finding] = field(default_factory = list)
    residue: list[finding] = field(default_factory = list)
    unreadable: list[str] = field(default_factory = list)

    def polluted_repos(self) -> list[str]:
        """Repositories carrying at least one package-level finding, sorted."""

        return sorted({one.repo for one in self.findings})

    def residue_repos(self) -> list[str]:
        """Repositories carrying hoisted residue only, sorted."""

        return sorted({one.repo for one in self.residue})

    def repairs(self) -> dict[str, str]:
        """The sanctioned repair per polluted repository (main-checkout install)."""

        return {repo: repair_command(self.workspace / repo) for repo in self.polluted_repos()}

    def ok(self) -> bool:
        """True when no package-level link points into a worktree and all paths were read."""

        return (not self.findings) and (not self.unreadable)

    def error(self) -> str | None:
        """Why an otherwise-finding-free scan is not clean: unreadable paths, or None."""

        if not self.unreadable:
            return None

        shown = "; ".join(self.unreadable[:3])
        more = f" (+{len(self.unreadable) - 3} more)" if len(self.unreadable) > 3 else ""

        return f"{len(self.unreadable)} path(s) could not be listed and nothing there was judged: {shown}{more}"

    def to_dict(self) -> dict[str, object]:
        """The machine-readable report (the sweeper consumes this shape)."""

        return {"ok": self.ok(), "error": self.error(), "workspace": str(self.workspace), "repos_scanned": self.repos_scanned, "unreadable": list(self.unreadable), "polluted_repos": self.polluted_repos(), "residue_repos": self.residue_repos(), "repairs": self.repairs(), "findings": [one.to_dict() for one in self.findings], "residue": [one.to_dict() for one in self.residue]}

def repair_command(repo_root: Path) -> str:
    """The one sanctioned repair: a frozen install in the MAIN checkout.

    Not a deletion, and not a per-link re-point: the farm is shared by every
    worktree of the repository, and a fresh frozen install rebuilds the links from
    the lockfile atomically enough that no reader sees a half-repaired farm.
    """

    return REPAIR_TEMPLATE.format(root = repo_root)

def _mentions_worktree(path: str) -> bool:
    """True when ``path`` has a ``_worktree`` component (substrings do not count)."""

    try:
        parts = Path(path).parts
    except (OSError, ValueError):
        return False

    return WORKTREE_MARK in parts

def _list_dir(directory: Path, unreadable: list[str]) -> list[str] | None:
    """Sorted entry names; None when absent or unreadable (unreadable is recorded).

    A missing directory, or a plain file in a directory slot (``.bin``, ``@scope``),
    is not a fault; a permission or transport error must not read as "no links
    here" — that is how a check turns into a clean report that judged nothing.
    """

    try:
        return sorted(os.listdir(directory))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        unreadable.append(f"{directory}: {exc}")
        return None

def _direct_links(directory: Path, unreadable: list[str]) -> list[Path]:
    """Symlinks at the top level of ``directory`` (nothing there is descended)."""

    names = _list_dir(directory, unreadable)

    if names is None:
        return []

    return [directory / name for name in names if os.path.islink(directory / name)]

def _level_links(directory: Path, unreadable: list[str]) -> list[Path] | None:
    """Links at the top level of ``directory`` plus one level inside its ``@scope`` children.

    The packages themselves are links; anything deeper in a package is its own
    content and out of scope. A scope entry that is itself a symlink is not
    followed (the walk policy applies to the farm too). None means ``directory``
    itself could not be listed, so the caller must not probe sibling slots under
    it and record the same unreadable directory again.
    """

    names = _list_dir(directory, unreadable)

    if names is None:
        return None

    links = [directory / name for name in names if os.path.islink(directory / name)]

    for name in names:
        scoped = directory / name

        if name.startswith("@") and not os.path.islink(scoped):
            links.extend(_direct_links(scoped, unreadable))

    return links

def _package_links(node_modules: Path, unreadable: list[str]) -> list[Path]:
    """Gating package-level links of one farm: top level, ``@scope/*``, ``.bin``."""

    links = _level_links(node_modules, unreadable)

    if links is None:
        return []

    links.extend(_direct_links(node_modules / ".bin", unreadable))

    return links

def _hoisted_links(node_modules: Path, unreadable: list[str]) -> list[Path]:
    """Advisory links in pnpm's flat ``.pnpm/node_modules`` directory (one level)."""

    return _level_links(node_modules / ".pnpm" / "node_modules", unreadable) or []

def _judge(repo_root: Path, repo: str, link: Path) -> finding | None:
    """The finding for one symlink, or None when it does not land in a worktree.

    A link that vanished between the listing and the read is not judged; a
    concurrent install is not the fault this check reports. ``realpath`` is
    lexical for a dangling link, so a removed worktree is still recognized.
    """

    try:
        target = os.readlink(link)
    except OSError:
        return None

    resolved = os.path.realpath(link)

    if not _mentions_worktree(resolved):
        return None

    try:
        relative = link.relative_to(repo_root).as_posix()
    except ValueError:
        relative = link.as_posix()

    return finding(repo = repo, path = relative, target = target, resolved = resolved, present = os.path.lexists(link) and os.path.exists(link))

def _judge_links(repo_root: Path, repo: str, links: list[Path]) -> list[finding]:
    """Findings among ``links``, in listing order."""

    found: list[finding] = []

    for link in links:
        one = _judge(repo_root, repo, link)

        if one is not None:
            found.append(one)

    return found

def node_modules_dirs(repo_root: Path, unreadable: list[str]) -> list[Path]:
    """Every ``node_modules`` directory of a repo, within the tree depth cap.

    Never follows a symlink and never descends into a ``node_modules``: the farm is
    not repository structure. ``unreadable`` collects directories the walk could not
    list so they are visible instead of silently judged clean.
    """

    found: list[Path] = []
    stack = [(repo_root, 0)]

    while stack:
        directory, depth = stack.pop()

        try:
            entries = sorted(directory.iterdir(), key = lambda entry: entry.name)
        except FileNotFoundError:
            continue
        except OSError as exc:
            unreadable.append(f"{directory}: {exc}")
            continue

        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue

            if entry.name == NODE_MODULES:
                found.append(entry)
                continue

            if (entry.name in PRUNE_DIRS) or (depth >= MAX_TREE_DEPTH):
                continue

            stack.append((entry, depth + 1))

    return sorted(found)

def scan_repo(repo_root: Path) -> tuple[list[finding], list[finding], list[str]]:
    """``(findings, residue, unreadable)`` for one main checkout."""

    repo = repo_root.name
    findings: list[finding] = []
    residue: list[finding] = []
    unreadable: list[str] = []

    for node_modules in node_modules_dirs(repo_root, unreadable):
        if os.path.islink(node_modules):
            continue

        findings.extend(_judge_links(repo_root, repo, _package_links(node_modules, unreadable)))
        residue.extend(_judge_links(repo_root, repo, _hoisted_links(node_modules, unreadable)))

    return findings, residue, unreadable

def workspace_repos(workspace: Path) -> list[Path]:
    """Main checkouts under ``workspace``: real directories carrying ``.git``.

    ``_tools`` / ``_ledger`` / ``_worktree`` and dot-directories are not
    repositories; a symlinked directory is not followed; a directory whose
    ``.git`` cannot be stat-ed (an ext4 ``lost+found``) is not a checkout.
    """

    try:
        entries = sorted(workspace.iterdir(), key = lambda entry: entry.name)
    except OSError as exc:
        raise farm_error(f"cannot list workspace {workspace}: {exc}") from exc

    repos: list[Path] = []

    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue

        if entry.name.startswith(".") or entry.name.startswith("_"):
            continue

        try:
            is_checkout = (entry / ".git").exists()
        except OSError:
            is_checkout = False

        if is_checkout:
            repos.append(entry)

    return repos

def scan_workspace(workspace: Path, repo: str | None = None) -> scan_result:
    """Scan the main checkouts under ``workspace`` (or the one named ``repo``).

    Raises :class:`farm_error` when nothing could be judged — a missing workspace,
    an unknown repository, no checkout at all, or every checkout unreadable. An
    empty scan is never a clean report.
    """

    if not workspace.is_dir():
        raise farm_error(f"workspace not found: {workspace}")

    if repo:
        candidate = workspace / repo

        if not candidate.is_dir():
            raise farm_error(f"no such repository under {workspace}: {repo}")

        try:
            is_checkout = (candidate / ".git").exists()
        except OSError as exc:
            raise farm_error(f"cannot stat {candidate / '.git'}: {exc}") from exc

        if not is_checkout:
            raise farm_error(f"not a git checkout: {candidate}")

        roots = [candidate]
    else:
        roots = workspace_repos(workspace)

    if not roots:
        raise farm_error(f"no git checkout under {workspace} — nothing was judged")

    result = scan_result(workspace = workspace, repos_scanned = len(roots))

    for root in roots:
        findings, residue, unreadable = scan_repo(root)
        result.findings.extend(findings)
        result.residue.extend(residue)
        result.unreadable.extend(unreadable)

    return result

def exit_code(result: scan_result) -> int:
    """0 clean; 1 pollution or unreadable paths (an unreadable scan is not clean)."""

    return 0 if result.ok() else 1

def render_text(result: scan_result) -> str:
    """Human report: one line per polluted link, the repairs, then advisory residue."""

    lines: list[str] = []

    if result.ok():
        suffix = f" (residue: {len(result.residue)} under .pnpm/node_modules)" if result.residue else ""
        lines.append(f"ok: {result.repos_scanned} repo(s) scanned, 0 node_modules link(s) into a {WORKTREE_MARK} tree{suffix}")
    else:
        if result.findings:
            lines.append(f"FAIL: {len(result.findings)} node_modules link(s) in {len(result.polluted_repos())} repo(s) point into a {WORKTREE_MARK} tree (report-only: nothing was deleted)")

            for one in result.findings:
                state = "dangling" if not one.present else "live"
                lines.append(f"  {one.repo}  {one.path} -> {one.target} ({state})")

            for repo in result.polluted_repos():
                lines.append(f"  repair {repo}: {result.repairs()[repo]}")

        if result.unreadable:
            lines.append(f"ERROR: {result.error()}")

            for one in result.unreadable:
                lines.append(f"  {one}")

    if result.residue:
        lines.append(f"residue: {len(result.residue)} link(s) in {len(result.residue_repos())} repo(s) under .pnpm/node_modules — advisory, not a failing farm")

    return "\n".join(lines)

def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point; see the module docstring for the exit-code contract."""

    ap = argparse.ArgumentParser(prog = "celestia-devtools farm-check", description = "Detect main-checkout node_modules symlinks that point into a _worktree tree (report-only; the repair is a frozen install in the main checkout).")
    ap.add_argument("--workspace", default = str(DEFAULT_WORKSPACE), help = "workspace root holding the repository checkouts (default: /mnt/codespace)")
    ap.add_argument("--repo", default = None, help = "judge one repository by name instead of every checkout")
    ap.add_argument("--json", action = "store_true", help = "print one machine-readable report on stdout")
    ap.add_argument("--selftest", action = "store_true", help = "run the fixture controls instead of scanning")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()

    try:
        result = scan_workspace(Path(args.workspace), repo = args.repo)
    except farm_error as exc:
        print(f"FAIL: {exc}", file = sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii = False))
    else:
        print(render_text(result))

    return exit_code(result)

def _selftest_check(failures: list[str], condition: bool, label: str) -> int:
    """Record one control; returns 1 so the caller can count assertions."""

    if not condition:
        failures.append(label)

    return 1

def _quiet_main(argv: list[str]) -> int:
    """Run the CLI with its output captured: the selftest prints only its own lines."""

    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return main(argv)

def selftest() -> int:
    """Verify the check against its own positive and negative controls.

    Axes, each of which a passing-but-blind gate would fail:

    * a fixture repository with package-level links into a fake ``_worktree`` tree
      — one live, one dangling (the state after the worktree is removed, which is
      when the incident is noticed), plus a scoped one — must be reported;
    * a clean tree with store-resolving links must stay green, so the control is
      the absence of ``_worktree`` and not the absence of links;
    * a hoisted ``.pnpm/node_modules`` link is reported as residue and never gates
      (the 2026-12-17 ledger shape);
    * a node_modules nested inside another one, and one reached through a symlinked
      directory, must not be read at all — the depth cap and the no-follow rule;
    * the depth cap itself is pinned on both sides: one at ``MAX_TREE_DEPTH`` is
      judged, one below it is not, and a plain file in a directory slot is absent;
    * unreadable paths are a checked signal: ``error`` is set, ``ok`` is false and
      the CLI exits 1 even when ``findings`` is empty.
    """

    global scan_workspace
    failures: list[str] = []
    checked = 0

    with tempfile.TemporaryDirectory(prefix = "farm-check-selftest-") as tmp:
        root = Path(tmp)
        polluted = root / "demo-repo"
        (polluted / ".git").mkdir(parents = True)
        package = polluted / "packages" / "webui" / "node_modules"
        package.mkdir(parents = True)
        store = root / "_worktree" / "demo-repo" / "slug" / "node_modules" / ".pnpm" / "vue@3.5.0" / "node_modules" / "vue"
        store.mkdir(parents = True)
        (package / "vue").symlink_to(store)
        (package / "ghost").symlink_to(root / "_worktree" / "demo-repo" / "gone" / "node_modules" / "ghost")
        scoped = package / "@celestia-island"
        scoped.mkdir(parents = True)
        (scoped / "hikari").symlink_to(store)
        hoisted = package / ".pnpm" / "node_modules"
        hoisted.mkdir(parents = True)
        (hoisted / "foo").symlink_to(store)
        nested = package / "vue-real" / "node_modules"
        nested.mkdir(parents = True)
        (nested / "inside").symlink_to(store)
        outside = root / "elsewhere" / "packages" / "x" / "node_modules"
        outside.mkdir(parents = True)
        (outside / "through").symlink_to(store)
        (polluted / "packages" / "linked").symlink_to(root / "elsewhere" / "packages")
        clean = root / "clean-repo"
        (clean / ".git").mkdir(parents = True)
        clean_modules = clean / "node_modules"
        clean_modules.mkdir(parents = True)
        clean_store = clean / "node_modules" / ".pnpm" / "vue@3.5.0" / "node_modules" / "vue"
        clean_store.mkdir(parents = True)
        (clean_modules / "vue").symlink_to(clean_store)
        residue_only = root / "residue-repo"
        (residue_only / ".git").mkdir(parents = True)
        residue_hoisted = residue_only / "node_modules" / ".pnpm" / "node_modules"
        residue_hoisted.mkdir(parents = True)
        (residue_hoisted / "orphan").symlink_to(root / "_worktree" / "residue-repo" / "old" / "node_modules" / "orphan")
        result = scan_workspace(root)
        checked += _selftest_check(failures, result.repos_scanned == 3, f"repos_scanned {result.repos_scanned} != 3")
        checked += _selftest_check(failures, len(result.findings) == 3, f"expected 3 package-level findings (vue, ghost, scoped hikari), got {[one.path for one in result.findings]}")
        checked += _selftest_check(failures, result.polluted_repos() == ["demo-repo"], f"polluted repos {result.polluted_repos()}")
        checked += _selftest_check(failures, len(result.residue) == 2, f"expected 2 hoisted residue links (demo-repo foo, residue-repo orphan), got {[one.path for one in result.residue]}")
        checked += _selftest_check(failures, result.residue_repos() == ["demo-repo", "residue-repo"], f"residue repos {result.residue_repos()}")
        by_path = {one.path: one for one in result.findings}
        vue = by_path.get("packages/webui/node_modules/vue")
        checked += _selftest_check(failures, (vue is not None) and vue.present and (str(store) in vue.resolved), "the live package-level link must be reported as live")
        ghost = by_path.get("packages/webui/node_modules/ghost")
        checked += _selftest_check(failures, (ghost is not None) and (not ghost.present), "the dangling link must be reported as dangling")
        checked += _selftest_check(failures, "packages/webui/node_modules/vue-real/node_modules/inside" not in by_path, "a node_modules nested inside another must not be read (depth cap)")
        checked += _selftest_check(failures, not any("/elsewhere/" in one.path for one in result.findings), "a symlinked directory must not be followed")
        checked += _selftest_check(failures, "clean-repo" not in result.polluted_repos(), "a clean store-resolving link must stay green")
        checked += _selftest_check(failures, "residue-repo" not in result.polluted_repos(), "hoisted residue must never gate a repository")
        expected_repair = f"cd {root / 'demo-repo'} && CI=true pnpm install --frozen-lockfile --prefer-offline"
        checked += _selftest_check(failures, result.repairs().get("demo-repo") == expected_repair, f"repair command {result.repairs().get('demo-repo')!r} does not match the sanctioned form")
        text = render_text(result)
        checked += _selftest_check(failures, ("FAIL: 3 node_modules link(s)" in text) and (expected_repair in text), "the text report must name the count and the repair")
        checked += _selftest_check(failures, "residue: 2 link(s)" in text, "the text report must carry the advisory residue count")
        checked += _selftest_check(failures, _quiet_main(["--workspace", str(root), "--json"]) == 1, "pollution must exit 1")
        checked += _selftest_check(failures, _quiet_main(["--workspace", str(root), "--repo", "clean-repo", "--json"]) == 0, "a clean repo must exit 0")
        checked += _selftest_check(failures, _quiet_main(["--workspace", str(root), "--repo", "residue-repo", "--json"]) == 0, "hoisted residue alone must exit 0")
        checked += _selftest_check(failures, _quiet_main(["--workspace", str(root), "--repo", "no-such-repo"]) == 2, "an unknown repo must exit 2")
        clean_root = root / "clean-workspace"
        clean_root.mkdir()
        (clean_root / "clean-repo" / ".git").mkdir(parents = True)
        (clean_root / "clean-repo" / "node_modules" / "vue").mkdir(parents = True)
        checked += _selftest_check(failures, _quiet_main(["--workspace", str(clean_root)]) == 0, "a clean workspace must exit 0")
        empty_root = root / "empty-workspace"
        empty_root.mkdir()
        checked += _selftest_check(failures, _quiet_main(["--workspace", str(empty_root)]) == 2, "a workspace with no checkout must exit 2 (nothing judged is not clean)")
        payload = json.loads(json.dumps(result.to_dict(), ensure_ascii = False))
        checked += _selftest_check(failures, (payload.get("ok") is False) and (payload.get("repos_scanned") == 3) and (len(payload.get("findings") or []) == 3), "the JSON report must carry ok / repos_scanned / findings")
        checked += _selftest_check(failures, len(payload.get("residue") or []) == 2, "the JSON report must carry the advisory residue list")
        checked += _selftest_check(failures, sorted(payload.get("repairs") or {}) == ["demo-repo"], "the JSON report must carry one repair per polluted repo")
        checked += _selftest_check(failures, payload.get("error") is None, "a clean-enough finding report must carry error=None")
        deep_root = root / "deep-workspace"
        deep_repo = deep_root / "deep-repo"
        (deep_repo / ".git").mkdir(parents = True)
        at_cap = deep_repo / "a" / "b" / "c" / "d" / "node_modules"
        at_cap.mkdir(parents = True)
        (at_cap / "at_cap").symlink_to(store)
        beyond_1 = deep_repo / "a" / "b" / "c" / "d" / "e" / "node_modules"
        beyond_1.mkdir(parents = True)
        (beyond_1 / "beyond_cap").symlink_to(store)
        beyond_2 = deep_repo / "a" / "b" / "c" / "d" / "e" / "f" / "node_modules"
        beyond_2.mkdir(parents = True)
        (beyond_2 / "deeper").symlink_to(store)
        root_modules = deep_repo / "node_modules"
        root_modules.mkdir(parents = True)
        (root_modules / ".bin").write_text("not a directory\n", encoding = "utf-8")
        (root_modules / "@plainfile").write_text("not a directory\n", encoding = "utf-8")
        (root_modules / ".pnpm").mkdir(parents = True)
        (root_modules / ".pnpm" / "node_modules").write_text("not a directory\n", encoding = "utf-8")
        deep_result = scan_workspace(deep_root)
        checked += _selftest_check(failures, [one.path for one in deep_result.findings] == ["a/b/c/d/node_modules/at_cap"], f"depth cap boundary: expected only the depth-4 link, got {[one.path for one in deep_result.findings]}")
        checked += _selftest_check(failures, deep_result.unreadable == [], f"a plain file in a directory slot must not be unreadable, got {deep_result.unreadable}")
        checked += _selftest_check(failures, exit_code(deep_result) == 1, "the depth-4 finding must exit 1")
        clean_result = scan_result(workspace = clean_root, repos_scanned = 1)
        checked += _selftest_check(failures, exit_code(clean_result) == 0, "a clean result must exit 0")
        unreadable_result = scan_result(workspace = root, repos_scanned = 2, unreadable = ["/x/node_modules: Permission denied"])
        checked += _selftest_check(failures, unreadable_result.ok() is False, "unreadable paths must make ok false")
        checked += _selftest_check(failures, unreadable_result.error() is not None, "unreadable paths must produce an error field")
        checked += _selftest_check(failures, exit_code(unreadable_result) == 1, "an unreadable-only result must exit 1")
        unreadable_payload = unreadable_result.to_dict()
        checked += _selftest_check(failures, (unreadable_payload.get("ok") is False) and (unreadable_payload.get("error") is not None) and (unreadable_payload.get("findings") == []), "the JSON for unreadable paths must carry ok=false and a non-empty error")
        unreadable_text = render_text(unreadable_result)
        checked += _selftest_check(failures, "ERROR:" in unreadable_text, "the text report for unreadable paths must say ERROR")
        original_scan = scan_workspace

        def fake_scan(workspace: Path, repo: str | None = None) -> scan_result:
            return unreadable_result

        scan_workspace = fake_scan

        try:
            unreadable_rc = _quiet_main(["--workspace", str(root), "--json"])
        finally:
            scan_workspace = original_scan

        checked += _selftest_check(failures, unreadable_rc == 1, f"main() must exit 1 on an unreadable-only scan, got {unreadable_rc}")

    if failures:
        for one in failures:
            print(f"selftest FAIL: {one}", file = sys.stderr)

        print(f"farm-check selftest: {len(failures)} control(s) failed of {checked}", file = sys.stderr)
        return 1

    print(f"farm-check selftest OK: {checked} controls (pollution live+dangling detected, residue advisory, depth cap boundary pinned, plain-file slots ignored, unreadable is error+exit 1, clean stays green)")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
