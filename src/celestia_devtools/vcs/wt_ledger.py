#!/usr/bin/env python3
"""Worktree ownership records and the recycle audit trail.

Two things live here, both as plain functions with no side effects beyond the
paths they are handed:

* the **owner record** a worktree gets when it is created (who asked for it,
  when, at which HEAD, under which claim), stored inside the worktree's own git
  administration directory so no tool has to learn a new file name in the
  working tree;
* the **recycle audit**, an append-only JSONL trail written *before* anything is
  removed, so a removal can be attributed after the fact.

Why the owner record sits in ``<git-common-dir>/worktrees/<slug>/``: that
directory holds ``HEAD`` and ``gitdir`` too, and ``git worktree remove`` /
``git worktree prune`` delete it as a unit. Putting the record there means it
dies with the tree for the same reason the tree's own refs die, and it cannot
appear in ``git status`` — the tests check that against a real repository
rather than taking this paragraph's word for it. A second copy under
``<git-common-dir>/wt-owner/`` outlives a removal that takes the worktree
directory with it, which is exactly what the 2026-12-08 incident erased.

Nothing here raises at a caller that only wanted to create a worktree: every
write returns an error string instead, and the caller decides whether that is
fatal.

Record layout (schema 1, closed key set)::

    {"schema": 1, "tool": "wt_new", "created_at": "...", "created_unix": 0,
     "owner":  {"label": "...", "source": "...", "session_id": null,
                "profile": null, "ppid": 0, "uid": 0},
     "claim":  {"repo": "...", "domain": "...", "detected": false, "source": null},
     "repo": "...", "slug": "...", "worktree_realpath": "/mnt/codespace/_worktree/...",
     "head": "<40-hex>", "branch": "...",
     "worktree": {"st_dev": 0, "st_ino": 0}}

Audit line layout::

    {"schema": 1, "phase": "pre" | "post", "at": "...", "tool": "...",
     "tool_path": "...", "session_id": null, "profile": null, "ppid": 0,
     "host": "...", "git": {...}, "worktree": {...}, "owner": {...},
     "claim": {...}, "reason": {...}, "cli": [...], "cwd": "...",
     "snapshot": null, "result": null}

Every value written passes through :func:`redact`, which masks credential-shaped
triples and IP literals. That is a second line of defence: the fields are a
closed, machine-readable set and no field is free-form prose.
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

#: Max bytes of one appended audit line. Staying under a pipe/page-sized write
#: keeps concurrent appenders from interleaving inside a line.
MAX_LINE_BYTES = 4096

#: The only environment keys this module records. Anything else — notably tokens
#: exported into the shell — stays out of the append-only trail by construction,
#: not merely by redaction.
SESSION_ENV = ("DSH_SESSION_ID", "DSH_PROFILE")

_CREDENTIAL_TRIPLET = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*=(?:gh[pousr]_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9-]{8,}|xox[abprs]-[A-Za-z0-9-]{8,})")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")

# ------------------------------------------------------------------ utilities

def _git(args: list[str], cwd: Path | str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd = str(cwd), capture_output = True, text = True, encoding = "utf-8", errors = "replace", timeout = 120)
    except (OSError, subprocess.SubprocessError) as exc:  # git missing or hung
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))

def redact(value: str) -> str:
    """Mask credential-shaped triples and IP literals in one string.

    MUT:redaction-not-applied — returning the argument unchanged reddens
    ``test_redact_masks_token_and_ip_literals``.
    """
    text = _CREDENTIAL_TRIPLET.sub("<redacted:credential>", value)

    def _mask(match: re.Match[str]) -> str:
        try:
            ipaddress.ip_address(match.group(0))
        except ValueError:
            return match.group(0)

        return "<redacted:ip>"

    return _IPV4.sub(_mask, text)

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

def claim_root() -> Path:
    """The claims root, read per call so a test can point it at a fixture."""
    return Path(os.environ.get("CLAIM_ROOT", "/mnt/codespace/_locks"))

def claim_dirs(repo: str, domain: str) -> Path:
    return claim_root() / f"{_slugify(repo)}__{_slugify(domain)}"

def _slugify(value: str) -> str:
    # claim.py's slugify: every run of non [A-Za-z0-9._-] becomes one '-'.
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9._-]", "-", value)).strip("-")

def _claim_meta(directory: Path) -> dict[str, str]:
    try:
        text = (directory / "meta").read_text(encoding = "utf-8", errors = "replace")
    except OSError:
        return {}

    out: dict[str, str] = {}

    for line in text.splitlines():
        key, sep, value = line.partition("=")

        if sep and key:
            out[key] = value

    return out

def _ttl_seconds(value: str) -> int | None:
    match = re.match(r"^(\d+)([smhd]?)$", (value or "").strip())

    if not match:
        return None

    number = int(match.group(1))
    return number * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]

def claim_state(repo: str, domain: str) -> dict[str, object]:
    """Whether ``(repo, domain)`` is held right now, and by whom.

    ``held`` is true only while the heartbeat is younger than the claim's TTL —
    the lease arithmetic ``claim.py`` itself uses. An expired lock is not a
    holder: it may be taken over, so blocking a recycle on it would be a dead
    end with no way out.
    """
    directory = claim_dirs(repo, domain)
    meta = _claim_meta(directory)

    if not meta and not directory.is_dir():
        return {"repo": repo, "domain": domain, "held": False, "owner": None, "heartbeat_age_s": None, "ttl_s": None}

    ttl = _ttl_seconds(meta.get("ttl_s", ""))

    try:
        age = int(time.time() - (directory / "heartbeat").stat().st_mtime)
    except OSError:
        age = None

    held = (ttl is not None) and (age is not None) and (age <= ttl) and bool(meta.get("owner"))
    return {"repo": repo, "domain": domain, "held": held, "owner": meta.get("owner") or None, "heartbeat_age_s": age, "ttl_s": ttl}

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

        if not pointer:
            continue

        if os.path.dirname(os.path.realpath(pointer)) == real:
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

    claim_block: dict[str, object] = {"repo": None, "domain": None, "detected": False, "source": None}

    if claim is not None:
        repo_name, domain = claim
        state = claim_state(repo_name, domain)
        matched = bool(state.get("held")) and (state.get("owner") == label_text)
        claim_block = {"repo": repo_name, "domain": domain, "detected": matched, "source": "claim-owner-label-match" if matched else "claim-not-matching"}

    stamp = time.time() if now is None else now
    record: dict[str, object] = {"schema": SCHEMA, "tool": "wt_new"}
    record["created_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(stamp))
    record["created_unix"] = int(stamp)
    owner_block = {**identity, "label": redact(label_text), "source": source}
    stats_block = {"st_dev": stats.st_dev if stats else None, "st_ino": stats.st_ino if stats else None}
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
        handle, temporary = tempfile.mkstemp(dir = str(path.parent), prefix = ".wt-owner-", suffix = ".tmp")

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

def write_owner(worktree: Path | str, record: dict[str, object]) -> dict[str, object]:
    """Write the primary record and the surviving copy.

    Returns ``{"primary": path|None, "fallback": path|None, "errors": [...]}``.
    A failure on either copy is reported, never raised: the caller creating the
    worktree treats a marker problem as a warning.
    """
    out: dict[str, object] = {"primary": None, "fallback": None, "errors": []}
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
    """Create the trail directory (0700) and return it. Raises ``OSError``."""
    target = directory or audit_dir()
    target.mkdir(mode = 0o700, parents = True, exist_ok = True)
    os.chmod(target, 0o700)
    return target

def audit_append(payload: dict[str, object], *, directory: Path | None = None, name: str | None = None) -> Path:
    """Append one JSON line durably. Raises ``OSError`` — the caller must refuse.

    One ``os.write`` of one short line under ``O_APPEND`` keeps concurrent
    appenders from interleaving and keeps the write at the end even when another
    session appended in between; ``fsync`` is what makes "written" survive the
    crash the removal itself might cause.
    """
    target = directory or audit_dir()

    if name is None:
        name = f"recycle-{time.strftime('%Y%m%d')}.jsonl"

    path = target / name
    line = json.dumps(_jsonable(payload), sort_keys = True, ensure_ascii = False) + "\n"
    data = line.encode("utf-8")

    if len(data) > MAX_LINE_BYTES:
        shortened = {**payload, "note": "truncated"}
        data = (json.dumps(_jsonable(shortened), sort_keys = True, ensure_ascii = False)[: MAX_LINE_BYTES - 400] + "\n").encode("utf-8")

    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)

    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)

    return path

def audit_snapshot(porcelain: str, *, tool: str, reason: str, directory: Path | None = None) -> Path:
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
    header = {"schema": SCHEMA, "kind": "snapshot", "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": redact(tool), "reason": redact(reason), "session_id": identity["session_id"], "profile": identity["profile"], "ppid": identity["ppid"], "host": redact(socket.gethostname()), "cwd": redact(os.getcwd()), "restorable_by": "git worktree add <path> <sha>"}
    lines = [json.dumps(header, sort_keys = True, ensure_ascii = False)]

    for index, entry in enumerate(porcelain.splitlines()):
        lines.append(json.dumps({"i": index, "line": redact(entry)}, sort_keys = True, ensure_ascii = False))

    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    try:
        os.write(fd, ("\n".join(lines) + "\n").encode("utf-8"))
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

    if isinstance(value, (bool, Path)) or (value is None):
        return redact(str(value)) if isinstance(value, Path) else value

    if isinstance(value, (int, float)):
        return value

    return redact(str(value))

def worktree_facts(worktree: Path | str) -> dict[str, object]:
    """HEAD, branch, dirt and mtime of one worktree, for an audit line."""
    facts: dict[str, object] = {"path": os.path.realpath(str(worktree)), "head": None, "branch": None, "detached": None, "dirty": {"status": "unknown", "count": None}, "mtime": None, "age_days": None, "slug": None}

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
        branch = done.stdout.strip()
        facts["branch"] = branch
        facts["detached"] = branch == "HEAD"

    done = _git(["status", "--porcelain"], worktree)

    if done.returncode != 0:
        facts["dirty"] = {"status": "git-status-failed", "count": None}
    else:
        entries = [line for line in done.stdout.splitlines() if line.strip()]
        facts["dirty"] = {"status": ("clean" if not entries else "dirty"), "count": len(entries)}

    return facts

def audit_record(*, tool: str, tool_path: str, worktree: Path | str, phase: str, reason: dict[str, object], cli: list[str], snapshot: str | None = None, result: str | None = None, extra: dict[str, object] | None = None) -> dict[str, object]:
    """Assemble one audit line from facts read off disk. Pure: it writes nothing."""
    identity = session_identity()
    worktree_path = Path(worktree)
    common = common_git_dir(worktree_path)
    facts = worktree_facts(worktree_path)
    owner = read_owner(worktree_path)
    record = owner.get("record")
    claim_block: dict[str, object] = {"repo": None, "domain": None, "held": None}
    owner_block = {"present": bool(owner.get("present")), "source": owner.get("source"), "notes": owner.get("notes"), "label": None, "session_id": None, "created_at": None}

    if isinstance(record, dict):
        for key in ("label", "session_id", "created_at"):
            owner_block[key] = record.get("owner", {}).get(key) if key != "created_at" else record.get("created_at")

        claim = record.get("claim")

        if isinstance(claim, dict) and claim.get("repo") and claim.get("domain"):
            claim_block = dict(claim_state(str(claim["repo"]), str(claim["domain"])))

    version = _git(["--version"], worktree_path).stdout.strip() or None
    line: dict[str, object] = {"schema": SCHEMA, "phase": phase, "tool": tool, "tool_path": str(tool_path)}
    line["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    line.update(identity)
    line["host"] = socket.gethostname()
    line["git"] = {"version": version, "repo_root": str(common.parent) if common is not None else None, "common_dir": str(common) if common is not None else None}
    line["worktree"] = facts
    line["owner"] = owner_block
    line["claim"] = claim_block
    line["reason"] = reason
    line["cli"] = list(cli)
    line["cwd"] = os.getcwd()
    line["snapshot"] = snapshot
    line["result"] = result
    line.update(extra or {})
    return line

def file_mode(path: Path) -> int:
    """Permission bits of ``path`` (what the audit-mode assertions read)."""
    return stat.S_IMODE(os.stat(str(path)).st_mode)
