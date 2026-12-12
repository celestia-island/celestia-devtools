"""Query the build provenance each malkuth serves for the program it supervises.

Every malkuth process answers GET /provenance on 127.0.0.1 with the identity
of the program it supervises: <branch>:<hash7> when that binary carries a
plana_build_info line, a file SHA-256 when it does not. This command walks a
node's supervised units and prints what each one is actually running.

The port is not parsed out of the log. tracing colours `addr` and `=`
separately, so the line reads ESC[3maddr ESC[0m ESC[2m= ESC[0m127.0.0.1:PORT
and a plain pattern for `addr=` never matches; the log also carries the
`--serve` backend address, which is a different port again. The listener is
taken from ss instead, and only 127.0.0.1 listeners are considered at all:
that is where provenance binds, and a listener exposed on 0.0.0.0 is not read
even if it answers. A malkuth started with --host 127.0.0.1 also has its info
page on loopback, so the port cannot simply be the first one either; each
candidate is asked for /provenance and the one that answers with a JSON array
is the one. The info page answers that path with HTML.

Node addresses come from the environment (NODE_2_HOST / NODE_2_USER and so
on), never from this file: they are private addresses and this is a git repo.
"""

from __future__ import annotations
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Sequence

REMOTE = r"""
set -u
for u in $(systemctl list-units --type=service --state=running --no-legend --plain 2>/dev/null | awk '{print $1}'); do
  pid=$(systemctl show -p MainPID --value "$u" 2>/dev/null)
  [ -z "$pid" ] && continue
  [ "$pid" = "0" ] && continue
  # Ask what the PROCESS is, not what ExecStart says. facility_sim@*.service
  # has `path=/bin/sh` and a script that execs malkuth, so reading the
  # ExecStart path dropped all twenty of them on each node (measured), even
  # though the running process IS malkuth. comm is the ground truth and needs no
  # permission, unlike /proc/<pid>/exe. MALKUTH_PROC is a seam for the test,
  # which has no real processes to point at.
  PROC=/proc
  [ -n "${MALKUTH_PROC:-}" ] && PROC="$MALKUTH_PROC"
  comm=$(cat "$PROC/$pid/comm" 2>/dev/null)
  [ "$comm" = "malkuth" ] || continue
  # A malkuth bound with --host 127.0.0.1 has TWO loopback listeners: its
  # info page and provenance. Which one is which depends on --host, so the
  # port cannot be picked by order; the one that answers /provenance with a
  # JSON array is the one. Anything else (the info page returns HTML) is
  # skipped.
  ports=$(sudo -n ss -ltnp 2>/dev/null | grep "pid=$pid," | awk '{print $4}' | grep -E '^127[.]0[.]0[.]1:' | sed 's/.*://')
  port=""
  body=""
  for p in $ports; do
    probe=$(curl -s --max-time 4 "http://127.0.0.1:$p/provenance" 2>/dev/null)
    if [ "${probe:0:1}" = "[" ]; then
      port="$p"
      body="$probe"
      break
    fi
  done
  # Report the first loopback port even when none answered, so the row says
  # which port was tried rather than looking like no listener at all.
  [ -z "$port" ] && port=$(echo "$ports" | head -1)
  esc=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$body" 2>/dev/null) || esc='""'
  printf '{"unit":"%s","port":"%s","body":%s}\n' "$u" "$port" "$esc"
done
"""

@dataclass(frozen = True)
class service_record:
    """One supervised unit and what it is running."""

    unit: str
    port: str
    name: str
    identity: str
    kind: str          # "commit" for <branch>:<hash>, "file" for a content hash
    compile_time: str

def parse_node(output: str) -> list[service_record]:
    """Turn one node's remote output into service_record rows.

    A unit whose endpoint answered nothing is reported with an empty identity
    rather than dropped: "this unit did not answer" is the fact worth knowing,
    and silently omitting it would make a broken deploy look complete.
    """
    rows: list[service_record] = []

    for line in output.splitlines():
        line = line.strip()

        if not line.startswith("{"):
            continue

        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue

        unit = str(raw.get("unit", ""))

        if not unit:
            continue

        body = raw.get("body") or ""

        try:
            entries = json.loads(body) if body else []
        except json.JSONDecodeError:
            entries = []

        if not isinstance(entries, list) or not entries:
            rows.append(service_record(unit, str(raw.get("port", "")), "", "", "none", ""))
            continue

        # An entry that is not an object (a bare null, a number, a string)
        # would raise on .get and take the whole node's output with it. It is
        # skipped; the unit's other entries still report.
        for entry in entries:
            if not isinstance(entry, dict):
                continue

            identity = str(entry.get("hash", ""))
            # plana_build_info writes `<x.y.z> <branch>:<hash>`; collect_binaries
            # reports the `<branch>:<hash>` half. A file digest arrives as
            # base32 (56 characters, `====` padding). The colon is the whole
            # test: a digest's alphabet is [A-Z2-7=] and never contains one, so
            # `master:abc1234` is a commit and a padded digest is not. A
            # `not endswith("=")` half was dropped as dead: the hash after the
            # colon is hex and never ends in "=", so nothing told the forms apart.
            kind = "commit" if ":" in identity else "file"
            rows.append(service_record(unit = unit, port = str(raw.get("port", "")), name = str(entry.get("name", "")), identity = identity, kind = kind, compile_time = str(entry.get("compile_time", ""))))

    return rows

def _ssh(node: str) -> tuple[str, str] | None:
    # Stripped: an address pasted with a trailing newline or a leading space
    # would otherwise become "ssh user@ host" and fail with a message that
    # says nothing about the whitespace.
    host = os.environ.get(f"NODE_{node}_HOST", "").strip()
    user = os.environ.get(f"NODE_{node}_USER", "").strip()

    if host and user:
        return host, user

    print(f"error: NODE_{node}_HOST / NODE_{node}_USER are not set " f"(they live in _secure/nodes.env; never in this repo)", file = sys.stderr)
    return None

def collect(node: str, timeout: int = 180) -> list[service_record]:
    """Ask one node what every malkuth it runs is supervising."""
    target = _ssh(node)

    if target is None:
        return []

    host, user = target
    result = subprocess.run(["ssh", "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", f"{user}@{host}", "bash -s"], input = REMOTE, capture_output = True, text = True, timeout = timeout)

    if result.returncode != 0:
        print(f"error: node-{node}: {result.stderr.strip()[:200]}", file = sys.stderr)
        return []

    return parse_node(result.stdout)

def _render(rows: Sequence[tuple[str, service_record]]) -> str:
    if not rows:
        return "no supervised units answered"

    # Widths from the data. A fixed width shifted every column after a longer
    # unit name; the longest today is 44 characters (several facility_sim@*
    # units tie at that), so the name is not repeated here where it could go
    # stale. Nothing is truncated and nothing is padded to a guess.
    # The label is a floor as well as the data: 'program' is longer than a
    # two-program fleet, and without this the heading ran into the next column.
    unit_w = max(len("unit"), max(len(s.unit) for _, s in rows)) + 1
    name_w = max(len("program"), max(len(s.name) for _, s in rows)) + 1
    ident_w = max(len("identity"), max(len(s.identity or "(no answer)") for _, s in rows)) + 1
    head = f"{'node':<7}{'unit':<{unit_w}}{'program':<{name_w}}{'identity':<{ident_w}}built"
    lines = [head, "-" * len(head)]

    for node, s in rows:
        identity = s.identity if s.identity else "(no answer)"
        lines.append(f"node-{node:<2}{s.unit:<{unit_w}}{s.name:<{name_w}}{identity:<{ident_w}}{s.compile_time}")

    commits = sum(1 for _, s in rows if s.kind == "commit")
    files = sum(1 for _, s in rows if s.kind == "file")
    silent = sum(1 for _, s in rows if s.kind == "none")
    lines.append("")
    lines.append(f"{len(rows)} program(s): {commits} report a commit, " f"{files} a file hash, {silent} did not answer")

    if files:
        lines.append("a file hash identifies the binary but not the branch: " "that service does not embed plana_build_info yet")

    return "\n".join(lines)

def _json_rows(rows: Sequence[tuple[str, service_record]]) -> list[dict]:
    """The --json view. Every field the table shows is here too: a consumer
    that loses `kind` cannot tell a commit from a file digest, and would
    present both as the same thing."""
    return [{"node": f"node-{n}", **record.__dict__} for n, record in rows]

def main(argv: Sequence[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    nodes = [a for a in args if a in ("1", "2", "3")] or ["2", "3"]

    collected: list[tuple[str, service_record]] = []

    for node in nodes:
        collected.extend((node, s) for s in collect(node))

    # Exit 0 only if something actually answered. A fleet where every unit is
    # "none" produces rows (silence is reported, not dropped), so counting
    # rows would call a total outage a success.
    answered = any(s.kind != "none" for _, s in collected)

    if as_json:
        print(json.dumps(_json_rows(collected), indent = 2, ensure_ascii = False))
    else:
        print(_render(collected))

    return 0 if answered else 1

if __name__ == "__main__":
    sys.exit(main())
