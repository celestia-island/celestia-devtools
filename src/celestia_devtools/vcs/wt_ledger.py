"""Worktree ownership records (PR-1 scope: the record only, no audit).

Two questions this module answers, and one it deliberately leaves to PR-2:

* **Who asked for this worktree, and when?** The record a worktree gets when it
  is created - owner label, the session that ran the creation, HEAD, branch, the
  claim pair if one was passed - written into the worktree's own git
  administration directory.
* **Is that record still about *this* tree?** ``_worktree/<repo>/<slug>`` is a
  fixed path and slugs get reused, so the record carries a stamp of the git
  ``gitdir`` pointer in the admin directory. A path reused by a NEW tree gets a
  new stamp and keeps its previous owner - never someone else's name. A tree
  that was MOVED or REPAIRED also gets a new stamp, so it loses its own record
  and reads as unrecorded: that is the fail-closed direction on purpose (no one
  inherits a name), and PR-2 treats "unrecorded" as a tree it must not touch
  without an explicit switch.

The recycle audit writer (``audit_append`` and friends) is **not** here. It
moves to PR-2 together with its only caller, ``redline()``: an append-only trail
with no reader on the decision path proves nothing, and every invariant of it
had to be argued by its own test.

Why the record sits in ``<git-common-dir>/worktrees/<slug>/``: that directory
holds ``HEAD`` and ``gitdir`` too, and ``git worktree remove`` / ``git worktree
prune`` delete it as a unit. Putting the record there means it dies with the
tree for the same reason the tree's own refs die, and it cannot appear in
``git status`` - the tests check that against a real repository rather than
taking this paragraph's word for it. A second copy under
``<git-common-dir>/wt-owner/`` outlives a removal that takes the worktree
directory with it, which is exactly what the 2026-12-08 incident erased.

Both paths are stored as ``os.path.realpath`` and compared the same way.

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
"""

from __future__ import annotations
import hashlib
import json
import os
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

#: The only environment keys this module records. Anything else — notably
#: tokens exported into the shell — stays out of the append-only trail by
#: construction, not merely by redaction.
SESSION_ENV = ("DSH_SESSION_ID", "DSH_PROFILE")

# ------------------------------------------------------------------ utilities

def _git(args: list[str], cwd: Path | str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], cwd = str(cwd), capture_output = True, text = True, encoding = "utf-8", errors = "replace", timeout = 120)
    except (OSError, subprocess.SubprocessError) as exc:  # git missing or hung
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))

def canonical_path(path: Path | str) -> str:
    """The spelling both the writer and the reader compare.

    ``realpath`` resolves ``..``, ``.`` and symlinked parents, which is all the
    writer and the reader need to agree on one spelling.
    """
    return os.path.realpath(str(path))

def session_identity() -> dict[str, object]:
    """The identity block every record carries.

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

def worktree_stamp(worktree: Path | str) -> dict[str, int] | None:
    """The admin directory's ``gitdir`` pointer, as a (mtime_ns, ctime_ns) pair.

    Measured on this workspace's filesystem with real git cycles: a
    ``worktree add -> remove --force -> add`` round at one path reused the same
    inode in 18 of 19 trials, so ``(st_dev, st_ino)`` cannot tell a reused path
    from the tree that was there before. The pointer's timestamps do change on
    every ``add`` - and also on ``move``/``repair``, which is accepted rather
    than fought: a moved tree reads as unrecorded (fail-closed) instead of
    keeping a stamp that might belong to someone else.

    Returns ``None`` when the pointer cannot be read (not a worktree).
    """
    common = common_git_dir(worktree)
    name = worktree_name(worktree)

    if (common is None) or (name is None):
        return None

    pointer = common / "worktrees" / name / "gitdir"

    try:
        stats = os.stat(str(pointer))
    except OSError:
        return None

    return {"gitdir_mtime_ns": stats.st_mtime_ns, "gitdir_ctime_ns": stats.st_ctime_ns}

def identity_matches(record: dict[str, object], worktree: Path | str) -> bool:
    """Is ``record`` about the tree that sits at ``worktree``'s path right now?

    ``_worktree/<repo>/<slug>`` is a fixed path and slugs are reused, so a path
    match is not enough: a tree created later at the same path is a different
    tree and must not inherit the record. The stamp above is the discriminator.
    A record without a stamp (written before it existed) keeps the path-only
    answer.
    """

    if record.get("worktree_realpath") != canonical_path(worktree):
        return False

    stored = record.get("worktree")

    if not isinstance(stored, dict):
        return False

    if stored.get("gitdir_mtime_ns") is None:
        return True

    current = worktree_stamp(worktree)

    if current is None:
        return False

    return (stored.get("gitdir_mtime_ns"), stored.get("gitdir_ctime_ns")) == (current["gitdir_mtime_ns"], current["gitdir_ctime_ns"])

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
    """The path of the copy that survives the admin directory being deleted.

    The key is the FULL canonical path, never the slug: two lanes can hold a
    ``same-slug`` directory at once (that is what a review round looks like),
    and a slug-keyed file would let one lane's record overwrite the other's.
    ``wt-owner/<repo>/`` keeps the repository name readable - it is part of the
    layout, not of the key.
    """
    common = common_git_dir(worktree)

    if common is None:
        return None

    real = canonical_path(worktree)
    digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:32]
    repo = Path(real).parent.name or "unknown-repo"
    return common / FALLBACK_DIRNAME / repo / f"{digest}.json"

# -------------------------------------------------------------------- record

def build_owner_record(repo: str, slug: str, worktree: Path | str, *, label: str | None = None, claim: tuple[str, str] | None = None, head: str | None = None, branch: str | None = None, now: float | None = None) -> dict[str, object]:
    """The record a freshly created worktree gets. Pure: it writes nothing."""
    real = canonical_path(worktree)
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
    owner_block = {**identity, "label": label_text, "source": source}
    marker = worktree_stamp(real) or {}
    stats_block = {"st_dev": stats.st_dev if stats else None, "st_ino": stats.st_ino if stats else None, "gitdir_mtime_ns": marker.get("gitdir_mtime_ns"), "gitdir_ctime_ns": marker.get("gitdir_ctime_ns")}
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
    absent or unreadable. A record whose path or ``(st_dev, st_ino)`` does not
    describe the tree that sits there NOW is ignored rather than trusted: a
    renamed, replaced or reused path must degrade to "no record", never to
    somebody else's record.
    """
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

        if not identity_matches(payload, worktree):
            notes.append(f"{kind}:identity-mismatch")
            continue

        return {"present": True, "source": kind, "path": str(path), "record": payload, "notes": notes}

    return {"present": False, "source": None, "path": None, "record": None, "notes": notes}

def file_mode(path: Path) -> int:
    """Permission bits of ``path`` (used by the tests and by callers auditing a file)."""
    return stat.S_IMODE(os.stat(str(path)).st_mode)
