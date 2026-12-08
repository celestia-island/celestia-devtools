#!/usr/bin/env python3
"""Worktree ownership records and the recycle audit trail (PR-1 scope).

Two things live here, both as plain functions with no side effects beyond the
paths they are handed:

* the **owner record** a worktree gets when it is created (who asked for it,
  when, at which HEAD), stored inside the worktree's own git administration
  directory so no tool has to learn a new file name in the working tree;
* the **recycle audit** writer, an append-only JSONL trail meant to be filled
  *before* something is removed. This module only writes; the decision to refuse
  a removal lives in PR-2.

Why the owner record sits in ``<git-common-dir>/worktrees/<slug>/``: that
directory holds ``HEAD`` and ``gitdir`` too, and ``git worktree remove`` /
``git worktree prune`` delete it as a unit. Putting the record there means it
dies with the tree for the same reason the tree's own refs die, and it cannot
appear in ``git status`` — the tests check that against a real repository rather
than taking this paragraph's word for it. A second copy under
``<git-common-dir>/wt-owner/`` outlives a removal that takes the worktree
directory with it, which is exactly what the 2026-12-08 incident erased.

Claim *lease* semantics are deliberately absent here. The workspace already has
one implementation (``_tools/claim.py``) and a second, drifting copy would be
worse than none; PR-2's ``redline()`` reuses that implementation. The record
only stores the ``(repo, domain)`` pair ``wt_new --claim`` was given, if any.

Nothing here raises at a caller that only wanted to create a worktree: every
write returns an error string instead, and the caller decides whether that is
fatal.

Record layout (schema 1, closed key set)::

    {"schema": 1, "tool": "wt_new", "created_at": "...", "created_unix": 0,
     "owner":  {"label": "...", "source": "...", "session_id": null,
                "profile": null, "ppid": 0, "uid": 0},
     "claim":  {"repo": "...", "domain": "..."} | {"repo": null, "domain": null},
     "repo": "...", "slug": "...", "worktree_realpath": "/mnt/codespace/_worktree/...",
     "head": "<40-hex>", "branch": "...",
     "worktree": {"st_dev": 0, "st_ino": 0}}

Audit line layout::

    {"schema": 1, "phase": "pre" | "post" | "blocked", "at": "...", "tool": "...",
     "tool_path": "...", "session_id": null, "profile": null, "ppid": 0, "uid": 0,
     "host": "...", "git": {...}, "worktree": {...}, "owner": {...},
     "claim": {...}, "reason": {"code": "<ENUM>", "switches": [...]},
     "worktree_path": "...", "snapshot": null, "result": "<ENUM>"}

No free-form text goes into the trail: ``reason`` is an enumerated code plus a
list of switch names, and ``tool_path`` / ``worktree_path`` are paths the tool
derived. :func:`redact` runs over every string on the way out as a second line
of defence, and :func:`audit_append` refuses a line that would exceed
:data:`MAX_LINE_BYTES`.
"""

from __future__ import annotations
import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import time
from pathlib import Path

SCHEMA = 1

#: File name of the owner record inside the worktree admin directory.
OWNER_NAME = "wt-owner.json"

#: Second copy, keyed by hash of the worktree's real path, under the common git
#: dir. It outlives the admin directory a `git worktree remove` deletes.
FALLBACK_DIRNAME = "wt-owner"

#: Default audit directory.  ``/mnt/work`` is the workspace's home for runtime
#: data (AGENTS [[infra]]); nothing there is a git tree.
AUDIT_DIR = Path("/mnt/work/wt-recycle-audit")

#: One appended line must fit in this many bytes. Oversized payloads are
#: refused, never truncated: a half-written JSON object in an audit trail is
#: worse than a missing entry, because it looks like evidence.
MAX_LINE_BYTES = 4096

#: Directory mode the trail must have. An existing directory with another mode
#: is refused rather than chmod'ed: it may be somebody else's.
AUDIT_DIR_MODE = 0o700

#: The only environment keys this module records. Anything else — notably
#: tokens exported into the shell — stays out of the append-only trail by
#: construction, not merely by redaction.
SESSION_ENV = ("DSH_SESSION_ID", "DSH_PROFILE")

#: Enumerated reason codes for an audit entry. A dict here would be free text;
#: these codes are what a reader can group and count.
REASON_CODES = ("stale-merged", "stale-gh-merged", "stale-detached", "batch", "manual")

#: TOKEN=… with a vendor-shaped value (GitHub, OpenAI, Slack, AWS access key).
_CREDENTIAL_ASSIGNMENT = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*=(?:gh[pousr]_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9-]{8,}|xox[abprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{16})")
#: ``Authorization: Bearer <token>``.
_CREDENTIAL_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")
#: A bare vendor prefix followed by a long body, no key= in sight.
_CREDENTIAL_BARE = re.compile(r"\b(?:gh[pousr]|sk|xox[abprs]|AKIA)[_-]?[A-Za-z0-9]{12,}")
#: ``password=…`` / ``secret: …`` where nothing better can be said of the value.
_CREDENTIAL_WORD = re.compile(r"(?i)\b(password|passwd|pwd|secret|token)\s*[=:]\s*\S+")
_CREDENTIAL_PATTERNS = (_CREDENTIAL_ASSIGNMENT, _CREDENTIAL_BEARER, _CREDENTIAL_BARE, _CREDENTIAL_WORD)
USERINFO = re.compile(r"(?P<scheme>\b[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<user>[^/@\s:]+)(?::[^/@\s]*)?@")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(r"(?<![:.\w])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![:.\w])")

# ------------------------------------------------------------------ utilities

def _git(args: list[str], cwd: Path | str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd = str(cwd), capture_output = True, text = True, encoding = "utf-8", errors = "replace", timeout = 120)
    except (OSError, subprocess.SubprocessError) as exc:  # git missing or hung
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))

def redact(value: str) -> str:
    """Mask credential-shaped text, URL userinfo and IP literals.

    MUT:redaction-not-applied — returning the argument unchanged reddens
    ``test_redact_masks_credential_shapes_and_addresses``.
    """
    text = value

    for pattern in _CREDENTIAL_PATTERNS:
        text = pattern.sub("<redacted:credential>", text)

    text = USERINFO.sub(lambda match: match.group("scheme") + "<redacted:user>@", text)

    def _mask(match: re.Match[str]) -> str:
        candidate = match.group(0)

        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            return candidate

        return "<redacted:ip>"

    return _IPV6.sub(_mask, _IPV4.sub(_mask, text))

def session_identity() -> dict[str, object]:
    """The identity block every record and audit line carries.

    Only :data:`SESSION_ENV` is consulted — a whitelist, so exporting a token
    into the shell cannot leak it into the trail. ``ppid`` and ``uid`` are the
    parts a caller cannot retype by accident, which is what keeps a removal
    attributable when the session id was forged or blank.
    """
    session = os.environ.get("DSH_SESSION_ID") or None
    profile = os.environ.get("DSH_PROFILE") or None
    return {"session_id": session, "profile": profile, "ppid": os.getppid(), "uid": os.getuid()}

def owner_label(explicit: str | None = None) -> tuple[str, str]:
    """``(label, source)``, using only evidence the caller supplied."""

    if explicit:
        return explicit, "--owner"

    if os.environ.get("CELESTIA_OWNER"):
        return os.environ["CELESTIA_OWNER"], "CELESTIA_OWNER"

    if os.environ.get("DSH_SESSION_ID"):
        return os.environ["DSH_SESSION_ID"], "DSH_SESSION_ID"

    try:
        user = subprocess.run(["git", "config", "user.name"], capture_output = True, text = True, timeout = 15).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        user = ""

    if user:
        return user, "git-config-user-name"

    if os.environ.get("USER"):
        return os.environ["USER"], "USER"

    return "unknown", "unresolved"

# ---------------------------------------------------------------- git helpers

def common_git_dir(worktree: Path | str) -> Path | None:
    """The common git directory ``<main>/.git`` the worktree belongs to."""
    done = _git(["rev-parse", "--git-common-dir"], worktree)
    raw = done.stdout.strip()

    if (done.returncode != 0) or not raw:
        return None

    path = Path(raw)

    if not path.is_absolute():
        path = Path(os.path.normpath(os.path.join(str(worktree), raw)))

    return path

def worktree_name(worktree: Path | str) -> str | None:
    """The slug git registered for this worktree, read from its ``gitdir``.

    ``git worktree move`` renames the directory but keeps the original admin
    directory name, so the directory's basename is not authoritative; the
    ``gitdir`` back-pointer is. Returns ``None`` when the back-pointer cannot be
    read or does not point at this worktree.
    """
    common = common_git_dir(worktree)

    if common is None:
        return None

    admin = common / "worktrees"
    real = os.path.realpath(str(worktree))

    try:
        candidates = sorted(entry.name for entry in admin.iterdir() if entry.is_dir())
    except OSError:
        return None

    for name in candidates:
        try:
            pointer = (admin / name / "gitdir").read_text(encoding = "utf-8", errors = "replace").strip()
        except OSError:
            continue

        if pointer and (os.path.dirname(os.path.realpath(pointer)) == real):
            return name

    return None

def owner_record_path(worktree: Path | str) -> Path | None:
    """Where the primary owner record for ``worktree`` lives, or ``None``."""
    common = common_git_dir(worktree)

    if common is None:
        return None

    name = worktree_name(worktree)

    if name is None:
        return None

    return common / "worktrees" / name / OWNER_NAME

def fallback_record_path(worktree: Path | str) -> Path | None:
    """The path of the copy that survives the admin directory being deleted."""
    common = common_git_dir(worktree)

    if common is None:
        return None

    digest = hashlib.sha256(os.path.realpath(str(worktree)).encode("utf-8")).hexdigest()[:32]
    return common / FALLBACK_DIRNAME / f"{digest}.json"

# -------------------------------------------------------------------- record

def build_owner_record(repo: str, slug: str, worktree: Path | str, *, label: str | None = None, claim: tuple[str, str] | None = None, head: str | None = None, branch: str | None = None, now: float | None = None) -> dict[str, object]:
    """The record a freshly created worktree gets. Pure: it writes nothing."""
    real = os.path.realpath(str(worktree))
    label_text, source = owner_label(label)
    identity = session_identity()
    stats = os.stat(real) if os.path.isdir(real) else None

    if head is None:
        done = _git(["rev-parse", "HEAD"], worktree)
        head = done.stdout.strip() if done.returncode == 0 else ""

    if branch is None:
        done = _git(["rev-parse", "--abbrev-ref", "HEAD"], worktree)
        branch = done.stdout.strip() if done.returncode == 0 else ""

    stamp = time.time() if now is None else now
    claim_block = {"repo": claim[0], "domain": claim[1]} if claim else {"repo": None, "domain": None}
    owner_block = {**identity, "label": redact(label_text), "source": source}
    stats_block = {"st_dev": stats.st_dev if stats else None, "st_ino": stats.st_ino if stats else None}
    record: dict[str, object] = {"schema": SCHEMA, "tool": "wt_new"}
    record["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(stamp))
    record["created_unix"] = int(stamp)
    record["owner"] = owner_block
    record["claim"] = claim_block
    record["repo"] = repo
    record["slug"] = slug
    record["worktree_realpath"] = real
    record["head"] = head
    record["branch"] = branch
    record["worktree"] = stats_block
    return record

def _write_json(path: Path, payload: dict[str, object]) -> str | None:
    """Atomically write ``payload``; error string on failure, ``None`` on success."""

    try:
        path.parent.mkdir(parents = True, exist_ok = True)
        handle, temporary = _tempfile_in(path.parent)

        try:
            with os.fdopen(handle, "w", encoding = "utf-8") as stream:
                json.dump(payload, stream, indent = 2, sort_keys = True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())

            os.replace(temporary, path)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass

            raise
    except OSError as exc:
        return f"cannot write {path}: {exc}"

    return None

def _tempfile_in(directory: Path) -> tuple[int, str]:
    return tempfile.mkstemp(dir = str(directory), prefix = ".wt-owner-", suffix = ".tmp")

def write_owner(worktree: Path | str, record: dict[str, object]) -> dict[str, object]:
    """Write the primary record and the surviving copy.

    Returns ``{"primary": path|None, "fallback": path|None, "errors": [...],
    "notes": [...]}``. A failure on either copy is reported, never raised: the
    caller creating the worktree treats a marker problem as a warning. ``notes``
    carries a partial success — the primary record written but the surviving
    copy not — which is neither silence nor a false failure.
    """
    out: dict[str, object] = {"primary": None, "fallback": None, "errors": [], "notes": []}
    primary = owner_record_path(worktree)

    if primary is None:
        out["errors"].append("worktree admin directory not found in `git worktree list`")
    else:
        try:
            error = _write_json(primary, record)
        except OSError as exc:
            error = str(exc)

        if error:
            out["errors"].append(error)
        else:
            out["primary"] = str(primary)

    fallback = fallback_record_path(worktree)

    if fallback is not None:
        try:
            error = _write_json(fallback, record)
        except OSError as exc:  # the second line of defence, not the record itself
            error = str(exc)

        if error:
            out["errors"].append(error)

            if out["primary"] is not None:
                out["notes"].append(f"owner record written, surviving copy failed: {error}")
        else:
            out["fallback"] = str(fallback)

    return out

def read_owner(worktree: Path | str) -> dict[str, object]:
    """The record describing ``worktree``, or a dict with ``present: False``.

    The primary copy wins; the fallback is consulted only when the primary is
    absent or unreadable. A record whose ``worktree_realpath`` names a different
    directory is ignored rather than trusted — a renamed or reused path must
    degrade to "no record", never to somebody else's record.
    """
    real = os.path.realpath(str(worktree))
    notes: list[str] = []
    sources = (("primary", owner_record_path(worktree)), ("fallback", fallback_record_path(worktree)))

    for kind, path in sources:
        if path is None:
            continue

        try:
            payload = json.loads(path.read_text(encoding = "utf-8"))
        except (OSError, ValueError):
            continue

        if not isinstance(payload, dict):
            continue

        if payload.get("worktree_realpath") != real:
            notes.append(f"{kind}:realpath-mismatch")
            continue

        return {"present": True, "source": kind, "path": str(path), "record": payload, "notes": notes}

    return {"present": False, "source": None, "path": None, "record": None, "notes": notes}

# --------------------------------------------------------------------- audit

def audit_dir() -> Path:
    return Path(os.environ.get("WT_RECYCLE_AUDIT_DIR", str(AUDIT_DIR)))

def ensure_audit_dir(directory: Path | None = None) -> Path:
    """Return the trail directory, creating it 0700 only when it is absent.

    An existing directory with a different mode is an error, not something to
    silently chmod: it may belong to another tool or another user's run.
    Raises ``OSError`` so the caller refuses the removal it was about to audit.
    """
    target = directory or audit_dir()

    if target.exists():
        mode = stat.S_IMODE(os.stat(str(target)).st_mode)

        if mode != AUDIT_DIR_MODE:
            raise PermissionError(f"audit directory {target} has mode {oct(mode)}, expected {oct(AUDIT_DIR_MODE)}")

        return target

    target.mkdir(mode = AUDIT_DIR_MODE, parents = True)
    os.chmod(target, AUDIT_DIR_MODE)
    return target

def audit_append(payload: dict[str, object], *, directory: Path | None = None, name: str | None = None) -> Path:
    """Append one JSON line durably. Raises ``OSError`` / ``ValueError``.

    The caller must treat any raise as "do not remove". A serialised line over
    :data:`MAX_LINE_BYTES` is REFUSED rather than truncated — truncation used to
    produce invalid JSON labelled as evidence. One ``os.write`` under
    ``O_APPEND`` keeps concurrent appenders from interleaving; ``fsync`` is what
    makes "written" survive the crash the removal itself might cause.
    """
    target = directory or audit_dir()

    if name is None:
        name = f"recycle-{time.strftime('%Y%m%d')}.jsonl"

    path = target / name
    data = (json.dumps(_jsonable(payload), sort_keys = True, ensure_ascii = False) + "\n").encode("utf-8")

    if len(data) > MAX_LINE_BYTES:
        raise ValueError(f"audit line would be {len(data)} bytes, limit {MAX_LINE_BYTES}; refusing to write a truncated record")

    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)

    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)

    return path

def audit_snapshot(porcelain: str, *, tool: str, reason_code: str, switches: list[str] | None = None, directory: Path | None = None) -> Path:
    """Freeze ``git worktree list --porcelain`` before a batch removal.

    Written to its own file so the roster stays complete even if a later step
    fails: one JSON object per porcelain line, in order, each tagged with the
    index it had in the roster. ``restorable_by`` records the command a reader
    would need to put a tree back, which is the whole point of keeping a roster.
    """
    target = ensure_audit_dir(directory)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    path = target / f"snapshot-{stamp}-{_safe_token(tool)}-{os.getpid()}.jsonl"
    identity = session_identity()
    header = {"schema": SCHEMA, "kind": "snapshot", "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": tool, "reason": {"code": reason_code, "switches": list(switches or [])}}
    header.update(identity)
    header["host"] = socket.gethostname()
    header["restorable_by"] = "git worktree add <path> <sha>"
    lines = [json.dumps(_jsonable(header), sort_keys = True, ensure_ascii = False)]

    for index, entry in enumerate(porcelain.splitlines()):
        lines.append(json.dumps(_jsonable({"i": index, "line": entry}), sort_keys = True, ensure_ascii = False))

    body = ("\n".join(lines) + "\n").encode("utf-8")

    if len(body) > (MAX_LINE_BYTES * 64):
        raise ValueError(f"roster snapshot would be {len(body)} bytes; refusing (limit {MAX_LINE_BYTES * 64})")

    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    try:
        os.write(fd, body)
        os.fsync(fd)
    finally:
        os.close(fd)

    return path

def _safe_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return token or "tool"

def _jsonable(value: object) -> object:
    """Turn a payload into JSON types, redacting every string on the way."""

    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}

    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]

    if isinstance(value, str):
        return redact(value)

    if isinstance(value, bool) or (value is None):
        return value

    if isinstance(value, Path):
        return redact(str(value))

    if isinstance(value, (int, float)):
        return value

    return redact(str(value))

def worktree_facts(worktree: Path | str) -> dict[str, object]:
    """HEAD, branch, dirt and mtime of one worktree, for an audit line."""
    facts: dict[str, object] = {}
    facts["path"] = os.path.realpath(str(worktree))
    facts["head"] = None
    facts["branch"] = None
    facts["detached"] = None
    facts["dirty"] = {"status": "unknown", "count": None}
    facts["mtime"] = None
    facts["age_days"] = None
    facts["slug"] = None

    try:
        facts["mtime"] = int(os.stat(str(worktree)).st_mtime)
        facts["age_days"] = round((time.time() - float(facts["mtime"])) / 86400.0, 3)
    except OSError:
        pass

    facts["slug"] = worktree_name(worktree)
    done = _git(["rev-parse", "HEAD"], worktree)

    if done.returncode == 0:
        facts["head"] = done.stdout.strip()

    done = _git(["rev-parse", "--abbrev-ref", "HEAD"], worktree)

    if done.returncode == 0:
        facts["branch"] = done.stdout.strip()
        facts["detached"] = facts["branch"] == "HEAD"

    done = _git(["status", "--porcelain"], worktree)

    if done.returncode != 0:
        facts["dirty"] = {"status": "git-status-failed", "count": None}
    else:
        entries = [line for line in done.stdout.splitlines() if line.strip()]
        facts["dirty"] = {"status": ("clean" if not entries else "dirty"), "count": len(entries)}

    return facts

def audit_record(*, tool: str, tool_path: str, worktree: Path | str, phase: str, reason_code: str, switches: list[str] | None = None, snapshot: str | None = None, result: str | None = None) -> dict[str, object]:
    """Assemble one audit line from facts read off disk. Pure: it writes nothing.

    ``reason_code`` must be one of :data:`REASON_CODES`; free text is refused so
    the trail stays countable and cannot smuggle a command line or a path into
    an append-only file.
    """

    if reason_code not in REASON_CODES:
        raise ValueError(f"reason code {reason_code!r} is not one of {REASON_CODES}")

    identity = session_identity()
    worktree_path = Path(worktree)
    common = common_git_dir(worktree_path)
    facts = worktree_facts(worktree_path)
    owner = read_owner(worktree_path)
    record = owner.get("record")
    owner_block: dict[str, object] = {"present": bool(owner.get("present")), "source": owner.get("source"), "notes": owner.get("notes"), "label": None, "session_id": None, "created_at": None}
    claim_block: dict[str, object] = {"repo": None, "domain": None}

    if isinstance(record, dict):
        stored_owner = record.get("owner") if isinstance(record.get("owner"), dict) else {}
        owner_block["label"] = stored_owner.get("label")
        owner_block["session_id"] = stored_owner.get("session_id")
        owner_block["created_at"] = record.get("created_at")
        stored_claim = record.get("claim") if isinstance(record.get("claim"), dict) else {}
        claim_block = {"repo": stored_claim.get("repo"), "domain": stored_claim.get("domain")}

    version = _git(["--version"], worktree_path).stdout.strip() or None
    line: dict[str, object] = {"schema": SCHEMA, "phase": phase, "tool": tool, "tool_path": str(tool_path)}
    line.update(identity)
    line["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    line["host"] = socket.gethostname()
    line["git"] = {"version": version, "repo_root": str(common.parent) if common is not None else None, "common_dir": str(common) if common is not None else None}
    line["worktree"] = facts
    line["worktree_path"] = facts["path"]
    line["owner"] = owner_block
    line["claim"] = claim_block
    line["reason"] = {"code": reason_code, "switches": list(switches or [])}
    line["snapshot"] = snapshot
    line["result"] = result
    return line

def file_mode(path: Path) -> int:
    """Permission bits of ``path`` (what the audit-mode assertions read)."""
    return stat.S_IMODE(os.stat(str(path)).st_mode)
