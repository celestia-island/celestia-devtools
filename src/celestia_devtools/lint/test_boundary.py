#!/usr/bin/env python3
"""Test-block boundary gate — a deletion that eats a NEIGHBOURING `it(` is refused.

*The incident (2026-12-26, chest #3400):* a pin was removed with a regex that
stopped at the wrong brace and took the next `it("…")` with it — a
pre-existing 8px-gap pin went green-dead. The same hand deleted a block with
an `it(` boundary mismatch TWICE in one day (the first was caught by the seam
lane, the second by the mutation lane). Every other gate reads ADDED lines;
nothing counted the REMOVED test blocks.

*What this gate judges* — a two-way diff (`git diff <base>...HEAD` or a file):

- For every test file, the number of test-block openers (`it(`, `test(`,
  `describe(`, with their `.each/.skip/.only/.todo/.concurrent/.fails/.runIf/.skipIf` modifiers, after an optional `await`) on `-`
  lines minus on `+` lines. A NET LOSS means a test block disappeared.
- A net loss is allowed only when the SAME diff carries the retirement
  explicitly: a `-` opener line with a `MUT:`/`mutate:` anchor (the pin was retired
  with its id), OR any `+`/`-` line with `tests-retired:` naming the file, OR the
  file itself deleted wholesale (`deleted file mode`). Anything else is the
  regex-ate-my-neighbour shape and is refused.

*What it deliberately does NOT judge:* renames that keep the count (a moved
`it(` is a `-` and a `+` of the same opener), added tests, and non-test files.

*Release:* `tests-retired: <path> — <reason>` on a `+` or `-` line (a comment in the
test file; context lines are not scanned) covers that path. The merge
chain may also carry it in the PR body.

Exit 0 clean, 1 refusal, 2 usage. `--selftest` runs the fixtures below.
"""
from __future__ import annotations
import argparse
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence
from celestia_devtools.lint import comment_gate
from celestia_devtools.lint.comment_gate import _HUNK_HEADER

#: A test-block opener at the start of the statement (after indentation and
#: the optional `await`), in the Vitest/Jest/Playwright call spellings (not the
#: tagged-template `it.each``…`` form, which no incident has taken).
_OPENER = re.compile(r"^\s*(?:await\s+)?(?:it|test|describe)(?:\.each\b|\.skip\b|\.only\b|\.todo\b|\.concurrent\b|\.fails\b|\.runIf\b|\.skipIf\b)*\s*\(")
_TEST_PATH = re.compile(r"(\.(test|spec)\.[cm]?[jt]sx?$|/__tests__/|/tests?/[^/]+\.(test|spec)\.)")
_ANCHOR = re.compile(r"(?:MUT|MUTATE):\s*[A-Za-z0-9._-]{1,64}", re.IGNORECASE)
_RETIRED = re.compile(r"tests-retired:\s*(\S+)")

@dataclass
class file_loss:
    path: str
    removed: int = 0
    added: int = 0
    anchored_removed: int = 0
    retired_lines: list[str] = field(default_factory = list)

    @property
    def net(self) -> int:
        return self.removed - self.added

def _is_test_path(path: str) -> bool:
    return bool(_TEST_PATH.search(path))

def scan_diff(diff: str) -> tuple[dict[str, file_loss], set[str]]:
    """Walk a unified diff; return ``(per-test-file loss, retired paths)``.

    The diff is cut into file sections by :func:`comment_gate.split_diff_sections`
    — the one hardened splitter (quoted and mnemonic paths, GNU `diff -ruN`
    labels, a `diff --git` quoted in a commit message, CRLF). Paths come from
    :func:`comment_gate._section_paths`, which folds a `/dev/null` side onto the
    other, so a deletion names its file. A RENAME is judged on both sides: the
    old path counts the `-` lines, the new path the `+` lines, so a test file
    renamed out of test-land (`x.test.ts` → `docs.md`) still shows its loss.
    """
    losses: dict[str, file_loss] = defaultdict(lambda: file_loss(""))
    retired: set[str] = set()
    deleted: set[str] = set()

    for section in comment_gate.split_diff_sections(diff):
        old, new = comment_gate._section_paths(section)

        if new is None:
            continue

        for raw in section[1:]:
            if _HUNK_HEADER.match(raw):
                continue

            if raw.startswith("deleted file mode") or raw.startswith("new file mode") or raw.startswith("index ") or raw.startswith("similarity") or raw.startswith("rename ") or raw.startswith("copy ") or raw.startswith("--- ") or raw.startswith("+++ ") or raw.startswith("Binary files") or raw.startswith("old mode") or raw.startswith("new mode") or raw.startswith("GIT binary patch"):
                if raw.startswith("deleted file mode"):
                    deleted.add(new)

                continue

            prefix, body = raw[:1], raw[1:]

            if prefix not in ("+", "-"):
                continue

            for m in _RETIRED.finditer(body):
                retired.add(m.group(1))

            is_opener = _OPENER.match(body) is not None

            if not is_opener:
                continue

            # `-` lines belong to the old path, `+` lines to the new one.
            side = old if prefix == "-" else new

            if (side is None) or not _is_test_path(side):
                continue

            fl = losses[side]

            if prefix == "-":
                fl.removed += 1

                if _ANCHOR.search(body):
                    fl.anchored_removed += 1
            else:
                fl.added += 1

    for p in deleted:
        losses.pop(p, None)

    return dict(losses), retired

def judge(losses: dict[str, file_loss], retired: set[str]) -> list[str]:
    """The refusals: a net loss with neither anchored removals nor a retirement line."""
    problems: list[str] = []

    for path in sorted(losses):
        fl = losses[path]

        if fl.net <= 0:
            continue

        if (path in retired) or any(r.endswith(path) or path.endswith(r) for r in retired):
            continue

        if fl.anchored_removed >= fl.net:
            continue

        problems.append(f"test-boundary: {path}: {fl.removed} test block(s) removed, {fl.added} added " f"(net -{fl.net}; {fl.anchored_removed} carried a MUT anchor) — a deletion that eats a " f"neighbouring it( is the 2026-12-26 incident; anchor each retired block with its " f"MUT id, or add `tests-retired: {path} — <reason>` to the diff")

    return problems

def check(base: str, *, cwd: Path | None = None) -> int:
    root = cwd or Path.cwd()

    try:
        diff = subprocess.run(["git", "diff", f"{base}...HEAD"], cwd = root, capture_output = True, text = True, check = True).stdout
    except subprocess.CalledProcessError as exc:
        print(f"test-boundary: cannot read git diff {base}...HEAD ({exc.stderr.strip()[:200]})", file = sys.stderr)
        return 2

    losses, retired = scan_diff(diff)
    problems = judge(losses, retired)

    if not problems:
        print(f"test-boundary: clean ({len(losses)} test file(s) with block changes)")
        return 0

    for p in problems:
        print(p)

    print(f"test-boundary: {len(problems)} refusal(s)")
    return 1

# ── selftest ───────────────────────────────────────────────────────────────

_FIX = "diff --git a/x.test.ts b/x.test.ts\nindex 0..1 100644\n--- a/x.test.ts\n+++ b/x.test.ts\n@@ -1,3 +1,2 @@\n"

def _selftest() -> int:
    fails = 0

    def check(name: str, cond: bool) -> None:
        nonlocal fails
        print(("ok   " if cond else "FAIL ") + name)

        if not cond:
            fails += 1

    # 1) the incident: one it( gone, nothing added, no anchor → refused
    d = _FIX + "-  it(\"keeps the gap\", () => {\n   const x = 1;\n-  });\n"
    l, r = scan_diff(d)
    check("incident shape is refused", bool(judge(l, r)))
    # 2) the anchored retirement → allowed
    d = _FIX + "-  it(\"old pin\", () => { // MUT:old-pin\n   const x = 1;\n-  });\n"
    l, r = scan_diff(d)
    check("anchored removal passes", not judge(l, r))
    # 3) tests-retired line → allowed
    d = _FIX + "+// tests-retired: x.test.ts — view retired (#3400)\n-  it(\"a\", () => {\n-  });\n"
    l, r = scan_diff(d)
    check("tests-retired passes", not judge(l, r))
    # 4) rename / move: one gone, one added → net 0 → allowed
    d = _FIX + "-  it(\"a\", () => {})\n+  it(\"a renamed\", () => {})\n"
    l, r = scan_diff(d)
    check("rename passes", not judge(l, r))
    # 5) whole-file deletion is not a loss
    d = "diff --git a/old.test.ts b/old.test.ts\ndeleted file mode 100644\n--- a/old.test.ts\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    l, r = scan_diff(d)
    check("deleted file passes", not judge(l, r))
    # 6) non-test file with it( lines is ignored
    d = "diff --git a/src/x.ts b/src/x.ts\n--- a/src/x.ts\n+++ b/src/x.ts\n@@ -1,1 +0,0 @@\n-  it(\"a\", () => {})\n"
    l, r = scan_diff(d)
    check("non-test ignored", not judge(l, r))
    # 7) two removed, one anchored, one not → refused (partial)
    d = _FIX + "-  it(\"a\", () => {}) // MUT:a\n-  it(\"b\", () => {})\n"
    l, r = scan_diff(d)
    check("partial anchor refused", bool(judge(l, r)))
    # 8) it.each / test.each / describe forms count
    d = _FIX + "-  it.each([1])(\"a\", (n) => {})\n-  describe(\"b\", () => {})\n-  test.only(\"c\", () => {})\n-  await it(\"d\", async () => {})\n"
    l, r = scan_diff(d)
    check("each/describe/only/await counted", l.get("x.test.ts").removed == 4)
    # 9) a removed console.log whose text contains `it(` is not a block
    d = _FIX + "-  console.log(\"it( is not a block\");\n"
    l, r = scan_diff(d)
    check("mid-line string ignored", l.get("x.test.ts") is None)

    print(f"test-boundary selftest: {'OK' if not fails else f'{fails} FAILED'}")
    return 0 if not fails else 1

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog = "test-boundary", description = "Refuse a test-file deletion that eats a neighbouring it( block.")
    parser.add_argument("--base", help = "Compare BASE...HEAD (default: origin/<trunk>)")
    parser.add_argument("--diff", help = "Judge a unified diff file instead of git")
    parser.add_argument("--selftest", action = "store_true", help = "Run the fixtures and exit")
    args = parser.parse_args(argv)

    if args.selftest:
        return _selftest()

    if args.diff:
        text = Path(args.diff).read_text(encoding = "utf-8")
        problems = judge(*scan_diff(text))

        for p in problems:
            print(p)

        print(f"test-boundary: {len(problems)} refusal(s)")
        return 1 if problems else 0

    base = args.base

    if not base:
        trunk = subprocess.run(["git", "rev-parse", "--abbrev-ref", "origin/HEAD"], capture_output = True, text = True).stdout.strip() or "origin/master"
        base = trunk

    return check(base)

if __name__ == "__main__":
    raise SystemExit(main())
