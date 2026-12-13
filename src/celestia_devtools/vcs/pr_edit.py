#!/usr/bin/env python3
"""Guarded ``pr edit --body-file`` — a PR body edit that proves what it wrote.

*Why this exists:* the org has had **two recorded PR-body cross-writes**, and
neither was stopped by a convention that every session had already agreed to
(2026-11-15 ``cherino#42`` was overwritten by another repo's ``hikari`` perfsec
body; 2026-11-27 ``hikari#1586`` was overwritten by ``chest#2866``'s content
through a shared ``/tmp/pr-body.md``).  Both sessions *believed* they were
compliant, which is the point: **compliance is conventional, not mechanical.**
A rule that lives only in each session's memory is a rule with no enforcement
path.  This command turns the two incident shapes into refusals the shell can
see:

1. **Repo is mandatory and explicit** (``--repo OWNER/NAME``, no fallback to the
   cwd's ``origin``).  The 11-15 write happened because a scripted
   ``gh pr edit <N> --body-file …`` ran without ``--repo`` in a checkout of a
   *different* repository, so PR number ``42`` resolved to ``cherino#42``
   instead of the intended PR.  A missing ``--repo`` is a refusal, never a
   guess: there is no cwd in which "the PR the caller meant" is knowable.
2. **The body file is owned by this target alone** (11-27).  The file's
   basename must carry the repo's name and the PR number (``hikari-1586-pr-body.md``,
   ``pr-2988-celestia-devtools-pr-body.md`` — either order, any separator).  A
   generic scratch path (``/tmp/pr-body.md``, ``body.md``, ``/dev/stdin``) is a
   refusal, because two lanes sharing one path is exactly how the second
   incident happened, and because the name is the only thing that says
   "nobody else owns these bytes".
3. **The write is read back and judged.**  Snapshot the old body → edit →
   re-read through the same ``gh pr view --json`` channel the body gate uses →
   assert that the new body carries ``--expect-marker``, that it *differs* from
   the snapshot, and that ``title`` and ``headRefName`` did not move.  A
   refusal here is the incident itself, caught in the same command that caused
   it rather than the next morning; both bodies' first lines are printed so the
   operator can restore the right one.
4. **The head is pinned when the caller knows it** (``--expect-head``): the
   pre-edit ``headRefOid`` must match, and the post-edit one must be unchanged.
   A body edit never moves the head, so a moved head means something else is
   writing to this PR at the same time.

Break-glass: :data:`BYPASS_ENV` (``CELESTIA_PR_EDIT_BYPASS=1``) forwards the
edit to the real ``gh`` after printing a loud warning.  It exists so a genuine
emergency is never bricked by this gate; it does not make the unguarded shape
correct, and the warning is printed on every use (the ``gh`` proxy path honours
the same variable, so a bypass set once covers both entry points).

CLI::

    celestia-devtools pr-edit --repo OWNER/NAME --pr N --body-file PATH \\
        --expect-marker STR [--expect-head SHA] [--dry-run] [--selftest]

Exit codes: 0 written and verified, 1 a refusal or a failed verification,
2 usage, 3 a repair was needed and failed (rc 2 from ``--dry-run``'s twin).

The ``gh`` proxy (:mod:`celestia_devtools.vcs.gh`) routes ``gh pr edit …
--body-file`` here, so an aliased ``gh`` cannot bypass these checks by habit;
plain ``gh pr edit`` (title / reviewers / labels) keeps forwarding untouched.
"""

from __future__ import annotations
import argparse
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Sequence

#: Environment variable that forwards a ``pr edit --body-file`` unguarded.
BYPASS_ENV = "CELESTIA_PR_EDIT_BYPASS"

#: Exit codes (documented in the module docstring and in ``--help``).
EXIT_REFUSED = 1
EXIT_USAGE = 2

#: How much of each body a recovery line shows.
_PREVIEW_CHARS = 160

#: Owner/name as GitHub accepts it; a bare name is refused because the whole
#: point of the flag is that the destination is stated in full.
_REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/[A-Za-z0-9._-]+$")

#: Paths whose basename carries no ownership even when it happens to be shaped
#: right: stdin / device nodes are shared by definition.
_SHARED_PATH_PREFIXES = ("/dev/",)

#: Repo names that carry typical host suffixes; a file that names the full
#: ``celestia-island-hikari`` still identifies the PR, so both spellings count.
_OWNER_SEPARATORS = ("-", "_", ".")

def bypass_active() -> bool:
    """True when the break-glass variable is set to anything but ``0``/empty."""
    value = os.environ.get(BYPASS_ENV, "").strip().lower()
    return value not in ("", "0", "false", "no")

def bypass_warning(target: str) -> str:
    """The loud line printed by every bypass path (proxy and subcommand)."""
    detail = f"⚠️  PR-EDIT GUARD BYPASSED via {BYPASS_ENV}={os.environ.get(BYPASS_ENV, '')} — forwarding {target} to the real gh with NO repo/body-path/readback checks."
    advice = "This is the exact shape of the 2026-11-15 and 2026-11-27 body cross-writes; unset the variable and use `celestia-devtools pr-edit` as soon as the emergency is over."
    return f"{detail} {advice}"

# ── refusal 1: the destination must be stated ────────────────────────────────

def repo_problems(repo: str | None) -> list[str]:
    """Why *repo* cannot identify a destination (empty = it can)."""
    mandatory = "--repo OWNER/NAME is mandatory — there is no cwd or origin fallback, because resolving a bare PR number against a checkout of a different repository is how cherino#42 was overwritten on 2026-11-15"
    shaped = f"--repo {repo!r} is not OWNER/NAME — pass the repo the PR lives in, e.g. --repo celestia-island/hikari"

    if not repo:
        return [mandatory]

    return [] if _REPO_RE.match(repo) else [shaped]

def repo_name(repo: str) -> str:
    """The ``NAME`` half of ``OWNER/NAME`` (lower case, as GitHub resolves it)."""
    return repo.split("/", 1)[-1].removesuffix(".git").lower()

# ── refusal 2: the body file belongs to this target ─────────────────────────

def _flatten(path: str) -> str:
    """Basename lowered, with the characters that separate words folded to ``-``.

    ``hikari_1586.md`` / ``hikari-1586.md`` / ``PR-1586-hikari.md`` all flatten
    to segments a name check can look at without caring about the author's
    separator choice.
    """
    base = Path(path.rstrip("/")).name.lower()
    return re.sub(r"[^a-z0-9]+", "-", base).strip("-")

def _body_path_refusal(resolved: str, name: str, pr: int) -> str:
    """The one refusal-2 wording (both acceptance rules below share it)."""
    return f"--body-file basename {Path(resolved).name!r} does not name the repo {name!r} — " f"the file must identify its target: <repo>-<pr>-pr-body.md (e.g. {name}-{pr}-pr-body.md). " "A generic scratch name is how hikari#1586 was overwritten by chest#2866's " "body on 2026-11-27"

def body_path_problems(path: str, repo: str, pr: int) -> list[str]:
    """Why *path* does not name this ``<repo>-<pr>`` target (empty = it does).

    The rule kills the 2026-11-27 collision: a generic scratch name
    (``/tmp/pr-body.md``) is shared state in practice, so the edit refuses
    before it writes.  Both orderings are accepted (``hikari-1586-…`` and
    ``pr-1586-hikari-…``) because either one identifies the target
    unambiguously; a file naming a *different* repo and PR is refused too — it
    is the 11-15 content, not just a sloppy name.

    A repo name that does not survive :func:`_flatten` unchanged (dots,
    underscores, a leading dot) is accepted only when the flattened name and
    the number OPEN the basename together, in either order (after an optional
    ``pr-`` or ``celestia-island-`` prefix):
    ``celestia-ac-cn-37-…`` and ``pr-37-celestia-ac-cn-…`` both pass, while
    ``celestia-ac-cn-pr-body.md`` (no number) and ``ac-cn-37-…`` (a truncation)
    do not.  Adjacency is what keeps two repos with overlapping flattened names
    apart — ``celestia-island.github.io`` flattens to
    ``celestia-island-github-io``, whose head is ``.github``'s ``github``, so a
    plain substring test would let the pages repo's body file satisfy
    ``.github``'s check.  A name that flattens to nothing is refused by name.
    """
    missing = ["--body-file is mandatory"]

    if not path:
        return missing

    resolved = os.path.abspath(path)

    if any(resolved.startswith(prefix) for prefix in _SHARED_PATH_PREFIXES):
        return [f"--body-file {path} is a shared device, not an owned file — write " f"<repo-name>-{pr}-pr-body.md to a private path first"]

    name = repo_name(repo)
    name_flat = _flatten(name)
    flat = _flatten(path)

    if not flat:
        return [f"--body-file {path!r} has no usable basename"]

    if not name_flat:
        # ``"" in flat`` is always true, so an empty flattening would void the
        # repo-name half of this gate for every path (a repo named ``.`` / ``..`` / ``---`` passes
        # ``_REPO_RE`` and would otherwise be accepted).
        return [f"--repo {repo!r} has no usable name — the body file cannot be tied to it"]

    if name_flat != name:
        # A name that does not survive flattening unchanged (dots, underscores, a
        # leading dot) is the class this gate began accepting; without it the four
        # dotted repos are structurally uneditable through the guarded path.
        # Its flattened form is a segment RUN that can prefix another repo's
        # flattened name — ``celestia-island.github.io`` flattens to
        # ``celestia-island-github-io``, whose head is ``.github``'s ``github``, so a
        # plain substring test lets the pages repo's body file satisfy
        # ``.github``'s check. Requiring the documented
        # ``<repo>-<pr>-pr-body.md`` shape with the NUMBER inside the match keeps
        # the acceptance narrow: no other repo's file arrives at this name and
        # this number by accident.
        # Anchored at the START of the basename, after the two optional prefixes
        # the docs allow: a SUFFIX match is the mirror of the prefix collision this
        # rule exists to stop (measured: `docs.celestia.world` accepted
        # `arona-docs-celestia-world-37-…` when the match was merely delimited).
        candidates = {flat}

        for prefix in ("pr-", "celestia-island-", "celestia-island-pr-"):
            if flat.startswith(prefix):
                candidates.add(flat[len(prefix):])

        heads = (f"{name_flat}-{pr}", f"{pr}-{name_flat}")

        if not any((candidate == head) or candidate.startswith(head + "-") for candidate in candidates for head in heads):
            return [_body_path_refusal(resolved, name, pr)]
    elif ("-".join(filter(None, ("celestia-island", name))) not in flat) and (name not in flat):
        return [_body_path_refusal(resolved, name, pr)]

    if not re.search(rf"(?<![0-9]){pr}(?![0-9])", flat):
        return [f"--body-file basename {Path(resolved).name!r} does not name PR {pr} — " f"expected {name}-{pr}-pr-body.md; a path shared between lanes is " "how the 2026-11-27 cross-write happened"]

    return []

# ── gh plumbing (subprocess — gh carries its own auth) ───────────────────────

def _gh(argv: list[str], runner = None) -> tuple[int, str, str]:
    """Run the REAL ``gh`` with *argv*; returns ``(rc, stdout, stderr)``, never raises.

    The binary is resolved through :func:`celestia_devtools.vcs.gh._real_gh`,
    not the bare word ``gh``: under the documented ``gh() { celestia-devtools
    gh "$@"; }`` alias a bare name would re-enter this proxy (harmless for
    ``pr view`` / ``pr edit``, but a pointless round trip that also hides which
    binary ran). Resolution is lazy and falls back to ``gh`` when the proxy
    module cannot supply one, so a standalone import keeps working.
    """
    call = runner or subprocess.run
    binary = _real_gh_binary()

    try:
        probe = call([binary, *argv], capture_output = True, text = True, encoding = "utf-8", errors = "replace", check = False)
    except OSError as exc:
        return 127, "", str(exc)

    return int(probe.returncode), probe.stdout or "", probe.stderr or ""

def _real_gh_binary() -> str:
    """The non-proxy ``gh`` path, or ``gh`` when the proxy module has none.

    Imported here rather than at module scope: :mod:`celestia_devtools.vcs.gh`
    imports THIS module at module scope (it delegates `pr edit --body-file`
    to :func:`main`), so a top-level import back would be a cycle. The lookup
    is one attribute read on an already-imported module after the first call.
    """
    from celestia_devtools.vcs.gh import _real_gh  # py-style-ok: no-block-imports: the lazy lookup that breaks the gh<->pr_edit module cycle (see the docstring)
    return _real_gh() or "gh"

def read_pr_state(repo: str, pr: int, runner = None) -> tuple[dict | None, list[str]]:
    """``title`` / ``body`` / ``headRefName`` / ``headRefOid`` of one PR.

    The same read the body gate does (``gh pr view --json …``) with the fields
    this guard compares; ``None`` + reasons when the PR cannot be read, because
    "cannot read" must never be judged as "unchanged".
    """
    rc, stdout, stderr = _gh(["pr", "view", str(pr), "--repo", repo, "--json", "title,body,headRefName,headRefOid"], runner = runner)

    if rc != 0:
        detail = (stderr or "").strip() or f"exit {rc}"
        return None, [f"gh pr view {pr} --repo {repo} failed ({detail}) — refusing to certify a PR state that could not be read"]

    try:
        parsed = json.loads(stdout or "{}")
    except json.JSONDecodeError as exc:
        return None, [f"gh pr view {pr} --repo {repo} returned non-JSON ({exc})"]

    if not isinstance(parsed, dict):
        return None, [f"gh pr view {pr} --repo {repo} returned {type(parsed).__name__}, not an object"]

    return parsed, []

def _same_head(a: str | None, b: str | None) -> bool:
    """Head comparison: a short prefix is accepted on either side."""
    left = (a or "").strip().lower()
    right = (b or "").strip().lower()

    if not left or not right:
        return False

    return left.startswith(right) or right.startswith(left)

def _preview(text: str | None) -> str:
    first = (text or "").splitlines()[0] if (text or "").strip() else "<empty body>"
    return first[:_PREVIEW_CHARS] + ("…" if len(first) > _PREVIEW_CHARS else "")

# ── the guarded edit ────────────────────────────────────────────────────────

def body_inline_problems(body: str | None) -> list[str]:
    """Why an INLINE body (``-b`` / ``--body``) cannot be written here (empty = it can).

    An inline body is the same write as ``--body-file`` with one thing less: a
    path this guard can check against the target.  Nothing proves whose bytes
    they are and nothing can be re-read as "the file this lane wrote", so the
    write is refused and the caller is pointed at the owned-file spelling.
    """
    refusal = "--body {preview!r} is an INLINE body — write it to an owned file named <repo>-<pr>-pr-body.md and pass --body-file, so the write has a path this guard can attribute to one PR"

    if body is None:
        return []

    preview = body[:60] + ("…" if len(body) > 60 else "")
    return [refusal.format(preview = preview)]

def _body_flag_tables() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The proxy's two body-flag tables (imported late: `gh` imports THIS module)."""
    from celestia_devtools.vcs.gh import BODY_FILE_FLAGS, BODY_INLINE_FLAGS  # py-style-ok: no-block-imports: the gh <-> pr_edit module cycle (gh delegates pr edit here at module scope)
    return BODY_FILE_FLAGS, BODY_INLINE_FLAGS

def unknown_body_flag_problems(extras: Sequence[str]) -> list[str]:
    """``--body…`` spellings this guard does not know how to check (empty = none).

    The proxy intercepts every ``--body*`` token, including spellings gh may add
    later. Reaching this function with one means the guard has no rule for it —
    it does not know whether it reads a file, takes stdin or writes inline — so
    the honest answer is a refusal that names the flag, not a forward.
    """
    return _unknown_body_flags(extras or ())

def _unknown_body_flags(extras: Sequence[str]) -> list[str]:
    """The refusal messages for the ``--body…`` spellings *extras* carries."""
    tables = _body_flag_tables()
    known = set(tables[0]) | set(tables[1])
    unknown = [extra for extra in (extras or ()) if extra.startswith("--body") and (extra not in known)]

    if not unknown:
        return []

    shapes = ", ".join(f"{extra[:60]!r}" for extra in unknown)
    return [f"{shapes} is a body flag this guard has no rule for (known: --body-file / -F, --body / -b) — write the body to an owned file and pass --body-file"]

def target_problems(extras: Sequence[str]) -> list[str]:
    """Why the positional target this call carried cannot be used (empty = it can).

    ``gh pr edit`` accepts a URL and a branch name positionally. The proxy
    reduces a URL to its ``/pull/<n>`` number before calling here, so an extra
    positional that reaches this function is a branch name — and a branch name
    is not a PR identity: gh resolves it against the remote, so the same name
    can mean different pull requests in different repositories. Refusing it by
    NAME is the difference between "usage: --pr is required" and a message that
    tells the caller what to pass instead.
    """
    shapes = ", ".join(f"{extra[:60]!r}" for extra in (extras or ()))
    return [] if not extras else [f"{shapes} was passed as the pull-request target — pass --pr <number> or a pull-request URL instead of a branch name, because a branch name resolves against whatever repository the caller happens to be in"]

def _refuse(kind: str, problems: Sequence[str], file = None) -> int:
    """Print one named refusal and return its exit code."""
    lines = [f"❌ {kind}: {problem}" for problem in problems]

    for line in lines:
        print(line, file = file or sys.stderr)

    return EXIT_REFUSED

def guarded_edit(repo: str, pr: int, body_path: str | None, expect_marker: str, *, expect_head: str | None = None, dry_run: bool = False, runner = None, body: str | None = None) -> int:
    """Snapshot → edit → read back → assert.  Returns the exit code.

    Every refusal names itself (:data:`REFUSAL_REPO`, :data:`REFUSAL_BODY_PATH`,
    :data:`REFUSAL_BODY_INLINE`, :data:`REFUSAL_HEAD_MOVED`,
    :data:`REFUSAL_MARKER`, :data:`REFUSAL_READBACK`) so a caller can tell which
    guard fired without parsing prose.
    """
    # The pre-checks are cheap and local: run them before any gh call so a
    # scripted caller gets its refusal without depending on network or auth.
    inline = body_inline_problems(body)

    if inline:
        return _refuse(REFUSAL_BODY_INLINE, inline)

    problems = repo_problems(repo)

    if problems:
        return _refuse(REFUSAL_REPO, problems)

    if pr <= 0:
        return _refuse(REFUSAL_REPO, [f"--pr {pr} is not a pull-request number"])

    problems = body_path_problems(body_path, repo, pr)

    if problems:
        return _refuse(REFUSAL_BODY_PATH, problems)

    if not expect_marker:
        return _refuse(REFUSAL_MARKER, ["--expect-marker is mandatory — an edit that does not say what the new body must contain cannot be verified"])

    try:
        new_body = Path(body_path).read_text(encoding = "utf-8")
    except OSError as exc:
        return _refuse(REFUSAL_BODY_PATH, [f"--body-file {body_path} is unreadable ({exc})"])

    if expect_marker not in new_body:
        # Refusing HERE too (not only after the write) keeps the bad body off
        # the PR: the file the caller is about to push does not carry the
        # marker, so the post-edit assertion below would fail anyway — but only
        # after an unverified overwrite had already landed.
        return _refuse(REFUSAL_MARKER, [f"--expect-marker {expect_marker!r} is absent from {body_path} — refusing to write a body that cannot carry it"])

    before, problems = read_pr_state(repo, pr, runner = runner)

    if before is None:
        return _refuse(REFUSAL_READBACK, problems)

    if expect_head and not _same_head(str(before.get("headRefOid") or ""), expect_head):
        return _refuse(REFUSAL_HEAD_MOVED, [f"--expect-head {expect_head} ≠ the current head {before.get('headRefOid')} of {repo}#{pr} — " "a push landed after the review this edit was prepared against"])

    old_body = str(before.get("body") or "")
    old_title = before.get("title")
    old_head = before.get("headRefOid")
    old_branch = before.get("headRefName")

    if dry_run:
        print(f"✅ pr-edit preflight passed for {repo}#{pr} (head={str(old_head)[:12]}, body-file={body_path}); --dry-run wrote nothing")
        return 0

    rc, stdout, stderr = _gh(["pr", "edit", str(pr), "--repo", repo, "--body-file", body_path], runner = runner)

    if rc != 0:
        detail = (stderr or stdout or "").strip() or f"exit {rc}"
        return _refuse(REFUSAL_EDIT_FAILED, [f"gh pr edit {pr} --repo {repo} --body-file {body_path} failed ({detail})"])

    after, problems = read_pr_state(repo, pr, runner = runner)

    if after is None:
        print(f"❌ {REFUSAL_READBACK}: the edit went through but the readback failed — " f"verify {repo}#{pr} by hand before trusting it", file = sys.stderr)
        return _refuse(REFUSAL_READBACK, problems)

    new_remote = str(after.get("body") or "")
    mismatches: list[str] = []

    if expect_marker not in new_remote:
        mismatches.append(f"the body read back from {repo}#{pr} does not contain --expect-marker {expect_marker!r}")

    if new_remote == old_body:
        mismatches.append(f"the body read back from {repo}#{pr} is identical to the pre-edit snapshot — the edit was a no-op or silently dropped")

    if after.get("title") != old_title:
        mismatches.append(f"title moved during a body edit: {old_title!r} → {after.get('title')!r}")

    if (after.get("headRefName") or "") != (old_branch or ""):
        mismatches.append(f"headRefName moved during a body edit: {old_branch!r} → {after.get('headRefName')!r}")

    if not _same_head(str(after.get("headRefOid") or ""), str(old_head or "")):
        mismatches.append(f"head moved during a body edit: {str(old_head)[:12]} → {str(after.get('headRefOid'))[:12]} — " "a body edit never moves the head, so something else wrote to this PR")

    if mismatches:
        for problem in mismatches:
            print(f"❌ {REFUSAL_MARKER}: {problem}", file = sys.stderr)

        # Recovery material: the operator has to see which body is on the PR now
        # and which one was there before, without re-reading the whole thing.
        print(f"   ↳ {repo}#{pr} first line NOW: {_preview(new_remote)!r}", file = sys.stderr)
        print(f"   ↳ {repo}#{pr} first line BEFORE this edit: {_preview(old_body)!r}", file = sys.stderr)
        print(f"   ↳ local --body-file first line: {_preview(new_body)!r}", file = sys.stderr)
        return EXIT_REFUSED

    print(f"✅ pr-edit verified: {repo}#{pr} head={str(old_head)[:12]} marker={expect_marker!r} " f"({len(new_remote)} characters read back)")
    return 0

#: Refusal identifiers — stable strings a wrapper can match on.
REFUSAL_REPO = "PR-EDIT REFUSED (repo)"
REFUSAL_BODY_PATH = "PR-EDIT REFUSED (body-file)"
REFUSAL_MARKER = "PR-EDIT REFUSED (readback)"
REFUSAL_HEAD_MOVED = "PR-EDIT REFUSED (head)"
REFUSAL_READBACK = "PR-EDIT REFUSED (unreadable)"
REFUSAL_EDIT_FAILED = "PR-EDIT REFUSED (gh edit)"
REFUSAL_BODY_INLINE = "PR-EDIT REFUSED (inline body)"
REFUSAL_TARGET = "PR-EDIT REFUSED (target)"
REFUSAL_BODY_FLAG = "PR-EDIT REFUSED (unknown body flag)"

# ── --selftest ──────────────────────────────────────────────────────────────

class _fake_gh:
    """A stand-in for the ``gh`` binary: scripted per argv, records every call.

    ``views`` is the queue of ``pr view`` payloads (one per read); ``edit_rc``
    decides what the edit answers; ``mutate`` is applied to the state after the
    edit so a control can simulate a title change, a dropped body or a moved
    head — the three ways a write can come back wrong.
    """

    def __init__(self, state: dict, *, edit_rc: int = 0, after: dict | None = None, view_rc: int = 0):
        self.state = dict(state)
        self.edit_rc = edit_rc
        #: The state the guard must observe AFTER the edit; ``run`` populates it
        #: with the file it just wrote unless the control staged its own.
        self.after = after
        self.view_rc = view_rc
        self.calls: list[list[str]] = []
        self.views = 0

    def __call__(self, argv, **_kwargs):
        self.calls.append(list(argv))

        class _probe:
            returncode = 0
            stdout = ""
            stderr = ""

        probe = _probe()
        # argv[0] is whichever gh binary the transport resolved; only the
        # subcommand words decide what this stub answers.
        action = argv[2] if len(argv) > 2 else ""
        is_pr = (len(argv) > 1) and (argv[1] == "pr")

        if is_pr and (action == "view"):
            self.views += 1

            if self.view_rc:
                probe.returncode = self.view_rc
                probe.stderr = "simulated gh failure"
                return probe

            probe.stdout = json.dumps(self.state if self.views == 1 else (self.after if self.after is not None else self.state))
            return probe

        if is_pr and (action == "edit"):
            probe.returncode = self.edit_rc

            if self.edit_rc:
                probe.stderr = "simulated edit failure"
                return probe

            written = Path(argv[argv.index("--body-file") + 1]).read_text(encoding = "utf-8")

            if self.after is None:
                self.after = {**self.state, "body": written}

            return probe

        probe.returncode = 127
        probe.stderr = "fake gh: unexpected argv"
        return probe

_BASE_STATE = {"title": "✨ Add the standalone error landing page asset.", "body": "old body\nsecond line\n", "headRefName": "feat-standalone-error-landing", "headRefOid": "a" * 40}
_NEW_BODY = "# Body\n\nverify: rounds=1 clean=0\n"

def selftest() -> int:
    """Positive + negative controls for every refusal (the gate-exit-0 discipline).

    Each negative asserts the *exit code* and the *refusal identifier*, so a
    guard whose condition is written too wide or too narrow reds here; the
    positive control drives the full path (snapshot → edit → readback) through
    the fake transport and asserts the edit actually happened exactly once.
    """
    failures: list[str] = []
    checks = 0

    def check(label: str, ok: bool, evidence: str = "") -> None:
        nonlocal checks
        checks += 1

        if not ok:
            failures.append(f"{label}{(': ' + evidence) if evidence else ''}")

    def body_file(root: str, name: str, text: str = _NEW_BODY) -> str:
        path = Path(root) / name
        path.write_text(text, encoding = "utf-8")
        return str(path)

    def run(repo: str, pr: int, path: str, marker: str = "verify: rounds=1", *, expect_head: str | None = None, runner, capture) -> int:
        """Run guarded_edit with stderr captured, returning (rc, stderr)."""
        return _captured(lambda: guarded_edit(repo, pr, path, marker, expect_head = expect_head, runner = runner), capture)

    # ── refusal 1: --repo is mandatory ─────────────────────────────────────
    with tempfile.TemporaryDirectory(prefix = "devtools-edit-selftest-") as root:
        path = body_file(root, "hikari-1586-pr-body.md")
        capture = _capture()

        for missing in ("", None, "hikari", "celestia-island/"):
            runner = _fake_gh(_BASE_STATE)
            rc = run(missing, 1586, path, runner = runner, capture = capture)
            check(f"repo-missing refused for {missing!r}", (rc == EXIT_REFUSED) and (REFUSAL_REPO in capture.stderr), f"rc={rc} stderr={capture.text()[:120]}")
            check(f"repo-missing made no gh call for {missing!r}", runner.calls == [], f"calls={runner.calls}")

        # ── refusal 2: the body file must name <repo>-<pr> ─────────────────
        for bad in ("pr-body.md", "body.md", "hikari-pr-body.md", "hikari-9999-pr-body.md", "chest-2866-pr-body.md", "/dev/stdin"):
            runner = _fake_gh(_BASE_STATE)
            rc = run("celestia-island/hikari", 1586, bad, runner = runner, capture = capture)
            check(f"generic body path refused for {bad!r}", (rc == EXIT_REFUSED) and (REFUSAL_BODY_PATH in capture.stderr), f"rc={rc} stderr={capture.text()[:120]}")
            check(f"generic body path made no gh call for {bad!r}", runner.calls == [], f"calls={runner.calls}")

        # ── refusal 2c: dotted / hidden repo names ─────────────────────────
        # The class this gate now accepts. Its flattened form is a segment run
        # that can otherwise PREFIX another repo's flattened name, so the name
        # and the number must sit next to each other: one repo's body file
        # cannot satisfy another repo's check.
        # the other ordering the module docstring promises, for the same class
        for dotted_repo, dotted_pr, dotted_name in (("celestia-island/celestia.ac.cn", 37, "celestia-ac-cn-37-pr-body.md"), ("celestia-island/e.celestia.world", 37, "e-celestia-world-37-pr-body.md"), ("celestia-island/celestia-island.github.io", 37, "celestia-island-github-io-37-pr-body.md"), ("celestia-island/.github", 12, "celestia-island-github-12-pr-body.md"), ("celestia-island/celestia.ac.cn", 37, "pr-37-celestia-ac-cn-pr-body.md"), ("celestia-island/e.celestia.world", 37, "37-e-celestia-world-pr-body.md")):
            runner = _fake_gh(_BASE_STATE)
            rc = run(dotted_repo, dotted_pr, body_file(root, dotted_name), runner = runner, capture = capture)
            check(f"positive: dotted repo {dotted_repo!r} accepts {dotted_name!r}", rc == 0, f"rc={rc} stderr={capture.text()[:160]}")

        # both flatten through `github`; the number-in-the-match rule is
        # what separates the pages repo's file from `.github`'s check
        for dotted_repo, dotted_pr, dotted_name in (("celestia-island/.github", 12, "celestia-island-github-io-12-pr-body.md"), ("celestia-island/.github", 12, "my-github-notes-12.md"), ("celestia-island/celestia.ac.cn", 37, "celestia-ac-cn-38-pr-body.md"), ("celestia-island/celestia.ac.cn", 37, "ac-cn-37-pr-body.md"), ("celestia-island/docs.celestia.world", 37, "arona-docs-celestia-world-37-pr-body.md"), ("celestia-island/docs.celestia.world", 37, "my-docs-celestia-world-37-pr-body.md")):
            runner = _fake_gh(_BASE_STATE)
            rc = run(dotted_repo, dotted_pr, body_file(root, dotted_name), runner = runner, capture = capture)
            check(f"negative: {dotted_repo!r} refuses {dotted_name!r}", (rc == EXIT_REFUSED) and (REFUSAL_BODY_PATH in capture.stderr), f"rc={rc} stderr={capture.text()[:160]}")
            # the message itself is a contract too: it names the repo and the PR
            # number, so a helper that returns "" cannot pass on the header alone
            check(f"negative: the refusal names {dotted_repo!r} and PR {dotted_pr}", (repo_name(dotted_repo) in capture.stderr) and (f"-{dotted_pr}-pr-body.md" in capture.stderr), f"stderr={capture.text()[:200]}")

        # ── refusal 2d: a repo name that flattens to nothing ───────────────
        for degenerate in (".", "..", "---"):
            runner = _fake_gh(_BASE_STATE)
            rc = run(f"celestia-island/{degenerate}", 37, body_file(root, "anything-37-pr-body.md"), runner = runner, capture = capture)
            check(f"degenerate repo name {degenerate!r} refused", (rc == EXIT_REFUSED) and ("has no usable name" in capture.stderr), f"rc={rc} stderr={capture.text()[:160]}")

        # ── refusal 2b: an INLINE body (-b / --body) has no owned path ─────
        for inline in ("inline body", ""):
            runner = _fake_gh(_BASE_STATE)
            rc = _captured(lambda text = inline, gh = runner: guarded_edit("celestia-island/hikari", 1586, None, "verify: rounds=1", body = text, runner = gh), capture)
            check(f"inline body refused for {inline!r}", (rc == EXIT_REFUSED) and (REFUSAL_BODY_INLINE in capture.stderr), f"rc={rc} stderr={capture.text()[:140]}")
            check(f"inline body made no gh call for {inline!r}", runner.calls == [], f"calls={runner.calls}")

        # ── positive control: a real-shaped edit goes through ──────────────
        runner = _fake_gh(_BASE_STATE)
        path = body_file(root, "hikari-1586-pr-body.md")
        rc = run("celestia-island/hikari", 1586, path, expect_head = "a" * 40, runner = runner, capture = capture)
        edits = [c for c in runner.calls if (len(c) > 2) and (c[2] == "edit")]
        clean = not any(marker in capture.stderr for marker in (REFUSAL_REPO, REFUSAL_BODY_PATH, REFUSAL_MARKER))
        check("positive: edit verified", (rc == 0) and clean, f"rc={rc} stderr={capture.text()[:160]}")
        check("positive: exactly one gh pr edit", len(edits) == 1, f"edits={edits}")
        repo_on_edit = bool(edits) and ("--repo" in edits[0]) and ("celestia-island/hikari" in edits[0])
        check("positive: --repo on the edit", repo_on_edit, f"argv={edits[0] if edits else None}")

        # the other accepted orderings (a PR number first, the full repo name)
        for name in ("pr-1586-hikari.md", "celestia-island-hikari-1586-pr-body.md", "HIKARI_1586_body.md"):
            runner = _fake_gh(_BASE_STATE)
            rc = run("celestia-island/hikari", 1586, body_file(root, name), runner = runner, capture = capture)
            check(f"positive: ordering {name!r} accepted", rc == 0, f"rc={rc} stderr={capture.text()[:120]}")

        # a different PR of the same repo is still one target (1586 is not 15861)
        runner = _fake_gh(_BASE_STATE)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-15861-pr-body.md"), runner = runner, capture = capture)
        check("negative: 15861 does not satisfy PR 1586", (rc == EXIT_REFUSED) and (REFUSAL_BODY_PATH in capture.stderr), f"rc={rc}")

        # ── refusal 3a: marker absent from the local file ──────────────────
        runner = _fake_gh(_BASE_STATE)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-nomarker.md", "no marker here\n"), runner = runner, capture = capture)
        check("marker absent locally refused", (rc == EXIT_REFUSED) and (REFUSAL_MARKER in capture.stderr), f"rc={rc}")
        check("marker absent locally: no edit", not any(c[2] == "edit" for c in runner.calls if len(c) > 2), f"calls={runner.calls}")

        # ── refusal 3b: marker absent AFTER the edit (simulated) ───────────
        after = dict(_BASE_STATE)
        after["body"] = "some other lane's body\n"
        runner = _fake_gh(_BASE_STATE, after = after)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-marker-lost.md"), runner = runner, capture = capture)
        check("marker lost after edit refused", (rc == EXIT_REFUSED) and (REFUSAL_MARKER in capture.stderr) and ("does not contain" in capture.stderr), f"rc={rc} stderr={capture.text()[:200]}")
        check("marker lost: both bodies printed", ("BEFORE this edit" in capture.stderr) and ("first line NOW" in capture.stderr), "recovery lines missing")

        # ── refusal 3c: the body came back identical (dropped write) ───────
        runner = _fake_gh(_BASE_STATE, after = dict(_BASE_STATE))
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-noop.md", "verify: rounds=1\n"), runner = runner, capture = capture)
        check("unchanged body refused", (rc == EXIT_REFUSED) and ("identical to the pre-edit snapshot" in capture.stderr), f"rc={rc} stderr={capture.text()[:200]}")

        # ── refusal 3d: the title moved (someone else wrote) ───────────────
        after = dict(_BASE_STATE)
        after["body"] = _NEW_BODY
        after["title"] = "probe-x"
        runner = _fake_gh(_BASE_STATE, after = after)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-title.md"), runner = runner, capture = capture)
        check("title moved refused", (rc == EXIT_REFUSED) and ("title moved" in capture.stderr), f"rc={rc} stderr={capture.text()[:200]}")

        # ── refusal 4: --expect-head mismatch, and a head moved post-edit ──
        runner = _fake_gh(_BASE_STATE)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-head.md"), expect_head = "b" * 40, runner = runner, capture = capture)
        check("expect-head mismatch refused", (rc == EXIT_REFUSED) and (REFUSAL_HEAD_MOVED in capture.stderr), f"rc={rc} stderr={capture.text()[:160]}")
        check("expect-head mismatch: no edit", not any(c[2] == "edit" for c in runner.calls if len(c) > 2), f"calls={runner.calls}")

        after = dict(_BASE_STATE)
        after["body"] = _NEW_BODY
        after["headRefOid"] = "c" * 40
        runner = _fake_gh(_BASE_STATE, after = after)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-head-moved.md"), expect_head = "a" * 40, runner = runner, capture = capture)
        check("head moved during the edit refused", (rc == EXIT_REFUSED) and ("head moved during a body edit" in capture.stderr), f"rc={rc} stderr={capture.text()[:200]}")

        # a short --expect-head prefix is accepted (README / pr-merge-gate parity)
        runner = _fake_gh(_BASE_STATE)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-prefix.md"), expect_head = "a" * 12, runner = runner, capture = capture)
        check("positive: short --expect-head accepted", rc == 0, f"rc={rc} stderr={capture.text()[:160]}")

        # ── transport failures are refused, never read as "unchanged" ──────
        runner = _fake_gh(_BASE_STATE, view_rc = 1)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-viewfail.md"), runner = runner, capture = capture)
        check("unreadable PR refused", (rc == EXIT_REFUSED) and (REFUSAL_READBACK in capture.stderr), f"rc={rc} stderr={capture.text()[:160]}")

        runner = _fake_gh(_BASE_STATE, edit_rc = 1)
        rc = run("celestia-island/hikari", 1586, body_file(root, "hikari-1586-editfail.md"), runner = runner, capture = capture)
        check("failed gh edit refused", (rc == EXIT_REFUSED) and (REFUSAL_EDIT_FAILED in capture.stderr), f"rc={rc} stderr={capture.text()[:160]}")

        # ── dry run: preflight passes, nothing is written ──────────────────
        runner = _fake_gh(_BASE_STATE)
        rc = _captured(lambda: guarded_edit("celestia-island/hikari", 1586, body_file(root, "hikari-1586-dry.md"), "verify: rounds=1", dry_run = True, runner = runner), capture)
        check("dry-run rc 0 without an edit", (rc == 0) and not any(c[2] == "edit" for c in runner.calls if len(c) > 2), f"rc={rc} calls={runner.calls}")

    # ── the CLI refuses a missing --repo before argparse defaults it ────────
    capture = _capture()
    rc = _captured(lambda: main(["--repo", "celestia-island/hikari", "--pr", "0", "--body-file", "/tmp/x-hikari-0-pr-body.md", "--expect-marker", "x"]), capture)
    check("cli refuses --pr 0", (rc == EXIT_REFUSED) and (REFUSAL_REPO in capture.stderr), f"rc={rc} stderr={capture.text()[:120]}")

    rc = _captured(lambda: main(["--pr", "1586", "--body-file", "/tmp/hikari-1586-pr-body.md", "--expect-marker", "x"]), capture)
    check("cli refuses a missing --repo", (rc == EXIT_REFUSED) and (REFUSAL_REPO in capture.stderr), f"rc={rc} stderr={capture.text()[:120]}")

    rc = _captured(lambda: main(["--repo", "celestia-island/hikari", "--body-file", "/tmp/hikari-1586-pr-body.md", "--expect-marker", "x"]), capture)
    check("cli refuses a missing --pr as usage", (rc == EXIT_USAGE) and ("--pr is required" in capture.stderr), f"rc={rc} stderr={capture.text()[:120]}")

    for spelling in (["--body", "inline"], ["-b", "inline"], ["-binline"]):
        rc = _captured(lambda form = spelling: main(["--repo", "celestia-island/hikari", "--pr", "1586", *form, "--expect-marker", "x"]), capture)
        check(f"cli refuses the inline spelling {spelling}", (rc == EXIT_REFUSED) and (REFUSAL_BODY_INLINE in capture.stderr), f"rc={rc} stderr={capture.text()[:120]}")

    if failures:
        for failure in failures:
            print(f"❌ selftest: {failure}", file = sys.stderr)

        print(f"SELFTEST FAILED — {len(failures)} control(s) red of {checks}", file = sys.stderr)
        return 1

    print(f"✅ pr-edit selftest: {checks} control(s) over {_SELFTEST_ROOTS} guard(s) — refusals red, positive green")
    return 0

#: Number of guard families the selftest exercises (repo / body path / readback
#: content / readback head / transport) — printed so a shrunken selftest is visible.
_SELFTEST_ROOTS = 5

class _capture:
    """Capture stderr around a call (the guards print there, not to a stream arg)."""

    def __init__(self) -> None:
        self.stderr = ""

    def text(self) -> str:
        return self.stderr.replace("\n", " | ")

def _captured(fn, capture: _capture) -> int:
    """Run *fn* with stderr redirected into *capture*, returning its exit code."""
    buffer = io.StringIO()

    with contextlib.redirect_stderr(buffer):
        rc = fn()

    capture.stderr = buffer.getvalue()
    return int(rc or 0)

# ── CLI ─────────────────────────────────────────────────────────────────────

def _parser() -> argparse.ArgumentParser:
    description = "Guarded `gh pr edit --body-file`: mandatory --repo, a body file that names <repo>-<pr>, and a readback assertion (marker present, body changed, title/head unchanged)."
    epilog = f"The `gh` proxy routes `gh pr edit … --body-file` here. Break-glass: {BYPASS_ENV}=1 forwards the edit unguarded with a loud warning (the same variable disables the proxy interception); it is meant for an emergency, not for daily use."
    parser = argparse.ArgumentParser(prog = "celestia-devtools pr-edit", description = description, epilog = epilog, formatter_class = argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default = None, help = "OWNER/NAME the PR lives in (mandatory — there is no cwd/origin fallback)")
    parser.add_argument("--pr", type = int, default = None, help = "pull-request number")
    parser.add_argument("--body-file", default = None, metavar = "PATH", help = "body to write; the basename must name <repo>-<pr> (e.g. hikari-1586-pr-body.md). Two --body-file flags in one call: the LAST wins, matching gh itself")
    parser.add_argument("--body", "-b", default = None, metavar = "TEXT", help = "INLINE body (gh's -b/--body): always refused — write the text to an owned file and use --body-file")
    parser.add_argument("--expect-marker", default = None, metavar = "STR", help = "string the body must contain, before and after the edit")
    parser.add_argument("--expect-head", default = None, metavar = "SHA", help = "head SHA this edit was prepared against (prefix ok); the head must not move")
    parser.add_argument("--dry-run", action = "store_true", help = "run every guard and the snapshot, then stop without writing")
    parser.add_argument("--selftest", action = "store_true", help = "run the refusal controls (red) and the fixture edit (green)")
    parser.add_argument("extras", nargs = "*", metavar = "TARGET", help = "a positional target the `gh` proxy could not reduce to a number (a branch name) — refused by name, because a branch name is not a PR identity")
    return parser

def _split_unknown_body_flags(argv: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Split argv into (known argv, unknown ``--body*`` flags, their values).

    argparse would reject an unknown ``--body…`` with a generic usage error and
    a value left dangling; separating them first lets the refusal name the flag
    and what to use instead.
    """
    known = {"--body-file", "--body", "-F", "-b"}
    kept: list[str] = []
    flags: list[str] = []
    values: list[str] = []
    index = 0

    while index < len(argv):
        item = argv[index]
        index += 1
        name = item.split("=", 1)[0]

        if name.startswith("--body") and (name not in known):
            flags.append(item)

            if ("=" not in item) and (index < len(argv)):
                values.append(argv[index])
                index += 1

            continue

        kept.append(item)

    return kept, flags, values

def main(argv: Sequence[str] | None = None) -> int:
    raw = list(argv if argv is not None else sys.argv[1:])
    kept, unknown_flags, _values = _split_unknown_body_flags(raw)
    early = unknown_body_flag_problems(unknown_flags)

    if early:
        return _refuse(REFUSAL_BODY_FLAG, early)

    args = _parser().parse_args(kept)

    if args.selftest:
        return selftest()

    # A positional reaches here for one of two reasons: the proxy could not
    # reduce it to a PR number (a branch name — a URL becomes --pr), or it is a
    # body flag nobody enumerated (`--body-limit`), which must be refused by
    # name rather than forwarded.
    if unknown := unknown_body_flag_problems(args.extras):
        return _refuse(REFUSAL_BODY_FLAG, unknown)

    if goals := target_problems(args.extras):
        return _refuse(REFUSAL_TARGET, goals)

    # argparse cannot express "required only without --selftest" without making
    # --selftest unusable, so the missing-argument cases are spelled out here.
    # A missing --pr / --body-file / --expect-marker is USAGE (exit 2): the
    # guard never ran, so no guard refusal fired.  --repo is deliberately NOT
    # in this list — the guard owns it (the 2026-11-15 incident shape) and it
    # must come out as the guard's own refusal even when the proxy translated
    # an unflagged `gh pr edit 123 -F /tmp/pr-body.md` (R2 rework).
    required = ("pr", "expect_marker") if args.body is not None else ("pr", "body_file", "expect_marker")

    # An unflagged `gh pr edit <N> -F <path>` carries no --expect-marker and no
    # --repo.  The usage gate must not answer for it FIRST, or the incident
    # refusals are hidden behind a message about a flag the caller never knew
    # about.  So: a missing --repo defers to the guard entirely (the guard
    # refuses on it before it can complain about the marker, so nothing slips
    # through); with a repo present the usage gate needs a real marker.
    if args.repo:
        usage_lines: list[str] = []

        for name in required:
            value = getattr(args, name)

            if value is None:
                usage_lines.append(f"❌ pr-edit: --{name} is required")

        if usage_lines:
            for line in usage_lines:
                print(line, file = sys.stderr)

            print("   usage: celestia-devtools pr-edit --repo OWNER/NAME --pr N --body-file PATH --expect-marker STR [--expect-head SHA]", file = sys.stderr)
            return EXIT_USAGE

    return guarded_edit(args.repo, args.pr, args.body_file, args.expect_marker, expect_head = args.expect_head, dry_run = args.dry_run, body = args.body)

if __name__ == "__main__":
    raise SystemExit(main())
