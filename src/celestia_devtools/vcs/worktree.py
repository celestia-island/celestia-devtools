#!/usr/bin/env python3
"""Git worktree management — Python port of the former bash recipes.

Linked working trees that share one ``.git`` directory. Each worktree is an
independent checkout at ``../<repo>-<name>`` with its own branch, index, and
files. Rationale: different PRs need different cargo ``[patch]`` graphs, and
switching a worktree is ``cd``, not a rebuild storm.

Commands (dispatched on ``sys.argv[0]``, mirroring the mock-* pattern)::

    celestia-devtools worktree-create <name> [base=master]  # + cargo patch re-register
    celestia-devtools worktree-remove <repo> <slug> [--force-owner] [--detach-ok]
                                    [--legacy-untagged=reclaim] [--dry-run]
    git worktree list                                     # (linewise recipe)

``worktree-remove`` takes ``<repo> <slug>`` rather than a name relative to the
current directory. Until 2026-12-09 it computed ``../<repo>-<name>`` and called
``git worktree remove --force`` with nothing in between, which is the shape that
emptied two repositories' worktrees in the 2026-12-08 incident. It now resolves
``<workspace>/_worktree/<repo>/<slug>`` and hands the decision to
:func:`celestia_devtools.vcs.wt_cleanup.redline` - claim, processes inside the
tree, owner record, session, detached HEAD - before anything is deleted, and it
records the outcome in the recycle audit trail. Inside the workspace this is the
one explicit, compliant way to recycle a single tree; outside it (no
``<workspace>/_worktree`` layout) the old neighbour-directory form still works
and the gates still apply, with the tree read from ``git worktree list``.

The default base is ``master`` because ``dev`` is retired (workspace AGENTS
"branch model"); before 2026-10-24 this command defaulted to the forbidden
branch and produced worktrees no workflow could merge. It also predates the
workspace's ``_tools/wt_new.py``, which is the *only* supported entry point for
this workspace (it verifies the main checkout is clean, fast-forwards master,
and builds the mandatory cache symlinks). This command remains for consumer
repositories outside the workspace, and prints a pointer at that entry point
when it detects the workspace layout.
"""

from __future__ import annotations
import os
import subprocess
import sys
from pathlib import Path
from celestia_devtools.vcs import wt_cleanup

def _git(*args: str, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output = capture, text = True)

def _repo_name() -> str | None:
    top = _git("rev-parse", "--show-toplevel")

    if top.returncode != 0:
        return None

    return Path(top.stdout.strip()).name

def _workspace_wt_new() -> str | None:
    """The workspace's sanctioned entry point, when this checkout looks like one.

    The celestia workspace forbids hand-made worktrees: ``_tools/wt_new.py``
    fetches, fast-forwards, refuses reuse, and builds the cache symlinks a build
    needs.  A consumer repository has no such tool, so this command keeps
    working there — but inside the workspace it should not be used.
    """
    top = _git("rev-parse", "--show-toplevel")

    if top.returncode != 0:
        return None

    candidate = Path(top.stdout.strip()).parent / "_tools" / "wt_new.py"
    return str(candidate) if candidate.is_file() else None

def _create(name: str, base: str) -> int:
    repo = _repo_name()

    if repo is None:
        print("error: not inside a git repository", file = sys.stderr)
        return 1

    sanctioned = _workspace_wt_new()

    if sanctioned is not None:
        print("error: this is a celestia workspace checkout — create worktrees with\n" f"  python3 {sanctioned} {repo} {name}\n" "which fast-forwards master, refuses reuse and builds the cache symlinks.", file = sys.stderr)
        return 2

    target = f"../{repo}-{name}"

    if Path(target).is_dir():
        print(f"worktree already exists: {target}")
        return 0

    # Ensure the base branch exists locally (fetch if only on remote).
    if (_git("rev-parse", "--verify", f"refs/heads/{base}").returncode != 0) and (_git("rev-parse", "--verify", f"refs/remotes/origin/{base}").returncode != 0):
        print(f"branch '{base}' not found locally or on origin", file = sys.stderr)
        return 1

    print(f"creating worktree {target} from {base}")
    added = _git("worktree", "add", "-b", name, target, f"origin/{base}")

    if added.returncode != 0:
        added = _git("worktree", "add", target, base)

    if added.returncode != 0:
        print(added.stderr, file = sys.stderr)
        return 1

    print(f"worktree ready: {target}")
    # Register cargo patches for the new directory, best-effort.
    subprocess.run([sys.executable, "-m", "celestia_devtools", "register-patches"], cwd = Path(target))
    return 0

def _workspace_root() -> Path | None:
    """``<root>`` when this checkout sits in a ``<root>_worktree`` lane."""
    top = _git("rev-parse", "--show-toplevel")

    if top.returncode != 0:
        return None

    candidate = Path(top.stdout.strip()).parent

    if (candidate / "_worktree").is_dir():
        return candidate

    return None

def _registered_worktree(path: Path) -> Path | None:
    """``path`` as git spells it in ``worktree list``, or ``None`` if unregistered."""
    listed = _git("worktree", "list", "--porcelain")

    if listed.returncode != 0:
        return None

    real = os.path.realpath(str(path))

    for line in listed.stdout.splitlines():
        if line.startswith("worktree "):
            registered = line[len("worktree "):].strip()

            if registered and (os.path.realpath(registered) == real):
                return Path(registered)

    return None

def _remove(target: Path, args: list[str]) -> int:
    """Recycle one worktree: the ownership gates first, then the removal."""
    registered = _registered_worktree(target)

    if registered is None:
        print(f"error: no worktree is registered at {target}", file = sys.stderr)
        return 1

    switches = wt_cleanup.switch_set(force_owner = "--force-owner" in args, detach_ok = "--detach-ok" in args, legacy_untagged = "reclaim" if "--legacy-untagged=reclaim" in args else None)
    dry_run = "--dry-run" in args
    outcome = wt_cleanup.lifecycle(registered, switches = switches, dry_run = dry_run)

    if outcome.get("blocked"):
        print(wt_cleanup.blocked_message(outcome["finding"], f"{registered.parent.name}/{registered.name}"), file = sys.stderr)
        return 3

    audit_note = outcome.get("audit") or "audit not written"

    if dry_run:
        print(f"(dry-run) would remove worktree: {registered} ({audit_note})")
        return 0

    if outcome.get("outcome") == "FAILED":
        print(f"error: git worktree remove refused {registered}", file = sys.stderr)
        return 1

    _git("worktree", "prune")
    print(f"removed worktree: {registered} ({audit_note})")
    return 0

def main() -> int:
    cmd = Path(sys.argv[0]).stem
    args = sys.argv[1:]

    if cmd == "worktree-create":
        if not args:
            print("usage: celestia-devtools worktree-create <name> [base=master]", file = sys.stderr)
            return 2

        return _create(args[0], args[1] if len(args) > 1 else "master")

    if cmd == "worktree-remove":
        positional = [item for item in args if not item.startswith("-")]
        flags = [item for item in args if item.startswith("-")]
        unknown = [item for item in flags if item not in ("--force-owner", "--detach-ok", "--legacy-untagged=reclaim", "--dry-run")]

        if unknown:
            print(f"error: unknown option(s): {' '.join(unknown)}", file = sys.stderr)
            return 2

        if len(positional) != 2:
            print("usage: celestia-devtools worktree-remove <repo> <slug> [--force-owner] [--detach-ok] [--legacy-untagged=reclaim] [--dry-run]", file = sys.stderr)
            return 2

        repo, slug = positional
        root = _workspace_root()

        if root is not None:
            target = root / "_worktree" / repo / slug
        else:
            # outside the workspace the tree is whatever git registered for the
            # neighbour-directory spelling the old form implied.
            target = Path(f"../{repo}-{slug}")

        if not target.is_dir():
            print(f"error: no worktree at {target}", file = sys.stderr)
            return 1

        return _remove(target, flags)

    print(f"error: unknown worktree command '{cmd}'", file = sys.stderr)
    return 2

if __name__ == "__main__":
    raise SystemExit(main())
