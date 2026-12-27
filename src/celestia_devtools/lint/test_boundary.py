#!/usr/bin/env python3
"""Test-block boundary gate — a deletion that eats a NEIGHBOURING `it(` is refused.

*Every rule below is a row in the mutation table at the bottom of this file*
*(the `--selftest` fixtures) and a test in tests/test_test_boundary.py; each was*
*mutation-checked by the lead — drop the rule, exactly its row reddens.*

*The incident (2026-12-26, chest #3400):* a pin was removed with a regex that
stopped at the wrong brace and took the next `it("…")` with it — a
pre-existing 8px-gap pin went green-dead. The same hand did it TWICE in one day
(seam caught one, the mutation lane the other). Every other gate reads ADDED
lines; nothing counted the REMOVED test blocks.

*What this gate judges* — a two-way diff (`git diff <base>...HEAD` or a file):

- For every test file, the number of test-block openers (`it(`, `test(`,
  `describe(`, with their `.each/.skip/.only/.todo/.concurrent/.fails/.runIf/.skipIf`
  modifiers, after an optional `await`; the call spellings only — not the
  tagged-template ``it.each`…` `` form, which no incident has taken) on `-`
  lines minus on `+` lines. A NET LOSS means a test block disappeared.
- A net loss is allowed only when the SAME diff carries an explicit retirement
  the author wrote: a `+` COMMENT line whose text BEGINS with
  `tests-retired: <exact repo-relative path> — <reason>` (the declaration is the
  comment's first words, after its opener), one path per line, path carrying at
  least one character that can be a name, reason non-empty, path compared with
  equality.
  Or the file itself deleted wholesale (`deleted file mode`) — announce-only,
  never a refusal, by the 2026-12-27 ruling: deleting a leftover test file is a
  legitimate change, and the merge chain prints the deletion so it is seen.
  Anything else is the regex-ate-my-neighbour shape and is refused.
  MUT:release-rule / MUT:retired-requires-reason / MUT:retired-plus-line-only
  pin each clause.

- A `MUT:` anchor on a removed opener is NOT a release. A `-` line is base
  content: the anchor was the pin's LABEL (chest carries 526 such titles, 95 %
  in one file), not a retirement note — so honouring it would wave through
  exactly the incident (an eaten neighbour that happens to be MUT-titled).

*Out of scope (stated):* renames that keep the count (a moved
`it(` is a `-` and a `+` of the same opener), added tests, non-test files, and
a block emptied with its opener kept (`it(` → `it.skip(` is count-neutral).

*Release:* `tests-retired: packages/x/y.test.ts — <reason>` as the first words of a
`+` comment line in ANY file of the diff (a comment in the test file is the natural
home). A comment that only carries the declaration after other words (`// NOTE:
tests-retired: …`) is prose, not a release — the definition is comment_gate's
`release_records`, and the claim gate judges that line.
A merge-chain body channel is a separate change (none today).

Exit 0 clean, 1 refusal, 2 usage. `--selftest` runs the fixtures below.
"""
from __future__ import annotations
import argparse
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence
from celestia_devtools.lint import comment_gate
from celestia_devtools.lint.comment_gate import _HUNK_HEADER, is_test_path

#: A test-block opener at the start of the statement (after indentation and
#: the optional `await`), in the Vitest/Jest call spellings.
_OPENER = re.compile(r"^\s*(?:await\s+)?(?:it|test|describe)(?:\.each\b|\.skip\b|\.only\b|\.todo\b|\.concurrent\b|\.fails\b|\.runIf\b|\.skipIf\b)*\s*\(")
#: Shapes the gate cannot judge — refused, never passed silent (comment_gate's policy).
#: MUT:combined-refusal pins the refusal.
_COMBINED = "test-boundary: this is a combined (merge) diff - the gate reads two-way diffs only and refuses rather than guess at a multi-parent hunk; feed it the two-way diff"

@dataclass
class file_loss:
    removed: int = 0
    added: int = 0

    @property
    def net(self) -> int:
        return self.removed - self.added

def scan_diff(diff: str) -> tuple[dict[str, file_loss], dict[str, str], list[str]]:
    """Walk a unified diff; return ``(per-test-file loss, retired path -> reason, refusals)``.

    The diff is cut into file sections by :func:`comment_gate.split_diff_sections`
    — the one hardened splitter (quoted and mnemonic paths, GNU `diff -ruN`
    labels, a `diff --git` quoted in a commit message, CRLF). Paths come from
    :func:`comment_gate._section_paths`, which folds a `/dev/null` side onto the
    other, so a deletion names its file. A RENAME is judged on both sides: the
    old path counts the `-` lines, the new path the `+` lines, so a test file
    renamed out of test-land (`x.test.ts` -> `docs.md`) shows its loss when the diff carries hunks (a 100 %-similarity rename has none and passes silently); a
    rename BETWEEN two test paths is one file under its new name (an edited
    title on a moved test is not a loss).
    Test-file classification is comment_gate's `is_test_path`, so the two gates
    never disagree about which files are tests (MUT:shared-test-path-classifier).
    A combined (`--cc`) diff is refused rather than misparsed. A BINARY test file
    is left to comment_gate, which refuses it and offers its body waiver: this
    gate counts text openers and a binary file has none; refusing here would
    block the waiver path the sibling gate documents.
    """
    losses: dict[str, file_loss] = defaultdict(file_loss)
    retired: dict[str, str] = {}
    deleted: set[str] = set()
    problems: list[str] = []

    if any(line.startswith(("@@@ ", "diff --cc ", "diff --combined ")) for line in diff.split(chr(10))):
        # The multi-parent body would also yield a bogus per-file refusal;
        # the combined verdict is the whole answer.
        return {}, {}, [_COMBINED]

    for section in comment_gate.split_diff_sections(diff):
        old, new = comment_gate._section_paths(section)

        if new is None:
            continue

        # A rename between two test paths: both sides are ONE file (its new
        # name); the `-` openers are the moved blocks, not a loss.
        renamed_test = (old is not None) and (old != new) and is_test_path(old) and is_test_path(new)

        for raw in section[1:]:
            if _HUNK_HEADER.match(raw):
                continue

            if raw.startswith("deleted file mode"):
                deleted.add(new)
                continue

            if (raw[:1] not in ("+", "-")) or raw.startswith(("--- ", "+++ ")):
                continue

            prefix, body = raw[:1], raw[1:]

            # A retirement is a statement the AUTHOR made in this diff, so only
            # `+` COMMENT lines grant it. A `-` line is base content (a
            # retracted old waiver releases nothing), and a string literal or a
            # test title that happens to spell the marker is code, not a release.
            # ONE release definition, shared with comment_gate: the predicate
            # and the (path, reason) come from the same match, so the two gates
            # agree on every line (adv lane: `--` / `;` / `<!--` were honoured
            # here and not there; a malformed marker line was exempted there
            # and honoured nowhere).
            if (prefix == "+") and comment_gate.is_release_line(body):
                for path, reason in comment_gate.release_records(body):
                    retired[path] = reason

            if not _OPENER.match(body):
                continue

            side = new if (renamed_test or (prefix == "+")) else old

            if (side is None) or not is_test_path(side):
                continue

            fl = losses[side]

            if prefix == "-":
                fl.removed += 1
            else:
                fl.added += 1

    for p in deleted:
        losses.pop(p, None)

    return dict(losses), retired, problems

def judge(losses: dict[str, file_loss], retired: dict[str, str], problems: list[str]) -> list[str]:
    """The refusals: a net loss with no explicit, reasoned retirement of that path, plus the cannot-judge shapes."""
    problems = list(problems)

    for path in sorted(losses):
        fl = losses[path]

        if fl.net <= 0:
            continue

        reason = retired.get(path)

        if reason:
            print(f"test-boundary: released {path} — {reason}")
            continue

        problems.append(f"test-boundary: {path}: {fl.removed} test block(s) removed, {fl.added} added " f"(net -{fl.net}) — a deletion that eats a neighbouring it( is the " f"2026-12-26 incident; add a `+` line `tests-retired: {path} — <reason>` " f"if the loss is intended")

    return problems

def check(base: str, *, cwd: Path | None = None) -> int:
    root = cwd or Path.cwd()

    try:
        diff = subprocess.run(["git", "diff", f"{base}...HEAD"], cwd = root, capture_output = True, text = True, check = True).stdout
    except subprocess.CalledProcessError as exc:
        print(f"test-boundary: cannot read git diff {base}...HEAD ({exc.stderr.strip()[:200]}) — pass --base <rev>", file = sys.stderr)
        return 2

    losses, retired, problems = scan_diff(diff)
    problems = judge(losses, retired, problems)

    if not problems:
        print(f"test-boundary: clean over {base}...HEAD ({len(losses)} test file(s) with block changes)")
        return 0

    for p in problems:
        print(p)

    print(f"test-boundary: {len(problems)} refusal(s)")
    return 1

def default_base(*, cwd: Path | None = None) -> str | None:
    """`origin/<trunk>` via symbolic-ref, or None when the repo names no trunk ref.

    `git rev-parse --abbrev-ref origin/HEAD` prints `origin/HEAD` and exits 128
    when the ref is missing, so a `.stdout or fallback` never fires
    (MUT:symbolic-ref-branch); a
    symbolic-ref query answers the question directly.
    """
    root = cwd or Path.cwd()
    probe = subprocess.run(["git", "rev-parse", "--symbolic-full-name", "origin/HEAD"], cwd = root, capture_output = True, text = True)

    if (probe.returncode == 0) and probe.stdout.strip():
        return probe.stdout.strip()

    for trunk in ("origin/master", "origin/main"):
        if subprocess.run(["git", "rev-parse", "--verify", "--quiet", trunk], cwd = root, capture_output = True).returncode == 0:
            return trunk

    return None

# ── selftest ───────────────────────────────────────────────────────────────

_FIX = "diff --git a/x.test.ts b/x.test.ts\nindex 0..1 100644\n--- a/x.test.ts\n+++ b/x.test.ts\n@@ -1,3 +1,2 @@\n"

def _selftest() -> int:
    fails = 0

    def check(name: str, cond: bool) -> None:
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + name)

        if not cond:
            fails += 1

    def j(body: str):
        losses, retired, problems = scan_diff(_FIX + body)
        return judge(losses, retired, problems)

    # 1) the incident: one it( gone, nothing added → refused
    check("incident shape is refused", bool(j("-  it(\"keeps the gap\", () => {\n   const x = 1;\n-  });\n")))
    # 2) a MUT-titled pin eaten by the regex is STILL refused (the anchor is a label, not a release)
    check("MUT-titled neighbour refused", bool(j("-  it(\"MUT:page-switches-set — keeps the gap\", () => {})\n")))
    # 3) the explicit retirement on a + line → released
    check("tests-retired releases", j("+// tests-retired: x.test.ts — view retired (#3400)\n-  it(\"a\", () => {})\n") == [])
    # 4) a - line waiver (retracted) releases nothing
    check("minus-line waiver ignored", bool(j("-// tests-retired: x.test.ts — old\n-  it(\"a\", () => {})\n")))
    # 5) a context-line waiver releases nothing
    check("context waiver ignored", bool(j(" // tests-retired: x.test.ts — ctx\n-  it(\"a\", () => {})\n")))
    # 6) reason required
    check("reasonless waiver ignored", bool(j("+// tests-retired: x.test.ts\n-  it(\"a\", () => {})\n")))
    # 7) exact path: a suffix does not release another file (MUT:suffix-leak)
    d = _FIX + "+// tests-retired: x.test.ts — gone\n-  it(\"a\", () => {})\n" + _FIX.replace("x.test.ts", "y.test.ts") + "-  it(\"b\", () => {})\n"
    probs = judge(*scan_diff(d))
    check("suffix does not leak", (len(probs) == 1) and ("y.test.ts" in probs[0]))
    # 8) rename / move: one gone, one added → net 0 → allowed
    check("rename passes", j("-  it(\"a\", () => {})\n+  it(\"a renamed\", () => {})\n") == [])
    # 9) whole-file deletion is not a loss
    d = "diff --git a/old.test.ts b/old.test.ts\ndeleted file mode 100644\n--- a/old.test.ts\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    check("deleted file passes", judge(*scan_diff(d)) == [])
    # 10) non-test file with it( lines is ignored
    d = "diff --git a/src/x.ts b/src/x.ts\n--- a/src/x.ts\n+++ b/src/x.ts\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    check("non-test ignored", scan_diff(d)[0] == {})
    # 11) it.each / describe / test.only / await forms count
    l, _, _ = scan_diff(_FIX + "-  it.each([1])(\"a\", (n) => {})\n-  describe(\"b\", () => {})\n-  test.only(\"c\", () => {})\n-  await it(\"d\", async () => {})\n")
    check("each/describe/only/await counted", l.get("x.test.ts").removed == 4)
    # 12) a removed console.log whose text contains `it(` is not a block
    l, _, _ = scan_diff(_FIX + "-  console.log(\"it( is not a block\");\n")
    check("mid-line string ignored", l.get("x.test.ts") is None)
    # 13) quoted path is seen (the hardened splitter)
    d = 'diff --git "a/x y.test.ts" "b/x y.test.ts"\n--- "a/x y.test.ts"\t2026-01-01\n+++ "b/x y.test.ts"\t2026-01-01\n@@ -1,1 +0,0 @@\n-  it("a", () => {})\n'
    probs = judge(*scan_diff(d))
    check("quoted path seen", (len(probs) == 1) and ("x y.test.ts" in probs[0]))
    # 14) rename out of test-land still shows the loss
    d = 'diff --git a/x.test.ts b/docs.md\nsimilarity index 80%\nrename from x.test.ts\nrename to docs.md\n--- a/x.test.ts\n+++ b/docs.md\n@@ -1,2 +0,0 @@\n-  it("a", () => {})\n-  it("b", () => {})\n'
    probs = judge(*scan_diff(d))
    check("rename-out loss seen", (len(probs) == 1) and ("net -2" in probs[0]))

    print(f"test-boundary selftest: {'OK' if not fails else f'{fails} FAILED'}")
    return 0 if not fails else 1

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog = "test-boundary", description = "Refuse a test-file deletion that eats a neighbouring it( block.")
    parser.add_argument("--base", help = "Compare BASE...HEAD (default: origin/<trunk> via symbolic-ref)")
    parser.add_argument("--diff", help = "Judge a unified diff file instead of git")
    parser.add_argument("--selftest", action = "store_true", help = "Run the fixtures and exit")
    args = parser.parse_args(argv)

    if args.selftest:
        return _selftest()

    if args.diff:
        try:
            text = Path(args.diff).read_text(encoding = "utf-8")
        except OSError as exc:
            print(f"test-boundary: cannot read {args.diff!r} ({exc.strerror})", file = sys.stderr)
            return 2

        losses, retired, problems = scan_diff(text)
        problems = judge(losses, retired, problems)

        for p in problems:
            print(p)

        print(f"test-boundary: {len(problems)} refusal(s)")
        return 1 if problems else 0

    base = args.base or default_base()

    if not base:
        print("test-boundary: the repo names no trunk ref (origin/HEAD, origin/master, origin/main) — pass --base <rev>", file = sys.stderr)
        return 2

    return check(base)

if __name__ == "__main__":
    raise SystemExit(main())
