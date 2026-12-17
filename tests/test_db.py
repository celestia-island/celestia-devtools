"""Tests for the `db` facility (env/db.py) — two backends, one surface.

The three layers mirror the module seams:

* name/sidecar layout — validation, per-backend/per-name sidecars, iteration;
* turso — `start` seeds and records a file, `stop` forgets it, `status`
  reports the file the sidecar names (and only when it exists);
* pg — the embedded-cluster path is stubbed at the `subprocess`/bin-discovery
  seams, so what is pinned here is the contract (password file mode, the URL
  printed with its password, the port handed to `pg_ctl`).

Nothing here spawns a real server; the real-process behaviour is covered by
`celestia-devtools db pg start` itself and by the e2e suites.
"""

from __future__ import annotations
import json
import os
from pathlib import Path
import pytest
from celestia_devtools.env import db

@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_data_dir", lambda: tmp_path)
    return tmp_path

# ── name & sidecar layout ────────────────────────────────────────────

def test_sidecar_layout_default_and_named(data_dir):
    assert db._sidecar_path("turso") == (data_dir / "turso-instance.json")
    assert (db._sidecar_path("turso", "default") == (data_dir / "turso-instance.json"))
    assert (db._sidecar_path("turso", "arona") == (data_dir / "turso-instance-arona.json"))
    assert (db._sidecar_path("pg", "arona") == (data_dir / "pg-instance-arona.json"))

@pytest.mark.parametrize("bad", ["", "Arona", "a b", "a/b", "-x", "x" * 33, "a_b"])
def test_name_validation_rejects_unsafe(bad):
    with pytest.raises(SystemExit):
        db._validate_name(bad)

@pytest.mark.parametrize("good", ["a", "arona", "neo-scepter", "n0", "a" * 32])
def test_name_validation_accepts_safe(good):
    assert db._validate_name(good) == good

def test_iter_sidecar_names_is_per_backend(data_dir):
    db._write_sidecar({"pid": 1}, "turso", "arona")
    db._write_sidecar({"pid": 2}, "turso", "scepter")
    db._write_sidecar({"pid": 3}, "turso")
    db._write_sidecar({"pid": 4}, "pg", "other")
    assert db._iter_sidecar_names("turso") == ["arona", "default", "scepter"]
    assert db._iter_sidecar_names("pg") == ["other"]

# ── turso ────────────────────────────────────────────────────────────

def test_turso_start_seeds_a_file_and_prints_a_file_url(data_dir, capsys):
    assert db.turso_start(name = "neo") == 0
    url = capsys.readouterr().out.strip().splitlines()[-1]
    assert url.startswith("file:")
    sc = db._read_sidecar("turso", "neo")
    assert sc["url"] == url
    assert Path(sc["path"]).exists()

def test_turso_start_is_idempotent_until_forced(data_dir, capsys):
    assert db.turso_start(name = "neo") == 0
    first = capsys.readouterr().out.strip().splitlines()[-1]
    assert db.turso_start(name = "neo") == 0
    second = capsys.readouterr().out.strip().splitlines()[-1]
    assert first == second
    assert db.turso_start(name = "neo", force = True) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == first

def test_turso_start_persist_dir_is_honoured(data_dir, tmp_path, capsys):
    target = tmp_path / "elsewhere"
    assert db.turso_start(persist = str(target), name = "neo") == 0
    sc = db._read_sidecar("turso", "neo")
    assert Path(sc["path"]) == (target / "neo.db").resolve()

def test_turso_stop_clears_only_its_own_sidecar(data_dir):
    db._write_sidecar({"url": "file:/a"}, "turso", "arona")
    db._write_sidecar({"url": "file:/b"}, "turso", "scepter")
    assert db.turso_stop(name = "arona") == 0
    assert db._read_sidecar("turso", "arona") == {}
    assert db._read_sidecar("turso", "scepter") == {"url": "file:/b"}

def test_turso_stop_all_sweeps_every_instance(data_dir):
    db._write_sidecar({"url": "file:/a"}, "turso", "arona")
    db._write_sidecar({"url": "file:/b"}, "turso", "scepter")
    db._write_sidecar({"url": "file:/c"}, "turso")
    assert db.turso_stop(all_ = True) == 0
    assert db._iter_sidecar_names("turso") == []

def test_turso_status_reports_only_existing_files(data_dir, capsys):
    good = data_dir / "live.db"
    good.write_text("")
    db._write_sidecar({"path": str(good), "url": f"file:{good}"}, "turso", "live")
    db._write_sidecar({"path": str(data_dir / "gone.db"), "url": "file:/gone"}, "turso", "gone")
    assert db.turso_status(all_ = True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [i["name"] for i in payload["instances"]] == ["live"]
    assert db.turso_status(name = "gone") == 1
    assert json.loads(capsys.readouterr().out) == {"running": False}

# ── pg ───────────────────────────────────────────────────────────────

def test_pg_start_prints_a_url_carrying_the_password(data_dir, tmp_path, monkeypatch, capsys):
    bin_dir = tmp_path / "pgbin"
    bin_dir.mkdir()

    for tool in ("initdb", "pg_ctl"):
        (bin_dir / tool).write_text("")

    monkeypatch.setattr(db, "_pg_bin_dir", lambda: bin_dir)
    monkeypatch.setattr(db, "_pg_vector_available", lambda _b: False)
    calls = []

    class _done:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))

        if cmd[0].endswith("initdb"):
            i = cmd.index("-D")
            cluster = Path(cmd[i + 1])
            cluster.mkdir(parents = True, exist_ok = True)
            (cluster / "postgresql.conf").write_text("# initdb defaults\n")

        return _done()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    monkeypatch.setattr(db, "_free_port", lambda: 15432)
    assert db.pg_start(name = "neo", persist = str(tmp_path / "pg")) == 0
    printed = capsys.readouterr().out.strip().splitlines()[-1]
    sc = db._read_sidecar("pg", "neo")
    assert printed == sc["url"]
    assert printed.startswith("postgresql://postgres:")
    assert "@127.0.0.1:15432/postgres" in printed
    password = printed.split("postgresql://postgres:", 1)[1].split("@", 1)[0]
    pw_path = Path(sc["password_path"])
    assert pw_path.read_text() == password
    assert (pw_path.stat().st_mode & 0o777) == 0o600
    # the port must reach postmaster through pg_ctl -o, not a stale config
    pg_ctl = [c for c, _ in calls if c[0].endswith("pg_ctl")][-1]
    assert "15432" in pg_ctl[pg_ctl.index("-o") + 1]

def test_pg_stop_uses_pg_ctl_on_the_recorded_datadir(data_dir, tmp_path, monkeypatch):
    bin_dir = tmp_path / "pgbin"
    bin_dir.mkdir()
    (bin_dir / "pg_ctl").write_text("")
    data = tmp_path / "pgdata"
    data.mkdir()
    db._write_sidecar({"path": str(data)}, "pg", "neo")
    seen = []

    class _done:
        returncode = 0

    monkeypatch.setattr(db, "_pg_bin_dir", lambda: bin_dir)
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: (seen.append(cmd) or _done()))
    assert db.pg_stop(name = "neo") == 0
    assert seen and (seen[0][1:3] == ["-D", str(data)])
    assert db._read_sidecar("pg", "neo") == {}

# ── CLI wiring ───────────────────────────────────────────────────────

def test_parser_exposes_both_backends():
    parser = db._build_parser()

    for backend in db.BACKENDS:
        args = parser.parse_args([backend, "status"])
        assert args.backend == backend
        assert args.verb == "status"

def test_cli_returns_status_exit_code(data_dir, monkeypatch):
    monkeypatch.setattr(db.sys, "argv", ["db", "turso", "status"])
    assert db.main() == 1
