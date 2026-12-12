"""The remote script: which port it reads, and which units it admits.

parse_node is pure and easy to test; the shell that feeds it is where both
bugs were (taking the first loopback port, and matching malkuth anywhere in
ExecStart). Testing only the parser let either come back green, the same
lesson as the malkuth wiring test: if the part that does the work has no
test, the feature is not pinned.
"""

from __future__ import annotations
import os
import subprocess
import time
from pathlib import Path
from celestia_devtools.deploy.provenance import REMOTE, _json_rows, parse_node, service_record

SYSTEMCTL = """#!/bin/bash
case "$1" in
  list-units)
    while read -r u; do
      [ -n "$u" ] && echo "$u loaded active running x"
    done < "$STUB_DIR/units"
    ;;
  show)
    for a; do unit="$a"; done
    case "$3" in
      ExecStart) cat "$STUB_DIR/$unit.execstart" ;;
      MainPID) cat "$STUB_DIR/$unit.pid" ;;
    esac
    ;;
esac
"""

SUDO = """#!/bin/bash
shift
exec "$@"
"""

SS = """#!/bin/bash
cat "$STUB_DIR/listeners"
"""

# No ${...} anywhere: the stub takes the last argument by looping, and cuts
# the port out of the URL with sed, so this file stays readable next to the
# shell it imitates.
# Path matters as much as port: the real info page answers /provenance with
# HTML, and the remote script tells the two apart by that. A stub that served
# data off any path let the "wrong port gives HTML" cases pass for the wrong
# reason (review q10-a).
CURL = """#!/bin/bash
for a; do url="$a"; done
hostport=$(printf "%s" "$url" | sed "s#^[a-z]*://##; s#/.*##")
host=${hostport%%:*}
port=${hostport##*:}
path=$(printf "%s" "$url" | sed "s#^[a-z]*://[^/]*##; s#?.*##")
f="$STUB_DIR/port_$port"
if [ "$host" = "127.0.0.1" ] && [ "$path" = "/provenance" ] && [ -f "$f" ]; then cat "$f"; else printf "<html>info page</html>"; fi
"""

def _env(tmp_path: Path, units: dict[str, dict], listeners: list[str], bodies: dict[str, str]) -> dict[str, str]:
    """A PATH where systemctl/ss/curl answer from the fixtures given."""
    bindir = tmp_path / "bin"
    fixdir = tmp_path / "fixtures"
    bindir.mkdir()
    fixdir.mkdir()

    (fixdir / "units").write_text("\n".join(units) + "\n")

    for name, spec in units.items():
        (fixdir / f"{name}.execstart").write_text(spec["exe"])
        (fixdir / f"{name}.pid").write_text(str(spec["pid"]))

    (fixdir / "listeners").write_text("\n".join(listeners) + "\n")

    for port, body in bodies.items():
        (fixdir / f"port_{port}").write_text(body)

    for name, text in (("systemctl", SYSTEMCTL), ("sudo", SUDO), ("ss", SS), ("curl", CURL)):
        path = bindir / name
        path.write_text(text)
        path.chmod(0o755)

    # The unit filter asks /proc/<pid>/comm, so give it a proc tree of its own:
    # the fixture pids do not exist on this host.
    procdir = tmp_path / "proc"
    procdir.mkdir()

    for spec in units.values():
        entry = procdir / str(spec["pid"])
        entry.mkdir()
        (entry / "comm").write_text(spec.get("comm", "malkuth") + "\n")

    env = dict(os.environ)
    env["PATH"] = str(bindir) + ":" + env["PATH"]
    env["STUB_DIR"] = str(fixdir)
    env["MALKUTH_PROC"] = str(procdir)
    return env

MALKUTH_EXE = "{ path=/usr/local/bin/malkuth ; argv[]=/usr/local/bin/malkuth --host 0.0.0.0 -- x }"
# A unit that reaches malkuth through a shell wrapper. The PROCESS is malkuth
# even though ExecStart says /bin/sh; twenty facility_sim@* units on a node
# look exactly like this and were being dropped (review q-a).
SHELL_EXE = "{ path=/bin/sh ; argv[]=/bin/sh -c exec /usr/local/bin/malkuth -- x }"
JSON_OK = '[{"name":"svc","hash":"master:abc1234"}]'

def _run(env: dict[str, str]) -> str:
    return subprocess.run(["bash", "-c", REMOTE], capture_output = True, text = True, env = env, timeout = 60).stdout

def test_the_port_that_answers_json_is_chosen_not_the_first_loopback(tmp_path):
    # A malkuth started with --host 127.0.0.1 has two loopback listeners: its
    # info page and provenance. Taking the first by port order reads the info
    # page, gets HTML, and reports the unit as dead. MUT:first-loopback-no-probe
    units = {"two.service": {"exe": MALKUTH_EXE, "pid": 111}}
    listeners = ['LISTEN 0 4096 127.0.0.1:8411 0.0.0.0:* users:(("malkuth",pid=111,fd=5))', 'LISTEN 0 4096 127.0.0.1:35167 0.0.0.0:* users:(("malkuth",pid=111,fd=6))']
    bodies = {"8411": "<html>info page</html>", "35167": JSON_OK}

    rows = parse_node(_run(_env(tmp_path, units, listeners, bodies)))

    assert len(rows) == 1
    assert rows[0].port == "35167", "the JSON port, not the first listener"
    assert rows[0].identity == "master:abc1234"

def test_a_unit_reaching_malkuth_through_a_shell_wrapper_is_supervised(tmp_path):
    # facility_sim@*.service has path=/bin/sh and a script that execs malkuth.
    # Reading the ExecStart path dropped all twenty of them on a node; what
    # matters is the process, and its comm is malkuth (review q-a).
    units = {"wrapped.service": {"exe": SHELL_EXE, "pid": 222, "comm": "malkuth"}}
    listeners = ['LISTEN 0 4096 127.0.0.1:40000 0.0.0.0:* users:(("malkuth",pid=222,fd=5))']
    bodies = {"40000": JSON_OK}

    seen = {r.unit for r in parse_node(_run(_env(tmp_path, units, listeners, bodies)))}

    assert seen == {"wrapped.service"}

def test_a_unit_whose_process_is_not_malkuth_is_skipped(tmp_path):
    # The other direction: a service this command has no business reporting.
    units = {"other.service": {"exe": MALKUTH_EXE, "pid": 333, "comm": "evernight"}}
    listeners = ['LISTEN 0 4096 127.0.0.1:40000 0.0.0.0:* users:(("other",pid=333,fd=5))']
    bodies = {"40000": JSON_OK}

    assert parse_node(_run(_env(tmp_path, units, listeners, bodies))) == []

def test_a_unit_with_no_json_answer_is_still_reported(tmp_path):
    units = {"dead.service": {"exe": MALKUTH_EXE, "pid": 111}}
    listeners = ['LISTEN 0 4096 127.0.0.1:8411 0.0.0.0:* users:(("malkuth",pid=111,fd=5))']

    rows = parse_node(_run(_env(tmp_path, units, listeners, {"8411": "<html>x</html>"})))

    assert len(rows) == 1
    assert rows[0].kind == "none", "a unit that answered nothing is a row"
    # The port that was tried is reported, not an empty string: that is what
    # tells an operator which listener to look at. MUT:tried-port-fallback
    assert rows[0].port == "8411"

def test_json_output_carries_every_field():
    # The --json view is what a tracker consumes; dropping a field there
    # silently downgrades every row downstream. MUT:json-drops-fields
    rows = [("2", service_record("a.service", "1", "a", "master:abc1234", "commit", "t"))]
    payload = _json_rows(rows)

    assert set(payload[0]) == {"node", "unit", "port", "name", "identity", "kind", "compile_time"}
    assert payload[0]["kind"] == "commit"

def test_a_non_loopback_listener_is_never_considered(tmp_path):
    # Only 127.0.0.1 listeners are candidates. Without that filter a service
    # whose provenance had been exposed on 0.0.0.0 would be read happily, and
    # the exposure is the thing this endpoint exists to avoid. MUT:loopback-filter
    units = {"exposed.service": {"exe": MALKUTH_EXE, "pid": 444, "comm": "malkuth"}}
    listeners = ['LISTEN 0 4096 0.0.0.0:5000 0.0.0.0:* users:(("malkuth",pid=444,fd=5))']
    bodies = {"5000": JSON_OK}

    rows = parse_node(_run(_env(tmp_path, units, listeners, bodies)))

    assert len(rows) == 1
    assert rows[0].kind == "none", "a 0.0.0.0 listener must not be read"

def test_the_default_proc_root_actually_finds_a_malkuth_process(tmp_path):
    # Every other case injects MALKUTH_PROC, so the production default
    # MUT:proc-root-self: (PROC=/proc) was never executed: `PROC=/proc/self` returned nothing and
    # all fourteen tests stayed green, which would have deleted the fix this
    # PR exists for (review q3-b, mutation 1).
    #
    # So run a real process whose comm is malkuth: comm comes from the
    # executable name, so a copy of sleep under that name is enough, and the
    # default /proc tree answers for it.
    fake = tmp_path / "malkuth"
    fake.write_bytes(Path("/bin/sleep").read_bytes())
    fake.chmod(0o755)
    proc = subprocess.Popen([str(fake), "30"])

    try:
        for _ in range(100):
            if Path("/proc/" + str(proc.pid) + "/comm").read_text().strip() == "malkuth":
                break

            time.sleep(0.05)

        assert Path("/proc/" + str(proc.pid) + "/comm").read_text().strip() == "malkuth"

        units = {"live.service": {"exe": MALKUTH_EXE, "pid": proc.pid}}
        listeners = ['LISTEN 0 4096 127.0.0.1:41000 0.0.0.0:* users:(("malkuth",pid=%d,fd=5))' % proc.pid]
        bodies = {"41000": JSON_OK}
        env = _env(tmp_path, units, listeners, bodies)
        env.pop("MALKUTH_PROC", None)

        rows = parse_node(_run(env))

        assert len(rows) == 1, "the default /proc root must find a real malkuth process"
        assert rows[0].unit == "live.service"
    finally:
        proc.kill()
        proc.wait()

def test_a_process_named_like_malkuth_is_not_malkuth(tmp_path):
    # "malkuth-worker" contains "malkuth"; a substring test would supervise it.
    # MUT:comm-substring-match: the reverse case used to be "evernight", which does not contain the
    # target, so a loose match passed it (review q3-a, mutation 1).
    units = {"worker.service": {"exe": MALKUTH_EXE, "pid": 555, "comm": "malkuth-worker"}}
    listeners = ['LISTEN 0 4096 127.0.0.1:42000 0.0.0.0:* users:(("malkuth-worker",pid=555,fd=5))']
    bodies = {"42000": JSON_OK}

    assert parse_node(_run(_env(tmp_path, units, listeners, bodies))) == []

def test_a_unit_with_no_main_pid_is_skipped(tmp_path):
    # A unit between restarts reports MainPID=0; dialling /proc/0/comm is not
    # a thing. MUT:main-pid-zero
    units = {"idle.service": {"exe": MALKUTH_EXE, "pid": 0}}
    listeners: list[str] = []
    bodies: dict[str, str] = {}

    assert parse_node(_run(_env(tmp_path, units, listeners, bodies))) == []

def test_the_curl_stub_only_answers_the_provenance_path(tmp_path):
    # MUT:curl-stub-ignores-path: a stub that answered any path would let the
    # remote script read an info page and call it provenance. The stub serves
    # the port file for /provenance and HTML for anything else.
    (tmp_path / "port_4000").write_text(JSON_OK)
    env = dict(os.environ, STUB_DIR = str(tmp_path))

    ok = subprocess.run(['bash', '-c', CURL, 'x', 'http://127.0.0.1:4000/provenance'], capture_output = True, text = True, env = env, timeout = 30)
    other = subprocess.run(['bash', '-c', CURL, 'x', 'http://127.0.0.1:4000/'], capture_output = True, text = True, env = env, timeout = 30)

    assert ok.stdout.strip() == JSON_OK
    assert '<html>' in other.stdout, 'the stub must not serve data off another path'
    # MUT:remote-curl-wrong-host: the remote script dials loopback; a stub that
    # answered for any host would let it dial elsewhere and call it provenance.
    away = subprocess.run(['bash', '-c', CURL, 'x', 'http://198.51.100.1:4000/provenance'], capture_output = True, text = True, env = env, timeout = 30)
    assert '<html>' in away.stdout, 'the stub must not answer for a host that is not loopback'

def test_the_remote_script_uses_sudo_n_and_a_curl_deadline() -> None:
    # MUT:remote-sudo-without-n: without -n, sudo prompts for a password and
    # the script hangs a tracker on a host that allows it. Measured on a
    # node: dropping it lost 41 of 59 units. MUT:remote-curl-no-deadline:
    # without --max-time a stuck listener is waited on for ever.
    assert "sudo -n ss" in REMOTE
    assert "curl -s --max-time 4" in REMOTE
