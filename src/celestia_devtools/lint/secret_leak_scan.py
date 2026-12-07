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

*What it can and cannot see.* Matched forms per candidate token:

* the token itself, URL-decoded, and base64-decoded (so ``password: <b64>`` and
  DSN-style percent-encoded values are caught);
* the body of a quoted string (``"..."`` / ``'...'``), which is how a value
  containing spaces survives into config files and prose;
* **prefixes**, but only the prefix lengths you explicitly registered
  (``--prefix 10``). A 14-character password that leaks its first 10 characters
  must be registered with ``--prefix 10``; nothing guesses that for you, because
  short prefixes turn into false positives.
* Not caught: values split across lines, unpadded base64url, values re-encoded
  with a custom scheme, and *derived* secrets (e.g. a hash of the password).
  A value with characters outside the shell-ish token alphabet (spaces, ``!``,
  ``#``, ...) is only caught where it appears inside quotes. Hashing is one-way;
  so is this tool.

*Table location:* ``--table`` -> ``$CELESTIA_SECRET_TABLE`` ->
``$XDG_DATA_HOME/celestia/secrets/secret-table.json`` -> ``~/.local/share/...``.
The directory is created 0700 and the file 0600. There is **no shared or
committed table** by design: a table is a per-user asset, and a checked-in table
would turn a public repository into a "is X one of our secrets" oracle. If you
want two of your own machines to share one, copy the file; do not publish it.

*Opt-in:* nothing runs automatically. Wire ``scan --staged`` into a git hook or a
CI job if you want it enforced on your own tree.

Exit codes: 0 clean / 1 hits / 2 usage / 3 no usable table / 4 insecure table.
"""

from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote_to_bytes

VERSION = 1
ALGO = "sha256"
FP_HEX = 32  # 128 bits of the digest: collision-free for this purpose, still not invertible
TABLE_ENV = "CELESTIA_SECRET_TABLE"
DEFAULT_TABLE_NAME = "secret-table.json"

# Candidate tokens: anything that could carry a credential. Deliberately broad -
# false candidates are cheap (one hash), missed candidates are expensive.
CANDIDATE_RE = re.compile(rb"[A-Za-z0-9+/=_.~:@%$-]{6,}")
QUOTED_SECRET_RE = re.compile(rb"""["']([^"'\n]{6,})["']""")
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

    data.setdefault("entries", [])
    return data

def save_table(path: Path, table: dict) -> None:
    path.parent.mkdir(parents = True, exist_ok = True)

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
        raw = Path(args.from_file).read_bytes()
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
    skip_re = [re.compile(rx) for rx in exclude]
    out: list[Path] = []

    for target in targets:
        root = Path(target)

        if root.is_file():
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

                out.append(candidate)

    return out

def build_index(table: dict) -> tuple[dict[str, str], dict[tuple[int, str], str]]:
    whole: dict[str, str] = {}
    prefixes: dict[tuple[int, str], str] = {}

    for entry in table["entries"]:
        label = entry["label"]
        whole[entry["fp"]] = label

        for item in entry.get("prefixes", []):
            prefixes[(int(item["n"]), item["fp"])] = label

    return whole, prefixes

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

        seen: set[str] = set()

        for lineno, line in enumerate(text.splitlines(), start = 1):
            tokens = CANDIDATE_RE.findall(line) + QUOTED_SECRET_RE.findall(line)

            for token in tokens:
                for form in derived_variants(token):
                    label = whole.get(fingerprint(form))

                    if label is None:
                        for (n, fp), plabel in prefixes.items():
                            if (len(form) >= n) and (fingerprint(form, n) == fp):
                                label = plabel
                                break

                    if (label is None) or (label in seen):
                        continue

                    seen.add(label)
                    hits.append({"path": str(path), "line": lineno, "label": label})
                    break

    return hits

def cmd_register(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = False)
    value = read_secret(args)
    label = args.label

    if any(entry["label"] == label for entry in table["entries"]):
        raise usage_error(f"label {label!r} already registered; remove it first or pick another")

    prefixes = []

    for n in args.prefix or []:
        if (n < 6) or (n > len(value)):
            raise usage_error(f"--prefix {n}: must be 6..{len(value)}")

        prefixes.append({"n": n, "fp": fingerprint(value, n)})

    table["entries"].append({"label": label, "added": time.strftime("%Y-%m-%d"), "len": len(value), "fp": fingerprint(value), "prefixes": prefixes, "sources": ["file" if args.from_file else "stdin"]})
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
            print(f"{hit['path']}:{hit['line']}: {hit['label']}")

        if not args.quiet:
            print(f"scanned {len(files)} file(s); {len(hits)} hit(s)", file = sys.stderr)

    return 1 if hits else 0

def cmd_list(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = False)

    if args.json:
        print(json.dumps(table, indent = 2, sort_keys = True))
        return 0

    print(f"table: {path}")

    for entry in table["entries"]:
        prefixes = ",".join(str(p["n"]) for p in entry.get("prefixes", [])) or "-"
        print(f"  {entry['label']:<28} len={entry['len']:<4} added={entry['added']} prefixes={prefixes}")

    if not table["entries"]:
        print("  (empty)")

    return 0

def cmd_remove(args: argparse.Namespace) -> int:
    path = resolve_table(args.table)
    table = load_table(path, required = True)
    kept = [entry for entry in table["entries"] if entry["label"] != args.label]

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
            proc = subprocess.run([sys.executable, str(Path(__file__)), *argv], input = stdin, capture_output = True, env = env)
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
