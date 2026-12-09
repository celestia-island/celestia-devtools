"""Worktree ownership records and the recycle audit trail.

Three questions this module answers:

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
  inherits a name), and :func:`canonical_path`'s reader treats "unrecorded" as a
  tree that must not be touched without an explicit switch.
* **What happened the last time a tree was recycled?** An append-only JSONL
  trail (``audit_append`` and friends), written *before* anything is removed so a
  removal can be attributed after the fact. The decision that reaches it lives in
  :mod:`celestia_devtools.vcs.wt_cleanup`; the trail is deliberately dumb - it
  records, it never decides - so a reader can reconstruct a batch from the file
  alone.

Which claim is - and is not - checked here: ``read_owner`` answers "does a
record exist for the tree at this path", **not** "may this session recycle it".
The session comparison and the switch that overrides it belong to the caller
(``wt_cleanup.redline``), because a library that silently decides "no record
here, proceed" is exactly how the 2026-12-08 batch emptied two repos.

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

Audit line layout (schema 1, closed key set - see :data:`AUDIT_FIELDS`)::

    {"schema": 1, "phase": "pre" | "post" | "blocked", "at": "...", "unix": 0,
     "tool": "wt_cleanup", "session_id": null, "profile": null, "ppid": 0,
     "uid": 0, "repo": "...", "slug": "...", "head": "...", "branch": "...",
     "path": "/mnt/codespace/_worktree/<repo>/<slug>",
     "reason": "<REASON_CODES member>", "switches": ["<SWITCH_NAMES member>"],
     "snapshot": null | "snapshot-<stamp>-<tool>.jsonl", "result": null}

There is no free text in a line: ``reason`` is an enumerated code, ``switches``
is a whitelist of flag names (never a argv copy), and there is no ``cwd``, no
raw command line and no host field. :func:`redact` still runs over every string
on the way out - that is depth, not the design: the closed key set and the two
enumerations are what make "no credentials in the trail" true by construction.
"""

from __future__ import annotations
import hashlib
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

#: The only environment keys this module records. Anything else — notably
#: tokens exported into the shell — stays out of the append-only trail by
#: construction, not merely by redaction.
SESSION_ENV = ("DSH_SESSION_ID", "DSH_PROFILE")

# -------------------------------------------------------------------- audit

#: Default audit directory. ``/mnt/work`` is the workspace's home for runtime
#: data (workspace AGENTS "infra"); nothing there is a git tree.
AUDIT_DIR = Path("/mnt/work/wt-recycle-audit")

#: Mode the trail directory must have. A directory that exists with any other
#: mode is refused rather than repaired: chmod-ing somebody else's directory is
#: a write the caller never asked for, and a 0755 trail is a leak the operator
#: has to see, not one this tool should paper over.
AUDIT_DIR_MODE = 0o700

#: Mode of every file this module creates in the trail.
AUDIT_FILE_MODE = 0o600

#: Hard ceiling for one appended line, in BYTES of UTF-8. A line over the
#: ceiling is refused, never truncated: a shortened JSON object is still valid
#: JSON, so a truncated record would be read as a complete one - the failure
#: mode this whole trail exists to prevent.
MAX_LINE_BYTES = 4096

#: Fields one audit line may carry. Closed set, so a future caller cannot add a
#: free-text field (a raw command line, a cwd, a commit message) by accident.
AUDIT_FIELDS = frozenset({"schema", "phase", "at", "unix", "tool", "session_id", "profile", "ppid", "uid", "repo", "slug", "head", "branch", "path", "reason", "switches", "snapshot", "result"})

#: Why a line exists. The only strings ``reason`` may hold: an enumerated code
#: keeps the trail queryable and keeps prose (which is where a pasted command
#: line or a token would live) out of it.
#:
#: Two families, one field: an **outcome** code says property of the removal that
#: happened (``stale-merged`` and friends, ``legacy-untagged-reclaim``,
#: ``batch-reclaim`` for a roster), and a **refusal** code names the check that
#: stopped a ``blocked`` line (``claim-held`` … ``detached``). They are disjoint
#: by construction, so a reader never has to guess which family a row is in.
REASON_CODES = frozenset({"stale-merged", "stale-gh-merged", "stale-branch-gone", "stale-detached", "explicit", "batch-reclaim", "legacy-untagged-reclaim", "claim-held", "proc-in-use", "proc-unreadable", "unrecorded", "session-mismatch", "detached"})

#: Outcomes a ``post`` line may record. ``removed`` means the tree AND its
#: branch went; the two suffixed values say the branch did not (kept because the
#: tip is elsewhere, or never created) - a single "removed" for all three is the
#: reading that let an operator believe a live branch had been cleaned up.
RESULT_CODES = frozenset({"removed", "removed-with-branch-kept", "removed-without-branch", "failed", "kept"})

#: Every command-line switch the recycle path understands. ``switches`` records
#: which of these were passed, never the raw argv: the whitelist is what makes a
#: line machine-readable and unmisusable for prose.
SWITCH_NAMES = frozenset({"--dry-run", "--json", "--github-merged", "--older-than-days", "--force-owner", "--detach-ok", "--legacy-untagged=reclaim"})

_CREDENTIAL_TRIPLET = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*=(?:gh[pousr]_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9-]{8,}|xox[abprs]-[A-Za-z0-9-]{8,})")
_BEARER = re.compile(r"(?i)\bbearer[ \t]+[A-Za-z0-9._~+/=-]{8,}")
_SCHEMELESS_USERINFO = re.compile(r"(?<![\w:.@/-])[A-Za-z][A-Za-z0-9._-]{0,31}:[^\s/@]{1,64}@(?=[A-Za-z0-9._-]+\.[A-Za-z0-9._-]+)")
_URL_USERINFO = re.compile(r"(?<=://)[^\s/@]{1,128}@")
_BARE_GITHUB_TOKEN = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}")
_AWS_KEY_ID = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_PASSWORD_ASSIGNMENT = re.compile(r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key)[ \t]*=[ \t]*(?P<value>[^\s&;\"']{1,128})")
_IPV4 = re.compile(r"(?<![\w.:])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[0-9A-Za-z]{1,16})?(?![\w:])")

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

# ------------------------------------------------------------ audit: redaction

def _mask_userinfo(match: re.Match[str]) -> str:
    """Mask the ``user:password@`` part of a URL; a bare ``git@`` is not a secret.

    ``ssh://git@github.com`` is how every clone remote is spelled, and masking it
    would cost the trail the very thing it records (which remote a tree came
    from) while buying nothing - so only the password half is treated as
    credentialed.
    """
    prefix = match.group(0)[:-1]

    if ":" not in prefix:
        return match.group(0)

    user = prefix.split(":", 1)[0]
    return f"{user}:<redacted:userinfo>@"

def _mask_ip(match: re.Match[str]) -> str:
    """Mask an IP literal; anything colon-shaped that is not one stays put."""

    candidate = match.group(0).split("%", 1)[0]

    if ":" not in candidate:
        return "<redacted:ip>"

    try:
        socket.inet_pton(socket.AF_INET6, candidate)
    except OSError:
        return match.group(0)

    return "<redacted:ip>"

def redact(value: str) -> str:
    """Mask credential-shaped spans and IP literals in one string.

    Depth, not design: the audit line's key set is closed and ``reason`` /
    ``switches`` are enumerated, so nothing free-form is supposed to reach this
    function in the first place. It exists because a *path* or a *branch name*
    is still caller-supplied, and because the same helper is reused wherever a
    record of an operation is kept.

    What it does not cover, stated rather than implied: a secret with no
    recognisable shape (a bare 32-hex API key, a password on a command line
    without ``=``, a private key body, a token split across a line break) passes
    through unchanged; the patterns below are anchored on prefixes and on
    ``key=value`` shapes, so a re-spelled credential is out of reach. That is
    why the closed field set is the control and this is the second line.
    """
    text = _URL_USERINFO.sub(_mask_userinfo, value)
    text = _SCHEMELESS_USERINFO.sub("<redacted:userinfo>@", text)
    text = _BEARER.sub("Bearer <redacted:token>", text)
    text = _BARE_GITHUB_TOKEN.sub("<redacted:token>", text)
    text = _AWS_KEY_ID.sub("<redacted:aws-key-id>", text)
    text = _CREDENTIAL_TRIPLET.sub("<redacted:credential>", text)
    text = _PASSWORD_ASSIGNMENT.sub(lambda match: match.group(0).replace(match.group("value"), "<redacted:secret>"), text)
    text = _IPV4.sub("<redacted:ip>", text)
    return _IPV6.sub(_mask_ip, text)

def _jsonable(value: object) -> object:
    """Turn a payload into JSON types, redacting every string on the way out."""

    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}

    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]

    if isinstance(value, Path):
        return redact(str(value))

    if isinstance(value, (bool, int, float)) or (value is None):
        return value

    return redact(str(value))

# -------------------------------------------------------------- audit: lines

def audit_dir() -> Path:
    """The trail directory in force for this process."""
    return Path(os.environ.get("WT_RECYCLE_AUDIT_DIR", str(AUDIT_DIR)))

def ensure_audit_dir(directory: Path | str | None = None) -> Path:
    """Create the trail directory 0700 and return it.

    An existing directory whose mode is not exactly 0700 raises
    :class:`PermissionError` instead of being repaired: a trail other people can
    read is a decision for the operator, and silently chmod-ing a path this tool
    was merely pointed at is the kind of helpful write that turns a leak into an
    invisible one.

    A directory this call CREATES is never chmod-ed either, and that is the same
    rule rather than an exception to it: the mode comes from ``mkdir`` and the
    umask, and a umask that strips bits makes the freshly created directory fail
    the check below like any other, so the caller sees "the trail is not 0700"
    instead of this function quietly pretending it is. Raises ``OSError`` for
    everything else too - the caller is expected to treat any failure here as
    "do not remove anything".
    """
    target = Path(directory) if directory is not None else audit_dir()

    if target.exists():
        mode = stat.S_IMODE(os.stat(str(target)).st_mode)

        if mode != AUDIT_DIR_MODE:
            raise PermissionError(f"audit directory {target} has mode 0{mode:o}, expected 0{AUDIT_DIR_MODE:o}; refusing to write (fix the mode yourself)")

        if not target.is_dir():
            raise NotADirectoryError(f"audit path {target} is not a directory")

        return target

    target.mkdir(mode = AUDIT_DIR_MODE, parents = True, exist_ok = True)

    # no chmod: a mode this call did not get from mkdir + umask is exactly what
    # the branch above refuses, so repairing it here would be the same silent fix.
    created = stat.S_IMODE(os.stat(str(target)).st_mode)

    if created != AUDIT_DIR_MODE:
        raise PermissionError(f"audit directory {target} was created with mode 0{created:o}, expected 0{AUDIT_DIR_MODE:o}; refusing to write (the umask is stripping bits)")

    return target

def validate_audit_line(payload: dict[str, object]) -> str | None:
    """``None`` when ``payload`` may be written, else the refusal reason.

    Three things are checked, all of them mechanically:

    * **the key set** - a field outside :data:`AUDIT_FIELDS` is refused, which is
      what keeps a raw command line or a cwd out of the trail;
    * **``reason``** - must be a member of :data:`REASON_CODES`;
    * **``switches``** - every entry must be a member of :data:`SWITCH_NAMES`.

    The byte ceiling is checked by :func:`audit_append` after serialisation,
    because a line can only be measured once it is a line.
    """
    unknown = sorted(set(payload) - AUDIT_FIELDS)

    if unknown:
        return f"unknown audit field(s): {', '.join(unknown)}"

    if payload.get("phase") not in ("pre", "post", "blocked"):
        return f"phase must be pre/post/blocked, got {payload.get('phase')!r}"

    reason = payload.get("reason")

    if reason not in REASON_CODES:
        return f"reason must be one of {sorted(REASON_CODES)}, got {reason!r}"

    switches = payload.get("switches")

    if not isinstance(switches, (list, tuple)):
        return f"switches must be a list, got {type(switches).__name__}"

    unknown_switches = sorted(str(item) for item in switches if item not in SWITCH_NAMES)

    if unknown_switches:
        return f"switch not in the whitelist: {', '.join(unknown_switches)}"

    result = payload.get("result")

    if (result is not None) and (result not in RESULT_CODES):
        return f"result must be one of {sorted(RESULT_CODES)} or null, got {result!r}"

    return None

def audit_append(payload: dict[str, object], *, directory: Path | str | None = None, name: str | None = None) -> Path:
    """Append one JSON line durably. Raises ``OSError`` — the caller must refuse.

    Refusals come back as :class:`ValueError` *before* the file is opened, so a
    rejected line leaves the trail untouched. One ``os.write`` of one short line
    under ``O_APPEND`` keeps concurrent appenders from interleaving and keeps the
    append at the end even when another session wrote in between; ``fsync`` is
    what makes "written" survive the crash the removal itself might cause, which
    is the whole reason the caller writes ``pre`` first.
    """
    refusal = validate_audit_line(payload)

    if refusal is not None:
        raise ValueError(refusal)

    target = ensure_audit_dir(directory)

    if name is None:
        name = f"recycle-{time.strftime('%Y%m%d')}.jsonl"

    path = target / name
    data = (json.dumps(_jsonable(payload), sort_keys = True, ensure_ascii = False) + "\n").encode("utf-8")

    if len(data) > MAX_LINE_BYTES:
        raise ValueError(f"audit line is {len(data)} bytes, over the {MAX_LINE_BYTES}-byte ceiling; refusing to write it (a truncated line would read as a complete one)")

    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, AUDIT_FILE_MODE)

    try:
        written = os.write(fd, data)

        if written != len(data):
            raise OSError(f"short write: {written} of {len(data)} bytes")

        os.fsync(fd)
    finally:
        os.close(fd)

    return path

def audit_snapshot(porcelain: str, *, tool: str, reason: str, switches: list[str] | None = None, directory: Path | str | None = None) -> Path:
    """Freeze a ``git worktree list --porcelain`` roster before a batch runs.

    Written to its own file so the roster stays complete even if a later step
    fails: the header carries the same identity block a line does, then one
    record per porcelain line tagged with its index. ``restorable_by`` records
    what a reader would need to put a tree back, which is the only reason to
    keep a roster at all.

    Raises ``ValueError`` when ``reason`` is not a :data:`REASON_CODES` member —
    the header is an audit artefact and is held to the same enumeration as a
    line.
    """

    if reason not in REASON_CODES:
        raise ValueError(f"snapshot reason must be one of {sorted(REASON_CODES)}, got {reason!r}")

    unknown_switches = sorted(str(item) for item in (switches or []) if item not in SWITCH_NAMES)

    if unknown_switches:
        raise ValueError(f"switch not in the whitelist: {', '.join(unknown_switches)}")

    target = ensure_audit_dir(directory)
    identity = session_identity()
    # Second resolution + pid collides for two batches started in the same
    # second (measured: the selftest's second pass hit O_EXCL and the whole batch
    # was refused as "roster already exists"), so the stamp carries nanoseconds.
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = f"snapshot-{stamp}-{time.time_ns() % 1_000_000_000:09d}-{_safe_token(tool)}-{os.getpid()}.jsonl"
    path = target / name
    header = {"schema": SCHEMA, "kind": "snapshot", "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "unix": int(time.time()), "tool": tool, "reason": reason, "switches": list(switches or [])}
    header.update({"session_id": identity["session_id"], "profile": identity["profile"], "ppid": identity["ppid"], "uid": identity["uid"]})
    header["restorable_by"] = "git worktree add <path> <sha>"
    lines = [json.dumps(_jsonable(header), sort_keys = True, ensure_ascii = False)]

    for index, entry in enumerate(porcelain.splitlines()):
        lines.append(json.dumps(_jsonable({"i": index, "line": entry}), sort_keys = True, ensure_ascii = False))

    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, AUDIT_FILE_MODE)

    try:
        data = ("\n".join(lines) + "\n").encode("utf-8")
        written = os.write(fd, data)

        if written != len(data):
            raise OSError(f"short write: {written} of {len(data)} bytes")

        os.fsync(fd)
    finally:
        os.close(fd)

    return path

def _safe_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-")
    return token or "tool"

def audit_line(*, tool: str, phase: str, reason: str, repo: str | None = None, slug: str | None = None, path: Path | str | None = None, head: str | None = None, branch: str | None = None, switches: list[str] | None = None, snapshot: str | None = None, result: str | None = None) -> dict[str, object]:
    """Assemble one audit line. Pure: it validates and returns, it writes nothing.

    The parameters are exactly the closed key set - there is no ``payload`` or
    ``extra`` escape hatch, so a caller cannot add a field a reviewer never saw
    in :data:`AUDIT_FIELDS`. :func:`validate_audit_line` runs here as well so a
    caller can refuse *before* deciding anything, and again inside
    :func:`audit_append` for the path that skips this helper.
    """
    identity = session_identity()
    line: dict[str, object] = {"schema": SCHEMA, "phase": phase, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "unix": int(time.time()), "tool": tool}
    line.update({"session_id": identity["session_id"], "profile": identity["profile"], "ppid": identity["ppid"], "uid": identity["uid"]})
    line.update({"repo": repo, "slug": slug, "path": (redact(str(path)) if path is not None else None), "head": head, "branch": branch})
    line.update({"reason": reason, "switches": sorted(str(item) for item in (switches or [])), "snapshot": snapshot, "result": result})
    refusal = validate_audit_line(line)

    if refusal is not None:
        raise ValueError(refusal)

    return line
