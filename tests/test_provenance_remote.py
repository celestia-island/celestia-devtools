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
CURL = """#!/bin/bash
for a; do url="$a"; done
port=$(printf "%s" "$url" | sed "s#.*:##; s#/.*##")
f="$STUB_DIR/port_$port"
if [ -f "$f" ]; then cat "$f"; else printf "<html>nope</html>"; fi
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

    env = dict(os.environ)
    env["PATH"] = str(bindir) + ":" + env["PATH"]
    env["STUB_DIR"] = str(fixdir)
    return env

MALKUTH_EXE = "{ path=/usr/local/bin/malkuth ; argv[]=/usr/local/bin/malkuth --host 0.0.0.0 -- x }"
SHELL_EXE = "{ path=/bin/sh ; argv[]=/bin/sh -c exec /usr/local/bin/malkuth -- x }"
JSON_OK = '[{"name":"svc","hash":"master:abc1234"}]'

def _run(env: dict[str, str]) -> str:
    return subprocess.run(["bash", "-c", REMOTE], capture_output = True, text = True, env = env, timeout = 60).stdout

def test_the_port_that_answers_json_is_chosen_not_the_first_loopback(tmp_path):
    # A malkuth started with --host 127.0.0.1 has two loopback listeners: its
    # info page and provenance. Taking the first by port order reads the info
    # page, gets HTML, and reports the unit as dead (review q-b, mutation 1).
    units = {"two.service": {"exe": MALKUTH_EXE, "pid": 111}}
    listeners = ['LISTEN 0 4096 127.0.0.1:8411 0.0.0.0:* users:(("malkuth",pid=111,fd=5))', 'LISTEN 0 4096 127.0.0.1:35167 0.0.0.0:* users:(("malkuth",pid=111,fd=6))']
    bodies = {"8411": "<html>info page</html>", "35167": JSON_OK}

    rows = parse_node(_run(_env(tmp_path, units, listeners, bodies)))

    assert len(rows) == 1
    assert rows[0].port == "35167", "the JSON port, not the first listener"
    assert rows[0].identity == "master:abc1234"

def test_a_unit_whose_script_only_mentions_malkuth_is_not_supervised(tmp_path):
    # facility_sim@*.service runs /bin/sh; matching the whole ExecStart text
    # listed every one of them as a supervised service (review q-b, mutation 6).
    units = {"real.service": {"exe": MALKUTH_EXE, "pid": 111}, "shell.service": {"exe": SHELL_EXE, "pid": 222}}
    listeners = ['LISTEN 0 4096 127.0.0.1:40000 0.0.0.0:* users:(("malkuth",pid=111,fd=5))']
    bodies = {"40000": JSON_OK}

    seen = {r.unit for r in parse_node(_run(_env(tmp_path, units, listeners, bodies)))}

    assert seen == {"real.service"}

def test_a_unit_with_no_json_answer_is_still_reported(tmp_path):
    units = {"dead.service": {"exe": MALKUTH_EXE, "pid": 111}}
    listeners = ['LISTEN 0 4096 127.0.0.1:8411 0.0.0.0:* users:(("malkuth",pid=111,fd=5))']

    rows = parse_node(_run(_env(tmp_path, units, listeners, {"8411": "<html>x</html>"})))

    assert len(rows) == 1
    assert rows[0].kind == "none", "a unit that answered nothing is a row"

def test_json_output_carries_every_field():
    # The --json view is what a tracker consumes; dropping a field there
    # silently downgrades every row downstream (review q-b, mutation 5).
    rows = [("2", service_record("a.service", "1", "a", "master:abc1234", "commit", "t"))]
    payload = _json_rows(rows)

    assert set(payload[0]) == {"node", "unit", "port", "name", "identity", "kind", "compile_time"}
    assert payload[0]["kind"] == "commit"
