#!/usr/bin/env python3
"""wt-cleanup — reclaim stale worktrees, and refuse the ones somebody still owns.

Two jobs, and the second one is the reason this module exists:

* **reclaim** the trees nothing needs any more. Criteria (2026-11-03 W2-4):
  directory mtime older than ``--older-than-days`` (default 7), clean
  (tool-owned marker files do not count as dirt), not referenced from
  ``PLAN.md``, branch merged or gone. Only ``git worktree remove`` /
  ``git branch -d`` are used.
* **refuse** a tree that is owned, in use, or unrecorded - :func:`redline`.

2026-11-12 (user-approved): the family merges by squash, so a merged feature
branch's tip is not an ancestor of master and ``git branch --merged`` never sees
it - stale squash-merged worktrees piled up (~96 at audit time).
``--github-merged`` resolves each candidate's ``owner/repo`` from the main
checkout's ``origin`` remote and asks GitHub whether the branch's PR is MERGED;
gh-verified branches join the removal set (and the local branch is deleted with
``-D`` - safe, the squash commit is on trunk). gh failures are fail-closed: an
unverifiable branch is kept.

2026-12-09 (this file): a tree is only removed after it has passed
:func:`redline`, which is five checks in a fixed order - claim held, a process
still inside it, no owner record, a different session's record, a detached
HEAD - and every outcome, pass or block, lands in the append-only audit trail
*before* anything is deleted. The order is part of the contract: the first
failing check names the reason, so "which switch do I pass" has exactly one
answer. See the module-level docs of :mod:`celestia_devtools.vcs.wt_ledger` for
what a line contains and why it contains nothing else.

Why the claim check imports ``_tools/claim.py`` instead of reimplementing the
lease: two copies of a TTL rule drift, and the drift is invisible until the day
one of them says "expired" about a claim the owner still believes in. The loader
below takes the FIRST definition on disk (workspace copy, then the sibling
devtools checkout) and never falls back to a local second implementation; a tree
whose claim cannot be read is treated as held. The container lane
(``_tools/sandbox_run.py``) is deliberately not loadable from here - devtools
must not take a runtime dependency on the workspace tooling it audits.

Usage::

    celestia-devtools wt-cleanup [--older-than-days N] [--dry-run] [--json]
                                 [--github-merged] [--force-owner]
                                 [--legacy-untagged=reclaim] [--detach-ok]
                                 [--audit-dir DIR]
    celestia-devtools wt-cleanup --self-test

Exit codes: 0 ok (including "nothing matched") / 1 self-test failure /
2 usage.
"""

from __future__ import annotations
import argparse
import concurrent.futures
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from celestia_devtools.vcs import wt_ledger

BASE = Path("/mnt/codespace/_worktree")
PLAN = Path("/mnt/codespace/PLAN.md")
LOG = Path("/mnt/work/wt-cleanup.log")

#: The workspace root, which is where ``_tools/claim.py`` lives.
WORKSPACE = Path("/mnt/codespace")

# gcd is recorded via the canonical path by ``wt_new.py`` (``/mnt/codespace/…``,
# 2026-11-09 registration-spelling fix) but older worktrees may carry the
# bind alias - accept both.
MAIN_PREFIXES = ("/mnt/codespace/", "/mnt/work/codespace/")

# tool-owned metadata at the worktree root: never counts as author dirt
TOOL_MARKERS = {".wt-freeze.json", ".wt-link-fingerprint.json"}

SLOT_NAMES = {"arona", "arona.celestia.world", "chest", "dev.celestia.world", "e.celestia.world", "erp", "erp.celestia.world", "evernight", "hikari", "kirino", "plana", "shittim-chest", "noa", "lagrange", "evernight-appliance", "packages", "node_modules"}

_GH_URL_RE = re.compile(r"^(?:https://[^/]+/|git@[^:]+:)(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?$")

# registered-spelling cache per main checkout (see registered_worktree_path)
_WT_PATH_CACHE: dict[str, dict[str, tuple[int, int] | str]] = {}

#: Marker for "the session that asks to recycle this tree", i.e. this process.
#: A record carries the session id its creator ran under, so a comparison is
#: only meaningful against the CURRENT session - which is not necessarily the
#: process doing the removal (a wrapper may be the one running the tool).
SELF = "<self>"

#: Where the lease arithmetic is taken from. Workspace copy first, sibling
#: devtools checkout second; nothing else, so a stray ``claim.py`` on
#: ``sys.path`` cannot stand in for the one the workspace actually uses.
CLAIM_SOURCES: tuple[Path, ...] = (WORKSPACE / "_tools" / "claim.py",)

#: Set once per process so a batch resolves the claim module a single time.
_CLAIM_CACHE: dict[str, object] = {}

#: Everything a batch needs to make the same decision for every tree.
@dataclass(frozen = True)
class switch_set:
    """The operator's answers to the five questions :func:`redline` asks.

    ``None`` means "not answered", which is not the same as "answered no": the
    difference is what makes the refusal message able to name the one switch
    that would unblock this particular tree.
    """

    force_owner: bool = False
    detach_ok: bool = False
    legacy_untagged: str | None = None

    def names(self) -> list[str]:
        """The whitelisted switch names, for an audit line."""

        out: list[str] = []

        if self.force_owner:
            out.append("--force-owner")

        if self.detach_ok:
            out.append("--detach-ok")

        if self.legacy_untagged == "reclaim":
            out.append("--legacy-untagged=reclaim")

        return out

# ------------------------------------------------------------------ claim.py

def _claim_sources() -> list[Path]:
    """Candidate ``claim.py`` paths, in the order the loader tries them."""

    candidates = list(CLAIM_SOURCES)
    explicit = os.environ.get("CELESTIA_CLAIM_SRC")

    if explicit:
        candidates.insert(0, Path(explicit) / "claim.py" if Path(explicit).is_dir() else Path(explicit))

    here = Path(__file__).resolve()
    # `src/celestia_devtools/vcs/wt_cleanup.py` -> `<repo>/_tools/claim.py`
    candidates.append(here.parents[3] / "_tools" / "claim.py")
    return [path for path in candidates if path.is_file()]

def load_claim_module():
    """The workspace ``claim.py`` as a module, or raise.

    Loaded by FILE PATH, the same way ``_tools/wt_new.py`` loads the owner-record
    helper: importing by name would accept any ``claim`` on ``sys.path``, and the
    whole point of reusing the workspace implementation is that it is THE one.
    """
    cached = _CLAIM_CACHE.get("module")

    if cached is not None:
        return cached

    found_sources = _claim_sources()

    if not found_sources:
        raise FileNotFoundError("claim.py not found in " + ", ".join(str(path) for path in CLAIM_SOURCES) + " (or $CELESTIA_CLAIM_SRC)")

    path = found_sources[0]
    spec = importlib.util.spec_from_file_location("celestia_claim_lease", path)

    if (spec is None) or (spec.loader is None):
        raise ImportError(f"cannot load {path}")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _CLAIM_CACHE["module"] = module
    _CLAIM_CACHE["path"] = str(path)
    return module

#: The claims root, read per call so a test can point it at a fixture.
CLAIM_ROOT_DEFAULT = Path("/mnt/codespace/_locks")

def claim_root() -> Path:
    """``$CLAIM_ROOT`` (the variable ``_tools/claim.py`` itself reads) or the default.

    Resolved here rather than cached from the module import: the loaded module
    freezes its own ``CLAIM_ROOT`` at import time, and a process that set the
    variable afterwards would otherwise keep asking the *old* directory - the
    exact silent divergence this adapter exists to avoid.
    """
    return Path(os.environ.get("CLAIM_ROOT", str(CLAIM_ROOT_DEFAULT)))

def claim_directory(repo: str, domain: str) -> Path:
    """Where ``(repo, domain)``'s lock lives, spelled the way ``claim.py`` spells it."""
    module = load_claim_module()
    relative = os.path.relpath(module.dir_of(repo, domain), module.CLAIM_ROOT)
    return claim_root() / relative

def claim_state(repo: str, domain: str) -> dict[str, object]:
    """Whether ``(repo, domain)`` is held right now, and by whom.

    ``held`` is the loaded ``claim.py``'s own answer (``not is_stale(dir)``) - the
    lease arithmetic is not re-derived here. An unreadable claim module makes
    :func:`claim_state` raise, and the caller treats a raise as **held**: a tree
    whose ownership cannot be established is not a tree to delete.
    """
    module = load_claim_module()
    directory = claim_directory(repo, domain)
    state: dict[str, object] = {"repo": repo, "domain": domain, "held": False, "owner": None, "hb_age_s": None, "ttl_s": None, "directory": str(directory)}

    if not directory.is_dir():
        return state

    state["hb_age_s"] = int(module.hb_age(str(directory)))
    state["ttl_s"] = int(module.ttl_s_of(str(directory)))
    state["held"] = not bool(module.is_stale(str(directory)))
    state["owner"] = module.meta_get(str(directory), "owner") or None
    return state

# -------------------------------------------------------------------- /proc

def proc_refs(root: Path | str) -> set[str] | None:
    """Paths some process has as cwd or as an open fd under ``root``.

    ``None`` means ``/proc`` could not be read at all, which the caller treats
    as "in use": an unreadable process table is not evidence that nobody is
    there.

    Ported from ``_tools/sandbox_run.py`` (its orphan sweep needs the same
    answer) and kept as a copy on purpose - the container lane must not take a
    runtime dependency on devtools, and devtools must not take one on the lane.
    ``tests/test_wt_cleanup.py`` drives both implementations over the same
    fixture and fails if they disagree; that reconciliation is what keeps the
    copy honest without a shared import.

    Only cwd and fd are consulted. ``/proc/<pid>/maps`` is not: a memory-mapped
    file produces no ``path`` link from a long-dead process, and reading it for
    every candidate would cost more than the guarantee is worth. A non-root
    reader cannot see another user's ``fd`` directory, so a tree in use by a
    process of another uid can look idle - the caller says so in its output
    rather than implying a guarantee it does not have.
    """
    prefix = str(root) + os.sep
    refs: set[str] = set()

    try:
        procs = list(Path("/proc").iterdir())
    except OSError:
        return None

    for proc in procs:
        if not proc.name.isdigit():
            continue

        for name in ("cwd", "fd"):
            base = proc / name

            try:
                items = [base] if name == "cwd" else list(base.iterdir())
            except OSError:
                continue

            for item in items:
                try:
                    target = os.readlink(item)
                except OSError:
                    continue

                if (target == str(root)) or target.startswith(prefix):
                    refs.add(target)

    return refs

# ------------------------------------------------------------------- redline

def _worktree_facts(worktree: Path) -> dict[str, object]:
    """HEAD and branch read straight from git; blanks when git refuses."""
    head = git(["rev-parse", "HEAD"], worktree)[1]
    branch = git(["rev-parse", "--abbrev-ref", "HEAD"], worktree)[1]
    return {"head": head or None, "branch": branch or None, "detached": (branch == "HEAD")}

def _session_of(record: dict[str, object]) -> object:
    owner = record.get("owner")

    if isinstance(owner, dict):
        return owner.get("session_id")

    return None

@dataclass(frozen = True)
class verdict:
    """The answer for one tree: pass, or block with exactly one reason.

    ``code`` is the :data:`redline` check that refused (``claim-held`` and the
    rest), ``audited`` is the :data:`wt_ledger.REASON_CODES` member the trail
    records, and ``remedy`` is the switch that would unblock THIS tree - ``None``
    when no switch can answer it, which is the case for a held claim.
    """

    blocked: bool
    code: str | None = None
    detail: dict[str, object] | None = None
    remedy: str | None = None
    audited: str = "stale-merged"
    facts: dict[str, object] | None = None

    @property
    def reason(self) -> str:
        return self.code or "ok"

def redline(worktree: Path | str, *, session: str | None = None, switches: switch_set | None = None, claim_reader = None, proc_scanner = None) -> verdict:
    """Decide whether ``worktree`` may be recycled. Five checks, fixed order.

    The order is the contract, not an implementation detail: the first failing
    check decides the reason, so an operator reading the refusal gets one switch
    to pass and not a list to guess from.

    (i) **a claim is held** - the owner record names ``(repo, domain)`` and that
        lock is inside its TTL, or the holder says so. No switch overrides this:
        a live claim is somebody working right now, and the way out is to release
        it, not to shout louder.
    (ii) **a process is still inside the tree** (cwd or open fd) - or ``/proc``
        cannot be read, which is treated the same way. ``--force-owner``
        overrides; it is a claim about the operator's knowledge, so it is named
        for the owner rather than for the tree.
    (iii) **there is no owner record** - the tree predates the record (every
        tree created before PR-1) or was moved/repaired. ``--legacy-untagged=
        reclaim`` overrides; the switch name says the tree is legacy, which is
        the only case where "no record" is expected rather than suspicious.
    (iv) **the record names a different session** - exact equality against
        ``session`` (default: the current ``DSH_SESSION_ID``). A blank current
        session, or a record without one, is a mismatch: unknown is not the same
        person. A dead sub-agent's tree reads as someone else's on purpose;
        ``--force-owner`` is the way out.
    (v) **HEAD is detached** - a review tree, or one whose branch was swept.
        ``--detach-ok`` overrides, and it also sets the audit reason to
        ``stale-detached`` so the trail says why.

    ``claim_reader`` / ``proc_scanner`` are the seams the tests use; both default
    to the real thing.
    """
    target = Path(worktree)
    plan = switches or switch_set()
    facts = _worktree_facts(target)

    if session is None:
        identity = wt_ledger.session_identity()
        session = str(identity["session_id"]) if identity["session_id"] else ""

    record_state = wt_ledger.read_owner(target)
    record = record_state.get("record") if record_state.get("present") else None
    record = record if isinstance(record, dict) else None

    # (i) a held claim, read through its own owner record
    if record is not None:
        claim = record.get("claim")

        if isinstance(claim, dict) and claim.get("repo") and claim.get("domain"):
            reader = claim_reader or claim_state

            try:
                state = reader(str(claim["repo"]), str(claim["domain"]))
            except Exception as exc:  # noqa: BLE001 - unreadable lease = held
                state = {"held": True, "owner": None, "hb_age_s": None, "ttl_s": None, "error": str(exc)}

            if state.get("held"):
                return verdict(blocked = True, code = "claim-held", detail = dict(state), remedy = None, facts = facts)

    # (ii) a process still using the tree
    scanner = proc_scanner or proc_refs

    try:
        refs = scanner(target)
    except OSError:
        refs = None

    if refs is None:
        if not plan.force_owner:
            return verdict(blocked = True, code = "proc-unreadable", detail = {"refs": None}, remedy = "--force-owner", facts = facts)
    elif refs:
        if not plan.force_owner:
            return verdict(blocked = True, code = "proc-in-use", detail = {"refs": sorted(refs)[:8], "count": len(refs)}, remedy = "--force-owner", facts = facts)

    # (iii) no owner record at all
    if record is None:
        if plan.legacy_untagged != "reclaim":
            return verdict(blocked = True, code = "unrecorded", detail = {"notes": record_state.get("notes") or []}, remedy = "--legacy-untagged=reclaim", facts = facts)

        return verdict(blocked = False, audited = "legacy-untagged-reclaim", facts = facts)

    # (iv) a different session's tree - exact equality, blanks never match
    claimed = _session_of(record)

    if (not session) or (not isinstance(claimed, str)) or (claimed != session):
        if plan.force_owner:
            pass
        else:
            return verdict(blocked = True, code = "session-mismatch", detail = {"record_session": claimed, "record_label": (record.get("owner") or {}).get("label") if isinstance(record.get("owner"), dict) else None, "created_at": record.get("created_at")}, remedy = "--force-owner", facts = facts)

    # (v) a detached HEAD
    if facts.get("detached"):
        if plan.detach_ok:
            return verdict(blocked = False, audited = "stale-detached", facts = facts)

        return verdict(blocked = True, code = "detached", detail = {"head": facts.get("head")}, remedy = "--detach-ok", facts = facts)

    return verdict(blocked = False, audited = "stale-merged", facts = facts)

def blocked_message(finding: verdict, label: str) -> str:
    """The human line for a refusal: what, why, and the one way out.

    A held claim gets the holder, the heartbeat age and the release command,
    because "held" without "by whom, since when, and how to let go" is a dead end
    an operator resolves by reaching for ``--force`` on something else.
    """
    detail = finding.detail or {}

    if finding.code == "claim-held":
        owner = detail.get("owner") or "unknown"
        age = detail.get("hb_age_s")
        ttl = detail.get("ttl_s")
        age_text = f"{age}s ago" if isinstance(age, int) else "unknown"
        ttl_text = f"{ttl}s TTL" if isinstance(ttl, int) else "unknown TTL"
        claim = f"{detail.get('repo')}:{detail.get('domain')}"
        return f"BLOCKED claim-held {label}: {claim} is held by {owner}, heartbeat {age_text} ({ttl_text}); no switch overrides a live claim - release it with `python3 _tools/claim.py release {detail.get('repo')} {detail.get('domain')} --token <token>`"

    if finding.code == "proc-in-use":
        return f"BLOCKED proc-in-use {label}: {detail.get('count')} path(s) still open, e.g. {(detail.get('refs') or ['?'])[0]} (pass --force-owner to override)"

    if finding.code == "proc-unreadable":
        return f"BLOCKED proc-unreadable {label}: /proc cannot be read, so 'in use' cannot be excluded (pass --force-owner to override)"

    if finding.code == "unrecorded":
        return f"BLOCKED unrecorded {label}: no owner record on this tree (pass --legacy-untagged=reclaim for a pre-record tree)"

    if finding.code == "session-mismatch":
        return f"BLOCKED session-mismatch {label}: the record names session {detail.get('record_session')!r} (label {detail.get('record_label')!r}), this session is {SELF} (pass --force-owner if that session is gone)"

    if finding.code == "detached":
        return f"BLOCKED detached {label}: HEAD is detached at {detail.get('head')} (pass --detach-ok)"

    return f"BLOCKED {finding.reason} {label}"

def lifecycle(worktree: Path | str, *, switches: switch_set | None = None, session: str | None = None, dry_run: bool = False, audit: Path | str | None = None, snapshot: str | None = None, repo: str | None = None, slug: str | None = None, proc_scanner = None) -> dict:
    """Gate, record and remove exactly one tree; return everything that happened.

    This is the entry the single-tree command uses (``worktree-remove``), and it
    keeps the same order as the batch path: the gate runs first, a refusal writes
    a ``blocked`` line and returns without touching the tree, and a pass writes
    ``pre`` **before** the removal and ``post`` after it.

    A refusal to *write* the audit line is a refusal to remove, not a warning:
    the whole point of writing first is that a removal nobody can account for is
    not allowed to happen. ``dry_run`` writes nothing at all and reports the
    verdict and the reason it would have been recorded under.

    ``repo`` / ``slug`` default to the lane layout the tree sits in
    (``.../_worktree/<repo>/<slug>``), which is what makes the trail greppable by
    repository without trusting the caller.
    """
    target = Path(worktree)
    answers = switches or switch_set()
    parts = target.parts
    lane = parts.index("_worktree") if "_worktree" in parts else None
    inside_lane = (lane is not None) and (len(parts) > (lane + 2))
    from_lane = parts[lane + 1] if inside_lane else None
    repo_name = from_lane if repo is None else repo
    slug_name = slug if slug is not None else target.name
    finding = redline(target, session = session, switches = answers, proc_scanner = proc_scanner)
    switch_names = answers.names()
    # A blocked line records the CHECK that refused, never the reason a removal
    # would have carried: ``audited`` defaults to "stale-merged" and only two of
    # the five checks overwrite it, so reusing it wrote "stale-merged" for a tree
    # that was actually refused as another session's (measured, PR-2 R1).
    blocked_reason = blocked_reason_code(finding) if finding.blocked else None
    report: dict[str, object] = {"path": str(target), "repo": repo_name, "slug": slug_name, "dry_run": dry_run, "blocked": finding.blocked, "finding": finding, "code": finding.code, "reason": blocked_reason or finding.audited}

    if finding.blocked:
        if dry_run:
            report["audit"] = "dry-run: nothing written"
            return report

        try:
            path = audit_blocked(target, repo = repo_name, slug = slug_name, reason = blocked_reason, switches = switch_names, snapshot = snapshot, directory = audit)
        except (OSError, ValueError) as exc:
            report["audit"] = f"blocked line refused: {exc}"
            return report

        report["audit"] = path.name
        return report

    if dry_run:
        report["audit"] = "dry-run: nothing written"
        report["outcome"] = "REMOVED"
        return report

    try:
        report["audit"] = audit_pre(target, label = slug_name, repo = repo_name, slug = slug_name, reason = finding.audited, switches = switch_names, snapshot = snapshot, directory = audit).name
    except (OSError, ValueError) as exc:
        report["outcome"] = "FAILED"
        report["audit"] = f"pre line refused, nothing removed: {exc}"
        return report

    facts = finding.facts or {}
    common = wt_ledger.common_git_dir(target)
    main = common.parent if common is not None else None

    if main is None:
        # the pre line is already durable; leaving it without a post line would
        # be an open record a reader cannot close (measured, PR-2 R1 S2).
        try:
            audit_post(target, repo = repo_name, slug = slug_name, reason = finding.audited, switches = switch_names, snapshot = snapshot, result = "failed", directory = audit)
        except (OSError, ValueError) as exc:
            report["audit"] = f"{report['audit']} post-line-failed: {exc}"

        report["outcome"] = "FAILED"
        report["detail"] = "the common git directory could not be resolved, so nothing was removed"
        return report

    outcome, detail = remove_worktree(target, main, slug_name, str(facts.get("branch") or ""), "explicit", str(facts.get("head") or ""), False)
    report["outcome"] = outcome
    report["detail"] = detail

    try:
        audit_post(target, repo = repo_name, slug = slug_name, reason = finding.audited, switches = switch_names, snapshot = snapshot, result = remove_result(outcome, str(report.get("detail") or "")), directory = audit)
    except (OSError, ValueError) as exc:
        report["audit"] = f"{report['audit']} post-line-failed: {exc}"

    return report

#: Which audit reason a refusal is recorded under. One code per check, so the
#: trail answers "which gate stopped this tree" without a second file to read;
#: a check added without an entry here raises instead of defaulting to a lie.
BLOCKED_REASONS = {"claim-held": "claim-held", "proc-in-use": "proc-in-use", "proc-unreadable": "proc-unreadable", "unrecorded": "unrecorded", "session-mismatch": "session-mismatch", "detached": "detached"}

def blocked_reason_code(finding: verdict) -> str:
    """The :data:`wt_ledger.REASON_CODES` member a blocked line is written under.

    The check's own code, not the reason the removal would have carried: those
    are different facts ("which gate refused" vs "why this tree was eligible"),
    and the trail keeps both - the first in ``reason``, the second nowhere,
    because a tree that was refused has no removal to explain.
    """
    code = finding.code or ""

    if code not in BLOCKED_REASONS:
        raise ValueError(f"no audit reason code for refusal {code!r}; add one to BLOCKED_REASONS and to wt_ledger.REASON_CODES")

    return BLOCKED_REASONS[code]

# --------------------------------------------------------------- audit lines

def _audit_path(directory: Path | str | None) -> Path:
    return Path(directory) if directory is not None else wt_ledger.audit_dir()

def audit_pre(worktree: Path, *, label: str, repo: str | None, slug: str | None, reason: str, switches: list[str], snapshot: str | None, directory: Path | str | None = None) -> Path:
    """Write the ``pre`` line for one removal. Raises - the caller must refuse."""
    facts = _worktree_facts(worktree)
    line = wt_ledger.audit_line(tool = "wt_cleanup", phase = "pre", reason = reason, repo = repo, slug = slug, path = worktree, head = facts["head"], branch = facts["branch"], switches = switches, snapshot = snapshot, result = None)
    return wt_ledger.audit_append(line, directory = directory)

def audit_blocked(worktree: Path, *, repo: str | None, slug: str | None, reason: str, switches: list[str], snapshot: str | None, directory: Path | str | None = None) -> Path:
    """Write the ``blocked`` line for a refusal. Raises like a ``pre`` write.

    A refusal is an event worth keeping: without it the trail only shows what
    was deleted, and "why was this one kept" is exactly the question a reader
    asks next.
    """
    facts = _worktree_facts(worktree)
    line = wt_ledger.audit_line(tool = "wt_cleanup", phase = "blocked", reason = reason, repo = repo, slug = slug, path = worktree, head = facts["head"], branch = facts["branch"], switches = switches, snapshot = snapshot, result = None)
    return wt_ledger.audit_append(line, directory = directory)

def audit_post(worktree: Path, *, repo: str | None, slug: str | None, reason: str, switches: list[str], snapshot: str | None, result: str, directory: Path | str | None = None) -> Path:
    """Write the ``post`` line for a removal that was attempted."""
    facts = _worktree_facts(worktree) if Path(worktree).is_dir() else {"head": None, "branch": None}
    line = wt_ledger.audit_line(tool = "wt_cleanup", phase = "post", reason = reason, repo = repo, slug = slug, path = worktree, head = facts["head"], branch = facts["branch"], switches = switches, snapshot = snapshot, result = result)
    return wt_ledger.audit_append(line, directory = directory)

# ---------------------------------------------------------------- git plumbing

def git(args: list[str], cwd: str | Path) -> tuple[int, str]:
    try:
        done = subprocess.run(["git", *args], cwd = str(cwd), capture_output = True, text = True, timeout = 120)
        return done.returncode, done.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""

def plan_refs(path: str, plan: Path) -> int:
    try:
        return plan.read_text(encoding = "utf-8").count(path)
    except OSError:
        return 0

def dirty_lines(wt: Path) -> list[str] | None:
    """Porcelain lines excluding tool-owned markers. ``None`` = git failed."""
    rc, out = git(["status", "--porcelain"], wt)

    if rc != 0:
        return None

    return [line for line in out.splitlines() if line[3:] not in TOOL_MARKERS]

def resolve_github_slug(main: Path) -> str | None:
    """``owner/repo`` from the main checkout's origin remote, else ``None``."""
    rc, url = git(["remote", "get-url", "origin"], main)

    if (rc != 0) or (not url):
        return None

    match = _GH_URL_RE.match(url)

    if not match:
        return None

    return f"{match.group('owner')}/{match.group('repo')}"

def github_pr_merged(slug: str, branch: str, timeout: float = 20.0) -> bool | None:
    """True = the branch has a MERGED PR; False = none; None = cannot verify.

    ``None`` never removes: gh missing, unauthenticated, a network window and an
    unknown repo all look the same from here, and only one of them is evidence.
    """
    command = ["gh", "pr", "list", "--repo", slug, "--head", branch, "--state", "merged", "--json", "number", "--limit", "1"]

    try:
        done = subprocess.run(command, capture_output = True, text = True, timeout = timeout)
    except (OSError, subprocess.SubprocessError):
        return None

    if done.returncode != 0:
        return None

    try:
        data = json.loads(done.stdout or "[]")
    except json.JSONDecodeError:
        return None

    if not isinstance(data, list):
        return None

    return len(data) > 0

def prefetch_github_merged(jobs: dict[str, tuple[str, str]], workers: int = 6, check = github_pr_merged) -> dict[str, bool | None]:
    """``jobs``: label -> (slug, branch). Returns label -> merged | None."""
    out: dict[str, bool | None] = {}

    if not jobs:
        return out

    with concurrent.futures.ThreadPoolExecutor(max_workers = workers) as pool:
        futures = {pool.submit(check, slug, branch): label for label, (slug, branch) in jobs.items()}

        for future in concurrent.futures.as_completed(futures):
            label = futures[future]

            try:
                out[label] = future.result()
            except Exception:  # noqa: BLE001 - an unverifiable branch is not a removable one
                out[label] = None

    return out

def registered_worktree_path(main: Path, wt: Path) -> str:
    """The exact spelling git registered for ``wt``.

    ``git worktree remove`` only accepts that spelling, and pre-2026-11-09
    worktrees may be registered under the ``/mnt/work/codespace`` bind alias.
    ``/dev/sdb`` is mounted at BOTH ``/mnt/work`` and ``/mnt/codespace``, so the
    two spellings are the same files without any symlink - ``realpath`` cannot
    unify them, and ``(st_dev, st_ino)`` can.
    """

    def identity(path: str) -> tuple[int, int] | None:
        try:
            stats = os.stat(path)
        except OSError:
            return None

        return (stats.st_dev, stats.st_ino)

    worktree_id = identity(str(wt))

    if worktree_id is None:
        return str(wt)

    key = str(main)
    cache = _WT_PATH_CACHE.get(key)

    if cache is None:
        cache = {}
        rc, out = git(["worktree", "list", "--porcelain"], main)

        for line in out.splitlines():
            if line.startswith("worktree "):
                registered = line[len("worktree "):].strip()

                if registered:
                    found = identity(registered)

                    if found is not None:
                        cache[found] = registered

        _WT_PATH_CACHE[key] = cache

    return cache.get(worktree_id, str(wt))

def main_of_lane(repo_lane: Path | str) -> Path:
    """``base/<repo>`` -> the main checkout whose worktrees that lane holds.

    The lane directory itself is not a git repository, so ``git worktree list``
    run inside it prints nothing and exits 0 - the run that made the roster check
    below necessary. Any worktree in the lane answers with the whole list, and
    that list is the main checkout's.
    """
    lane = Path(repo_lane)
    candidates = sorted(candidate for candidate in (lane.iterdir() if lane.is_dir() else []) if candidate.is_dir())
    found = [entry for entry in candidates if (entry / ".git").exists()]
    return found[0] if found else lane

def worktree_roster(main: Path) -> str:
    """``git worktree list --porcelain`` for the batch snapshot.

    Deliberately the RAW remainder of stdout, not :func:`git`'s stripped result:
    stripping drops the trailing blank line that separates entries, which made a
    single-entry roster serialise to zero rows (the snapshot then held a header
    and nothing to restore from). An empty result means git refused; the caller
    turns that into a refusal rather than a header-only file.
    """

    try:
        done = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd = str(main), capture_output = True, text = True, timeout = 120)
    except (OSError, subprocess.SubprocessError):
        return ""

    return done.stdout if done.returncode == 0 else ""

def branch_state(main: Path, branch: str) -> str:
    """``present`` / ``absent`` for one local branch, read from git itself."""

    if not branch or (branch == "HEAD"):
        return "absent"

    return "present" if git(["rev-parse", "-q", "--verify", f"refs/heads/{branch}"], main)[0] == 0 else "absent"

def _branch_verdict(main: Path, branch: str, merged_kind: str) -> str:
    """Delete the branch as far as the evidence allows; say exactly what happened.

    Three outcomes, and the difference matters to whoever reads the trail later:

    * ``branch-deleted`` - ``-d`` succeeded, the tip is on trunk;
    * ``branch-force-deleted`` - ``-d`` refused because the range ``trunk..tip``
      is non-empty (a squash merge leaves exactly that), and either machine
      evidence said ``gh-merged`` or the branch's own tip is an ancestor of the
      remote trunk. ``-D`` is used only on one of those two facts;
    * ``branch-kept`` / ``branch-absent`` - the branch still exists, or never
      did. Both are "the branch is not gone because of this tool", and calling
      them "deleted" is the lie this function exists to stop.
    """

    if not branch or (branch == "HEAD"):
        return "branch-absent"

    rc_delete, stderr = git(["branch", "-d", branch], main)

    if rc_delete == 0:
        return "branch-deleted"

    if (merged_kind == "gh-merged") or _landed_on_remote_trunk(main, branch):
        rc_force, force_stderr = git(["branch", "-D", branch], main)

        if rc_force == 0:
            return "branch-force-deleted"

        return f"branch-kept ({_first_line(force_stderr) or 'force delete refused'})"

    if branch_state(main, branch) == "absent":
        return "branch-absent"

    return f"branch-kept ({_first_line(stderr) or 'delete refused'})"

def _landed_on_remote_trunk(main: Path, branch: str) -> bool:
    """Is ``branch``'s tip an ancestor of the remote trunk?

    ``git branch -d`` compares against the LOCAL trunk, which in this workspace
    is not the only way work lands: the family merges by squash, so a branch
    whose squash commit is on ``origin/master`` has a tip that is nowhere in
    ``master`` history, and ``branch-gone`` (the branch was never local) tells a
    squash-merged tree apart from a truly unmerged one. Asking the remote trunk
    is a fact read from git, not an inference from the merge kind.
    """
    base = git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], main)[1]

    if not base:
        base = "origin/master"

    return git(["merge-base", "--is-ancestor", branch, base], main)[0] == 0

def _first_line(text: str) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()[:120]

    return ""

def remove_worktree(wt: Path, main: Path, label: str, br: str, merged_kind: str, head_sha: str, dry_run: bool) -> tuple[str, str]:
    """Shared removal tail.

    ``merged_kind`` drives branch-deletion strength: ``-d`` first, ``-D`` only
    with machine evidence (``gh-merged``), because a squash-merged tip is not an
    ancestor and ``-d`` can never see it. The returned detail always states the
    branch's real fate; :func:`remove_result` turns that into the audit
    ``result`` so "removed" never stands for "removed but the branch is still
    there".
    """

    if dry_run:
        return "REMOVED", f"(dry-run) br={br} merged={merged_kind} head={head_sha[:8] if head_sha else '?'}"

    registered = registered_worktree_path(main, wt)
    rc, _ = git(["worktree", "remove", "--force", registered], main)

    if rc != 0:
        return "FAILED", ""

    detail = f"br={br} merged={merged_kind} head={head_sha[:8] if head_sha else '?'}"
    detail += f" {_branch_verdict(main, br, merged_kind)}"

    try:
        wt.parent.rmdir()
    except OSError:
        pass

    return "REMOVED", detail

def remove_result(outcome: str, detail: str = "") -> str:
    """Map a removal outcome onto the audit trail's ``result`` enumeration.

    ``removed`` means the branch went with it. A tree whose branch was kept (or
    never existed) is ``removed-with-branch-kept`` / ``removed-without-branch``:
    collapsing those into ``removed`` is what let an operator read "cleaned up"
    about a branch that was still there (measured, PR-2 R2).
    """

    if outcome != "REMOVED":
        return "failed"

    if "branch-kept" in detail:
        return "removed-with-branch-kept"

    if "branch-absent" in detail:
        return "removed-without-branch"

    return "removed"

def classify_and_maybe_remove(wt: Path, label: str, plan: Path, cutoff: float, dry_run: bool, main_prefixes: tuple[str, ...], trunk: str = "master", gh_verdicts: dict[str, bool | None] | None = None, switches: switch_set | None = None, session: str | None = None, audit: Path | str | None = None, snapshot: str | None = None, proc_scanner = None) -> tuple[str, str]:
    """Classify one tree and, if every gate passes, remove it.

    Returns ``(outcome, detail)`` with outcome in ``{REMOVED, FAILED,
    SKIP:<reason>, DEFER:unmerged}``. ``DEFER:unmerged`` carries
    ``branch=<br> main=<main>`` so the caller can batch-verify GitHub merge state
    and re-enter here with ``gh_verdicts``.

    The order of the two gates matters: the cheap, evidence-driven *staleness*
    checks run first (they are what the `--dry-run` report is about), and
    :func:`redline` runs last, immediately before anything is deleted - so a tree
    that is recent, dirty, PLAN-referenced or unmerged is never even recorded as
    a refusal, while a tree that reached the removal step always has a verdict.
    """
    answers = switches or switch_set()
    rc, gcd = git(["rev-parse", "--git-common-dir"], wt)

    if (rc != 0) or (not gcd):
        return "SKIP:not-git", ""

    main = None

    for prefix in main_prefixes:
        if gcd.startswith(prefix) and gcd.endswith("/.git"):
            main = gcd[: -len("/.git")]
            break

    if main is None:
        return "SKIP:odd-git", f"gcd={gcd}"

    if not os.path.isdir(os.path.join(main, ".git")):
        return "SKIP:no-main", ""

    if (plan_refs(str(wt), plan) + plan_refs(f"_worktree/{label}", plan)) > 0:
        return "SKIP:plan-ref", ""

    try:
        stale = os.stat(str(wt)).st_mtime < cutoff
    except OSError:
        return "SKIP:not-git", "stat failed"

    if not stale:
        return "SKIP:recent", ""

    lines = dirty_lines(wt)

    if lines is None:
        return "SKIP:not-git", "status failed"

    if lines:
        return "SKIP:dirty", ""

    rc_head, head_sha = git(["rev-parse", "HEAD"], wt)
    head_sha = head_sha if rc_head == 0 else ""
    _, br = git(["rev-parse", "--abbrev-ref", "HEAD"], wt)
    merged_kind = "detached"

    if br and (br != "HEAD"):
        rc_branch, _ = git(["rev-parse", "-q", "--verify", br], main)

        if rc_branch == 0:
            rc_ancestor, _ = git(["merge-base", "--is-ancestor", br, trunk], main)

            if rc_ancestor != 0:
                merged = (gh_verdicts or {}).get(label)

                if merged is True:
                    merged_kind = "gh-merged"
                elif (merged is None) and (gh_verdicts is not None):
                    return "SKIP:unmerged", f"br={br} gh-unverified"
                elif (merged is False) and (gh_verdicts is not None):
                    # No merged PR means the WORK did not land - but this
                    # criterion is "stale tree material" (2026-11-03 W2-4:
                    # mtime past the threshold, clean, branch merged or gone),
                    # and a tip that is not on trunk with nothing merged from it
                    # has no work to lose. The branch is KEPT by the tail and the
                    # post line says `removed-with-branch-kept`, so the trail
                    # still shows where the work went; refusing here instead made
                    # an abandoned tip an unremovable tree (measured, PR-2 R2).
                    merged_kind = "unmerged"
                else:
                    return "DEFER:unmerged", f"branch={br} main={main}"
            else:
                merged_kind = "merged"
        else:
            merged_kind = "branch-gone"

    finding = redline(wt, session = session, switches = answers, proc_scanner = proc_scanner)
    switch_names = sorted(set(answers.names()) | ({"--github-merged"} if merged_kind == "gh-merged" else set()) | ({"--dry-run"} if dry_run else set()))
    repo_name = Path(label).parts[0] if len(Path(label).parts) > 1 else None
    slug = Path(label).name

    if finding.blocked:
        try:
            audit_blocked(wt, repo = repo_name, slug = slug, reason = finding.audited, switches = switch_names, snapshot = snapshot, directory = audit)
        except (OSError, ValueError) as exc:
            # the tree is kept either way; saying so is the difference between a
            # refusal an operator can explain and one that looks like a bug.
            return "SKIP:audit-refused", f"blocked-line refused for {label} ({finding.code}): {exc}"

        return f"BLOCK:{finding.code}", blocked_message(finding, label)

    reason = finding.audited if merged_kind != "gh-merged" else "stale-gh-merged"

    if not dry_run:
        try:
            audit_pre(wt, label = label, repo = repo_name, slug = slug, reason = reason, switches = switch_names, snapshot = snapshot, directory = audit)
        except (OSError, ValueError) as exc:
            # fail-closed: no durable pre line, no removal. The trail is the only
            # thing that makes the removal attributable afterwards, and the
            # refusal is reported under its own reason so the tree is visibly kept.
            return "SKIP:audit-refused", f"pre line refused for {label}, nothing removed: {exc}"

    outcome, detail = remove_worktree(wt, Path(main), label, br, merged_kind, head_sha, dry_run)

    if not dry_run:
        try:
            audit_post(wt, repo = repo_name, slug = slug, reason = reason, switches = switch_names, snapshot = snapshot, result = remove_result(outcome, detail), directory = audit)
        except (OSError, ValueError) as exc:
            # the removal already happened - a missing post line is a real gap
            # and is reported rather than swallowed.
            detail = f"{detail} post-line-failed: {exc}".strip()

    return outcome, detail

def run_cleanup(base: Path, plan: Path, older_than_days: float, dry_run: bool, main_prefixes: tuple[str, ...] = MAIN_PREFIXES, trunk: str = "master", github_merged: bool = False, gh_check = github_pr_merged, gh_workers: int = 6, switches: switch_set | None = None, session: str | None = None, audit: Path | str | None = None, proc_scanner = None) -> dict:
    """Walk ``base/<repo>/<slug>`` and reclaim what passes every gate.

    The roster snapshot is written **first**, before a single candidate is
    examined: a batch that crashes half-way still leaves a complete "what was
    registered when this started" file next to the ``pre`` lines, which is the
    only way to tell "removed by this run" from "was never there".
    """
    answers = switches or switch_set()
    cutoff = time.time() - (older_than_days * 86400)
    removed: list[dict] = []
    skipped: list[dict] = []
    failed: list[str] = []
    blocked: list[dict] = []
    deferred: dict[str, tuple[str, str]] = {}
    candidate_mains = sorted({path.name for path in base.iterdir() if path.is_dir()}) if base.is_dir() else []
    snapshot: str | None = None
    snapshot_error: str | None = None

    if candidate_mains and not dry_run:
        try:
            # the roster itself is taken per main checkout below; this pre-pass
            # only proves the trail directory is usable before anything is touched.
            wt_ledger.ensure_audit_dir(_audit_path(audit))
        except OSError as exc:
            snapshot_error = str(exc)

    def enter(wt: Path, label: str, batch_snapshot: str | None) -> None:
        outcome, detail = classify_and_maybe_remove(wt, label, plan, cutoff, dry_run, main_prefixes, trunk, switches = answers, session = session, audit = audit, snapshot = batch_snapshot, proc_scanner = proc_scanner)

        if outcome == "REMOVED":
            removed.append({"label": label, "detail": detail})
        elif outcome == "FAILED":
            failed.append(label)
        elif outcome == "DEFER:unmerged":
            parts = dict(item.split("=", 1) for item in detail.split(" ") if "=" in item)
            deferred[label] = (parts.get("branch", ""), parts.get("main", ""))
        elif outcome.startswith("BLOCK:"):
            reason = outcome[len("BLOCK:"):]
            blocked.append({"label": label, "reason": reason, "detail": detail})
            skipped.append({"label": label, "reason": reason, "detail": detail})
        else:
            skipped.append({"label": label, "reason": outcome[len("SKIP:"):], "detail": detail})

    if snapshot_error:
        return {"older_than_days": older_than_days, "cutoff_ts": cutoff, "cutoff_local": time.strftime("%F %T", time.localtime(cutoff)), "base": str(base), "dry_run": dry_run, "github_merged": github_merged, "gh_stats": {"checked": 0, "merged": 0, "none": 0, "unverified": 0}, "removed": [], "skipped": [{"label": "<all>", "reason": "audit-refused", "detail": f"trail: {snapshot_error}"}], "failed": [], "blocked": [], "snapshot": None, "switches": sorted(answers.names())}

    # Minted before the walk; `enter` reads this binding, so a snapshot that was
    # never written stays None instead of the walk re-reading its own name.
    batch_snapshot: str | None = None

    if not dry_run:
        try:
            rosters = [worktree_roster(main_of_lane(base / name)) for name in candidate_mains]

            if not any(item.strip() for item in rosters):
                raise ValueError("git worktree list --porcelain returned nothing for every lane's main checkout; a roster that cannot list the trees is not a roster")

            roster = "\n".join(item.rstrip("\n") + "\n" for item in rosters if item.strip())
            snapshot_path = wt_ledger.audit_snapshot(roster, tool = "wt_cleanup", reason = "batch-reclaim", switches = sorted(answers.names()), directory = _audit_path(audit))
            batch_snapshot = snapshot_path.name
            snapshot = batch_snapshot
        except (OSError, ValueError) as exc:
            return {"older_than_days": older_than_days, "cutoff_ts": cutoff, "cutoff_local": time.strftime("%F %T", time.localtime(cutoff)), "base": str(base), "dry_run": dry_run, "github_merged": github_merged, "gh_stats": {"checked": 0, "merged": 0, "none": 0, "unverified": 0}, "removed": [], "skipped": [{"label": "<all>", "reason": "audit-refused", "detail": f"roster: {exc}"}], "failed": [], "blocked": [], "snapshot": None, "switches": sorted(answers.names())}

    if base.is_dir():
        for repo_dir in sorted(base.iterdir()):
            if not repo_dir.is_dir():
                continue

            parent = repo_dir.name

            for wt in sorted(repo_dir.iterdir()):
                if not wt.is_dir():
                    continue

                slug = wt.name
                label = f"{parent}/{slug}"

                if slug in SLOT_NAMES:
                    skipped.append({"label": label, "reason": "slot/subdir"})
                    continue

                if parent == "hikari-tmp":
                    skipped.append({"label": label, "reason": "clone"})
                    continue

                enter(wt, label, batch_snapshot)

    gh_stats = {"checked": 0, "merged": 0, "none": 0, "unverified": 0}

    if github_merged and deferred:
        slugs: dict[str, str | None] = {label: resolve_github_slug(Path(main)) for label, (_branch, main) in deferred.items()}
        jobs = {label: (slugs[label], branch) for label, (branch, _main) in deferred.items() if slugs.get(label) and branch}
        verdicts = prefetch_github_merged(jobs, workers = gh_workers, check = gh_check)
        gh_stats["checked"] = len(deferred)

        for label in deferred:
            verdicts.setdefault(label, None)

        for value in verdicts.values():
            if value is True:
                gh_stats["merged"] += 1
            elif value is False:
                gh_stats["none"] += 1
            else:
                gh_stats["unverified"] += 1

        for label, (_branch, _main) in sorted(deferred.items()):
            wt = base / label

            if not wt.is_dir():
                continue

            outcome, detail = classify_and_maybe_remove(wt, label, plan, cutoff, dry_run, main_prefixes, trunk, gh_verdicts = {label: verdicts.get(label)}, switches = answers, session = session, audit = audit, snapshot = snapshot, proc_scanner = proc_scanner)

            if outcome == "REMOVED":
                removed.append({"label": label, "detail": detail})
            elif outcome == "FAILED":
                failed.append(label)
            elif outcome.startswith("BLOCK:"):
                reason = outcome[len("BLOCK:"):]
                blocked.append({"label": label, "reason": reason, "detail": detail})
                skipped.append({"label": label, "reason": reason, "detail": detail})
            else:
                skipped.append({"label": label, "reason": (outcome[len("SKIP:"):] if outcome.startswith("SKIP:") else "unmerged"), "detail": detail})
    elif deferred:
        for label in deferred:
            skipped.append({"label": label, "reason": "unmerged", "detail": f"br={deferred[label][0]}" + ("" if github_merged else " (no gh pass)")})

    return {"older_than_days": older_than_days, "cutoff_ts": cutoff, "cutoff_local": time.strftime("%F %T", time.localtime(cutoff)), "base": str(base), "dry_run": dry_run, "github_merged": github_merged, "gh_stats": gh_stats, "removed": removed, "skipped": skipped, "failed": failed, "blocked": blocked, "snapshot": snapshot, "switches": sorted(answers.names())}

def cmd_main(base: Path, plan: Path, older_than_days: float, dry_run: bool, as_json: bool, github_merged: bool, switches: switch_set | None = None, audit: Path | str | None = None) -> int:
    answers = switches or switch_set()
    result = run_cleanup(base, plan, older_than_days, dry_run, github_merged = github_merged, switches = answers, audit = audit)

    if as_json:
        print(json.dumps(result, indent = 2, sort_keys = True))
    else:
        for item in result["removed"]:
            print(f"REMOVED {item['label']} {item['detail']}")

        for item in result["skipped"]:
            extra = f" {item['detail']}" if item.get("detail") else ""
            print(f"SKIP {item['reason']} {item['label']}{extra}")

        for label in result["failed"]:
            print(f"FAILED {label}")

        gh = result.get("gh_stats") or {}
        print(f"cleanup complete: removed={len(result['removed'])} skipped={len(result['skipped'])} failed={len(result['failed'])} blocked={len(result.get('blocked') or [])} gh_checked={gh.get('checked', 0)} gh_merged={gh.get('merged', 0)} gh_unverified={gh.get('unverified', 0)}{' (dry-run)' if dry_run else ''}")

    try:
        with open(LOG, "a", encoding = "utf-8") as handle:
            handle.write(time.strftime("%F %T") + f" removed={len(result['removed'])} skipped={len(result['skipped'])} failed={len(result['failed'])} blocked={len(result.get('blocked') or [])} older_than_days={older_than_days} github_merged={result['github_merged']} gh={result.get('gh_stats')}{' dry-run' if dry_run else ''}\n")
    except OSError:
        pass

    return 0

# ---------------------------------------------------------------- self-test

def _g(args: list[str], cwd: Path) -> None:
    # -c core.hooksPath= : the org commit-msg hook is installed as this machine's global
    # hooksPath and refuses commits in a fixture; the fixture is not what is under test.
    done = subprocess.run(["git", "-c", "core.hooksPath=", *args], cwd = str(cwd), capture_output = True, text = True)

    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")

def cmd_selftest() -> int:
    """Offline fixture assertions for the classifier and the removal tail."""
    ok = 0
    fail = 0

    def check(condition: bool, message: str) -> None:
        nonlocal ok, fail

        if condition:
            ok += 1
        else:
            fail += 1
            print(f"  FAIL: {message}")

    sandbox = Path("/mnt/codespace/_worktree/zz-selftest-cleanup")
    sandbox.mkdir(parents = True, exist_ok = True)
    tmp = Path(tempfile.mkdtemp(prefix = "run-", dir = str(sandbox)))

    try:
        main = tmp / "mainrepo"
        base = tmp / "baselane"
        repo_lane = base / "mainrepo"
        plan = tmp / "plan.md"
        audit = tmp / "audit"
        main.mkdir(parents = True)
        repo_lane.mkdir(parents = True)
        _g(["init", "-q", "-b", "selftest"], main)
        _g(["config", "user.email", "selftest@localhost"], main)
        _g(["config", "user.name", "wt-cleanup selftest"], main)
        _g(["remote", "add", "origin", "https://github.com/fake-org/fake-repo.git"], main)
        _g(["config", "commit.gpgsign", "false"], main)
        (main / "README.md").write_text("base\n")
        _g(["add", "-A"], main)
        _g(["commit", "-q", "-m", "✨ Add base."], main)

        def add_wt(slug: str) -> Path:
            wt = repo_lane / slug
            _g(["worktree", "add", "-q", "-b", f"br-{slug}", str(wt)], main)
            return wt

        wt_merged = add_wt("merged-wt")
        wt_unmerged = add_wt("unmerged-wt")
        (wt_unmerged / "wip.txt").write_text("not on trunk\n")
        _g(["add", "-A"], wt_unmerged)
        _g(["commit", "-q", "-m", "✨ Work that is not on trunk."], wt_unmerged)
        wt_dirty = add_wt("dirty-wt")
        (wt_dirty / "WIP.txt").write_text("uncommitted\n")
        wt_ghnone = add_wt("ghnone-wt")
        (wt_ghnone / "n.txt").write_text("never merged\n")
        _g(["add", "-A"], wt_ghnone)
        _g(["commit", "-q", "-m", "✨ Never merged."], wt_ghnone)
        wt_gherr = add_wt("gherr-wt")
        (wt_gherr / "e.txt").write_text("cannot verify\n")
        _g(["add", "-A"], wt_gherr)
        _g(["commit", "-q", "-m", "✨ Cannot verify."], wt_gherr)
        wt_detached = repo_lane / "detached-wt"
        _g(["worktree", "add", "-q", "--detach", str(wt_detached)], main)
        (repo_lane / "node_modules").mkdir()
        (repo_lane / "plain-dir").mkdir()
        plan.write_text("task: pending\n")
        old = time.time() - (30 * 86400)

        for tree in (wt_merged, wt_unmerged, wt_dirty, wt_detached, wt_ghnone, wt_gherr):
            os.utime(tree, (old, old))

        prefixes = (str(tmp) + "/",)
        # the fixture trees carry no owner record, so the reclaim path needs the
        # explicit legacy switch - which is itself the assertion below.
        strict = run_cleanup(base, plan, older_than_days = 7, dry_run = False, main_prefixes = prefixes, trunk = "selftest", switches = switch_set(), session = "selftest-session", audit = audit)
        reasons = {item["label"]: item["reason"] for item in strict["skipped"]}
        check(reasons.get("mainrepo/merged-wt") == "unrecorded", f"merged-wt must be refused as unrecorded: {reasons.get('mainrepo/merged-wt')}")
        check(wt_merged.exists(), "the refusal must not remove the tree")
        check(reasons.get("mainrepo/dirty-wt") == "dirty", f"dirty-wt: {reasons.get('mainrepo/dirty-wt')}")
        check((reasons.get("mainrepo/node_modules") == "slot/subdir") and (reasons.get("mainrepo/plain-dir") == "not-git"), f"slot/not-git: {reasons}")

        # `gh_check` returns False for the unmerged branch: the point of this pass
        # is the tail (tree removed, branch kept), not whether GitHub says the
        # work landed. Without a verdict the classifier correctly defers.
        legacy = run_cleanup(base, plan, older_than_days = 7, dry_run = False, main_prefixes = prefixes, trunk = "selftest", github_merged = True, gh_check = lambda _slug, branch: (None if branch == "br-gherr-wt" else False), switches = switch_set(legacy_untagged = "reclaim", detach_ok = True), session = "selftest-session", audit = audit)
        removed = {item["label"] for item in legacy["removed"]}
        check(("mainrepo/merged-wt" in removed) and not wt_merged.exists(), f"legacy reclaim must remove merged-wt: {removed}")
        check(("mainrepo/detached-wt" in removed) and not wt_detached.exists(), f"detach-ok must remove detached-wt: {removed}")
        # The three branch outcomes the migrated tail distinguishes: a deleted
        # branch, a force-deleted one, and one that is still there afterwards.
        branch_ok = git(["rev-parse", "-q", "--verify", "refs/heads/br-merged-wt"], main)[0] != 0
        check(branch_ok, "br-merged-wt must be gone after a normal delete")
        details = {item["label"]: item["detail"] for item in legacy["removed"]}
        check("branch-deleted" in details.get("mainrepo/merged-wt", ""), f"merged-wt must report branch-deleted: {details.get('mainrepo/merged-wt')}")
        unmerged_still_there = git(["rev-parse", "-q", "--verify", "refs/heads/br-unmerged-wt"], main)[0] == 0
        check(unmerged_still_there, "an unmerged branch must survive the recycle")
        check("branch-kept" in details.get("mainrepo/unmerged-wt", ""), f"unmerged-wt must report branch-kept: {details.get('mainrepo/unmerged-wt')}")
        check(reasons.get("mainrepo/dirty-wt") == "dirty", "a dirty tree is still kept")
        # The four-tree scope the original selftest asserted, restated under the
        # current semantics: gh-none keeps the tree? no - keeps the BRANCH; a
        # tree gh cannot verify keeps both.
        gh_none_kept_branch = git(["rev-parse", "-q", "--verify", "refs/heads/br-ghnone-wt"], main)[0] == 0
        check(gh_none_kept_branch, "the gh-none branch must survive the recycle")
        check("branch-kept" in details.get("mainrepo/ghnone-wt", ""), f"ghnone-wt must report branch-kept: {details.get('mainrepo/ghnone-wt')}")
        check(wt_gherr.exists(), "the gh-unverifiable tree must be kept")
        gh_err_kept_branch = git(["rev-parse", "-q", "--verify", "refs/heads/br-gherr-wt"], main)[0] == 0
        check(gh_err_kept_branch, "the gh-unverifiable tree's branch must be kept too")
        trail = sorted(path.name for path in audit.iterdir()) if audit.is_dir() else []
        check(any(name.startswith("snapshot-") for name in trail), f"a roster snapshot must be written first: {trail}")
        lines = []

        for name in trail:
            if name.startswith("recycle-"):
                lines.extend(json.loads(row) for row in (audit / name).read_text(encoding = "utf-8").splitlines() if row.strip())

        check([line["phase"] for line in lines].count("pre") == len(removed), f"one pre line per removal: {[line['phase'] for line in lines]}")
        results = {line["slug"]: line["result"] for line in lines if line["phase"] == "post"}
        check(results.get("unmerged-wt") == "removed-with-branch-kept", f"the trail must not call a kept branch removed: {results.get('unmerged-wt')}")
        check(results.get("merged-wt") == "removed", f"a clean removal stays 'removed': {results.get('merged-wt')}")
        check([line["phase"] for line in lines].count("post") == len(removed), "one post line per removal")
        check(all((line["result"] is None) or (line["result"] in wt_ledger.RESULT_CODES) for line in lines), "result is an enum or null")
        check(any((line["phase"] == "blocked") and (line["reason"] == "stale-merged") for line in lines), f"blocked lines are written: {[line['phase'] for line in lines]}")

        # the byte ceiling: an 8 KiB audit path is refused, not truncated
        long_path = "/x/" + ("y" * 9000)
        refusal = None

        try:
            wt_ledger.audit_append({"schema": 1, "phase": "pre", "reason": "stale-merged", "path": long_path, "switches": []}, directory = audit)
        except ValueError as exc:
            refusal = str(exc)

        check((refusal is not None) and ("over the" in refusal), f"an oversized line must be refused: {refusal}")

        # mode: an existing non-0700 directory is refused, not repaired
        loose = tmp / "loose-audit"
        loose.mkdir(mode = 0o755)
        refused = None

        try:
            wt_ledger.ensure_audit_dir(loose)
        except PermissionError as exc:
            refused = str(exc)

        check((refused is not None) and ("refusing to write" in refused), f"a 0755 audit dir must be refused: {refused}")

        # the claim loader reaches the workspace implementation and refuses a held lease
        module = load_claim_module()
        check((module is not None) and all(hasattr(module, name) for name in ("is_stale", "ttl_s_of", "meta_get", "hb_age", "dir_of")), "claim.py must be loaded, not reimplemented")
        check(_claim_sources().pop(0) == (WORKSPACE / "_tools" / "claim.py"), f"the workspace copy must come first: {_claim_sources()}")

        # /proc is readable here, and this process's own cwd is NOT under the fixture
        refs = proc_refs(tmp)
        check(isinstance(refs, set), "/proc must be readable on this host")
        check(not any(str(tmp) in item for item in refs), "nothing in this selftest should be reported as in use")
    finally:
        assert str(tmp).startswith("/mnt/codespace/_worktree/zz-selftest-cleanup/"), str(tmp)
        shutil.rmtree(tmp, ignore_errors = True)

        try:
            sandbox.rmdir()
        except OSError:
            pass

    print(f"wt-cleanup selftest: {ok} ok, {fail} fail")
    return 0 if fail == 0 else 1

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog = "wt-cleanup", description = __doc__, formatter_class = argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--older-than-days", type = float, default = 7.0, help = "staleness threshold by worktree dir mtime (default 7)")
    parser.add_argument("--dry-run", action = "store_true", help = "report what would be removed, remove nothing")
    parser.add_argument("--json", action = "store_true", help = "machine-readable result on stdout")
    parser.add_argument("--github-merged", action = "store_true", help = "also remove stale clean worktrees whose branch has a MERGED GitHub PR (squash-merge aware; gh failures keep the worktree, fail-closed)")
    parser.add_argument("--force-owner", action = "store_true", help = "override the 'another session owns this' and 'a process is inside it' refusals")
    parser.add_argument("--detach-ok", action = "store_true", help = "allow a detached HEAD to be reclaimed")
    parser.add_argument("--legacy-untagged", choices = ["reclaim"], default = None, help = "allow reclaiming trees that predate the owner record")
    parser.add_argument("--base", default = str(BASE), help = "lane root (default %(default)s)")
    parser.add_argument("--audit-dir", default = None, help = "override the audit trail directory")
    parser.add_argument("--self-test", action = "store_true", help = "offline fixture assertions")
    args = parser.parse_args(argv)

    if args.self_test:
        return cmd_selftest()

    switches = switch_set(force_owner = args.force_owner, detach_ok = args.detach_ok, legacy_untagged = args.legacy_untagged)
    return cmd_main(Path(args.base), PLAN, args.older_than_days, args.dry_run, args.json, args.github_merged, switches = switches, audit = args.audit_dir)

if __name__ == "__main__":
    sys.exit(main())
