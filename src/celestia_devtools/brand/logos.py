#!/usr/bin/env python3
"""Resolve the family's project logos at BUILD time and lock what was embedded.

*Why this exists:* a project logo has exactly one home — ``res/logos/<slug>.webp``
in the ``celestia-island.github.io`` repository (``AGENTS.md`` [[layers]]: "各仓不持副本").
Nothing executed that rule: one member kept a copy, another inlined an SVG, a
third drew its own geometry. This command is the rule as a tool. It runs during
a build, finds the logo **near the build before it goes to the network**, and
fails closed when the bytes it got are not a logo. The build then embeds those
bytes, so the shipped artifact never asks the question again: only the build
machine is aware of the hunt.

Source resolution per slug (cheap first, mirroring ``protocol-bundle``):

1. ``$CELESTIA_LOGOS_ROOT`` — an explicit ``celestia-island.github.io`` checkout;
2. a **sibling** checkout, via :func:`celestia_devtools.repo.locate.sibling_candidates`
   (a worktree's siblings live under the workspace root, not beside the worktree);
   a candidate counts only when it carries ``res/logos/``;
3. the network — the **``main`` raw URL** the workspace ledger names for the
   family's logos (``_ledger/repos-and-versions.md``: 「项目徽标唯一家 =
   ``res/logos/<slug>.webp``（``main`` raw URL）」),
   ``https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/<slug>.webp``,
   through the :mod:`celestia_devtools.core.netproxy` cascade, exactly like
   ``release-audit``'s registry reads (no second HTTP path in this package).

   Not the Pages host: ``https://celestia-island.github.io/`` answers ``301``
   away from the site and ``404`` for every ``/res/logos/*.webp`` (measured
   2026-12-03 against 33 files that ``main`` does carry), so the site is not
   the family's asset host — the raw branch URL is.

A sibling that is present but lacks *this* slug does not stop the hunt: that is
"没有对应资源", and the network backfills it. Each slug's actual source
(``sibling`` / ``network``) is reported and recorded in the lock; a sibling also
records which **branch and head** it served from, and warns when that branch is
not ``main`` or when ``res/logos/`` carries uncommitted changes — a logo read
from a half-finished branch is not the family's logo, but it is still the
nearer one.

*Fail-closed content check.* A logo is a WebP file and nothing else: the bytes
must start with ``RIFF`` with ``WEBP`` at offset 8, and be
``0 < size <= --max-bytes`` (4 MiB by default; the family's largest logo is
under 0.9 MiB, so the default is headroom, not a suggestion). An HTML error
page, an empty body, an oversized file or a transport error is a hard failure
that names the slug and the source it came from — a build that embeds a 404 page
must not turn green. A ``3xx`` from the Pages host is followed (urllib's
redirect handler is on by default) and ends as an ``HTTPError`` named per
slug, so it never reaches the byte check; an HTML body that does reach the
check is refused as ``not a RIFF container``.

*The lock* (``<out>/logos.lock.json``) records ``{file, sha256, bytes, source,
fetched_at}`` per slug. A second ``fetch`` is idempotent while the file matches
its lock entry; a file that disagrees with the lock is **drift** and fails,
because "the asset changed under an unchanged pin" is exactly the silent
divergence a lock exists to catch. ``--refresh`` is the deliberate re-fetch: it
picks the new bytes up and rewrites the entry. A lock that cannot be read, or
that carries a schema this command does not know, is a hard failure — never a
quiet reset, because "the lock was unreadable so I forgot it" is how a drift
gate stops existing.

*各仓不持副本, mechanically.* Both subcommands apply the same admission rule to
``--out``, as **two questions in this order**: (1) does the index already carry
anything under ``--out``? (2) does git ignore it (or the file that would land
inside it)? The first answer wins, because a copy committed before
``.gitignore`` learned the rule is tracked *and* matched — the one state bare
``git check-ignore`` reports as **not** ignored (``rc=1``; even ``-v`` prints
nothing for a tracked path), although the path *is* matched by an ignore rule —
``--no-index`` is what reveals the match — which is why the index question
(``git ls-files``) is asked first and why that state must be refused. Outside
every repository there is nothing to hold in an index. The probe is anchored on
the **resolved ``--out``** only — never on the caller's cwd or ``--repo-root`` —
by walking up from its nearest existing ancestor to the repository that would
receive the files. A logo written into tracked space is the copy this rule
forbids and it would land in
the next commit. **Without ``--allow-tracked``** a
tracked ``--out`` is refused (``already tracked``) and an unignored one is
refused (``not ignored``); **with it both questions pass**, so the write lands
in tracked space — that is the explicit, review-visible exception to
"各仓不持副本" (a migration build over a repository that still carries an old
copy),
visible in the recipe or command line that ran it. Outside any repository there
is nothing to commit, so the command says so once and continues. Nothing is
created before the decision is made.

*One writer at a time.* ``fetch`` holds an exclusive ``flock`` on
``<out>/.brand-logos.lock`` across its write phase and ``verify`` holds a
shared one, so two builds writing the same ``--out`` cannot interleave a logo
and a lock into permanent disagreement. The lock file is the command's own and
is never part of the logo lock's contents. A platform without ``fcntl`` runs
unlocked and says so on stderr; it never degrades silently.

*Atomic writes.* Every file is written to a temporary sibling and moved into
place with :func:`os.replace`, so a failure never leaves a half-written logo or
a truncated lock behind. The temporary is ``0600``; the finished file gets its
ordinary mode (``0644`` minus the caller's umask), so a build step running as
another uid can still read the logo.

Usage::

    celestia-devtools brand-logos fetch [--out DIR] [--repo-root PATH]
                                        [--allow-tracked] [--refresh]
                                        [--max-bytes N] SLUG [SLUG...]
    celestia-devtools brand-logos verify [--out DIR] [--repo-root PATH]
                                         [--allow-tracked] [--allow-unlocked]
                                         [--max-bytes N] SLUG [SLUG...]

``--out`` defaults to ``<repo_root>/brand/logos`` in **both** subcommands, and
``repo_root`` resolves identically in both (``--repo-root`` → the cwd's git
toplevel → the cwd), so ``fetch`` from a subdirectory and ``verify`` from
another one address the same directory.

``verify`` checks already-materialized files against the lock and never touches
the network or the source checkouts — that is the build-time gate and the test
surface.

Exit codes: ``0`` every slug resolved, ``1`` any slug failed (each named
on stderr), ``2`` usage error, ``3`` internal error. Every line that reaches
stderr — including a traceback — goes through :func:`scrub`, the single
redaction surface of this command: it masks the credentials of any
``scheme://user:pass@host`` (or ``scheme:/user:pass@host``) it finds, in
place, so the sentence around them survives. This module does **not** call
:func:`celestia_devtools.core.netproxy.redact`: that helper answers "what is
this URL's host" and truncates anything that is not exactly one URL, which is
the wrong shape here. Proxy *detection* still comes from
:mod:`celestia_devtools.core.netproxy`. A traceback is printed only under
``--verbose`` or ``CELESTIA_BRAND_LOGOS_DEBUG=1``.
"""

from __future__ import annotations
import argparse
import contextlib
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Sequence, Tuple
from celestia_devtools.core import netproxy
from celestia_devtools.repo.locate import sibling_candidates

try:  # POSIX only; the shared-lock contract degrades to a plain run on Windows.
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

LOGOS_REPO = "celestia-island.github.io"
LOGOS_ENV_VAR = "CELESTIA_LOGOS_ROOT"
LOGOS_RELDIR = Path("res") / "logos"

#: The ``main`` raw URL (the ledger's wording), not the Pages host: the Pages
#: site 404s every ``/res/logos/*.webp`` while ``main`` carries the files.
LOGOS_URL = f"https://raw.githubusercontent.com/celestia-island/{LOGOS_REPO}/main"
LOCK_NAME = "logos.lock.json"
LOCK_SCHEMA = 1
#: The concurrency guard's own file; never listed inside ``logos.lock.json``.
GUARD_NAME = ".brand-logos.lock"

#: One logo is one image; anything past this is not a logo and is refused
#: instead of being copied into a build tree. The family's largest logo is
#: 892,162 bytes, so 4 MiB is headroom rather than a guess; ``--max-bytes``
#: overrides it for a caller with its own budget.
MAX_BYTES = 4 * 1024 * 1024
HTTP_TIMEOUT = 30.0

#: A slug is a file name, never a path: no separators, no leading dot, no
#: traversal. It must also be able to name a real ``<slug>.webp``. Matched with
#: ``fullmatch`` — ``re.match`` plus ``$`` still accepts a trailing newline.
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")

USER_AGENT = "celestia-devtools-brand-logos (+https://github.com/celestia-island/celestia-devtools)"

#: ``scheme://user:password@host`` inside a sentence: mask the credentials and
#: keep the surrounding words (``netproxy.redact()`` answers "what is this
#: URL's host" instead, which truncates prose and passes non-URL text through).
#: The ``//`` is optional on purpose: a value that passed through `Path` (an
#: env var holding a URL) arrives as ``https:/user:pass@host`` and would
#: otherwise slip by with the password intact.
_USERINFO_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*:/{0,2})[^\s/@:]+:[^\s/@]*@")
DEBUG_ENV = "CELESTIA_BRAND_LOGOS_DEBUG"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3

logo_fetch = Callable[[str], bytes]

# The proxy-aware opener is built on first use and then cached for the life of
# the module: netproxy.detect() probes the host (env vars, loopback listeners,
# gateway, DNS guesses, WPAD), which is the right cost once and the wrong cost
# per slug — but it also means the proxy configuration is read exactly once, and
# a proxy env var changed later in the same process is NOT picked up (a test that
# changes one must reset this cache too).
_OPENER: urllib.request.OpenerDirector | None = None

class logo_error(Exception):
    """One slug could not be resolved; the message names slug and source."""

def scrub(text: str) -> str:
    """Mask credentials in any URL embedded in `text`, keeping the rest.

    This is the command's only redaction step, applied to everything bound for
    stderr (messages and tracebacks alike). ``scheme://user:pass@host``
    sequences are masked in place, so the sentence around them survives —
    including the ``scheme:/user:pass@host`` shape a value takes after
    `pathlib.Path` collapses the double slash. ``netproxy.redact()`` is
    deliberately not used: it reduces a whole value to ``host:port``, which
    would truncate a sentence.
    """

    return _USERINFO_RE.sub(lambda m: f"{m.group(1)}***:***@", text)

def _stderr(level: str, msg: str) -> None:
    print(f"[brand-logos] {level}: {scrub(msg)}", file = sys.stderr)

def proxy_opener() -> urllib.request.OpenerDirector:
    """The process-wide opener: netproxy's cascade, then plain urllib.

    A direct result installs no handler beyond urllib's default, so a host with
    no proxy cannot route logo traffic through a phantom one.
    """

    global _OPENER

    if _OPENER is None:
        handlers: List[urllib.request.BaseHandler] = []
        config = netproxy.detect()

        if not config.direct:
            handlers.append(urllib.request.ProxyHandler({"http": config.proxy_url, "https": config.proxy_url}))

        _OPENER = urllib.request.build_opener(*handlers)

    return _OPENER

# ── Content check ────────────────────────────────────────────────────────────

def webp_problem(data: bytes, what: str, limit: int = MAX_BYTES) -> str | None:
    """Why `data` is not a logo, or ``None`` when it is one."""

    if not data:
        return f"{what}: empty body"

    if len(data) > limit:
        return f"{what}: {len(data)} bytes exceeds the {limit}-byte limit"

    if data[:4] != b"RIFF":
        return f"{what}: not a RIFF container (starts with {data[:4]!r}, likely an HTML body)"

    if data[8:12] != b"WEBP":
        return f"{what}: RIFF container is not WebP (form type {data[8:12]!r})"

    return None

# ── Source resolution ────────────────────────────────────────────────────────

def _logos_ok(cand: Path | None) -> bool:
    """A candidate is a logos checkout when it carries ``res/logos/``."""

    try:
        return bool(cand) and (Path(cand) / LOGOS_RELDIR).is_dir()
    except OSError:
        return False

def resolve_logos_root(repo_root: Path, env: Dict[str, str] | None = None) -> Tuple[Path | None, str]:
    """Resolve the local ``celestia-island.github.io`` checkout (env → sibling).

    Returns ``(root, origin)`` where ``origin`` is ``env``, ``sibling`` or
    ``none``. A directory that does not look like the logos checkout is a
    warning and the hunt continues — an explicit variable pointing at the wrong
    tree must not silently disable the sibling probe.
    """

    env = dict(os.environ) if env is None else env
    declared = env.get(LOGOS_ENV_VAR)

    if declared:
        cand = Path(declared).expanduser()

        if _logos_ok(cand):
            return cand.resolve(), "env"

        _stderr("warn", f"{LOGOS_ENV_VAR}={cand} has no {LOGOS_RELDIR.as_posix()}/ — ignoring it")

    for sib in sibling_candidates(repo_root, LOGOS_REPO):
        if _logos_ok(sib):
            return sib.resolve(), "sibling"

    return None, "none"

def _validate_slugs(slugs: Sequence[str]) -> List[str]:
    """Keep the distinct, well-formed slugs; report and drop the rest."""

    seen: List[str] = []
    bad: List[str] = []

    for slug in slugs:
        # A slug names `<slug>.webp`: one that already ends in the extension
        # would be fetched as `celestia.webp.webp` and 404 as a mystery.
        if slug.lower().endswith(".webp"):
            bad.append(slug)
            continue

        if (not SLUG_RE.fullmatch(slug)) or (slug in (".", "..")):
            bad.append(slug)
            continue

        if slug not in seen:
            seen.append(slug)

    for slug in bad:
        hint = " (pass the slug without the .webp extension)" if slug.lower().endswith(".webp") else ""
        _stderr("error", f"{slug!r}: not a valid slug (expected ^[a-z0-9][a-z0-9._-]*$){hint}")

    return seen

# ── Network path ─────────────────────────────────────────────────────────────

def fetch_logo(slug: str, timeout: float = HTTP_TIMEOUT, limit: int = MAX_BYTES) -> Tuple[bytes, str]:
    """GET one logo over the network; the bytes are NOT trusted here.

    Returns ``(bytes, source)``. Content validity is decided by the caller with
    :func:`webp_problem`, so the same check applies to every source. The read is
    capped at one byte past `limit`; an oversized answer reports its real
    ``Content-Length`` when the server sent one, so the operator sees "it is 9
    MiB", not the cap.
    """

    url = f"{LOGOS_URL}/{LOGOS_RELDIR.as_posix()}/{urllib.parse.quote(slug)}.webp"
    request = urllib.request.Request(url, headers = {"User-Agent": USER_AGENT, "Accept": "image/webp,image/*"})

    try:
        with proxy_opener().open(request, timeout = timeout) as response:
            # One byte past the limit is enough to refuse: never buffer a body
            # that already proves itself oversized.
            data = response.read(limit + 1)
            declared = response.headers.get("Content-Length") if getattr(response, "headers", None) is not None else None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise logo_error(f"{slug} (network {url}): {type(exc).__name__}: {exc}") from exc

    if len(data) > limit:
        text = declared.strip() if isinstance(declared, str) else ""
        size = text if text.isdigit() and (int(text) > limit) else None
        raise logo_error(f"{slug} (network {url}): " + (f"{size} bytes exceeds the {limit}-byte limit" if size else f"> {limit} bytes"))

    return data, "network"

# ── Git helpers ──────────────────────────────────────────────────────────────

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output = True, text = True, errors = "replace", timeout = 60)

def file_ancestor(path: Path) -> Path:
    """The nearest ancestor of `path` (or `path` itself) that a git call can run in.

    Used when the ``--out`` (or ``--repo-root``) path has no directory yet: a
    git probe has to start somewhere real.
    """

    for cand in [path, *path.parents]:
        if cand.is_dir():
            return cand

    return path.parent

def enclosing_repo(path: Path) -> str | None:
    """The toplevel of the work tree `path` resolves into, or ``None``.

    The walk is done here rather than by ``git rev-parse`` on a path that may
    not exist: git falls back to ``/tmp`` when its starting directory is missing
    (measured 2026-12-03, see :func:`refuse_tracked_out`), so the start is always
    an existing ancestor and the walk looks for ``.git`` explicitly.
    """

    for cand in [path, *path.parents]:
        if (cand / ".git").exists():
            return str(cand)

    return None

def repo_layout(top: Path) -> Tuple[str, str, bool]:
    """``(branch, head, dirty)`` of the logos checkout at `top` (best effort)."""

    try:
        branch = _git(top, "rev-parse", "--abbrev-ref", "HEAD")
        head = _git(top, "rev-parse", "HEAD")
        dirty = _git(top, "status", "--porcelain", "--", LOGOS_RELDIR.as_posix())
    except (OSError, subprocess.TimeoutExpired):
        return "", "", False

    def _out(r: subprocess.CompletedProcess) -> str:
        return r.stdout.strip() if r.returncode == 0 else ""

    return _out(branch), _out(head), bool(_out(dirty))

# ── Out-directory guard ──────────────────────────────────────────────────────

def locate_out_repo(out_dir: Path) -> Tuple[Path | None, Path]:
    """The repository `out_dir` would land in, and the start of the walk.

    The walk starts at the nearest existing ancestor of ``out_dir`` and goes
    up; ``--repo-root`` and the cwd are deliberately not consulted, because the
    files belong to ``out_dir`` and to nothing else. Nothing is created.

    ``out_dir`` is resolved **here**, not by the caller: a relative path's
    parent chain (``brand/logos`` → ``brand`` → ``.``) never reaches a real
    ``.git``, so an unresolved argument would find no repository, take the
    "outside every repository" exit, and let a path inside one through. This
    function is part of the module's surface, so it owes the guarantee itself
    rather than trusting ``main()`` to have run ``Path.resolve()`` first.

    *Why the walk may not start at a path that does not exist.* Git decides a
    directory is "inside" a repository by walking **up** from the given path;
    when that path does not exist it falls back to ``/tmp``. Measured
    2026-12-03: ``git -C /tmp/<fresh> rev-parse --show-toplevel`` returned an
    unrelated repository once and ``rc=128`` on every later probe of the same
    path, so the transient is not pinned down. Starting the walk at an existing
    ancestor and looking for ``.git`` removes the guess.
    """

    resolved = Path(out_dir).expanduser().resolve()
    start = file_ancestor(resolved)
    found = enclosing_repo(start)
    return (Path(found) if found else None, start)

def refuse_tracked_out(out_dir: Path, allow_tracked: bool) -> str | None:
    """The reason to refuse writing into (or reading from) `out_dir`, or ``None``.

    Both subcommands run this: ``fetch`` must not create the copy this rule
    forbids, and ``verify`` must not certify one. Two questions, in this order:

    1. does the index already carry anything under ``--out``? That is a copy in
       the tree whatever the ignore rules say — the state a repo reaches when a
       logo was committed before ``.gitignore`` learned about ``brand/logos/``.
    2. does git ignore ``--out`` (or the file that would land inside it)? Only
       then can new bytes arrive without becoming a tracked copy.

    No enclosing repository means the write is uncommittable; that is reported
    once and allowed. Nothing is created before the decision.
    """

    out_dir = Path(out_dir).expanduser().resolve()
    top, start = locate_out_repo(out_dir)

    if top is None:
        suffix = f" (nearest existing ancestor {start})" if start != out_dir else ""
        _stderr("info", f"{out_dir} is outside every git repository{suffix} — nothing could commit it")
        return None

    if allow_tracked:
        return None

    if tracked_under(top, out_dir):
        return f"{out_dir} is inside the git repository {top} and is already tracked — " f"the family keeps no logo copies in its trees; remove it from the index, or pass --allow-tracked (allowed only while a migration is deliberate)"

    if is_ignored(top, out_dir) is False:
        return f"{out_dir} is inside the git repository {top} and is not ignored — " f"the family keeps no logo copies in its trees; write under an ignored path or pass --allow-tracked"

    return None

def tracked_under(top: Path, target: Path) -> bool | None:
    """Does the index already carry any file under `target`? ``None`` = unknown.

    This is the authoritative half of the admission rule, and it is checked
    **before** the ignore question: a path can be both tracked and matched by
    an ignore rule (a copy committed before the rule existed, which is exactly
    how the family's older copies look), and in that state the correct verdict
    is "refused", not "ignored". ``--out`` itself or anything below it counts.
    """

    try:
        r = _git(top, "ls-files", "--", str(target))
    except (OSError, subprocess.TimeoutExpired) as exc:
        _stderr("info", f"git ls-files unusable ({exc}) on {target}")
        return None

    if r.returncode != 0:
        _stderr("info", f"git ls-files rc={r.returncode} on {target}")
        return None

    return bool(r.stdout.strip())

def is_ignored(top: Path, target: Path, exists: bool | None = None) -> bool | None:
    """Does git ignore `target` (or what would be written into it)? ``None`` = unknown.

    No ``--no-index``: the flag was the wrong fix for "a tracked path is not
    reported". It changes the answer in exactly one state — tracked **and**
    matched by an ignore rule — and reports that state as "ignored", which is
    the one state that must be refused. :func:`tracked_under` answers it
    separately; here git's own semantics stay intact.

    What the probe names depends on whether the directory exists. Git reports
    a directory pattern (``brand/logos/``) for an **existing** directory only,
    so a not-yet-created ``--out`` is asked about the file that would land
    *inside* it (``exists=False``) and an existing one about itself.
    ``exists=None`` decides from the filesystem.
    # MUT:s2-fresh-dir - ``exists = target.is_dir()`` becomes ``exists = True``,
    # so a not-yet-created ``--out`` is probed AS ITSELF instead of as the file
    # that would land inside it. git reports a directory pattern only for a
    # directory that EXISTS, so the bare probe answers rc=1 and a gitignored
    # first run is refused ("...and is not ignored") ->
    # test_ignored_out_inside_a_repo_is_allowed red (assert 1 == 0, where 0 =
    # logos.EXIT_OK).

    A bare ``rc=128`` (git could not see the path) reads as "not ignored" — the
    safe side, and it cannot swallow a real "inside a repository" answer.
    """

    if exists is None:
        exists = target.is_dir()

    probe = target if exists else (target / ".ignore-probe")

    try:
        r = _git(top, "check-ignore", "-q", "--", str(probe))
    except (OSError, subprocess.TimeoutExpired) as exc:
        _stderr("info", f"git check-ignore unusable ({exc}) on {probe}")
        return None

    if r.returncode == 0:
        return True

    if r.returncode in (1, 128):
        return False

    _stderr("info", f"git check-ignore rc={r.returncode} on {probe}")
    return None

# ── Concurrency guard ────────────────────────────────────────────────────────

@contextlib.contextmanager
def out_guard(out_dir: Path, exclusive: bool) -> Iterator[None]:
    """Hold ``flock`` on ``<out>/.brand-logos.lock`` for the whole write phase.

    Two builds sharing one ``--out`` otherwise interleave logo bytes and lock
    entries and leave the two permanently disagreeing (last writer wins on each
    file independently). ``verify`` takes the shared side so it never reads a
    half-updated pair. POSIX only: without ``fcntl`` the run proceeds unlocked,
    which is what every platform did before this guard existed.
    """

    if fcntl is None:
        _stderr("warn", "running unlocked (no fcntl on this platform) — two builds sharing this --out are not serialized")
        yield
        return

    try:
        out_dir.mkdir(parents = True, exist_ok = True)
        path = out_dir / GUARD_NAME
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        _stderr("warn", f"cannot create the guard under {out_dir} ({exc}) — running unlocked")
        yield
        return

    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

# ── Lock file ────────────────────────────────────────────────────────────────

def load_lock(out_dir: Path) -> Dict[str, dict]:
    """Read ``logos.lock.json``; anything unreadable is a hard failure.

    A malformed or unknown-schema lock must not degrade to "no lock": the
    entries are what makes drift detectable, so forgetting them silently is the
    difference between a gate and a suggestion.
    """

    path = out_dir / LOCK_NAME

    if not path.is_file():
        return {}

    try:
        document = json.loads(path.read_text(encoding = "utf-8"))
    except (OSError, ValueError) as exc:
        raise logo_error(f"{path}: unreadable lock ({type(exc).__name__}: {exc}) — repair or delete it") from exc

    if not isinstance(document, dict):
        raise logo_error(f"{path}: lock is a {type(document).__name__}, not an object")

    schema = document.get("schema")

    if schema != LOCK_SCHEMA:
        raise logo_error(f"{path}: lock schema {schema!r} is not the {LOCK_SCHEMA} this command writes")

    entries = document.get("logos")

    if not isinstance(entries, dict):
        raise logo_error(f"{path}: lock carries no logos table")

    return {str(k): v for k, v in entries.items() if isinstance(v, dict)}

def _relax_mode(path: Path) -> None:
    """Give an atomically written file its ordinary mode.

    ``tempfile.mkstemp`` creates ``0600``, which is right while the content is
    still a temporary and wrong once it is the build's logo: a later build step
    running as another uid could not read it. The final mode is ``0644`` minus
    what the caller's umask removes — i.e. exactly what ``open(..., "w")``
    would have produced.
    """

    try:
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(path, 0o644 & ~umask)
    except OSError as exc:  # pragma: no cover - permissions are advisory here
        _stderr("info", f"could not normalize the mode of {path} ({exc})")

def write_atomic(path: Path, data: bytes) -> None:
    """Write `data` to `path` through a temporary sibling + ``os.replace``."""

    path.parent.mkdir(parents = True, exist_ok = True)
    fd, tmp_name = tempfile.mkstemp(prefix = f".{path.name}.", suffix = ".tmp", dir = str(path.parent))

    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())

        os.replace(tmp_name, path)
        _relax_mode(path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass

        raise

def _write_lock(out_dir: Path, entries: Dict[str, dict]) -> None:
    document = {"schema": LOCK_SCHEMA, "source": LOGOS_REPO, "logos": {slug: entries[slug] for slug in sorted(entries)}}
    write_atomic(out_dir / LOCK_NAME, (json.dumps(document, indent = 2, sort_keys = True) + "\n").encode("utf-8"))

# ── fetch / verify ───────────────────────────────────────────────────────────

class result:
    """One slug's verdict, for the report and for the exit code."""

    __slots__ = ("slug", "status", "source", "sha256", "bytes", "detail")

    def __init__(self, slug: str, status: str, source: str = "", sha256: str = "", size: int = 0, detail: str = "") -> None:
        self.slug = slug
        self.status = status  # ok | unchanged | drifted | missing | invalid | failed
        self.source = source
        self.sha256 = sha256
        self.bytes = size
        self.detail = detail

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "unchanged")

def _read_locked(out_dir: Path, slug: str, entry: dict | None, attested: bool, limit: int = MAX_BYTES) -> result:
    """Compare one materialized file against its lock entry (no network)."""

    path = out_dir / f"{slug}.webp"

    if not path.is_file():
        return result(slug, "missing", detail = f"{path} does not exist — run `brand-logos fetch {slug}`")

    try:
        data = path.read_bytes()
    except OSError as exc:
        return result(slug, "failed", detail = f"{path}: unreadable ({exc})")

    problem = webp_problem(data, str(path), limit)

    if problem:
        return result(slug, "invalid", detail = problem)

    digest = hashlib.sha256(data).hexdigest()
    source = str((entry or {}).get("source", ""))

    if entry is None:
        if attested:
            return result(slug, "ok", source, digest, len(data))

        return result(slug, "missing", detail = f"{slug}.webp exists but {LOCK_NAME} has no entry for it " "(pass --allow-unlocked to accept a verified file on its own)")

    if entry.get("sha256") != digest:
        return result(slug, "drifted", source, digest, len(data), detail = f"{path} sha256 {digest[:12]} does not match the lock ({str(entry.get('sha256'))[:12]})")

    return result(slug, "ok", source, digest, len(data))

def run_verify(out_dir: Path, slugs: Sequence[str], allow_unlocked: bool = False, limit: int = MAX_BYTES) -> List[result]:
    """Check materialized logos against the lock; never touches the network."""

    if not out_dir.is_dir():
        return [result(slug, "missing", detail = f"{out_dir} does not exist — run `brand-logos fetch {slug}`") for slug in slugs]

    with out_guard(out_dir, exclusive = False):
        lock = load_lock(out_dir)
        return [_read_locked(out_dir, slug, lock.get(slug), allow_unlocked, limit) for slug in slugs]

def run_fetch(out_dir: Path, slugs: Sequence[str], repo_root: Path, env: Dict[str, str] | None = None, refresh: bool = False, fetcher: logo_fetch | None = None, limit: int = MAX_BYTES) -> List[result]:
    """Resolve every slug (sibling first, network second) and update the lock."""

    logos_root = resolve_logos_root(repo_root, env)[0]
    fetch = fetcher if fetcher is not None else fetch_logo

    if logos_root is None:
        _stderr("info", f"no local {LOGOS_REPO} checkout with {LOGOS_RELDIR.as_posix()}/ " f"(set {LOGOS_ENV_VAR}) — every slug goes to the network")

    with out_guard(out_dir, exclusive = True):
        lock = load_lock(out_dir)
        results: List[result] = []
        touched = False

        for slug in slugs:
            entry = lock.get(slug)
            existing = out_dir / f"{slug}.webp"

            if existing.is_file() and (entry is not None) and (not refresh):
                verdict = _read_locked(out_dir, slug, entry, False, limit)

                if verdict.status == "ok":
                    results.append(result(slug, "unchanged", verdict.source, verdict.sha256, verdict.bytes))
                    continue

                results.append(result(slug, "drifted", verdict.source, verdict.sha256, verdict.bytes, detail = f"{verdict.detail} — drift against the lock; re-run with --refresh to adopt it"))
                continue

            source = ""
            data = b""
            error = ""

            sibling_file = (logos_root / LOGOS_RELDIR / f"{slug}.webp") if logos_root is not None else None

            if (sibling_file is not None) and sibling_file.is_file():
                source = "sibling"

                branch, head, dirty = repo_layout(logos_root)

                if branch and (branch != "main"):
                    _stderr("warn", f"{logos_root} is on branch {branch!r}, not 'main' — {slug} comes from that branch")

                if dirty:
                    _stderr("warn", f"{LOGOS_RELDIR.as_posix()}/ carries uncommitted changes in {logos_root} — {slug} is not the committed logo")

                try:
                    data = sibling_file.read_bytes()
                except OSError as exc:
                    error = f"{slug} (sibling {sibling_file}): unreadable ({exc})"
            else:
                source = "network"

                try:
                    data, source = fetch(slug)
                except logo_error as exc:
                    error = str(exc)
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    error = f"{slug} (network): {type(exc).__name__}: {exc}"

            if not error:
                where = f"{slug} ({source})"
                problem = webp_problem(data, where, limit)

                if problem:
                    error = problem

            if error:
                results.append(result(slug, "failed", source, detail = error))
                continue

            digest = hashlib.sha256(data).hexdigest()

            if (entry is not None) and (entry.get("sha256") == digest) and existing.is_file():
                results.append(result(slug, "unchanged", source, digest, len(data)))
                continue

            try:
                write_atomic(existing, data)
            except (OSError, NotADirectoryError) as exc:
                results.append(result(slug, "failed", source, detail = f"{slug} ({source}): write {existing} failed ({type(exc).__name__}: {exc})"))
                continue

            lock[slug] = {"file": existing.name, "sha256": digest, "bytes": len(data), "source": source, "fetched_at": datetime.now(timezone.utc).replace(microsecond = 0).isoformat().replace("+00:00", "Z")}

            if source == "sibling":
                lock[slug]["sibling"] = {"branch": branch, "head": head}

            touched = True
            results.append(result(slug, "ok", source, digest, len(data)))

        if touched:
            try:
                _write_lock(out_dir, lock)
            except OSError as exc:
                return [result(r.slug, "failed", r.source, r.sha256, r.bytes, detail = f"could not write {out_dir / LOCK_NAME}: {exc}") for r in results]

    return results

def _report(results: Sequence[result]) -> int:
    failures = 0

    for r in results:
        if r.ok:
            print(f"ok {r.slug} {r.source} {r.sha256[:12]} {r.bytes}")
            continue

        failures += 1
        _stderr("error", r.detail)

    return EXIT_OK if not failures else EXIT_FAILED

# ── CLI ──────────────────────────────────────────────────────────────────────

def resolve_repo_root(explicit: str | None) -> Path:
    """``--repo-root`` → the cwd's git toplevel → the cwd. Shared by both commands."""

    if explicit:
        return Path(explicit).resolve()

    cwd = Path.cwd().resolve()
    r = _git(cwd, "rev-parse", "--show-toplevel")

    if (r.returncode == 0) and r.stdout.strip():
        return Path(r.stdout.strip()).resolve()

    return cwd

def default_out(repo_root: Path) -> Path:
    return repo_root / "brand" / "logos"

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog = "brand-logos", description = "Resolve the family's project logos at build time (sibling checkout first, network second) " "and lock what was embedded; the shipped artifact never asks again.")
    sub = parser.add_subparsers(dest = "cmd", required = True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", default = None, help = "output directory (default: <repo-root>/brand/logos)")
        p.add_argument("--repo-root", default = None, help = "caller repository root (default: the cwd's git toplevel, else the cwd)")
        p.add_argument("--allow-tracked", action = "store_true", help = "skip both admission questions (tracked and unignored) for --out: the explicit, review-visible exception to the no-copy rule, for a migration build")
        p.add_argument("--max-bytes", type = int, default = MAX_BYTES, help = f"largest acceptable logo in bytes (default: {MAX_BYTES})")
        p.add_argument("slugs", nargs = "+", metavar = "SLUG")

    fetch = sub.add_parser("fetch", help = "resolve logos into --out and update the lock")
    common(fetch)
    fetch.add_argument("--refresh", action = "store_true", help = "re-fetch even when the file matches the lock (adopts a drifted asset)")
    verify = sub.add_parser("verify", help = "check materialized logos against the lock (no network)")
    common(verify)
    verify.add_argument("--allow-unlocked", action = "store_true", help = "accept a verified logo that the lock does not list")
    parser.add_argument("--verbose", action = "store_true", help = "print a (credential-scrubbed) traceback on an internal error")
    return parser

def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    verbose = bool(getattr(args, "verbose", False)) or (os.environ.get(DEBUG_ENV) == "1")

    try:
        if args.max_bytes <= 0:
            _stderr("error", f"--max-bytes must be positive (got {args.max_bytes})")
            return EXIT_USAGE

        slugs = _validate_slugs(args.slugs)

        if not slugs:
            _stderr("error", "no valid slug given — nothing to do")
            return EXIT_USAGE

        repo_root = resolve_repo_root(args.repo_root)
        out_dir = Path(args.out).resolve() if args.out else default_out(repo_root)
        refusal = refuse_tracked_out(out_dir, args.allow_tracked)

        if refusal:
            _stderr("error", refusal)
            return EXIT_FAILED

        if args.cmd == "verify":
            return _report(run_verify(out_dir, slugs, allow_unlocked = args.allow_unlocked, limit = args.max_bytes))

        return _report(run_fetch(out_dir, slugs, repo_root, refresh = args.refresh, limit = args.max_bytes))
    except logo_error as exc:
        _stderr("error", str(exc))
        return EXIT_FAILED
    except Exception as exc:  # noqa: BLE001 - the exit-code contract, not a swallow
        _stderr("internal", f"{type(exc).__name__}: {exc}")

        if verbose:
            # Same contract as every other stderr line: a traceback can quote the
            # URL (and its proxy userinfo) from the exception message.
            print(scrub(traceback.format_exc()), file = sys.stderr, end = "")

        return EXIT_INTERNAL

if __name__ == "__main__":
    raise SystemExit(main())
