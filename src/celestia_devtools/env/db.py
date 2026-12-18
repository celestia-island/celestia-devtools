#!/usr/bin/env python3
"""Shared temporary-database lifecycles for the celestia ecosystem.

Two backends, one CLI surface (``celestia-devtools db <backend> <verb>``):

* ``turso`` — a Turso database file (in-process Rust engine; the file is
  SQLite-format). No process is spawned at all: opening a local file IS the
  database, so ``start`` only seeds the file, records the sidecar, and
  prints its URI. The family uses it the PostgreSQL way (ledger R9): the
  SQL written against it is the surface both engines share, never the
  SQLite dialect.
* ``pg`` — a real PostgreSQL server, embedded (``initdb`` + ``pg_ctl`` on a
  free loopback port, with pgvector) or external (an existing server). This
  is the lane for everything Turso cannot host: ``pg_advisory_lock``-gated
  migrations, pgvector columns, plpgsql triggers, ``pg_terminate_backend``.

Why two backends rather than one: the PGlite bridge these both replaced was
a WASM PostgreSQL behind a Node WebSocket -- single-session (every DB test
needed ``--test-threads=1``), unable to take a migration advisory lock, and
prone to corrupting its PG wire protocol on pipe output. Turso has none of
those defects, and the family's ORM targets PostgreSQL; so the split is by
what the engine can host, not by dialect: Turso's lane is the
throwaway-database workload that needs no server-side PostgreSQL feature,
and anything that does (advisory locks, pgvector, plpgsql) keeps a real
server. (celestia-integration's ``embedded_pg.py`` is the same shape for its
own lanes.)

Usage::

    celestia-devtools db turso start [--persist DIR] [--name NAME]
    celestia-devtools db turso stop  [--name NAME | --all]
    celestia-devtools db turso status [--name NAME | --all]
    celestia-devtools db pg start [--port N] [--persist DIR] [--name NAME]
    celestia-devtools db pg stop  [--name NAME | --all]
    celestia-devtools db pg status [--name NAME | --all]

``start`` prints exactly one URL on the LAST line of stdout and nothing else;
diagnostics go to stderr via the logger, never to stdout. That is the whole
contract consumers may rely on: take the last stdout line, and treat anything
that does not start with the expected scheme as a refused start rather than
as a DSN.
"""

from __future__ import annotations
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from celestia_devtools.core import logger as _logger
from celestia_devtools.core import envelope

DEFAULT_INSTANCE = "default"
# Instance names become sidecar filename suffixes.
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# Backends exposed as `db <backend> <verb>`.
BACKENDS = ("turso", "pg")

class _corrupt_sidecar(RuntimeError):
    """A sidecar exists but cannot be trusted (unreadable or malformed)."""

def _log(level: str, msg: str) -> None:
    # Route through the shared logger, but always onto stderr: stdout carries
    # exactly one URL (start) or one JSON document (status).
    if getattr(_logger._default, "stream", None) is not sys.stderr:
        _logger._default.configure(stream = sys.stderr)

    getattr(_logger, level, _logger.info)(msg)

def _validate_name(name: str) -> str:
    if not _NAME_RE.match(name):
        raise SystemExit(f"invalid instance name {name!r}: expected [a-z0-9][a-z0-9-]* (max 32)")

    return name

def _data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")

    d = Path(base) / "celestia" / "db"
    d.mkdir(parents = True, exist_ok = True)
    return d

def _sidecar_path(backend: str, name: str = DEFAULT_INSTANCE) -> Path:
    # Layout: <data_dir>/<backend>-instance.json (default) or
    # <data_dir>/<backend>-instance-<name>.json.
    suffix = "" if name == DEFAULT_INSTANCE else f"-{name}"
    return _data_dir() / f"{backend}-instance{suffix}.json"

def _iter_sidecar_names(backend: str) -> list[str]:
    prefix = f"{backend}-instance"
    names: list[str] = []

    for p in _data_dir().glob(f"{prefix}*.json"):
        stem = p.stem[len(prefix):]

        if stem == "":
            names.append(DEFAULT_INSTANCE)
        elif stem.startswith("-"):
            names.append(stem[1:])

    return sorted(set(names))

def _read_sidecar(backend: str, name: str = DEFAULT_INSTANCE) -> dict:
    """Read one sidecar. A missing file is empty; an unreadable one raises.

    The distinction matters: `stop` and `status` act on what they read, and
    treating a corrupt sidecar as "no instance recorded" would make stop
    report success while a postmaster keeps running.
    """
    path = _sidecar_path(backend, name)

    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise _corrupt_sidecar(f"sidecar {path} is unreadable: {e}") from e

    try:
        data = json.loads(text)
    except ValueError as e:
        raise _corrupt_sidecar(f"sidecar {path} is not valid JSON: {e}; remove the file to clear the record") from e

    if not isinstance(data, dict):
        raise _corrupt_sidecar(f"sidecar {path} is not a JSON object")

    return data

def _sidecar_or_exit(backend: str, name: str = DEFAULT_INSTANCE) -> dict:
    """Read a sidecar, turning a corrupt one into a clean non-zero exit.

    Every verb calls this instead of the raw reader so one unreadable file
    cannot be mistaken for "nothing recorded" by a command whose whole job is
    to act on what is recorded.
    """

    try:
        return _read_sidecar(backend, name)
    except _corrupt_sidecar as e:
        _log("error", str(e))
        raise SystemExit(1) from e

def _write_sidecar(data: dict, backend: str, name: str = DEFAULT_INSTANCE) -> bool:
    # 0600: a sidecar names a password file (pg) or a database path (turso),
    # so it is credential-adjacent state, not a world-readable status file.
    # False = the record did not land; callers that just started something
    # must treat that as a failure, not a warning.
    path = _sidecar_path(backend, name)

    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(data))
    except OSError as e:
        _log("error", f"could not write sidecar: {e}")
        return False

    return True

def _clear_sidecar(backend: str, name: str = DEFAULT_INSTANCE) -> None:
    try:
        _sidecar_path(backend, name).unlink(missing_ok = True)
    except OSError as e:
        _log("warn", f"could not remove sidecar: {e}")

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

# ── turso ────────────────────────────────────────────────────────────
# A Turso database is a single file opened by the consuming process; there
# is no server to start. `start` therefore only allocates the path, makes
# sure the file exists (a zero-byte file is a valid empty database), records
# the sidecar, and prints the `file:` URI so callers have one URL to parse.
def _turso_url(path: Path) -> str:
    return f"file:{path}"

def turso_start(persist: str | None = None, force: bool = False, name: str = DEFAULT_INSTANCE) -> int:
    _validate_name(name)
    sc = _sidecar_or_exit("turso", name)

    recorded_path = sc.get("path") or ""
    recorded_url = sc.get("url") or ""

    if recorded_path and recorded_url and (not force) and Path(recorded_path).exists():
        _log("info", f"Turso[{name}] already recorded -> {recorded_url}")
        print(recorded_url)
        return 0

    # A recorded database that moved (or a --force restart) stays where it was
    # recorded, like pg: a different directory would orphan the old file.
    recorded_base = str(Path(recorded_path).parent) if recorded_path and Path(recorded_path).parent.exists() else None

    if recorded_base and persist and (Path(persist).resolve() != Path(recorded_base).resolve()):
        _log("warn", f"Turso[{name}] was recorded under {recorded_base}; moving the record to {persist} (the old file is left in place)")

    base = Path(persist or recorded_base) if (persist or recorded_base) else (_data_dir() / "turso")
    base.mkdir(parents = True, exist_ok = True)
    path = (base / f"{name}.db").resolve()

    if not path.exists():
        path.touch()

    url = _turso_url(path)

    if not _write_sidecar({"pid": 0, "path": str(path), "url": url, "name": name, "started_at": time.time()}, "turso", name):
        return 1

    _log("info", f"✓ Turso[{name}] ready → {url}")
    print(url)
    return 0

def _turso_stop_one(name: str) -> bool:
    # No process owns a Turso file; "stopping" an instance is forgetting its
    # sidecar. The database file itself is left in place so a restart resumes.
    sc = _sidecar_or_exit("turso", name)
    _clear_sidecar("turso", name)
    return bool(sc)

def turso_stop(name: str = DEFAULT_INSTANCE, all_: bool = False) -> int:
    if all_:
        names = _iter_sidecar_names("turso")

        if not names:
            _log("info", "no recorded Turso instances.")
            return 0

        stopped = [n for n in names if _turso_stop_one(n)]
        _log("info", f"✓ cleared {len(stopped)}/{len(names)} Turso instance(s): {', '.join(stopped) or 'none'}")
        return 0

    _validate_name(name)
    _turso_stop_one(name)
    _log("info", f"✓ Turso[{name}] cleared.")
    return 0

def turso_status(name: str = DEFAULT_INSTANCE, all_: bool = False) -> int:
    if all_:
        live = []

        for n in _iter_sidecar_names("turso"):
            sc = _sidecar_or_exit("turso", n)

            if sc and Path(sc.get("path", "")).exists():
                live.append({"name": n, **{k: v for k, v in sc.items() if k != "name"}})

        envelope.emit({"running": bool(live), "instances": live})
        return 0 if live else 1

    _validate_name(name)
    sc = _sidecar_or_exit("turso", name)
    alive = bool(sc) and Path(sc.get("path", "")).exists()

    if alive:
        envelope.emit({"running": True, **sc})
        return 0

    envelope.emit({"running": False}, indent = None)
    return 1

# ── pg ───────────────────────────────────────────────────────────────
# An embedded real PostgreSQL server: initdb a cluster under the data dir,
# start it on a free loopback port with a random password, and tear it down
# on `stop`. pgvector is installed when the server ships the extension files;
# the extension itself is created by the caller (CREATE EXTENSION vector).
def _pg_bin_dir() -> Path | None:
    pg_config = shutil.which("pg_config")
    candidates: list[Path] = []

    if pg_config:
        bindir = Path(pg_config).resolve().parent

        if (bindir / "initdb").exists() and (bindir / "pg_ctl").exists():
            candidates.append(bindir)

    lib = Path("/usr/lib/postgresql")

    if lib.is_dir():
        def ver_key(p: Path) -> tuple:
            nums = re.findall(r"\d+", p.name)
            return tuple(int(n) for n in nums) or (0,)

        for ver in sorted(lib.iterdir(), key = ver_key, reverse = True):
            bindir = ver / "bin"

            if (bindir / "initdb").exists() and (bindir / "pg_ctl").exists():
                candidates.append(bindir)
                break

    return candidates[0] if candidates else None

def _pg_vector_available(bin_dir: Path) -> bool:
    sharedir: Path | None = None
    pg_config = bin_dir / "pg_config"

    if pg_config.exists():
        try:
            res = subprocess.run([str(pg_config), "--sharedir"], capture_output = True, text = True, timeout = 10)

            if res.returncode == 0:
                sharedir = Path(res.stdout.strip())
        except (OSError, subprocess.SubprocessError):
            sharedir = None

    if sharedir is None:
        for cand in (bin_dir.parent / "share", Path("/usr/share/postgresql") / bin_dir.parent.name):
            if (cand / "extension").is_dir():
                sharedir = cand
                break

    return (sharedir is not None) and (sharedir / "extension" / "vector.control").exists()

def _pg_password_of(sidecar: dict) -> str:
    path = sidecar.get("password_path") or ""

    if not path:
        return ""

    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""

def _usable_port(value) -> bool:
    # bool is an int subclass; True must never pass as port 1.
    return isinstance(value, int) and (not isinstance(value, bool)) and (0 < value < 65536)

def _pg_url(sidecar: dict, password: str) -> str:
    host = sidecar.get("host") or "127.0.0.1"
    port = sidecar.get("port") or 0

    if not _usable_port(port):
        # A record without a usable port cannot yield a connectable URL; the
        # caller treats this like any other bad record instead of printing
        # ":0" and letting the consumer fail far away from the cause.
        raise ValueError(f"sidecar has no usable port: {port!r}")

    return f"postgresql://postgres:{password}@{host}:{port}/postgres"

def _pg_alive(sidecar: dict) -> bool:
    """Is the recorded cluster actually accepting connections?

    A sidecar names a data directory; a data directory outlives a crashed or
    stopped postmaster, so existence alone answers the wrong question (the
    PGlite facility made the same distinction with a pid probe). `pg_ctl
    status` exits 0 only for a live server.
    """
    data = sidecar.get("path") or ""
    bin_dir = _pg_bin_dir()

    if (not data) or (not Path(data).exists()) or (bin_dir is None):
        return False

    res = subprocess.run([str(bin_dir / "pg_ctl"), "-D", data, "status"], capture_output = True, text = True)
    return res.returncode == 0

def _pg_start_embedded(name: str, persist: str | None, port: int, require_pgvector: bool = False) -> int:
    bin_dir = _pg_bin_dir()

    if bin_dir is None:
        _log("error", "no PostgreSQL server binaries found (need initdb + pg_ctl; apt install postgresql)")
        return 1

    if not _pg_vector_available(bin_dir):
        # Plenty of databases never declare a vector column, so absence is a
        # warning by default. A consumer whose schema does (and says so with
        # --require-pgvector) would otherwise only learn it at CREATE EXTENSION
        # time, as a migration error pointing away from this server -- or, behind
        # a service that migrates at boot, as an opaque readiness timeout.
        if require_pgvector:
            _log("error", f"pgvector is required but not installed for the PostgreSQL under {bin_dir} (apt install postgresql-<ver>-pgvector)")
            return 1

        _log("warn", "pgvector is not installed for this PostgreSQL; CREATE EXTENSION vector will fail (apt install postgresql-<ver>-pgvector)")

    base = Path(persist) if persist else (_data_dir() / "pg")
    base.mkdir(parents = True, exist_ok = True)
    data = (base / f"pgdata-{name}").resolve()
    log_path = (base / f"pg-{name}.log").resolve()
    sock_dir = (base / f"pgsock-{name}").resolve()
    sock_dir.mkdir(parents = True, exist_ok = True)
    password_path = (base / f"pg-{name}.pw").resolve()
    password = password_path.read_text().strip() if password_path.exists() else ""
    fresh = not (data / "PG_VERSION").exists()

    # A cluster whose password file is gone or empty cannot be served: nobody
    # could connect, and starting it would leave a live postmaster with no
    # usable credential and (since the caller reports failure) no record. Say
    # so BEFORE touching the postmaster.
    if not fresh and not password:
        _log("error", f"the password file for the existing cluster is missing or empty: {password_path} (restore it, or remove {data} to start a fresh cluster)")
        return 1

    if fresh:
        if data.exists():
            # Only an initdb leftover (no PG_VERSION and nothing but initdb's
            # own scaffolding) is cleared; a directory with anything else in
            # it is the operator's and must be removed by hand.
            scaffolding_dirs = {'base', 'global', 'pg_wal', 'pg_xact', 'pg_multixact', 'pg_subtrans', 'pg_tblspc', 'pg_stat', 'pg_stat_tmp', 'pg_commit_ts', 'pg_dynshmem', 'pg_replslot', 'pg_snapshots', 'pg_twophase', 'pg_logical', 'pg_notify', 'pg_serial'}
            scaffolding_files = {"postgresql.conf", "postgresql.auto.conf", "pg_hba.conf", "pg_ident.conf"}
            leftovers = []

            for entry in data.iterdir():
                if (entry.name in scaffolding_dirs) and entry.is_dir():
                    continue

                if (entry.name in scaffolding_files) and entry.is_file():
                    continue

                leftovers.append(entry.name)

            if leftovers:
                _log("error", f"refusing to replace {data}: it holds {sorted(leftovers)[:5]} and no complete cluster; remove it by hand to start fresh")
                return 1

            shutil.rmtree(data)

        password = os.urandom(24).hex()
        fd = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

        with os.fdopen(fd, "w") as fh:
            fh.write(password)

        initdb = subprocess.run([str(bin_dir / "initdb"), "-D", str(data), "-U", "postgres", "-A", "scram-sha-256", "--pwfile=/dev/stdin", "-E", "UTF8"], input = password + "\n", capture_output = True, text = True)

        if initdb.returncode != 0:
            _log("error", f"initdb failed: {initdb.stderr.strip()[-400:]}")
            return 1

        conf = ["\n# --- embedded pg (celestia-devtools db) ---\n", "listen_addresses = '127.0.0.1'\n", f"unix_socket_directories = '{sock_dir}'\n"]

        with (data / "postgresql.conf").open("a") as fh:
            fh.write("".join(conf))

    # The port is passed on the command line so a reused cluster (whose
    # postgresql.conf may carry a stale port) always lands on the requested
    # one; `-w` waits for the postmaster to accept connections.
    started = subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(data), "-l", str(log_path), "-w", "-t", "30", "-o", f"-p {port} -k {sock_dir} -h 127.0.0.1", "start"], capture_output = True, text = True)

    if started.returncode != 0:
        _log("error", f"pg_ctl start failed: {started.stderr.strip()[-400:]}")
        return 1

    # The sidecar deliberately carries NO DSN: the password lives in its 0600
    # file and the URL is rebuilt on demand. A sidecar that carried the DSN
    # would leak it twice over -- through status output and through every
    # backup of the state directory.
    sidecar = {"pid": 0, "path": str(data), "password_path": str(password_path), "host": "127.0.0.1", "port": port, "data_dir": str(data), "name": name, "started_at": time.time()}

    if not _write_sidecar(sidecar, "pg", name):
        # A running postmaster nobody can find again is worse than a stopped
        # one: roll it back so the state is exactly "nothing is running".
        subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(data), "-m", "fast", "-w", "stop"], capture_output = True, text = True)
        _log("error", f"the cluster started but its record could not be written; it was stopped again (data kept at {data})")
        return 1

    _log("info", f"PG[{name}] ready -> postgresql://postgres@127.0.0.1:{port}/postgres  (data {data})")
    print(_pg_url(sidecar, password))
    return 0

def _pg_stop_one(name: str, keep_record: bool = False) -> bool:
    """Stop the recorded cluster. True = nothing is left to manage.

    Success covers four cases: no record at all (idempotent), a record whose
    data directory is gone (stale, cleared), a record whose postmaster is
    already down (cleared silently), and a postmaster pg_ctl stopped
    (record cleared). A record we cannot act on -- data present but no
    PostgreSQL binaries to ask -- and a pg_ctl that refused both keep their
    record and report False: the operator must not read "stopped" while a
    postmaster may still be running. With keep_record the record survives
    even on success: pg_start uses it so a failed restart does not lose the
    data directory and port."""
    sc = _sidecar_or_exit("pg", name)

    if not sc:
        return True

    data = sc.get("path") or ""
    data_present = bool(data) and Path(data).exists()
    bin_dir = _pg_bin_dir()

    if data_present and (bin_dir is None):
        _log("error", f"cannot tell whether the cluster at {data} is running (no PostgreSQL binaries found); the record is kept")
        return False

    if _pg_alive(sc):
        # -m fast lets the postmaster drain and exit; -w waits for it. The
        # return code is the answer to "did it stop".
        stopped = subprocess.run([str(bin_dir / "pg_ctl"), "-D", data, "-m", "fast", "-w", "-t", "30", "stop"], capture_output = True, text = True)

        if stopped.returncode != 0:
            detail = stopped.stderr.strip() or stopped.stdout.strip() or f"exit code {stopped.returncode}, no output"
            _log("error", f"pg_ctl could not stop the cluster at {data} (-m fast -w -t 30): {detail[-300:]}")
            return False

    if not keep_record:
        _clear_sidecar("pg", name)

    return True

def pg_start(persist: str | None = None, force: bool = False, name: str = DEFAULT_INSTANCE, port: int = 0, require_pgvector: bool = False) -> int:
    _validate_name(name)

    if port and (not _usable_port(port)):
        _log("error", f"--port must be 0 (keep the recorded port, else pick a free one) or 1..65535, got {port}")
        return 1

    # The pgvector requirement is checked BEFORE any reuse: a cluster that is
    # already running would otherwise sail past the check on the fast path
    # below and fail later, at CREATE EXTENSION time, with an error that
    # points at the migration instead of at this server. Two different
    # causes, two different fixes, so they are reported separately.
    if require_pgvector:
        bin_dir = _pg_bin_dir()

        if bin_dir is None:
            _log("error", "pgvector is required but no PostgreSQL server binaries were found (apt install postgresql)")
            return 1

        if not _pg_vector_available(bin_dir):
            _log("error", f"pgvector is required but not installed for the PostgreSQL under {bin_dir} (apt install postgresql-<ver>-pgvector)")
            return 1

    sc = _sidecar_or_exit("pg", name)
    # Where a recorded cluster lives. Both restart paths must honour it: a
    # cluster that was started with --persist elsewhere and later stopped (by
    # hand, by a reboot) must come back THERE, not silently under the managed
    # directory -- that would orphan the old data directory. Only a directory
    # that still exists counts; a vanished one falls back to the managed dir.
    recorded_base = None

    if sc.get("path") and Path(sc["path"]).exists():
        recorded_base = str(Path(sc["path"]).parent)

    sc_port = sc.get("port")

    if sc and not force:
        password = _pg_password_of(sc)
        alive = _pg_alive(sc)

        if not _usable_port(sc_port):
            # A record without a usable port cannot yield a connectable URL;
            # refuse here rather than let _pg_url raise a traceback later.
            _log("error", f"the record for PG[{name}] has no usable port ({sc_port!r}); repair or remove {_sidecar_path('pg', name)}")
            return 1

        if password and alive:
            if (port > 0) and (port != sc_port):
                _log("error", f"PG[{name}] is already running on port {sc_port}; --port {port} would need --force (which restarts it)")
                return 1

            _log("info", f"PG[{name}] already running -> postgresql://postgres@127.0.0.1:{sc_port}/postgres")
            print(_pg_url(sc, password))
            return 0

        # A recorded-but-dead cluster is the case that used to print a working-
        # looking DSN straight into a failed connection: say so and restart it
        # where it was. The record is kept until the restart succeeds, so a
        # failed restart still knows where the data and port were. A live
        # cluster is stopped with its record kept for the same reason.
        if not password:
            # A live postmaster with no usable credential is stopped with its
            # record kept, then refused: starting it would leave it running
            # with nobody able to log in. A dead one falls through to the
            # embedded start, which rebuilds a vanished data directory or
            # names the missing password file for a present one.
            if alive:
                _log("info", f"PG[{name}] is running without a usable password file ({sc.get('password_path')}); stopping it, the record is kept")

                if not _pg_stop_one(name, keep_record = True):
                    return 1

                _log("error", f"PG[{name}] has no usable password file; restore it or remove the record at {_sidecar_path('pg', name)}")
                return 1
        elif not alive:
            _log("info", f"PG[{name}] is recorded but not running; starting it where it was")
    elif sc:
        # --force means restart. A live cluster must be stopped first or
        # pg_ctl start refuses (postmaster.pid is still there). Its record
        # stays until the restart has succeeded.
        if not _pg_stop_one(name, keep_record = True):
            return 1

    if persist and recorded_base and (Path(persist).resolve() != Path(recorded_base).resolve()):
        _log("warn", f"PG[{name}] was recorded under {recorded_base}; restarting it under {persist} (the old data directory is left in place)")

    # A restart keeps the recorded port too: "ensure it is running" callers
    # must not be handed a different DSN every time.
    sc_port_ok = _usable_port(sc_port)
    chosen = port if port > 0 else ((sc_port if sc_port_ok else None) or _free_port())
    # The embedded start writes the new record itself on success; the old one
    # is only cleared when a restart has NOT replaced it.
    rc = _pg_start_embedded(name, persist or recorded_base, chosen, require_pgvector)

    return rc

def pg_stop(name: str = DEFAULT_INSTANCE, all_: bool = False) -> int:
    if all_:
        names = _iter_sidecar_names("pg")

        if not names:
            _log("info", "no recorded PG instances.")
            return 0

        failed = [n for n in names if not _pg_stop_one(n)]

        if failed:
            _log("error", f"could not stop {len(failed)}/{len(names)} PG instance(s): {', '.join(failed)} (records kept)")
            return 1

        _log("info", f"stopped {len(names)}/{len(names)} PG instance(s): {', '.join(names)}")
        return 0

    _validate_name(name)
    return 0 if _pg_stop_one(name) else 1

def pg_status(name: str = DEFAULT_INSTANCE, all_: bool = False) -> int:
    # The status document never carries a DSN: it is a machine channel and the
    # password belongs in its 0600 file. `running` answers "is a postmaster up"
    # rather than "does a sidecar exist".
    if all_:
        live = []

        for n in _iter_sidecar_names("pg"):
            sc = _sidecar_or_exit("pg", n)

            if sc and _pg_alive(sc):
                live.append({"name": n, **{k: v for k, v in sc.items() if k != "name"}})

        envelope.emit({"running": bool(live), "instances": live})
        return 0 if live else 1

    _validate_name(name)
    sc = _sidecar_or_exit("pg", name)

    if sc and _pg_alive(sc):
        envelope.emit({"running": True, **sc})
        return 0

    envelope.emit({"running": False}, indent = None)
    return 1

# ── CLI ──────────────────────────────────────────────────────────────

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog = "celestia-devtools db", description = "Shared temporary databases (turso file, embedded PostgreSQL) for the celestia ecosystem.")
    sub = p.add_subparsers(dest = "backend", required = True)

    for backend in BACKENDS:
        b = sub.add_parser(backend, help = f"{backend} backend")
        v = b.add_subparsers(dest = "verb", required = True)
        s = v.add_parser("start", help = "start (or seed) an instance")
        s.add_argument("--persist", default = None, help = "data directory (default: the recorded one, else managed)")
        s.add_argument("--force", action = "store_true", help = "rewrite the record (turso) / restart the cluster (pg)")
        s.add_argument("--name", default = DEFAULT_INSTANCE, help = "instance name (default: default)")

        if backend == "pg":
            s.add_argument("--port", type = int, default = 0, help = "0 = keep the recorded port, else pick a free one")
            s.add_argument("--require-pgvector", action = "store_true", help = "fail unless this server can host the vector extension")

        st = v.add_parser("stop", help = "stop an instance")
        st.add_argument("--name", default = DEFAULT_INSTANCE, help = "instance name to stop")
        st.add_argument("--all", dest = "all_", action = "store_true", help = "stop every recorded instance")
        q = v.add_parser("status", help = "show the recorded instance state")
        q.add_argument("--name", default = DEFAULT_INSTANCE, help = "instance name to query")
        q.add_argument("--all", dest = "all_", action = "store_true", help = "list every recorded instance")

    return p

def main() -> int:
    args = _build_parser().parse_args()

    if args.backend == "turso":
        if args.verb == "start":
            return turso_start(args.persist, args.force, args.name)

        if args.verb == "stop":
            return turso_stop(args.name, args.all_)

        return turso_status(args.name, args.all_)

    if args.verb == "start":
        return pg_start(args.persist, args.force, args.name, args.port, args.require_pgvector)

    if args.verb == "stop":
        return pg_stop(args.name, args.all_)

    return pg_status(args.name, args.all_)

if __name__ == "__main__":
    sys.exit(main())
