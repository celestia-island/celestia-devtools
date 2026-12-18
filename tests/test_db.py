"""Tests for the `db` facility (env/db.py) — two backends, one surface.

The three layers mirror the module seams:

* name/sidecar layout — validation, per-backend/per-name sidecars, iteration;
* turso — `start` seeds and records a file, `stop` forgets it, `status`
  reports the file the sidecar names (and only when it exists) — MUT:dv-turso-status-gone;
* pg — the embedded-cluster path is stubbed at the `subprocess`/bin-discovery
  seams, so what is pinned here is the contract (password file mode, the URL
  printed with its password, the port handed to `pg_ctl`).

Nothing here spawns a real server; the real-process behaviour is covered by
`celestia-devtools db pg start` itself and by the e2e suites.
"""

from __future__ import annotations
import json
import pathlib
from pathlib import Path
import pytest
from celestia_devtools.env import db

class _done_rc:
    returncode = 0
    stderr = ""
    stdout = ""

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
    # The DSN is printed for the consumer that starts the server; it is NOT
    # stored in the sidecar (status output and state backups must not carry it).
    assert "url" not in sc
    assert printed.startswith("postgresql://postgres:")
    assert "@127.0.0.1:15432/postgres" in printed
    password = printed.split("postgresql://postgres:", 1)[1].split("@", 1)[0]
    pw_path = Path(sc["password_path"])
    assert pw_path.read_text() == password
    assert (pw_path.stat().st_mode & 0o777) == 0o600
    # The sidecar is credential-adjacent (it names the password file), so it is
    # not world-readable either.
    assert (db._sidecar_path("pg", "neo").stat().st_mode & 0o777) == 0o600
    # The port must reach postmaster through pg_ctl -o, not a stale config.
    pg_ctl = [c for c, _ in calls if c[0].endswith("pg_ctl")][-1]
    assert "15432" in pg_ctl[pg_ctl.index("-o") + 1]
    # initdb must actually authenticate: a trust-auth cluster would accept any
    # connection without the password this test just pinned.
    initdb = [c for c, _ in calls if c[0].endswith("initdb")][-1]
    assert initdb[initdb.index("-A") + 1] == "scram-sha-256"
    assert "--pwfile=/dev/stdin" in initdb
    # And the password has to reach that flag's stdin.
    initdb_call = [k for c, k in calls if c[0].endswith("initdb")][-1]
    assert initdb_call["input"] == (password + "\n")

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

# ── pg status / reuse (the liveness seam) ────────────────────────────

def test_pg_status_reports_a_dead_cluster_as_not_running(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("secret")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "dead")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: False)
    assert db.pg_status(name = "dead") == 1
    assert json.loads(capsys.readouterr().out) == {"running": False}

def test_pg_status_lists_only_live_instances_and_never_a_dsn(data_dir, tmp_path, monkeypatch, capsys):
    for name in ("up", "down"):
        data = tmp_path / f"pgdata-{name}"
        data.mkdir()
        db._write_sidecar({"path": str(data), "password_path": str(tmp_path / "p.pw"), "port": 5000}, "pg", name)

    monkeypatch.setattr(db, "_pg_alive", lambda sc: sc["path"].endswith("pgdata-up"))
    assert db.pg_status(all_ = True) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [i["name"] for i in payload["instances"]] == ["up"]
    assert all("url" not in i for i in payload["instances"]), "status must not echo a DSN"

def test_pg_start_reports_a_stale_sidecar_and_rebuilds(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("old")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: False)
    monkeypatch.setattr(db, "_pg_stop_one", lambda name, keep_record = False: True)  # nothing alive to stop
    started = []
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (started.append((persist, port)) or 0))
    monkeypatch.setattr(db, "_free_port", lambda: 5001)
    assert db.pg_start(name = "neo") == 0
    # Restarted where it was, on the port it was recorded on -- not on a fresh one.
    assert started == [(str(tmp_path), 5000)]

def test_pg_start_reuses_a_live_cluster_and_prints_the_rebuilt_dsn(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("sekrit")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    assert db.pg_start(name = "neo") == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == ("postgresql://postgres:sekrit@127.0.0.1:5000/postgres")

def test_pg_start_refuses_a_live_cluster_whose_password_file_is_gone(data_dir, tmp_path, monkeypatch, capsys):
    # A live postmaster with no usable credential is stopped (record kept),
    # then refused: the embedded start would otherwise leave it running with
    # nobody able to log in and no record pointing at it.
    data = tmp_path / "pgdata"
    data.mkdir()
    db._write_sidecar({"path": str(data), "password_path": str(tmp_path / "gone.pw"), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    stops = []
    monkeypatch.setattr(db, "_pg_stop_one", lambda name, keep_record = False: (stops.append(keep_record) or True))
    started = []
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (started.append(name) or 0))
    assert db.pg_start(name = "neo") == 1
    assert stops == [True], "the live cluster is stopped with its record kept"
    assert started == [], "a cluster nobody can log into is never started"
    assert "no usable password" in capsys.readouterr().err
    assert db._read_sidecar("pg", "neo"), "the record survives so the data directory is not lost"

def test_turso_sidecar_missing_its_path_is_not_treated_as_a_live_instance(data_dir, monkeypatch, capsys):
    # Path("") is the cwd, so an emptied sidecar used to look present.
    db._write_sidecar({"url": "file:/somewhere.db"}, "turso", "neo")
    assert db.turso_start(name = "neo") == 0
    sc = db._read_sidecar("turso", "neo")
    assert sc["path"], "start must repair the sidecar rather than keep the broken one"

def test_turso_sidecar_is_0600(data_dir):
    assert db.turso_start(name = "neo") == 0
    assert (db._sidecar_path("turso", "neo").stat().st_mode & 0o777) == 0o600

def test_a_corrupt_sidecar_refuses_instead_of_masquerading_as_absent(data_dir, capsys):
    db._sidecar_path("turso", "bad").write_text("{not json")

    with pytest.raises(SystemExit) as exit_info:
        db.turso_status(all_ = True)

    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert "not valid JSON" in captured.err
    assert captured.out.strip() == "", "a refusal must not emit a status document"

def test_cli_main_routes_each_backend_verb(data_dir, monkeypatch):
    calls = []
    monkeypatch.setattr(db, "turso_start", lambda persist, force, name: (calls.append(("t-start", persist, force, name)) or 0))
    monkeypatch.setattr(db, "turso_stop", lambda name, all_: (calls.append(("t-stop", name, all_)) or 0))
    monkeypatch.setattr(db, "pg_start", lambda persist, force, name, port, require_pgvector: (calls.append(("p-start", persist, force, name, port, require_pgvector)) or 0))
    monkeypatch.setattr(db, "pg_stop", lambda name, all_: (calls.append(("p-stop", name, all_)) or 0))
    monkeypatch.setattr(db.sys, "argv", ["db", "turso", "start", "--persist", "/tmp/x", "--force", "--name", "n"])
    assert db.main() == 0
    monkeypatch.setattr(db.sys, "argv", ["db", "pg", "start", "--name", "n", "--port", "7"])
    assert db.main() == 0
    monkeypatch.setattr(db.sys, "argv", ["db", "pg", "stop", "--all"])
    assert db.main() == 0
    assert calls == [("t-start", "/tmp/x", True, "n"), ("p-start", None, False, "n", 7, False), ("p-stop", "default", True)]

def test_start_writes_only_the_url_to_stdout(data_dir, monkeypatch, capsys):
    """stdout carries the URL and nothing else; diagnostics go to stderr."""
    monkeypatch.setattr(db.sys, "argv", ["db", "turso", "start", "--name", "quiet"])
    assert db.main() == 0
    captured = capsys.readouterr()
    lines = captured.out.strip().splitlines()
    assert lines == [lines[-1]], f"stdout carried more than the URL: {lines}"
    assert lines[-1].startswith("file:")
    assert captured.err, "the progress line should have gone to stderr"

def test_status_stdout_is_parseable_json(data_dir, monkeypatch, capsys):
    monkeypatch.setattr(db.sys, "argv", ["db", "turso", "status"])
    assert db.main() == 1
    assert json.loads(capsys.readouterr().out) == {"running": False}

def _pg_bin(tmp_path):
    bin_dir = tmp_path / "pgbin"
    bin_dir.mkdir(exist_ok = True)
    (bin_dir / "pg_ctl").write_text("")
    return bin_dir

def _recorded(tmp_path, name = "neo"):
    data = tmp_path / f"pgdata-{name}"
    data.mkdir(exist_ok = True)
    pw = tmp_path / f"{name}.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", name)
    return data

def test_pg_stop_keeps_the_record_when_pg_ctl_fails(data_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: _pg_bin(tmp_path))
    _recorded(tmp_path)

    class _reply:
        def __init__(self, cmd):
            self.returncode = 0 if "status" in cmd else 1  # alive, but refuses to stop
            self.stderr = "still running"
            self.stdout = ""

    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _reply(cmd))
    assert db.pg_stop(name = "neo") == 1
    assert db._read_sidecar("pg", "neo"), "a failed stop must not erase the record"

def test_pg_stop_with_no_record_is_a_noop_success(data_dir):
    # Teardown calls `stop` unconditionally; "nothing recorded" is not a failure.
    assert db.pg_stop(name = "never-started") == 0

def test_pg_stop_clears_a_stale_record_whose_datadir_is_gone(data_dir, tmp_path):
    data = tmp_path / "gone"
    db._write_sidecar({"path": str(data)}, "pg", "neo")
    assert db.pg_stop(name = "neo") == 0
    assert db._read_sidecar("pg", "neo") == {}

def test_pg_stop_refuses_to_clear_a_record_it_cannot_verify(data_dir, tmp_path, monkeypatch):
    # Data directory present, no PostgreSQL binaries: there is no way to know
    # whether a postmaster is still running, so the record must survive.
    _recorded(tmp_path)
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: None)
    assert db.pg_stop(name = "neo") == 1
    assert db._read_sidecar("pg", "neo"), "an unverifiable stop must keep the record"

def test_pg_stop_all_reports_failure_when_one_refuses(data_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: _pg_bin(tmp_path))
    _recorded(tmp_path, "good")
    _recorded(tmp_path, "bad")

    class _reply:
        def __init__(self, cmd):
            data = cmd[cmd.index("-D") + 1]
            refuses = data.endswith("pgdata-bad")
            self.returncode = 1 if (("stop" in cmd) and refuses) else 0
            self.stderr = "nope" if refuses else ""
            self.stdout = ""

    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _reply(cmd))
    assert db.pg_stop(all_ = True) == 1
    assert db._read_sidecar("pg", "good") == {}, "the one that stopped is cleared"
    assert db._read_sidecar("pg", "bad"), "the one that refused keeps its record"

def test_pg_start_force_keeps_the_recorded_persist_dir(data_dir, tmp_path, monkeypatch):
    # A cluster started with --persist elsewhere must restart THERE, not under
    # the managed directory (that would orphan the old data directory).
    data = tmp_path / "elsewhere" / "pgdata-neo"
    data.parent.mkdir()
    data.mkdir()
    pw = tmp_path / "elsewhere" / "neo.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    seen = []
    monkeypatch.setattr(db, "_pg_alive", lambda sc: False)
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (seen.append((persist, port)) or 0))
    monkeypatch.setattr(db, "_free_port", lambda: 5001)
    assert db.pg_start(name = "neo", force = True) == 0
    assert seen == [(str(tmp_path / "elsewhere"), 5000)], "a restart keeps the recorded port too"

def test_pg_stop_reports_the_exit_code_when_pg_ctl_is_silent(data_dir, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: _pg_bin(tmp_path))
    _recorded(tmp_path)

    class _mute:
        def __init__(self, cmd):
            self.returncode = 0 if "status" in cmd else 1  # alive, dies silently
            self.stderr = ""
            self.stdout = ""

    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _mute(cmd))
    assert db.pg_stop(name = "neo") == 1
    # The columnar logger may wrap the line, so match on the part that survives.
    assert "no output" in capsys.readouterr().err

def test_pg_start_force_stops_a_live_cluster_first(data_dir, tmp_path, monkeypatch):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    order = []
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    monkeypatch.setattr(db, "_pg_stop_one", lambda name, keep_record = False: (order.append("stop") or True))
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (order.append(("start", port)) or 0))
    monkeypatch.setattr(db, "_free_port", lambda: 5001)
    assert db.pg_start(name = "neo", force = True) == 0
    assert order == ["stop", ("start", 5000)], "--force must restart on the recorded port, not collide with the postmaster"

def test_pg_start_force_refuses_when_the_stop_fails(data_dir, tmp_path, monkeypatch):
    data = tmp_path / "pgdata"
    data.mkdir()
    db._write_sidecar({"path": str(data), "password_path": str(tmp_path / "p.pw"), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    monkeypatch.setattr(db, "_pg_stop_one", lambda name, keep_record = False: False)
    started = []
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (started.append(name) or 0))
    assert db.pg_start(name = "neo", force = True) == 1
    assert started == [], "starting over a postmaster that would not stop is not a restart"

def _pg_server_without_vector(tmp_path, monkeypatch):
    bin_dir = tmp_path / "pgbin"
    bin_dir.mkdir()

    for tool in ("initdb", "pg_ctl"):
        (bin_dir / tool).write_text("")

    monkeypatch.setattr(db, "_pg_bin_dir", lambda: bin_dir)
    monkeypatch.setattr(db, "_pg_vector_available", lambda _b: False)
    monkeypatch.setattr(db, "_free_port", lambda: 15432)
    return bin_dir

def test_pg_start_require_pgvector_fails_closed_when_the_extension_is_absent(data_dir, tmp_path, monkeypatch):
    _pg_server_without_vector(tmp_path, monkeypatch)
    started = []

    class _done:
        returncode = 0
        stderr = ""
        stdout = ""

    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: (started.append(cmd) or _done()))
    assert db.pg_start(name = "neo", persist = str(tmp_path / "pg"), require_pgvector = True) == 1
    assert started == [], "no initdb may run against a server that cannot host the schema"

def test_require_pgvector_is_checked_even_when_the_cluster_is_already_running(data_dir, tmp_path, monkeypatch, capsys):
    # The reuse fast path returns before _pg_start_embedded; the check must
    # not live only there.
    _pg_server_without_vector(tmp_path, monkeypatch)
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)  # running
    assert db.pg_start(name = "neo", require_pgvector = True) == 1
    assert capsys.readouterr().out.strip() == "", "no URL may be printed for a server that cannot host the schema"

def test_pg_start_without_the_flag_warns_about_a_missing_extension(data_dir, tmp_path, monkeypatch, capsys):
    _pg_server_without_vector(tmp_path, monkeypatch)
    started = []

    class _done:
        returncode = 0
        stderr = ""
        stdout = ""

    def fake_run(cmd, **kw):
        started.append(cmd)

        if cmd[0].endswith("initdb"):
            cluster = Path(cmd[cmd.index("-D") + 1])
            cluster.mkdir(parents = True, exist_ok = True)
            (cluster / "postgresql.conf").write_text("")

        return _done()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db.pg_start(name = "neo", persist = str(tmp_path / "pg")) == 0
    assert any(c[0].endswith("initdb") for c in started)
    captured = capsys.readouterr()
    assert "pgvector is not installed" in captured.err, "the warning is the whole point of this path"
    assert captured.out.strip().splitlines()[-1].startswith("postgresql://")

def test_pg_start_force_refuses_when_the_recorded_cluster_cannot_be_verified(data_dir, tmp_path, monkeypatch):
    # --force is fail-closed too: with data present and no binaries there is
    # no way to stop the old postmaster, so nothing may be rebuilt over it.
    data = tmp_path / "pgdata"
    data.mkdir()
    db._write_sidecar({"path": str(data), "password_path": str(tmp_path / "p.pw"), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: None)
    started = []
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (started.append(name) or 0))
    assert db.pg_start(name = "neo", force = True) == 1
    assert started == []
    assert db._read_sidecar("pg", "neo"), "the record must survive a refused --force"

def test_pg_vector_available_looks_for_vector_control(tmp_path):
    bin_dir = tmp_path / "pg15" / "bin"
    bin_dir.mkdir(parents = True)
    (bin_dir / "pg_config").write_text("")
    # pg_config here is a stub file, so --sharedir fails; the probe falls
    # back to <prefix>/share.
    share = tmp_path / "pg15" / "share" / "extension"
    assert db._pg_vector_available(bin_dir) is False
    share.mkdir(parents = True)
    (share / "vector.control").write_text("")
    assert db._pg_vector_available(bin_dir) is True

def test_require_pgvector_without_any_postgresql_names_the_right_package(data_dir, monkeypatch, capsys):
    # No binaries at all is a different cause (and a different apt line) from
    # "PostgreSQL present, pgvector missing".
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: None)
    started = []
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (started.append(name) or 0))
    assert db.pg_start(name = "neo", require_pgvector = True) == 1
    assert started == []
    assert "no PostgreSQL server binaries" in capsys.readouterr().err

def test_a_reused_cluster_without_a_password_is_refused_before_pg_ctl_runs(data_dir, tmp_path, monkeypatch, capsys):
    # The S1 the gate exists for: starting first and checking the password
    # after would leave a live postmaster with no usable credential and,
    # since the caller reports failure, no record.
    data = tmp_path / "pgdata-neo"
    data.mkdir()
    (data / "PG_VERSION").write_text("15")
    pw = tmp_path / "pg-neo.pw"
    pw.write_text("")  # present but empty
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)
    ran = []
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: (ran.append(cmd[0]) or _done_rc()))
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 1
    assert not any(c.endswith("pg_ctl") for c in ran), "pg_ctl must not start a cluster nobody can log into"
    assert "missing or empty" in capsys.readouterr().err

def test_start_refuses_to_wipe_a_directory_that_is_not_an_initdb_leftover(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata-neo"
    (data / "operator-stuff").mkdir(parents = True)
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _done_rc())
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 1
    assert (data / "operator-stuff").exists(), "an operator directory must never be removed by the tool"
    assert "refusing to replace" in capsys.readouterr().err

def test_a_live_cluster_on_another_port_refuses_the_reused_fast_path(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    assert db.pg_start(name = "neo", port = 6000) == 1
    assert "--port 6000" in capsys.readouterr().err

def test_turso_start_keeps_the_recorded_directory_when_the_file_is_gone(data_dir, tmp_path, capsys):
    recorded = tmp_path / "elsewhere"
    recorded.mkdir()
    db._write_sidecar({"path": str(recorded / "neo.db"), "url": "file:x"}, "turso", "neo")
    (recorded / "neo.db").touch()
    (recorded / "neo.db").unlink()  # the file vanished; the directory did not
    assert db.turso_start(name = "neo") == 0
    back = db._read_sidecar("turso", "neo")
    assert Path(back["path"]).parent == recorded.resolve(), back
    assert Path(back["path"]).exists()

def test_a_sidecar_without_a_port_never_prints_a_zero_port_url(data_dir, tmp_path):
    with pytest.raises(ValueError):
        db._pg_url({"host": "127.0.0.1", "port": 0}, "pw")

    with pytest.raises(ValueError):
        db._pg_url({"host": "127.0.0.1"}, "pw")

def test_a_failed_sidecar_write_stops_the_cluster_it_just_started(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata-neo"
    data.mkdir()
    (data / "PG_VERSION").write_text("15")
    pw = tmp_path / "pg-neo.pw"
    pw.write_text("s")
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)
    ran = []

    def fake_run(cmd, **kw):
        ran.append(cmd[0])
        return _done_rc()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    monkeypatch.setattr(db, "_write_sidecar", lambda *a, **kw: False)
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 1
    assert any(c.endswith("pg_ctl") and ran[-1].endswith("pg_ctl") for c in ran) and (ran.count(ran[-1]) == 2), ran
    assert "record could not be written" in capsys.readouterr().err

def test_the_liveness_probe_reads_pg_ctl_status_through_the_real_path(data_dir, tmp_path, monkeypatch):
    # Every other test stubs _pg_alive itself; this one drives the probe so
    # a regression inside it ("data dir present" mistaken for "running")
    # turns red here.
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")

    class _down:
        returncode = 3  # pg_ctl status: no server running
        stdout = "pg_ctl: no server running" + chr(10)
        stderr = ""

    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _down())
    assert db._pg_alive(db._read_sidecar("pg", "neo")) is False

def test_an_unreadable_sidecar_fails_closed_on_stop_and_status(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    real_read = pathlib.Path.read_text

    def boom(self, *a, **kw):
        if self == db._sidecar_path("pg", "neo"):
            raise PermissionError(13, "Permission denied")

        return real_read(self, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "read_text", boom)

    with pytest.raises(SystemExit):
        db.pg_stop(name = "neo")

    assert "unreadable" in capsys.readouterr().err
    # The record survives: a postmaster that may still be up is never reported
    # as stopped. MUT:m10-unreadable-swallowed
    assert db._sidecar_path("pg", "neo").exists()

def test_single_instance_status_never_carries_the_dsn_or_the_password(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("Secr3t-neo")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    assert db.pg_status(name = "neo") == 0
    out = capsys.readouterr().out
    assert ("Secr3t-neo" not in out) and ("postgresql://" not in out), out
    assert "url" not in json.loads(out)

def test_turso_force_stays_in_the_recorded_directory(data_dir, tmp_path):
    # Same semantics as pg: a restart lands where the record says, so the
    # recorded file is never orphaned under the managed directory. MUT:m02-force-to-managed
    recorded = tmp_path / "elsewhere"
    recorded.mkdir()
    (recorded / "neo.db").touch()
    db._write_sidecar({"path": str(recorded / "neo.db"), "url": "file:x"}, "turso", "neo")
    assert db.turso_start(name = "neo", force = True) == 0
    back = db._read_sidecar("turso", "neo")
    assert Path(back["path"]).parent == recorded.resolve(), back

def test_pg_ctl_start_failure_prints_no_dsn(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata-neo"
    data.mkdir()
    (data / "PG_VERSION").write_text("15")
    (tmp_path / "pg-neo.pw").write_text("s")
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)

    class _refused:
        returncode = 1
        stdout = ""
        stderr = "pg_ctl: another server might be running"

    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _refused())
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 1
    assert capsys.readouterr().out.strip() == ""

def test_the_generated_password_is_long_and_not_a_default(data_dir, tmp_path, monkeypatch):
    pw = tmp_path / "pg-neo.pw"
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)

    class _ok:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        if cmd[0].endswith("initdb"):
            cluster = Path(cmd[cmd.index("-D") + 1])
            cluster.mkdir(parents = True, exist_ok = True)
            (cluster / "postgresql.conf").write_text("")

        return _ok()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 0
    password = pw.read_text()
    assert (len(password) >= 32) and (password not in {"postgres", "password", "devpassword"}), password

def test_a_successful_restart_leaves_the_new_record_in_place(data_dir, tmp_path, monkeypatch):
    # The S1 the clear-after-success bug existed for: the embedded start
    # writes the record; a second clear from pg_start must not unlink it.
    data = tmp_path / "pgdata-neo"
    data.mkdir()
    (data / "PG_VERSION").write_text("15")
    pw = tmp_path / "pg-neo.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: False)
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)

    class _ok:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _ok())
    assert db.pg_start(name = "neo") == 0
    back = db._read_sidecar("pg", "neo")
    assert back and (back["port"] == 5000), back

def test_a_record_without_a_port_is_refused_cleanly(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata"
    data.mkdir()
    pw = tmp_path / "pg.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": None}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    assert db.pg_start(name = "neo") == 1
    assert "no usable port" in capsys.readouterr().err

def test_a_restart_under_another_persist_dir_warns(data_dir, tmp_path, monkeypatch, capsys):
    recorded = tmp_path / "a"
    (recorded / "pgdata").mkdir(parents = True)
    (recorded / "pgdata" / "PG_VERSION").write_text("15")
    (recorded / "pg.pw").write_text("s")
    db._write_sidecar({"path": str(recorded / "pgdata"), "password_path": str(recorded / "pg.pw"), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: False)
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: 0)
    assert db.pg_start(name = "neo", persist = str(tmp_path / "b")) == 0
    assert "left in place" in capsys.readouterr().err

def test_an_initdb_leftover_with_pg_notify_is_cleared(data_dir, tmp_path, monkeypatch):
    data = tmp_path / "pgdata-neo"
    (data / "pg_notify").mkdir(parents = True)
    (data / "base").mkdir()
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)

    class _ok:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        if cmd[0].endswith("initdb"):
            cluster = Path(cmd[cmd.index("-D") + 1])
            cluster.mkdir(parents = True, exist_ok = True)
            (cluster / "postgresql.conf").write_text("")

        return _ok()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 0

def test_a_scaffolding_name_that_is_a_file_is_not_cleared(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata-neo"
    data.mkdir(parents = True)
    (data / "global").write_text("not a dir")
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)
    monkeypatch.setattr(db.subprocess, "run", lambda cmd, **kw: _done_rc())
    assert db._pg_start_embedded("neo", str(tmp_path), 5432, False) == 1
    assert (data / "global").exists()

def test_a_dead_cluster_with_a_vanished_data_dir_and_no_password_is_rebuilt(data_dir, tmp_path, monkeypatch):
    # The S1 the unconditional refusal introduced: a --persist directory
    # cleaned up by the system must not wedge `db pg start` forever -- the
    # embedded start rebuilds a vanished cluster where the record says.
    pw = tmp_path / "pg-neo.pw"
    db._write_sidecar({"path": str(tmp_path / "pgdata-neo"), "password_path": str(pw), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: False)
    monkeypatch.setattr(db, "_pg_bin_dir", lambda: tmp_path / "bin")
    monkeypatch.setattr(db, "_pg_vector_available", lambda bin_dir: True)

    class _ok:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kw):
        if cmd[0].endswith("initdb"):
            cluster = Path(cmd[cmd.index("-D") + 1])
            cluster.mkdir(parents = True, exist_ok = True)
            (cluster / "postgresql.conf").write_text("")

        return _ok()

    monkeypatch.setattr(db.subprocess, "run", fake_run)
    assert db.pg_start(name = "neo") == 0
    back = db._read_sidecar("pg", "neo")
    assert back["port"] == 5000, "the recorded port is kept"
    assert Path(back["path"]).exists() and Path(back["password_path"]).exists(), back

def test_a_live_cluster_without_a_password_says_it_stopped_it(data_dir, tmp_path, monkeypatch, capsys):
    data = tmp_path / "pgdata-neo"
    data.mkdir()
    db._write_sidecar({"path": str(data), "password_path": str(tmp_path / "gone.pw"), "port": 5000}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    monkeypatch.setattr(db, "_pg_stop_one", lambda name, keep_record = False: True)
    assert db.pg_start(name = "neo") == 1
    err = capsys.readouterr().err
    assert ("stopping it" in err) and ("restore it" in err), err

def test_a_bool_port_in_the_record_is_refused(data_dir, tmp_path, monkeypatch, capsys):
    # bool is an int subclass; a hand-edited port=true must not render
    # postgresql://...:True/postgres.
    data = tmp_path / "pgdata-neo"
    data.mkdir()
    pw = tmp_path / "pg-neo.pw"
    pw.write_text("s")
    db._write_sidecar({"path": str(data), "password_path": str(pw), "port": True}, "pg", "neo")
    monkeypatch.setattr(db, "_pg_alive", lambda sc: True)
    assert db.pg_start(name = "neo") == 1
    assert "no usable port" in capsys.readouterr().err

def test_an_out_of_range_port_is_refused_up_front(data_dir, monkeypatch, capsys):
    # Any side effect (a --force stop, a sidecar read) must come after the
    # range check, so the embedded start must never be reached. MUT:m36-port-range-dropped
    seen = []
    monkeypatch.setattr(db, "_pg_start_embedded", lambda name, persist, port, *rest: (seen.append(port) or 0))
    assert db.pg_start(name = "neo", port = 70000) == 1
    assert db.pg_start(name = "neo", port = -1) == 1
    assert seen == []
    assert "1..65535" in capsys.readouterr().err
    # The bounds are the helper's, not the message's.
    assert db._usable_port(65535) and db._usable_port(1)
    assert not db._usable_port(65536) and not db._usable_port(0)
