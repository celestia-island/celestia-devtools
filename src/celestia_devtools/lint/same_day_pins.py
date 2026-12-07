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

*A registry the check cannot reach is a REFUSAL, not a skip.* This used to be
fail-open — WARN, skip the package, still print `ok: … all pinned`, exit 0 — on
the reasoning that a registry outage must not turn every merge red. That
reasoning stopped holding when chest #2942 removed the post-merge workflow: the
pre-merge gate is now the only net, so `ok` with zero packages answered means a
green line that certifies nothing. Two branches therefore refuse the run and name
the packages that went unjudged: a registry that cannot be reached, and a version
the registry answers for but carries no publish time (either way the run has not
judged it). Both print no `ok:` line, exit 3, and name the packages;
`celestia-devtools same-day-pins` on a laptop without network reds too: it
cannot tell what is fresh either.

*Exit codes:* ``0`` clean, ``1`` missing pin(s), ``2`` usage / unreadable
workspace file (no window to check against), ``3`` a registry query failed —
pins could not be certified (never a silent pass).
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
    between the key and the first item are skipped by :func:`_exclude_entries`,
    which is why the block pattern takes every indented line.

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
        for entry in _exclude_entries(m.group(1)):
            exclude.update(_selector_pins(entry))

    return window_min, exclude

#: One ``- <value>`` entry: the dash, the rest of the line, and its indentation
#: (which is what the block body below is measured against).
_EXCLUDE_ITEM = re.compile(r"""^(?P<indent>[ \t]+)-[ \t]+(?P<value>.*?)[ \t]*$""")
#: A block scalar's header: ``>-`` / ``|`` / ``>2-`` and friends, optionally
#: followed by a comment. The chomping and indentation indicators are read (the
#: ``-`` decides whether a trailing newline stays on the value); the header's
#: other digits only shift the margin, which the block below derives by itself.
_BLOCK_HEADER = re.compile(r"^(?P<folded>[>|])(?P<strip>-?)(?:\d[+-]?|[+-]\d)?(?:[ \t]+#.*)?$")

def _exclude_entries(block: str) -> list[str]:
    """Every exclude ENTRY in the ``minimumReleaseAgeExclude:`` block, joined.

    A state machine rather than one regex per line, because YAML puts two very
    different things in this block's sequence items and a line-at-a-time read
    loses both (the #353 review found them on live data):

    * **A plain scalar may carry spaces.** ``- brace-expansion@2.1.7 || 5.0.12``
      (wowsp, 2026-12-05) is a legal unquoted entry whose ``#353`` pin regex —
      third alternative ``[^#\\s]+`` — could not match, so the WHOLE line was
      dropped and both pins read as absent. A plain scalar runs to a
      space-separated ``#`` and stops; that is the only rule it needs.
    * **A block scalar puts the value on the lines BELOW** — ``- >-`` then an
      indented line — so the value is collected until the indentation returns
      to the item level, then folded: ``>`` joins the lines with spaces, ``|``
      keeps them, and the header's ``-`` drops the trailing newline. The
      markers themselves are never a value: reading the entry as its header
      gave the pin ``'>-'`` and ignored the selector pnpm had just accepted
      (wowsp's ayane-shaped file), a false MISSING on real data.

    The result is what pnpm's own config loader hands the release-age gate, so
    a selector pnpm accepts is read the same way here — and one it REJECTS
    stays rejected, which is the other half of the contract:
    ``corepack pnpm@11.18.0 install --lockfile-only`` answers a folded block
    that lost its separator with ``ERR_PNPM_INVALID_MINIMUM_RELEASE_AGE_EXCLUDE:
    Invalid versions union``, so a fold may never manufacture a legal pin.
    :func:`_is_pin_text` is where that is enforced (a space inside a segment is
    not a pin), not here: this function reports what the file says.
    """
    entries: list[str] = []
    lines = block.splitlines()
    i = 0

    while i < len(lines):
        line = lines[i]
        i += 1

        if not line.strip() or line.lstrip().startswith("#"):
            continue

        item = _EXCLUDE_ITEM.match(line)

        if not item:
            continue

        value = item.group("value")
        header = _BLOCK_HEADER.match(value)

        if not header:
            entries.append(_plain_value(value))
            continue

        item_indent = len(item.group("indent"))
        body: list[str] = []

        while i < len(lines):
            body_line = lines[i]
            stripped = body_line.strip()
            indent = len(body_line) - len(body_line.lstrip())

            # A comment inside the block is not content; YAML drops it.
            if stripped and stripped.startswith("#") and (indent > item_indent):
                i += 1
                continue

            # Back at the item level (or the next key): the block is over. A
            # blank line is a paragraph break for `>` and nothing for `|`; it is
            # kept and left to the fold either way.
            if stripped and (indent <= item_indent):
                break

            body.append(stripped)
            i += 1

        if not body:
            continue

        entries.append(_fold_block(body, folded = header.group("folded") == ">", strip = header.group("strip") == "-"))

    return entries

def _fold_block(body: list[str], *, folded: bool, strip: bool) -> str:
    """One block scalar's text: ``>`` folds, ``|`` keeps, ``-`` strips.

    ``>` folds a line break into a space but keeps TWO of them as one, so a
    blank line is a paragraph break — the same rule YAML's own reader applies
    to a folded scalar.
    """

    if folded:
        paragraphs: list[list[str]] = [[]]

        for line in body:
            if line:
                paragraphs[-1].append(line)
            elif paragraphs[-1]:
                paragraphs.append([])

        joined = "\n".join(" ".join(paragraph) for paragraph in paragraphs if paragraph)
    else:
        joined = "\n".join(body).rstrip("\n")

    return joined if strip else joined + "\n"

def _plain_value(raw: str) -> str:
    """A sequence item's plain or quoted scalar, without its comment.

    A ``#`` that starts a token ends a plain scalar (YAML's own rule: a comment
    must be separated by whitespace); inside a quoted scalar it is a character.
    """
    value = raw.strip()

    if value[:1] in ("'", '"'):
        quote_char = value[0]
        end = value.find(quote_char, 1)

        # An escaped quote inside a double-quoted scalar: walk to the close.
        while (quote_char == '"') and (end > 0) and (value[end - 1] == "\\"):
            end = value.find(quote_char, end + 1)

        if end > 0:
            inner = value[1:end]

            return inner.replace("''", "'") if quote_char == "'" else inner.replace('\\"', '"')

        return value[1:]

    return re.split(r"[ \t]#", value, maxsplit = 1)[0].strip()

def _is_pin_text(segment: str) -> bool:
    """Whether one selector segment is spelled as a single pin token.

    Whitespace anywhere means it is not: a selector's segments are separated by
    ``||`` and nothing else, so a space or a line break inside one is leftover
    layout, never a version (see :func:`_selector_pins`).
    """

    return bool(segment) and not re.search(r"\s", segment)

def _selector_pins(entry: str) -> set[str]:
    """Every exact pin one exclude entry names.

    pnpm accepts a combined selector — ``'@celestia-island/hikari@0.55.34 ||
    0.55.53 || 0.55.543'`` — in which every ``||``-separated segment is a pin
    in its own right, and the bare-family-name prefix carries over to each
    version-only segment. wowsp keeps one such line with fifty-six versions and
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

    Each segment must be a single token (``_is_pin_text``): one that still
    carries a SPACE — ``"ayane@0.3.6 0.3.7"``, the fold of a block scalar that
    lost its separator, which pnpm refuses as ``Invalid versions union`` — names
    no version pnpm would accept, so it is dropped rather than returned as a
    string that can never match a lockfile version. The fold text is
    deliberately exactly what YAML makes of it (the separator has to survive a
    wrap, not the layout); this check is what keeps a workspace pnpm rejects
    from reading as a pin.

    A line break is the layout's, not the selector's. ``a@1 ||`` and ``a@2`` on
    two lines are the two pins the separator names; ``|-`` over ``ayane@0.3.6``
    and then ``0.3.7`` names the first pin and leaves the bare tail inert (it
    is the shape pnpm rejects).
    """
    segments: list[tuple[str, bool]] = []

    for line in entry.split("\n"):
        parts = line.split("||")

        for at, part in enumerate(parts):
            # A separator keeps the pin it ends (`a@1 ||` + `a@2` is two pins,
            # not one). A break with no separator after it split a segment from
            # the inside: its tail belongs to no package.
            segments.append((part.strip(), at < (len(parts) - 1)))

    if len(segments) == 1:
        return {segments[0][0]} if _is_pin_text(segments[0][0]) else set()

    first, *rest = segments
    pins = {first[0]} if _is_pin_text(first[0]) else set()

    if not _is_pin_text(first[0]) or not first[1]:
        # A tail the break split off a pin belongs to no package; it is only a
        # version-only segment when a SEPARATOR handed it over.
        return pins

    # A scoped name carries its own ``@`` — rsplit, not split.
    if "@" in first[0]:
        name = first[0].rsplit("@", 1)[0] + "@"

        for part, _ in rest:
            if _is_pin_text(part):
                pins.add(name + part if "@" not in part else part)
    else:
        pins.update(part for part, _ in rest if _is_pin_text(part))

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

#: How many versions of ONE package the prunable tail spells out before it
#: folds the rest into ``(+N more)``.
_PRUNABLE_SHOWN = 5

def _version_sort_key(version: str) -> list[tuple[int, object]]:
    """A totally-ordered key for a version string: numeric segments sort as
    numbers, anything else as text after them, and the two never meet."""
    # The predicate must be exactly "int() will succeed", and that is
    # `isdecimal()`, not `isdigit()`: 128 Unicode code points (`²`, `①`, `⑴`
    # …) carry the digit property but are not decimal digits, so `isdigit()`
    # admits them and `int()` raises (R5 S2 — the fourth entry into the same
    # crash). `re.fullmatch(r"[0-9]+")` would be too narrow: it demotes the
    # decimal digits `int()` does accept (`١٢٣`, `１２３`) to text order. The
    # length guard stays beside it: CPython refuses a literal of more than
    # 4300 digits, which `isdecimal()` alone does not catch (R4 S2).
    return [(0, int(part)) if (part.isdecimal() and (len(part) <= 4300)) else (1, part) for part in re.split(r"[.\-+]", version)]

def _pin_parts(pin: str) -> tuple[str, str]:
    """``(package, version)`` for one exclude pin — ``(pin, "")`` for a bare name.

    The split is on the **version** ``@``, never on the scope's: a scoped
    package is spelled ``@celestia-island/hikari@0.55.548`` and a bare scoped
    name ``@celestia-island/hikari``, so the ``@`` that separates the two parts
    is the LAST one and only when it is not the leading character. Reading the
    whole pin with ``rpartition("@")`` gave a bare scoped name the package
    ``""`` and the version ``"celestia-island/hikari"`` (0721 PR #83 R2), and
    two bare names then folded into one pseudo-line whose "package" was
    ``", celestia-island/tairitsu-transport"`` — a pair of naked names a reader
    would take for genuinely prunable pins. A real package is never empty, so
    the empty left side is exactly the case that says "this is a name, not a
    pin".
    """
    name, at, version = pin.rpartition("@")

    # `at` empty: no `@` at all. `name` empty: the only `@` is the scope's own
    # — a bare name prints as itself, once (R4 S3: the old shape doubled it).
    return (name, version) if (at and name) else (pin, "")

def _prunable_lines(gone: set[str]) -> list[str]:
    """The prunable tail: one line per PACKAGE, the long tail folded.

    One combined exclude entry can own dozens of inert pins — wowsp's hikari
    line carries over fifty — so listing each on its own put ~60 lines of
    housekeeping at the end of every report. The report reads head to tail and
    the actionable part (the MISSING block) comes first, so a wall of prunable
    lines does not hide it; what it does do is make the useful part of the
    output the shortest part. One line per package keeps the names, which are
    what a prune decision needs, and folds the tail a reader has already seen
    counted.

    A pin always carries a package; should one ever not, it groups under its
    own text rather than disappearing, because the "how many are inert" answer
    must not change with the printing shape. Which is which is
    :func:`_pin_parts`' question, not this printer's: splitting here on
    ``rpartition("@")`` made a scoped BARE name group under ``""`` (0721 PR #83
    R2).
    """
    by_package: dict[str, list[str]] = {}

    for pin in gone:
        name, version = _pin_parts(pin)
        by_package.setdefault(name, []).append(version)

    lines: list[str] = []

    for name in sorted(by_package):
        # Numeric order, so 0.55.99 reads before 0.55.100, and every key is
        # comparable: a prerelease tail (`7.29.1-beta.1`) or a quoted selector
        # that survived into a pin makes a segment non-numeric, and mixing
        # `int` and `str` at one position raises `TypeError` — which turned a
        # refusal (rc 3) into a crash (R3 S2).
        versions = sorted(by_package[name], key = _version_sort_key)

        # An `@`-less pin prints as itself, once; a package prints as
        # `name@versions` (and a package whose only versions are empty shows
        # `?`, the "no readable version" mark).
        if versions == [""]:
            lines.append(f'  - "{name}"')
            continue

        # A bare name is not a version, so it must never fold into the
        # version slots. Grouping by the correct package name put a bare name
        # in the same bucket as its exact pins, where the empty version slot
        # vanished behind the `if version` filter — the bare name disappeared
        # from the prunable tail entirely (and `(+N more)` counted it).
        # MUT:bare-name-folded-into-versions and MUT:bare-name-counted redden
        # the width assertions in the printer's tests.
        bare = "" in versions
        versions = [version for version in versions if version]
        if versions:
            shown = ", ".join(versions[:_PRUNABLE_SHOWN])
            more = len(versions) - _PRUNABLE_SHOWN
            suffix = f" (+{more} more)" if more > 0 else ""
            lines.append(f'  - "{name}@{shown}{suffix}"')
        if bare:
            lines.append(f'  - "{name}"')

    return lines

#: What a failed registry query raises: the exception is returned alongside the
#: ``None`` so the caller can say WHY, rather than folding every failure into
#: one sentence (`Connection refused` and `404 for an unpublished name` are
#: different problems for whoever has to fix them).
def _published(registry: str, name: str) -> tuple[dict[str, str] | None, str]:
    """``(time table, "")`` for one package, or ``(None, why)`` on failure.

    ONE request per package name — the fresh/missing decision needs only the
    publish times of the versions the lockfile already names, and the packument
    carries every one of them.

    A failure is RETURNED, not swallowed. It used to be a WARN plus a skip: the
    run then went on to print `ok: N celestia entries, 0 fresh, all pinned` and
    exit 0, so an unreachable registry certified "nothing fresh" and the merge
    gate let the PR through (chest #2942 R2 found this after it deleted the
    post-merge workflow — the gate is now the only net). A check that could not
    reach the registry has not checked anything, and saying so is the whole
    difference between a green line and a green line that means something.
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
    except Exception as exc:  # noqa: BLE001 — any failure is a refusal, named
        return None, f"{type(exc).__name__}: {exc}"

    times = meta.get("time") if isinstance(meta, dict) else None

    return (times if isinstance(times, dict) else {}), ""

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

    unjudged: dict[str, str] = {}

    for name, versions in sorted(by_package.items()):
        times, why = _published(base, name)

        if times is None:
            out.lines.append(f"WARN: registry query failed for {name}: {why}")
            unjudged[name] = f"registry unreachable: {why}"
            continue

        for version in sorted(versions):
            published_raw = times.get(version)

            if not published_raw:
                # A version the lockfile resolves but the registry has no
                # publish time for is a version the run cannot judge — same
                # verdict as an unreachable registry (R2 S2: this branch used
                # to WARN and skip, so a package whose `time` map lacked the
                # key still reached `ok:`). MUT:no-publish-time-skip — revert
                # to WARN+skip and the missing-time case reds.
                out.lines.append(f"FAIL: {name}@{version} has no registry publish time — cannot certify it")
                unjudged[name] = "no publish time in the registry answer"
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
        out.lines.extend(_prunable_lines(gone))

    out.pins = len(lock_versions)

    if unjudged:
        # A refusal, not a note: the packages whose pins could not be judged may
        # be exactly the ones a pickup just landed on. `ok:` is never printed
        # when part of the lockfile went unread — a partial answer that reads as
        # a whole one is worse than no answer (MUT:registry-failure). Exit 3
        # keeps "the check could not run" apart from "the check ran and found
        # missing pins" (1) and "no workspace to check" (2).
        out.lines.append("")
        out.lines.append(f"FAIL: cannot certify pins — {', '.join(unjudged)} went unjudged (registry unreachable or no publish time)")

        for name, why in unjudged.items():
            out.lines.append(f"  {name}: {why}")

        out.lines.append("")
        out.lines.append("Those packages went unjudged; refusing rather than reporting ok. Retry when the registry answers.")
        out.ok = 1 if out.missing else 3
    elif out.missing:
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
