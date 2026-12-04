#!/usr/bin/env python3
"""Fail when a same-day ``@celestia-island/*`` pickup is missing its pin.

*Why this exists:* the recurring failure mode (``_ledger/known-live-issues.md``
L14394, 2026-11-17 ×3 and again on 2026-12-04) is a pickup that bumps
``pnpm-lock.yaml`` to an ``@celestia-island/*`` version published minutes ago,
while ``pnpm-workspace.yaml``'s ``minimumReleaseAgeExclude`` never learns about
it. pnpm's own supply-chain gate then refuses the **whole** install —
``ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION`` on every build tick — with nothing on
the trunk rolling until someone adds one line.

The rule: every ``@celestia-island/*`` version in the lockfile that was
published within the ``minimumReleaseAge`` window must appear verbatim
(``"@celestia-island/<name>@<version>"``) in ``minimumReleaseAgeExclude``. The
bare family name does **not** exempt the lockfile verification pass; the exact
pin is the only form that does. Versions past the window are exempt (pnpm's
gate would admit them anyway); exclude pins whose version no longer appears in
the lockfile are reported as *prunable* — a note, never a failure.

*Where the rule is enforced:* this module is the single implementation. It
runs as its own command (``celestia-devtools same-day-pins``), it is called by
``pr-merge-gate`` as the lockfile gate on a PR that touches ``pnpm-lock.yaml``,
and the chest repository's ``scripts/check_same_day_pins.py`` (the
``same-day-pin-lint`` workflow) is a shim forwarding here. Before that lift the
only enforcement point was that workflow — post-merge — so on 2026-12-04 three
consecutive chest commits piled onto a lockfile that was already known-red and
the build engine died for ~60 ticks.

*Semantics preserved from the chest script* (it is the proven form): both YAML
files are parsed with narrow regexes rather than a YAML dependency (the lockfile
is generated, never hand-edited, and its shapes are fixed); the registry is
queried over plain HTTPS with **one request per package name**; the three
states are *fresh* (inside the window), *missing* (fresh without its pin) and
*prunable* (pinned but no longer resolved); ``--window-minutes`` overrides the
window read from ``pnpm-workspace.yaml``.

*Failure copes with the network:* a registry query that fails, or a version
with no publish time, prints a WARN and is skipped. That is fail-open by
deliberate choice — the check exists to catch a pickup nobody pinned, and a
registry outage must not turn every merge red. The WARN lines are the evidence
that a green line may not have covered everything.

*Exit codes:* ``0`` clean, ``1`` missing pin(s), ``2`` usage / unreadable
workspace file (no window to check against — never a silent pass).
"""

from __future__ import annotations
import argparse
import json
import re
import sys
import urllib.request
from urllib.parse import quote
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

# A line sink for WARN / report lines; ``Callable`` is imported above so the
# alias can sit with the other module-level names.
line_sink = Callable[[str], None]
#: File content by name (``pnpm-lock.yaml`` / ``pnpm-workspace.yaml``) — the
#: caller decides which snapshot answers.
reader = Callable[[str], str]

LOCK_FILE = "pnpm-lock.yaml"
WORKSPACE_FILE = "pnpm-workspace.yaml"
DEFAULT_REGISTRY = "https://registry.npmjs.org"
SCOPE = "@celestia-island/"
# Optional test/offline seam: ``(url, timeout) -> parsed registry document``.
# ``None`` means "use urllib". Kept a module-level hook rather than a parameter
# of every helper so the CLI needs no flag for it and the gate — which passes
# no fetcher at all — always speaks to the real registry.
_fetch_json: Callable[[str], dict] | None = None

@dataclass
class result:
    """Everything one run learned — the exit code, the lines, and the counts.

    ``lines`` is the full human report (the CLI prints it, the gate quotes the
    MISSING PIN lines and the actionable hint), ``ok`` is the exit code the
    chest script returned, and ``missing`` / ``fresh`` / ``pins`` are exposed so
    a caller can act on the pins themselves instead of re-parsing prose.
    """

    ok: int = 0
    lines: list[str] = field(default_factory = list)
    missing: list[str] = field(default_factory = list)
    fresh: list[str] = field(default_factory = list)
    pins: int = 0

    def hint(self) -> list[str]:
        """The copy-pasteable fix: one ``- "<name>@<version>"`` per missing pin."""
        return [f'add to minimumReleaseAgeExclude: - "{pin}"' for pin in self.missing]

    def ok_and_lines(self) -> tuple[int, list[str]]:
        """The public ``(exit code, lines)`` pair :func:`check` returns."""
        return self.ok, list(self.lines)

def parse_workspace(path: Path) -> tuple[int, set[str]]:
    """``(window_minutes, exclude_pins)`` read from a workspace file on disk."""
    return parse_workspace_text(path.read_text(encoding = "utf-8"), label = str(path))

def parse_workspace_text(text: str, *, label: str = WORKSPACE_FILE) -> tuple[int, set[str]]:
    """``(window_minutes, exclude_pins)`` from the workspace file's TEXT.

    Text rather than a path because the merge gate judges the PR HEAD's
    snapshot (``git show <head>:pnpm-workspace.yaml``), never the working tree:
    a checkout parked on another commit would otherwise answer for a tree
    nobody reviewed (R2 S0). ``label`` is only what the refusal names.

    A missing ``minimumReleaseAge`` is an error, not a pass: without the window
    there is nothing to judge freshness against, and pnpm's own comment in the
    chest file is explicit that the exclude list is inert unless the window is
    set. The exclude block runs until the first non-indented line; comment lines
    between the key and the first item are captured and ignored by the pin
    regex, which is why the block pattern takes every indented line.

    An exclude entry may be a bare family name (``@celestia-island/hikari``) as
    well as an exact pin. A bare name exempts the RANGE, not any resolved
    version: :func:`run` matches a fresh pin against the exact-pin set only.
    """
    m = re.search(r"^minimumReleaseAge:\s*(\d+)\s*$", text, re.M)

    if not m:
        raise ValueError(f"{label} has no minimumReleaseAge — nothing to check against")

    window_min = int(m.group(1))
    m = re.search(r"^minimumReleaseAgeExclude:\s*\n((?:[ \t]+.*\n?)*)", text, re.M)
    exclude: set[str] = set()

    if m:
        # Three quoting forms, matched explicitly: the chest list mixes
        # double-quoted exact pins with single-quoted bare family names, and a
        # strip-the-trailing-quote shape (`"?(\S+)"?`) needs a closing quote
        # that a bare entry does not have, so it read `'@celestia-island/x'`
        # as the pin `'@celestia-island/x'` (quotes included) and reported it
        # prunable on every run.
        for line in m.group(1).splitlines():
            pin = re.match(r"""^[ \t]+-\s*(?:"([^"]+)"|'([^']+)'|([^#\s]+))\s*(?:#.*)?$""", line)

            if pin:
                exclude.update(_selector_pins(next(group for group in pin.groups() if group is not None).strip()))

    return window_min, exclude

def _selector_pins(entry: str) -> set[str]:
    """Every exact pin one exclude entry names.

    pnpm accepts a combined selector — ``'@celestia-island/hikari@0.55.34 ||
    0.55.53 || 0.55.543'`` — in which every ``||``-separated segment is a pin
    in its own right, and the bare-family-name prefix carries over to each
    version-only segment. wowsp keeps one such line with sixty-odd versions and
    ayane another; reading the entry as one string reported the freshly
    appended version as ``MISSING PIN`` and refused a PR whose pin pnpm itself
    accepts (wowsp #2166, the first live run of the lockfile gate). A bare
    family name stays what it was — one entry, no version — because the gate
    treats it as a non-pin anyway (chest #2936 R2: the bare name does not
    exempt a same-day pickup). One edge is real: a segment that carries its
    own ``name@version`` is taken verbatim, so ``a@1 || b@2 || 3`` is
    ``{a@1, b@2, a@3}`` — the version-only tail inherits the FIRST segment's
    package. A bare family name as the first segment cannot occur in pnpm
    (a version-only segment would belong to no package and the workspace is
    rejected before any gate reads it); should it ever arrive, the tail comes
    back as ``'@0.55.543'`` — an inert string that never matches — and the
    test pins that so the shape stays documented rather than surprising.
    """
    entry = entry.strip()

    if "||" not in entry:
        return {entry}

    first, *rest = (part.strip() for part in entry.split("||"))
    pins = {first}

    # A scoped name carries its own ``@`` — rsplit, not split.
    if "@" in first:
        name = first.rsplit("@", 1)[0] + "@"

        for part in rest:
            if part and ("@" not in part):
                pins.add(name + part)
            elif part:
                pins.add(part)
    else:
        pins.update(part for part in rest if part)

    return pins

def packages_section(text: str) -> str:
    """The ``packages:`` part of a pnpm lockfile, and nothing else.

    pnpm writes ``importers:`` first — one entry per workspace package, each
    listing its dependencies as **bare names** with a ``version:`` line below —
    and only then the ``packages:`` section whose keys carry the resolved
    ``name@version``. Scanning the whole file read an importer's bare
    ``'@celestia-island/kirino':`` as if it were a versioned key, produced the
    pseudo-version ``hikari`` / ``kirino``, asked the registry for its publish
    time (it will never have one) and — the expensive half — never checked the
    importer's REAL ``version: 0.7.5`` line, so a same-day kirino pickup could
    sail through. Found in review (R2 S2-1) on chest's own lockfile.

    Returns ``""`` when the file has no ``packages:`` section (an empty
    workspace), which yields no pins rather than an exception: "nothing
    resolved" is a valid answer, and the CLI's own "14 celestia entries"
    summary is what shows the difference.
    """
    m = re.search(r"^packages:\s*$", text, re.M)

    if not m:
        return ""

    rest = text[m.end():]
    # The section ends at the next column-0 key (`snapshots:`, `overrides:` …).
    end = re.search(r"^\S", rest, re.M)

    return rest[: end.start()] if end else rest

def lock_celestia_versions(path: Path) -> set[str]:
    """Every ``@celestia-island/<name>@<version>`` the ``packages:`` section resolves.

    Packages-section keys carry a peer-resolution suffix inside parentheses
    (``...@0.55.416(@types/three@…)``); it is stripped because the exclude list
    and the registry both speak plain ``name@version``. Keys are matched one
    indent level in (pnpm writes them under a one-space ``packages:`` body), so
    a deeper ``dependencies:`` map — if a future lockfile format ever nests
    one — cannot be mistaken for a resolution either.
    """

    return lock_celestia_versions_text(path.read_text(encoding = "utf-8"))

def lock_celestia_versions_text(text: str) -> set[str]:
    """The same read from TEXT — the head snapshot the gate judges."""
    section = packages_section(text)
    pins = set()

    for raw in re.findall(r"^[ ]{1,3}'(@celestia-island/[^':]+)':", section, re.M):
        pins.add(raw.split("(", 1)[0])

    return pins

def prune_candidates(lock_versions: set[str], exclude: set[str]) -> set[str]:
    """Exclude pins whose version is no longer in the lockfile at all."""

    return {pin for pin in exclude if pin not in lock_versions}

def _published(registry: str, name: str, wait: line_sink | None) -> dict[str, str] | None:
    """The registry's ``time`` table for one package, or ``None`` on failure.

    ONE request per package name — the fresh/missing decision needs only the
    publish times of the versions the lockfile already names, and the packument
    carries every one of them.
    """

    # A scoped name keeps its leading ``@``, which the registry spells as
    # ``%40``. urllib sends the literal ``@`` fine (it read @celestia-island/*
    # correctly in the live runs), but a proxy or a mirror may normalise it, so
    # the percent-encoded form is used explicitly.
    url = f"{registry.rstrip('/')}/{quote(name, safe = '')}"

    try:
        if _fetch_json is not None:
            meta = _fetch_json(url)
        else:
            with urllib.request.urlopen(url, timeout = 30) as resp:  # noqa: S310 - fixed https registry
                meta = json.load(resp)
    except Exception as exc:  # noqa: BLE001 — the check must say WHY it skips
        if wait is not None:
            wait(f"WARN: registry query failed for {name}: {exc}")

        return None

    times = meta.get("time") if isinstance(meta, dict) else None

    return times if isinstance(times, dict) else {}

def check(root: Path, *, registry: str | None = None, window_minutes: int | None = None, emit: line_sink | None = None, read: reader | None = None) -> tuple[int, list[str]]:
    """Run the pin check over ``root``; ``(exit code, report lines)``.

    ``root`` is the repository tree holding ``pnpm-lock.yaml`` and
    ``pnpm-workspace.yaml`` — never a hard-coded path, so the same check serves
    every family repository and any worktree of one. ``registry`` overrides the
    npm registry base URL; ``window_minutes`` overrides the window read from
    the workspace file (the chest script's ``--window-minutes``).
    """
    return run(root, registry = registry, window_minutes = window_minutes, emit = emit, read = read).ok_and_lines()

def _disk_reader(name: str, label: str) -> str:
    """Read one of the two files the GATE judges from a plain tree.

    This module does not know what a review is worth — which snapshot is
    authoritative (the working tree, a stash, a merged-tip, ``git show <head>``)
    belongs to the caller. :func:`celestia_devtools.vcs.pr_gate` passes a
    reader over the PR's head so the verdict describes the commit being merged;
    the CLI passes this one. Either way a refusal names what it could not read.
    """
    return Path(label).read_text(encoding = "utf-8")

def run(root: Path, *, registry: str | None = None, window_minutes: int | None = None, emit: line_sink | None = None, read: reader | None = None) -> result:
    """Same as :func:`check` but returns the :class:`result` with its counts.

    ``read(name)`` returns the CONTENT of one of the two files. When it is
    omitted, ``root`` is read from disk (the CLI's lane). The merge gate
    supplies a reader over the PR head instead — see :func:`_disk_reader`.
    """
    root = Path(root)
    read = read or (lambda name: _disk_reader(name, str(root / name)))

    try:
        window_min, exclude = parse_workspace_text(read(WORKSPACE_FILE), label = f"{root}/{WORKSPACE_FILE}")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return result(ok = 2, lines = [f"FAIL: {exc}"])

    if window_minutes is not None:
        window_min = window_minutes

    try:
        lock_versions = lock_celestia_versions_text(read(LOCK_FILE))
    except (OSError, UnicodeDecodeError) as exc:
        return result(ok = 2, lines = [f"FAIL: cannot read {root}/{LOCK_FILE}: {exc}"])

    base = registry or DEFAULT_REGISTRY
    by_package: dict[str, set[str]] = {}

    for pin in lock_versions:
        name, _, version = pin.rpartition("@")
        by_package.setdefault(name, set()).add(version)

    cutoff = datetime.now(timezone.utc) - timedelta(minutes = window_min)
    out = result()

    for name, versions in sorted(by_package.items()):
        times = _published(base, name, out.lines.append)

        if times is None:
            continue

        for version in sorted(versions):
            published_raw = times.get(version)

            if not published_raw:
                out.lines.append(f"WARN: {name}@{version} has no registry publish time; skipping")
                continue

            published = datetime.fromisoformat(published_raw)
            pin = f"{name}@{version}"

            if published >= cutoff:
                out.fresh.append(pin)

                if pin not in exclude:
                    out.missing.append(pin)

    for pin in out.fresh:
        state = "PINNED" if pin in exclude else "MISSING PIN"
        out.lines.append(f"  fresh: {pin} [{state}]")

    if out.missing:
        out.lines.append("")
        out.lines.append("FAIL: same-day @celestia-island/* versions without a pin —")

        for pin in out.missing:
            out.lines.append(f'  add to minimumReleaseAgeExclude:\n  - "{pin}"')

        out.lines.append("")
        out.lines.append("Without the pin the supply-chain gate refuses the whole install and nothing on master rolls.")

    gone = prune_candidates(lock_versions, exclude)

    if gone:
        out.lines.append("")
        out.lines.append("prunable (window closed, pin inert — prune at leisure):")

        for pin in sorted(gone):
            out.lines.append(f'  - "{pin}"')

    out.pins = len(lock_versions)

    if out.missing:
        out.ok = 1
    else:
        out.lines.append("")
        out.lines.append(f"ok: {len(lock_versions)} celestia entries, {len(out.fresh)} fresh, all pinned")

    if emit is not None:
        for line in out.lines:
            emit(line)

    return out

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog = "celestia-devtools same-day-pins", description = "Fail when a same-day @celestia-island/* pickup is missing its pin.")
    # `--root` with a positional fallback: the tree to judge is a natural
    # positional (`same-day-pins <path>`), and chest's pre-shim script — which the
    # workflow still invokes — took no argument at all, so both spellings have
    # to work. `--root` wins when both are given.
    ap.add_argument("root", nargs = "?", default = None, help = "repository tree holding pnpm-lock.yaml + pnpm-workspace.yaml (default: .)")
    ap.add_argument("--root", dest = "root_flag", default = None, help = "same tree, spelled as a flag (kept for callers that forward arguments)")
    ap.add_argument("--registry", default = DEFAULT_REGISTRY, help = "npm registry base URL")
    ap.add_argument("--window-minutes", type = int, default = None, help = "override minimumReleaseAge (default: read from pnpm-workspace.yaml)")
    args = ap.parse_args(argv)
    root = Path(args.root_flag or args.root or ".")

    if not (root / WORKSPACE_FILE).is_file():
        print(f"FAIL: no {WORKSPACE_FILE} under {root} — this tree does not carry a release-age gate, so there is nothing to check (refusing rather than reporting ok)", file = sys.stderr)
        return 2

    code, lines = check(root, registry = args.registry, window_minutes = args.window_minutes)

    for line in lines:
        print(line)

    return code

if __name__ == "__main__":
    sys.exit(main())
