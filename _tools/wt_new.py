#!/usr/bin/env python3
"""wt-new — the only sanctioned way to create a workspace worktree.

Invariants (AGENTS [[worktree]]):
  1. The main checkout `/mnt/codespace/<repo>` is read-only and stays on
     its trunk branch.  Its only permitted mutation is a fast-forward update.
  2. Every task gets a *new* worktree at `_worktree/<repo>/<slug>` on a new
     branch created from `origin/<trunk>`.  Reusing a path or branch is
     refused.  The trunk is derived from `origin/HEAD` (fallback `master`);
     most repos trunk on `master`, GitHub Pages repos on `main`.
  3. Dependencies are PRIVATE to each worktree. No node_modules or
     target/*/deps cache symlinks are created; every pnpm-lock.yaml root gets
     its own `pnpm install --frozen-lockfile --prefer-offline`, then the
     private gate verifies there is no shared cache view. Any failure removes
     the half-created worktree; `--skip-deps` is the explicit opt-out.
  4. Generated artifacts that fresh worktrees cannot materialize (gitignored
      build outputs in the main checkout — SEED_ARTIFACTS below) are seeded
      as symlinks best effort; a seed failure warns instead of rolling back.

Usage:
  python3 _tools/wt_new.py <repo> <slug> [--no-fetch] [--dry-run] [--skip-deps]

Exit codes: 0 success / 1 refused or failed / 2 usage.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Canonical spelling = /mnt/codespace (AGENTS-documented main checkout and
# worktree root). /mnt/work/codespace is a same-inode second spelling of the
# same tree; git string-compares the worktree's forward `.git` pointer against
# the git dir of the repo a later `worktree remove` runs in — and every
# recycle flow runs from the canonical main checkout. Creating with the other
# spelling shipped worktrees that needed `git worktree repair` before removal
# (three incidents: chest #2280 / #2281 / #2286 recycles, 2026-11-08/09).
#: The workspace root. Overridden only when the explicit test flag is set;
#: a shell profile that keeps exporting WT_NEW_TEST_SEAM would keep the override
#: live too, so the flag is opt-in per test run and never documented for use.
WORKSPACE = Path(os.environ.get("WT_NEW_WORKSPACE", "/mnt/codespace")) if os.environ.get("WT_NEW_TEST_SEAM") == "1" else Path("/mnt/codespace")
WORKTREES = WORKSPACE / "_worktree"
WT_LINK = WORKSPACE / "_tools" / "wt_link.py"
# Repository names may start with a dot: the org's own community-health repo is
# `.github`, and before this an agent had to fall back to a hand-made worktree
# for it — exactly the bypass the workspace forbids. The remaining rules
# (`..` and `/` checks below) still keep the name path-safe.
SLUG_RE = re.compile(r"^[.]?[A-Za-z0-9][A-Za-z0-9._-]*$")

# Generated artifacts that fresh worktrees need but cannot materialize on
# their own: they are gitignored build outputs living only in the main
# checkout's install face, and tests/typecheck import them (the chest webui
# protocol metas broke LoginView/RegisterView at import resolution twice,
# 2026-11-07). These are generated artifacts, not dependency caches, and are
# still seeded as symlinks from the main checkout; missing → skipped silently.
# The private dependency model deliberately does not create the old
# node_modules / target cache symlinks.
SEED_ARTIFACTS: dict[str, tuple[str, ...]] = {
    "shittim-chest": ("packages/webui/.generated",),
}


def git(args: list[str], cwd: Path, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout
    )


_PNPM_PRUNE_DIRS = (".git", "node_modules", "target", ".venv", ".pnpm-store", ".cache")


def pnpm_lock_roots(root: Path) -> list[Path]:
    """Every pnpm project root under *root* (directories holding a lockfile)."""
    roots: list[Path] = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _PNPM_PRUNE_DIRS]
        if "pnpm-lock.yaml" in files:
            roots.append(Path(current))
    return sorted(roots)


def install_private_dependencies(target: Path, roots: list[Path]) -> tuple[bool, str]:
    """Install each pnpm project into its own node_modules; never create links."""
    if not roots:
        return True, "no pnpm lock roots"
    pnpm = os.environ.get("WT_NEW_PNPM") or shutil.which("pnpm")
    if not pnpm:
        return False, "pnpm not found on PATH (install Node/pnpm or pass --skip-deps)"
    env = os.environ.copy()
    env["CI"] = "true"
    for root in roots:
        rel = root.relative_to(target) if root != target else Path(".")
        print(f"   deps: pnpm install --frozen-lockfile --prefer-offline ({rel})", file=sys.stderr)
        try:
            done = subprocess.run(
                [pnpm, "install", "--frozen-lockfile", "--prefer-offline"],
                cwd=root, env=env, capture_output=True, text=True, timeout=1800,
            )
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            return False, f"pnpm install timed out in {rel}: {out[-2000:]}"
        except OSError as exc:
            return False, f"cannot run pnpm in {rel}: {exc}"
        if done.returncode != 0:
            output = ((done.stdout or "") + "\n" + (done.stderr or "")).strip()
            return False, f"pnpm install failed in {rel} (rc {done.returncode}): {output[-4000:]}"
    return True, f"{len(roots)} pnpm lock root(s) installed privately"


def fail(msg: str) -> int:
    print(f"wt-new: {msg}", file=sys.stderr)
    return 1


def rollback(target: Path, slug: str, main_repo: Path, msg: str) -> int:
    """Remove a half-created worktree and its branch, then fail.

    The contract is "any step fails -> whole thing rolls back", and the
    2026-12-19 residue proved the old flow incomplete: `wt_link worktree`
    failing with rc 4 (its flock is wt_link's OWN, wt_link.py:1209-1225 -
    `git worktree remove --force` still answers rc 0 through a held flock)
    was IGNORED, and the old flow then EXITED 0 with the registration and
    branch still in place (delta repro: old rc=0 leaves both; this helper
    leaves neither). The prune clears a half-removed registration before
    `branch -D`, and every git call is best-effort so the cleanup cannot
    crash midway."""
    git(["worktree", "remove", "--force", str(target)], main_repo)
    git(["worktree", "prune"], main_repo)
    git(["branch", "-D", slug], main_repo)
    return fail(msg)


def index_only_pollution(main_repo: Path) -> list[str] | None:
    """Paths whose dirtiness is index-only, or None when anything is real dirt.

    The shape this exists for (2026-12-05): a session edited files in the main
    checkout and ran `git add`, then a fast-forward restored the CONTENT while
    the index kept the staged intermediate blobs. `git status` shows 62 `MM`
    entries, every worktree file byte-identical to `HEAD`, and `wt_new.py`
    fail-closes on a tree that in fact holds no changes at all.

    Rule: EVERY entry must be `MM` (staged hand, unstaged hand) AND the
    worktree file must hash to exactly its `HEAD:` blob. One deleted file, one
    untracked file, one genuine edit → None, and the caller keeps refusing.
    """
    # `-z`: NUL-separated, and — the reason it is here — paths are never
    # C-quoted. Without it a path with a space or a quote arrives as
    # `"a b.txt"` quotes included, `HEAD:"a b.txt"` does not resolve, and the
    # function answers None for a tree that is in fact clean — a silent
    # refusal to auto-clean (found in review, R2 S2).
    status = git(["status", "--porcelain", "-z", "--untracked-files=normal", "--no-renames"], main_repo)
    if status.returncode != 0:
        return None

    entries = [chunk for chunk in status.stdout.split("\0") if chunk]
    if not entries:
        return []

    paths: list[str] = []
    for entry in entries:
        code, _, path = entry[:2], entry[2:3], entry[3:]
        # `MM` is the only index-only shape; `??`, ` D`, `AD`, `TT`, `A ` and
        # friends all mean something the worktree really holds (or lost).
        if code != "MM":
            return None
        paths.append(path)

    for path in paths:
        head = git(["rev-parse", f"HEAD:{path}"], main_repo)
        if head.returncode != 0:
            return None
        work = git(["hash-object", "--", path], main_repo)
        if work.returncode != 0 or work.stdout.strip() != head.stdout.strip():
            return None

    # Every path hashed identical to HEAD, so the unstaged hand provably carries
    # no change. Requiring the INDEX to still differ from HEAD is the second,
    # kind-agnostic guard: `MM` only says "something sits in the index", and a
    # staged-then-`git add`-restored file reports `M ` while its index EQUALS
    # HEAD. Resetting such a path would be a formatting-only accident on a
    # tree that has nothing to clean, so it stays refused.
    for path in paths:
        staged = git(["rev-parse", f":{path}"], main_repo)
        head = git(["rev-parse", f"HEAD:{path}"], main_repo)
        if staged.returncode != 0 or head.returncode != 0:
            return None
        if staged.stdout.strip() == head.stdout.strip():
            return None

    return paths


def _selftest() -> int:
    """Offline assertions on throwaway repos (no network, no real checkout).

    Two lanes, because the whole point is the boundary: index-only pollution is
    cleared and goes on, while ANY real change still refuses. A check that only
    proved the first lane would turn `wt_new.py` into an auto-discarder of
    other people's work.
    """
    import shutil
    import tempfile

    ok = fail_count = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal ok, fail_count
        if cond:
            ok += 1
        else:
            fail_count += 1
            print(f"  FAIL: {msg}")

    def build(root: Path) -> Path:
        repo = root / "mainrepo"
        repo.mkdir(parents=True, exist_ok=True)
        for args in (
            ["init", "-q", "-b", "selftest"],
            ["config", "user.email", "selftest@localhost"],
            ["config", "user.name", "wt-new selftest"],
        ):
            git(args, repo)
        (repo / "a.txt").write_text("alpha\n")
        (repo / "b.txt").write_text("beta\n")
        git(["add", "a.txt", "b.txt"], repo)
        # The shared global hooks would refuse a commit in an unclassifiable
        # path (the documented sandbox rule); the fixture only needs the tree.
        commit = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "✨ Add fixture."],
            cwd=repo, capture_output=True, text=True,
        )
        if commit.returncode != 0:
            raise RuntimeError(f"fixture commit failed: {commit.stderr.strip()}")
        return repo

    def pollute(repo: Path) -> None:
        """The 2026-12-05 shape: edit, `git add`, then restore the content.

        A DISTINCT marker per file, because staging and then restoring the very
        same text leaves git reporting nothing at all — the incident needs the
        intermediate blob to differ from HEAD for the index to hold an entry.
        """
        (repo / "a.txt").write_text("staged intermediate A\n")
        (repo / "b.txt").write_text("staged intermediate B\n")
        git(["add", "a.txt", "b.txt"], repo)
        (repo / "a.txt").write_text("alpha\n")
        (repo / "b.txt").write_text("beta\n")

    run = Path(tempfile.mkdtemp(prefix="wt-new-selftest-"))
    try:
        # 1-3: index-only pollution is detected, cleared, and the tree goes clean
        repo = build(run / "only-index")
        check(index_only_pollution(repo) == [], "clean tree misread as index-only")
        pollute(repo)
        status = git(["status", "--porcelain"], repo).stdout.strip().splitlines()
        paths = index_only_pollution(repo)
        # Exactly the incident set: both files, neither more nor fewer.
        check(isinstance(paths, list) and sorted(paths) == ["a.txt", "b.txt"],
              f"index-only pollution not recognised: {paths}")
        check(clear_index_only_pollution(repo, "fixture") is True,
              "index-only pollution was not cleared")
        check(git(["status", "--porcelain"], repo).stdout.strip() == "",
              f"tree still dirty after clearing: {git(['status', '--porcelain'], repo).stdout!r}")
        check((repo / "a.txt").read_text() == "alpha\n",
              "clearing changed worktree content")

    # 3b: a path git would C-quote (a space, a quote) must still be read as
    # itself — without `-z` porcelain hands back `"a b.txt"` quotes included,
    # `HEAD:` does not resolve, and the tree reads as None (a silent refusal
    # to auto-clean). MUT:quoted-path — drop `-z` and this reds.
        quoted = build(run / "quoted-path")
        for name in ("a b.txt", 'we"ird.txt'):
            (quoted / name).write_text("committed\n")
        git(["add", "--", "a b.txt", 'we"ird.txt'], quoted)
        commit_q = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "✨ Add quoted fixture."],
            cwd=quoted, capture_output=True, text=True,
        )
        if commit_q.returncode != 0:
            raise RuntimeError(f"quoted fixture commit failed: {commit_q.stderr.strip()}")
        for name in ("a b.txt", 'we"ird.txt'):
            (quoted / name).write_text("staged intermediate\n")
        git(["add", "--", "a b.txt", 'we"ird.txt'], quoted)
        for name in ("a b.txt", 'we"ird.txt'):
            (quoted / name).write_text("committed\n")
        paths_q = index_only_pollution(quoted)
        # `-z` strips the quotes, so the paths come back exactly as spelled;
        # the assertion names both spellings verbatim (space sorts before quote).
        check(isinstance(paths_q, list) and sorted(paths_q) == ["a b.txt", 'we"ird.txt'],
              f"C-quoted paths not read as themselves: {paths_q!r}")

    # 4-6: a REAL change keeps refusing, whichever hand holds it
        real = build(run / "real-edit")
        (real / "a.txt").write_text("genuinely new\n")
        git(["add", "a.txt"], real)
        check(index_only_pollution(real) is None,
              "a genuine staged edit was read as index-only")
        check(clear_index_only_pollution(real, "fixture") is False,
              "a genuine staged edit was cleared")
        check((real / "a.txt").read_text() == "genuinely new\n",
              "a genuine edit lost its content")

        # 7: the same with the edit only in the worktree (unstaged)
        unstaged = build(run / "unstaged")
        (unstaged / "b.txt").write_text("genuinely new\n")
        check(index_only_pollution(unstaged) is None,
              "an unstaged edit was read as index-only")

        # 8: a deletion is never index-only
        deleted = build(run / "deleted")
        git(["add", "a.txt"], deleted)
        (deleted / "a.txt").unlink()
        git(["rm", "--cached", "-q", "a.txt"], deleted)
        check(index_only_pollution(deleted) is None,
              "a deletion was read as index-only")

        # 9: an untracked file is never index-only
        untracked = build(run / "untracked")
        (untracked / "c.txt").write_text("new\n")
        check(index_only_pollution(untracked) is None,
              "an untracked file was read as index-only")
    finally:
        shutil.rmtree(run, ignore_errors=True)

    # 10: the actionable end of the *accept-any-status* mutation — a clean
    # `M  b.txt` entry has content identical to HEAD yet is NOT proof of an
    # index-only accident. An "accept anything" detector answers True here and
    # the worktree below absorbs it; we require False and the content intact.
    half_indexed = build(run / "half-indexed")
    (half_indexed / "b.txt").write_text("genuinely new\n")
    git(["add", "b.txt"], half_indexed)
    check(index_only_pollution(half_indexed) is None,
          "a half-indexed entry was read as index-only")
    check(clear_index_only_pollution(half_indexed, "fixture") is False,
          "a half-indexed entry was cleared")
    check((half_indexed / "b.txt").read_text() == "genuinely new\n",
          "a half-indexed entry lost its content")

    # 11: a clean `M ` whose WORKTREE side was then reverted to HEAD is still
    # not index-only (the staged hand differs) — the guard is the MM shape,
    # not the content compare.
    # 12: reverting a staged edit with `git checkout --` gives `MM` (which the
    # detector DOES clear — that shape is indistinguishable from the incident),
    # but a filesystem-level revert — the edit replaced without touching the
    # index — leaves the working side matching something other than the staged
    # blob. Either way the CONTENT COMPARE is what separates "the worktree
    # really holds this" from "only the index moved", so a detector that skips
    # it must still refuse the MM shape whose worktree content differs from
    # HEAD. Pinned below via a genuine edit that is then half-reverted.
    partial = build(run / "partial")
    (partial / "a.txt").write_text("staged intermediate\n")
    git(["add", "a.txt"], partial)
    # Both hands now differ from HEAD, but only one file is polluted.
    (partial / "a.txt").write_text("worktree only\n")
    check(index_only_pollution(partial) is None,
          "a partly-staged edit was read as index-only")
    check(clear_index_only_pollution(partial, "fixture") is False,
          "a partly-staged edit was cleared")
    check((partial / "a.txt").read_text() == "worktree only\n",
          "a partly-staged edit lost content")

    # 13-15: the refusals survive the other polluting shapes, so clearing never
    # becomes a general "reset and carry on".
    for name, mutate in (
        ("untracked-dir", lambda p: (p / "sub").mkdir() or (p / "sub" / "x.txt").write_text("x\n")),
        ("deleted-worktree", lambda p: (p / "a.txt").unlink()),
    ):
        repo_shape = build(run / name)
        pollute(repo_shape)
        mutate(repo_shape)
        check(index_only_pollution(repo_shape) is None,
              f"{name}: pollution still cleared alongside a real change")

    # Witness for the two shape guards (`MM`, index != HEAD): the incident
    # fixture is accepted, so both guards ARE satisfiable by it. Without this
    # an "accept everything" detector HIDES these guards instead of failing
    # them — the baseline accept below is what makes that mutation visible.

    # 16-17: the CONTENT compare is the guard that separates "the worktree
    # really holds this" from "only the index moved". Hostile on purpose: the
    # fixture is the INCIDENT shape (both hands look clearable) but one file's
    # worktree side was then written with same-length different bytes, so a
    # size-only or non-comparing detector would reset it away.
    content_guard = build(run / "content-guard")
    (content_guard / "d.txt").write_text("delta\n")
    (content_guard / "e.txt").write_text("epsilon\n")
    git(["add", "d.txt", "e.txt"], content_guard)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "\u2728 Add d e."],
        cwd=content_guard, capture_output=True, text=True,
    )
    (content_guard / "d.txt").write_text("staged intermediate D\n")
    (content_guard / "e.txt").write_text("staged intermediate E\n")
    git(["add", "d.txt", "e.txt"], content_guard)
    (content_guard / "d.txt").write_text("delta\n")       # restored
    (content_guard / "e.txt").write_text("epsilOn\n")     # same length, edited
    check(index_only_pollution(content_guard) is None,
          "a differing worktree file was read as index-only")
    check(clear_index_only_pollution(content_guard, "fixture") is False,
          "a differing worktree file was cleared")
    check((content_guard / "e.txt").read_text() == "epsilOn\n",
          "a differing worktree file lost content")

    # 13-14: the rollback contract (the 2026-12-19 residue — wt-link rc 4
    # left the registration + branch behind): the helper removes the worktree
    # AND the branch, best-effort, without crashing.
    rb_repo = build(run / "rollback")
    rb_target = run / "rollback-tree"
    added_rb = git(["worktree", "add", "-b", "rb-slug", str(rb_target), "HEAD"], rb_repo)
    check(added_rb.returncode == 0, "fixture worktree add failed")
    check((rb_target / ".git").exists(), "fixture worktree registered")
    rc = rollback(rb_target, "rb-slug", rb_repo, "fixture rollback")
    check(rc == 1, "rollback reports the failure it carries")
    check(not (rb_target / ".git").exists(), "rollback removed the worktree")
    check(git(["branch", "--list", "rb-slug"], rb_repo).stdout.strip() == "",
          "rollback removed the branch")

    # 15: the prune is load-bearing when `worktree remove --force` CANNOT run
    # - the LOCK-BUSY residue shape: the target dir made unremovable, the
    # remove fails (permission denied), the registration survives, and
    # without `worktree prune` the branch -D cannot clear a branch that is
    # still formally checked out. MUT:rollback-prune - removing the prune
    # call reddens the branch check below.
    rb2_repo = build(run / "rollback-stale")
    rb2_target = run / "rollback-stale-tree"
    added2 = git(["worktree", "add", "-b", "rb2-slug", str(rb2_target), "HEAD"], rb2_repo)
    check(added2.returncode == 0, "fixture worktree add failed")
    os.chmod(rb2_target, 0o000)
    rc3 = rollback(rb2_target, "rb2-slug", rb2_repo, "stale registration rollback")
    check(rc3 == 1, "rollback reports its failure")
    check(git(["branch", "--list", "rb2-slug"], rb2_repo).stdout.strip() == "",
          "prune cleared the stale registration before branch -D")
    os.chmod(rb2_target, 0o755)

    # 16: private pnpm dependency install. Every lock root (including nested
    # projects) gets its own install; node_modules/target and .git trees are
    # pruned; a failing root stops the run; no cache symlinks are created.
    run.mkdir(parents=True, exist_ok=True)
    dep_fixture = run / "dep-fixture"
    nested = dep_fixture / "packages" / "webui"
    (dep_fixture / "node_modules").mkdir(parents=True)
    nested.mkdir(parents=True)
    (dep_fixture / "node_modules" / "pnpm-lock.yaml").write_text("ignored\n")
    (dep_fixture / "pnpm-lock.yaml").write_text("lockfileMarker: root\n")
    (nested / "pnpm-lock.yaml").write_text("lockfileMarker: nested\n")
    (dep_fixture / "target").mkdir()
    (dep_fixture / "target" / "pnpm-lock.yaml").write_text("ignored\n")
    roots = pnpm_lock_roots(dep_fixture)
    rel_roots = [str(p.relative_to(dep_fixture)) for p in roots]
    check(rel_roots == [".", "packages/webui"],
          f"pnpm lock roots must include nested projects and prune node_modules/target: {rel_roots}")
    fake_log = run / "fake-pnpm.log"
    fake_pnpm = run / "fake-pnpm"
    fake_pnpm.write_text(
        "#!/bin/sh\n"
        f"printf '%s|%s\\n' \"$PWD\" \"$*\" >> '{fake_log}'\n"
        "case \"$PWD\" in *\"${FAKE_PNPM_FAIL_SUFFIX:-__never__}\")\n"
        "  echo 'fake pnpm failure' >&2; exit 7;;\n"
        "esac\n"
        "mkdir -p node_modules || exit 9\n"
        "exit 0\n",
        encoding="utf-8",
    )
    os.chmod(fake_pnpm, 0o755)
    saved_env = {k: os.environ.get(k) for k in ("WT_NEW_PNPM", "FAKE_PNPM_FAIL_SUFFIX")}
    try:
        os.environ["WT_NEW_PNPM"] = str(fake_pnpm)
        os.environ.pop("FAKE_PNPM_FAIL_SUFFIX", None)
        installed, note = install_private_dependencies(dep_fixture, roots)
        check(installed and len(roots) == 2, f"private pnpm install must succeed for both roots: {note}")
        check((dep_fixture / "node_modules").is_dir() and not (dep_fixture / "node_modules").is_symlink(),
              "the root node_modules must be a real directory")
        check((nested / "node_modules").is_dir() and not (nested / "node_modules").is_symlink(),
              "the nested node_modules must be a real directory")
        logged = fake_log.read_text().splitlines()
        check(len(logged) == 2 and all("install --frozen-lockfile --prefer-offline" in line for line in logged),
              f"both lock roots must get frozen prefer-offline installs: {logged}")

        os.environ["FAKE_PNPM_FAIL_SUFFIX"] = "packages/webui"
        installed, note = install_private_dependencies(dep_fixture, roots)
        check(not installed and "packages/webui" in note and "rc 7" in note,
              f"a failing nested install must stop and report its root: {note}")

        os.environ["WT_NEW_PNPM"] = str(run / "no-such-pnpm")
        installed, note = install_private_dependencies(dep_fixture, roots)
        check(not installed and "cannot run pnpm" in note,
              f"a missing pnpm binary must fail closed: {note}")

        # MUT:pnpm-not-found-fail-closed -- dropping the "if not pnpm" guard
        # hands None to subprocess.run and crashes outside the (TimeoutExpired,
        # OSError) handler; no WT_NEW_PNPM and no pnpm on PATH must return the
        # fail-closed message instead.
        saved_path = os.environ.get("PATH")
        try:
            os.environ.pop("WT_NEW_PNPM", None)
            empty_path = run / "empty-path"
            empty_path.mkdir()
            os.environ["PATH"] = str(empty_path)
            installed, note = install_private_dependencies(dep_fixture, roots)
            check(not installed and "pnpm not found on PATH" in note,
                  f"a PATH without pnpm must fail closed: {note}")
        finally:
            if saved_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = saved_path
    finally:
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    shutil.rmtree(run, ignore_errors=True)
    print(f"wt-new selftest: {ok} ok, {fail_count} fail")
    return 0 if fail_count == 0 else 1


def clear_index_only_pollution(main_repo: Path, repo: str) -> bool:
    """Reset the index when the dirt is index-only. True when cleared."""
    paths = index_only_pollution(main_repo)
    if not paths:
        return False
    # `--mixed` touches the index only: the worktree files already equal HEAD,
    # so this cannot lose content (the 2026-12-05 incident was exactly this
    # cleanup performed by hand).
    reset = git(["reset", "--mixed", "-q"], main_repo)
    if reset.returncode != 0:
        print(f"wt-new: WARN index reset failed: {reset.stderr.strip()}", file=sys.stderr)
        return False
    print(
        f"[wt-new] cleared index-only pollution on {repo} "
        f"({len(paths)} entries; worktree == HEAD)"
    )
    return True


def main() -> int:
    ap = argparse.ArgumentParser(prog="wt-new")
    ap.add_argument("repo")
    ap.add_argument("slug")
    ap.add_argument("--no-fetch", action="store_true", help="skip git fetch (offline)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    ap.add_argument("--skip-deps", action="store_true",
                    help="skip the private pnpm installs (explicit opt-out; never falls back to cache links)")
    ap.add_argument("--selftest", action="store_true",
                    help="run the offline assertions instead of creating a worktree")
    ap.add_argument("--owner", default=None,
                    help="who asked for this worktree; recorded in its owner marker")
    ap.add_argument("--claim", default=None, metavar="REPO:DOMAIN",
                    help="the claim this worktree belongs to; recorded verbatim in the marker")
    # --selftest needs no repo/slug.
    if "--selftest" in sys.argv[1:]:
        a = ap.parse_args(["fixture", "fixture", "--selftest"])
        return _selftest()
    a = ap.parse_args()

    if not SLUG_RE.match(a.repo) or ".." in a.repo or "/" in a.repo:
        return fail(f"非法 repo：{a.repo!r}（只允许字母数字 . _ -）")
    if not SLUG_RE.match(a.slug) or ".." in a.slug or "/" in a.slug:
        return fail(f"非法 slug：{a.slug!r}（只允许字母数字 . _ -）")
    if a.slug in ("master", "main"):
        return fail("worktree 分支不能叫 master/main")

    main_repo = (WORKSPACE / a.repo).resolve() if (WORKSPACE / a.repo).is_symlink() else WORKSPACE / a.repo
    if not (main_repo / ".git").is_dir():
        return fail(f"主 checkout 不存在：{main_repo}")
    target = WORKTREES / a.repo / a.slug
    if target.exists() or target.is_symlink():
        return fail(f"worktree 已存在：{target}（新建模式禁止复用；换 slug 或先清理）")

    top = git(["rev-parse", "--show-toplevel"], main_repo)
    if top.returncode != 0 or Path(top.stdout.strip()) != main_repo:
        return fail(f"不是预期的主 checkout：{main_repo}（{top.stderr.strip()}）")

    # Trunk branch = the remote's default (origin/HEAD); fall back to master.
    # Both master-trunk and main-trunk repos must pass the same invariants.
    trunk = "master"
    head_ref = git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], main_repo)
    if head_ref.returncode != 0:
        # origin/HEAD is unset after some clone flows (easy-hydro-stations-2
        # shipped without it). Local-only derivation: when the remote tracks
        # exactly one trunk-ish branch, that is the trunk. (`remote show`
        # would name it too, but it is a network call — wt_new must work
        # offline with --no-fetch.)
        refs = git(
            ["for-each-ref", "refs/remotes/origin/", "--format=%(refname:short)"],
            main_repo,
        )
        if refs.returncode == 0:
            names = [line.strip() for line in refs.stdout.splitlines() if line.strip()]
            trunks = [n[len("origin/"):] for n in names if n[len("origin/"):] in ("master", "main")]
            if len(trunks) == 1:
                trunk = trunks[0]
    else:
        candidate = head_ref.stdout.strip()
        if candidate.startswith("origin/") and candidate[len("origin/"):]:
            trunk = candidate[len("origin/"):]

    branch = git(["symbolic-ref", "--short", "HEAD"], main_repo)
    if branch.returncode != 0 or branch.stdout.strip() != trunk:
        return fail(
            f"主 checkout 必须在 {trunk}（origin/HEAD），当前为 {branch.stdout.strip() or 'detached'}；"
            f"先 `git -C {main_repo} checkout {trunk}`"
        )

    dirty = git(["status", "--porcelain", "--untracked-files=normal"], main_repo)
    if dirty.returncode != 0:
        return fail(f"无法读取主 checkout 状态：{dirty.stderr.strip()}")
    if dirty.stdout.strip():
        # Index-only pollution (a stray `git add` whose content a later
        # fast-forward restored) is not a dirty tree: clear it and continue.
        # Anything a worktree really holds — or really lost — still refuses.
        if not clear_index_only_pollution(main_repo, a.repo):
            dirty = git(["status", "--porcelain", "--untracked-files=normal"], main_repo)
            return fail(
                "主 checkout 必须干净（含未跟踪文件）；改动一律放到 worktree：\n"
                + "\n".join(dirty.stdout.splitlines()[:10])
            )

    if not a.no_fetch and not a.dry_run:
        fetched = git(["fetch", "origin", "--prune"], main_repo, timeout=180)
        if fetched.returncode != 0:
            detail = (
                fetched.stderr.strip().splitlines()[-1]
                if fetched.stderr.strip()
                else "git fetch failed"
            )
            print(
                f"wt-new: WARN git fetch 失败，继续使用本地 origin/{trunk}：{detail}",
                file=sys.stderr,
            )

    remote = git(["rev-parse", "--verify", f"refs/remotes/origin/{trunk}"], main_repo)
    if remote.returncode != 0:
        return fail(f"找不到 origin/{trunk}；先 fetch 或检查 remote")

    counts = git(["rev-list", "--left-right", "--count", f"{trunk}...origin/{trunk}"], main_repo)
    if counts.returncode != 0:
        return fail(f"无法比较 {trunk}/origin/{trunk}：{counts.stderr.strip()}")
    ahead, behind = (int(x) for x in counts.stdout.split())
    if ahead:
        return fail(f"主 checkout 的 {trunk} 有 {ahead} 个本地提交；主仓禁止提交，请人工处理")
    if behind:
        if a.dry_run:
            print(f"wt-new: DRY-RUN 会先 fast-forward {trunk}（落后 {behind} 个提交）")
        else:
            ff = git(["merge", "--ff-only", f"origin/{trunk}"], main_repo)
            if ff.returncode != 0:
                return fail(f"{trunk} fast-forward 失败：{ff.stderr.strip()}")

    if git(["show-ref", "--verify", "--quiet", f"refs/heads/{a.slug}"], main_repo).returncode == 0:
        return fail(f"本地分支已存在：{a.slug}（新建模式禁止复用；换 slug）")

    if a.dry_run:
        print(f"wt-new: DRY-RUN 将创建 {target}（branch {a.slug} from origin/{trunk}）")
        return 0

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return fail(f"无法创建 worktree 父目录 {target.parent}: {exc}")
    added = git(["worktree", "add", "-b", a.slug, str(target), f"origin/{trunk}"], main_repo)
    if added.returncode != 0:
        return fail(f"git worktree add 失败：{added.stderr.strip()}")

    # Registration spelling guard: the forward `<target>/.git` pointer must
    # name THIS repo's git dir exactly as spelled above — `worktree remove`
    # string-compares it against the git dir of the invoking checkout (the
    # canonical /mnt/codespace main checkout, where every recycle flow runs).
    # Normalize at birth and verify through git's own view; any failure rolls
    # back into the existing half-created-worktree path below.
    expected_gitdir_line = f"gitdir: {main_repo / '.git' / 'worktrees' / a.slug}\n"
    dot_git_file = target / ".git"
    try:
        actual = dot_git_file.read_text(encoding="utf-8")
        if actual != expected_gitdir_line:
            dot_git_file.write_text(expected_gitdir_line, encoding="utf-8")
            print("wt-new: normalized worktree registration spelling", file=sys.stderr)
    except OSError as exc:
        return rollback(target, a.slug, main_repo, f"worktree 注册指针不可读写，已回滚：{exc}")
    listed = git(["worktree", "list", "--porcelain"], main_repo)
    if listed.returncode != 0 or f"worktree {target}\n" not in listed.stdout:
        return rollback(target, a.slug, main_repo, "worktree 注册校验失败（git worktree list 未按写入拼写解析），已回滚")

    # Private dependency view: no node_modules or target/*/deps symlinks.
    # Each pnpm lock root gets its own install; verification is still the
    # contract, and any failure removes the half-created worktree.
    lock_roots = pnpm_lock_roots(target)
    if a.skip_deps:
        deps_note = "private pnpm install skipped by --skip-deps"
        print(f"[wt-new] {deps_note}: {len(lock_roots)} pnpm lock root(s)", file=sys.stderr)
    else:
        installed, deps_note = install_private_dependencies(target, lock_roots)
        if not installed:
            return rollback(target, a.slug, main_repo, f"私有依赖安装失败，已回滚 {target}：{deps_note}")
    verify_cmd = [sys.executable, str(WT_LINK), "verify", str(target), "--private"]
    if not a.skip_deps:
        verify_cmd.append("--require-real-node-modules")
    verified = subprocess.run(verify_cmd, capture_output=True, text=True, timeout=180)
    print(verified.stdout.strip())
    if verified.returncode != 0:
        if verified.stderr.strip():
            print(verified.stderr.strip(), file=sys.stderr)
        # Do not leave a half-usable worktree behind.
        return rollback(target, a.slug, main_repo, f"private 依赖门禁失败，已回滚 {target}")

    # Seed generated artifacts (best effort — a failure here is a warning,
    # not a rollback: the affected tests fail loudly at import resolution and
    # the agent can copy manually, which is what happened before the table).
    seeded: list[str] = []
    for rel in SEED_ARTIFACTS.get(a.repo, ()):
        src = main_repo / rel
        dst = target / rel
        if dst.exists() or dst.is_symlink():
            continue
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            dst.symlink_to(src, target_is_directory=True)
            seeded.append(rel)
        except OSError as exc:
            print(f"⚠️ 生成物播种失败（可手动拷贝 {src} → {dst}）: {exc}", file=sys.stderr)
    if seeded:
        print(f"   seeds: {', '.join(seeded)} (from {main_repo})")

    head = git(["rev-parse", "--short", "HEAD"], target)
    print(f"✅ worktree ready: {target}")
    print(f"   branch {a.slug} @ {head.stdout.strip()} (origin/{trunk})")
    print(f"   deps: {len(lock_roots)} pnpm lock root(s): {deps_note}; no shared cache links")
    mark_owner(target, a.repo, a.slug, a.owner, a.claim)
    return 0


def mark_owner(target: Path, repo: str, slug: str, owner: str | None, claim: str | None = None) -> None:
    """Record who asked for this worktree, in its own git admin directory.

    Never fatal and never a rollback: the worktree is complete and usable by
    the time this runs, so a missing or unwritable marker downgrades to a
    warning on stderr. The helper is loaded by FILE PATH from the first
    checkout that actually contains it (``_devtools_src``), so a devtools
    installed elsewhere on ``sys.path`` cannot stand in for the one being
    asked for. Nothing here writes to stdout, which keeps the command's
    contract — everything except the summary goes to stderr.

    The record always carries this process's session identity even when no
    ``--claim`` was passed: the claim block is optional, the session is not.
    The recycle gate compares that session id against the session asking to
    delete the tree, so a record without one makes the ownership check
    structurally unreachable for every tree created through this script —
    which was PR-2's round-1 finding, and is why this is a line the caller
    cannot turn off rather than a flag.
    """
    try:
        source = _devtools_src()
        if source is None:
            raise FileNotFoundError("celestia_devtools/vcs/wt_ledger.py not found in any known layout")
        wt_ledger = _load_ledger(source)
        pair = claim.split(":", 1) if (claim and ":" in claim) else None
        record = wt_ledger.build_owner_record(repo, slug, target, label = owner, claim = tuple(pair) if pair else None, head = git(["rev-parse", "HEAD"], target).stdout.strip())
        written = wt_ledger.write_owner(target, record)
        for note in written.get("notes") or []:
            print(f"[wt-new] WARN owner marker: {note}", file=sys.stderr)
        if written.get("primary") is None:
            errors = "; ".join(str(error) for error in written.get("errors") or []) or "unknown error"
            print(f"[wt-new] WARN owner marker not written: {errors}", file=sys.stderr)
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception as exc:  # noqa: BLE001 — create must never fail on bookkeeping
        print(f"[wt-new] WARN owner marker skipped: {exc}", file=sys.stderr)


#: Where a celestia-devtools checkout may sit relative to this script. The
#: workspace calls it through ``<root>/_tools/wt_new.py`` (sibling checkout),
#: while a celestia-devtools worktree has it at ``<repo>/_tools/wt_new.py``
#: (parent checkout).
DEVTOOLS_LAYOUTS = (
    Path(os.path.join("..", "celestia-devtools", "src")),
    Path(os.path.join("..", "src")),
)

#: Set once per process so repeated calls in one process reuse the loaded module.
_LEDGER_CACHE: dict[str, object] = {}


def _devtools_src() -> Path | None:
    """The first checkout that actually has ``celestia_devtools/vcs/wt_ledger.py``.

    Candidates in order: ``$CELESTIA_DEVTOOLS_SRC``, then the two layouts above.
    Existence of the file is the test — a directory that merely exists (an empty
    ``src``) must not win, which is what makes the negative controls real.
    """
    candidates = []
    explicit = os.environ.get("CELESTIA_DEVTOOLS_SRC")
    if explicit:
        candidates.append(Path(explicit))
    script_dir = Path(__file__).resolve().parent
    candidates.extend((script_dir / relative).resolve() for relative in DEVTOOLS_LAYOUTS)
    for candidate in candidates:
        if (candidate / "celestia_devtools" / "vcs" / "wt_ledger.py").is_file():
            return candidate
    return None


def _load_ledger(source: Path):
    """Load ``wt_ledger.py`` from ``source`` by file path.

    ``importlib.import_module(name, anchor)`` does NOT restrict an absolute
    name to the anchor — it only anchors relative imports — so the module is
    loaded by path instead, without touching ``sys.path`` and without running
    the package ``__init__``.
    """
    key = str(source)
    cached = _LEDGER_CACHE.get(key)
    if cached is not None:
        return cached
    path = source / "celestia_devtools" / "vcs" / "wt_ledger.py"
    spec = importlib.util.spec_from_file_location("celestia_wt_ledger_marker", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _LEDGER_CACHE[key] = module
    return module


if __name__ == "__main__":
    raise SystemExit(main())
