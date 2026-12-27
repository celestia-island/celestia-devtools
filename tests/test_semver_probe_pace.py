"""The semver callee's crates.io probe, executed as a shell harness.

`published_version` is the gate's fail-closed edge: a 404 is a legitimate
"never released", anything else after retries is death (MUT: M-404-OPENS,
MUT: M-FAIL-OPEN). It is also the one
network call the gate makes per member, back to back, and crates.io answers
its REST API at one request per second. This lifts the function out of the
workflow and runs it against a stubbed curl, so the pacing and the exit paths
are executed rather than described.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

PROBE = re.compile(r"^          published_version\(\) \{.*?^          \}\n", re.S | re.M)

# curl answers from a per-crate script (REPLY_SPEC: name=code|body~code|body…;
# a "!" before the code makes the call itself fail); every call and every
# sleep is appended to the log the tests read, so pacing is observed, not
# waited for.
STUBS = r"""
declare -A REPLIES
while IFS= read -r spec; do
  [ -n "$spec" ] || continue
  REPLIES["${spec%%=*}"]="${spec#*=}"
done <<< "${REPLY_SPEC:-}"
# The call runs inside a command substitution (a subshell), so the per-crate
# attempt counter lives in a file rather than in a shell variable.
curl() {
  local url="${@: -1}" name n line code body fail
  name="${url##*/}"
  n=$(( $(grep -c "^$name " "$CALLS.seen" 2>/dev/null || true) + 1 )); echo "$name $n" >> "$CALLS.seen"
  line="$(printf '%s' "${REPLIES[$name]}" | tr '~' '\n' | sed -n "${n}p")"
  [ -n "$line" ] || line="$(printf '%s' "${REPLIES[$name]}" | tr '~' '\n' | tail -n 1)"
  fail="${line:0:1}"; [ "$fail" = "!" ] && line="${line:1}" || fail=""
  code="${line%%|*}"; body="${line#*|}"
  printf 'curl %s %s\n' "$name" "$code" >> "$CALLS"
  printf '%s\n%s\n' "$body" "$code"
  [ -z "$fail" ]
}
sleep() { printf 'sleep %s\n' "$1" >> "$CALLS"; }
"""


def _probe() -> str:
    text = (WORKFLOWS / "semver-checks.yml").read_text(encoding="utf-8")
    found = PROBE.findall(text)
    assert len(found) == 1, f"published_version: expected exactly one, found {len(found)}"
    return found[0]


def run_probe(replies: dict[str, str], calls: str = 'published_version plana-x; echo "rc=$?"') -> tuple[int, str, str, list[str]]:
    # A private log per run: pytest -n would otherwise share one file.
    log = str(Path(tempfile.mkdtemp(prefix="semver-probe-")) / "calls.log")
    spec = "\n".join(f"{k}={v}" for k, v in replies.items())
    body = "set -euo pipefail\nCALLS=" + log + "\n" + STUBS + "\n" + _probe() + "\n" + calls + "\n"
    proc = subprocess.run(["bash", "-c", body], env={"PATH": os.environ["PATH"], "REPLY_SPEC": spec}, capture_output=True, text=True, timeout=30)
    lines = Path(log).read_text().splitlines() if os.path.exists(log) else []
    return proc.returncode, proc.stdout, proc.stderr, lines


PUBLISHED = '200|{"crate":{"max_version":"0.13.0"}}'


def test_a_published_crate_yields_its_max_version_after_one_spaced_call():
    # MUT: M-NO-SPACE — dropping the wait before the call reds the log here.
    rc, out, err, calls = run_probe({"plana-x": PUBLISHED})
    assert (rc, out, err) == (0, "0.13.0\nrc=0\n", ""), (rc, out, err)
    assert calls == ["sleep 1.1", "curl plana-x 200"], calls


def test_a_never_released_crate_is_an_empty_success():
    # MUT: M-404-OPENS — treating 404 like any other failure reds this.
    rc, out, err, calls = run_probe({"plana-x": '404|{"errors":[]}'})
    assert (rc, out, err) == (0, "rc=0\n", ""), (rc, out, err)
    assert calls == ["sleep 1.1", "curl plana-x 404"], calls


def test_a_rate_limit_is_waited_out_and_then_read():
    # MUT: M-NO-RETRY-SLEEP — dropping the 5 s between failed attempts reds
    # the log; 429 is what crates.io answers a burst with.
    rc, out, err, calls = run_probe({"plana-x": "429|{}" + "~429|{}" + "~" + PUBLISHED})
    assert (rc, out) == (0, "0.13.0\nrc=0\n"), (rc, out, err)
    assert calls == ["sleep 1.1", "curl plana-x 429", "sleep 5", "sleep 1.1", "curl plana-x 429", "sleep 5", "sleep 1.1", "curl plana-x 200"], calls


DIES = 'published_version plana-x || echo "rc=$?"; echo end'


def test_a_persistent_refusal_dies_rather_than_guessing():
    # MUT: M-FAIL-OPEN — replacing the exit 1 with a plain return lets the
    # caller continue (the sentinel prints) and reds this.
    rc, out, err, calls = run_probe({"plana-x": "429|{}"}, DIES)
    assert rc == 1 and "refusing to guess" in err and out == "", (rc, out, err)
    assert [c for c in calls if c.startswith("curl")] == ["curl plana-x 429"] * 3, calls


def test_a_dead_network_dies_rather_than_guessing():
    rc, out, err, calls = run_probe({"plana-x": "!000|"}, DIES)
    assert rc == 1 and "refusing to guess" in err and out == "", (rc, out, err)
    assert [c for c in calls if c.startswith("curl")] == ["curl plana-x 000"] * 3, calls


def test_the_call_keeps_its_twenty_second_timeout():
    # MUT: M-NO-TIMEOUT — dropping -m 20 reds this: a registry that accepts
    # the connection and never answers would hold the gate to the job cap.
    assert "-m 20" in _probe()


def test_two_members_are_never_probed_back_to_back():
    # MUT: M-SPACE-AFTER — moving the wait behind the call reds this: the
    # second member's request would leave right after the first one returned.
    rc, out, err, calls = run_probe({"plana-x": PUBLISHED, "plana-y": PUBLISHED}, 'published_version plana-x; published_version plana-y; echo "rc=$?"')
    assert (rc, out) == (0, "0.13.0\n0.13.0\nrc=0\n"), (rc, out, err)
    assert calls == ["sleep 1.1", "curl plana-x 200", "sleep 1.1", "curl plana-y 200"], calls
