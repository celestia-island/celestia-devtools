"""The semver callee's `only-crates` filter, executed as a shell harness.

#440 pinned the filter as TEXT; the delta lane showed structural drift slips
through that (pre-marking the array keeps the text and kills the guard). This
runs the extracted block against the real cases instead: comma, whitespace,
newlines, partial typos, empty.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"

# The three blocks of the filter, lifted from the workflow by their anchors so
# the harness follows the real file rather than a copy of it.
INIT = re.compile(r"^          declare -A NAMED=\(\).*?^          fi\n", re.S | re.M)
MARK = re.compile(r"^            if \[ \"\$\{#NAMED\[@\]\}\" -gt 0 \]; then.*?^            fi\n", re.S | re.M)
GUARD = re.compile(r"^          # Every name in `only-crates`.*?^          fi\n", re.S | re.M)


def _blocks() -> tuple[str, str, str]:
    text = (WORKFLOWS / "semver-checks.yml").read_text(encoding="utf-8")
    parts = []
    for rx, name in ((INIT, "init"), (MARK, "mark"), (GUARD, "guard")):
        found = rx.findall(text)
        # Exactly one: a second copy left behind by an edit would let this
        # harness run the first block while the workflow runs the other.
        # MUT: M-DUP-INIT.
        assert len(found) == 1, f"{name} block: expected exactly one, found {len(found)}"
        parts.append(found[0])
    # Indentation-blind companions: a leftover copy that an edit re-indented
    # out of the anchors' reach still runs in the workflow's shell, which
    # does not care about leading spaces. The split, the mark and the guard's
    # message each exist exactly once. MUT: M-DUP-REINDENT.
    for needle in ("_names <<<", 'NAMED["$crate"]=1', "matched no diffed member"):
        assert text.count(needle) == 1, f"{needle!r}: expected exactly one, found {text.count(needle)}"
    return tuple(parts)  # type: ignore[return-value]


def run_guard(only_crates: str) -> subprocess.CompletedProcess[str]:
    init, mark, guard = _blocks()
    body = "\n".join([
        "set -euo pipefail",
        init.replace("if [ -n \"${ONLY_CRATES:-}\" ];", 'ONLY_CRATES="${ONLY_CRATES_IN:-}"; if [ -n "$ONLY_CRATES" ];'),
        "checked=0",
        'for crate in plana plana-celestia-types plana-state-sync; do',
        "  " + mark.replace("\n", "\n  ").rstrip(),
        '  echo "diff $crate"; checked=$((checked + 1))',
        "done",
        guard,
        'echo "checked=$checked"',
    ])
    return subprocess.run(
        ["bash", "-c", body],
        env={"PATH": os.environ["PATH"], "ONLY_CRATES_IN": only_crates},
        capture_output=True, text=True, timeout=30,
    )


@pytest.mark.parametrize(
    ("only", "diffed"),
    [
        ("", 3),
        ("plana-celestia-types", 1),
        ("plana-celestia-types,plana-state-sync", 2),
        (" plana-celestia-types , plana-state-sync ", 2),
        ("plana-celestia-types\nplana-state-sync", 2),  # read -a stops at a newline
        ("plana-celestia-types\n\nplana-state-sync", 2),
        # CRLF lists rely on the per-name [[:space:]] strip: the \r must go
        # before the empty-name test, or a blank CRLF line reads as a name.
        ("plana-celestia-types\r\nplana-state-sync", 2),
        ("plana-celestia-types\r\n\r\nplana-state-sync", 2),
    ],
)
def test_only_crates_selects_the_named_members(only: str, diffed: int):
    proc = run_guard(only)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.count("diff ") == diffed, proc.stdout


@pytest.mark.parametrize(
    "only",
    ["plaa", "plana-celestia-types,plaa", "plana-celestia-types\nplaa", "plana-celestia-types\\"],
)
def test_a_name_matching_no_member_refuses(only: str):
    # All-or-nothing let `a,bogus` exit 0 after diffing only `a`; a newline
    # made the same hole through `read -a`. MUT: M-ONLY-PERNAME — dropping
    # the `_miss` check reds this for every case. The trailing-backslash case
    # also pins `read -r`: without it the herestring newline becomes a line
    # continuation, `read` fails and `set -e` ends the step before the
    # guard's message is printed (MUT: M-READ-RAW).
    proc = run_guard(only)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "matched no diffed member" in proc.stdout, proc.stdout


def test_the_mark_precedes_the_skip_gates():
    # A named member that is publish=false, proc-macro-only, never released or
    # already shipped has nothing to diff and must exit 0, as without the
    # filter; marking it only after a skip gate would turn the naming into a
    # false refusal. Every gate is pinned, so moving any one of them above the
    # mark reds this. MUT: M-MARK-AFTER-SKIPS.
    text = (WORKFLOWS / "semver-checks.yml").read_text(encoding="utf-8")
    loop = text[text.index("for manifest in Cargo.toml"):]
    mark_at = loop.index(_blocks()[1])
    for gate in ('if ! manifest_publishable', 'if [ "${HAS_LIB[$crate]:-true}" != "true" ]', 'if [ -z "$base" ]', 'if [ "$version" = "$base" ]'):
        assert mark_at < loop.index(gate), gate
