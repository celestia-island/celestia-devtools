#!/usr/bin/env python3
# AI-generated with DeepSeek Harness (deepseek-v4.1-flash-1017); directed and reviewed by the lead agent — SySL-1.0 §2.3 disclosure.
"""Fail a PR that changes a committed snapshot's sources without the snapshot.

*Why this exists (``_ledger/known-live-issues.md`` L14500):* arona PR #644
「🔒 Revoke the refresh credential on sign-out.」 changed
``packages/webui/src/App.tsx`` and ``host.ts`` but did not rebuild the committed
web bundle ``crates/arona-ui-assets/dist/**``. The engine embeds that dist, so
``master``'s console silently kept the old sign-out path while every gate stayed
green — the third occurrence of the same shape (#611 / #612 in the same
repository were the first two). Nothing was *missing*: arona already shipped
``scripts/check_ui_assets_fresh.py``, which refuses exactly this. It was an
author-run script, so #644's verify line said ``gates=4`` and nothing ran it.
A rule that depends on the author remembering is not a gate; this module is the
machine check the merge gate runs instead.

*The rule.* A repository root may carry ``derived-artifacts.toml`` declaring
committed build outputs and the sources they are built from::

    [[artifact]]
    name = "console"
    sources = ["packages/webui/**", "packages/ui/**"]
    exclude = ["**/*.test.ts", "**/__snapshots__/**"]
    output = ["crates/arona-ui-assets/dist/**"]

For every ``[[artifact]]``: when the PR changes at least one path under
``sources`` (minus ``exclude``) and no path under ``output``, the snapshot is
stale and the merge is refused. Renamed and removed paths count — they are
changes to the sources, and a rebuild has to follow them either way.

*Read the manifest AT THE BASE COMMIT, never at the head.* The manifest is what
decides which PRs are judged, so reading it from the head would let a PR delete
(``git rm derived-artifacts.toml``) or narrow the entry it is judged by, and
merge green. Reading the base commit makes the rule a property of the branch a
PR lands on: one PR cannot disable the gate for itself, only for everybody
after it — which is a reviewed change to a reviewed file, visible in a diff,
not a side effect of the PR that needed the exception. The price is that a PR
which *adds* the manifest is not judged by it yet (it is judged by the base's
copy, which may have none); that is the correct direction and the merge gate
announces it.

*Fail-closed everywhere else.* A manifest that cannot be read (transport),
that is not valid TOML, that names an unknown key, that declares an entry
without a ``name`` / ``sources`` / ``output``, or that declares no
``[[artifact]]`` at all is a REFUSAL with the gate's category, not a skip: the
only shape that is a skip is "there is no manifest at the base", and that skip
is printed. A repository that has not opted in is not judged, which is why the
absence is a skip rather than a green line over a rule that was never in play.

*Where the rule is enforced:* this module is the single implementation. The
merge gate (``celestia-devtools pr-merge-gate``) feeds it the PR's changed paths
and the manifest text and turns its verdict into refusals; the command
``celestia-devtools derived-artifacts`` checks a local tree — a PR's file list
and a manifest on disk — so an author can run the same rule before opening a
PR. Only GitHub and no checkout is what the merge gate needs: it must work on
any machine, including the one that only merges.

*Exit codes:* ``0`` clean (or nothing to judge), ``1`` a refused artifact,
``2`` usage — the manifest or the file list could not be read or validated
(never a silent pass).
"""

from __future__ import annotations
import argparse
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

#: The manifest filename, at the repository root of every participating
#: repository. One name, so the merge gate's contents read and this module's
#: disk read can never disagree about which file declares the rule.
MANIFEST_NAME = "derived-artifacts.toml"

#: The one table key a manifest may carry, and the key set every entry may use.
#: Both are closed on purpose: a typo (``sourcse = [...]``) would otherwise read
#: as "no sources declared" — an entry that judges nothing, silently — and a
#: misspelled ``exclude`` would keep test fixtures in the rule's reach.
TABLE_KEY = "artifact"
ENTRY_KEYS = frozenset({"name", "sources", "exclude", "output"})
#: Optional entry keys, i.e. the ones an entry may leave out: ``exclude``.
OPTIONAL_ENTRY_KEYS = frozenset({"exclude"})

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2

def glob_match(pattern: str, path: str) -> bool:
    """``fnmatch``-style with ``**`` crossing directories; case-sensitive.

    ``pathlib``/``fnmatch`` alone are wrong for git paths in two opposite ways —
    :func:`fnmatch.fnmatch` lets ``*`` cross ``/`` (so ``a/*`` would match
    ``a/b/c``), and :meth:`pathlib.PurePath.match` anchors at the tail (so
    ``a/**`` would not match ``a/b/c``). Both directions produce a gate that
    judges the wrong files, so the rule is written out here:

    * ``**`` matches zero or more path segments: ``a/**`` matches ``a/b/c`` and
      ``a/b`` but NOT ``a`` (it needs at least the trailing separator);
    * ``*`` and ``?`` stay inside one segment (``[seq]`` too — the same
      character classes :mod:`fnmatch` accepts);
    * a leading ``/`` is not special: ``/a/b`` and ``a/b`` are the same pattern;
    * matching is case-sensitive (git paths are).

    Translation to a regular expression rather than a segment walk so that a
    pattern like ``**/*.test.ts`` keeps fnmatch's meaning for the ``*``.
    """
    return _compile(pattern).match(_normalise(path)) is not None

_COMPILED: dict[str, "re.Pattern[str]"] = {}

def _normalise(path: str) -> str:
    """A manifest glob or a git path with the leading ``/`` dropped."""
    return path.replace("\\", "/").lstrip("/")

def _compile(pattern: str) -> "re.Pattern[str]":
    """The compiled matcher for ``pattern`` (cached; the same set is reused)."""
    cached = _COMPILED.get(pattern)

    if cached is not None:
        return cached

    out: list[str] = ["^"]
    index = 0
    text = _normalise(pattern)

    while index < len(text):
        char = text[index]

        if text.startswith("**", index):
            index += 2

            # `a/**/b` also matches `a/b`: the `**` swallows the separator that
            # follows it, so `**/` becomes "(anything, ending in /)?".
            if text.startswith("/", index):
                out.append("(?:.*/)?")
                index += 1
            else:
                out.append(".*")

            continue

        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = text.find("]", index + 1)
            end = -1 if (end <= (index + 1)) else end

            if end < 0:
                out.append(re.escape(char))
            else:
                body = text[index + 1 : end]

                if body.startswith("!"):
                    body = "^" + body[1:]

                out.append("[" + body.replace("\\", "\\\\") + "]")
                index = end
        else:
            out.append(re.escape(char))

        index += 1

    out.append("$")
    compiled = re.compile("".join(out))
    _COMPILED[pattern] = compiled

    return compiled

def glob_problem(pattern: str) -> str | None:
    """Why ``pattern`` is not a usable glob, or ``None`` when it is fine.

    Two shapes are refused rather than interpreted: an unclosed ``[`` (matched
    literally by accident, which is never what a manifest author meant) and the
    empty pattern (matches nothing, so an ``output`` of ``""`` would make every
    PR that touches the sources stale forever).
    """

    if not pattern.strip():
        return "is empty"

    if pattern.count("[") != pattern.count("]"):
        return "has an unclosed '[' character class"

    return None

@dataclass(frozen = True)
class artifact:
    """One ``[[artifact]]`` entry: sources that imply the output below them."""

    name: str
    sources: tuple[str, ...]
    output: tuple[str, ...]
    exclude: tuple[str, ...] = ()

    def judge(self, paths: Sequence[str]) -> tuple[list[str], list[str]]:
        """``(changed_sources, changed_output)`` for this PR's ``paths``.

        A path is "source" when any ``sources`` glob matches it and no
        ``exclude`` glob does — exclusion is checked on the same path, in the
        order a reader would expect (include first, then prune), so a test file
        under an included directory never counts as a source change.
        """
        changed_sources = [path for path in paths if any(glob_match(glob, path) for glob in self.sources) and (not any(glob_match(glob, path) for glob in self.exclude))]
        changed_output = [path for path in paths if any(glob_match(glob, path) for glob in self.output)]

        return changed_sources, changed_output

    def refusal(self, changed_sources: Sequence[str]) -> str:
        """The stale-snapshot line, naming the count and the expected output."""
        outputs = " or ".join(self.output)

        return f'artifact "{self.name}" has {len(changed_sources)} changed source path(s) but no change under {outputs} — rebuild the committed snapshot in this PR (or declare snapshot-gate-waiver: <reason>)'

@dataclass(frozen = True)
class manifest:
    """A parsed, validated ``derived-artifacts.toml``."""

    artifacts: tuple[artifact, ...] = ()

    def judge(self, paths: Sequence[str]) -> list[tuple[artifact, list[str]]]:
        """Every stale artifact as ``(entry, changed_sources)``, in file order."""
        stale: list[tuple[artifact, list[str]]] = []

        for entry in self.artifacts:
            changed_sources, changed_output = entry.judge(paths)

            if changed_sources and (not changed_output):
                stale.append((entry, changed_sources))

        return stale


@dataclass
class report:
    """Everything one run learned: the exit code and the refusal lines."""

    ok: int = EXIT_OK
    problems: list[str] = field(default_factory = list)
    judged: int = 0

def parse_manifest(text: str, *, label: str = MANIFEST_NAME) -> tuple[manifest | None, list[str]]:
    """Parse and validate a manifest; ``(manifest, problems)``.

    Every problem is a refusal and they all come back at once — a manifest with
    two typos reports two, so one round of thinking fixes it. ``None`` is
    returned whenever there is any problem; a partially-valid manifest is not
    something a caller should be able to judge with by accident.
    """

    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        # A byte-order mark is the one parse error whose cause the parser's
        # message never names, and it costs an afternoon to find by hand.
        # MUT:bom-hint — dropping the hint leaves the reader with "Invalid
        # statement (at line 1, column 1)" and nothing else.
        hint = " — the file starts with a UTF-8 byte-order mark; save it without one" if text.startswith("\ufeff") else ""
        return None, [f"{label} is not valid TOML ({exc}){hint}"]

    problems: list[str] = []
    unknown = sorted(set(document) - {TABLE_KEY})

    if unknown:
        problems.append(f"{label} declares unknown key(s) {unknown} — only [[{TABLE_KEY}]] entries are read")

    raw = document.get(TABLE_KEY)

    if raw is None:
        problems.append(f"{label} declares no [[{TABLE_KEY}]] entry — a manifest that judges nothing is a typo, not an exemption")

        return None, problems

    if not isinstance(raw, list):
        problems.append(f"{label}: {TABLE_KEY} must be an array of tables ([[{TABLE_KEY}]]), not a {type(raw).__name__}")

        return None, problems

    if not raw:
        problems.append(f"{label} declares an empty [[{TABLE_KEY}]] list — name the artifact or delete the file")

        return None, problems

    artifacts: list[artifact] = []

    seen_names: set[str] = set()
    for index, entry in enumerate(raw):
        # Entries are addressed by NAME the moment one is available: a manifest
        # grows a second `[[artifact]]` long before anyone can hold ordinal
        # numbers in their head, and the name is also what the refusal line
        # prints — one vocabulary for the author to search for.
        where = f"[[{TABLE_KEY}]] #{index + 1}"

        if not isinstance(entry, dict):
            problems.append(f"{where} is not a table")
            continue

        extra = sorted(set(entry) - ENTRY_KEYS)

        if extra:
            problems.append(f"{where} declares unknown key(s) {extra} — known keys are {sorted(ENTRY_KEYS)}")

        missing = sorted(ENTRY_KEYS - OPTIONAL_ENTRY_KEYS - set(entry))

        if missing:
            # Prefixed with the filename: this line has to be recognisable as a
            # manifest error on its own, before the name it would otherwise
            # carry has been distinguished from the other entries.
            problems.append(f"{label}: {where} is missing required key(s) {missing}")

        name = entry.get("name")

        if not isinstance(name, str) or not name.strip():
            problems.append(f'{label}: {where} has no usable name — a string that names the refusal line')
        else:
            where = f'artifact "{name.strip()}"'

            # Two entries under one name would refuse twice for one artifact
            # and let a waiver line read "suppressed 2" for it.
            # MUT:duplicate-name — dropping the check reds
            # ``test_each_malformed_shape_is_a_refusal``'s duplicate row.
            if name.strip() in seen_names:
                problems.append(f'{label}: {where} is declared twice — one name, one artifact')
            else:
                seen_names.add(name.strip())

        lists: dict[str, tuple[str, ...]] = {}

        for key in ("sources", "output", "exclude"):
            if key not in entry:
                lists[key] = ()
                continue

            value = entry[key]

            if not isinstance(value, list) or (not value) or any((not isinstance(item, str)) for item in value):
                problems.append(f"{where}: {key} must be a non-empty array of glob strings")
                lists[key] = ()
                continue

            for pattern in value:
                why = glob_problem(pattern)

                if why:
                    problems.append(f"{where}: {key} glob {pattern!r} {why}")

            lists[key] = tuple(value)

        if (not lists["sources"]) and ("sources" in entry):
            problems.append(f"{where}: sources names no usable glob")

        if (not lists["output"]) and ("output" in entry):
            problems.append(f"{where}: output names no usable glob")

        artifacts.append(artifact(name = name.strip() if isinstance(name, str) else "", sources = lists["sources"], output = lists["output"], exclude = lists["exclude"]))

    if problems:
        return None, problems

    return manifest(tuple(artifacts)), []

def check(manifest_text: str | None, paths: Sequence[str], *, missing_reason: str = "", label: str = MANIFEST_NAME) -> report:
    """Judge one PR's ``paths`` against the manifest text at its BASE commit.

    ``manifest_text is None`` means "there is no manifest at the base" — an
    inert gate with ``EXIT_OK`` and ``missing_reason`` as the loud skip line the
    caller prints. Any other failure (unreadable, unparseable, invalid) is
    ``EXIT_USAGE``: the gate did not judge this PR and must not say it did.
    """

    if manifest_text is None:
        reason = missing_reason or f"no {label} at the base — nothing to judge"

        return report(ok = EXIT_OK, problems = [reason], judged = 0)

    parsed, problems = parse_manifest(manifest_text, label = label)

    if parsed is None:
        return report(ok = EXIT_USAGE, problems = problems, judged = 0)

    # `judged` counts the artifacts THIS PR relates to — one with a changed
    # source or a changed output — not every entry the manifest declares: a
    # green line that says "2 committed artifact(s) consistent" on a PR that
    # touched a README is a green line nobody should believe.
    # MUT:judged-counts-all — counting the whole manifest makes that line lie
    # and ``test_a_pr_unrelated_to_any_artifact_says_so`` reds.
    refusals: list[str] = []
    related = 0

    for entry in parsed.artifacts:
        changed_sources, changed_output = entry.judge(paths)

        if changed_sources or changed_output:
            related += 1

        if changed_sources and (not changed_output):
            refusals.append(f"{label}: {entry.refusal(changed_sources)}")

    return report(ok = EXIT_REFUSED if refusals else EXIT_OK, problems = refusals, judged = related)

def notes(manifest_text: str | None, paths: Sequence[str]) -> list[str]:
    """Non-refusal remarks about how this PR relates to the manifest itself.

    One fact, and it is the one a reader of a green line needs to know: a PR
    that edits or deletes the manifest is judged by the BASE copy, so the
    version it carries applies from its own merge on. Saying so on the console
    keeps the difference between "the manifest says this is fine" and "there is
    no manifest in play for this PR" visible instead of implied.
    """

    if manifest_text is None:
        return []

    parsed, _problems = parse_manifest(manifest_text)

    if (parsed is None) or (MANIFEST_NAME not in set(paths)):
        return []

    return [f"this PR changes {MANIFEST_NAME} — the version it merges applies from that merge on, not to itself"]

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog = "celestia-devtools derived-artifacts", description = "Fail a PR that changes a committed snapshot's sources without the snapshot.")
    ap.add_argument("root", nargs = "?", default = ".", help = f"tree holding {MANIFEST_NAME} (default: .)")
    ap.add_argument("--changed", action = "append", default = [], metavar = "PATH", help = "a path the PR changes (repeatable); also read line-wise from --changed-from")
    ap.add_argument("--changed-from", default = None, metavar = "FILE", help = "read the changed paths from FILE (one per line), e.g. `git diff --name-only <base>...HEAD`")
    ap.add_argument("--json", action = "store_true", help = "print the verdict as JSON")
    args = ap.parse_args(argv)

    paths = list(args.changed)

    if args.changed_from:
        try:
            text = Path(args.changed_from).read_text(encoding = "utf-8")
        except OSError as exc:
            print(f"FAIL: cannot read --changed-from {args.changed_from} ({exc})", file = sys.stderr)
            return EXIT_USAGE

        paths.extend(line.strip() for line in text.splitlines() if line.strip())

    manifest_path = Path(args.root) / MANIFEST_NAME

    if not manifest_path.is_file():
        print(f"⏭️  no {MANIFEST_NAME} under {args.root} — this tree declares no committed artifact, nothing to judge")
        return EXIT_OK

    try:
        manifest_text = manifest_path.read_text(encoding = "utf-8")
    except OSError as exc:
        print(f"FAIL: cannot read {manifest_path} ({exc})", file = sys.stderr)
        return EXIT_USAGE

    out = check(manifest_text, paths, label = str(manifest_path))

    for note in notes(manifest_text, paths):
        print(f"ℹ️ {note}")

    if args.json:
        # py-style-ok: no-block-imports: the JSON view is a CLI affordance only.
        import json

        print(json.dumps({"ok": out.ok, "judged": out.judged, "problems": out.problems}))
        return out.ok

    if out.ok == EXIT_USAGE:
        for problem in out.problems:
            print(f"FAIL: {problem}", file = sys.stderr)

        return out.ok

    if out.ok == EXIT_OK:
        print(f"ok: {out.judged} artifact(s) judged, no stale snapshot in {len(paths)} changed path(s)")
        return EXIT_OK

    for problem in out.problems:
        print(f"❌ snapshot-gate: {problem}", file = sys.stderr)

    return out.ok

if __name__ == "__main__":
    sys.exit(main())
