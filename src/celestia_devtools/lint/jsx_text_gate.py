#!/usr/bin/env python3
"""JSX/Vue comment-text gate — a `//` line inside JSX children or a Vue
template is RENDERED TEXT, not a comment.

*The field report (2026-12-21, chest #3237):* the RBAC roster's identity cell
carried a five-line `//` layout note written between JSX elements. JSX
children are TEXT: Babel compiled the note into one `_createTextVNode`, every
row of the users table opened with "// shrink-0: once the column is bounded
the avatar and the // text column shar…", and the avatar plus the real name
were pushed out of the clipped column. The note had survived #3170's review,
three deployment waves and a full local suite, because nothing in the chain
reads JSX children as text — to every tool on it those lines ARE comments.

*What this gate judges* — ADDED lines of a PR diff, high-confidence shapes
only:

- `.tsx` / `.jsx`: a line opening with `//` or `/*` whose nearest preceding
  code line in the same hunk is a JSX tag line — an opener (`<div …>`), a
  self-closer (`<span/>`) or a closer (`</div>`). All three positions put the
  note INSIDE an element's children, where it renders.
- `.vue`: a line opening with `//` or `/*` inside the template — outside the
  `<script>`/`<style>` blocks of the whole NEW-side file, which the gate reads
  from the checkout the way the comment gate reads `.py` text. Vue templates
  have no `//` comment syntax at all (only `<!-- -->`), so such a line is
  rendered text or a mistake.

*What this gate deliberately does NOT judge* (repo-level AST guards cover the
deep shapes; chest ships one as of #3237): a note whose nearest code line is
plain JSX text or a closed `{…}` expression container — several rows deep
inside a children block, invisible to a one-line-of-context heuristic — a note
whose nearest FOLLOWING hunk line opens a closing parenthesis (TypeScript
trivia between the expression and its `)`, suppressed by the tail guard), and
multi-line opening tags whose last line carries no `<`.

*Known false-positive shapes, stated here rather than hidden* (each takes the
directive exit below, exactly like the body gate's un-enumerable remainder —
the gate prints the directive in the run that merges):

- a comment inside a `{…}` container whose nearest code line is a tag of that
  container AND whose tail does not close the container within the three-line
  window (`{items.map(item => (` / `<li>{item}</li>` / `// TODO` /
  `{item.name}`) — real TypeScript, but the heuristic cannot see the
  container. With the container's own closing line in the window
  (`… / `// TODO` / `))}`) the tail guard suppresses it instead;
- a template literal that lays out `<tag>` lines, where the heuristic fires on
  text (pinned by no test — the shape needs a template-literal corpus entry;
  stated per the same round-1 S3 finding).

*Escape hatch:* `jsx-text-gate-ok: <reason>` on the comment line itself (or
the hunk line either side), with a reason of at least
:data:`DIRECTIVE_REASON_MIN` visible characters carrying alphabetic or CJK
substance — the body-gate's directive contract, held to the same floor
(dots, underscores and zero-width padding do not pass).

*Selftest:* :func:`_selftest` walks a synthetic corpus covering both
detectors, the two exits and the empty diff; the justfile's `lint` recipe
runs it so the gate stays provably alive without a node toolchain.
"""

from __future__ import annotations
import re
import subprocess
from dataclasses import dataclass
from celestia_devtools.lint.body_gate import _INVISIBLE as _INVISIBLE_CHARS

#: The invisible-character set above is the body gate's contract verbatim; one
#: home, not two drift-prone copies (a module-level import needs no waiver).
#:
#: A directive reason needs at least one alphabetic or CJK character: dots,
#: underscores or zero-width padding are decoration, not a rationale.
_DIRECTIVE_SUBSTANCE = re.compile("[A-Za-z\u4e00-\u9fff]")

#: The two detectors share the comment-opening test: a line whose first
#: non-blank characters open a line or block comment. Anything else — a URL
#: in prose, a path, a `//` inside a string — is not this gate's business.
_COMMENT_OPEN_RE = re.compile(r"^\s*(?://|/\*)")

#: A hunk header's NEW-side start line: `@@ -3,7 +3,9 @@ …` → 3.
_HUNK_NEW_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")

#: `jsx-text-gate-ok: <reason>` — the directive escape hatch. Case-sensitive
#: like the body gate's `body-gate-ok:`, because a reader scanning for it
#: gains nothing from case-tolerance.
_DIRECTIVE_RE = re.compile(r"jsx-text-gate-ok:\s*(.+?)\s*$")

#: A directive reason shorter than this is decoration, not a rationale.
DIRECTIVE_REASON_MIN = 20

def is_jsx_tag_line(line: str) -> bool:
    """True when ``line`` reads as one JSX tag line (open / self-close / close).

    The three sub-tests, each with the shape it excludes:

    - the line ENDS with `>` and not `=>` — excludes arrow functions and any
      statement ending in an operator;
    - it CONTAINS a `<` whose next character is a letter, `/` or `>` —
      excludes comparisons (`a >`) and `=>` tails;
    - the character before that `<` is not an identifier character — excludes
      generics (`new Map<string, string>`), where `<` belongs to a type, not
      to an element.

    Known MISS (accepted, recorded): a multi-line opening tag whose final line
    carries only attributes — that line has no `<` and does not match.
    """
    s = line.rstrip()

    if (not s.endswith(">")) or s.endswith("=>"):
        return False

    lt = s.rfind("<")

    if lt == -1:
        return False

    nxt = s[lt + 1: lt + 2]

    if (not nxt.isalpha()) and nxt not in "/>":
        return False

    prev = s[lt - 1] if lt > 0 else ""

    # The `prev and` guard is load-bearing: at a line-initial `<` prev is the
    # empty string, and the empty string is `in` ANY needle -- without it
    # every real tag line read as a generic and the gate went blind (the
    # first selftest run caught exactly that, three shapes red).
    return not (prev and (prev.isalnum() or prev in "_$"))


def _is_comment_open(line: str) -> bool:
    """True when the line's first non-blank characters open a comment."""
    return bool(_COMMENT_OPEN_RE.match(line))


def _is_comment_body(line: str) -> bool:
    """True when the line continues a block comment (`* …` or a `*/` tail)."""
    stripped = line.strip()

    return stripped.startswith("*") or stripped.endswith("*/")


@dataclass(frozen = True)
class finding:
    """One comment-shaped line the gate would let render as page text."""

    path: str
    line: int
    text: str
    shape: str

    def render(self) -> str:
        return f"{self.path}:{self.line} [{self.shape}] {self.text.strip()[:110]}"


@dataclass(frozen = True)
class report:
    """The gate's whole verdict: scans, findings, refusals, printed exits."""

    scanned_files: int
    added_lines: int
    findings: tuple[finding, ...]
    problems: tuple[str, ...]
    #: ``(path, line, reason)`` per directive — the chain prints these so an
    #: exemption is visible in the run that uses it.
    directives: tuple[tuple[str, int, str], ...] = ()
    #: The loud skip, when the diff names no frontend file. `None` whenever
    #: the gate judged anything or refused.
    skipped: str | None = None

    @property
    def ok(self) -> bool:
        return (not self.problems) and (not self.findings)


def _hunk_lines(section: list[str]) -> list[tuple[int, str]]:
    """``(new-side line number, prefixed line)`` for every hunk body line.

    The prefix stays ON (`+` / `-` / ` `) so the caller can tell an added line
    from context; the number counts the NEW side only, exactly what a finding
    must report. Lines before the first `@@` and git's backslash-prefixed
    no-newline markers are not hunk body and are dropped.
    """
    out: list[tuple[int, str]] = []
    new_no = 0
    in_hunk = False

    for line in section:
        if line.startswith("@@") and in_hunk:
            # Sentinel at every hunk boundary AFTER the first: per-hunk
            # state (the nearest preceding code line) resets here, or a tag
            # in hunk 1 judges a note added in an unrelated later hunk (adv
            # round 1, S2).
            out.append((-1, "@@"))

        if line.startswith("@@"):
            match = _HUNK_NEW_RE.match(line)

            if match is None:
                in_hunk = False
                continue

            new_no = int(match.group(1))
            in_hunk = True
            continue

        if (not in_hunk) or line.startswith("\\"):
            continue

        if line.startswith("+"):
            out.append((new_no, line))
            new_no += 1
        elif line.startswith("-"):
            continue
        else:
            out.append((new_no, line))
            new_no += 1

    return out


def _directive_reason(lines: list[str], index: int) -> str | None:
    """The directive reason reachable from ``lines[index]``, or `None`.

    The comment's own line and the hunk line either side are searched, the
    body-gate's ±1 window. A reason under :data:`DIRECTIVE_REASON_MIN` VISIBLE
    characters, or one without alphabetic/CJK substance (dots, underscores,
    zero-width padding), does not count — the hatch is a rationale, not a
    password (adv round 1 S1: twenty dots and twenty U+200B all passed the
    bare-length form).
    """
    low = max(0, index - 1)
    high = min(len(lines) - 1, index + 1)

    for position in range(low, high + 1):
        match = _DIRECTIVE_RE.search(lines[position])

        if match is None:
            continue

        reason = match.group(1).translate(_INVISIBLE_CHARS).strip()

        if (len(reason) >= DIRECTIVE_REASON_MIN) and (_DIRECTIVE_SUBSTANCE.search(reason) is not None):
            return reason

    return None


def _scan_tsx_section(path: str, lines: list[tuple[int, str]]) -> tuple[list[finding], list[tuple[str, int, str]]]:
    """Findings + directives for one `.tsx`/`.jsx` section (hunk-local).

    The nearest preceding code line is tracked PER HUNK: blank lines and
    comment lines (openers, `*` continuations, closers) do not update it, so a
    note directly under a tag — with blank lines or sibling comments between —
    still sees the tag; the `@@` sentinel resets it at every later hunk
    boundary, so a tag in hunk 1 cannot judge a note in an unrelated hunk 2
    (adv round 1, S2). A `-` line never updates it: removed code is not the
    context the new side renders. A note whose nearest FOLLOWING line opens a
    closing parenthesis is TypeScript trivia outside any element (`</main>` /
    `// note` / `);`) and does not fire either.
    """
    findings: list[finding] = []
    directives: list[tuple[str, int, str]] = []
    last_code: str | None = None
    prefixed: list[str] = [text for _no, text in lines]

    for index, (no, text) in enumerate(lines):
        stripped = text[1:].strip() if text[:1] in "+- " else text.strip()
        is_added = text.startswith("+")

        if no < 0:
            # The `@@` sentinel: per-hunk state ends here.
            last_code = None
            continue

        if is_added and _is_comment_open(text[1:]):
            reason = _directive_reason(prefixed, index)

            if reason is not None:
                directives.append((path, no, reason))
            elif (not _expression_tail(prefixed, index)) and is_jsx_tag_line(last_code or ""):
                findings.append(finding(path = path, line = no, text = text[1:], shape = "tag-line"))

        if (not stripped) or _is_comment_open(stripped) or _is_comment_body(stripped):
            continue

        last_code = stripped

    return findings, directives


def _expression_tail(lines: list[str], index: int) -> bool:
    """True when the nearest NON-blank line AFTER ``lines[index]`` opens with a
    closing parenthesis.

    That is the shape of a TypeScript comment sitting between a JSX expression
    and its closing paren — `</main>` / `// note` / `);` — where the note is
    trivia outside any element and renders nothing. The window is three hunk
    lines; beyond it the walk stays silent either way.
    """
    for position in range(index + 1, min(len(lines), index + 4)):
        text = lines[position][1:] if lines[position][:1] in "+- " else lines[position]
        stripped = text.strip()

        if not stripped:
            continue

        return stripped.startswith(")")

    return False


def _vue_template_line_numbers(text_lines: list[str]) -> set[int]:
    """1-based line numbers OUTSIDE `<script>`/`<style>` blocks.

    A block opens on a line starting with the tag and closes on its matching
    end tag — the SFC grammar's own boundary, good enough to tell a template's
    rendered text from a script's real comment.
    """
    out: set[int] = set()
    block: str | None = None

    for no, raw in enumerate(text_lines, 1):
        low = raw.strip().lower()

        if block is not None:
            if (block == "script") and ("</script" in low):
                block = None
            elif (block == "style") and ("</style" in low):
                block = None
            continue

        if low.startswith("<script"):
            block = "script"
            continue

        if low.startswith("<style"):
            block = "style"
            continue

        out.add(no)

    return out


def _git_show_lines(root: str, rev: str, path: str) -> list[str] | None:
    """The NEW-side lines of ``path`` at ``rev``, or `None` when git cannot.

    A missing entry is the caller's refusal signal, never a silent empty file:
    an empty list would read as "the template is gone" and wave the hunk
    through. Bytes are decoded with ``errors='replace'`` and every failure —
    OSError, ValueError (a NUL in the path), a non-zero exit — becomes `None`,
    the same safe contract as the comment gate's contents reader (adv round 1,
    S2: an undecodable `.vue` used to crash the merge gate instead of refusing
    it).
    """
    try:
        probe = subprocess.run(["git", "-C", root, "show", f"{rev}:{path}"], capture_output = True)
    except (OSError, ValueError):
        return None

    if probe.returncode != 0:
        return None

    text = probe.stdout.decode("utf-8", errors = "replace")
    return [line[:-1] if line.endswith(chr(13)) else line for line in text.split(chr(10))]



def vue_needs_text(diff: str) -> bool:
    """True when a `.vue` section of ``diff`` ADDS a comment-shaped line.

    This is the cheap pre-test for the checkout requirement: whole-file block
    state is only needed to JUDGE an added `//` line, so a `.vue` edit that
    adds no such line must not demand a checkout (adv round 1, S2 — the old
    any-`.vue`-in-diff test refused legitimate `.vue` PRs in checkout-less
    runs). Direction of error: an added `/*` opener whose line a stricter
    parser would not call a comment makes this True and fetches text — the
    safe side.
    """
    # py-style-ok: no-block-imports: lazy, same contract as the gate wiring's own imports.
    from celestia_devtools.lint.comment_gate import iter_diff_files, split_diff_sections

    sections = split_diff_sections(diff)
    paths = list(iter_diff_files(diff))

    for section, (_old, new) in zip(sections, paths, strict = True):
        if (not new) or (not new.lower().endswith(".vue")):
            continue

        for no, text in _hunk_lines(section):
            if (no >= 0) and text.startswith("+") and _is_comment_open(text[1:]):
                return True

    return False


def check_diff(diff: str, *, root: str | None = None, rev: str | None = None, contents: dict[str, list[str]] | None = None) -> report:
    """Judge every ADDED frontend line in ``diff``; a :class:`report`, never an
    exception.

    ``contents`` maps a path to its whole NEW-side text and pre-empts the git
    read; ``root``/``rev`` let the gate fetch `.vue` text itself, the same
    contract the comment gate runs. A `.vue` file whose text cannot be
    established becomes a PROBLEM (fail-closed): the block state behind an
    added `//` line is unknowable without the file, and guessing is the
    defect class this gate exists to close.
    """
    # py-style-ok: no-block-imports: lazy, same contract as the comment gate's wiring.
    from celestia_devtools.lint.comment_gate import iter_diff_files, split_diff_sections

    known = dict(contents or {})
    sections = split_diff_sections(diff)
    paths = list(iter_diff_files(diff))
    problems: list[str] = []
    findings: list[finding] = []
    directives: list[tuple[str, int, str]] = []
    scanned_files = 0
    added_lines = 0

    # `.vue` needs whole-file text for the block state; fetch the new side for
    # every such path once, from the checkout when one is named.
    vue_paths = [new for (_old, new) in paths if new and new.lower().endswith(".vue")]

    for path in vue_paths:
        if path in known:
            continue

        lines = None if (root is None) or (rev is None) else _git_show_lines(root, rev, path)

        if lines is not None:
            known[path] = lines

    # strict on purpose: both lists come from the same split, and a desync is
    # a bug this gate must not paper over by silently skipping a tail.
    for section, (_old, new) in zip(sections, paths, strict = True):
        if not new:
            continue

        suffix = new.rsplit("/", 1)[-1].lower()
        judged = suffix.endswith((".tsx", ".jsx", ".vue"))

        if not judged:
            continue

        scanned_files += 1
        hunk = _hunk_lines(section)
        added = [(no, text) for no, text in hunk if text.startswith("+")]
        added_lines += len(added)

        if suffix.endswith(".vue"):
            file_lines = known.get(new)
            template_numbers = None if file_lines is None else _vue_template_line_numbers(file_lines)
            prefixed = [text for _no, text in hunk]
            # The directive window must be indexed over the HUNK's lines (the
            # ±1 neighbours live there), not over the `added` sub-list — the
            # two indices diverge as soon as a context line precedes the
            # comment (adv delta S2: false green when an unrelated directive
            # sat two hunk lines up, false red for a directive two lines
            # above the note).
            positions = [position for position, (_no, text) in enumerate(hunk) if text.startswith("+")]

            for added_index, (no, text) in enumerate(added):
                if not _is_comment_open(text[1:]):
                    continue

                if template_numbers is None:
                    problems.append(f"{new}:{no}: the hunk adds a comment-shaped line but the file's new-side text is unreadable here — the template/script block state behind it is unknowable, refusing rather than guessing")
                    continue

                if no not in template_numbers:
                    continue

                index = positions[added_index]
                reason = _directive_reason(prefixed, index)

                if reason is not None:
                    directives.append((new, no, reason))
                else:
                    findings.append(finding(path = new, line = no, text = text[1:], shape = "vue-template"))

            continue

        section_findings, section_directives = _scan_tsx_section(new, hunk)
        findings.extend(section_findings)
        directives.extend(section_directives)

    skipped = None

    if scanned_files == 0:
        skipped = f"no .tsx/.jsx/.vue changes in the diff — nothing to judge ({len(paths)} file section(s) walked)"

    return report(scanned_files = scanned_files, added_lines = added_lines, findings = tuple(findings),
        problems = tuple(problems), directives = tuple(directives), skipped = skipped)


def _selftest() -> int:
    """Walk a synthetic corpus and exit non-zero on any missed expectation.

    The controls, each with its bite: the field shape reds; the sibling and
    closer shapes red; a generic-tail and an arrow-tail line do NOT fire; the
    directive with a real reason passes and a short one does not; a `.vue`
    template line reds, its script twin does not; unreadable `.vue` text
    refuses; and a diff with no frontend file is a loud skip.
    """
    fail: list[str] = []

    def expect(ok: bool, label: str) -> None:
        print(("ok   " if ok else "FAIL ") + label)

        if not ok:
            fail.append(label)

    field = """diff --git a/src/Roster.tsx b/src/Roster.tsx
--- a/src/Roster.tsx
+++ b/src/Roster.tsx
@@ -10,6 +10,7 @@ export default defineComponent({
   return (
   <div class="row">
+    // shrink-0: once the column is bounded the avatar renders
     <Avatar />
   </div>
   );
"""
    one = check_diff(field)
    # The note lands at new-side line 12: the @@ starts at 10 and two context
    # lines precede the addition.
    expect((not one.ok) and (len(one.findings) == 1) and (one.findings[0].line == 12), "field shape: one finding at the added line")

    siblings = """diff --git a/src/X.tsx b/src/X.tsx
--- a/src/X.tsx
+++ b/src/X.tsx
@@ -4,5 +4,7 @@
     <span />
+
+    // sibling note after a blank line
     <span />
     </div>
"""
    two = check_diff(siblings)
    expect(len(two.findings) == 1, "sibling shape: one finding after blank line")

    generics = """diff --git a/src/Y.tsx b/src/Y.tsx
--- a/src/Y.tsx
+++ b/src/Y.tsx
@@ -1,4 +1,6 @@
     const cache = new Map<string, number>();
+    // a plain code comment, not JSX
     const render = (item: T) =>
+    // another plain code comment
       renderItem(item);
"""
    three = check_diff(generics)
    expect(three.ok and (three.findings == ()), "generics and arrows do not fire")

    waived = """diff --git a/src/Z.tsx b/src/Z.tsx
--- a/src/Z.tsx
+++ b/src/Z.tsx
@@ -1,3 +1,4 @@
     <div>
+    // documented sample text jsx-text-gate-ok: template-literal prose sample kept verbatim
     </div>
"""
    four = check_diff(waived)
    expect(four.ok and (len(four.directives) == 1), "directive with a real reason passes and is printed")

    short = """diff --git a/src/W.tsx b/src/W.tsx
--- a/src/W.tsx
+++ b/src/W.tsx
@@ -1,3 +1,4 @@
     <div>
+    // note jsx-text-gate-ok: because
     </div>
"""
    five = check_diff(short)
    expect(not five.ok, "a short directive reason does not pass")

    vue_hit = """diff --git a/src/Page.vue b/src/Page.vue
--- a/src/Page.vue
+++ b/src/Page.vue
@@ -2,4 +2,5 @@
   <template>
     <div class="page">
+      // this would render inside the template
       <span /></div>
"""
    text = "<template>\n  <div>\n    <span />\n  </div>\n</template>\n"
    six = check_diff(vue_hit, contents = {"src/Page.vue": text.split(chr(10))})
    expect((not six.ok) and (len(six.findings) == 1), "vue template comment line reds with file text")

    vue_script = vue_hit.replace("<div class=\"page\">", "<div>")
    script_text = "<script setup>\nconst a = 1;\n// plain comment\n</script>\n" + text
    seven = check_diff(vue_script, contents = {"src/Page.vue": script_text.split(chr(10))})
    expect(seven.ok, "vue script-block comment does not fire")

    no_text = check_diff(vue_hit)
    expect((not no_text.ok) and bool(no_text.problems), "unreadable .vue text refuses (fail-closed)")

    empty = """diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1,2 @@
 hello
+world
"""
    eight = check_diff(empty)
    expect(bool(eight.skipped) and eight.ok, "no frontend file is a loud skip")

    print(f"{'PASS' if not fail else 'FAIL'}: jsx-text-gate selftest, {len(fail)} failure(s)")

    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(_selftest())
