#!/usr/bin/env python3
"""comment-gate - a behaviour claim in a test comment must name its mutation.

*Why this exists:* three consecutive seam PRs (hikari #1476 / #1478 / #1482)
shipped **correct production code** and **wrong prose**: the tests pinned the
behaviour, and the comments beside them asserted what the pin "catches", "does
NOT catch", "only reds when", or what "measured" showed. Those sentences were
written from memory, not copied from a probe run, and four of them survived a
round of self-review only to be refuted in the next one — four review rounds
spent on description, none on code. "Every factual claim in a comment must be
recomputable" is a *discipline*, and a discipline depends on remembering; this
gate is the mechanical probe that turns it into "cannot forget".

*Boundary - what this is NOT:* it cannot judge whether a claim is **true** (a
verdict needs the reference semantics, which no text scan has — the same blind
spot ``doc_lint`` has, and a guess would manufacture false greens). It checks
one mechanical proxy instead: **wherever a comment claims behaviour, the same
comment block must be able to point at the mutation that proved it.** With a
mutation id the next reader can re-run the proof; without one the claim is
unverified by construction, and is reported as such.

*Scope — deliberately narrow:*

* **Test files only** (``*.test.*`` / ``*.spec.*`` / ``*_test.*`` /
  ``test_*.*`` / any path segment named ``test`` / ``tests``). Production
  comments are out of scope: the false claim this gate was built from started
  in ``useHighlight.ts``, and it was found by review, not by a scanner. Seam-pin
  comments in test files are where behaviour claims concentrate, and widening
  the scan trades a real signal for a flood of ``never`` / ``always`` in
  ordinary code comments.
* **Added or modified comment lines only** (a diff, not the tree). The gate is
  a pre-merge gate for *this change*; a pre-existing claim is somebody else's
  review round, not a reason to block this one. A line the diff MOVES is still
  judged, deliberately: the diff alone cannot tell a formatter's re-indent from
  a claim carried away from the anchor that pinned it, and review round 1 of
  #398 measured both mistakes in the two directions. Such a line is counted and
  named in the skip line instead; giving it an exemption needs a rule about the
  anchor's travel, which is its own change.
* **Nothing to judge is a loud skip, not a refusal** — but only on agreement.
  A diff that adds no comment line of its own to a test file (a formatting-only
  change, a new test with no prose) has nothing for this gate to judge. It is
  skipped and the skip is announced, *provided* an independent re-count of the
  same diff also finds no such line; when the two disagree the scanner is the
  one presumed broken, and the gate refuses as it always did.
* **Comment text only**: a line the scanner is not sure is a comment (a code
  line inside a context run, say) is never accused. The corpus proves why —
  ``as [never]`` in a code line hits the vocabulary twice per file.

*Anchor — what counts as a mutation reference* (the second half of the rule, so
it cannot be satisfied by "the word mutation appears somewhere"):

* an explicit annotation — ``MUT:<id>`` where ``<id>`` is ``[A-Za-z0-9._-]{1,64}``,
  or ``mutate:<slug>`` with the same body. Case-insensitive (``mut:`` /
  ``MUTATE:`` both bind, because a reader who is looking for the anchor is not
  helped by the gate refusing for decoration), and required to carry a non-empty
  id — a bare ``MUT:`` names nothing and anchors nothing.
* a **reference to the PR's mutation table** (``mutation table`` / ``变异表``),
  which is where the probe ids live when a PR pins them in its body rather than
  in the file;
* **a row of that table**: a markdown row that names the mutation and states the
  verdict (``| drop the guard | 3 green |``), or a bullet / numbered item with
  an arrow (``- drop the guard → 3 red``). A prose sentence that merely says
  "mutating X reds this" is not a row — it is the very shape of a claim written
  from memory, and accepting it would make the gate agree with itself.

*Waiver:* ``--waiver`` does not cover this gate (that channel suppresses exactly
one refusal, ``verify record c3 < 3``, and a waiver channel whose whole purpose
is "the description was shaky" would be self-defeating here). The only
exception is ``comment-gate-waiver: <reason>`` in the PR body, read by the merge
gate and announced on stdout — it is never a silent pass, and it never reaches
this module.
"""

from __future__ import annotations
import argparse
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping, Sequence

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2

#: How far from a claim line its mutation anchor may sit, in either direction.
#: Ten lines is the design number: it spans a paragraph of prose plus the
#: ``expect(...)`` block it introduces, and stops before an unrelated claim
#: further down the file can excuse this one.
ANCHOR_WINDOW = 10

#: Behaviour-statement vocabulary, matched case-insensitively as SUBSTRINGS. The
#: English entries plus the design document's four CJK ones (seam-pin comments in
#: this org are written in both languages). Two entries are deliberately shorter
#: than the word a reader sees: ``catch`` covers ``catches``/``caught``, ``reds``
#: covers ``reddens``, and ``doesn't`` is listed beside ``does not`` because the
#: contraction is what people actually write. A review round flagged ``catches``
#: as redundant next to ``catch``; it is, and that is the intent — every entry
#: that can match is listed in full so a reader can see why a line was hit.
BEHAVIOUR_TERMS: tuple[str, ...] = ("measured", "verified", "reds", "reddens", "does not", "doesn't", "catches", "catch", "only when", "never", "always", "抓不住", "抓住", "只在", "只有.*时才")

#: A mutation id: ``MUT:<id>`` / ``mutate:<slug>``. The body must be non-empty —
#: a bare ``MUT:`` names nothing, so it anchors nothing. Case-insensitive because
#: a reader looking for the anchor gains nothing from the gate refusing over
#: capitalisation.
_EXPLICIT_ANCHOR = re.compile(r"(?:MUT|MUTATE):\s*(?P<id>[A-Za-z0-9._-]{1,64})", re.IGNORECASE)

#: A reference to the PR's mutation table (``mutation table``, ``变异表``). This
#: is the third anchor form the design names: the claim points at the table, and
#: the table is what a reviewer re-runs. It is a *reference*, not a verdict —
#: the row shape below is what a row inside the table must look like.
_TABLE_REFERENCE = re.compile(r"mutation\s+table|变异表|mutation\s+matrix", re.IGNORECASE)

#: Prose that removes a line from the gate's reach. A ``comment-gate-ok:``
#: directive is the escape hatch for a claim the author can defend without a
#: mutation (a reproducibility note about a toolchain quirk, say). The reason is
#: part of the pattern, not a nicety: review round 5 pointed out that a bare
#: ``comment-gate-ok:`` suppressed a claim with no argument at all, which makes
#: the escape hatch the one silent path in an otherwise announce-everywhere
#: design. :data:`DIRECTIVE_REASON_MIN` is the same argument standard the PR-body
#: waiver is held to. ``MUT:`` / ``mutate:`` are never treated as a directive.
DIRECTIVE_REASON_MIN = 20
DIRECTIVE = re.compile(r"comment-gate-ok:[ \t]*(?P<reason>.*)$", re.IGNORECASE)
#: A structured declaration the sibling gate owns: `tests-retired: <path> — <reason>`
#: is the test-boundary gate's release line (lint/test_boundary.py). It is a
#: record, not a behaviour claim, so it is neither scanned nor counted here —
#: counting it made a retirement-only diff trip the zero-hit self-check and
#: refuse the very line the other gate asks the author to write (found while
#: wiring test-boundary into the merge chain). MUT:tests-retired-is-not-prose.
#:
#: The declaration itself, once the comment opener is off: `tests-retired: <path>
#: — <reason>` — path and reason non-empty, the path running to the separator so
#: a path with a space can be named, a SPACED ASCII ` - ` accepted beside the em
#: dash (an unspaced hyphen would cut a hyphenated path). The path must START
#: with a non-space character: with `.+?` the `\s*` before it handed back one
#: space, so `tests-retired: — <claim>` was a release whose path was `" "`,
#: and the claim rode it (adv lane, second delta). ONE regex for BOTH gates: the
#: sibling reads its ``(path, reason)`` from this same match, so a line exempted
#: here is a release there and a malformed line is NEITHER — it is judged as
#: prose (adv lane: a comment that started with the marker but carried no path
#: or separator was exempted here, honoured by nobody, and passed both gates
#: without a word; the substring match before it exempted any line that merely
#: mentioned the notation — mut lane).
RELEASE_RECORD = re.compile(r"tests-retired:\s*(?P<path>\S.*?)\s*(?:—|\s-\s)\s*(?P<reason>\S.*)", re.IGNORECASE)
#: The comment openers :func:`comment_body` accepts, as a SUBSET of them (a
#: string prefix before `"""` and not before `'''`, as there): every opener it
#: knows is accepted when the declaration follows directly; one it does not know
#: is still a comment and is judged as prose. `test_release_openers`
#: (`tests/test_pr_gate.py`) pins the first half.
_RELEASE_OPENER = re.compile(r"^\s*(?://|/\*\*?|\*/|\*|#(?!\[)|--|;|<!--|[rRuUbBfF]{0,2}\"\"\"|''')\s*", re.IGNORECASE)
#: Code-point classes that never stand alone as a character: format controls
#: (Cf — the zero-width family, the soft hyphen), combining marks (Mn/Me) and
#: controls (Cc). This is a statement about characters, not about file names —
#: a POSIX file may be called U+200B — and whitespace is refused for the same
#: reason: a path is a NAME, and these do not make one. `\S` only ruled out
#: whitespace, so a path made of U+200B was a record (adv lane, third delta).
#: Judged by class, never by a list of code points — a list always has a next
#: entry.
#:
#: What this does NOT claim: that the character is legible. A filler glyph
#: (BRAILLE PATTERN BLANK, HANGUL FILLER) is a character of its own, so a path
#: may be one; such a release exempts no loss and no OTHER line — it only takes
#: itself out of the claim scan, exactly as a release naming any other path
#: with no loss does, and it is announced as unused (mut lane, fourth delta —
#: the answer is the announcement, not a wider class list).
_UNNAMEABLE = frozenset({"Cf", "Mn", "Me", "Cc"})

def _names_a_file(path: str) -> bool:
    """True when ``path`` carries at least one character that can be a name.

    Whitespace cannot, and neither can a character of a class that never stands
    alone (see :data:`_UNNAMEABLE`). Legibility is not the test — see there.
    """
    return any(((not ch.isspace()) and (unicodedata.category(ch) not in _UNNAMEABLE)) for ch in path)

def release_records(text: str) -> list[tuple[str, str]]:
    """Every ``(path, reason)`` the comment ``text`` declares — else ``[]``.

    A release is a line that is a COMMENT (the marker set :func:`comment_body`
    accepts) whose comment text BEGINS with the declaration in its full form.
    Three shapes are prose, not a release, and the comment gate judges them as
    such: a line that merely mentions the notation, a line with no comment
    opener at all (a Python docstring continuation — the marker is REQUIRED),
    and a line that starts with the marker but names no path or no reason — a
    path has to carry at least one character that can be a name
    (:func:`_names_a_file`), so a path made of zero-width marks is not a path.
    The exemption here and the release in the sibling gate are the SAME match
    (:data:`RELEASE_RECORD`), so the two sets cannot drift apart.
    """

    if comment_body(text) is None:
        return []

    opener = _RELEASE_OPENER.match(text)

    if opener is None:
        return []

    rest = text[opener.end():]

    if RELEASE_RECORD.match(rest) is None:
        return []

    records = [(found.group("path"), found.group("reason").strip()) for found in RELEASE_RECORD.finditer(rest)]

    for path, _reason in records:
        if not _names_a_file(path):
            return []

    return records

def is_release_line(text: str) -> bool:
    """True when ``text`` is the sibling gate's release line — ONE definition.

    Both gates call THIS predicate (the sibling through :func:`release_records`),
    so the set of lines exempted here is exactly the set the scanner honours
    there: `--`, `;` and `<!--` used to be honoured by one and not the other,
    which left the seam this function closes.
    """
    return bool(release_records(text))

#: A mutation-table row. TWO shapes, both mechanical enough that a statement
#: writer cannot satisfy them by accident, which is the whole point — a plain
#: prose sentence like "removing the guard reds this case" is exactly the shape
#: of a claim written from memory, and accepting it would let the gate agree
#: with itself.
#:
#: * **verdict row** — a markdown table row (``| drop the guard | 3 red |``):
#:   a mutation verb plus a verdict (red / green / pass / fail / kill / survive);
#: * **bullet row** — a bullet or numbered item with an arrow (``- drop the
#:   guard → 3 red``), optionally carrying its own id.
_ROW_VERDICT = re.compile(r"\b(?:red|reds|green|stays green|passes|pass|fails|fail|kill(?:s|ed)?|survive[ds]?|survival|crash(?:es)?)\b|红|绿", re.IGNORECASE)
_ROW_TABLE = re.compile(r"^\s*\|.*\|[ \t]*$")
_ROW_ACTION = re.compile(r"\b(?:drop(?:s|ped|ping)?|delet(?:e|es|ed|ing)|remov(?:e|es|ed|ing)|" r"replac(?:e|es|ed|ing)|invert(?:s|ed|ing)?|bypass(?:es|ed|ing)?|" r"swap(?:s|ped|ping)?|mutat(?:e|es|ed|ing)|stub(?:s|bed|bing)?|" r"short-?circuit(?:s|ed|ing)?|reorder(?:s|ed|ing)?|" r"return(?:s|ed|ing)? earlier|" r"删(?:掉|除)?|替换|反转|绕过|变异)", re.IGNORECASE)
_ROW_ARROW = re.compile(r"→|->|=>|⇒")

#: ``//`` and ``/* */`` comment openers (JS/TS, Rust, Go, Swift, Kotlin, C-family).
_SLASH_COMMENT = re.compile(r"^\s*(?://|/\*|\*|\*/)")
#: ``#`` comments (Python, shell, TOML, YAML, Ruby). ``#!`` shebangs included —
#: harmless, they never carry behaviour vocabulary.
_HASH_COMMENT = re.compile(r"^\s*#(?!\[)")
#: A Python docstring (and its continuations), opened or closed by a triple
#: quote. Docstrings are how Python states what a test pins, so leaving them out
#: of the scanner's reach meant a docstring could claim behaviour with no anchor
#: at all — measured on PR #306's own successor: a docstring saying "reverting
#: `_header_text` reds this test and nothing else" was invisible to the gate
#: that exists to catch exactly that sentence.
_DOCSTRING = re.compile(r'^\s*(?:[rRuUbBfF]{0,2}"""(?!")|\'\'\'(?!\'))')
#: ``--`` comments (Lua, SQL, Haskell).
_DASH_COMMENT = re.compile(r"^\s*--")
#: ``;`` comments (Lisp family).
_SEMI_COMMENT = re.compile(r"^\s*;")
#: ``<!-- -->`` HTML/Markdown.
_HTML_COMMENT = re.compile(r"^\s*<!--")

_TEST_NAME = re.compile(r"(?:\.(?:test|spec)\.[^/]+$)|(?:_test\.[^/]+$)|(?:(?:^|/)test_[^/]+$)", re.IGNORECASE)
_TEST_SEGMENTS = frozenset({"test", "tests", "__tests__", "spec", "specs"})
_HUNK_HEADER = re.compile(r"^@@ -(?P<old_start>\d+)(?:,(?P<old_count>\d+))? \+(?P<start>\d+)(?:,(?P<new_count>\d+))? @@")

def _decode_git_quoted(word: str) -> str:
    """The bytes inside a git-quoted header word, decoded as the UTF-8 they are.

    git quotes a path by escaping its non-ASCII and special BYTES (octal
    backslash escapes) inside double quotes. The escapes name bytes, not
    characters, so the string is unescaped to a byte string first and decoded
    as UTF-8 after — decoding first turns every multibyte character into
    mojibake (measured: the octal for a CJK name read back as latin-1). An
    undecodable result is returned as written: the caller decides whether the
    path is a test file, and inventing a path from a malformed header is the
    fail-open this parser exists to close.
    """

    try:
        return word[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape").encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return word

def _unquote_path(word: str) -> str:
    """The filesystem path a diff header word names, in either git spelling.

    The bare form is taken as written (minus its ``a/`` or ``b/`` prefix); the
    quoted form is a C-style string, so the escapes are decoded and the prefix
    dropped after decoding — a path whose first byte git happened to escape is
    then still recognised as the same path. An undecodable word is returned as
    written rather than raised: the caller's own "is this a test path" test is
    what decides, and guessing a path out of a malformed header would be the
    same fail-open in a new place.
    """

    if word.startswith('"') and word.endswith('"') and (len(word) > 1):
        try:
            word = _decode_git_quoted(word)
        except (UnicodeDecodeError, UnicodeEncodeError):
            return word

    # The prefix goes after decoding: in the bare spelling it is the first two
    # characters, and in the quoted one those two bytes were escaped with the
    # rest of the path.
    if (len(word) > 2) and (word[1] == "/"):
        return word[2:]

    return word

#: git quotes a header word for any path with a non-ASCII byte, a quote, a
#: backslash or a control character (core.quotePath defaults to true) and
#: never for a space. A diff --git header is two words around one separating
#: space, and either word may be a quoted string that itself contains spaces,
#: so no pattern can split it from the left: _header_paths anchors the NEW word
#: from the right and takes the old side as what precedes it. Two earlier cuts
#: were wrong in opposite directions -- a bare-only pattern dropped every quoted
#: path (round 1 S2), a non-space-run pattern dropped every spaced path (round
#: 2 S0) -- each time turning a master refusal into a skip.
def _header_paths(raw: str) -> tuple[str, str] | None:
    """Split a `diff --git` line into ``(old, new)``, in either git spelling.

    The new-side word is read from the RIGHT: a quoted word ends at the last
    quote and opens at the first unescaped quote before it; a bare word runs to
    the end of the line and may contain spaces, so it starts after the last
    ` b/` separator. Everything before that is the old-side word, quoted or bare.
    Returns `None` for anything that is not a `diff --git` line.
    """
    prefix = "diff --git "

    if not raw.startswith(prefix):
        return None

    rest = raw[len(prefix):]
    quote = '"'
    backslash = chr(92)

    if rest.endswith(quote) and (len(rest) > 1):
        close = len(rest) - 1
        i = close - 1

        while (i > 0) and not ((rest[i] == quote) and (rest[i - 1] != backslash)):
            i -= 1

        if i <= 0:
            return None

        return _unquote_path(rest[: i - 1].rstrip()), _unquote_path(rest[i:])

    # A quoted OLD word followed by a bare NEW one: the separator is the first
    # space after the old word's closing quote.
    if rest.startswith(quote):
        close = _closing_quote(rest)

        if close < 0:
            return None

        return _unquote_path(rest[: close + 1]), _unquote_path(rest[close + 1:].lstrip())

    # Both words bare. git writes exactly one space between them, and for an
    # unrenamed file the two paths are identical — so the separator is the one
    # space at which the old word (minus its a/) equals the new word (minus its
    # b/). Searching from the right instead split a path that CONTAINS " b/"
    # (tests/my b/plain.txt) at the wrong place and the merge chain skipped the
    # file (#398 round 3, S1). A rename has no such space; it falls back to the
    # rightmost candidate, which is the only reading left.
    candidates = [i for i in range(len(rest)) if rest.startswith(" ", i) and rest.startswith("b/", i + 1)]
    same_path = [i for i in candidates if (rest[2:i] == rest[i + 3:]) and rest.startswith("a/")]

    if not candidates:
        return None

    sep = same_path[0] if same_path else candidates[-1]

    return _unquote_path(rest[:sep]), _unquote_path(rest[sep + 1:])

def _closing_quote(rest: str) -> int:
    """Index of the quote that CLOSES the word opening at `rest[0]`, or -1."""
    backslash = chr(92)
    i = 1

    while i < len(rest):
        if (rest[i] == '"') and (rest[i - 1] != backslash):
            return i

        i += 1

    return -1

def _new_file_path(raw: str) -> str | None:
    """The path a ``+++ <word>`` line names, in either git spelling."""

    if not raw.startswith("+++ "):
        return None

    # The path ends at the first TAB. git ends a spaced path's +++ line with a
    # bare tab (it marks the absence of a newline in the old file); a GNU
    # diff -ruN label follows that tab with a timestamp. Neither is the path.
    return _unquote_path(raw[4:].split(chr(9))[0])

@dataclass(frozen = True)
class claim:
    """One behaviour claim with no anchor in reach."""

    path: str
    line: int
    text: str
    terms: tuple[str, ...]

    def render(self) -> str:
        # The terms ride along when they include a marker the report must SHOW
        # (a thin `comment-gate-ok:` reason): a refusal that does not say why is
        # the silence the gate exists to remove (review round 6).
        marker = f"  [{', '.join(self.terms)}]" if any(term.startswith("comment-gate-ok") for term in self.terms) else ""
        text = self.text.strip().lstrip(DOC_CONTINUATION).strip()
        return f"{self.path}:{self.line}: {text}{marker}"

@dataclass(frozen = True)
class report:
    """The gate's whole verdict: scans, claims, misses, and the refusals."""

    scanned_lines: int
    hits: int
    claims: tuple[claim, ...]
    problems: tuple[str, ...]
    #: The loud skip, when the gate had nothing to judge and an independent
    #: re-count agreed. `None` whenever the gate judged anything or refused.
    skipped: str | None = None

    @property
    def ok(self) -> bool:
        return not self.problems

def behaviour_terms(text: str) -> tuple[str, ...]:
    """The vocabulary entries ``text`` hits (empty = not a behaviour claim)."""
    hits: list[str] = []
    lowered = text.lower()

    for term in BEHAVIOUR_TERMS:
        if ".*" in term:
            if re.search(term, text):
                hits.append(term)
        elif term.lower() in lowered:
            hits.append(term)

    return tuple(hits)

def is_test_path(path: str) -> bool:
    """True when ``path`` names a test file (by name or by containing directory)."""
    normalised = path.replace("\\", "/")

    if _TEST_NAME.search(normalised):
        return True

    return any(part.lower() in _TEST_SEGMENTS for part in normalised.split("/")[:-1])

def comment_body(line: str) -> str | None:
    """The text of ``line`` when it is a comment or a doc line, else ``None``.

    A doc comment's continuation lines start with ``*`` and carry the sentence,
    so they count as comment text. Blank lines inside a block comment are
    comments too (they carry nothing, and returning ``None`` keeps the scan
    statistics about *text*).
    """

    if _SLASH_COMMENT.match(line) or _HASH_COMMENT.match(line):
        return line

    if line.startswith(DOC_CONTINUATION):
        return line[len(DOC_CONTINUATION):]

    if _DASH_COMMENT.match(line) or _SEMI_COMMENT.match(line) or _HTML_COMMENT.match(line):
        return line

    # `https://` inside code is not a comment: the triple-quote opener is what
    # decides, and a continuation line of a docstring is plain prose with no
    # marker at all — the block state that makes those visible lives in
    # `_docstring_blocks`, which the diff walker calls.
    if _DOCSTRING.match(line):
        return line

    return None

#: Zero-width characters a "reason" could hide behind: ``str.strip()`` removes
#: whitespace and nothing else, so twenty U+200B satisfied the floor before
#: review round 6. Mirrors ``pr_gate._visible_len``'s filter.
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff\u2060"), None)

def _visible(text: str) -> str:
    """``text`` without leading/trailing space or zero-width characters."""
    return text.translate(_INVISIBLE).strip()

def _strip_comment_prefix(line: str) -> str:
    """The line without its comment opener (and, on doc rows, the leading ``*``)."""
    return re.sub(r"^\s*(?://|/\*|\*|#|--|;)\s?", "", line).rstrip()

def _is_row(line: str) -> bool:
    """True when ``line`` is one row of a mutation table (either row shape)."""
    stripped = _strip_comment_prefix(line).strip()

    if not stripped:
        return False

    if _ROW_TABLE.match(stripped):
        return bool(_ROW_ACTION.search(stripped)) and bool(_ROW_VERDICT.search(stripped))

    is_item = bool(re.match(r"^(?:[-*+]|\d+[.)])\s+\S", stripped))

    if not is_item:
        return False

    if not (_ROW_ACTION.search(stripped) or re.search(r"mutate|mutation|变异", stripped, re.IGNORECASE)):
        return False

    return bool(_ROW_VERDICT.search(stripped) or _ROW_ARROW.search(stripped))

def is_anchor(line: str) -> bool:
    """True when ``line`` can prove a claim (an id, a table reference, a row)."""
    line = line.removeprefix(CONTEXT_MARK)
    return _anchor_text(line)

def _anchor_text(line: str) -> bool:
    """The anchor test itself (callers strip the context marker first).

    Only COMMENT text can anchor, mirroring the claim rule: a code line that
    happens to contain `MUT: x` inside a string literal — or a line whose
    content is `+// MUT: x`, which is content, not a comment — must not certify
    a neighbouring claim. Review round 4 found the earlier fallback
    (`probe = body if body is not None else line`) let exactly that through.
    """
    body = comment_body(line)

    if body is None:
        return False

    if _EXPLICIT_ANCHOR.search(body) or _TABLE_REFERENCE.search(body):
        return True

    return _is_row(body)

def anchored(window: Iterable[str]) -> bool:
    """True when any line of ``window`` carries a mutation anchor."""
    return any(is_anchor(line.removeprefix(CONTEXT_MARK)) for line in window)

def scan_comment_block(lines: Sequence[str], path: str, line_numbers: Sequence[int]) -> tuple[list[claim], int]:
    """Claims without an anchor and the number of claim lines in ``lines``.

    ``lines`` are the lines of one section (blank lines allowed inside a doc
    comment) and ``line_numbers`` their positions in the FILE. The anchor window
    is :data:`ANCHOR_WINDOW` **file lines** on either side, clamped to the
    section: slicing by index instead made a patch that SKIPS lines (``-U0``
    hunks, an elided gap) look adjacent — a claim at line 1 and an anchor at
    line 17 sat ten indices apart and bound, which is the whole defect the
    round-2 review found. Widening past the section on both sides would let a
    neighbouring function's table excuse an unrelated claim — the section is the
    unit a reader actually reads.
    """
    claims: list[claim] = []
    hits = 0

    for index, text in enumerate(lines):
        # Only COMMENT text can carry a claim. A code line in the window
        # matches the vocabulary often enough (`as [never]` in the corpus) and
        # reported as an accusation against a code line — measured twice.
        if text.startswith(CONTEXT_MARK):
            continue

        if comment_body(text) is None:
            continue

        terms = behaviour_terms(text)

        if not terms:
            continue

        hits += 1

        directive = DIRECTIVE.search(text)

        if directive is not None:
            reason = _visible(directive.group("reason"))

            if len(reason) >= DIRECTIVE_REASON_MIN:
                continue

            # A directive without an argument suppresses nothing: the claim is
            # reported, and the reader sees why (the reason was too thin).
            terms = (*(term for term in terms), "comment-gate-ok with a thin reason")

        # Distance is measured in FILE LINE NUMBERS, not list indices: a diff
        # that skips lines would otherwise make a distant anchor look adjacent.
        here = line_numbers[index]
        low = max(0, here - ANCHOR_WINDOW)
        high = here + ANCHOR_WINDOW
        window = [text for text, number in zip(lines, line_numbers, strict = True) if low <= number <= high]

        if anchored(window):
            continue

        claims.append(claim(path = path, line = line_numbers[index], text = _claim_text(text), terms = terms))

    return claims, hits

def _claim_text(line: str) -> str:
    """A claim's text with the walker's own markers removed.

    Both sentinels are internal: :data:`CONTEXT_MARK` marks a line that is
    GEOMETRY only, and :data:`DOC_CONTINUATION` marks a prose line with no
    opener of its own. A claim can be built from a line carrying either (a docstring continuation
    nested in a context run carries BOTH, and in the order ``\\x01\\x00``), and
    the markers then reach the reader through ``render()`` — a raw NUL in a
    report is unreadable in a terminal and invisible in a log (measured: a
    docstring continuation claim rendered as ``tests/x.py:2: \\x00Reverting``).
    The loop runs twice, once per marker: each pass removes whichever of the
    two is on the front, so order-independence is a side effect of covering
    both markers rather than a separate promise — deleting either strip reds
    ``test_a_claim_never_carries_the_walkers_own_markers``. Order-independence
    comes for free: two passes cover both arrival orders, and a single pass in
    either order leaves a marker behind.
    """
    text = line.strip()

    for _ in range(2):
        text = text.removeprefix(DOC_CONTINUATION).removeprefix(CONTEXT_MARK).strip()

    return text

def _comment_blocks(lines: Sequence[str], numbers: Sequence[int]) -> list[tuple[list[str], list[int]]]:
    """Group the comment lines of one file into contiguous blocks."""
    blocks: list[tuple[list[str], list[int]]] = []
    current: list[str] = []
    current_numbers: list[int] = []

    for line, number in zip(lines, numbers, strict = True):
        if comment_body(line) is None:
            if current:
                blocks.append((current, current_numbers))
                current, current_numbers = [], []

            continue

        # A blank-looking comment continuation (`` *``) is still a comment.
        current.append(line)
        current_numbers.append(number)

    if current:
        blocks.append((current, current_numbers))

    return blocks

def scan_file(path: str, text: str) -> tuple[list[claim], int]:
    """Scan one whole file's comments (the ``--file`` lane, for corpus probes)."""
    lines = [line[:-1] if line.endswith(chr(13)) else line for line in text.split(chr(10))]
    claims: list[claim] = []
    hits = 0

    for block_lines, block_numbers in _comment_blocks(lines, list(range(1, len(lines) + 1))):
        block_claims, block_hits = scan_comment_block(block_lines, path, block_numbers)
        claims.extend(block_claims)
        hits += block_hits

    return claims, hits

def scan_diff(diff: str, contents: Mapping[str, Sequence[str]] | None = None) -> tuple[list[claim], int, int, list[str]]:
    """Scan a unified diff; return ``(claims, hits, scanned_comment_lines, notes)``.

    Only ``+`` lines of test files are candidates — the gate judges what *this
    change adds*, and complaining about a file a PR merely touches would block
    work on evidence the author did not write.

    The unit of scanning is **one section of one file**, and a section is a run
    of lines the patch actually shows, laid out by **file line number**. The
    section CLOSES (it never splices) when the file changes, when a hunk starts
    after a gap of more than ``2 * ANCHOR_WINDOW`` file lines, when a hunk's
    start goes backwards (a concatenation, not a continuation), and at a blank
    comment line (``//`` on its own) — the spacer a reader reads as a section
    break, and exactly where a mutation table at the top of a heading block
    would otherwise leak into the next one.

    Every distance compared here is a FILE line number, never a count of patch
    lines: found the hard way (round 2), a hunk declared as one line but
    carrying ten made ``start - new_line`` look like a two-line gap while the
    file distance was sixteen, and an anchor sixteen lines away bound.

    *Docstring block state needs the WHOLE file, not the hunks.* A patch shows
    only the lines it changed, so a walker that advances the docstring state
    over hunk lines alone never sees the lines BETWEEN hunks — and a ``\"\"\"``
    that CLOSES a docstring then reads as one that OPENS it. Measured on
    hikari's artifact-retire branch (``a7c20c3b`` against ``master``): a closing
    ``\"\"\"`` in the second hunk of ``packages/wasm/component_descriptor_test.py``
    was read as an opener, which marked 8 more lines of that file as docstring
    prose than the file really has. (The commit first believed to be the
    corpus, ``49e96e0d``, touches one file and 18 lines — it is not it; the
    28482-line diff's 90-file name set matches ``a7c20c3b`` exactly.)

    To rebuild that corpus after ``a7c20c3b`` merges (a ``origin/master...a7c20c3b``
    comparison is then EMPTY, which reads as "the corpus is gone")::

        git -C <hikari> diff a7c20c3b^..a7c20c3b > /tmp/artifact-retire.diff
        # 28482 lines, 90 files, 4786045 bytes; the 8-lines-marked-as-prose
        # defect is the second hunk of packages/wasm/component_descriptor_test.py

    A merge-base spelling works too — ``git diff $(git merge-base a7c20c3b^ origin/master)..a7c20c3b``.

    ``contents`` is therefore the whole NEW-side file per changed path, and the
    state machine walks it: unshown lines only advance the state, shown ones are
    also classified. :func:`check_diff` fills ``contents`` from git.

    When ``contents`` is absent for a file — a ``--diff`` from somewhere with no
    checkout behind it, or a file git cannot produce — the walk has only the
    shown lines, and the two gaps it cannot bridge are reported as notes (the
    gate refuses): a line with no text at all, and a block still open at the
    last shown line. That is the other half of the same defect: an unterminated
    ``\"\"\"`` used to turn real code into comment text for the rest of the file,
    and a code line can then be refused as an anchorless claim — a fail-OPEN in
    a gate whose whole job is to refuse.

    ``contents`` is what makes that refusal narrow: with the whole new side
    known, "this hunk starts at line 25" is not a reason to refuse — only a
    block that really never closes in the FILE is.
    """
    claims: list[claim] = []
    hits = 0
    scanned = 0
    notes: list[str] = []
    #: ``(path, line, text)`` of every added test line, classified after the walk.
    shown_after_walk: list[tuple[str, int, str]] = []
    scanned_numbers: dict[str, set[int]] = {}
    per_file: list[tuple[str, list[list[tuple[int, str]]]]] = []
    section: list[tuple[int, str]] = []
    sections: list[list[tuple[int, str]]] = []
    current_path: str | None = None
    last_file_line: int | None = None
    cursor = 1
    in_hunk = False

    def close_section() -> None:
        nonlocal section

        if section:
            sections.append(section)

        section = []

    # Python docstrings: a continuation line carries no marker, so the file's
    # block state has to be tracked. It is tracked PER FILE and BEFORE any line
    # is classified (`docstring_span` below): the state depends on lines this
    # patch may never show, and a hunk-local walk reads a CLOSING ``\"\"\"`` as an
    # opening one (hikari's artifact-retire, hunk 3 of
    # ``packages/wasm/component_descriptor_test.py``).
    #: Every line this diff SHOWS, per file, keyed by its NEW-side line number.
    shown_lines: dict[str, dict[int, str]] = {}
    #: NEW-side lines that sit inside a docstring, per file (filled after the walk).
    inside_docstrings: dict[str, set[int]] = {}
    #: Each file's shown lines, kept for the after-the-walk docstring pass.
    per_file_shown: dict[str, dict[int, str]] = {}
    contents = contents or {}

    def close_file() -> None:
        nonlocal sections, current_path, last_file_line, in_hunk

        close_section()

        if sections:
            per_file.append((current_path or "", sections))

        if current_path is not None:
            per_file_shown[current_path] = shown_lines.get(current_path, {})

        sections = []
        current_path = None
        last_file_line = None
        in_hunk = False

    def add(file_line: int, line: str) -> None:
        """Append one SHOWN line to the current section (``line`` is the file text).

        The parameter is not called ``text``: a name that shadows a value the
        caller still needs turns a wrong answer into a silent one (this closure
        and its caller share one scope, and an earlier revision re-bound the
        caller's own local — found by tracing the state machine line by line).
        """
        nonlocal last_file_line

        # A line that goes BACKWARDS or jumps over a gap wider than the window
        # cannot be in the same section; splicing it would silently redefine
        # every distance measured inside that section.
        if (last_file_line is not None) and (file_line <= last_file_line):
            close_section()

        section.append((file_line, line))
        last_file_line = file_line

    def docstring_span(path: str, shown: Mapping[int, str]) -> tuple[set[int], list[str]]:
        """File lines that sit INSIDE a Python docstring, for one file.

        The state can only be computed from the file's lines in order, so this
        runs ONCE PER FILE over every line the file HAS: ``shown`` supplies the
        ones the patch shows and ``contents`` the rest. Walking the hunks alone
        never sees the lines between them, and a ``\"\"\"`` that CLOSES a
        docstring then reads as one that OPENS it (hikari's artifact-retire: 8
        lines marked as prose that are code).

        Without ``contents`` the walk covers the shown lines only, and the two
        gaps it can no longer bridge are reported as ``problems`` — a line with
        no text at all, and a block still open at the last shown line. Both make
        every later line's classification a guess, and the caller refuses rather
        than guessing. WITH ``contents`` neither is possible: the walk has every
        line, so nothing is reported for "the patch does not show line N" (the
        shape that made the hunk-only version refuse almost every real diff).

        Returns ``(lines_inside, problems)``.
        """
        whole = contents.get(path) or None
        opened = ""
        quote = ""
        inside: set[int] = set()
        problems: list[str] = []
        unplaceable: int | None = None
        total = max([0, *(shown or {}), *(range(1, len(whole) + 1) if whole else [])])

        for number in range(1, total + 1):
            line = (shown or {}).get(number)

            if line is None:
                line = whole[number - 1] if (whole is not None) and ((number - 1) < len(whole)) else None

            if line is None:
                if unplaceable is None:
                    unplaceable = number

                continue

            # The state BEFORE this line decides: a closer is prose too.
            was_inside = bool(opened)
            opened, quote = _doc_state(line, opened, quote)

            if was_inside:
                inside.add(number)

        if opened:
            problems.append(f"{path}: the docstring opened near line {total} is never closed in the file — refusing to judge lines whose comment/code classification would be a guess")

        if unplaceable is not None:
            # Two cases reach here, and the message has to say which: no file
            # text was available at all, or the text ran out before this line
            # (a short `contents` from a caller, or a file git could not
            # produce). Both leave the state unknowable, so both refuse.
            source = "the file behind it was not supplied" if whole is None else f"the supplied file text ends at line {len(whole)}"

            problems.append(f"{path}: line {unplaceable} is not shown by the patch and {source} — the docstring state there is unknowable, so refusing to judge the rest of the file")

        return inside, problems

    #: One section per file (split_diff_sections says why that is the unit),
    #: and the path of each resolved once by _section_paths. The walker, the
    #: witness and pr_gate all read the same sections, so they cannot disagree
    #: about which file a hunk belongs to.
    for file_section in split_diff_sections(diff):
        close_file()
        _old_path, current_path = _section_paths(file_section)

        for raw in file_section:
            hunk = _HUNK_HEADER.match(raw)

            if hunk:
                start = int(hunk.group("start"))

                # Hunk-start comparison is a cheap BOUND only (a hunk's declared
                # body can be smaller than the lines it carries); the binding test
                # that matters is the per-line one in `add()`.
                gap_is_wide = (last_file_line is not None) and (start > (last_file_line + (2 * ANCHOR_WINDOW)))

                if gap_is_wide:
                    close_section()

                cursor = start
                in_hunk = True
                continue

            if not in_hunk:
                # Header block only. The path was already resolved from the ---/+++
                # lines by iter_diff_files; nothing more to read here.
                continue

            # A hunk line is classified by its FIRST character ONLY, and the rest
            # of the line is the CONTENT that follows it. Matching the header
            # prefixes instead (`+++ ` / `--- `) ate a real added line whose content
            # itself began with `++` — found in round 2 with a live `git diff`.
            prefix, body = raw[:1], raw[1:]

            if prefix == "+":
                if current_path and is_test_path(current_path):
                    content = _content(body)

                    shown_lines.setdefault(current_path, {})[cursor] = content
                    # Classification is deferred: whether this line is prose depends
                    # on the file's docstring state, which needs lines this hunk may
                    # never show. `settle()` below applies it once, after the walk.
                    shown_after_walk.append((current_path, cursor, content))
                    add(cursor, content)

                cursor += 1
                continue

            if prefix == " ":
                # Context feeds the geometry but is never a claim candidate: the
                # gate judges what this change ADDS. It is prefixed so a context
                # line that is CODE can never be read as a comment (`as [never]`
                # hit the vocabulary from inside a context line — measured).
                if (current_path is not None) and is_test_path(current_path):
                    # A context line is GEOMETRY for the window and nothing else:
                    # it can anchor a claim (it is a line of the file the reader
                    # sees) but it can never BE a claim, because the gate judges
                    # what this change adds. Prefixing it with an explicit context
                    # marker is what makes that structural rather than incidental.
                    #
                    # Its TEXT is recorded for the per-file docstring pass: a
                    # context line is real file content, and a state computed
                    # without it reads the next hunk's closer as an opener — the
                    # round-7 defect.
                    shown_lines.setdefault(current_path, {}).setdefault(cursor, body)
                    add(cursor, CONTEXT_MARK + body)

                cursor += 1
                continue

            if prefix in ("-", "\\"):
                # A removal shifts nothing in the NEW file: `-` lines do not advance
                # its line numbers, and `\ No newline` is not a line at all.
                continue

            if raw == "":
                continue

        close_file()

        # The docstring state, ONCE PER FILE, over every line the file has (shown
        # lines from the patch, the rest from `contents`). Only then can a line be
        # classified: a ``\"\"\"`` that closes a block is prose even though it ends the
        # block, which a per-hunk state cannot know.
    for path, shown in per_file_shown.items():
        inside_docstrings[path], problems = docstring_span(path, shown)
        notes.extend(problems)

    for path, file_sections in per_file:
        for section_lines in file_sections:
            for index, (number, content) in enumerate(section_lines):
                if (comment_body(content) is not None):
                    continue

                if (number in inside_docstrings.get(path, set())) and (comment_body(DOC_CONTINUATION + content) is not None):
                    # A docstring continuation is COMMENT TEXT with no marker of
                    # its own. It keeps claim candidacy (and the marker keeps it
                    # out of the window's code lines).
                    section_lines[index] = (number, DOC_CONTINUATION + content)

    for path, number, content in shown_after_walk:
        marked = number in inside_docstrings.get(path, set())

        continuation = comment_body(DOC_CONTINUATION + content)

        # A release line is a record, not a claim candidate: it is neither
        # scanned nor counted (the recount skips it by the same predicate, so
        # the two roads cannot disagree about it).
        if is_release_line(content):
            continue

        if (comment_body(content) is not None) or (marked and (continuation is not None)):
            # Count each LINE once: an extended header can repeat one.
            seen = scanned_numbers.setdefault(path, set())

            if number not in seen:
                seen.add(number)
                scanned += 1

    for path, file_sections in per_file:
        for section_lines in file_sections:
            for block in _split_on_spacers(section_lines):
                # The sibling gate's release line is a RECORD, not prose: it is
                # excluded from the classification (so no claim is read into it),
                # and the test is the section's own line. A release needs a
                # comment opener at the very start of its text, which no
                # marked-up line has: an added line arrives raw (the one shape
                # that can be a release), while a context line carries
                # CONTEXT_MARK and a docstring continuation DOC_CONTINUATION in
                # front of it, so both stay in the window (a context line can
                # still anchor a neighbouring claim). Earlier revisions blanked
                # the line, then read its raw text up in `shown_lines`, to keep
                # these apart; the predicate now does it by construction. The
                # raw text still lives in `shown_lines` for the docstring walk.
                kept = [(number, text) for number, text in block if not is_release_line(text)]
                numbers = [number for number, _ in kept]
                texts = [text for _, text in kept]
                block_claims, block_hits = scan_comment_block(texts, path, numbers)
                claims.extend(block_claims)
                hits += block_hits

    # A zero count is NOT a note here: whether "nothing scanned" is a clean
    # skip or a broken extractor is check_diff's call, and it needs the recount
    # to make it.
    return claims, hits, scanned, notes

#: A context line's marker. NUL cannot appear in a source line, so a context
#: line can never accidentally look like a comment — the previous "prepend a
#: space" trick FAILED for a context line whose text started with ``//`` (the
#: space is stripped by every comment matcher).
CONTEXT_MARK = "\x00"
#: A docstring continuation line: comment text with no marker of its own. It is
#: DELIBERATELY a different sentinel from :data:`CONTEXT_MARK` — a context line
#: is never a claim (the gate judges what the change adds), while a docstring
#: line very much can be one.
DOC_CONTINUATION = "\x01"

def _content(body: str) -> str:
    """The FILE content of an added hunk line.

    ``body`` is everything after the one-character hunk marker, and git does NOT
    quote the content further — measured against real ``git diff -U0``: file
    content ``+// x`` is emitted as the hunk line ``++// x`` (marker plus
    content), and content ``++counter;`` as ``+++counter;``. So the content is
    exactly ``body``. An earlier revision stripped a leading ``+`` "to undo
    quoting", which mangled genuine ``++``-content lines (review round 4); this
    function stays as the single named place where that reading is stated.
    """
    return body

#: A triple-quoted string opening a line: a docstring, or a literal ASSIGNED to
#: a name (``PURE_WIT = """package ...``). Both open a block that runs to the
#: next line carrying the same quote, so both must be tracked — hikari's
#: ``component_descriptor_test.py`` is half literals, and an opener test anchored
#: to the line start missed every one of them.
#: Where a triple quote may START a line's own text: at its beginning, or after
#: a character that cannot END a string. The check exists because ``"""`` also
#: appears at the end of a line whose string merely finishes with two quotes
#: (``path = "...{component}.wasm"`` followed by ``"""``) — that is a CLOSER, not
#: an opener, and treating it as one measured a docstring closed by the very
#: next line in ten consecutive blocks.
_QUOTE_BOUNDARY = frozenset(" \t\r\n:=,(+[-*/%&|")
#: A triple quote at the start of a line, optionally preceded by a string
#: prefix and by an ``name =`` assignment (a module-level literal such as
#: ``PURE_WIT = \"\"\"package ...`` is a docstring-shaped block for this walker).
_DOC_QUOTE = re.compile('("""|\'\'\')')

def _doc_open_at(line: str) -> str:
    """The delimiter ``line`` opens a block with, or ``""`` when it opens none."""
    text = line.lstrip()
    # ``head`` is where ``text`` starts in the line: the boundary test below is
    # about the character the QUOTE follows in the real line, so the offsets
    # have to survive the assignment and the string prefix being skipped.
    head = len(line) - len(text)
    assignment = re.match(r"[\w.\[\]]+\s*=\s*", text)

    if assignment:
        text = text[assignment.end():]
        head = len(line) - len(text)

    prefix = re.match(r"[rRuUbBfF]{0,2}", text)

    if prefix and (text[prefix.end():prefix.end() + 1] in ("\"", "'")):
        text = text[prefix.end():]
        head = len(line) - len(text)

    opener = _DOC_QUOTE.search(text)

    # Only code before the quote: a ``#`` comment ends the line's code, and a
    # quote after it is prose inside the comment, never a block.
    if (opener is None) or ("#" in text[:opener.start()]):
        return ""

    # A triple quote INSIDE a string literal does not open a block — it is the
    # literal's CONTENT. ``re.search(r"(\\'\\'\\'|\\"\\"\\")[^\\n]*", SHIM)`` holds both
    # delimiters as data, and reading them as openers left a block open for the
    # rest of the file, so every later line was judged as prose and the gate
    # refused a file whose only sin is naming the delimiters (measured on this
    # repository's own ``tests/test_pyshim.py``: one such line).
    if _inside_string_literal(text, opener.start()):
        return ""

    # A quote right after a character that could END a string literal is the
    # tail of that literal (`path = "...x"` then `"""` on the next line), not
    # the start of a block. Right after a letter it IS the start of one — that
    # letter is a string prefix (`r`, ``f``, ``rb``).
    quote_at = head + opener.start()

    if quote_at > 0:
        after = line[quote_at - 1]

        if (not after.isalpha()) and (after not in _QUOTE_BOUNDARY):
            return ""

    return opener.group(1)

def _inside_string_literal(text: str, at: int) -> bool:
    """True when ``text[at]`` sits inside a single-quoted string literal.

    A small scanner rather than a regex: the question is "how many string
    literals opened before this offset and never closed", and that needs the
    quote CHARACTER to be tracked (``'a " b'`` opens and closes on ``'``). Only
    the shapes this walker has to get right are handled — a backslash escapes
    the next character, and a quote of the OTHER kind is data.
    """
    quote = ""
    index = 0

    while index < at:
        char = text[index]

        if quote:
            if char == "\\":
                index += 2
                continue

            if char == quote:
                quote = ""

            index += 1
            continue

        if char in ("\"", "'"):
            quote = char

        index += 1

    return bool(quote)

def _doc_state(line: str, opened: str, quote: str) -> tuple[str, str]:
    """Advance the docstring block state by one line; ``(opened, quote)``.

    ``opened`` is empty, or ``"continuing"`` meaning the NEXT line is already
    inside the block (a one-line docstring opens and closes without continuing).

    At most ONE transition per line, which is what Python does: a line either
    opens a block and leaves it open, closes the block it is inside, or does
    neither. Counting quote pairs up and down a line (an earlier revision in
    this PR) gets an assignment whose value starts with a triple quote WRONG:
    that line opens a block, and the lone triple-quoted line that closes it
    then reads as a fresh opener under pair counting. Measured on hikari's
    ``component_descriptor_test.py``: six transitions instead of three, with
    the block left open at EOF.
    """

    if not opened:
        chosen = _doc_open_at(line)

        if not chosen:
            return "", ""

        rest = line[line.index(chosen) + len(chosen):]

        # ONE line, both quotes: a one-line docstring, nothing continues.
        if chosen in rest:
            return "", ""

        return "continuing", chosen

    if not quote:
        return "", ""

    if quote not in line:
        return "continuing", quote

    # The line closes the block. Anything after the closer is CODE, and code is
    # what this walker must not read as prose — so the block is closed and the
    # rest of the line is left to the language, not re-parsed here.
    return "", ""

def _split_on_spacers(entries: Sequence[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    """Split one section at blank comment lines (``//`` on its own).

    A spacer run is the boundary a reader actually sees: it is what separates
    two sections, and it is the shape that would otherwise let a mutation table
    at the top of a heading block excuse a vague claim in the next one.
    """
    blocks: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []

    for number, text in entries:
        # A spacer is a commented line whose text is empty (``//``, `` *``).
        # ``void`` is what ``comment_body`` returns for a non-comment, so
        # ``commented is not None`` already excludes code — testing the stripper
        # instead labelled real claims as spacers and the scanner saw nothing.
        commented = comment_body(text)
        spacer = (commented is not None) and (not commented.strip())

        if spacer:
            if current:
                blocks.append(current)

            current = []
            continue

        current.append((number, text))

    if current:
        blocks.append(current)

    return blocks

def _git_env() -> dict[str, str]:
    """The environment for the gate's own ``git`` calls.

    ``GIT_OPTIONAL_LOCKS=0`` documents that this is a read-only caller (git may
    otherwise take an optional index lock). The caller's environment is kept:
    a repository reached through a proxy or a custom ``GIT_DIR`` must behave
    exactly as it would for the operator.
    """
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env

def split_diff_sections(diff: str) -> list[list[str]]:
    """Split a unified diff into its file sections, each a list of raw lines.

    A section begins at a line beginning with `diff --git` (whatever git
    spelled after it — prefixed, `--no-prefix`, mnemonic, or quoted inside a
    commit message) or, while no header is pending, at a bare `--- ` label
    (GNU `diff -ruN`, which writes no `diff --git` lines at all). Every line
    that follows belongs to that section until the next section begins: header
    lines, hunks and content alike. This is the ONE place a diff is cut into
    files; the enumerator, the claim walker and the witness all consume these
    sections, so "how many files" and "how many sections" cannot disagree —
    the desync that let a path-less section (a mode-only change, a binary file,
    a `diff --git` quoted in a commit message) shift every later file by one
    and make both roads agree on the wrong one (#398 round 10, S0, found by
    all three lanes).
    """
    sections: list[list[str]] = []
    current: list[str] | None = None

    # Split on LF alone, the way git does. str.splitlines() also ends a line
    # at FF, VT, NEL, LS and PS, so a hunk line carrying one of those was cut
    # into a prefix-less fragment; that fragment landed in the else arm below,
    # zeroed the hunk-body counters mid-body, and a later removed line shaped
    # like --- opened a bogus section (#398 round 13, S0). A CRLF diff keeps its
    # trailing CR under that split; one is stripped per line, and only one, so a
    # lone CR inside a line is still content.
    lines = [line[:-1] if line.endswith(chr(13)) else line for line in diff.split(chr(10))]
    #: Lines still owed to the hunk body the last @@ header declared, one counter
    #: per side. A context line is a line of BOTH sides, so it pays down both;
    #: summing the two declared counts double-counted it and the body never
    #: ended, swallowing every later file on a diff that carries context
    #: (#398 round 12, S0 — found by two lanes; the test fixtures were all -U0,
    #: which is why the suite could not see it). A hunk line always carries a
    #: one-character prefix, so inside the body a removed line whose text starts
    #: with two dashes reads as --- and an added one as +++; the count the header
    #: declares is the only reliable boundary, and nothing inside it is a header.
    owed_old = 0
    owed_new = 0
    #: True while the lines after a diff --git header are still that section's
    #: header (index/similarity/rename lines and its own ---/+++ labels); a GNU
    #: diff -ruN section has no diff --git line and starts at its --- label.
    #: A body line that carries no hunk prefix (a \ No newline marker) lands in the
    #: else arm; that arm zeroes the counters, so only a later --- at column 0 can
    #: open a section.
    in_header = False

    for raw in lines:
        in_body = (owed_old > 0) or (owed_new > 0)

        if in_body:
            starts = False
            prefix = raw[:1]

            if prefix == " ":
                owed_old -= 1
                owed_new -= 1
            elif prefix == "-":
                owed_old -= 1
            elif prefix == "+":
                owed_new -= 1
            else:
                owed_old = owed_new = 0
        elif raw.startswith("diff --git "):
            starts = True
            in_header = True
        elif raw.startswith("--- "):
            starts = not in_header
        else:
            starts = False

        if starts:
            current = []
            sections.append(current)
        elif current is None:
            continue

        current.append(raw)

        hunk = _HUNK_HEADER.match(raw)

        if hunk:
            in_header = False
            owed_old = int(hunk.group("old_count") or "1")
            owed_new = int(hunk.group("new_count") or "1")

    return sections

def _section_paths(section: list[str]) -> tuple[str | None, str | None]:
    """The (old, new) paths of one diff section, from whichever line names them.

    A content-free rename or copy spells them on `rename from/to` / `copy from/to`;
    otherwise the `--- a/<old>` / `+++ b/<new>` lines do; otherwise the section's
    own `diff --git` line is split. A section naming no path at all (a mode-only
    change, a binary file, a `diff --git` quoted inside a commit message) yields
    `(None, None)`, and a `/dev/null` side folds to the other.
    """
    old = new = None
    old_label = new_label = None
    header = section[0] if section else ""

    for raw in section:
        if _HUNK_HEADER.match(raw):
            break

        if raw.startswith("rename from ") or raw.startswith("copy from "):
            old_label = _unquote_path(raw.split(" ", 2)[2].rstrip(chr(9)))
        elif raw.startswith("rename to ") or raw.startswith("copy to "):
            new_label = _unquote_path(raw.split(" ", 2)[2].rstrip(chr(9)))
        elif raw.startswith("--- "):
            # A GNU diff -ruN label ends with a TAB and a timestamp; the path
            # ends at the first TAB.
            old_label = _unquote_path(raw[4:].split(chr(9))[0])
        elif raw.startswith("+++ "):
            new_label = _new_file_path(raw)

    paths = _header_paths(header)

    if paths is not None:
        old, new = paths

    o = old_label if old_label is not None else old
    n = new_label if new_label is not None else new

    if (o == "/dev/null") or (o is None):
        o = n

    if (n == "/dev/null") or (n is None):
        n = o

    return o, n

def iter_diff_files(diff: str) -> Iterator[tuple[str | None, str | None]]:
    """Yield `(old_path, new_path)` per file section, one per section, in order.

    A section that names no path yields `(None, None)` so that a caller walking
    sections by index stays aligned; `split_diff_sections` says why that
    alignment is the whole point. A `--- /dev/null` (new file) or
    `+++ /dev/null` (deletion) yields the other side for both.
    """

    for section in split_diff_sections(diff):
        yield _section_paths(section)

def _diff_new_paths(diff: str) -> list[str]:
    """The NEW-side path of every file the diff touches, in order, deduplicated.

    A path-less section (a mode-only change, a binary file) is skipped: it names no file to read.
    """
    paths: list[str] = []

    for _old, new in iter_diff_files(diff):
        # A section that names no path yields None; it is not a file to read.
        if (new is not None) and (new not in paths):
            paths.append(new)

    return paths

def _new_side_contents(diff: str, *, root: str | Path | None, rev: str | None) -> dict[str, list[str]]:
    """The NEW-side file text of every test file the diff touches (``git show``).

    Only files the gate actually judges are read, and only when both ``root``
    and ``rev`` are given. A file git cannot produce leaves NO entry, and the
    walker then reports that it could not establish the docstring state instead
    of guessing — silently walking the hunk alone is the defect this closes: a
    hunk-local ``\"\"\"`` reads as an opener because the lines between hunks were
    never seen.

    This is what makes the gate's verdict independent of hunk boundaries. A
    diff the caller can point at a checkout and a revision gets every line of
    the file, so "the patch does not show line 25" stops being a reason to
    refuse: only a block that really never closes in the file is.
    """

    if (root is None) or (rev is None):
        return {}

    contents: dict[str, list[str]] = {}

    for path in _diff_new_paths(diff):
        if not is_test_path(path):
            continue

        try:
            probe = subprocess.run(["git", "-C", str(root), "show", f"{rev}:{path}"], capture_output = True, encoding = "utf-8", errors = "replace", check = False, env = _git_env())
        except (OSError, ValueError):
            # ``ValueError`` is what subprocess raises for an argument carrying a
            # NUL — not ``OSError`` — and ``rev`` can come from an API payload.
            # A file that cannot be read leaves NO entry, so the walker reports
            # that it could not establish the state instead of raising out of
            # the merge gate.
            continue

        if probe.returncode == 0:
            contents[path] = [line[:-1] if line.endswith(chr(13)) else line for line in probe.stdout.split(chr(10))]

    return contents

def _git_revision(args: argparse.Namespace, *, staged: bool) -> str | None:
    """The commit whose NEW side the CLI's diff describes (``None`` = unknown).

    Each lane names its own NEW side, and a wrong answer is worse than none: the
    walker would compute the docstring state from ANOTHER commit's text and
    certify a classification the patch does not have.

    * ``--staged`` describes the INDEX, which is not a commit — there is nothing
      to ask for, so ``None`` (the walker then refuses if a block is left open).
    * ``--range A..B`` (also ``A...B``) describes ``B``.
    * ``--base X`` describes ``HEAD``.
    """

    if staged:
        return None

    spec = "HEAD"

    if args.range:
        # `A..B` and `A...B` both end with the NEW side; a bare `A` would mean
        # `A..HEAD` to git, but the CLI spells the range explicitly.
        spec = args.range.split("...", 1)[1] if "..." in args.range else args.range.split("..", 1)[1] if ".." in args.range else "HEAD"

        if not spec:
            return None

    try:
        probe = subprocess.run(["git", "-C", str(args.git_root or "."), "rev-parse", "--verify", f"{spec}^{{commit}}"], capture_output = True, encoding = "utf-8", errors = "replace", check = False, env = _git_env())
    except OSError:
        return None

    if probe.returncode != 0:
        return None

    return probe.stdout.strip() or None

def _collect_diff(workspace: str | Path, base: str | None, rev_range: str | None, staged: bool, git_root: str | Path | None) -> tuple[str | None, list[str]]:
    """Run ``git diff``; ``(diff_text, problems)``. Never raises."""
    cmd = ["git"]

    if git_root is not None:
        cmd.extend(["-C", str(git_root)])

    cmd.append("diff")
    cmd.append("--no-color")
    cmd.append("-U0")

    if staged:
        cmd.append("--cached")
    elif rev_range:
        cmd.append(rev_range)
    else:
        base = base or "origin/master"
        cmd.append(f"{base}...HEAD")

    try:
        # ``encoding`` / ``text`` are UTF-8 explicitly: the locale default on a
        # CI node is often ASCII, and a diff of CJK comments would then die on
        # a decode error that reads as "git failed".
        probe = subprocess.run(cmd, capture_output = True, encoding = "utf-8", errors = "replace", check = False, env = _git_env())
    except OSError as exc:
        return None, [f"cannot run git: {exc}"]

    if probe.returncode != 0:
        detail = (probe.stderr or "").strip() or f"exit {probe.returncode}"
        return None, [f"git diff failed ({detail}) — refusing to report a green scan over an unread diff"]

    return probe.stdout, []

def _recount_added_comment_lines(diff: str) -> int:
    """A second opinion on how many comment lines this diff adds to test files.

    The walker is handed the WHOLE new-side text of each file (read from git)
    so it can place every line relative to the file's docstring blocks, and
    that injection — with the window arithmetic built on it — is where its
    count can silently come out zero. This re-derives the count WITHOUT the
    file text: the raw patch walked once, every ``+`` line of a test file
    counted when the per-line classifier sees a comment in it OR when the
    line sits inside a docstring block the hunks themselves open.

    What it shares is stated, not hidden: the section cutting
    (``split_diff_sections``), the per-section path resolution
    (``_section_paths``), the classifier (``comment_body``), the docstring
    state transition (``_doc_state``) and ``is_test_path``, each pinned on
    its own. Sharing the cutting is deliberate: rounds 8 to 11 each found a
    shape where two readers cutting the diff for themselves disagreed about
    which file a hunk belonged to, and the disagreement could not be caught
    from inside. What it does NOT share is the file text and the window
    arithmetic — a walker that drops a line because of either is seen here.
    A broken section cut blinds both roads together, and that is the cutting
    tests' job, not this one's.

    Earlier witnesses were wrong in both directions that matter: one applied
    a relocation rule of its own (round 3 S0 — a re-indent-only diff
    recounted 0 while the walker judged seven, so a broken walker skipped),
    and one counted only what the per-line classifier sees (round 3 S1 — a
    docstring continuation the walker judges went unseen). This one has no
    rule of its own: it counts what the walker counts, by the walker's own
    per-line rules, without the file text.
    """
    path: str | None = None
    #: Per file, the docstring state carried ACROSS hunks (a block opened in one
    #: hunk and closed in a later one is the ordinary shape).
    state: dict[str, tuple[str, str]] = {}
    total = 0
    sections = split_diff_sections(diff)

    for section in sections:
        _old_path, path = _section_paths(section)

        for raw in section[1:]:
            if _HUNK_HEADER.match(raw):
                continue

            prefix, body = raw[:1], raw[1:]

            if (path is None) or (prefix not in ("+", " ", "-")) or not is_test_path(path):
                continue

            if prefix == "-":
                continue

            content = _content(body)
            opened, quote = state.get(path, ("", ""))
            was_inside = bool(opened)
            opened, quote = _doc_state(content, opened, quote)
            state[path] = (opened, quote)

            if prefix != "+":
                continue

            # The walker skips a release line (a record, not prose); this
            # recount must skip the same lines — ONE predicate, or their
            # agreement means nothing.
            if is_release_line(content):
                continue

            if (comment_body(content) is not None) or was_inside:
                total += 1

    return total

def check_diff(diff: str, *, root: str | Path | None = None, rev: str | None = None) -> report:
    """The gate's verdict over one unified diff.

    ``scan_diff`` classifies a line by whether it sits inside a Python
    docstring, and that state lives in the WHOLE file: the lines a hunk does
    not show are exactly where a block opens or closes. ``root`` is the
    checkout and ``rev`` the commit whose NEW side the diff describes; when
    both are given their contents are read and handed to the walker.

    Both default to ``None``, which keeps the hunk-only walk for a diff from
    somewhere that has no checkout behind it — the walker then refuses if the
    hunk leaves a block open rather than guessing. A file git cannot produce
    is NOT silently degraded to that walk: it refuses and names the line.
    """
    claims, hits, scanned, notes = scan_diff(diff, contents = _new_side_contents(diff, root = root, rev = rev))
    problems = list(notes)

    # A combined (merge) diff spells its hunks with @@@ and prefixes a line
    # with one column per parent, so neither the hunk matcher nor the walker
    # reads it. The enumerator still finds the file, so the two roads can
    # agree on a zero the walker never computed - a refusal became a skip
    # (#398 round 17, S0). Refuse instead of guessing: master refuses such a
    # diff too, and a guess could hide a claim.
    if any(line.startswith("@@@ ") or line.startswith("diff --cc ") or line.startswith("diff --combined ") for line in diff.split(chr(10))):
        problems.append("this is a combined (merge) diff - the gate reads two-way diffs only and refuses rather than guess at a multi-parent hunk; feed it the two-way diff")

    # A test file can change in a way the diff never prints: a binary file, or a
    # path marked -diff / binary by a .gitattributes edit. Both roads then count
    # zero visible lines and agree, and the skip would call it 'nothing to judge'
    # when the content that changed could carry a claim (#398 round 18, S0).
    for section in split_diff_sections(diff):
        _old_path, new_path = _section_paths(section)

        if (new_path is None) or (not is_test_path(new_path)):
            continue

        if any(line.startswith(chr(66) + 'inary files ') or line.startswith(chr(71) + 'IT binary patch') for line in section):
            problems.append(f"{new_path}: a test file changed in a way the diff does not print (binary, or a -diff attribute) - the gate cannot judge it; refusing. One body entry covers every comment-gate refusal in this PR, so anchor or fix the rest first; the merge chain can release it, and a local run has no PR body and cannot waive it. Add the comment-gate waiver entry to the PR body to release it.")
            break

    skipped: str | None = None

    if scanned == 0:
        # Zero production still cannot pass SILENTLY (verification-loop: "zero
        # output must be an error") — but it is not always a refusal (#371): a
        # formatting-only change to a test file adds no comment line of its own
        # and has nothing for this gate to judge. The two are told apart by an
        # independent re-count of the same diff: agreement is a loud skip,
        # disagreement is a broken extractor and refuses as it always did.
        recount = _recount_added_comment_lines(diff)

        if recount:
            problems.append(f"zero comment lines scanned, but an independent re-count of the same diff finds {recount} added test-file comment line(s) — " "the scanner saw none of them, which is the shape of a broken extractor, not of a clean change; refusing")
        else:
            skipped = "nothing to judge: the diff adds no comment line of its own to a test file (0 scanned, 0 by an independent re-count of the diff)"

    if (hits == 0) and (scanned > 0):
        problems.append(f"zero behaviour-claim hits across {scanned} comment line(s) — the " "vocabulary (BEHAVIOUR_TERMS) matched nothing, which is the shape of " "a mis-typed pattern, not of a clean change; refusing")

    if claims:
        rendered = "\n".join(f"  {claim.render()}" for claim in claims)
        problems.append(f"{len(claims)} behaviour claim(s) without a mutation anchor within " f"±{ANCHOR_WINDOW} lines (add `MUT:<id>` / `mutate:<slug>`, a " f"mutation-table row, or `comment-gate-ok: <reason>`):\n{rendered}")

    # A skip is the WHOLE verdict: beside any other refusal the gate is
    # refusing, and a line that says "nothing to judge" would misstate it.
    return report(scanned_lines = scanned, hits = hits, claims = tuple(claims), problems = tuple(problems), skipped = skipped if not problems else None)

def check_files(paths: Sequence[str]) -> report:
    """The gate's verdict over whole files (corpus probes / a single-file lint)."""
    claims: list[claim] = []
    hits = 0
    scanned = 0
    problems: list[str] = []

    for path in paths:
        candidate = Path(path)

        try:
            text = candidate.read_text(encoding = "utf-8")
        except OSError as exc:
            problems.append(f"{path}: unreadable ({exc})")
            continue

        if not is_test_path(path):
            problems.append(f"{path}: not a test file — the gate only covers test comments")
            continue

        file_claims, file_hits = scan_file(path, text)
        scanned += sum(1 for line in text.split(chr(10)) if comment_body(line) is not None)
        claims.extend(file_claims)
        hits += file_hits

    if (scanned == 0) and not problems:
        problems.append("zero comment lines scanned across the given files — refusing")

    if (hits == 0) and (scanned > 0):
        problems.append(f"zero behaviour-claim hits across {scanned} comment line(s) — refusing")

    if claims:
        rendered = "\n".join(f"  {claim.render()}" for claim in claims)
        problems.append(f"{len(claims)} behaviour claim(s) without a mutation anchor within " f"±{ANCHOR_WINDOW} lines:\n{rendered}")

    return report(scanned_lines = scanned, hits = hits, claims = tuple(claims), problems = tuple(problems))

def main(argv: Sequence[str] | None = None) -> int:
    """CLI: ``lint-comments [--base REF | --range A..B | --staged | --file PATH]``."""
    parser = argparse.ArgumentParser(prog = "celestia-devtools lint-comments", description = "Fail behaviour claims in test-file comments that name no mutation.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--base", default = None, help = "diff against <base>...HEAD (default origin/master)")
    source.add_argument("--range", default = None, metavar = "A..B", help = "diff a revision range")
    source.add_argument("--staged", action = "store_true", help = "diff the index (pre-commit lane)")
    source.add_argument("--file", action = "append", default = None, metavar = "PATH", help = "scan a whole test file (repeatable)")
    parser.add_argument("--diff", default = None, metavar = "PATH", help = "read a unified diff from a file instead of git")
    parser.add_argument("--git-root", default = None, metavar = "DIR", help = "repository to run git in (default: cwd)")
    parser.add_argument("--quiet", action = "store_true", help = "only the closing verdict line")
    args = parser.parse_args(argv)

    if args.diff:
        try:
            diff_text = Path(args.diff).read_text(encoding = "utf-8")
        except OSError as exc:
            print(f"❌ comment-gate: unreadable diff {args.diff} ({exc})", file = sys.stderr)
            return EXIT_USAGE

        # ``--diff`` names no revision, so the file text cannot be read: the
        # walker keeps the shown lines and refuses only if a block is left open.
        report = check_diff(diff_text, root = args.git_root, rev = None)
        label = args.diff
    elif args.file:
        report = check_files(args.file)
        label = ", ".join(args.file)
    else:
        if args.range and args.base:
            print("❌ comment-gate: --base and --range are mutually exclusive", file = sys.stderr)
            return EXIT_USAGE

        diff_text, problems = _collect_diff(args.git_root or ".", args.base, args.range, args.staged, args.git_root)

        if diff_text is None:
            for problem in problems:
                print(f"❌ {problem}", file = sys.stderr)

            return EXIT_USAGE

        report = check_diff(diff_text, root = args.git_root or ".", rev = _git_revision(args, staged = args.staged))
        label = args.range or ("index" if args.staged else (args.base or "origin/master") + "...HEAD")

    for claim in report.claims:
        print(f"❌ {claim.render()}")

    for problem in report.problems:
        print(f"❌ {problem}", file = sys.stderr)

    if not report.ok:
        print(f"COMMENT-GATE REFUSED — {len(report.claims)} anchorless claim(s), " f"{len(report.problems)} problem(s) over {label}", file = sys.stderr)
        return EXIT_FINDINGS

    if report.skipped:
        # The skip IS the verdict line here, so `--quiet` does not silence it.
        print(f"⏭️  comment-gate: {report.skipped}")
        return EXIT_OK

    if not args.quiet:
        print(f"✅ comment-gate: {report.hits} claim line(s) over {report.scanned_lines} comment line(s), all anchored")

    return EXIT_OK

if __name__ == "__main__":
    raise SystemExit(main())
