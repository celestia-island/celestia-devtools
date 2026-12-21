#!/usr/bin/env python3
# AI-generated with DeepSeek Harness (deepseek-flash); reviewed by a human maintainer.
"""secret-leak-scan - catch *your own* secrets leaking, without ever storing them.

*Why this exists:* ``cred_scan`` catches credential *shapes* (a PEM header, an
``password=`` assignment, a private IPv4 literal). It cannot catch the one thing
that hurts most: a **specific value** you know you must not publish - the root
password of a hypervisor, a signing key, an account token. Those leak through
prose, test fixtures, alert write-ups and transcripts, where no shape-based rule
fires. The obvious fix - keep a list of known secrets and grep for it - fails at
the second step: the list itself is a credential store.

*So the list stores fingerprints, never values.* ``register`` reads a secret on
stdin (or from a 0600 file), hashes it, and appends only ``sha256`` hex to the
table. ``scan`` walks candidate files, derives the same forms from every
candidate token, and compares hashes. The table is therefore safe to keep next to
the thing you scan, to copy between your own machines, and - if you choose - to
check into a repository; the plaintext stays in whatever local credential file
you already had.

*Boundary:* this tool answers "does *this known* string appear here". It is not a
secret *detector* - ``cred_scan`` does shapes, this does identities. Use both.

*What it can and cannot see.* A hit means the registered secret appears
CONTIGUOUSLY (exact bytes) in one of several byte-views of the line's tokens:
the raw token, its URL-decoded form, or the base64-decoding of an embedded
base64 run. Sliding equal-length windows over each view do the matching, so a
delimiter-bearing secret inside a connection string is caught plain,
percent-encoded, or base64-encoded - the token does not have to end at the
secret's edges. Additionally:

* the token itself, URL-decoded, and base64-decoded;
* tokens are additionally **split at ``/ : @ $ =`` and at percent-escapes**, so
  a value inside a connection string is caught both plain
  (``postgres://app:<secret>@db/x``) and percent-encoded (``...<secret>%21@...``);
* the body of a quoted string (``"..."`` / ``'...'``, closed by the same quote
  char), which is how a value containing spaces or quotes survives into config
  files and prose; YAML doubled-apostrophe escaping (``'it''s'``) is NOT
  supported;
* **prefixes**, but only the prefix lengths you explicitly registered
  (``--prefix 10``). A prefix fires on ANY token starting with those bytes
  (including longer unrelated tokens) and counts raw bytes (spaces included),
  so it is an opt-in trade: recall against false positives.
* Two entries sharing one fingerprint: the later registration wins the match
  (dict overwrite, silent) - one secret should have one label.
* Single-writer by design: the table has no lock; two concurrent `register`
  processes silently lose all but one write. Serialize your own registrations.
* The prefix arm fires on decoded token forms too (url-decoded, base64-decoded
  views), so a prefix can flag a value whose ENCODED form merely starts with
  those bytes - an extra false-positive channel on top of the raw-token one.
* ``--exclude`` matches the path as constructed from your target (relative to
  it), so anchoring differs between directory and explicit-file targets.
* Cost is O(registered secrets x token bytes) per line - a large table times
  a huge single-line file is slow; keep that in mind for hook use.
* A hand-edited ``len`` makes that entry permanently silent (it can never
  match); re-register instead of editing the table.
* Two labels matching on ONE line: tokens are matched independently, so
  different tokens report their own labels; within one token only the first
  matching label (table order) is reported.
* A fifo/device named as an EXPLICIT target is a usage error (rc 2); only the
  directory walk skips non-regular files silently.
* Not caught: values split across lines, unpadded base64url, values re-encoded
  with a custom scheme, and *derived* secrets (e.g. a hash of the password).
  Raw non-ASCII bytes are not tokenized (the percent-encoded form of such a
  value IS caught); a hit is reported once per (label, line), not once per
  occurrence. Hashing is one-way; so is this tool.

*Table location:* ``--table`` -> ``$CELESTIA_SECRET_TABLE`` ->
``$XDG_DATA_HOME/celestia/secrets/secret-table.json`` -> ``~/.local/share/...``.
The directory is created 0700 and the file 0600. There is **no shared or
committed table** by design: a table is a per-user asset, and a checked-in table
would turn a public repository into a "is X one of our secrets" oracle. **Any
fingerprint table confirms offline guesses - that is its function - so register
only high-entropy secrets**, keep the file 0600 and off shared paths, and copy
it between your own machines instead of publishing it.

*Opt-in:* nothing runs automatically. Wire ``scan <paths>`` into a git hook or
a CI job if you want it enforced on your own tree.

Exit codes: 0 clean / 1 hits / 2 usage / 3 no usable table (missing or insecure mode).
"""

from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
import re
import stat as stat_mod
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote_to_bytes

VERSION = 1
ALGO = "sha256"
FP_HEX = 64  # full sha256 hex. A fingerprint table always confirms offline
# guesses (see the table-location note above); truncation would only make
# accidental collisions thinkable, so keep the whole digest.
TABLE_ENV = "CELESTIA_SECRET_TABLE"
DEFAULT_TABLE_NAME = "secret-table.json"

# Candidate tokens: anything that could carry a credential. Deliberately broad -
# false candidates are cheap (one hash), missed candidates are expensive.
CANDIDATE_RE = re.compile(rb"[A-Za-z0-9+/=_.~:@%$-]{6,}")
# two branches (body excludes only its own opener): a double-quoted value keeps
# its apostrophes and vice versa; YAML doubled apostrophes stay unsupported
QUOTED_SECRET_RE = re.compile(rb""""([^"\n]+?)"|'([^'\n]+?)'""")
# Structural delimiters inside a candidate token: DSN/URL punctuation. The whole
# token stays a candidate (so base64 with / and = still decodes), and each split
# part becomes an extra candidate - additional candidates can only turn misses
# into hits, never the reverse. Percent-escapes split too, so ``secret%21`` and
# ``%70secret``-style embeds surface as the bare value.
SUBTOKEN_SPLIT_RE = re.compile(rb"[/:@$=]+")
PCT_ESCAPE_RE = re.compile(rb"%[0-9a-fA-F]{2}")
SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build"}

class table_error(RuntimeError):
    """A table problem the caller must not paper over (exit code 3)."""

class usage_error(RuntimeError):
    """Bad arguments or an unusable secret (exit code 2)."""

def fingerprint(value: bytes, length: int | None = None) -> str:
    """sha256 hex of ``value`` (optionally its first ``length`` bytes), truncated."""

    if length is not None:
        value = value[:length]

    return hashlib.sha256(value).hexdigest()[:FP_HEX]

def default_table_path() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "celestia" / "secrets" / DEFAULT_TABLE_NAME

def resolve_table(cli_value: str | None) -> Path:
    if cli_value:
        return Path(cli_value).expanduser()

    env = os.environ.get(TABLE_ENV)

    if env:
        return Path(env).expanduser()

    return default_table_path()

def load_table(path: Path, *, required: bool = True, allow_insecure: bool = False) -> dict:
    if not path.exists():
        if required:
            raise table_error(f"no table at {path} - run `secret-leak-scan register --label <name>` first")

        return {"version": VERSION, "algo": ALGO, "entries": []}

    mode = path.stat().st_mode & 0o777

    if mode & 0o077:
        message = f"table {path} is mode {mode:o}; it must not be group/world readable"

        if not allow_insecure:
            raise table_error(message + " (chmod 600, or pass --allow-insecure-table)")

        print(f"warning: {message}", file = sys.stderr)

    try:
        data = json.loads(path.read_text(encoding = "utf-8"))
    except (OSError, ValueError) as exc:
        raise table_error(f"unreadable table {path}: {exc}") from exc

    if not isinstance(data, dict) or (data.get("algo") != ALGO):
        raise table_error(f"{path} is not a {ALGO} secret table (version {VERSION})")

    entries = data.get("entries")

    if not isinstance(entries, list):
        # a missing/non-list entries field is a broken table: rc 3, never a
        # silent empty table that scans clean (fail-open was round-2 S1)
        raise table_error(f"{path} has no usable entries list")

    for entry in entries:
        if (not isinstance(entry, dict)) or (not isinstance(entry.get("label"), str)) or (not entry["label"]):
            raise table_error(f"{path} has a malformed entry (missing label)")

        fp = entry.get("fp")

        if (not isinstance(fp, str)) or (not re.fullmatch(r"[0-9a-f]{64}", fp)):
            raise table_error(f"{path} has a malformed fp for {entry['label']!r} (want 64 lowercase hex)")

        if (not isinstance(entry.get("len"), int)) or isinstance(entry.get("len"), bool) or (entry["len"] < 6):
            # len < 6 would turn window_label into a false-positive storm
            # (empty/short windows); the register side refuses it too
            raise table_error(f"{path} has a malformed len for {entry['label']!r} (want int >= 6)")

        if not isinstance(entry.get("added"), str):
            raise table_error(f"{path} has a malformed added for {entry['label']!r}")

        prefixes = entry.get("prefixes", [])

        if not isinstance(prefixes, list):
            raise table_error(f"{path} has malformed prefixes for {entry['label']!r}")

        for item in prefixes:
            n = item.get("n") if isinstance(item, dict) else None

            if (not isinstance(n, int)) or isinstance(n, bool):
                raise table_error(f"{path} has a malformed prefix n under {entry['label']!r}")

            pfp = item.get("fp")

            if (not isinstance(pfp, str)) or (not re.fullmatch(r"[0-9a-f]{64}", pfp)):
                raise table_error(f"{path} has a malformed prefix fp under {entry['label']!r} (want 64 lowercase hex)")

    seen_labels: set[str] = set()

    for entry in entries:
        key = entry["label"].casefold()

        if key in seen_labels:
            raise table_error(f"{path} has duplicate labels ({entry['label']!r})")

        seen_labels.add(key)

    return data

def save_table(path: Path, table: dict) -> None:
    created = not path.parent.exists()
    path.parent.mkdir(parents = True, exist_ok = True)

    if created:
        # tighten only a directory this call introduced; never re-permission a
        # caller-owned directory that already exists
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(table, indent = 2, sort_keys = True) + "\n", encoding = "utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)

def read_secret(args: argparse.Namespace) -> bytes:
    if args.from_file:
        source = Path(args.from_file)

        try:
            mode = source.stat().st_mode
        except OSError as exc:
            raise usage_error(f"--from-file {args.from_file}: {exc.strerror}") from exc

        if not stat_mod.S_ISREG(mode):
            raise usage_error(f"--from-file {args.from_file}: not a regular file")

        if (mode & 0o077) and not sys.stdin.isatty():
            print(f"warning: {args.from_file} is group/world readable", file = sys.stderr)

        raw = source.read_bytes()
    else:
        if sys.stdin.isatty():
            raise usage_error("no secret on stdin; pipe it (echo -n ... | register) or use --from-file")

        raw = sys.stdin.buffer.read()

    value = raw.strip(b"\r\n")

    if not value:
        raise usage_error("empty secret")

    return value

def derived_variants(token: bytes) -> list[bytes]:
    """Forms a leaked token might be carrying: itself, url-decoded, b64-decoded."""
    out = [token]
    decoded = unquote_to_bytes(token)

    if decoded != token:
        out.append(decoded)

    for candidate in (token, decoded):
        stripped = candidate.strip()

        if (len(stripped) >= 8) and ((len(stripped) % 4) == 0):
            try:
                b64 = base64.b64decode(stripped, validate = True)
            except Exception:  # noqa: BLE001 - not base64 at all; that is normal
                continue

            if b64:
                out.append(b64)

    return out

def iter_files(targets: list[str], exclude: list[str]) -> list[Path]:
    try:
        skip_re = [re.compile(rx) for rx in exclude]
    except re.error as exc:
        raise usage_error(f"--exclude {exc.pattern!r}: {exc.msg}") from exc

    out: list[Path] = []

    for target in targets:
        root = Path(target)

        if root.is_file():
            if not any(rx.search(str(root)) for rx in skip_re):
                out.append(root)

            continue

        if not root.is_dir():
            raise usage_error(f"{target}: not a file or directory")

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]

            for filename in filenames:
                candidate = Path(dirpath) / filename

                if any(rx.search(str(candidate)) for rx in skip_re):
                    continue

                if not candidate.is_file():
                    # fifos/devices would block read_bytes() forever; a dead
                    # symlink is unreadable anyway - both are skipped
                    continue

                out.append(candidate)

    return out

def build_index(table: dict) -> tuple[dict[str, str], dict[tuple[int, str], str]]:
    whole: dict[str, str] = {}
    prefixes: dict[tuple[int, str], str] = {}

    for entry in table["entries"]:
        label = entry["label"]
        whole[entry["fp"].lower()] = (label, entry["len"])

        for item in entry.get("prefixes", []):
            prefixes[(int(item["n"]), item["fp"].lower())] = label

    return whole, prefixes

B64_RUN_RE = re.compile(rb"[A-Za-z0-9+/=]{8,}")

def token_views(token: bytes) -> list[bytes]:
    """Byte-views of one candidate token in which a secret may appear
    CONTIGUOUSLY: raw, url-decoded, and the decodings of embedded base64 runs
    (a run keeps its / and = so destructive sub-splitting cannot break it)."""
    views = [token]
    decoded = unquote_to_bytes(token)
    bases = [token]

    if decoded != token:
        views.append(decoded)
        bases.append(decoded)

    # harvest base64 runs from BOTH views so a run whose +/- / are
    # percent-encoded inside the raw token still decodes
    for base in bases:
        for run_match in B64_RUN_RE.finditer(base):
            run = run_match.group(0)

            if (len(run) % 4) == 0:
                try:
                    b64 = base64.b64decode(run, validate = True)
                except Exception:
                    continue

                if b64:
                    views.append(b64)

    return views

def window_label(view: bytes, whole: dict) -> str | None:
    """Sliding exact-length windows: a hit means the secret literally appears
    in this view, regardless of what delimiters surround it."""

    for fp, (label, length) in whole.items():
        if length > len(view):
            continue

        for i in range(len(view) - length + 1):
            if fingerprint(view[i:i + length]) == fp:
                return label

    return None

def token_candidates(token: bytes) -> list[bytes]:
    """Whole token + delimiter-split parts + percent-escape-split parts."""
    parts = [q for q in SUBTOKEN_SPLIT_RE.split(token) if len(q) >= 6]
    out = list(parts)
    out.append(token)

    for part in parts:
        out.extend(q for q in PCT_ESCAPE_RE.split(part) if len(q) >= 6)

    return out

def scan_files(paths: list[Path], table: dict) -> list[dict]:
    whole, prefixes = build_index(table)

    if not whole:
        return []

    hits: list[dict] = []

    for path in paths:
        try:
            text = path.read_bytes()
        except OSError:
            continue

        if b"\x00" in text[:8192]:
            continue

        seen: set[tuple[str, int]] = set()

        for lineno, line in enumerate(text.splitlines(), start = 1):
            tokens = CANDIDATE_RE.findall(line)
            tokens+= [q.group(1) or q.group(2)for q in QUOTED_SECRET_RE.finditer(line)if len(q.group(1) or q.group(2)) >= 6]

            for token in tokens:
                label = None

                for view in token_views(token):
                    label = window_label(view, whole)

                    if label is not None:
                        break

                if label is None:
                    for candidate in token_candidates(token):
                        for form in derived_variants(candidate):
                            for (n, fp), plabel in prefixes.items():
                                if (len(form) >= n) and (fingerprint(form, n) == fp):
                                    label = plabel
                                    break

                            if label is not None:
                                break

                        if label is not None:
                            break

                if (label is None) or ((label, lineno) in seen):
                    continue

                seen.add((label, lineno))
                hits.append({"path": str(path), "line": lineno, "label": label})

    return hits

def cmd_register(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = False)
    value = read_secret(args)
    label = args.label.strip()

    if len(value) < 6:
        raise usage_error("secret must be at least 6 bytes (short secrets turn the window scan into a false-positive storm)")

    if not label:
        raise usage_error("label must be a non-empty name")

    if any(entry["label"].casefold() == label.casefold() for entry in table["entries"]):
        raise usage_error(f"label {label!r} already registered; remove it first or pick another")

    prefixes = []

    for n in args.prefix or []:
        if len(value) < 6:
            raise usage_error(f"secret is {len(value)} bytes; only secrets of 6+ bytes can carry a prefix")

        if (n < 6) or (n > len(value)):
            raise usage_error(f"--prefix {n}: must be 6..{len(value)}")

        prefixes.append({"n": n, "fp": fingerprint(value, n)})

    table["entries"].append({"label": label, "added": time.strftime("%Y-%m-%d"), "len": len(value), "fp": fingerprint(value), "prefixes": prefixes})
    save_table(path, table)
    print(f"registered {label!r} (len={len(value)}, prefixes={[p['n'] for p in prefixes]}) -> {path}")
    return 0

def cmd_scan(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = True, allow_insecure = args.allow_insecure_table)
    files = iter_files(args.targets, args.exclude or [])
    hits = scan_files(files, table)

    if args.json:
        print(json.dumps({"scanned": len(files), "hits": hits}, indent = 2))
    else:
        for hit in hits:
            # os.walk yields surrogateescape str for non-UTF8 names; a plain
            # print would raise UnicodeEncodeError and lose the whole report
            path_text = hit["path"].encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
            print(f"{path_text}:{hit['line']}: {hit['label']}")

        if not args.quiet:
            print(f"scanned {len(files)} file(s); {len(hits)} hit(s)", file = sys.stderr)

    return 1 if hits else 0

def cmd_list(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = True)

    if args.json:
        print(json.dumps(table, indent = 2, sort_keys = True))
        return 0

    print(f"table: {path}")

    for entry in table["entries"]:
        prefixes = ",".join(str(p["n"]) for p in entry.get("prefixes", [])) or "-"
        print(f"  {entry['label']:<28} added={entry['added']} prefixes={prefixes}")

    if not table["entries"]:
        print("  (empty)")

    return 0

def cmd_remove(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = True)
    kept = [entry for entry in table["entries"] if entry["label"].casefold() != args.label.casefold()]

    if len(kept) == len(table["entries"]):
        raise usage_error(f"no entry labelled {args.label!r}")

    table["entries"] = kept
    save_table(path, table)
    print(f"removed {args.label!r} -> {path}")
    return 0

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog = "secret-leak-scan", description = "Scan for leaks of known secrets using a fingerprint-only table.")
    sub = parser.add_subparsers(dest = "command", required = True)

    register = sub.add_parser("register", help = "fingerprint a secret into the table (never stores it)")
    register.add_argument("--label", required = True, help = "human name, e.g. esxi-root")
    register.add_argument("--from-file", help = "read the secret from this file (0600) instead of stdin")
    register.add_argument("--prefix", type = int, action = "append", metavar = "N", help = "also fingerprint the first N bytes (repeatable; catches prefix leaks)")
    register.add_argument("--table", help = "table path (default: per-user path)")
    register.set_defaults(func = cmd_register)

    scan = sub.add_parser("scan", help = "scan files/directories for registered secrets")
    scan.add_argument("targets", nargs = "+", help = "files or directories")
    scan.add_argument("--table", help = "table path")
    scan.add_argument("--exclude", action = "append", metavar = "REGEX", help = "skip paths matching this regex")
    scan.add_argument("--json", action = "store_true", help = "machine-readable output")
    scan.add_argument("--quiet", action = "store_true", help = "only hits, no summary")
    scan.add_argument("--allow-insecure-table", action = "store_true", help = "accept a non-0600 table")
    scan.set_defaults(func = cmd_scan)

    listing = sub.add_parser("list", help = "show labels (never values)")
    listing.add_argument("--table", help = "table path")
    listing.add_argument("--json", action = "store_true")
    listing.set_defaults(func = cmd_list)

    remove = sub.add_parser("remove", help = "drop a label from the table")
    remove.add_argument("--label", required = True)
    remove.add_argument("--table", help = "table path")
    remove.set_defaults(func = cmd_remove)

    return parser

def selftest() -> int:
    """Offline assertions: every claim this module makes, including the negatives."""
    checks: list[tuple[bool, str]] = []

    def ok(cond: bool, label: str) -> None:
        checks.append((bool(cond), label))

    secret = b"probeTokenAlpha9"
    other = b"unrelatedProbeZZ99"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        table_a = root / "a" / "secret-table.json"   # registers a 10-byte prefix
        table_b = root / "b" / "secret-table.json"   # registers the same secret, no prefix

        def run(argv: list[str], stdin: bytes | None = None, table: Path = table_a) -> tuple[int, str]:
            env = os.environ.copy()
            env[TABLE_ENV] = str(table)

            try:
                proc = subprocess.run([sys.executable, str(Path(__file__)), *argv], input = stdin, capture_output = True, env = env, timeout = 60)
            except subprocess.TimeoutExpired:
                return 124, "TIMEOUT (a scan hung - fail loudly)"

            return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")

        rc, out = run(["register", "--label", "t-root", "--prefix", "10"], stdin = secret + b"\n")
        ok(rc == 0, f"register rc=0 (got {rc}: {out.strip()[:80]})")
        ok(table_a.exists(), "table created at the resolved path")
        mode = table_a.stat().st_mode & 0o777
        ok(mode == 0o600, f"table is 0600 (got {mode:o})")
        payload = table_a.read_text()
        ok(secret.decode() not in payload, "table contains no plaintext")
        ok(fingerprint(secret) in payload, "table contains the fingerprint")
        run(["register", "--label", "t-other"], stdin = other, table = table_b)
        ok(other.decode() not in table_b.read_text(), "second table has no plaintext either")

        # MUT:quoted-capture - removing the QUOTED_SECRET_RE term in scan_files
        # reds both the quoted-hit and the unquoted-miss assertions below
        spaced = b"spaced Secret Value 7"
        rc, out = run(["register", "--label", "t-spaced"], stdin = spaced + b"\n")
        ok(rc == 0, f"register spaced rc=0 (got {rc}: {out.strip()[:80]})")

        rc, out = run(["register", "--label", "t-bad-lo", "--prefix", "5"], stdin = other + b"\n")
        ok(rc == 2, f"prefix below 6 -> rc 2 (got {rc}: {out.strip()[:60]})")
        rc, out = run(["register", "--label", "t-bad-hi", "--prefix", "99"], stdin = other + b"\n")
        ok(rc == 2, f"prefix above len -> rc 2 (got {rc}: {out.strip()[:60]})")

        clean = root / "clean.txt"
        clean.write_text("nothing to see here\npassword = unrelated-value-xyz\n")
        rc, out = run(["scan", str(clean)])
        ok(rc == 0, "clean file -> rc 0")
        ok("t-root" not in out, "clean file emits no label")

        leak = root / "leak.md"
        leak.write_text("incident notes\nroot was probeTokenAlpha9 for a while\n")
        rc, out = run(["scan", str(leak)])
        ok(rc == 1, "raw leak -> rc 1")
        ok(("t-root" in out) and ("leak.md:2" in out), "raw leak -> label and line number")
        ok(secret.decode() not in out, "output never echoes the secret")

        # MUT:b64-arm - removing the base64 harvest from token_views reds the
        # embedded arms ("base64-encoded secret embedded in a DSN" and the
        # pct-encoded run below); the standalone "base64 leak" fixture has
        # dual-path coverage (token_views AND derived_variants' prefix path)
        b64 = base64.b64encode(secret).decode()
        encoded = root / "encoded.yaml"
        encoded.write_text(f"data:\n  password: {b64}\n")
        rc, out = run(["scan", str(encoded)])
        ok(rc == 1, "base64 leak -> rc 1")
        ok("t-root" in out, "base64 leak labelled")

        quoted = root / "quoted.env"
        quoted.write_text('EXPORT_ME="probeTokenAlpha9"\n')
        rc, _ = run(["scan", str(quoted)])
        ok(rc == 1, "quoted env assignment -> rc 1")

        spaced_quoted = root / "spaced.conf"
        spaced_quoted.write_text('db_pass = "spaced Secret Value 7"\n')
        rc, out = run(["scan", str(spaced_quoted)])
        ok(rc == 1, "quoted secret containing spaces -> rc 1")
        ok("t-spaced" in out, "quoted spaced secret labelled")

        spaced_bare = root / "spaced-bare.txt"
        spaced_bare.write_text("db_pass = spaced Secret Value 7\n")
        rc, _ = run(["scan", str(spaced_bare)])
        ok(rc == 0, "same spaced value unquoted -> not caught (documented boundary)")

        # The SUBTOKEN_SPLIT/PCT_ESCAPE machinery feeds prefix candidates only
        # (DSN whole-matching lives in the window views above), so no mutation
        # of it can red the DSN assertions below - they are window-arm hits.
        dsn_raw = root / "dsn-raw.txt"
        dsn_raw.write_text("POSTGRES_DSN=postgresql://app:probeTokenAlpha9@db/x\n")
        rc, out = run(["scan", str(dsn_raw)])
        ok(rc == 1, "plain secret inside a DSN -> rc 1")
        ok("t-root" in out, "DSN secret labelled")

        dsn_pct = root / "dsn-pct.txt"
        dsn_pct.write_text("DATABASE_URL=postgresql://app:probeTokenAlpha9%21@db/x\n")
        rc, _ = run(["scan", str(dsn_pct)])
        ok(rc == 1, "percent-encoded secret inside a DSN -> rc 1")

        url_pos = root / "url-enc.txt"
        url_pos.write_text("pw = %70robeTokenAlpha9\n")
        rc, _ = run(["scan", str(url_pos)])
        ok(rc == 1, "url-encoded whole-token value -> rc 1")

        # MUT:window-view - killing window_label reds the window-only arms
        # (delimiter / pct-delimiter / b64-embedded + labelled twins and the
        # quoted arms); plain-DSN / pct-DSN / url-token survive via whole-token
        # views, which is why those assertions are NOT in this anchor
        run(["register", "--label", "t-delims"], stdin = b"delim/it:ed=sec\n")
        dsn_delim = root / "dsn-delims.txt"
        dsn_delim.write_text("DATABASE_URL=postgresql://app:delim/it:ed=sec@db/prod\n")
        rc, out = run(["scan", str(dsn_delim)])
        ok(rc == 1, "delimiter-bearing secret inside a DSN -> rc 1")
        ok("t-delims" in out, "delimiter secret labelled")

        pct_cross = root / "pct-cross.txt"
        pct_cross.write_text("DATABASE_URL=postgresql://app:delim%2Fit%3Aed%3Dsec@db/prod\n")
        rc, _ = run(["scan", str(pct_cross)])
        ok(rc == 1, "pct-encoded delimiter secret inside a DSN -> rc 1")

        run(["register", "--label", "t-bin"], stdin = b"\xfb\xff\xfeab12\n")
        b64_embedded = root / "b64-embedded.txt"
        b64_embedded.write_text("URL=postgres://app:+//+YWIxMg==@db/x\n")
        rc, _ = run(["scan", str(b64_embedded)])
        ok(rc == 1, "base64-encoded secret embedded in a DSN -> rc 1")

        pct_b64 = root / "pct-b64.txt"
        pct_b64.write_text("URL=postgres://app:%2B%2F%2F%2BYWIxMg%3D%3D@db/x\n")
        rc, _ = run(["scan", str(pct_b64)])
        ok(rc == 1, "percent-encoded base64 run inside a DSN -> rc 1")

        # MUT:quoted-backref - reverting the two-branch quote regex reds the
        # apostrophe assertions below (this fixture is the single-quote branch;
        # whole-token candidates cannot satisfy it)
        run(["register", "--label", "t-sq"], stdin = b"sq Value Nine9\n")
        single_quoted = root / "single-quoted.env"
        single_quoted.write_text("pw = 'sq Value Nine9'\n")
        rc, out = run(["scan", str(single_quoted)])
        ok(rc == 1, "single-quoted value -> rc 1")
        ok("t-sq" in out, "single-quoted secret labelled")

        # MUT:plaintext-row - persisting the raw value reds the plaintext
        # assertions above; this is the row the PR table names
        # same secret on two lines -> two hits (per-line dedupe)
        multiline = root / "multiline.txt"
        multiline.write_text("probeTokenAlpha9 here\nand probeTokenAlpha9 there\n")
        rc, out = run(["scan", str(multiline)])
        ok((rc == 1) and (out.count("t-root") == 2), "same label on two lines -> two hits")

        # fp length pin (round-2 M10: truncation must not ship silently)
        ok((len(fingerprint(b"x")) == FP_HEX) and (FP_HEX == 64), "fingerprint is the full 64-hex digest")

        # malformed tables all fail closed with rc 3 (round-2 f1: four shapes
        # used to traceback with rc 1; M9's shape - missing fp - included)
        hex64 = "a" * 64
        m_null = '{"version":1,"algo":"sha256","entries":[{"label":"x","len":8,"fp":"' + hex64 + '","added":"2026-12-08","prefixes":null}]}'
        m_nstr = '{"version":1,"algo":"sha256","entries":[{"label":"x","len":8,"fp":"' + hex64 + '","added":"2026-12-08","prefixes":[{"n":"zz","fp":"b"}]}]}'
        fixtures = [("m-prefixes-null", m_null, "malformed prefixes"), ("m-entries-missing", '{"version":1,"algo":"sha256"}', "has no usable entries list"), ("m-entries-int", '{"version":1,"algo":"sha256","entries":5}', "has no usable entries list"), ("m-prefix-n-str", m_nstr, "malformed prefix n"), ("m-no-fp", '{"version":1,"algo":"sha256","entries":[{"label":"x","len":5}]}', "malformed fp")]

        for name, payload, want in fixtures:
            bad = root / (name + ".json")
            bad.write_text(payload)
            os.chmod(bad, 0o600)
            # 0600 on purpose: the mode gate must not shadow the entries
            # validation, so the assertion binds the intended branch by text
            rc, out = run(["scan", str(clean), "--table", str(bad)])
            ok((rc == 3) and (want in out), f"malformed table {name} -> rc 3 via {want!r}")

        upper = root / "upper-fp.json"
        upper.write_text('{"version":1,"algo":"sha256","entries":[{"label":"x","len":8,"fp":"' + ("A" * 64) + '","prefixes":[]}]}')
        os.chmod(upper, 0o600)
        rc, _ = run(["scan", str(clean), "--table", str(upper)])
        ok(rc == 3, "uppercase whole fp -> rc 3 (strictness pin)")

        # R11: added missing / len<6 / duplicate labels all refuse (rc 3), and
        # list - the render path - must not traceback on any accepted table
        no_added = root / "no-added.json"
        no_added.write_text('{"version":1,"algo":"sha256","entries":[{"label":"x","len":8,"fp":"' + hex64 + '","prefixes":[]}]}')
        os.chmod(no_added, 0o600)
        rc, _ = run(["scan", str(clean), "--table", str(no_added)])
        ok(rc == 3, "missing added -> rc 3")

        neg_len = root / "neg-len.json"
        neg_len.write_text('{"version":1,"algo":"sha256","entries":[{"label":"x","len":-5,"fp":"' + hex64 + '","prefixes":[]}]}')
        os.chmod(neg_len, 0o600)
        rc, _ = run(["scan", str(clean), "--table", str(neg_len)])
        ok(rc == 3, "negative len -> rc 3 (match-everything storm refused)")

        dup_labels = root / "dup-labels.json"
        # both entries carry a valid added/len/fp so rc 3 can ONLY come from the
        # uniqueness raise (R15: the added guard used to mask this pin)
        dup_labels.write_text('{"version":1,"algo":"sha256","entries":[{"label":"Dup","len":8,"fp":"' + hex64 + '","added":"2026-12-08","prefixes":[]},{"label":"dup","len":8,"fp":"' + ("b" * 64) + '","added":"2026-12-08","prefixes":[]}]}')
        os.chmod(dup_labels, 0o600)
        rc, out = run(["scan", str(clean), "--table", str(dup_labels)])
        ok((rc == 3) and ("duplicate labels" in out), "duplicate labels -> rc 3 via uniqueness (branch-bound)")

        rc, _ = run(["list", "--table", str(no_added)])
        ok(rc == 3, "list on a refused table -> rc 3 (never traceback rc 1)")

        # non-UTF8 filename: text output survives, hit still reported
        weird_dir = root / "weird"
        weird_dir.mkdir()
        weird = weird_dir / b"bad\xff\xfename.txt".decode("utf-8", "surrogateescape")
        weird.write_text("probeTokenAlpha9 here\n")
        rc, out = run(["scan", str(weird_dir)])
        ok((rc == 1) and ("t-root" in out), "non-UTF8 filename -> hit still reported (no traceback)")

        pfx_bad = root / "pfx-badfp.json"
        pfx_bad.write_text('{"version":1,"algo":"sha256","entries":[{"label":"x","len":8,"fp":"' + hex64 + '","prefixes":[{"n":6,"fp":"' + ("B" * 64) + '"}]}]}')
        os.chmod(pfx_bad, 0o600)
        rc, _ = run(["scan", str(clean), "--table", str(pfx_bad)])
        ok(rc == 3, "garbage prefix fp -> rc 3")

        # remove is case-insensitive (register uniqueness is casefolded)
        run(["register", "--label", "Foo", "--table", str(table_b)], stdin = other + b"\n")
        rc, _ = run(["remove", "--label", "foo", "--table", str(table_b)])
        ok(rc == 0, "remove matches labels case-insensitively")

        # register strips the label: no "Foo " vs "Foo" visual duplicates
        rc, _ = run(["register", "--label", "Bar ", "--table", str(table_b)], stdin = other + b"\n")
        rc, out = run(["list", "--table", str(table_b)])
        ok((rc == 0) and (out.count("Bar") == 1), "trailing-space label stored stripped")

        # MUT:quoted-backref - reverting the two-branch quote regex reds the
        # apostrophe-in-double-quotes assertion below
        run(["register", "--label", "t-apos"], stdin = b"pa'ss word99\n")
        apos = root / "apos.conf"
        apos.write_text('db_pass = "pa\'ss word99"\n')
        rc, out = run(["scan", str(apos)])
        ok(rc == 1, "double-quoted value containing apostrophes -> rc 1")
        ok("t-apos" in out, "apostrophe secret labelled")

        malformed = root / "malformed.json"
        malformed.write_text('{"version": 1, "algo": "sha256", "entries": [{"label": "x"}]}')
        rc, _ = run(["scan", str(clean), "--table", str(malformed)])
        ok(rc == 3, "malformed table entry -> rc 3 (no traceback)")

        rc, _ = run(["register", "--label", ""], stdin = other + b"\n")
        ok(rc == 2, "empty label -> rc 2")
        rc, _ = run(["register", "--label", "T-ROOT"], stdin = other + b"\n")
        ok(rc == 2, "case-variant duplicate label -> rc 2")

        rc, _ = run(["scan", str(leak), "--exclude", "leak"])
        ok(rc == 0, "--exclude applies to explicitly named files too")

        loose = root / "loose-secret.txt"
        loose.write_text("probeTokenAlpha9")
        loose.chmod(0o644)
        rc, out = run(["register", "--label", "t-loose", "--from-file", str(loose)])
        ok((rc == 0) and ("readable" in out), "0644 --from-file -> rc 0 with warning")

        rc, _ = run(["list", "--table", str(root / "absent.json")])
        ok(rc == 3, "list on missing table -> rc 3")

        fresh_dir = root / "brand" / "new"
        rc, _ = run(["register", "--label", "t-fresh", "--table", str(fresh_dir / "t.json")], stdin = other + b"\n")
        ok((rc == 0) and ((fresh_dir.stat().st_mode & 0o777) == 0o700), "created parent dir tightened to 0700")

        pre = root / "pre-existing"
        pre.mkdir()
        pre.chmod(0o755)
        rc, _ = run(["register", "--label", "t-pre", "--table", str(pre / "t.json")], stdin = other + b"\n")
        ok((rc == 0) and ((pre.stat().st_mode & 0o777) == 0o755), "pre-existing parent dir left alone")

        rc, _ = run(["register", "--label", "t-short", "--prefix", "6"], stdin = b"abc\n")
        ok(rc == 2, "prefix on a 3-byte secret -> rc 2")

        # MUT:fail-closed-io - dropping the regular-file gate in iter_files or
        # the usage_error wrapping in read_secret reds the assertions below
        # (round-3 R8: these paths tracebacked with rc 1 = "hits", and a fifo
        # in a scanned tree hung the scan forever)
        rc, _ = run(["register", "--label", "t-3b"], stdin = b"abc\n")
        ok(rc == 2, "3-byte secret refused outright -> rc 2")

        rc, out = run(["register", "--label", "t-d1", "--from-file", str(root)])
        ok(rc == 2, "from-file on a directory -> rc 2")

        rc, out = run(["register", "--label", "t-d2", "--from-file", str(root / "absent-sec.txt")])
        ok(rc == 2, "from-file missing -> rc 2")

        secpipe = root / "secpipe"
        os.mkfifo(secpipe)
        rc, out = run(["register", "--label", "t-d3", "--from-file", str(secpipe)])
        ok(rc == 2, "from-file on a fifo -> rc 2")

        rc, out = run(["scan", str(clean), "--exclude", "["])
        ok(rc == 2, "bad --exclude regex -> rc 2")

        run(["register", "--label", "t-fifo"], stdin = b"fifoTreeLeak77\n")
        fifo_dir = root / "tree"
        fifo_dir.mkdir()
        (fifo_dir / "real.txt").write_text("secret fifoTreeLeak77 here\n")
        os.mkfifo(fifo_dir / "pipe")
        rc, out = run(["scan", str(fifo_dir)])
        ok((rc == 1) and ("t-fifo" in out), f"fifo in tree skipped, leak still found (rc={rc})")

        # MUT:prefix-branch - dropping the prefix-matching loop in scan_files
        # reds the "registered prefix leak" and "same shared prefix" assertions below
        prefix_leak = root / "prefix.txt"
        prefix_leak.write_text("the log only shows probeToken then truncates\n")
        rc, out = run(["scan", str(prefix_leak)])
        ok(rc == 1, "registered prefix leak -> rc 1 (table A)")

        mutated = root / "mutated.txt"
        mutated.write_text("probeTokenAlphA9\n")
        rc, _ = run(["scan", str(mutated)], table = table_b)
        ok(rc == 0, "mutated value without a prefix registration -> no false positive")

        shared_prefix = root / "shared-prefix.txt"
        shared_prefix.write_text("probeTokenAlphaX\n")
        rc, _ = run(["scan", str(shared_prefix)], table = table_b)
        ok(rc == 0, "shared prefix without a registration -> not flagged")

        rc, _ = run(["scan", str(shared_prefix)], table = table_a)
        ok(rc == 1, "same shared prefix with --prefix 10 registered -> flagged (opt-in cost)")

        rc, out = run(["list"], table = table_a)
        ok((rc == 0) and ("t-root" in out), "list shows the label")
        ok(secret.decode() not in out, "list never shows a value")

        world = root / "world.json"
        world.write_text(table_a.read_text())
        os.chmod(world, 0o644)
        rc, out = run(["scan", str(clean), "--table", str(world)])
        ok(rc == 3, "world-readable table -> rc 3 (fail-closed)")
        rc, _ = run(["scan", str(clean), "--table", str(world), "--allow-insecure-table"])
        ok(rc == 0, "explicit override allows a loose table")

        missing = root / "nope.json"
        rc, out = run(["scan", str(clean), "--table", str(missing)])
        ok(rc == 3, "missing table -> rc 3")
        ok("register" in out, "missing-table error tells you how to fix it")

        rc, _ = run(["register", "--label", "t-root"], stdin = secret)
        ok(rc == 2, "duplicate label -> rc 2")

        rc, out = run(["remove", "--label", "t-root"])
        ok((rc == 0) and ("removed" in out), "remove works")

    failed = [label for passed, label in checks if not passed]

    for passed, label in checks:
        print(f"[{'ok' if passed else 'FAIL'}] {label}")

    print(f"\nsecret-leak-scan selftest: {len(checks) - len(failed)}/{len(checks)} passed")
    return 0 if not failed else 1

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if argv and (argv[0] == "--selftest"):
        return selftest()

    if argv and (argv[0] in {"--version", "-V"}):
        print(f"secret-leak-scan v{VERSION}")
        return 0

    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        return args.func(args)
    except usage_error as exc:
        print(f"secret-leak-scan: {exc}", file = sys.stderr)
        return 2
    except table_error as exc:
        print(f"secret-leak-scan: {exc}", file = sys.stderr)
        return 3

if __name__ == "__main__":
    sys.exit(main())
